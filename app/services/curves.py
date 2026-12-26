"""The value of a selection over time and its Period gains, from the stored prices and rates
(no provider here: backfill.py fetches what is missing)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc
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
class PartCurve:
    label: str
    color_slot: int
    sold_count: int
    first: date  # its first purchase
    points: list[calc.HistoryPoint]  # on the same days as the whole selection
    # By code of Period, for each of its points: the Period performance of these members as
    # one group. 0 the day before the first purchase, None before that.
    performances: dict[str, list[float | None]]


@dataclass(frozen=True)
class CurveView:
    points: list[calc.HistoryPoint]  # from the first purchase to today
    periods: list[Period]
    # By code of Period: what was gained from its start to each of its points.
    gains: dict[str, list[calc.PeriodGain]]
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

    gains: dict[str, calc.PeriodGain]  # by code of Period
    estimated: frozenset[str]  # the Periods whose starting value is an estimate
    is_ready: bool  # as for the curve


@dataclass(frozen=True)
class _Selected:
    """The Positions of a selection, Closed ones included, and its Income."""

    assets: list[Asset]  # empty: it only has Income
    positions: list[calc.PositionHistory]
    trade_days: set[date]
    income: calc.Series  # all that was received so far, at each payment date
    known_days: set[date]  # with a stored price or rate, while the Asset was held
    estimated_until: date | None
    gaps: list[backfill.Gap]

    @property
    def first(self) -> date:
        """The first purchase; without any, the first Income."""
        return min(self.trade_days or (day for day, _total in self.income))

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
        self._linked_lots = {row.lot_id for row in income if row.lot_id is not None}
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
        if selected is None or not selected.assets:
            return None
        first = selected.first
        starts = calc.period_starts(self._today, first)
        # And the day before: the step made by a purchase, a Sale or an Income must not look
        # like a slope.
        trade_days = selected.trade_days | {day for day, _total in selected.income}
        also = trade_days | {day - timedelta(days=1) for day in trade_days} | set(starts.values())
        days = calc.days_to_keep(
            (
                day
                for day in selected.known_days | also | {self._today}
                if self._is_covered(day, first)
            ),
            self._today,
            also=also,
        )
        points = calc.value_history(selected.positions, days, selected.income)
        return CurveView(
            points=points,
            periods=[Period(code, PERIOD_LABELS[code], start) for code, start in starts.items()],
            gains=self._gains(selected.income, points, starts),
            parts=[self._part_curve(part, days, starts) for part in parts],
            estimated_until=selected.estimated_until,
            is_loading=bool(selected.gaps),
            failed=_failed(selected.assets),
            is_ready=selected.is_ready,
        )

    def _part_curve(self, part: Part, days: Sequence[date], starts: dict[str, date]) -> PartCurve:
        """`days` and `starts`: those of the whole selection."""
        members = [self._select(*member) for member in part.members]
        positions = [p for member in members for p in member.positions]
        income = self._income_of(part.members)
        points = calc.value_history(positions, days, income)
        first = min(day for member in members for day in member.trade_days)
        day_before = first - timedelta(days=1)
        # From its own first purchase, like the figure of its row: its last point is that figure.
        own_points = [point for point in points if point.day >= first]
        own_starts = {code: max(start, day_before) for code, start in starts.items()}
        gains_by_code = self._gains(income, own_points, own_starts)
        performances: dict[str, list[float | None]] = {}
        for code, start in starts.items():
            gains = gains_by_code[code]
            known: dict[date, float | None] = {day_before: 0.0}
            known |= {gain.day: gain.performance for gain in gains}
            performances[code] = [known.get(day) for day in days if day >= start]
        return PartCurve(
            label=part.label,
            color_slot=part.color_slot,
            sold_count=part.sold_count,
            first=first,
            points=points,
            performances=performances,
        )

    def progress(self, *, envelope_id: int | None, asset_id: int | None) -> Progress | None:
        """Same selections as `curve`, whose points it does not need all. None without any
        transaction nor Income."""
        selected = self._select(envelope_id, asset_id)
        if selected is None:
            return None
        first = selected.first
        starts = calc.period_starts(self._today, first)
        days = selected.trade_days | set(starts.values()) | {self._today}
        points = calc.value_history(
            selected.positions,
            sorted(day for day in days if self._is_covered(day, first)),
            selected.income,
        )
        until = selected.estimated_until
        return Progress(
            gains={
                code: gains[-1]
                for code, gains in self._gains(selected.income, points, starts).items()
            },
            # Before the first purchase, the starting value is zero: no estimate.
            estimated=frozenset(
                code for code, start in starts.items() if until and first <= start < until
            ),
            is_ready=selected.is_ready,
        )

    def _gains(
        self, income: calc.Series, points: Sequence[calc.HistoryPoint], starts: dict[str, date]
    ) -> dict[str, list[calc.PeriodGain]]:
        """By code of Period. `income`: the one counted in `points`."""
        before = calc.income_before_periods(income, self._today)
        return {
            code: calc.period_gains(points, start, before[code]) for code, start in starts.items()
        }

    def _income_of(self, members: Iterable[tuple[int | None, int | None]]) -> calc.Series:
        """All that these (envelope_id, asset_id) received so far, at each payment date."""
        return calc.running_total(
            (row.pay_date, row.net_eur)
            for envelope_id, asset_id in members
            for row in self._income
            if envelope_id in (None, row.envelope_id) and asset_id in (None, row.asset_id)
        )

    def _is_covered(self, day: date, first: date) -> bool:
        return first <= day <= self._today

    def _select(self, envelope_id: int | None, asset_id: int | None) -> _Selected | None:
        assets: list[Asset] = []
        positions: list[calc.PositionHistory] = []
        estimated_until: list[date] = []
        trade_days: set[date] = set()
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
                calc.PositionHistory(movements, prices, rates, self._linked_lots)
                for movements in histories
            ]
            trade_days |= own_days
            days = {day for day, _price, _typed in own_prices} | {day for day, _ in own_rates or []}
            known_days |= {day for day in days if first <= day <= last}
        income = self._income_of([(envelope_id, asset_id)])
        if not assets and not income:
            return None
        keys = {("price", asset.id) for asset in assets}
        keys |= {("fx", asset.currency) for asset in assets}
        keys |= {("split", asset.id) for asset in assets}
        return _Selected(
            assets,
            positions,
            trade_days,
            income,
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
