"""Command-line refresh of all prices, FX rates and dividends, meant for cron:

    python -m app.refresh

It ignores the 15-minute cache, and also fetches the past prices and rates that the
curves miss. The exit code is 1 when at least one current price or rate could not be
fetched, so that cron can report the problem. A missing history or dividend does not count.
"""

import logging
import sys

from app.config import get_settings
from app.db import init_db, make_engine, make_session_factory
from app.providers import build_fx_provider, build_price_provider
from app.services import backfill, expected, pricing
from app.timeutil import freeze_today


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    freeze_today(settings.demo_today)
    engine = make_engine(settings.database_url)
    init_db(engine)

    session_factory = make_session_factory(engine)
    price_provider = build_price_provider(settings)
    fx_provider = build_fx_provider(settings)
    report = pricing.run_refresh(session_factory, price_provider, fx_provider, settings)
    past = backfill.run(session_factory, price_provider, fx_provider, settings)
    published = expected.run(session_factory, price_provider, fx_provider, settings)
    print(
        f"prices: {report.prices_updated} updated, {report.prices_failed} failed | "
        f"fx: {report.fx_updated} updated, {report.fx_failed} failed | "
        f"histories: {past.fetched} fetched, {past.failed} failed | "
        f"dividends: {published.fetched} fetched, {published.failed} failed"
    )
    return 1 if report.prices_failed or report.fx_failed or published.rates_failed else 0


if __name__ == "__main__":
    sys.exit(main())
