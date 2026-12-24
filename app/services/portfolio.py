"""Builds everything the portfolio page shows, from the database and calc.py.

This module only reads the cache tables: it never calls a provider, so
rendering the page stays fast and cannot fail because of the network.
"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc
from app.calc import EUR
from app.config import Settings
from app.formatting import format_date, format_datetime
from app.models import ORIGINS, Asset, Envelope, FxRate, PriceHistory, Transaction
from app.services import envelopes, history, pricing
from app.services.fx import rate_reference_time
from app.timeutil import local_today, utc_now

ASSET_TYPE_LABELS = {"etf": "ETF", "stock": "Actions", "fund": "Fonds"}
ORIGIN_LABELS = {"standard": "Standard", "espp": "ESPP", "rsu": "RSU", "drip": "DRIP"}

# The donut shows at most this many named slices; the rest is folded into
# "Autres". Six is the largest count whose neighbouring colours all stay
# distinguishable, including for colour-blind readers (see DECISIONS.md).
MAX_NAMED_SLICES = 6
OTHER_SLICE_COLOR = 0  # colour slot of the neutral "Autres" slice


@dataclass(frozen=True)
class LotView:
    """A Lot not sold in full."""

    transaction: Transaction  # as entered: its quantity is the original one
    result: calc.LotResult  # on the remaining quantity


@dataclass(frozen=True)
class OriginGroupView:
    """The lots of one row that share an origin, with their subtotal."""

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
    def origin_groups(self) -> list[OriginGroupView]:
        """Its lots by origin, in the order of ORIGINS."""
        groups = []
        for origin in ORIGINS:
            lots = [lot for lot in self.lots if lot.transaction.origin == origin]
            if lots:
                result = calc.compute_asset([lot.result for lot in lots])
                groups.append(OriginGroupView(origin, lots, result))
        return groups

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
        return sorted(unique.values(), key=lambda envelope: envelope.name)


@dataclass
class EnvelopeGroupView:
    """The Positions held in one Envelope ("Par compte" view), with their subtotals."""

    envelope: Envelope
    positions: list[PositionView]
    totals: calc.PortfolioResult
    costs: calc.CostEstimate | None  # None when reduced to one origin

    @property
    def envelopes_without_exit_tax(self) -> list[str]:
        return [] if envelopes.has_exit_tax(self.envelope) else [self.envelope.name]


@dataclass(frozen=True)
class SaleView:
    transaction: Transaction
    result: calc.SaleResult

    @property
    def is_foreign(self) -> bool:
        return self.transaction.asset.currency != EUR


@dataclass(frozen=True)
class EnvelopeSalesView:
    """The Sales made in one Envelope ("Par compte" view)."""

    envelope: Envelope
    sales: list[SaleView]

    @property
    def totals(self) -> calc.RealizedResult:
        return calc.compute_realized([sale.result for sale in self.sales])

    @property
    def has_foreign_sale(self) -> bool:
        return any(sale.is_foreign for sale in self.sales)


@dataclass(frozen=True)
class AllocationSlice:
    label: str
    value_eur: float
    share: float  # between 0 and 1
    color_slot: int  # 1..8 = categorical palette, 0 = neutral "Autres"


@dataclass
class PositionsTableView:
    """What the positions table lists: everything, or only the lots of one origin.
    The KPIs and the donuts always describe the whole portfolio."""

    origin: str | None  # None: no filter
    positions: list[PositionView]  # "Par actif"
    envelope_groups: list[EnvelopeGroupView]  # "Par compte"
    totals: calc.PortfolioResult


@dataclass
class PortfolioView:
    consolidated_positions: list[PositionView]  # one per Asset ("Par actif" view)
    envelope_groups: list[EnvelopeGroupView]
    totals: calc.PortfolioResult
    costs: calc.CostEstimate
    allocations: dict[str, list[AllocationSlice]]
    table: PositionsTableView
    # Every Sale, most recent first, Closed positions included. The origin filter leaves
    # them alone: FIFO ignores the Origin, so a Sale has none.
    sales: list[SaleView]
    realized: calc.RealizedResult
    total_performance: calc.TotalPerformance
    last_refresh_at: datetime | None
    refresh_is_due: bool

    @property
    def is_empty(self) -> bool:
        """No transaction at all: a Closed position always has a Sale."""
        return not self.consolidated_positions and not self.sales

    @property
    def sales_by_envelope(self) -> list[EnvelopeSalesView]:
        """In the order of the positions table, then the Envelopes left without a Position."""
        by_envelope: dict[Envelope, list[SaleView]] = {}
        for sale in self.sales:
            by_envelope.setdefault(sale.transaction.envelope, []).append(sale)
        held = [group.envelope for group in self.envelope_groups]
        emptied = sorted(set(by_envelope) - set(held), key=lambda envelope: envelope.name)
        return [
            EnvelopeSalesView(envelope, by_envelope[envelope])
            for envelope in held + emptied
            if envelope in by_envelope
        ]

    @property
    def envelopes_without_exit_tax(self) -> list[str]:
        return sorted(
            name for group in self.envelope_groups for name in group.envelopes_without_exit_tax
        )

    @property
    def has_foreign(self) -> bool:
        """Whether an open Position has an FX effect."""
        return any(position.is_foreign for position in self.consolidated_positions)

    @property
    def has_foreign_sale(self) -> bool:
        return any(sale.is_foreign for sale in self.sales)

    @property
    def allocation_data(self) -> dict[str, list[dict[str, object]]]:
        """The allocations as plain dicts, embedded as JSON for the donut chart."""
        return {key: [asdict(item) for item in slices] for key, slices in self.allocations.items()}


def build_portfolio(
    session: Session,
    settings: Settings,
    now: datetime | None = None,
    origin: str | None = None,
) -> PortfolioView:
    """`origin` reduces the positions table to the lots of that origin."""
    now = now or utc_now()
    prices = pricing.latest_prices(session)
    rates = pricing.latest_fx_rates(session)

    assets = pricing.held_assets(session)

    positions = [
        _build_position(
            asset,
            _distinct_label(asset, assets),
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

    totals = calc.compute_portfolio([position.result for position in positions])
    table = PositionsTableView(origin, positions, groups, totals)
    sales = _all_sales(session, rates)
    realized = calc.compute_realized([sale.result for sale in sales])
    return PortfolioView(
        consolidated_positions=positions,
        envelope_groups=groups,
        totals=totals,
        costs=calc.add_up_costs([group.costs for group in groups]),
        allocations=_build_allocations(positions, groups),
        table=table if origin is None else _only_origin(table, origin),
        sales=sales,
        realized=realized,
        total_performance=calc.compute_total_performance(totals, realized),
        last_refresh_at=_last_refresh_at(prices, rates, settings.display_timezone),
        refresh_is_due=pricing.refresh_is_due(session, settings, now),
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


def _distinct_label(asset: Asset, assets: Sequence[Asset]) -> str:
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
        open_quantities=sorted(quantities.items(), key=lambda item: item[0].name),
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
            warnings.append("Aucun cours disponible : valorisé au dernier prix d'achat")
        # unit_price is in the asset currency; a raw price is in the quoted unit.
        raw_price = latest_lot.unit_price / asset.price_scale
    else:
        raw_price = price_row.price
        # A manual price is as fresh as its owner wants it to be: never flagged.
        if not asset.manual_price and now - price_row.fetched_at > stale_after:
            when = format_datetime(price_row.fetched_at, settings.display_timezone)
            warnings.append(f"Cours du {when} (plus de {settings.stale_after_hours} h)")

    failure = pricing.price_failures.get(asset.id)
    if failure is not None and not asset.manual_price:
        warnings.append(f"Échec de la dernière mise à jour : {failure.message}")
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
        warnings.append(f"Taux {pair} indisponible : taux du dernier achat utilisé")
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
            warnings.append(f"Taux {pair} du {when} (plus de {settings.stale_after_hours} h)")

    failure = pricing.fx_failures.get(asset.currency)
    if failure is not None:
        warnings.append(f"Échec de la mise à jour du taux {pair} : {failure.message}")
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


# ---- positions by envelope ("Par compte") -------------------------------------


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


# ---- filter by origin -------------------------------------------------------


def _only_origin(table: PositionsTableView, origin: str) -> PositionsTableView:
    positions = _positions_of_origin(table.positions, origin)
    groups = []
    for group in table.envelope_groups:
        kept = _positions_of_origin(group.positions, origin)
        if kept:
            totals = calc.compute_portfolio([position.result for position in kept])
            groups.append(EnvelopeGroupView(group.envelope, kept, totals, costs=None))
    groups.sort(key=lambda group: group.totals.value_eur, reverse=True)
    totals = calc.compute_portfolio([position.result for position in positions])
    return PositionsTableView(origin, positions, groups, totals)


def _positions_of_origin(positions: list[PositionView], origin: str) -> list[PositionView]:
    """The same rows reduced to the lots of one origin; rows without any are left out."""
    reduced = []
    for position in positions:
        lots = [lot for lot in position.lots if lot.transaction.origin == origin]
        if lots:
            result = calc.compute_asset([lot.result for lot in lots])
            reduced.append(replace(position, lots=lots, result=result, costs=None))
    reduced.sort(key=lambda position: position.result.value_eur, reverse=True)
    return reduced


# ---- allocation (donut data) -----------------------------------------------


def _build_allocations(
    positions: list[PositionView], groups: list[EnvelopeGroupView]
) -> dict[str, list[AllocationSlice]]:
    total = sum(position.result.value_eur for position in positions)
    return {
        "asset": _slices_by_asset(positions, total),
        "type": _slices_by_type(positions, total),
        "currency": _slices_by_currency(positions, total),
        "envelope": _slices_by_envelope(groups, total),
    }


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
            slices.append(_slice(label, value, total, slot))
    return slices


def _slices_by_currency(positions: list[PositionView], total: float) -> list[AllocationSlice]:
    """EUR first, then the other currencies by decreasing weight."""
    by_currency: dict[str, float] = {}
    for position in positions:
        currency = position.asset.currency
        by_currency[currency] = by_currency.get(currency, 0.0) + position.result.value_eur
    ranked = sorted(by_currency.items(), key=lambda item: (item[0] != EUR, -item[1]))
    return _ranked_slices(ranked, total)


def _slices_by_envelope(groups: list[EnvelopeGroupView], total: float) -> list[AllocationSlice]:
    """Largest Envelope first (groups are already sorted by value)."""
    ranked = [(group.envelope.name, group.totals.value_eur) for group in groups]
    return _ranked_slices(ranked, total)


def _ranked_slices(ranked: list[tuple[str, float]], total: float) -> list[AllocationSlice]:
    """(label, value) in display order: the first six named, the rest folded into "Autres"."""
    named, others = ranked[:MAX_NAMED_SLICES], ranked[MAX_NAMED_SLICES:]
    slices = [
        _slice(label, value, total, slot) for slot, (label, value) in enumerate(named, start=1)
    ]
    if others:
        others_value = sum(value for _label, value in others)
        slices.append(_slice(f"Autres ({len(others)})", others_value, total, OTHER_SLICE_COLOR))
    return slices


def _slice(label: str, value_eur: float, total: float, color_slot: int) -> AllocationSlice:
    return AllocationSlice(
        label=label,
        value_eur=value_eur,
        share=calc.safe_ratio(value_eur, total),
        color_slot=color_slot,
    )
