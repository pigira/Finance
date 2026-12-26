"""The value of a selection over time and its Period gains, from the stored prices and rates
(no provider here: backfill.py fetches what is missing)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc, gains
from app.calc import EUR
from app.config import Settings
from app.models import Asset, FxRate, Income, PriceHistory, ShareSplitEvent, Transaction
from app.providers.base import ShareSplit
from app.services import backfill, history, pricing
from app.splits import Close, Trade, match_quantities
from app.timeutil import local_today

PERIOD_LABELS = {
    "1w": "1S",
    "1m": "1M",
    "3m": "3M",
    "ytd": "YTD",
    "1y": "1A",
    "5y": "5A",
    "all": "Depuis l'achat",
}
# Name of the Period gain, by code of Period.
GAIN_LABELS = {
    "1w": "Gain 1 semaine",
    "1m": "Gain 1 mois",
    "3m": "Gain 3 mois",
    "ytd": "Gain YTD",
    "1y": "Gain 1 an",
    "5y": "Gain 5 ans",
    "all": "Gain depuis l'achat",
}


@dataclass(frozen=True)
class Current:
    """What the page values an Asset at: the curve must end there."""

    price: float  # in the asset currency
    fx_rate: float


@dataclass(frozen=True)
class Period:
    code: str
    label: str
    start: date


@dataclass(frozen=True)
class Part:
    """What one curve of "Détailler" is about: an Envelope, an Asset, or several ("Autres")."""

    label: str
    color_slot: int  # as in the allocation
    members: list[tuple[int | None, int | None]]  # (envelope_id, asset_id), as for `curve`
    sold_count: int = 0  # how many of the members have no open Position left


@dataclass(frozen=True)
class PartCurve(gains.PartCurve):
    label: str
    color_slot: int
    sold_count: int


@dataclass(frozen=True)
class CurveView:
    points: list[gains.HistoryPoint]  # from the first purchase to today
    periods: list[Period]
    # By code of Period: what was gained from its start to each of its points.
    gains: dict[str, list[gains.PeriodGain]]
    parts: list[PartCurve]  # one level down; at every point they add up to the selection
    # Up to this day, some price or rate is an estimate: no quote is known. None: never.
    estimated_until: date | None
    is_loading: bool  # some past price or rate is being fetched
    failed: list[str]  # the Assets and FX rates whose last fetch failed, by name
    # False as long as a history has never been fetched: a curve would be all estimates,
    # and change a few seconds later.
    is_ready: bool

    @property
    def has_income(self) -> bool:
        return any(point.income_eur for point in self.points)

    @property
    def data(self) -> dict[str, object]:
        """Embedded as JSON for app.js. The Total gain is worked out from these amounts there:
        rounded to the cent here, it could differ by one from the key figure."""
        return {
            "points": [
                [
                    point.day.isoformat(),
                    round(point.value_eur, 4),
                    round(point.contributions_eur, 4),
                    round(point.income_eur, 4),
                    round(point.reinvested_eur, 4),
                ]
                for point in self.points
            ],
            "periods": {period.code: period.start.isoformat() for period in self.periods},
            "gains": {
                code: [[round(gain.gain_eur, 4), gain.performance] for gain in gains]
                for code, gains in self.gains.items()
            },
            "parts": [
                {
                    "label": part.label,
                    "color": part.color_slot,
                    "first": part.first.isoformat(),
                    "points": [
                        [round(point.value_eur, 4), round(point.contributions_eur, 4)]
                        for point in part.points
                    ],
                    "performances": {
                        code: [None if ratio is None else round(ratio, 6) for ratio in ratios]
                        for code, ratios in part.performances.items()
                    },
                }
                for part in self.parts
            ],
            "estimatedUntil": self.estimated_until.isoformat() if self.estimated_until else None,
        }


@dataclass(frozen=True)
class Progress:
    """What a selection gained over each Period."""

    gains: dict[str, gains.PeriodGain]  # by code of Period
    estimated: frozenset[str]  # the Periods whose starting value is an estimate
    is_ready: bool  # as for the curve


@dataclass(frozen=True)
class _Selected:
    """A selection: what it holds or held, and what is known of its past."""

    assets: list[Asset]  # empty: it only has Income
    holdings: gains.Holdings
    known_days: set[date]  # with a stored price or rate, while the Asset was held
    estimated_until: date | None
    gaps: list[backfill.Gap]

    @property
    def is_ready(self) -> bool:
        return not any(gap.is_first and gap.key not in backfill.failures for gap in self.gaps)


class Histories:
    """The past of the whole portfolio, read once: the curve and the Period gains of any
    selection come from it."""

    def __init__(
        self,
        session: Session,
        settings: Settings,
        now: datetime,
        current: dict[int, Current],
        income: Sequence[Income],
    ) -> None:
        """`current`: by id of Asset, for those still held. `income`: all of it."""
        self._income = income
        self._today = local_today(settings.display_timezone, now)
        self._current = current
        self._assets = list(backfill.traded_assets(session).values())
        self._prices = _stored_prices(session, self._assets)
        self._rates = _stored_rates(session, self._assets)
        self._gaps = backfill.find_gaps(session, settings, now)
        # From all the purchases and Sales of the Asset, whatever is selected: a price
        # estimated from them must be the same in an Envelope and in the whole portfolio.
        self._known = {asset.id: self._known_values(asset) for asset in self._assets}

    def curve(
        self, *, envelope_id: int | None, asset_id: int | None, parts: Sequence[Part] = ()
    ) -> CurveView | None:
        """Of everything, of one Envelope or of one Asset (in that Envelope, or in all of
        them). None without any transaction. `parts` splits it: together they must hold all
        of its Positions, each once."""
        selected = self._select(envelope_id, asset_id)
        if selected is None:
            return None
        curve = selected.holdings.curve(
            selected.known_days, [self._holdings_of(part.members) for part in parts]
        )
        if curve is None:
            return None
        return CurveView(
            points=curve.points,
            periods=[
                Period(code, PERIOD_LABELS[code], start)
                for code, start in selected.holdings.starts.items()
            ],
            gains=curve.gains,
            parts=[
                PartCurve(
                    label=part.label,
                    color_slot=part.color_slot,
                    sold_count=part.sold_count,
                    first=split.first,
                    points=split.points,
                    performances=split.performances,
                )
                for part, split in zip(parts, curve.parts, strict=True)
            ],
            estimated_until=selected.estimated_until,
            is_loading=bool(selected.gaps),
            failed=_failed(selected.assets),
            is_ready=selected.is_ready,
        )

    def progress(self, *, envelope_id: int | None, asset_id: int | None) -> Progress | None:
        """Same selections as `curve`, whose points it does not need all. None without any
        transaction nor Income."""
        selected = self._select(envelope_id, asset_id)
        if selected is None:
            return None
        first, until = selected.holdings.first, selected.estimated_until
        return Progress(
            gains=selected.holdings.gains(),
            # Before the first purchase, the starting value is zero: no estimate.
            estimated=frozenset(
                code
                for code, start in selected.holdings.starts.items()
                if until and first <= start < until
            ),
            is_ready=selected.is_ready,
        )

    def _holdings_of(self, members: Iterable[tuple[int | None, int | None]]) -> gains.Holdings:
        """Several (envelope_id, asset_id) as one group."""
        selected = [self._select(*member) for member in members]
        holdings = [member.holdings for member in selected if member is not None]
        return gains.Holdings(
            positions=[position for held in holdings for position in held.positions],
            income=[row for held in holdings for row in held.income],
            today=self._today,
        )

    def _income_of(
        self, envelope_id: int | None, asset_id: int | None
    ) -> list[gains.ReceivedIncome]:
        return [
            gains.ReceivedIncome(row.pay_date, row.net_eur, linked_lot=row.lot_id)
            for row in self._income
            if envelope_id in (None, row.envelope_id) and asset_id in (None, row.asset_id)
        ]

    def _select(self, envelope_id: int | None, asset_id: int | None) -> _Selected | None:
        assets: list[Asset] = []
        positions: list[gains.PositionHistory] = []
        estimated_until: list[date] = []
        known_days: set[date] = set()
        for asset in self._assets:
            rows = [row for row in asset.transactions if envelope_id in (None, row.envelope_id)]
            if not rows or asset_id not in (None, asset.id):
                continue
            assets.append(asset)
            now_worth = self._current.get(asset.id)
            histories = _by_envelope(rows, now_worth.fx_rate if now_worth else 1.0)
            is_held = any(calc.allocate(movements).open_lots for movements in histories)

            own_days = {row.trade_date for row in rows}
            first, last = min(own_days), self._today if is_held else max(own_days)
            own_prices = self._prices.get(asset.id, [])
            own_rates = self._rates.get(asset.currency, []) if asset.currency != EUR else None

            quoted = [day for day, _price, is_typed in own_prices if not is_typed]
            if not pricing.has_api_price(asset):
                estimated_until.append(last)
            else:
                estimated_until += _estimated_until(quoted, first, last)
            if own_rates is not None:
                estimated_until += _estimated_until([day for day, _rate in own_rates], first, last)

            prices, rates = self._known[asset.id]
            positions += [
                gains.PositionHistory(movements, prices, rates) for movements in histories
            ]
            days = {day for day, _price, _typed in own_prices} | {day for day, _ in own_rates or []}
            known_days |= {day for day in days if first <= day <= last}
        income = self._income_of(envelope_id, asset_id)
        if not assets and not income:
            return None
        keys = {("price", asset.id) for asset in assets}
        keys |= {("fx", asset.currency) for asset in assets}
        keys |= {("split", asset.id) for asset in assets}
        return _Selected(
            assets,
            gains.Holdings(positions, income, self._today),
            known_days,
            max(estimated_until, default=None),
            [gap for gap in self._gaps if gap.key in keys],
        )

    def _known_values(self, asset: Asset) -> tuple[calc.KnownValues, calc.KnownValues | None]:
        """The prices and the FX rates of an Asset over time."""
        now_worth = self._current.get(asset.id)
        prices = _known_prices(asset, self._prices.get(asset.id, []), now_worth, self._today)
        if asset.currency == EUR:
            return prices, None
        rates = self._rates.get(asset.currency, [])
        return prices, _known_rates(asset, rates, now_worth, self._today)


def _failed(assets: Iterable[Asset]) -> list[str]:
    # With the ticker: the same security may be there under two listings.
    names = {("price", asset.id): f"{asset.name}, {asset.ticker}" for asset in assets}
    names |= {("split", asset.id): names["price", asset.id] for asset in assets}
    names |= {("fx", asset.currency): f"taux EUR/{asset.currency}" for asset in assets}
    return list(dict.fromkeys(name for key, name in names.items() if key in backfill.failures))


def _by_envelope(
    transactions: list[Transaction], fallback_rate: float
) -> list[list[calc.Movement]]:
    by_envelope: dict[int, list[Transaction]] = {}
    for row in transactions:
        by_envelope.setdefault(row.envelope_id, []).append(row)
    return [history.movements(rows, fallback_rate) for rows in by_envelope.values()]


def _estimated_until(quoted: Sequence[date], first: date, last: date) -> list[date]:
    """The last day without a quote since the `first` purchase; empty when there is none."""
    if not quoted:
        return [last]
    if min(quoted) <= first + backfill.LONGEST_CLOSURE:
        return []
    return [min(min(quoted), last)]


# ---- stored prices and rates ----------------------------------------------------


def _stored_prices(
    session: Session, assets: Iterable[Asset]
) -> dict[int, list[tuple[date, float, bool]]]:
    """(day, price in the asset currency, whether it was typed) by Asset, oldest first. Around
    a split, the prices are in the unit of the quantities (app/splits.py)."""
    by_id = {asset.id: asset for asset in assets}
    statement = (
        select(
            PriceHistory.asset_id,
            PriceHistory.price_date,
            PriceHistory.price,
            PriceHistory.source,
            PriceHistory.fetched_at,
        )
        .where(PriceHistory.asset_id.in_(by_id))
        .order_by(PriceHistory.price_date)
    )
    stored: dict[int, list[tuple[date, float, bool]]] = {}
    closes: dict[int, list[Close]] = {}
    for asset_id, day, price, source, fetched_at in session.execute(statement):
        is_typed = source == "manual"
        price *= by_id[asset_id].price_scale
        stored.setdefault(asset_id, []).append((day, price, is_typed))
        # A typed price is that of its day, whenever it was typed.
        read_on = day if is_typed else fetched_at.date()
        closes.setdefault(asset_id, []).append(Close(day, price, read_on))

    for asset_id, splits in _stored_splits(session).items():
        if asset_id in stored:
            prices = match_quantities(closes[asset_id], splits, market_prices(by_id[asset_id]))
            stored[asset_id] = [
                (day, price, is_typed)
                for (day, _, is_typed), price in zip(stored[asset_id], prices, strict=True)
            ]
    return stored


def _stored_splits(session: Session) -> dict[int, list[ShareSplit]]:
    splits: dict[int, list[ShareSplit]] = {}
    for row in session.scalars(select(ShareSplitEvent).order_by(ShareSplitEvent.ex_date)):
        splits.setdefault(row.asset_id, []).append(ShareSplit(row.ex_date, row.ratio))
    return splits


def market_prices(asset: Asset) -> list[Trade]:
    """What the purchases and Sales say of the price of their day. Without its Market price, an
    ESPP or DRIP purchase was often paid below it."""
    return [
        Trade(
            row.trade_date,
            row.market_price or row.unit_price,
            may_be_discounted=row.origin in ("espp", "drip") and not row.market_price,
        )
        for row in asset.transactions
    ]


def _stored_rates(session: Session, assets: Iterable[Asset]) -> dict[str, list[tuple[date, float]]]:
    statement = (
        select(FxRate.currency, FxRate.rate_date, FxRate.rate)
        .where(FxRate.currency.in_({asset.currency for asset in assets}))
        .order_by(FxRate.rate_date)
    )
    stored: dict[str, list[tuple[date, float]]] = {}
    for currency, day, rate in session.execute(statement):
        stored.setdefault(currency, []).append((day, rate))
    return stored


def _known_prices(
    asset: Asset,
    stored: list[tuple[date, float, bool]],
    now_worth: Current | None,
    today: date,
) -> calc.KnownValues:
    """Today is always what the page shows as "Dernier cours", however old it is."""
    is_quoted = pricing.has_api_price(asset)
    quoted = {day: price for day, price, is_typed in stored if not is_typed and day < today}
    others = {row.trade_date: row.market_price or row.unit_price for row in asset.transactions}
    others |= {day: price for day, price, is_typed in stored if is_typed and day < today}
    if now_worth is not None:
        (quoted if is_quoted else others)[today] = now_worth.price
    return calc.KnownValues(sorted(quoted.items()), sorted(others.items()), is_quoted)


def _known_rates(
    asset: Asset,
    stored: list[tuple[date, float]],
    now_worth: Current | None,
    today: date,
) -> calc.KnownValues:
    published = {day: rate for day, rate in stored if day < today}
    others = {row.trade_date: row.fx_rate for row in asset.transactions if row.fx_rate}
    if now_worth is not None:
        published[today] = now_worth.fx_rate
    return calc.KnownValues(sorted(published.items()), sorted(others.items()))
