"""Past prices and rates: what is fetched, what is stored, and what must not change."""

from datetime import date, datetime, timedelta
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc
from app.config import Settings
from app.models import Asset, FxRate, PriceHistory, Transaction
from app.providers.base import FxQuote, PriceSeries, ProviderError
from app.providers.mock import MockFxProvider, MockProvider
from app.services import backfill, lots, pricing
from app.services.backfill import BackfillReport
from app.services.fx import get_rate_for_date
from app.services.portfolio import build_portfolio
from tests.conftest import (
    EUR_ETF_LOT,
    FULL_ETF_SALE,
    GBX_ETF_LOT,
    MANUAL_FUND_LOT,
    MSFT_LOT_A,
    add_lot,
    lot_form,
    sell,
)

NOON = datetime(2026, 11, 16, 11, 0)  # a Monday
TODAY = NOON.date()
SUNDAY = date(2026, 11, 15)
ETF_BOUGHT = date(2023, 9, 12)


class Prices(MockProvider):
    """The mock, on a given day, which notes what it is asked."""

    def __init__(self, today: date = TODAY) -> None:
        super().__init__(today)
        self.asked: list[tuple[str, date, date]] = []
        self.is_down = False

    def get_history(self, ticker: str, start: date, end: date) -> PriceSeries:
        self.asked.append((ticker, start, end))
        if self.is_down:
            raise ProviderError("network down")
        return super().get_history(ticker, start, end)


class Rates(MockFxProvider):
    def __init__(self, today: date = TODAY) -> None:
        super().__init__(today)
        self.asked: list[tuple[str, date, date]] = []

    def get_rates(self, currency: str, start: date, end: date) -> list[FxQuote]:
        self.asked.append((currency, start, end))
        return super().get_rates(currency, start, end)


@pytest.fixture
def prices() -> Prices:
    return Prices()


@pytest.fixture
def rates() -> Rates:
    return Rates()


@pytest.fixture
def fill(app: FastAPI, session: Session, settings: Settings, prices: Prices, rates: Rates):
    def run(now: datetime = NOON) -> BackfillReport:
        report = backfill.run(app.state.session_factory, prices, rates, settings, now)
        session.expire_all()
        return report

    return run


def closes(session: Session, asset_id: int = 1) -> dict[date, PriceHistory]:
    rows = session.scalars(select(PriceHistory).where(PriceHistory.asset_id == asset_id))
    return {row.price_date: row for row in rows}


# ---- which points are kept ------------------------------------------------------------


def test_one_point_per_week_and_year_then_daily_for_three_months() -> None:
    first = date(2024, 9, 4)
    weekdays = [
        day
        for day in (first + timedelta(days=n) for n in range((TODAY - first).days))
        if day.weekday() < 5
    ]
    kept = calc.days_to_keep(weekdays, TODAY, also={date(2025, 3, 11)})

    assert kept[:3] == [first, date(2024, 9, 6), date(2024, 9, 13)]  # the first, then Fridays
    assert date(2024, 12, 31) in kept and date(2025, 12, 31) in kept
    assert date(2025, 3, 11) in kept and date(2025, 3, 12) not in kept
    recent = [day for day in weekdays if day >= date(2026, 8, 16)]
    assert kept[-len(recent) :] == recent
    assert date(2026, 8, 13) not in kept


def test_months_before_stays_inside_the_month() -> None:
    assert calc.months_before(date(2026, 5, 31), 3) == date(2026, 2, 28)
    assert calc.months_before(date(2026, 1, 15), 3) == date(2025, 10, 15)


# ---- fetch ------------------------------------------------------------------------------


def test_the_history_goes_from_the_first_purchase_to_yesterday(
    fill, session: Session, settings: Settings, etf_lot: int, prices: Prices, rates: Rates
) -> None:
    add_lot(session, settings, MSFT_LOT_A)
    assert fill() == BackfillReport(fetched=3)
    msft_bought = date(2024, 3, 15)
    assert sorted(prices.asked) == [
        ("IWDA.AS", ETF_BOUGHT, SUNDAY),
        ("MSFT", msft_bought, SUNDAY),
    ]
    assert rates.asked == [("USD", msft_bought, SUNDAY)]

    stored = closes(session)
    assert min(stored) == ETF_BOUGHT
    assert max(stored) == date(2026, 11, 13)  # the last weekday
    assert 200 < len(stored) < 250  # three years: weekly, then daily
    assert {row.source for row in stored.values()} == {"mock-history"}

    # Nothing is missing any more, in this process or after a restart.
    assert fill() == BackfillReport()
    backfill.clear_memory()
    assert fill() == BackfillReport()


def test_an_earlier_purchase_extends_the_history(
    fill, session: Session, settings: Settings, etf_lot: int, prices: Prices
) -> None:
    fill()
    before = len(closes(session))
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "10/01/2022"})
    prices.asked.clear()
    fill()
    assert prices.asked == [("IWDA.AS", date(2022, 1, 10), SUNDAY)]
    assert min(closes(session)) == date(2022, 1, 10)
    assert len(closes(session)) > before


def test_a_later_purchase_gets_the_close_of_its_day(
    fill, session: Session, settings: Settings, etf_lot: int
) -> None:
    fill()
    wednesday = date(2025, 6, 11)
    assert wednesday not in closes(session)
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "11/06/2025"})
    fill()
    assert wednesday in closes(session)


def test_days_without_the_app_are_filled_later(
    fill, session: Session, etf_lot: int, prices: Prices
) -> None:
    fill()
    backfill.clear_memory()
    prices.asked.clear()
    fill(NOON + timedelta(days=9))
    assert prices.asked == [("IWDA.AS", date(2026, 11, 16), date(2026, 11, 24))]


def test_a_day_without_a_close_is_asked_for_once(
    fill, etf_lot: int, prices: Prices, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unknown to Yahoo: an empty answer, which must not come back on every page."""
    monkeypatch.setattr(MockProvider, "get_history", lambda *_: PriceSeries([], "", 1.0))
    fill()
    fill()
    assert len(prices.asked) == 1


def test_an_asset_sold_in_full_stops_at_its_last_sale(
    fill, session: Session, etf_lot: int, prices: Prices
) -> None:
    sell(session, etf_lot, FULL_ETF_SALE)
    fill()
    assert prices.asked == [("IWDA.AS", ETF_BOUGHT, date(2024, 1, 10))]
    fill(NOON + timedelta(days=30))
    assert len(prices.asked) == 1


def test_a_manual_price_has_no_history_to_fetch(
    fill, session: Session, settings: Settings, prices: Prices
) -> None:
    add_lot(session, settings, MANUAL_FUND_LOT)
    assert fill() == BackfillReport()


# ---- what the backfill must leave alone ----------------------------------------------------


def test_existing_rows_are_never_overwritten(fill, session: Session, etf_lot: int) -> None:
    day = date(2026, 11, 12)
    pricing.store_price(session, 1, day, 12.34, "yahoo", NOON - timedelta(days=4))
    session.commit()
    fill()
    row = closes(session)[day]
    assert (row.price, row.source) == (12.34, "yahoo")


def test_backfilled_rows_are_not_the_current_price(
    fill, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, MSFT_LOT_A)
    before = build_portfolio(session, settings, NOON).positions[0]
    fill()
    view = build_portfolio(session, settings, NOON)
    position = view.positions[0]
    assert position.last_price == before.last_price == 400.0
    assert position.fx_rate_now == before.fx_rate_now
    assert position.warnings == before.warnings
    assert position.price_updated_at is None and view.last_refresh_at is None
    assert view.refresh_is_due


def test_a_newer_backfilled_row_does_not_hide_an_old_price(
    fill, session: Session, settings: Settings, etf_lot: int
) -> None:
    last_week = NOON - timedelta(days=10)
    pricing.store_price(session, 1, last_week.date(), 90.0, "yahoo", last_week)
    session.commit()
    fill()
    position = build_portfolio(session, settings, NOON).positions[0]
    assert (position.last_price, position.price_updated_at) == (90.0, last_week)
    assert position.is_stale


def test_a_backfilled_rate_prefills_the_form_as_the_rate_of_its_publisher(
    fill, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, MSFT_LOT_A)
    fill()
    day = date(2026, 11, 12)
    assert session.get(FxRate, ("USD", day)).source == "mock-history"
    assert get_rate_for_date(session, MockFxProvider(), settings, "USD", day).source == "mock"


# ---- failures ---------------------------------------------------------------------------------


def test_a_failure_is_retried_later(fill, session: Session, etf_lot: int, prices: Prices) -> None:
    prices.is_down = True
    assert fill() == BackfillReport(failed=1)
    assert len(prices.asked) == 2  # the failed request is tried a second time
    assert fill(NOON + timedelta(minutes=5)) == BackfillReport()  # then not at once
    assert len(prices.asked) == 2

    prices.is_down = False
    assert fill(NOON + timedelta(minutes=16)) == BackfillReport(fetched=1)
    assert closes(session)


def test_the_refresh_button_retries_at_once(
    client: TestClient, app: FastAPI, etf_lot: int, prices: Prices
) -> None:
    prices.is_down = True
    app.state.price_provider = prices
    client.post("/history")
    client.post("/refresh?auto=1")
    assert 'hx-post="/history"' not in client.get("/").text

    client.post("/refresh")
    html = client.get("/").text
    assert 'hx-post="/history"' in html
    assert "Voir les chiffres" in html  # the estimated curve stays there meanwhile


def test_the_page_says_what_failed_and_offers_to_retry(
    client: TestClient, app: FastAPI, session: Session, etf_lot: int, prices: Prices
) -> None:
    app.state.price_provider = prices
    client.post("/refresh")
    prices.is_down = True
    client.post("/history")
    html = unescape(client.get("/").text)
    assert (
        "n'ont pas pu être chargés (iShares Core MSCI World UCITS ETF USD (Acc), IWDA.AS)" in html
    )
    assert 'hx-post="/history?retry=1"' in html

    prices.is_down = False
    client.post("/history")
    assert not closes(session).keys() - {max(closes(session))}  # too soon by itself
    client.post("/history?retry=1")
    session.expire_all()
    assert len(closes(session)) > 100
    assert "n'ont pas pu être chargés" not in unescape(client.get("/").text)


def test_a_history_in_another_currency_is_refused(
    fill, session: Session, etf_lot: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    points = MockProvider(TODAY).get_history("IWDA.AS", ETF_BOUGHT, SUNDAY).points
    monkeypatch.setattr(MockProvider, "get_history", lambda *_: PriceSeries(points, "USD", 1.0))
    assert fill() == BackfillReport(failed=1)
    assert not closes(session)


# ---- quoted unit and ticker -------------------------------------------------------------------


def test_a_corrected_unit_applies_to_the_stored_prices(
    fill, session: Session, settings: Settings
) -> None:
    """Typed in pounds by mistake: the provider says pence."""
    add_lot(session, settings, {**GBX_ETF_LOT, "currency": "GBP"})
    pricing.store_price(session, 1, date(2025, 1, 6), 80.0, "manual", NOON)
    session.commit()
    fill()
    asset = session.get(Asset, 1)
    assert asset.price_scale == 0.01
    assert closes(session)[date(2025, 1, 6)].price == pytest.approx(8000)
    assert 5000 < closes(session)[date(2026, 11, 13)].price < 10000


def test_a_new_ticker_drops_the_history_of_the_old_one(
    fill, session: Session, settings: Settings, etf_lot: int, prices: Prices
) -> None:
    pricing.store_price(session, 1, TODAY, 95.0, "yahoo", NOON)
    session.commit()
    fill()
    form = lot_form({**EUR_ETF_LOT, "ticker": "EUNL.DE"})
    lots.update_lot(session, session.get(Transaction, etf_lot), form, settings)
    assert list(closes(session)) == [TODAY]
    fill()
    assert prices.asked[-1] == ("EUNL.DE", ETF_BOUGHT, SUNDAY)


# ---- route --------------------------------------------------------------------------------------


def test_the_page_loads_the_history_in_the_background(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    response = client.post("/history")
    assert (response.status_code, response.headers["HX-Trigger"]) == (204, "history-loaded")
    assert closes(session)
