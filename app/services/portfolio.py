"""Builds everything the dashboard and the page of an Asset show, from the database and calc.py.

This module only reads the cache tables: it never calls a provider, so
rendering the page stays fast and cannot fail because of the network.
"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc, gains
from app.calc import EUR
from app.config import Settings
from app.formatting import format_date, format_datetime
from app.i18n import N_, name_key, t
from app.models import ORIGINS, Asset, Envelope, FxRate, Income, PriceHistory, Transaction
from app.services import curves, envelopes, history, pricing
from app.services.fx import rate_reference_time
from app.services.income import all_income
from app.timeutil import local_today, utc_now

ASSET_TYPE_LABELS = {"etf": "ETF", "stock": N_("Actions##titres"), "fund": N_("Fonds##catégorie")}
ORIGIN_LABELS = {"standard": N_("Standard"), "espp": "ESPP", "rsu": "RSU", "drip": "DRIP"}

# The donut shows at most this many named slices; the rest is folded into
# "Autres". Six is the largest count whose neighbouring colours all stay
# distinguishable, including for colour-blind readers (see DECISIONS.md).
MAX_NAMED_SLICES = 6
OTHER_SLICE_COLOR = 0  # colour slot of the neutral "Autres" slice
# "Détailler" shows one curve less: they cross and stack, which a donut does not.
MAX_NAMED_PARTS = 5


@dataclass(frozen=True)
class LotView:
    transaction: Transaction  # as entered: its quantity is the original one
    # On the remaining quantity. None: sold in full (only the page of an Asset shows it).
    result: calc.LotResult | None


@dataclass(frozen=True)
class OriginGroupView:
    """The lots of an Asset that share an origin, with the subtotal of what is left."""

    origin: str
    lots: list[LotView]
    result: calc.AssetResult


@dataclass
class PositionView:
    """One row of the positions table: an Asset in one Envelope (a Position), or
    summed over all its Envelopes (a Consolidated position)."""

    asset: Asset
    label: str  # the Asset name, told apart from another one with the same name
    lots: list[LotView]
    result: calc.AssetResult
    last_price: float  # in the asset currency (already multiplied by price_scale)
    price_updated_at: datetime | None
    fx_rate_now: float
    # The whole Open quantity in each Envelope that holds the Asset, by name of Envelope.
    # The origin filter never reduces it: a Sale is FIFO, whatever the Origin.
    open_quantities: list[tuple[Envelope, float]]
    # Reasons why the valuation may be out of date. Empty = all good.
    warnings: list[str] = field(default_factory=list)
    # Estimated costs, set once every Position of its Envelope is known. They belong to a
    # whole Position: None on a row reduced to one origin.
    costs: calc.CostEstimate | None = None
    # Set once the row is in the table. None on a row reduced to one origin, like the costs:
    # what was sold has no origin.
    progress: curves.Progress | None = None

    @property
    def is_foreign(self) -> bool:
        return self.asset.currency != EUR

    @property
    def is_stale(self) -> bool:
        return bool(self.warnings)

    @property
    def has_several_lots(self) -> bool:
        return len(self.lots) > 1

    @property
    def envelopes_without_exit_tax(self) -> list[str]:
        """Names of its Envelopes whose exit tax is not filled in (its exit cost is then
        a lower bound)."""
        return [
            envelope.name for envelope in self.envelopes if not envelopes.has_exit_tax(envelope)
        ]

    @property
    def envelopes(self) -> list[Envelope]:
        """The Envelopes its lots are in, by name (one for a Position)."""
        unique = {lot.transaction.envelope.id: lot.transaction.envelope for lot in self.lots}
        return sorted(unique.values(), key=lambda envelope: name_key(envelope.name))


@dataclass
class EnvelopeGroupView:
    """The open Positions of one Envelope, with their totals."""

    envelope: Envelope
    positions: list[PositionView]
    totals: calc.PortfolioResult
    costs: calc.CostEstimate


@dataclass(frozen=True)
class SaleView:
    transaction: Transaction
    result: calc.SaleResult

    @property
    def is_foreign(self) -> bool:
        return self.transaction.asset.currency != EUR


@dataclass(frozen=True)
class AllocationSlice:
    label: str
    value_eur: float
    share: float  # between 0 and 1
    color_slot: int  # 1..8 = categorical palette, 0 = neutral "Autres"


@dataclass
class PositionsTableView:
    """What the positions table lists: every Position of the selected Envelope (of the
    portfolio without one), or only the lots of one origin."""

    origin: str | None  # None: no filter
    positions: list[PositionView]
    totals: calc.PortfolioResult


@dataclass(frozen=True)
class EnvelopeValue:
    """One entry of the Envelope bar."""

    envelope: Envelope
    value_eur: float
    progress: curves.Progress


@dataclass(frozen=True)
class Selection:
    """What the page is about: everything, one Envelope, or one Asset (in that Envelope, or
    in all of them without one). The origin filter goes with it, but reduces the
    positions table only."""

    envelope: Envelope | None = None
    asset: Asset | None = None
    origin: str | None = None


@dataclass
class PortfolioView:
    # The whole portfolio, whatever is selected.
    consolidated_positions: list[PositionView]  # one per Asset
    envelope_groups: list[EnvelopeGroupView]  # only the Envelopes with an open Position
    envelope_bar: list[EnvelopeValue]  # every Envelope that has transactions or Income
    portfolio_value_eur: float
    portfolio_progress: curves.Progress
    is_empty: bool  # no transaction nor Income at all

    selection: Selection
    # The key figures: they add up `positions` and `sales`, both of the selection. The
    # origin filter leaves them alone: FIFO ignores the Origin, so a Sale has none.
    positions: list[PositionView]
    totals: calc.PortfolioResult
    costs: calc.CostEstimate
    sales: list[SaleView]  # most recent first, Closed positions included
    income: list[Income]  # most recent first; with an Asset, only what belongs to it
    realized: calc.RealizedResult
    # These two stay at the level of the Envelope (or of the portfolio) when an Asset is
    # selected: they are where the others are, to switch to one of them.
    table: PositionsTableView
    allocations: dict[str, list[AllocationSlice]]  # empty without an open Position
    # Of the selection.
    curve: curves.CurveView | None  # None without any transaction
    progress: curves.Progress
    # Whether something was sold at that level: the exit tax ignores what it realized.
    exit_tax_ignores_sales: bool

    last_refresh_at: datetime | None
    refresh_is_due: bool
    # For the progress of any other selection.
    histories: curves.Histories = field(repr=False, compare=False)

    @property
    def total_gain(self) -> gains.PeriodGain:
        """With the Total performance. It is also Unrealized P/L + Realized P/L + Income."""
        return self.progress.gains["all"]

    @property
    def share_of_portfolio(self) -> float:
        """Between 0 and 1."""
        return calc.safe_ratio(self.totals.value_eur, self.portfolio_value_eur)

    @property
    def selected_position(self) -> PositionView | None:
        """None without a selected Asset, or when it is sold in full (on its own page only)."""
        return self.positions[0] if self.selection.asset and self.positions else None

    @property
    def envelopes_without_exit_tax(self) -> list[str]:
        return sorted(
            {n for position in self.positions for n in position.envelopes_without_exit_tax},
            key=name_key,
        )

    @property
    def income_eur(self) -> float:
        """Net, each payment at the rate of its own date."""
        return sum(row.net_eur for row in self.income)

    @property
    def income_without_asset_eur(self) -> float | None:
        """The part of the Total gain that no Asset shows: it has none, or one whose last
        purchase was deleted. None: no such Income."""
        amounts = [row.net_eur for row in self.income if not (row.asset and row.asset.transactions)]
        return sum(amounts) if amounts else None

    @property
    def has_foreign(self) -> bool:
        """Whether an open Position has an FX effect."""
        return any(position.is_foreign for position in self.positions)

    @property
    def has_foreign_sale(self) -> bool:
        return any(sale.is_foreign for sale in self.sales)

    @property
    def allocation_data(self) -> dict[str, list[dict[str, object]]]:
        """The allocations as plain dicts, embedded as JSON for the donut chart."""
        return {key: [asdict(item) for item in slices] for key, slices in self.allocations.items()}


@dataclass(frozen=True)
class EnvelopePositionView:
    """One Asset in one Envelope that holds it, or held it."""

    envelope: Envelope
    position: PositionView | None  # None: a Closed position
    progress: curves.Progress


@dataclass
class AssetPageView:
    """Everything about one Asset, whatever the Envelope."""

    asset: Asset
    label: str
    view: PortfolioView  # the dashboard with the Asset selected from "Tous"
    # The largest Position first, then the closed ones by name.
    envelope_positions: list[EnvelopePositionView]

    @property
    def position(self) -> PositionView | None:
        """The Consolidated position; None once everything is sold."""
        return self.view.selected_position

    @property
    def origin_groups(self) -> list[OriginGroupView]:
        """All its Lots, those sold in full included, the oldest first in each Origin."""
        open_lots = {lot.transaction.id: lot for lot in self.position.lots} if self.position else {}
        lots = [row for row in self.asset.transactions if row.is_lot]
        return _by_origin([open_lots.get(row.id) or LotView(row, None) for row in lots])

    @property
    def has_single_transaction(self) -> bool:
        """Deleting it is the end of this page."""
        return len(self.asset.transactions) == 1


def build_asset_page(
    session: Session, settings: Settings, asset_id: int, now: datetime | None = None
) -> AssetPageView | None:
    """None when the Asset is unknown, or has no transaction left."""
    view = build_portfolio(session, settings, now, asset_id=asset_id, accept_sold_asset=True)
    asset = view.selection.asset
    if asset is None:
        return None

    position_by_envelope = {
        group.envelope: position
        for group in view.envelope_groups
        for position in group.positions
        if position.asset.id == asset.id
    }
    held = sorted(
        position_by_envelope, key=lambda e: position_by_envelope[e].result.value_eur, reverse=True
    )
    closed = {transaction.envelope for transaction in asset.transactions} - set(held)
    return AssetPageView(
        asset=asset,
        label=view.selected_position.label if view.selected_position else asset.name,
        view=view,
        envelope_positions=[
            EnvelopePositionView(
                envelope,
                position_by_envelope.get(envelope),
                view.histories.progress(envelope_id=envelope.id, asset_id=asset.id),
            )
            for envelope in held + sorted(closed, key=lambda e: name_key(e.name))
        ],
    )


def build_portfolio(
    session: Session,
    settings: Settings,
    now: datetime | None = None,
    origin: str | None = None,
    envelope_id: int | None = None,
    asset_id: int | None = None,
    accept_sold_asset: bool = False,
) -> PortfolioView:
    """`envelope_id` and `asset_id` select what the page is about; an Envelope without
    transaction nor Income, or an Asset without open Position there, is ignored (unless
    `accept_sold_asset`: its own page exists as long as it has Sales). `origin` reduces the
    positions table to the lots of that origin."""
    now = now or utc_now()
    prices = pricing.latest_prices(session)
    rates = pricing.latest_fx_rates(session)

    assets = pricing.held_assets(session)

    positions = [
        _build_position(
            asset,
            distinct_label(asset, assets),
            prices.get(asset.id),
            rates.get(asset.currency),
            settings,
            now,
        )
        for asset in assets
    ]
    positions.sort(key=lambda position: position.result.value_eur, reverse=True)
    groups = _build_envelope_groups(positions, local_today(settings.display_timezone, now))

    # A Consolidated position costs what its Positions cost, in every Envelope.
    costs_by_asset: dict[int, list[calc.CostEstimate]] = {}
    for group in groups:
        for position in group.positions:
            costs_by_asset.setdefault(position.asset.id, []).append(position.costs)
    for position in positions:
        position.costs = calc.add_up_costs(costs_by_asset[position.asset.id])

    all_sales = _all_sales(session, rates)
    income = all_income(session)
    histories = curves.Histories(
        session,
        settings,
        now,
        current={p.asset.id: curves.Current(p.last_price, p.fx_rate_now) for p in positions},
        income=income,
    )
    bar = _build_envelope_bar(groups, all_sales, income, histories)

    # First the Envelope...
    envelope = next((e.envelope for e in bar if e.envelope.id == envelope_id), None)
    level_positions, level_sales = positions, all_sales
    if envelope is None and envelope_id is not None:
        asset_id = None  # back to everything, not to that Asset in every Envelope
    if envelope is not None:
        level_positions = [
            position
            for group in groups
            if group.envelope.id == envelope.id
            for position in group.positions
        ]
        level_sales = [s for s in all_sales if s.transaction.envelope_id == envelope.id]
        income = [row for row in income if row.envelope_id == envelope.id]

    # ... then the Asset inside it.
    selected_positions, selected_sales = level_positions, level_sales
    candidates = [position.asset for position in level_positions]
    if accept_sold_asset:
        candidates += [sale.transaction.asset for sale in level_sales]
    asset = next((candidate for candidate in candidates if candidate.id == asset_id), None)
    if asset is not None:
        selected_positions = [p for p in level_positions if p.asset.id == asset.id]
        selected_sales = [s for s in level_sales if s.transaction.asset_id == asset.id]
        income = [row for row in income if row.asset_id == asset.id]

    level_id = envelope.id if envelope else None
    for position in level_positions:
        position.progress = histories.progress(envelope_id=level_id, asset_id=position.asset.id)
    selected = {"envelope_id": level_id, "asset_id": asset.id if asset else None}

    totals = calc.compute_portfolio([position.result for position in selected_positions])
    realized = calc.compute_realized([sale.result for sale in selected_sales])
    return PortfolioView(
        consolidated_positions=positions,
        envelope_groups=groups,
        envelope_bar=bar,
        portfolio_value_eur=sum(group.totals.value_eur for group in groups),
        portfolio_progress=histories.progress(envelope_id=None, asset_id=None),
        is_empty=not bar,
        selection=Selection(envelope, asset, origin),
        positions=selected_positions,
        totals=totals,
        costs=calc.add_up_costs([position.costs for position in selected_positions]),
        sales=selected_sales,
        income=income,
        realized=realized,
        table=_build_table(level_positions, origin),
        allocations=_build_allocations(level_positions),
        curve=histories.curve(
            **selected,
            parts=[] if asset else _build_parts(envelope, level_positions, level_sales, bar),
        ),
        progress=histories.progress(**selected),
        exit_tax_ignores_sales=bool(level_sales),
        last_refresh_at=_last_refresh_at(prices, rates, settings.display_timezone),
        refresh_is_due=pricing.refresh_is_due(session, settings, now),
        histories=histories,
    )


def last_refresh_at(session: Session, tz_name: str) -> datetime | None:
    """Time of the most recent successful provider fetch (shown in the top bar)."""
    prices = pricing.latest_prices(session)
    rates = pricing.latest_fx_rates(session)
    return _last_refresh_at(prices, rates, tz_name)


def _last_refresh_at(
    prices: dict[int, PriceHistory], rates: dict[str, FxRate], tz_name: str
) -> datetime | None:
    fetched = [row.fetched_at for row in prices.values() if row.source != "manual"]
    # For a rate: when it was current (an old rate fetched just now does not count).
    fetched += [rate_reference_time(row, tz_name) for row in rates.values()]
    return max(fetched, default=None)


# ---- one position ----------------------------------------------------------


def distinct_label(asset: Asset, assets: Sequence[Asset]) -> str:
    """Asset name; with its ticker (or exchange) when another held Asset has the same name."""
    if sum(other.name == asset.name for other in assets) == 1:
        return asset.name
    return f"{asset.name} · {asset.ticker or asset.exchange or asset.isin}"


def _build_position(
    asset: Asset,
    label: str,
    price_row: PriceHistory | None,
    fx_row: FxRate | None,
    settings: Settings,
    now: datetime,
) -> PositionView:
    warnings: list[str] = []
    stale_after = timedelta(hours=settings.stale_after_hours)
    latest_lot = max(
        (transaction for transaction in asset.transactions if transaction.is_lot),
        key=lambda lot: (lot.trade_date, lot.id),
    )

    raw_price = _current_raw_price(
        asset, price_row, latest_lot, settings, now, stale_after, warnings
    )
    fx_rate_now = _current_fx_rate(asset, fx_row, latest_lot, settings, now, stale_after, warnings)
    market = calc.Market(
        last_price=raw_price, price_scale=asset.price_scale, fx_rate_now=fx_rate_now
    )

    # Should a purchase rate be missing, today's rate shows a neutral FX effect.
    lots = [
        LotView(transaction, calc.compute_lot(remaining, market))
        for transaction, remaining in history.open_lots(asset, fallback_rate=fx_rate_now)
    ]
    quantities: dict[Envelope, float] = {}
    for lot in lots:
        envelope = lot.transaction.envelope
        quantities[envelope] = quantities.get(envelope, 0.0) + lot.result.quantity
    return PositionView(
        asset=asset,
        label=label,
        lots=lots,
        open_quantities=sorted(quantities.items(), key=lambda item: name_key(item[0].name)),
        result=calc.compute_asset([lot.result for lot in lots]),
        last_price=calc.scaled_price(market),
        price_updated_at=price_row.fetched_at if price_row else None,
        fx_rate_now=fx_rate_now,
        warnings=warnings,
    )


def _current_raw_price(
    asset: Asset,
    price_row: PriceHistory | None,
    latest_lot: Transaction,
    settings: Settings,
    now: datetime,
    stale_after: timedelta,
    warnings: list[str],
) -> float:
    """Latest cached quote; when there is none at all, the last purchase price."""
    if price_row is None:
        if not asset.manual_price:
            warnings.append(t("Aucun cours disponible : valorisé au dernier prix d'achat"))
        # unit_price is in the asset currency; a raw price is in the quoted unit.
        raw_price = latest_lot.unit_price / asset.price_scale
    else:
        raw_price = price_row.price
        # A manual price is as fresh as its owner wants it to be: never flagged.
        if not asset.manual_price and now - price_row.fetched_at > stale_after:
            when = format_datetime(price_row.fetched_at, settings.display_timezone)
            warnings.append(
                t(
                    "Cours du {when} (plus de {hours} h)",
                    when=when,
                    hours=settings.stale_after_hours,
                )
            )

    failure = pricing.price_failures.get(asset.id)
    if failure is not None and not asset.manual_price:
        warnings.append(t("Échec de la dernière mise à jour : {reason}", reason=failure.message))
    return raw_price


def _current_fx_rate(
    asset: Asset,
    fx_row: FxRate | None,
    latest_lot: Transaction,
    settings: Settings,
    now: datetime,
    stale_after: timedelta,
    warnings: list[str],
) -> float:
    """Latest cached EUR rate of the asset currency (1.0 for EUR assets)."""
    if asset.currency == EUR:
        return 1.0

    pair = f"EUR/{asset.currency}"
    if fx_row is None:
        warnings.append(t("Taux {pair} indisponible : taux du dernier achat utilisé", pair=pair))
        rate = latest_lot.fx_rate or 1.0
    else:
        rate = fx_row.rate
        # Without a rate fetched recently, the newest cached row may be an old
        # purchase-date rate: judge it by the time it was current.
        current_at = rate_reference_time(fx_row, settings.display_timezone)
        if now - current_at > stale_after:
            if current_at == fx_row.fetched_at:
                when = format_datetime(current_at, settings.display_timezone)
            else:
                when = format_date(fx_row.rate_date)  # a historical rate: its date says it all
            warnings.append(
                t(
                    "Taux {pair} du {when} (plus de {hours} h)",
                    pair=pair,
                    when=when,
                    hours=settings.stale_after_hours,
                )
            )

    failure = pricing.fx_failures.get(asset.currency)
    if failure is not None:
        warnings.append(
            t(
                "Échec de la mise à jour du taux {pair} : {reason}",
                pair=pair,
                reason=failure.message,
            )
        )
    return rate


# ---- sales ------------------------------------------------------------------


def _all_sales(session: Session, rates: dict[str, FxRate]) -> list[SaleView]:
    sold = select(Asset).where(Asset.transactions.any(Transaction.is_sale))
    sales = []
    for asset in session.scalars(sold):
        fx_row = rates.get(asset.currency)
        for transaction, result in history.sales(asset, fx_row.rate if fx_row else 1.0):
            sales.append(SaleView(transaction, result))
    sales.sort(key=lambda s: (s.transaction.trade_date, s.transaction.id), reverse=True)
    return sales


# ---- positions by envelope ---------------------------------------------------------


def _build_envelope_groups(
    consolidated_positions: list[PositionView], today: date
) -> list[EnvelopeGroupView]:
    """One group per Envelope holding something; largest group and largest Position first."""
    envelope_by_id: dict[int, Envelope] = {}
    positions_by_envelope: dict[int, list[PositionView]] = {}
    for consolidated in consolidated_positions:
        for envelope in consolidated.envelopes:
            lots = [lot for lot in consolidated.lots if lot.transaction.envelope_id == envelope.id]
            result = calc.compute_asset([lot.result for lot in lots])
            envelope_by_id[envelope.id] = envelope
            positions_by_envelope.setdefault(envelope.id, []).append(
                replace(
                    consolidated,
                    lots=lots,
                    result=result,
                    open_quantities=[(envelope, result.quantity)],
                )
            )

    groups = []
    for envelope_id, positions in positions_by_envelope.items():
        envelope = envelope_by_id[envelope_id]
        positions.sort(key=lambda position: position.result.value_eur, reverse=True)
        groups.append(
            EnvelopeGroupView(
                envelope=envelope,
                positions=positions,
                totals=calc.compute_portfolio([position.result for position in positions]),
                costs=_attach_costs(envelope, positions, today),
            )
        )
    groups.sort(key=lambda group: group.totals.value_eur, reverse=True)
    return groups


def _build_envelope_bar(
    groups: list[EnvelopeGroupView],
    sales: list[SaleView],
    income: list[Income],
    histories: curves.Histories,
) -> list[EnvelopeValue]:
    """Largest Envelope first, then those left with Closed positions or Income only, by name."""
    held = [(group.envelope, group.totals.value_eur) for group in groups]
    emptied = {sale.transaction.envelope for sale in sales} | {row.envelope for row in income}
    emptied -= {envelope for envelope, _ in held}
    entries = held + [
        (envelope, 0.0) for envelope in sorted(emptied, key=lambda e: name_key(e.name))
    ]
    return [
        EnvelopeValue(envelope, value, histories.progress(envelope_id=envelope.id, asset_id=None))
        for envelope, value in entries
    ]


def _attach_costs(
    envelope: Envelope, positions: list[PositionView], today: date
) -> calc.CostEstimate:
    """Give each Position of the Envelope its estimated costs (they depend on the whole
    Envelope: account fee, net gain), and return the Envelope's total."""
    calc_positions = [
        calc.Position(
            value_eur=position.result.value_eur,
            cost_eur=position.result.cost_eur,
            ongoing_charges_pct=position.asset.ongoing_charges_pct or 0.0,
            taxed_discount_eur=_taxed_discount_eur(position),
        )
        for position in positions
    ]
    opened_on = envelopes.effective_opening_date(envelope) or today
    estimates = calc.estimate_costs(
        calc_positions, envelopes.cost_properties(envelope), opened_on, today
    )
    for position, estimate in zip(positions, estimates, strict=True):
        position.costs = estimate
    return calc.add_up_costs(estimates)


def _taxed_discount_eur(position: PositionView) -> float:
    """The discount of an ESPP is taxed as income when the shares are acquired. An RSU
    needs nothing: its unit price already is the market price."""
    return sum(
        max(0.0, lot.result.discount_gain_eur)
        for lot in position.lots
        if lot.transaction.origin == "espp"
    )


# ---- lots by origin ---------------------------------------------------------


def _by_origin(lots: list[LotView]) -> list[OriginGroupView]:
    """In the order of ORIGINS."""
    groups = []
    for origin in ORIGINS:
        own_lots = [lot for lot in lots if lot.transaction.origin == origin]
        if own_lots:
            result = calc.compute_asset([lot.result for lot in own_lots if lot.result])
            groups.append(OriginGroupView(origin, own_lots, result))
    return groups


# ---- filter by origin -------------------------------------------------------


def _build_table(positions: list[PositionView], origin: str | None) -> PositionsTableView:
    if origin is not None:
        positions = _positions_of_origin(positions, origin)
    totals = calc.compute_portfolio([position.result for position in positions])
    return PositionsTableView(origin, positions, totals)


def _positions_of_origin(positions: list[PositionView], origin: str) -> list[PositionView]:
    """The same rows reduced to the lots of one origin; rows without any are left out."""
    reduced = []
    for position in positions:
        lots = [lot for lot in position.lots if lot.transaction.origin == origin]
        if lots:
            result = calc.compute_asset([lot.result for lot in lots])
            reduced.append(replace(position, lots=lots, result=result, costs=None, progress=None))
    reduced.sort(key=lambda position: position.result.value_eur, reverse=True)
    return reduced


# ---- allocation (donut data) -----------------------------------------------


def _build_allocations(positions: list[PositionView]) -> dict[str, list[AllocationSlice]]:
    if not positions:
        return {}
    total = sum(position.result.value_eur for position in positions)
    return {
        "asset": _slices_by_asset(positions, total),
        "type": _slices_by_type(positions, total),
        "currency": _slices_by_currency(positions, total),
    }


def _build_parts(
    envelope: Envelope | None,
    positions: list[PositionView],
    sales: list[SaleView],
    bar: list[EnvelopeValue],
) -> list[curves.Part]:
    """What "Détailler" splits the curve into: the portfolio by Envelope, an Envelope by
    Asset. The largest ones have the colours of "Par actif"; what is worth nothing any more
    is always in "Autres". Empty when there is nothing to tell apart."""
    held: list[tuple[str, tuple[int | None, int | None]]]
    sold: list[tuple[int | None, int | None]]
    if envelope is None:
        held_ids = {e.id for position in positions for e in position.envelopes}
        held = [(e.envelope.name, (e.envelope.id, None)) for e in bar if e.envelope.id in held_ids]
        # An Envelope that only has Income never held anything: no curve.
        sold_ids = {sale.transaction.envelope_id for sale in sales} - held_ids
        sold = [(e.envelope.id, None) for e in bar if e.envelope.id in sold_ids]
    else:
        held = [(p.label, (envelope.id, p.asset.id)) for p in positions]
        held_ids = {position.asset.id for position in positions}
        sold_ids = {sale.transaction.asset_id for sale in sales} - held_ids
        sold = [(envelope.id, asset_id) for asset_id in sorted(sold_ids)]

    parts = [
        curves.Part(label, slot, [member])
        for slot, (label, member) in enumerate(held[:MAX_NAMED_PARTS], start=1)
    ]
    others = [member for _label, member in held[MAX_NAMED_PARTS:]] + sold
    if others:
        label = t("Autres ({count})", count=len(others))
        parts.append(curves.Part(label, OTHER_SLICE_COLOR, others, sold_count=len(sold)))
    return parts if len(parts) > 1 else []


def _slices_by_asset(positions: list[PositionView], total: float) -> list[AllocationSlice]:
    """Largest holdings first (positions are already sorted by value)."""
    ranked = [(position.label, position.result.value_eur) for position in positions]
    return _ranked_slices(ranked, total)


def _slices_by_type(positions: list[PositionView], total: float) -> list[AllocationSlice]:
    """Fixed order and colours: an asset type keeps its colour whatever its weight."""
    slices = []
    for slot, (asset_type, label) in enumerate(ASSET_TYPE_LABELS.items(), start=1):
        value = sum(p.result.value_eur for p in positions if p.asset.asset_type == asset_type)
        if value > 0:
            slices.append(_slice(t(label), value, total, slot))
    return slices


def _slices_by_currency(positions: list[PositionView], total: float) -> list[AllocationSlice]:
    """EUR first, then the other currencies by decreasing weight."""
    by_currency: dict[str, float] = {}
    for position in positions:
        currency = position.asset.currency
        by_currency[currency] = by_currency.get(currency, 0.0) + position.result.value_eur
    ranked = sorted(by_currency.items(), key=lambda item: (item[0] != EUR, -item[1]))
    return _ranked_slices(ranked, total)


def _ranked_slices(ranked: list[tuple[str, float]], total: float) -> list[AllocationSlice]:
    """(label, value) in display order: the first six named, the rest folded into "Autres"."""
    named, others = ranked[:MAX_NAMED_SLICES], ranked[MAX_NAMED_SLICES:]
    slices = [
        _slice(label, value, total, slot) for slot, (label, value) in enumerate(named, start=1)
    ]
    if others:
        others_value = sum(value for _label, value in others)
        label = t("Autres ({count})", count=len(others))
        slices.append(_slice(label, others_value, total, OTHER_SLICE_COLOR))
    return slices


def _slice(label: str, value_eur: float, total: float, color_slot: int) -> AllocationSlice:
    return AllocationSlice(
        label=label,
        value_eur=value_eur,
        share=calc.safe_ratio(value_eur, total),
        color_slot=color_slot,
    )
