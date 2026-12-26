"""Dividends published by the provider: storing them, and what each Position expects from them.

Rules
-----
* `dividend_events` holds what was published, nothing else. It is rewritten at each refresh:
  the past amounts change after a split, and an announcement can be withdrawn.
* What is expected or pending is derived on every read (app/dividends.py). Income only comes
  from an import: nothing here creates any.
* A failed request is tried a second time at once (fetching.py). A failure never raises out of
  `run`: what was stored stays, and the Asset is asked for again a little later.
"""

import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from app import dividends
from app.calc import EUR, months_before
from app.config import Settings
from app.i18n import name_key, t
from app.models import REINVESTED, Asset, DividendEvent, Envelope, Income
from app.providers.base import FxProvider, PriceProvider, ProviderError, PublishedDividend
from app.services import history, pricing
from app.services.backfill import traded_assets
from app.services.fetching import fetch_all
from app.services.fx import fetch_rate_with_lookback, store_rate
from app.timeutil import local_today, utc_now

logger = logging.getLogger(__name__)

# What settles an Expected dividend: neither interest nor a Compensation does.
SETTLING_TYPES = ("dividende", REINVESTED)

# The page asks for a refresh when an Asset was not read for that long.
REFRESH_AFTER = timedelta(hours=24)


@dataclass(frozen=True)
class _Attempt:
    at: datetime
    failed: bool
    is_due: bool = False  # "Réessayer": again, without waiting


# The last request about each Asset, by (Asset id, ticker). In memory only: it covers what
# `dividend_events` cannot tell, a failure or an Asset for which nothing is published.
_attempts: dict[tuple[int, str | None], _Attempt] = {}
# The same for the rates, by currency. Only the failures: a rate says of which day it is.
_failed_rates: dict[str, _Attempt] = {}

# Two pages opened at once must not ask for the same dividends twice.
_run_lock = threading.Lock()


def clear_memory() -> None:
    _attempts.clear()
    _failed_rates.clear()


def retry_failed() -> None:
    """Make what just failed due again. It stays known as failed meanwhile."""
    for key, attempt in list(_attempts.items()):
        if attempt.failed:
            _attempts[key] = replace(attempt, is_due=True)
    for currency, attempt in list(_failed_rates.items()):
        _failed_rates[currency] = replace(attempt, is_due=True)


@dataclass
class DividendReport:
    fetched: int = 0  # Assets, not dividends
    failed: int = 0
    rates_failed: int = 0  # currencies of dividends without a rate of today


@dataclass(frozen=True)
class Row:
    """An Expected dividend of one Position."""

    asset: Asset
    envelope: Envelope
    dividend: dividends.ExpectedDividend
    amount_eur: float | None  # at today's rate; None: unknown amount or rate


@dataclass(frozen=True)
class ExpectedView:
    plan: list[Row]  # the next 12 months, by date
    pending: list[Row]  # not part of the plan

    @property
    def plan_eur(self) -> float:
        return total_eur(self.plan)

    @property
    def pending_eur(self) -> float:
        return total_eur(self.pending)


def total_eur(rows: list[Row]) -> float:
    """Without the rows whose amount or rate is unknown."""
    return sum(row.amount_eur for row in rows if row.amount_eur is not None)


# ---- read ------------------------------------------------------------------------


def build(session: Session, settings: Settings, now: datetime | None = None) -> ExpectedView:
    """What every Position expects. Reads the database only."""
    today = local_today(settings.display_timezone, now)
    published: dict[int, list[PublishedDividend]] = defaultdict(list)
    for event in session.scalars(select(DividendEvent)):
        published[event.asset_id].append(
            PublishedDividend(event.ex_date, event.amount_per_share, event.currency, event.pay_date)
        )
    payments = _payments(session)
    earliest = select(Income.envelope_id, func.min(Income.pay_date)).group_by(Income.envelope_id)
    first_income = {envelope_id: day for envelope_id, day in session.execute(earliest)}
    rates = {currency: row.rate for currency, row in pricing.latest_fx_rates(session).items()}
    rates[EUR] = 1.0

    plan: list[Row] = []
    pending: list[Row] = []
    for asset in _followed_assets(session, today):
        events = published[asset.id]
        for envelope in {row.envelope for row in asset.transactions}:
            quantities = history.open_quantities(asset, envelope)
            planned = dividends.plan(events, quantities, today)
            unpaid = dividends.pending(
                events,
                quantities,
                payments[envelope.id, asset.id],
                first_income.get(envelope.id),
                today,
            )
            plan += [_row(asset, envelope, dividend, rates) for dividend in planned]
            pending += [_row(asset, envelope, dividend, rates) for dividend in unpaid]
    return ExpectedView(sorted(plan, key=_order), sorted(pending, key=_order))


def _payments(session: Session) -> dict[tuple[int, int | None], list[tuple[date, float]]]:
    payments: dict[tuple[int, int | None], list[tuple[date, float]]] = defaultdict(list)
    for income in session.scalars(select(Income).where(Income.type.in_(SETTLING_TYPES))):
        payments[income.envelope_id, income.asset_id].append((income.pay_date, income.net))
    return payments


def _row(
    asset: Asset,
    envelope: Envelope,
    dividend: dividends.ExpectedDividend,
    rates: dict[str, float],
) -> Row:
    rate = rates.get(dividend.currency)
    amount = dividend.amount
    amount_eur = None if amount is None or rate is None else amount / rate
    return Row(asset, envelope, dividend, amount_eur)


def _order(row: Row) -> tuple:
    return row.dividend.ex_date, name_key(row.envelope.name), name_key(row.asset.name)


def _followed_assets(session: Session, today: date) -> list[Asset]:
    """The Assets with a ticker that are held, or were less than 12 months ago."""
    start = months_before(today, 12)
    return [
        asset
        for asset in traded_assets(session).values()
        if pricing.has_api_price(asset)
        and (
            history.open_lots(asset)
            or max(row.trade_date for row in asset.transactions if row.is_sale) > start
        )
    ]


def refresh_is_due(session: Session, settings: Settings, now: datetime | None = None) -> bool:
    """True when the page should ask for a refresh, once displayed."""
    now = now or utc_now()
    today = local_today(settings.display_timezone, now)
    assets = _followed_assets(session, today)
    return bool(
        _due_assets(session, assets, settings, now)
        or _due_currencies(session, assets, settings, now, today)
    )


def failures(session: Session, settings: Settings, now: datetime | None = None) -> list[str]:
    """What could not be fetched last time, so that its figures may be old: the names of the
    Assets, then the missing rates."""
    today = local_today(settings.display_timezone, now)
    assets = _followed_assets(session, today)
    fetched = _fetched_at(session)
    failed = [
        asset.name
        for asset in assets
        if (attempt := _last_attempt(asset, fetched.get(asset.id))) and attempt.failed
    ]
    names = sorted(failed, key=name_key)
    asset_ids = [asset.id for asset in assets]
    old = [code for code in _old_currencies(session, asset_ids, today) if code in _failed_rates]
    return names + [t("taux de change {currency}", currency=code) for code in sorted(old)]


# ---- refresh ---------------------------------------------------------------------


def _fetched_at(session: Session) -> dict[int, datetime]:
    """When the stored dividends of each Asset were read. Absent: it has none."""
    newest = select(DividendEvent.asset_id, func.max(DividendEvent.fetched_at))
    return {key: at for key, at in session.execute(newest.group_by(DividendEvent.asset_id))}


def _last_attempt(asset: Asset, fetched_at: datetime | None) -> _Attempt | None:
    """None when something more recent is stored: `python -m app.refresh` is another process."""
    attempt = _attempts.get((asset.id, asset.ticker))
    if attempt is None or (fetched_at is not None and fetched_at > attempt.at):
        return None
    return attempt


def _can_retry(failure: _Attempt, settings: Settings, now: datetime) -> bool:
    # At least a minute: the page asks again as long as something is due.
    pause = timedelta(minutes=max(1, settings.price_ttl_minutes))
    return failure.is_due or now - failure.at > pause


def _due_assets(
    session: Session, assets: list[Asset], settings: Settings, now: datetime
) -> list[Asset]:
    fetched = _fetched_at(session)

    def is_due(asset: Asset) -> bool:
        fetched_at = fetched.get(asset.id)
        attempt = _last_attempt(asset, fetched_at)
        if attempt is not None and attempt.failed:
            return _can_retry(attempt, settings, now)
        read_at = attempt.at if attempt is not None else fetched_at
        return read_at is None or now - read_at > REFRESH_AFTER

    return [asset for asset in assets if is_due(asset)]


def _due_currencies(
    session: Session, assets: list[Asset], settings: Settings, now: datetime, today: date
) -> list[str]:
    return [
        currency
        for currency in _old_currencies(session, [asset.id for asset in assets], today)
        if (failure := _failed_rates.get(currency)) is None or _can_retry(failure, settings, now)
    ]


def _old_currencies(session: Session, asset_ids: list[int], today: date) -> list[str]:
    """The currencies of the dividends of these Assets whose rate is not of today."""
    paid_in = select(DividendEvent.currency).where(DividendEvent.asset_id.in_(asset_ids)).distinct()
    rates = pricing.latest_fx_rates(session)
    return [
        currency
        for currency in session.scalars(paid_in)
        if currency != EUR and (currency not in rates or rates[currency].rate_date < today)
    ]


def forget(session: Session, asset: Asset) -> None:
    """Drop the dividends of an Asset whose ticker changes."""
    session.execute(delete(DividendEvent).where(DividendEvent.asset_id == asset.id))
    for key in [key for key in _attempts if key[0] == asset.id]:
        _attempts.pop(key, None)


def run(
    session_factory: sessionmaker[Session],
    price_provider: PriceProvider,
    fx_provider: FxProvider,
    settings: Settings,
    now: datetime | None = None,
    *,
    only_due: bool = False,
) -> DividendReport:
    """Fetch the dividends of every followed Asset (`only_due`: of those not read recently).
    Never raises because of a provider: failures are counted in the report."""
    now = now or utc_now()
    today = local_today(settings.display_timezone, now)
    report = DividendReport()
    with _run_lock, session_factory() as session:
        followed = _followed_assets(session, today)
        followed_ids = [asset.id for asset in followed]
        assets = _due_assets(session, followed, settings, now) if only_due else followed
        asset_tickers = {asset.id: asset.ticker or "" for asset in assets}
        session.rollback()  # nothing stays open in the database during the requests

        tickers = list(dict.fromkeys(asset_tickers.values()))
        past = dict(zip(tickers, fetch_all(price_provider.get_dividends, tickers), strict=True))
        announced = dict(
            zip(tickers, fetch_all(price_provider.get_announced_dividend, tickers), strict=True)
        )

        with pricing.refresh_lock:
            for asset_id, ticker in asset_tickers.items():
                errors = [
                    answer
                    for answer in (past[ticker], announced[ticker])
                    if isinstance(answer, ProviderError)
                ]
                for error in errors:
                    logger.warning("dividends of %s failed: %s", ticker, error)
                asset = session.get(Asset, asset_id, populate_existing=True)
                if asset is not None and asset.ticker == ticker:  # not changed meanwhile
                    _store(session, asset, past[ticker], announced[ticker], today, now)
                _attempts[asset_id, ticker] = _Attempt(now, failed=bool(errors))
                if errors:
                    report.failed += 1
                else:
                    report.fetched += 1
            session.commit()
        report.rates_failed = _refresh_rates(session, fx_provider, followed_ids, today, now)
    return report


def _store(
    session: Session,
    asset: Asset,
    past: list[PublishedDividend] | ProviderError,
    announced: PublishedDividend | None | ProviderError,
    today: date,
    now: datetime,
) -> None:
    """Replace what is stored for this Asset by what was just published."""
    if isinstance(past, ProviderError):
        return
    stored = {
        row.ex_date: row
        for row in session.scalars(select(DividendEvent).where(DividendEvent.asset_id == asset.id))
    }
    # Only an announcement gives the payment date: keep it once the dividend is past.
    pay_dates = {ex_date: row.pay_date for ex_date, row in stored.items()}
    published = {event.ex_date: _in_major_unit(event, asset) for event in past}
    if isinstance(announced, ProviderError):
        # Unknown is not withdrawn.
        for ex_date, row in stored.items():
            if ex_date >= today:
                known = PublishedDividend(ex_date, row.amount_per_share, row.currency)
                published.setdefault(ex_date, known)
    elif announced is not None:
        if announced.pay_date is not None:
            pay_dates[announced.ex_date] = announced.pay_date
        if announced.ex_date >= today:
            published.setdefault(announced.ex_date, _in_major_unit(announced, asset))

    for row in stored.values():
        if row.ex_date not in published:
            session.delete(row)
    for ex_date, event in published.items():
        session.merge(
            DividendEvent(
                asset_id=asset.id,
                ex_date=ex_date,
                pay_date=event.pay_date or pay_dates.get(ex_date),
                amount_per_share=event.amount,
                currency=event.currency,
                fetched_at=now,
            )
        )


def _in_major_unit(event: PublishedDividend, asset: Asset) -> PublishedDividend:
    if event.currency:
        return event
    amount = None if event.amount is None else event.amount * asset.price_scale
    return replace(event, amount=amount, currency=asset.currency)


def _refresh_rates(
    session: Session, provider: FxProvider, asset_ids: list[int], today: date, now: datetime
) -> int:
    """The rates that the price refresh does not fetch: a dividend in another currency than
    its Asset, or an Asset sold since. Returns how many failed."""
    missing = _old_currencies(session, asset_ids, today)
    session.rollback()  # as in `run`
    quotes = fetch_all(lambda code: fetch_rate_with_lookback(provider, code, today), missing)
    failed = 0
    with pricing.refresh_lock:
        for currency, quote in zip(missing, quotes, strict=True):
            if quote is None or isinstance(quote, ProviderError):
                logger.warning("rate of the dividends in %s failed: %s", currency, quote)
                _failed_rates[currency] = _Attempt(now, failed=True)
                failed += 1
            else:
                _failed_rates.pop(currency, None)
                store_rate(session, quote, rate_date=today, fetched_at=now)
        session.commit()
    return failed
