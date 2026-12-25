"""Expected dividends: the pure rules, then the whole dividends demo, as of 30/06/2026."""

import json
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import dividends
from app.config import Settings
from app.models import Asset, DividendEvent, FxRate, Income
from app.providers.base import ProviderError, PublishedDividend
from app.providers.demo import FIXTURES_DIR, DemoFxProvider, DemoProvider
from app.services import expected, lots
from tests.conftest import lot_form, sale_form
from tests.conftest import sales as sales_service
from tests.test_income import DEMO_FILE, EXPECTED, import_file

TODAY = date(2026, 6, 30)
ALWAYS_HELD = [(date(2020, 1, 1), 10.0)]
SINCE = date(2025, 1, 1)
EX_DATE = date(2026, 3, 2)


def published(ex_date: date, amount: float | None = 1.0) -> PublishedDividend:
    return PublishedDividend(ex_date, amount, "EUR")


def plan(*events: PublishedDividend) -> list[tuple[date, str, float | None]]:
    rows = dividends.plan(events, ALWAYS_HELD, TODAY)
    return [(row.ex_date, row.status, row.amount_per_share) for row in rows]


def pending(
    *events: PublishedDividend,
    paid: tuple[tuple[date, float], ...] = (),
    quantities: list[tuple[date, float]] = ALWAYS_HELD,
    today: date = TODAY,
) -> list[tuple[date, str]]:
    rows = dividends.pending(events, quantities, paid, SINCE, today)
    return [(row.ex_date, row.status) for row in rows]


# ---- the plan of the next 12 months -----------------------------------------------------

MONTHLY = json.loads((FIXTURES_DIR / "projection_mensuelle.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", MONTHLY["cas"], ids=lambda case: case["nom"])
def test_a_monthly_payer_has_twelve_rows(case: dict) -> None:
    events = [published(date.fromisoformat(day), amount) for day, amount in MONTHLY["history"]]
    if case["announced"]:
        events.append(published(date.fromisoformat(case["announced"]["ex_date"]), None))

    rows = [[ex_date.isoformat(), status] for ex_date, status, _ in plan(*events)]
    assert len(rows) == 12
    assert rows == case["planning"]


def test_an_announcement_takes_the_amount_of_the_projection_it_replaces() -> None:
    summer, winter = published(date(2025, 8, 11), 0.3), published(date(2025, 12, 11), 0.9)
    announced = published(date(2026, 8, 20), None)
    assert plan(summer, winter, announced) == [
        (date(2026, 8, 20), "confirme", 0.3),
        (date(2026, 12, 11), "estime", 0.9),
    ]
    (row, _) = dividends.plan([summer, winter, announced], ALWAYS_HELD, TODAY)
    assert row.amount_is_estimated


def test_an_announcement_replacing_nothing_takes_the_last_amount() -> None:
    earlier, last = published(date(2025, 12, 11), 0.9), published(date(2026, 5, 11), 0.5)
    rows = plan(earlier, last, published(date(2026, 9, 1), None))
    assert rows[0] == (date(2026, 9, 1), "confirme", 0.5)
    assert len(rows) == 3


def test_a_first_announcement_has_no_amount() -> None:
    (row,) = dividends.plan([published(date(2026, 9, 1), None)], ALWAYS_HELD, TODAY)
    assert (row.amount_per_share, row.amount) == (None, None)


@pytest.mark.parametrize(("days", "rows"), [(30, 1), (31, 2)])
def test_a_projection_is_replaced_up_to_30_days_away(days: int, rows: int) -> None:
    announced = published(date(2026, 9, 1) + timedelta(days=days), None)
    assert len(plan(published(date(2025, 9, 1)), announced)) == rows


def test_the_plan_starts_tomorrow_and_lasts_12_months() -> None:
    a_year_ago, tomorrow = published(date(2025, 6, 30)), published(date(2025, 7, 1))
    assert plan(a_year_ago, tomorrow) == [(date(2026, 7, 1), "estime", 1.0)]
    # The one of today is past: the plan has the next one, a year later.
    assert plan(published(TODAY)) == [(date(2027, 6, 30), "estime", 1.0)]


def test_29_february_is_projected_on_the_28th() -> None:
    rows = dividends.plan([published(date(2028, 2, 29))], ALWAYS_HELD, date(2028, 6, 30))
    assert [row.ex_date for row in rows] == [date(2029, 2, 28)]


# ---- what is pending --------------------------------------------------------------------


@pytest.mark.parametrize(("days", "is_settled"), [(1, True), (90, True), (120, True), (121, False)])
def test_a_payment_settles_up_to_120_days_later(days: int, is_settled: bool) -> None:
    paid = ((EX_DATE + timedelta(days=days), 10.0),)
    assert pending(published(EX_DATE), paid=paid) == (
        [] if is_settled else [(EX_DATE, "attendu_non_recu")]
    )


def test_a_payment_settles_only_the_closest_earlier_one() -> None:
    before, after = published(date(2026, 1, 5)), published(date(2026, 4, 7))
    paid = ((date(2026, 3, 20), 10.0),)
    assert pending(before, published(EX_DATE), after, paid=paid) == [
        (date(2026, 1, 5), "attendu_non_recu"),
        (date(2026, 4, 7), "attendu_non_recu"),
    ]


def test_a_payment_skips_a_date_on_which_nothing_was_held() -> None:
    sold = [(date(2020, 1, 1), 10.0), (date(2026, 3, 10), 0.0)]
    events = [published(EX_DATE), published(date(2026, 4, 7))]
    assert pending(*events, quantities=sold, paid=((date(2026, 4, 20), 10.0),)) == []


def test_a_cancelled_payment_settles_nothing() -> None:
    paid = ((date(2026, 3, 9), 10.0), (date(2026, 3, 12), -10.0))
    assert len(pending(published(EX_DATE), paid=paid)) == 1
    assert pending(published(EX_DATE), paid=(*paid, (date(2026, 3, 16), 10.0))) == []


@pytest.mark.parametrize(
    ("days", "status"), [(0, "attendu"), (60, "attendu"), (61, "attendu_non_recu")]
)
def test_it_is_not_received_after_60_days(days: int, status: str) -> None:
    today = EX_DATE + timedelta(days=days)
    assert pending(published(EX_DATE), today=today) == [(EX_DATE, status)]


def test_pending_covers_12_months_after_the_first_income() -> None:
    assert pending(published(date(2025, 6, 30)), published(date(2025, 7, 1))) == [
        (date(2025, 7, 1), "attendu_non_recu")
    ]
    assert dividends.pending([published(EX_DATE)], ALWAYS_HELD, [], EX_DATE, TODAY) == []
    assert dividends.pending([published(EX_DATE)], ALWAYS_HELD, [], None, TODAY) == []


def test_the_quantity_is_the_one_held_the_day_before() -> None:
    quantities = [(date(2026, 1, 5), 10.0), (EX_DATE, 15.0)]
    (row,) = dividends.pending([published(EX_DATE, 2.0)], quantities, [], SINCE, TODAY)
    assert (row.quantity, row.amount) == (10.0, 20.0)
    (row,) = dividends.plan([published(EX_DATE, 2.0)], quantities, TODAY)
    assert row.quantity == 15.0


# ---- the demo: attendu.json ---------------------------------------------------------------


@pytest.fixture
def settings(dividends_demo: Settings) -> Settings:
    return dividends_demo


@pytest.fixture
def imported(client: TestClient) -> None:
    assert import_file(client, DEMO_FILE) == 17


def as_in_the_file(rows: list[expected.Row]) -> list[dict]:
    return [
        {
            "ex_date": row.dividend.ex_date.isoformat(),
            "compte": row.envelope.name,
            "ticker": row.asset.ticker,
            "quantite": row.dividend.quantity,
            "montant": pytest.approx(row.dividend.amount),
            "devise": row.dividend.currency,
            "statut": row.dividend.status,
        }
        for row in rows
    ]


def test_the_plan_of_the_demo(session: Session, settings: Settings, imported: None) -> None:
    view = expected.build(session, settings)
    assert as_in_the_file(view.plan) == EXPECTED["planning_12_mois"]
    assert round(view.plan_eur, 2) == EXPECTED["attendu_12_mois_eur"] == 210.53
    assert "ASML.AS" not in {row.asset.ticker for row in view.plan + view.pending}
    assert view.plan[0].dividend.pay_date == date(2026, 8, 13)


def test_what_is_pending_in_the_demo(session: Session, settings: Settings, imported: None) -> None:
    view = expected.build(session, settings)
    assert as_in_the_file(view.pending) == EXPECTED["en_attente"]
    assert round(view.pending_eur, 2) == EXPECTED["valeurs_de_controle"]["en_attente_eur"] == 139.33


def test_nothing_is_pending_before_the_first_import(session: Session, settings: Settings) -> None:
    view = expected.build(session, settings)
    assert (len(view.plan), view.pending, view.pending_eur) == (10, [], 0)


@pytest.mark.parametrize(("kind", "left"), [("dividende", 2), ("indemnite", 3)])
def test_a_compensation_settles_nothing(
    client: TestClient, session: Session, settings: Settings, imported: None, kind: str, left: int
) -> None:
    header = DEMO_FILE.splitlines()[0]
    row = f"2026-06-30;Demo PEA;{kind};BNP Paribas;FR0000131104;EUR;84;0;84;;;demo"
    assert import_file(client, f"{header}\n{row}\n") == 1
    assert len(expected.build(session, settings).pending) == left


# ---- refresh -------------------------------------------------------------------------------


class Provider(DemoProvider):
    """The demo, with other answers for some tickers; an exception is raised."""

    def __init__(self) -> None:
        self.dividends: dict[str, list[PublishedDividend] | Exception] = {}
        self.announced: dict[str, PublishedDividend | None | Exception] = {}
        self.asked: list[str] = []

    def get_dividends(self, ticker: str) -> list[PublishedDividend]:
        self.asked.append(ticker)
        return self._answer(self.dividends, ticker, super().get_dividends)

    def get_announced_dividend(self, ticker: str) -> PublishedDividend | None:
        return self._answer(self.announced, ticker, super().get_announced_dividend)

    @staticmethod
    def _answer(answers, ticker, default):
        answer = answers[ticker] if ticker in answers else default(ticker)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def provider() -> Provider:
    return Provider()


@pytest.fixture
def refresh(app: FastAPI, session: Session, settings: Settings, provider: Provider):
    def run() -> tuple[int, int]:
        report = expected.run(app.state.session_factory, provider, DemoFxProvider(), settings)
        session.expire_all()
        return report.fetched, report.failed

    return run


def asset(session: Session, ticker: str) -> Asset:
    return session.scalar(select(Asset).where(Asset.ticker == ticker))


def stored(session: Session, ticker: str) -> dict[date, DividendEvent]:
    owner = DividendEvent.asset_id == asset(session, ticker).id
    return {row.ex_date: row for row in session.scalars(select(DividendEvent).where(owner))}


def test_a_refresh_rewrites_what_is_published(refresh, session: Session, provider) -> None:
    announced, last = date(2026, 8, 10), date(2026, 5, 11)
    assert stored(session, "AAPL")[announced].pay_date == date(2026, 8, 13)

    # A split halves the past amounts, and the announcement is withdrawn.
    provider.dividends["AAPL"] = [PublishedDividend(last, 0.13, "USD")]
    provider.announced["AAPL"] = None
    refresh()
    refresh()
    rows = stored(session, "AAPL")
    assert {day: row.amount_per_share for day, row in rows.items()} == {last: 0.13}


def test_the_payment_date_of_an_announcement_is_kept(refresh, session: Session, provider) -> None:
    ex_date = date(2026, 8, 10)
    provider.dividends["AAPL"] = [PublishedDividend(ex_date, 0.26, "USD")]
    provider.announced["AAPL"] = None
    refresh()
    assert stored(session, "AAPL")[ex_date].pay_date == date(2026, 8, 13)


def test_a_past_announcement_is_ignored(refresh, session: Session, provider) -> None:
    provider.announced["SAN.PA"] = PublishedDividend(date(2026, 6, 29), None, "")
    refresh()
    assert date(2026, 6, 29) not in stored(session, "SAN.PA")
    provider.announced["SAN.PA"] = PublishedDividend(TODAY, None, "")
    refresh()
    row = stored(session, "SAN.PA")[TODAY]
    assert (row.amount_per_share, row.currency) == (None, "EUR")


def test_a_failure_keeps_what_was_stored(refresh, session: Session, provider) -> None:
    before = set(stored(session, "AAPL"))
    provider.dividends["AAPL"] = ProviderError("timed out")
    assert refresh() == (6, 1)
    assert set(stored(session, "AAPL")) == before

    # Without the calendar, the past is refreshed and the known announcement stays.
    provider.dividends["AAPL"] = [PublishedDividend(date(2026, 5, 11), 0.26, "USD")]
    provider.announced["AAPL"] = ProviderError("timed out")
    assert refresh() == (6, 1)
    assert set(stored(session, "AAPL")) == {date(2026, 5, 11), date(2026, 8, 10)}


def test_an_asset_without_data_expects_nothing(
    refresh, session: Session, settings: Settings, provider, imported: None
) -> None:
    provider.dividends["VWRL.AS"] = []
    assert refresh() == (7, 0)
    view = expected.build(session, settings)
    assert "VWRL.AS" not in {row.asset.ticker for row in view.plan + view.pending}


def test_assets_sold_less_than_12_months_ago_are_refreshed(
    refresh, session: Session, settings: Settings, provider
) -> None:
    refresh()
    assert "ASML.AS" in provider.asked  # sold on 01/09/2025
    sale = next(row for row in asset(session, "ASML.AS").transactions if row.is_sale)
    earlier = {"trade_date": "2025-06-30", "quantity": "2", "unit_price": "700"}
    sales_service.update_sale(session, sale, sale_form(earlier))
    provider.asked.clear()
    refresh()
    assert "ASML.AS" not in provider.asked


def test_another_ticker_forgets_the_dividends(session: Session, settings: Settings) -> None:
    lot = asset(session, "SAN.PA").transactions[0]
    values = {
        **{"isin": "FR0000120578", "name": "Sanofi", "asset_type": "stock", "exchange": "PAR"},
        **{"currency": "EUR", "trade_date": "2025-01-15", "quantity": "10", "unit_price": "95"},
        **{"ticker": "SNW.DE", "envelope_id": str(lot.envelope_id)},
    }
    lots.update_lot(session, lot, lot_form(values), settings)
    assert stored(session, "SNW.DE") == {}


def test_a_manual_price_expects_nothing(session: Session, settings: Settings) -> None:
    asset(session, "SAN.PA").manual_price = True
    session.commit()
    plan_of = expected.build(session, settings).plan
    assert "SAN.PA" not in {row.asset.ticker for row in plan_of}


def test_an_unknown_currency_is_the_one_of_the_quote(refresh, session: Session, provider) -> None:
    pence = asset(session, "BNP.PA")
    pence.currency, pence.price_scale = "GBP", 0.01
    session.commit()
    provider.dividends["BNP.PA"] = [PublishedDividend(date(2026, 5, 18), 420.0, "")]
    refresh()
    row = stored(session, "BNP.PA")[date(2026, 5, 18)]
    assert (row.amount_per_share, row.currency) == (pytest.approx(4.2), "GBP")


def test_the_rate_of_a_dividend_in_another_currency_is_fetched(
    refresh, session: Session, settings: Settings
) -> None:
    session.query(FxRate).delete()
    session.commit()
    view = expected.build(session, settings)
    assert view.plan[0].amount_eur is None
    assert view.plan_eur == pytest.approx(48 + 84)  # what has a rate

    refresh()
    assert expected.build(session, settings).plan_eur == pytest.approx(210.53, abs=0.01)


def test_a_failed_rate_is_reported_and_the_last_one_kept(
    app: FastAPI, session: Session, settings: Settings, provider
) -> None:
    class NoRates(DemoFxProvider):
        def get_rate(self, currency, on_date):
            raise ProviderError("timed out")

    session.delete(session.get(FxRate, ("USD", TODAY)))
    session.get(FxRate, ("USD", date(2026, 6, 29))).source = "demo"  # fetched yesterday
    session.commit()
    report = expected.run(app.state.session_factory, provider, NoRates(), settings)
    assert (report.failed, report.rates_failed) == (0, 1)
    assert expected.build(session, settings).plan_eur == pytest.approx(210.53, abs=0.01)


def test_yahoo_never_creates_income(refresh, session: Session) -> None:
    refresh()
    assert session.scalar(select(func.count()).select_from(Income)) == 0
