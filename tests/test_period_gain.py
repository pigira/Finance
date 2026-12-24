"""Period gain and Period performance: the maths, then those of a selection."""

import json
import re
from datetime import date, datetime
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import calc
from app.calc import HistoryPoint
from app.config import Settings
from app.formatting import format_money, format_percent
from app.models import Envelope
from app.providers.mock import MockFxProvider, MockProvider
from app.services import backfill, pricing
from app.services.portfolio import PortfolioView, build_portfolio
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
PERIODS = ["1w", "1m", "3m", "ytd", "1y", "5y", "all"]


def test_the_example_of_the_specification() -> None:
    """GitHub issue #11: buying more is not a gain, and counts for the time it was there."""
    points = [
        HistoryPoint(date(2026, 1, 1), 10_000, 10_000),
        HistoryPoint(date(2026, 12, 1), 20_000, 20_000),
        HistoryPoint(date(2026, 12, 31), 21_000, 20_000),
    ]
    period = calc.period_gains(points, date(2026, 1, 1))[-1]
    assert period.gain_eur == pytest.approx(1000)
    assert period.performance == pytest.approx(0.092, abs=0.0005)


def test_the_first_purchase_opens_the_period_with_its_fees() -> None:
    # Bought on 10 March for 1 000 € + 10 € of fees; 2 000 € more half-way through.
    points = [
        HistoryPoint(date(2026, 3, 10), 1_000, 1_010),
        HistoryPoint(date(2026, 3, 20), 3_050, 3_010),
        HistoryPoint(date(2026, 3, 30), 3_110, 3_010),
    ]
    bought, _, last = calc.period_gains(points, date(2025, 12, 31))
    assert (bought.gain_eur, bought.average_capital_eur) == (-10, 1_010)
    assert (last.gain_eur, last.average_capital_eur) == (100, 2_010)


def test_a_sale_takes_capital_out_for_the_rest_of_the_period() -> None:
    points = [
        HistoryPoint(date(2026, 1, 1), 1_000, 800),
        HistoryPoint(date(2026, 1, 6), 500, 300),
        HistoryPoint(date(2026, 1, 11), 600, 300),
    ]
    last = calc.period_gains(points, date(2026, 1, 1))[-1]
    assert (last.gain_eur, last.average_capital_eur) == (100, 750)


def test_ytd_on_the_first_of_january_is_the_gain_of_that_day() -> None:
    today = date(2026, 1, 1)
    start = calc.period_starts(today, date(2024, 5, 2))["ytd"]
    assert start == date(2025, 12, 31)
    # 500 € bought the same day are no gain, and had no time to count.
    points = [HistoryPoint(start, 1_000, 900), HistoryPoint(today, 1_520, 1_400)]
    last = calc.period_gains(points, start)[-1]
    assert last.gain_eur == pytest.approx(20)
    assert last.performance == pytest.approx(0.02)


@pytest.mark.parametrize(
    "points",
    [
        # Sold in full before the Period.
        [HistoryPoint(date(2026, 1, 1), 0, -200), HistoryPoint(date(2026, 1, 31), 0, -200)],
        # Almost all the value sold at a high price on the first days.
        [
            HistoryPoint(date(2026, 1, 1), 100, 100),
            HistoryPoint(date(2026, 1, 2), 0, -400),
            HistoryPoint(date(2026, 1, 31), 0, -400),
        ],
    ],
)
def test_no_percentage_without_a_positive_average_capital(points: list[HistoryPoint]) -> None:
    last = calc.period_gains(points, date(2026, 1, 1))[-1]
    assert last.performance is None
    assert last.gain_eur == points[-1].gain_eur - points[0].gain_eur


# ---- the gains of a selection --------------------------------------------------------------


@pytest.fixture
def view(app: FastAPI, session: Session, settings: Settings):
    """The dashboard once prices are refreshed and the history is stored."""

    def build(now: datetime = NOON, **selection) -> PortfolioView:
        prices, rates = MockProvider(now.date()), MockFxProvider(now.date())
        pricing.refresh_all(session, prices, rates, settings, now=now)
        backfill.run(app.state.session_factory, prices, rates, settings, now)
        session.expire_all()
        return build_portfolio(session, settings, now, **selection)

    return build


@pytest.fixture
def everything_everywhere(session: Session, settings: Settings, pea: Envelope) -> None:
    """Four Assets in two Envelopes: foreign, in pence, priced by hand in both Envelopes at
    different dates, sold in part and in full."""
    msft = add_lot(session, settings, MSFT_LOT_A)
    etf = add_lot(session, settings, EUR_ETF_LOT)
    closed = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    add_lot(session, settings, GBX_ETF_LOT)
    add_lot(session, settings, MANUAL_FUND_LOT)
    in_pea = {"envelope_id": str(pea.id), "trade_date": "10/03/2026", "unit_price": "14"}
    add_lot(session, settings, {**MANUAL_FUND_LOT, **in_pea})
    sell(session, msft, {**MSFT_SALE, "quantity": "2"})
    sell(session, etf, {**ETF_SALE, "trade_date": "12/11/2026"})
    sell(session, closed, {**FULL_ETF_SALE, "trade_date": "02/02/2026"})


def test_since_purchase_the_period_gain_is_the_total_gain(
    everything_everywhere: None, view, pea: Envelope
) -> None:
    for envelope_id in (None, 1, pea.id):
        for asset_id in (None, 1, 2, 3, 4):
            result = view(envelope_id=envelope_id, asset_id=asset_id)
            assert result.progress.gains["all"].gain_eur == pytest.approx(
                result.total_performance.pl_eur
            )


def test_the_gains_of_the_envelopes_add_up_to_those_of_everything(
    everything_everywhere: None, view
) -> None:
    everything = view()
    assert len(everything.envelope_bar) == 2
    for code in PERIODS:
        parts = [entry.progress.gains[code].gain_eur for entry in everything.envelope_bar]
        assert sum(parts) == pytest.approx(everything.progress.gains[code].gain_eur), code


def test_the_bar_and_the_rows_say_what_selecting_them_would(
    everything_everywhere: None, view, pea: Envelope
) -> None:
    everything = view()
    assert everything.portfolio_progress == everything.progress
    for entry in everything.envelope_bar:
        selected = view(envelope_id=entry.envelope.id)
        assert selected.progress == entry.progress
        assert selected.portfolio_progress == everything.progress
        for row in selected.table.positions:
            alone = view(envelope_id=entry.envelope.id, asset_id=row.asset.id)
            assert alone.progress == row.progress
    for row in everything.table.positions:
        assert view(asset_id=row.asset.id).progress == row.progress


def test_a_position_sold_in_full_counts_until_its_sale(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    # 10 shares bought in 2023, all sold on 2 March 2026 for 10 x 95 - 1 €.
    sell(session, etf_lot, {**FULL_ETF_SALE, "trade_date": "02/03/2026"})
    gains = view().progress.gains
    end_of_2025 = date(2025, 12, 31)
    close = MockProvider(TODAY).get_history("IWDA.AS", end_of_2025, end_of_2025).points[0].close
    assert gains["ytd"].gain_eur == pytest.approx(949 - 10 * close)
    assert gains["ytd"].performance is not None
    # Nothing was held over the last month.
    assert (gains["1m"].gain_eur, gains["1m"].performance) == (0, None)


def test_selling_one_asset_to_buy_another_is_no_gain_beyond_the_fees(
    view, session: Session, settings: Settings
) -> None:
    fund = add_lot(session, settings, {**MANUAL_FUND_LOT, "quantity": "100"})
    other = {**MANUAL_FUND_LOT, "isin": "FR0000120271", "name": "Autre fonds"}
    before = view().progress.gains["ytd"]
    assert before.gain_eur == pytest.approx(0)
    swap = {"trade_date": "02/03/2026", "quantity": "50", "unit_price": "10"}
    sell(session, fund, {**swap, "fees": "3"})
    add_lot(session, settings, {**other, **swap, "fees": "2"})
    after = view().progress.gains["ytd"]
    assert after.gain_eur == pytest.approx(-5)
    # The swap neither adds nor removes capital, but for its fees.
    assert after.average_capital_eur == pytest.approx(1000, abs=5)


def test_a_foreign_purchase_counts_at_its_own_rate(
    view, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, {**MSFT_LOT_A, "trade_date": "11/11/2026"})
    result = view()
    # (10 x 400 + 1) / 1.09: the only capital, since a first purchase opens the Period.
    for code in PERIODS:
        gain = result.progress.gains[code]
        assert gain.average_capital_eur == pytest.approx(4001 / 1.09)
        assert gain.gain_eur == pytest.approx(result.totals.value_eur - 4001 / 1.09)


def test_a_first_purchase_today_has_a_performance(
    view, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "16/11/2026"})
    result = view()
    assert result.progress.gains["ytd"].performance == pytest.approx(result.totals.pl_pct)


def test_ytd_on_the_first_of_january_starts_the_day_before(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    new_year = datetime(2026, 1, 1, 11, 0)
    result = view(new_year)
    end_of_2025 = date(2025, 12, 31)
    prices = MockProvider(new_year.date())
    close = prices.get_history("IWDA.AS", end_of_2025, end_of_2025).points[0].close
    gain = result.progress.gains["ytd"]
    assert gain.gain_eur == pytest.approx(result.totals.value_eur - 10 * close)
    assert gain.average_capital_eur == pytest.approx(10 * close)


def test_a_gain_is_estimated_when_its_starting_value_is(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    assert view().progress.estimated == frozenset()
    add_lot(session, settings, MANUAL_FUND_LOT)
    # From before the first purchase (31/01/2022), nothing depends on a past price.
    assert view().progress.estimated == frozenset(PERIODS) - {"5y", "all"}


def test_a_gain_waits_for_the_history(session: Session, settings: Settings, etf_lot: int) -> None:
    result = build_portfolio(session, settings, NOON)
    assert not result.progress.is_ready
    assert not result.envelope_bar[0].progress.is_ready


def test_a_row_reduced_to_one_origin_has_no_gain_of_its_own(view, etf_lot: int) -> None:
    (row,) = view(origin="standard").table.positions
    assert row.progress is None


# ---- the page ----------------------------------------------------------------------------------


def page(client: TestClient, url: str = "/") -> str:
    return unescape(client.get(url).text)


def element(html: str, element_id: str, closing: str) -> str:
    return html.split(f'id="{element_id}"')[1].split(closing)[0]


def by_period(markup: str) -> list[str]:
    """The text of what depends on the Period, for each of them in order."""
    parts = re.split(r"<span :hidden=\"\$store\.ui\.period !== '\w+'\"[^>]*>", markup)[1:]
    return [" ".join(re.sub(r"<.*?>", " ", part).split()) for part in parts]


def test_each_period_has_its_gain_in_the_key_figure_the_row_and_the_bar(
    client: TestClient, session: Session, settings: Settings, etf_lot: int
) -> None:
    client.post("/refresh")
    client.post("/history")
    session.expire_all()
    gains = build_portfolio(session, settings).progress.gains
    html = page(client)

    key_figure = by_period(element(html, "period-gain", '<p class="kpi-sub">'))
    labels, figures = key_figure[:7], key_figure[7:]
    assert labels == [
        "Gain 1 semaine",
        "Gain 1 mois",
        "Gain 3 mois",
        "Gain YTD",
        "Gain 1 an",
        "Gain 5 ans",
        "Gain depuis l'achat",
    ]
    row = by_period(element(html, "gain-1", "</td>"))
    assert row == labels + figures  # a single Asset: the same figures
    bar = by_period(element(html, "envelope-performance-1", "</button>"))
    for code, figure, performance in zip(PERIODS, figures, bar, strict=True):
        amount = format_money(gains[code].gain_eur, signed=True)
        percent = format_percent(gains[code].performance, signed=True)
        amount, percent = " ".join(amount.split()), " ".join(percent.split())
        assert amount in figure and percent in figure and percent in performance


def test_the_gains_wait_for_the_history_then_replace_themselves(
    client: TestClient, etf_lot: int
) -> None:
    html = page(client)
    waiting = ["period-gain", "envelope-performance-all", "envelope-performance-1", "gain-1"]
    for element_id in waiting:
        assert "chargement de l'historique" in element(html, element_id, "</p>")
    section = element(html, "history", ">")
    assert "hx-select-oob=" in section
    asked = re.search(r'hx-select-oob="(.*?)"', section)[1].split(",")
    assert asked == [f"#{element_id}" for element_id in waiting]

    client.post("/history")
    assert "chargement de l'historique" not in page(client)


def test_a_row_reduced_to_one_origin_says_that_it_has_no_gain(
    client: TestClient, etf_lot: int
) -> None:
    client.post("/history")
    cell = element(page(client, "/?origin=standard"), "gain-1", "</td>")
    assert "non calculé par origine" in cell and "data-gain" not in cell


# ---- the "Performance" curve -------------------------------------------------------------------


def test_the_performance_curve_ends_like_the_key_figure(
    everything_everywhere: None, view, pea: Envelope
) -> None:
    for envelope_id in (None, 1, pea.id):
        for asset_id in (None, 1, 2, 3, 4):
            result = view(envelope_id=envelope_id, asset_id=asset_id)
            days = [point.day for point in result.curve.points]
            for period in result.curve.periods:
                gains = result.curve.gains[period.code]
                # One per point of the Period, as app.js cuts them out.
                assert len(gains) == sum(day >= period.start for day in days)
                expected = result.progress.gains[period.code]
                assert gains[-1].gain_eur == pytest.approx(expected.gain_eur)
                assert gains[-1].performance == (
                    expected.performance and pytest.approx(expected.performance)
                )


def test_the_performance_curve_starts_from_zero(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    curve = view().curve
    for period in curve.periods:
        if period.start >= curve.points[0].day:
            assert curve.gains[period.code][0].performance == 0
        else:
            # Zero is the day before the first purchase, which app.js adds; that evening,
            # its fees already count: 10 x 80 + 2 €.
            assert (curve.points[0].day - period.start).days >= 1
            value = curve.points[0].value_eur
            assert curve.gains[period.code][0].performance == pytest.approx((value - 802) / 802)


def test_the_chart_offers_three_views(client: TestClient, etf_lot: int) -> None:
    client.post("/history")
    section = element(page(client), "history", "</section>")
    views = element(section, "chart-views", "</div>")
    assert re.findall(r">([^<>]+)</button>", views) == ["Valeur", "Performance", "Versements"]
    assert "depuis le début de la période" in section.split("Voir les chiffres")[1]
    data = json.loads(section.split('x-ref="data">')[1].split("</script>")[0])
    assert set(data["gains"]) == set(PERIODS)
    assert len(data["gains"]["all"]) == len(data["points"])
