"""FX rate lookup with a database cache.

All rates are EUR-based: units of foreign currency per 1 EUR.
"""

from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy.orm import Session

from app.calc import EUR
from app.config import Settings
from app.formatting import format_date
from app.i18n import t
from app.models import BACKFILL_SUFFIX, FxRate
from app.providers.base import FxProvider, FxQuote, ProviderError
from app.services.errors import FormError
from app.timeutil import local_today, to_local, utc_now

# Longest closure we need to bridge: Easter (Good Friday to Easter Monday) is
# four days without ECB publication; a week leaves a comfortable margin.
MAX_LOOKBACK_DAYS = 7


def fetch_rate_with_lookback(provider: FxProvider, currency: str, on_date: date) -> FxQuote | None:
    """Rate applicable on `on_date`: that day's, else the last one published before it.

    Frankfurter does this by itself (a Saturday is answered with Friday's
    rate). The loop makes the rule hold for any provider: when one answers
    "nothing published that day", we ask for the day before, and so on.
    """
    for days_back in range(MAX_LOOKBACK_DAYS + 1):
        quote = provider.get_rate(currency, on_date - timedelta(days=days_back))
        if quote is not None:
            return quote
    return None


def is_fresh(fetched_at: datetime, now: datetime, ttl_minutes: int) -> bool:
    return now - fetched_at < timedelta(minutes=ttl_minutes)


def rate_reference_time(row: FxRate, tz_name: str) -> datetime:
    """The moment (UTC) at which a cached rate was "the current rate".

    Besides the past rates of the curves (`is_backfilled`), fx_rates mixes two kinds of rows:
    * live rates, fetched on the day they are dated (every refresh writes one);
    * historical rates, looked up later to prefill the form of an old purchase or Sale.

    A live rate is as recent as its fetch time. A historical rate is only as
    recent as its date, even if it was fetched a minute ago: it must never be
    mistaken for a fresh current rate.
    """
    if to_local(row.fetched_at, tz_name).date() == row.rate_date:
        return row.fetched_at
    return datetime.combine(row.rate_date, time.min)


def store_rate(session: Session, quote: FxQuote, rate_date: date, fetched_at: datetime) -> None:
    """Insert or update the cache row of (currency, rate_date)."""
    session.merge(
        FxRate(
            currency=quote.currency,
            rate_date=rate_date,
            rate=quote.rate,
            source=quote.source,
            fetched_at=fetched_at,
        )
    )


def get_rate_for_date(
    session: Session,
    provider: FxProvider,
    settings: Settings,
    currency: str,
    on_date: date,
    now: datetime | None = None,
) -> FxQuote:
    """Rate to prefill for a purchase or a Sale made on `on_date` (cached in fx_rates).

    A past date never changes, so its cached row is final. Today's row follows
    the usual TTL because the ECB publishes during the afternoon.
    Raises ProviderError when no rate can be obtained.
    """
    now = now or utc_now()
    today = local_today(settings.display_timezone, now)

    cached = session.get(FxRate, (currency, on_date))
    if cached is not None:
        is_final = on_date < today
        if is_final or is_fresh(cached.fetched_at, now, settings.price_ttl_minutes):
            # The form shows who published the rate, not why it was fetched.
            source = cached.source.removesuffix(BACKFILL_SUFFIX)
            return FxQuote(currency, on_date, cached.rate, source)

    quote = fetch_rate_with_lookback(provider, currency, on_date)
    if quote is None:
        raise ProviderError(f"no {currency} rate published on or before {on_date.isoformat()}")

    # Stored under the requested date: "the rate that applies on that day".
    store_rate(session, quote, rate_date=on_date, fetched_at=now)
    session.commit()
    return quote


def rates_for_import(
    session: Session, provider: FxProvider, settings: Settings, needed: set[tuple[str, date]]
) -> dict[tuple[str, date], FxQuote]:
    """The rate of each (currency, day), EUR aside. Raises FormError when one is missing: an
    import saves everything or nothing."""
    _cache_past_rates(session, provider, settings, needed)
    rates = {}
    for currency, day in sorted(needed):
        if currency == EUR:
            continue
        try:
            rates[currency, day] = get_rate_for_date(session, provider, settings, currency, day)
        except ProviderError:
            raise FormError(
                "form",
                t(
                    "Taux de change EUR/{currency} introuvable au {date} : rien n'a été importé. "
                    "Réessayez plus tard.",
                    currency=currency,
                    date=format_date(day),
                ),
            ) from None
    return rates


def _cache_past_rates(
    session: Session, provider: FxProvider, settings: Settings, needed: set[tuple[str, date]]
) -> None:
    """Fetch the past rates that are not cached yet with one request per currency: a file may
    hold hundreds of days. What cannot be found this way is left to `get_rate_for_date`, and so
    is the rate of today, which a range may not have yet."""
    today = local_today(settings.display_timezone)
    missing: dict[str, list[date]] = defaultdict(list)
    for currency, day in sorted(needed):
        if currency != EUR and day < today and session.get(FxRate, (currency, day)) is None:
            missing[currency].append(day)
    for currency, days in missing.items():
        if len(days) == 1:
            continue
        lookback = timedelta(days=MAX_LOOKBACK_DAYS)
        try:
            quotes = provider.get_rates(currency, days[0] - lookback, days[-1])
        except ProviderError:
            continue
        published = [quote.rate_date for quote in quotes]  # oldest first
        now = utc_now()
        for day in days:
            position = bisect_right(published, day)
            if position and day - published[position - 1] <= lookback:
                store_rate(session, quotes[position - 1], rate_date=day, fetched_at=now)
        session.commit()
