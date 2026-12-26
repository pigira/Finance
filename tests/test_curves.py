"""Prices between the known ones, then the curve of a selection."""

import json
from datetime import date, datetime, timedelta
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.calc import KnownValues
from app.config import Settings
from app.gains import HistoryPoint
from app.models import Envelope
from app.providers.base import FxQuote, PriceSeries, ProviderError
from app.providers.mock import MockFxProvider, MockProvider
from app.services import backfill, pricing
from app.services.curves import CurveView
from app.services.portfolio import build_portfolio
from tests.conftest import (
    ETF_SALE,
    EUR_ETF_LOT,
    FULL_ETF_SALE,
    GBX_ETF_LOT,
    MANUAL_FUND_LOT,
    MSFT_LOT_A,
    MSFT_SALE,
    add_lot,
    sell,
)

NOON = datetime(2026, 11, 16, 11, 0)
TODAY = NOON.date()


def day(number: int) -> date:
    return date(2026, 1, number)


# ---- prices between the known ones ----------------------------------------------


def test_a_quote_holds_until_the_next_one() -> None:
    prices = KnownValues([(day(2), 10.0), (day(9), 12.0)])
    assert [prices.on(day(n)) for n in (2, 5, 9, 30)] == [10, 10, 12, 12]


def test_without_quotes_known_prices_are_joined_by_straight_lines() -> None:
    prices = KnownValues([], [(day(1), 10.0), (day(11), 20.0)], is_quoted=False)
    assert [prices.on(day(n)) for n in (1, 6, 11, 20)] == [10, 15, 20, 20]


def test_known_prices_lead_to_the_first_quote_only() -> None:
    prices = KnownValues([(day(11), 20.0), (day(13), 30.0)], [(day(1), 10.0), (day(12), 99.0)])
    assert [prices.on(day(n)) for n in (6, 12, 13)] == [15, 20, 30]


def test_an_asset_that_is_no_longer_quoted_goes_on_with_typed_prices() -> None:
    prices = KnownValues([(day(1), 10.0), (day(3), 12.0)], [(day(13), 22.0)], is_quoted=False)
    assert [prices.on(day(n)) for n in (2, 8, 13)] == [10, 17, 22]


def test_nothing_known_at_all() -> None:
    assert KnownValues([]).on(day(1)) is None


# ---- the curve of a selection --------------------------------------------------------------


@pytest.fixture
def view(app: FastAPI, session: Session, settings: Settings):
    """The dashboard once prices are refreshed and the history is stored."""

    def build(prices=None, rates=None, **selection):
        prices, rates = prices or MockProvider(TODAY), rates or MockFxProvider(TODAY)
        pricing.refresh_all(session, prices, rates, settings, now=NOON)
        backfill.run(app.state.session_factory, prices, rates, settings, NOON)
        session.expire_all()
        return build_portfolio(session, settings, NOON, **selection)

    return build


def assert_ends_like_the_key_figures(view) -> None:
    last = view.curve.points[-1]
    assert last.day == TODAY
    assert last.value_eur == pytest.approx(view.totals.value_eur)
    assert last.gain_eur == pytest.approx(view.total_gain.gain_eur)


def value_on(curve: CurveView, on: date) -> HistoryPoint:
    return next(point for point in curve.points if point.day == on)


def test_every_selection_ends_like_its_key_figures(
    view, session: Session, settings: Settings, pea: Envelope
) -> None:
    msft = add_lot(session, settings, MSFT_LOT_A)
    etf = add_lot(session, settings, EUR_ETF_LOT)
    closed = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    add_lot(session, settings, GBX_ETF_LOT)
    add_lot(session, settings, MANUAL_FUND_LOT)
    sell(session, msft, {**MSFT_SALE, "quantity": "2"})
    sell(session, etf, ETF_SALE)
    sell(session, closed, FULL_ETF_SALE)

    everything = view()
    assert everything.curve.points[0].day == date(2022, 1, 31)  # the first purchase
    assert_ends_like_the_key_figures(everything)
    for envelope_id in (None, 1, pea.id):
        assert_ends_like_the_key_figures(view(envelope_id=envelope_id))
        for asset_id in (1, 2, 3, 4):
            assert_ends_like_the_key_figures(view(envelope_id=envelope_id, asset_id=asset_id))


def test_the_page_receives_the_gains_of_the_key_figures_unrounded(
    view, session: Session, settings: Settings
) -> None:
    """Rounded on the way, one that ends on half a cent would be shown with another cent."""
    add_lot(session, settings, MSFT_LOT_A)  # in USD: its amounts in EUR have many decimals
    result = view()
    data = result.curve.data
    total = result.total_gain.gain_eur
    assert total != round(total, 4)
    assert data["points"][-1][4] == total
    for code, gain in result.progress.gains.items():
        assert data["gains"][code][-1][0] == gain.gain_eur


def test_a_sold_asset_is_part_of_the_past(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    sell(session, etf_lot, FULL_ETF_SALE)  # on 10/01/2024
    curve = view().curve
    before, after = value_on(curve, date(2024, 1, 9)), value_on(curve, date(2024, 1, 10))
    assert before.value_eur > 700
    assert (before.contributions_eur, after.value_eur) == (802, 0)
    assert after.contributions_eur == pytest.approx(802 - 949)
    assert curve.points[-1].value_eur == 0
    assert curve.estimated_until is None


def test_a_price_in_pence_is_drawn_in_euros(view, session: Session, settings: Settings) -> None:
    add_lot(session, settings, GBX_ETF_LOT)
    curve = view().curve
    # 4 shares at about 80 pounds each.
    assert all(300 < point.value_eur < 450 for point in curve.points)


def test_a_manual_price_is_a_straight_line_said_to_be_estimated(
    view, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, MANUAL_FUND_LOT)  # 120.5 at 10.00 on 31/01/2022
    pricing.store_price(session, 1, TODAY, 12.0, "manual", NOON)
    session.commit()
    curve = view().curve
    assert curve.estimated_until == TODAY
    start = date(2022, 1, 31)
    elapsed = (date(2025, 12, 31) - start) / (TODAY - start)
    middle = value_on(curve, date(2025, 12, 31))
    assert middle.value_eur == pytest.approx(120.5 * (10 + 2 * elapsed))


def test_the_market_price_of_a_purchase_is_a_known_price(
    view, session: Session, settings: Settings
) -> None:
    lot = {**MANUAL_FUND_LOT, "origin": "espp", "unit_price": "9", "market_price": "10"}
    add_lot(session, settings, lot)
    first = view().curve.points[0]
    assert (first.value_eur, first.contributions_eur) == (1205, 1084.5)


class Down(MockProvider):
    def get_history(self, ticker: str, start: date, end: date) -> PriceSeries:
        raise ProviderError("network down")


class FxDown(MockFxProvider):
    def get_rates(self, currency: str, start: date, end: date) -> list[FxQuote]:
        raise ProviderError("network down")


def test_a_failed_fetch_leaves_an_estimated_curve(
    view, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, MSFT_LOT_A)
    failed = view(Down(TODAY), FxDown(TODAY))
    assert failed.curve.is_ready and not failed.curve.is_loading  # not asked for at once
    assert failed.curve.estimated_until == TODAY
    first = failed.curve.points[0]
    assert first.value_eur == pytest.approx(10 * 400 / 1.09)
    assert_ends_like_the_key_figures(failed)

    # Later it is due again, but the curve stays there meanwhile.
    later = build_portfolio(session, settings, NOON + timedelta(minutes=20)).curve
    assert later.is_loading and later.is_ready


def test_a_history_never_fetched_is_loading(
    view, session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    curve = build_portfolio(session, settings, NOON).curve
    assert curve.is_loading and not curve.is_ready
    curve = view().curve
    assert curve.is_ready and not curve.is_loading


def test_ytd_starts_from_the_last_close_of_the_year(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    curve = view().curve
    ytd = next(period for period in curve.periods if period.code == "ytd")
    close = MockProvider(TODAY).get_history("IWDA.AS", ytd.start, ytd.start).points[0].close
    assert value_on(curve, ytd.start).value_eur == pytest.approx(10 * close)
    days = {point.day for point in curve.points}
    first = curve.points[0].day
    assert {period.start for period in curve.periods if period.start >= first} <= days


def test_a_first_purchase_today_is_a_single_point(
    view, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "16/11/2026"})
    result = view()
    assert len(result.curve.points) == 1
    assert_ends_like_the_key_figures(result)


def test_no_transaction_no_curve(session: Session, settings: Settings) -> None:
    assert build_portfolio(session, settings, NOON).curve is None


# ---- the page ----------------------------------------------------------------------------------


def curve_data(html: str) -> dict:
    section = html.split('id="history"')[1]
    return json.loads(section.split('x-ref="data">')[1].split("</script>")[0])


def test_the_page_loads_the_history_then_draws_it(client: TestClient, etf_lot: int) -> None:
    html = client.get("/").text
    assert "Chargement de l'historique" in unescape(html)
    # Today's prices first: their answer brings the section that asks for the past ones.
    assert 'hx-post="/refresh?auto=1"' in html
    assert 'hx-post="/history"' not in html
    # A fragment has no refresh coming: it asks for the past prices itself.
    assert 'hx-post="/history"' in client.get("/", headers={"HX-Request": "true"}).text
    refreshed = client.post("/refresh?auto=1", headers={"HX-Request": "true"}).text
    assert 'hx-post="/history"' in refreshed
    assert "Voir les chiffres" not in html

    client.post("/history")
    html = client.get("/").text
    assert 'hx-post="/history"' not in html
    data = curve_data(html)
    first_day, value, *others = data["points"][0]
    assert (first_day, value) == ("2023-09-12", pytest.approx(780, abs=60))
    assert others == [802, 0, pytest.approx(value - 802, abs=0.001)]  # its fees count at once
    assert set(data["periods"]) == {"1w", "1m", "3m", "ytd", "1y", "5y", "all"}
    assert data["estimatedUntil"] is None


def test_the_curve_follows_the_selection(
    client: TestClient, session: Session, settings: Settings, etf_lot: int
) -> None:
    add_lot(session, settings, MANUAL_FUND_LOT)
    client.post("/history")
    everything = curve_data(client.get("/").text)
    etf = curve_data(client.get("/?asset=1").text)
    assert (everything["points"][0][0], etf["points"][0][0]) == ("2022-01-31", "2023-09-12")
    assert everything["estimatedUntil"] and not etf["estimatedUntil"]


def test_the_stored_curve_needs_no_provider(client: TestClient, app: FastAPI, etf_lot: int) -> None:
    client.post("/refresh")
    client.post("/history")
    before = curve_data(client.get("/").text)
    app.state.price_provider = app.state.fx_provider = None  # any call would fail
    assert client.post("/history").status_code == 204  # nothing to ask for
    assert curve_data(client.get("/").text) == before
