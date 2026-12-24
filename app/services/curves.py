"""The value of a selection over time, from the stored prices and rates (no provider here:
backfill.py fetches what is missing)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc
from app.calc import EUR
from app.config import Settings
from app.models import Asset, FxRate, PriceHistory, Transaction
from app.services import backfill, history, pricing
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
class CurveView:
    points: list[calc.HistoryPoint]  # from the first purchase to today
    periods: list[Period]
    # Up to this day, some price or rate is an estimate: no quote is known. None: never.
    estimated_until: date | None
    is_loading: bool  # some past price or rate is being fetched
    failed: list[str]  # the Assets and FX rates whose last fetch failed, by name
    # False as long as a history has never been fetched: a curve would be all estimates,
    # and change a few seconds later.
    is_ready: bool

    @property
    def data(self) -> dict[str, object]:
        """Embedded as JSON for app.js."""
        return {
            "points": [
                [
                    point.day.isoformat(),
                    round(point.value_eur, 2),
                    round(point.contributions_eur, 2),
                ]
                for point in self.points
            ],
            "periods": {period.code: period.start.isoformat() for period in self.periods},
            "estimatedUntil": self.estimated_until.isoformat() if self.estimated_until else None,
        }


def build_curve(
    session: Session,
    settings: Settings,
    now: datetime,
    *,
    envelope_id: int | None,
    asset_id: int | None,
    current: dict[int, Current],
) -> CurveView | None:
    """The curve of everything, of one Envelope or of one Asset (in that Envelope, or in all
    of them), Closed positions included. `current`: by id of Asset, for those still held."""
    today = local_today(settings.display_timezone, now)
    selected: dict[Asset, list[Transaction]] = {}
    for asset in backfill.traded_assets(session).values():
        rows = [row for row in asset.transactions if envelope_id in (None, row.envelope_id)]
        if rows and asset_id in (None, asset.id):
            selected[asset] = rows
    if not selected:
        return None

    prices = _stored_prices(session, selected)
    rates = _stored_rates(session, selected)
    positions: list[calc.PositionHistory] = []
    estimated_until: list[date] = []
    trade_days: set[date] = set()
    known_days: set[date] = set()
    for asset, transactions in selected.items():
        now_worth = current.get(asset.id)
        histories = _by_envelope(transactions, now_worth.fx_rate if now_worth else 1.0)
        is_held = any(calc.allocate(movements).open_lots for movements in histories)

        own_days = {row.trade_date for row in transactions}
        first, last = min(own_days), today if is_held else max(own_days)
        own_prices = prices.get(asset.id, [])
        own_rates = rates.get(asset.currency, []) if asset.currency != EUR else None

        quoted = [day for day, _price, is_typed in own_prices if not is_typed]
        if not pricing.has_api_price(asset):
            estimated_until.append(last)
        else:
            estimated_until += _estimated_until(quoted, first, last)
        if own_rates is not None:
            estimated_until += _estimated_until([day for day, _rate in own_rates], first, last)

        known_prices = _known_prices(asset, transactions, own_prices, now_worth, today)
        known_rates = (
            _known_rates(transactions, own_rates, now_worth, today)
            if own_rates is not None
            else None
        )
        positions += [
            calc.PositionHistory(movements, known_prices, known_rates) for movements in histories
        ]
        trade_days |= own_days
        days = {day for day, _price, _typed in own_prices} | {day for day, _ in own_rates or []}
        known_days |= {day for day in days if first <= day <= last}

    first = min(trade_days)
    starts = calc.period_starts(today, first)
    # The day before a purchase or a Sale: the step it makes must not look like a slope.
    also = trade_days | {day - timedelta(days=1) for day in trade_days} | set(starts.values())
    days = calc.days_to_keep(
        (day for day in known_days | also | {today} if first <= day <= today), today, also=also
    )

    gaps = _due_gaps(session, settings, now, selected)
    return CurveView(
        points=calc.value_history(positions, days),
        periods=[Period(code, PERIOD_LABELS[code], start) for code, start in starts.items()],
        estimated_until=max(estimated_until, default=None),
        is_loading=bool(gaps),
        failed=_failed(selected),
        is_ready=not any(gap.is_first and gap.key not in backfill.failures for gap in gaps),
    )


def _failed(assets: Iterable[Asset]) -> list[str]:
    # With the ticker: the same security may be there under two listings.
    names = {("price", asset.id): f"{asset.name}, {asset.ticker}" for asset in assets}
    names |= {("fx", asset.currency): f"taux EUR/{asset.currency}" for asset in assets}
    return [name for key, name in names.items() if key in backfill.failures]


def _due_gaps(
    session: Session, settings: Settings, now: datetime, assets: dict[Asset, list[Transaction]]
) -> list[backfill.Gap]:
    keys = {("price", asset.id) for asset in assets} | {("fx", asset.currency) for asset in assets}
    return [gap for gap in backfill.find_gaps(session, settings, now) if gap.key in keys]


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
    session: Session, assets: dict[Asset, list[Transaction]]
) -> dict[int, list[tuple[date, float, bool]]]:
    """(day, price in the asset currency, whether it was typed) by Asset, oldest first."""
    scales = {asset.id: asset.price_scale for asset in assets}
    statement = (
        select(
            PriceHistory.asset_id, PriceHistory.price_date, PriceHistory.price, PriceHistory.source
        )
        .where(PriceHistory.asset_id.in_(scales))
        .order_by(PriceHistory.price_date)
    )
    stored: dict[int, list[tuple[date, float, bool]]] = {}
    for asset_id, day, price, source in session.execute(statement):
        row = (day, price * scales[asset_id], source == "manual")
        stored.setdefault(asset_id, []).append(row)
    return stored


def _stored_rates(
    session: Session, assets: dict[Asset, list[Transaction]]
) -> dict[str, list[tuple[date, float]]]:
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
    transactions: list[Transaction],
    stored: list[tuple[date, float, bool]],
    now_worth: Current | None,
    today: date,
) -> calc.KnownValues:
    """Today is always what the page shows as "Dernier cours", however old it is."""
    is_quoted = pricing.has_api_price(asset)
    quoted = {day: price for day, price, is_typed in stored if not is_typed and day < today}
    others = {row.trade_date: row.market_price or row.unit_price for row in transactions}
    others |= {day: price for day, price, is_typed in stored if is_typed and day < today}
    if now_worth is not None:
        (quoted if is_quoted else others)[today] = now_worth.price
    return calc.KnownValues(sorted(quoted.items()), sorted(others.items()), is_quoted)


def _known_rates(
    transactions: list[Transaction],
    stored: list[tuple[date, float]],
    now_worth: Current | None,
    today: date,
) -> calc.KnownValues:
    published = {day: rate for day, rate in stored if day < today}
    others = {row.trade_date: row.fx_rate for row in transactions if row.fx_rate}
    if now_worth is not None:
        published[today] = now_worth.fx_rate
    return calc.KnownValues(sorted(published.items()), sorted(others.items()))
