"""The "Dividendes" page, on the dividends demo, as of 30/06/2026."""

import json
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from html import unescape
from itertools import chain, repeat

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import timeutil
from app.config import Settings
from app.dividends import plan_months
from app.formatting import HIDDEN, NBSP
from app.models import Asset, DividendEvent, FxRate
from app.providers.base import FxQuote, ProviderError
from app.providers.demo import DemoFxProvider
from app.schemas import EnvelopeForm
from app.services import dividends_page, envelopes, expected
from app.timeutil import utc_now
from app.web import PRIVATE_COOKIE
from tests.test_dividends import Provider
from tests.test_income import DEMO_FILE, HEADER, import_file, income_row


@pytest.fixture
def settings(dividends_demo: Settings) -> Settings:
    return dividends_demo


@pytest.fixture
def imported(client: TestClient) -> None:
    assert import_file(client, DEMO_FILE) == 17


def text_of(markup: str) -> str:
    """What is read, on one line."""
    markup = re.sub(r"<script.*?</script>", "", markup, flags=re.DOTALL)
    return " ".join(re.sub(r"<[^>]*>", " ", unescape(markup)).replace(NBSP, " ").split())


def get(client: TestClient, url: str = "/dividendes") -> str:
    answer = client.get(url)
    assert answer.status_code == 200
    return answer.text


def key_figures(page: str) -> dict[str, tuple[str, str]]:
    """Label -> value and note under it."""
    cards = re.findall(r'<article class="card kpi".*?</article>', page, re.DOTALL)
    parts = [re.findall(r"<(?:h2|p) .*?</(?:h2|p)>", card, re.DOTALL) for card in cards]
    return {text_of(label): (text_of(value), text_of(note)) for label, value, note in parts}


# ---- key figures -----------------------------------------------------------------


def test_the_key_figures_of_the_demo(client: TestClient, imported: None) -> None:
    figures = key_figures(get(client))
    assert {label: value for label, (value, _) in figures.items()} == {
        "Reçu en 2026": "29,62 €",
        "Reçu au total": "225,62 €",
        "Attendu sur 12 mois": "210,53 €",
        "Rendement sur coût": "2,37 %",
    }
    notes = [note for _, note in figures.values()]
    assert [re.match(r"\w+", note)[0] for note in notes] == ["net", "net", "brut", "brut"]


def test_the_page_is_in_the_navigation(client: TestClient) -> None:
    assert 'href="/dividendes"' in client.get("/").text
    link = re.search(r'<a class="nav-link" href="/dividendes"[^>]*>', get(client))[0]
    assert 'aria-current="page"' in link


# ---- the plan and what is pending --------------------------------------------------


def section(page: str, name: str) -> str:
    found = re.search(rf'<section [^>]*aria-labelledby="{name}-title".*?</section>', page, re.S)
    return found[0] if found else ""


def cells(markup: str) -> list[dict[str, str]]:
    """The rows of a table, by column."""
    markup = markup.replace('<td class="col-asset">', '<td data-label="Titre">')
    rows = re.findall(r'<tr class="position-row">.*?</tr>', markup, re.DOTALL)
    named = r'<td[^>]*data-label="([^"]*)"[^>]*>(.*?)</td>'
    return [{k: text_of(v) for k, v in re.findall(named, row, re.DOTALL)} for row in rows]


def test_the_plan_is_grouped_by_month(client: TestClient, imported: None) -> None:
    plan = section(get(client), "plan")
    months = re.findall(r'<tr class="month-row">.*?</tr>', plan, re.DOTALL)
    assert [text_of(month) for month in months] == [
        "Août 2026 1,73 €",
        "Septembre 2026 16,67 €",
        "Novembre 2026 1,67 €",
        "Décembre 2026 18,33 €",
        "Février 2027 1,73 €",
        "Mars 2027 13,33 €",
        "Avril 2027 48,00 €",
        "Mai 2027 85,73 €",
        "Juin 2027 23,33 €",
    ]
    rows = cells(plan)
    assert len(rows) == 10
    assert rows[6] == {
        "Détachement": "20/04/2027",
        "Titre": "Sanofi",
        "Compte": "Demo PEA",
        "Paiement": "— non connu",
        "Par action": "3,20 € estimé",
        "Quantité": "15",
        "Brut": "48,00 €",
        "Statut": "Date estimée",
    }


def test_an_unpublished_amount_is_estimated_even_on_a_confirmed_date(
    client: TestClient, session: Session, imported: None
) -> None:
    apple = cells(section(get(client), "plan"))[0]
    assert (apple["Détachement"], apple["Paiement"]) == ("10/08/2026", "13/08/2026")
    assert (apple["Statut"], apple["Par action"]) == ("Date confirmée", "0,26 $")

    announced = select(DividendEvent).where(DividendEvent.ex_date == date(2026, 8, 10))
    session.scalars(announced).one().amount_per_share = None
    session.commit()
    apple = cells(section(get(client), "plan"))[0]
    assert (apple["Statut"], apple["Par action"]) == ("Date confirmée", "0,25 $ estimé")


def test_what_is_pending_has_its_own_total(client: TestClient, imported: None) -> None:
    pending = section(get(client), "pending")
    assert "139,33 €" in text_of(pending.split("</header>")[0])
    rows = [(row["Titre"], row["Quantité"], row["Statut"]) for row in cells(pending)]
    assert [(quantity, status) for _, quantity, status in rows] == [
        ("10", "Non reçu"),
        ("20", "Attendu"),
        ("40", "Attendu"),
    ]
    assert rows[0][0] == "Sanofi"
    assert "estimé" not in cells(pending)[0]["Par action"]


def test_nothing_pending_shows_no_section(client: TestClient) -> None:
    assert section(get(client), "pending") == ""


def test_an_unknown_amount_or_rate_is_said_and_left_out(
    client: TestClient, session: Session, imported: None
) -> None:
    session.query(FxRate).delete()
    session.commit()
    page = get(client)
    apple = cells(section(page, "plan"))[0]
    assert apple["Brut"] == "— taux de change inconnu"
    value, note = key_figures(page)["Attendu sur 12 mois"]
    assert value == "132,00 €"  # Sanofi and BNP, in EUR
    assert "8 lignes sans montant" in note
    assert "8 lignes sans montant" in key_figures(page)["Rendement sur coût"][1]
    months = re.findall(r'<tr class="month-row">.*?</tr>', page, re.DOTALL)
    assert text_of(months[0]) == "Août 2026 — aucun montant connu"
    assert text_of(months[7]) == "Mai 2027 1 ligne sans montant, non comptée 84,00 €"


# ---- the chart of the plan -----------------------------------------------------------


def bars(page: str) -> dict[str, str]:
    """What is written on the chart without hovering: month -> amount."""
    months = re.findall(r'<li class="plan-month.*?</li>', section(page, "plan"), re.DOTALL)
    written = r'plan-label">(.*?)</span>.*?plan-amount">(.*?)</span>\s*<span class="plan-bar'
    found = [re.search(written, month, re.DOTALL) for month in months]
    return {text_of(label): text_of(amount) for label, amount in (f.groups() for f in found)}


def tips(page: str) -> dict[str, str]:
    """The detail of each bar, by Envelope."""
    found = re.findall(
        r'<li class="plan-month[^>]*data-tip="([^"]*)".*?plan-label">(.*?)</span>', page, re.DOTALL
    )
    return {text_of(label): text_of(tip) for tip, label in found}


def test_the_plan_has_a_bar_per_month_even_without_dividend(
    client: TestClient, imported: None
) -> None:
    page = get(client)
    assert bars(page) == {
        "Juillet 2026": "Rien",
        "Août 2026": "1,73 €",
        "Septembre 2026": "16,67 €",
        "Octobre 2026": "Rien",
        "Novembre 2026": "1,67 €",
        "Décembre 2026": "18,33 €",
        "Janvier 2027": "Rien",
        "Février 2027": "1,73 €",
        "Mars 2027": "13,33 €",
        "Avril 2027": "48,00 €",
        "Mai 2027": "85,73 €",
        "Juin 2027": "23,33 €",
    }
    amounts = [a.removesuffix(" €").replace(",", ".") for a in bars(page).values() if a != "Rien"]
    # To the cent: each amount is rounded on its own.
    assert sum(map(float, amounts)) == pytest.approx(210.53, abs=0.03)
    assert "210,53 €" in text_of(section(page, "plan").split("</header>")[0])


def legend(page: str) -> dict[str, int]:
    """The colour of each Envelope in the chart of the plan."""
    entry = r'var\(--series-(\d)\)"></span>([^<]*)</li>'
    return {text_of(name): int(slot) for slot, name in re.findall(entry, section(page, "plan"))}


def test_the_detail_of_the_plan_is_shown_on_demand(client: TestClient, imported: None) -> None:
    plan = section(get(client), "plan")
    # Native, so that it opens without Alpine, which comes from a CDN.
    opening = re.search(r'<details [^>]*id="plan-detail"[^>]*>', plan)[0]
    assert not re.search(r"\s(open|hidden)[\s>]", opening)
    detail = plan[plan.index(opening) :]
    assert "Afficher le détail" in text_of(re.search(r"<summary.*?</summary>", detail, re.S)[0])
    assert len(cells(detail)) == 10
    assert plan.index('class="plan-chart"') < plan.index(opening)
    # The choice is in the store of the page, which outlives the refresh of this part. Alpine
    # only runs inside an x-data.
    assert "$store.ui.isOpen('plan-detail')" in opening
    assert " x-data>" in plan[: plan.index(">") + 1]


def test_the_chart_and_the_plan_are_of_the_same_day(
    session: Session, settings: Settings, monkeypatch
) -> None:
    sanofi = session.scalar(select(Asset).where(Asset.ticker == "SAN.PA"))
    session.add(
        DividendEvent(
            asset_id=sanofi.id,
            ex_date=date(2026, 6, 30),
            amount_per_share=1.0,
            currency="EUR",
            fetched_at=utc_now(),
        )
    )
    session.commit()
    # Midnight passes in Amsterdam after the first reading of the clock.
    readings = chain([datetime(2026, 6, 29, 21, 59)], repeat(datetime(2026, 6, 29, 22, 1)))
    for module in (timeutil, dividends_page):
        monkeypatch.setattr(module, "utc_now", lambda: next(readings), raising=False)
    view = dividends_page.build(session, settings)
    assert date(2026, 6, 30) in [row.dividend.ex_date for row in view.expected.plan]
    assert [row for month in view.months for row in month.rows] == view.expected.plan


def test_what_is_pending_stays_visible_before_the_plan(client: TestClient, imported: None) -> None:
    page = get(client)
    assert page.index('id="pending-title"') < page.index('id="plan-title"')
    assert "hidden" not in re.sub("aria-hidden", "", section(page, "pending"))


def test_estimated_and_published_amounts_are_told_apart(client: TestClient, imported: None) -> None:
    page = get(client)
    assert tips(page)["Août 2026"] == "1,73 € · Demo CTO"  # announced, with its amount
    assert tips(page)["Avril 2027"] == "48,00 € estimé · Demo PEA"
    assert tips(page)["Mai 2027"] == "84,00 € estimé · Demo PEA 1,73 € estimé · Demo CTO"
    assert "Juillet 2026" not in tips(page)  # nothing to detail
    hatched = {
        text_of(re.search(r'plan-label">(.*?)</span>', month)[1]): "is-estimated" in month
        for month in re.findall(r'<li class="plan-month.*?</li>', page, re.DOTALL)
    }
    assert (hatched["Août 2026"], hatched["Avril 2027"]) == (False, True)
    assert "Hachuré : montant estimé" in text_of(section(page, "plan"))


def test_an_envelope_has_the_same_colour_in_both_charts(client: TestClient, imported: None) -> None:
    page = get(client)
    received = {series["label"]: series["color_slot"] for series in chart(page)["series"]}
    assert legend(page) == {name: received[name] for name in ("Demo PEA", "Demo CTO")}


def test_without_income_each_envelope_of_the_plan_has_a_colour(client: TestClient) -> None:
    # The one that expects the most first.
    assert legend(get(client)) == {"Demo PEA": 1, "Demo CTO": 2}


def test_a_month_without_known_amount_is_not_zero(
    client: TestClient, session: Session, imported: None
) -> None:
    session.query(FxRate).delete()
    session.commit()
    page = get(client)
    assert bars(page)["Août 2026"] == "— aucun montant connu"
    assert bars(page)["Juillet 2026"] == "Rien"
    assert tips(page)["Août 2026"] == "1 ligne sans montant, non comptée"
    assert bars(page)["Mai 2027"] == "84,00 € + 1 sans montant"
    assert "1 ligne sans montant, non comptée" in tips(page)["Mai 2027"]
    header = text_of(section(page, "plan").split("</header>")[0])
    assert "132,00 €" in header and "8 lignes sans montant, non comptées" in header


def test_a_plan_without_any_known_amount_has_no_zero_total(
    client: TestClient, session: Session, imported: None
) -> None:
    session.query(FxRate).delete()
    session.query(DividendEvent).filter(DividendEvent.currency == "EUR").delete()
    session.commit()
    header = text_of(section(get(client), "plan").split("</header>")[0])
    assert "aucun montant connu" in header and "0,00 €" not in header


def test_nothing_expected_shows_no_chart(
    client: TestClient, session: Session, imported: None
) -> None:
    session.query(DividendEvent).delete()
    session.commit()
    plan = section(get(client), "plan")
    assert "Aucun dividende attendu sur les 12 prochains mois." in text_of(plan)
    assert "plan-chart" not in plan and "Afficher le détail" not in plan


def test_private_mode_hides_the_amounts_of_the_chart(client: TestClient, imported: None) -> None:
    client.cookies.set(PRIVATE_COOKIE, "1")
    page = get(client)
    assert bars(page)["Avril 2027"] == HIDDEN
    assert tips(page)["Avril 2027"] == f"{HIDDEN} estimé · Demo PEA"
    before_the_detail = section(page, "plan").split('id="plan-detail"')[0]
    assert not re.search(r"\d,\d\d", unescape(before_the_detail))


@pytest.mark.parametrize(
    ("today", "first", "last", "count"),
    [
        (date(2026, 6, 30), date(2026, 7, 1), date(2027, 6, 1), 12),
        (date(2026, 12, 31), date(2027, 1, 1), date(2027, 12, 1), 12),
        # From 16/06/2026 to 15/06/2027: both ends are partial, and hold different dividends.
        (date(2026, 6, 15), date(2026, 6, 1), date(2027, 6, 1), 13),
    ],
)
def test_the_months_that_the_plan_covers(today: date, first: date, last: date, count: int) -> None:
    months = plan_months(today)
    assert (months[0], months[-1], len(months)) == (first, last, count)


# ---- the history, its filters and its chart ------------------------------------------


def chart(page: str) -> dict:
    return json.loads(re.search(r'x-ref="data">(.*?)</script>', page, re.DOTALL)[1])


def figures_table(page: str) -> list[str]:
    """The text equivalent of the chart, row by row."""
    table = re.search(r'<table class="yearly">.*?</table>', page, re.DOTALL)[0]
    return [text_of(row) for row in re.findall(r"<tr>.*?</tr>", table, re.DOTALL)]


def option(page: str, name: str, label: str) -> str:
    """The value a filter sends for a choice."""
    menu = re.search(rf'<select [^>]*name="{name}".*?</select>', page, re.DOTALL)[0]
    return re.search(rf'<option value="(\d+)"[^>]*>{label}</option>', unescape(menu))[1]


def test_the_history_lists_everything_received(client: TestClient, imported: None) -> None:
    history = section(get(client), "received")
    rows = cells(history)
    assert len(rows) == 17
    assert (rows[0]["Date"], rows[-1]["Date"]) == ("14/05/2026", "13/02/2025")
    assert "17 revenus, 225,62 € nets" in text_of(history)


def test_the_chart_stacks_the_envelopes_by_year(client: TestClient, imported: None) -> None:
    page = get(client)
    data = chart(page)
    assert data["years"] == [2025, 2026]
    amounts = {s["label"]: [round(a, 2) for a in s["amounts"]] for s in data["series"]}
    assert amounts == {
        "Demo PEA": [115.0, 0.0],
        "Demo CTO": [69.0, 29.62],
        "Demo AV": [12.0, 0.0],
    }
    assert figures_table(page) == [
        "Année Demo PEA Demo CTO Demo AV Total",
        "2025 115,00 € 69,00 € 12,00 € 196,00 €",
        "2026 0,00 € 29,62 € 0,00 € 29,62 €",
    ]


def test_the_filters_apply_to_the_list_and_to_the_chart(client: TestClient, imported: None) -> None:
    page = get(client)
    colors = {s["label"]: s["color_slot"] for s in chart(page)["series"]}
    cto, apple = option(page, "envelope", "Demo CTO"), option(page, "asset", "Apple")

    page = get(client, f"/dividendes?envelope={cto}&asset=&year=")
    history = section(page, "received")
    assert len(cells(history)) == 13
    assert "13 revenus, 98,62 € nets" in text_of(history)
    [series] = chart(page)["series"]
    # An Envelope keeps its colour, whatever else is shown.
    assert (series["label"], series["color_slot"]) == ("Demo CTO", colors["Demo CTO"])
    assert f'<option value="{cto}" selected>' in history

    page = get(client, f"/dividendes?envelope={cto}&asset={apple}&year=2026")
    assert [row["Date"] for row in cells(section(page, "received"))] == ["14/05/2026", "12/02/2026"]
    assert chart(page)["years"] == [2026]
    # The filters are those of the history: the key figures cover everything.
    assert key_figures(page)["Reçu au total"][0] == "225,62 €"


def test_filters_without_any_income(client: TestClient, imported: None) -> None:
    pea = option(get(client), "envelope", "Demo PEA")
    history = section(get(client, f"/dividendes?envelope={pea}&year=2026"), "received")
    assert "Aucun revenu pour ces filtres" in text_of(history)
    assert cells(history) == []


def test_unknown_filters_are_ignored(client: TestClient, imported: None) -> None:
    page = get(client, "/dividendes?envelope=999&asset=x&year=1999")
    assert len(cells(section(page, "received"))) == 17


def test_a_year_without_income_stays_on_the_axis(client: TestClient) -> None:
    import_file(client, HEADER + income_row(date_paiement="2023-03-02") + income_row())
    assert chart(get(client))["years"] == [2023, 2024, 2025, 2026]


def test_beyond_six_envelopes_the_smallest_are_together(
    client: TestClient, session: Session
) -> None:
    for n in range(1, 9):
        envelopes.create_envelope(session, EnvelopeForm(name=f"Compte {n}", envelope_type="cto"))
    rows = [income_row(compte=f"Compte {n}", net=str(100 - n)) for n in range(1, 9)]
    import_file(client, HEADER + "".join(rows))
    page = get(client)
    *named, others = chart(page)["series"]
    assert [s["label"] for s in named] == [f"Compte {n}" for n in range(1, 7)]
    assert [s["color_slot"] for s in named] == [1, 2, 3, 4, 5, 6]
    assert others == {"label": "Autres (2)", "color_slot": 0, "amounts": [93 + 92]}

    last = option(page, "envelope", "Compte 8")
    [series] = chart(get(client, f"/dividendes?envelope={last}"))["series"]
    assert (series["label"], series["color_slot"]) == ("Compte 8", 0)


def test_without_income_the_history_leads_to_the_import(client: TestClient) -> None:
    history = section(get(client), "received")
    assert "Aucun revenu importé" in text_of(history)
    assert 'href="/income/import"' in history
    assert "<select" not in history


def test_private_mode_hides_amounts_and_quantities(client: TestClient, imported: None) -> None:
    client.cookies.set(PRIVATE_COOKIE, "1")
    page = get(client)
    assert key_figures(page)["Rendement sur coût"][0] == "2,37 %"
    assert key_figures(page)["Reçu au total"][0] == HIDDEN
    sanofi = cells(section(page, "plan"))[6]
    assert (sanofi["Quantité"], sanofi["Brut"]) == (HIDDEN, HIDDEN)
    assert sanofi["Par action"] == "3,20 € estimé"
    # Nothing else than prices per share is left: in the plan, what is pending, and the
    # shares of a Reinvested dividend.
    visible = re.sub(r'data-label="Par action">.*?</td>', "", page, flags=re.DOTALL)
    assert re.findall(r"[\d,]+ [€$]", text_of(visible)) == ["60,00 €"]


# ---- the refresh in the background -----------------------------------------------------

ASKS_FOR_A_REFRESH = 'hx-post="/dividends"'


@pytest.fixture
def provider(app: FastAPI) -> Provider:
    app.state.price_provider = Provider()
    return app.state.price_provider


@pytest.fixture
def aged(session: Session) -> Callable[[float], None]:
    """Makes the published dividends as old as that many hours."""

    def age(hours: float) -> None:
        for row in session.scalars(select(DividendEvent)):
            row.fetched_at = utc_now() - timedelta(hours=hours)
        session.commit()

    return age


def refresh(client: TestClient, url: str = "/dividends") -> None:
    answer = client.post(url, headers={"HX-Request": "true"})
    assert answer.status_code == 204
    assert answer.headers["HX-Trigger"] == "dividends-loaded"


def test_opening_the_page_asks_nothing_to_the_provider(
    client: TestClient, provider: Provider, aged
) -> None:
    aged(25)
    get(client)
    assert provider.asked == []


@pytest.mark.parametrize(("hours", "is_due"), [(23, False), (25, True)])
def test_a_refresh_is_due_after_24_hours(
    client: TestClient, provider: Provider, aged, hours: int, is_due: bool
) -> None:
    aged(hours)
    page = get(client)
    # IUSA, without any dividend on Yahoo, leaves nothing to tell its age: see below.
    refresh(client)
    assert ("SAN.PA" in provider.asked) is is_due
    if is_due:
        assert ASKS_FOR_A_REFRESH in page
    assert ASKS_FOR_A_REFRESH not in get(client)


def test_an_asset_without_dividends_is_not_asked_for_at_each_opening(
    client: TestClient, provider: Provider
) -> None:
    for _ in range(2):
        get(client)
        refresh(client)
    assert len(provider.asked) == len(set(provider.asked))


def test_the_figures_stay_when_yahoo_fails(
    client: TestClient, provider: Provider, imported: None, aged
) -> None:
    before = key_figures(get(client))
    aged(25)
    for ticker in ("SAN.PA", "AAPL"):
        provider.dividends[ticker] = ProviderError("timed out")
    refresh(client)

    page = get(client)
    assert key_figures(page) == before
    assert len(cells(section(page, "plan"))) == 10
    assert ASKS_FOR_A_REFRESH not in page  # nor at once again
    status = text_of(re.search(r'<p class="history-status".*?</p>', page, re.DOTALL)[0])
    assert "Apple ; Sanofi" in status and "derniers chiffres connus" in status

    # "Réessayer" does not wait, and asks only for what failed.
    provider.dividends.clear()
    provider.asked.clear()
    refresh(client, "/dividends?retry=1")
    assert sorted(set(provider.asked)) == ["AAPL", "SAN.PA"]
    assert "derniers chiffres connus" not in get(client)


def test_the_refresh_button_updates_the_page(
    client: TestClient, provider: Provider, imported: None, aged
) -> None:
    aged(25)
    provider.dividends["SAN.PA"] = ProviderError("timed out")
    refresh(client)
    here = {"HX-Current-URL": "http://127.0.0.1:8000/dividendes"}
    answer = client.post("/refresh", headers=here)
    assert answer.headers["HX-Trigger"] == "dividends-loaded"
    assert ASKS_FOR_A_REFRESH in get(client)  # the page then asks again for what failed
    assert "HX-Trigger" not in client.post("/refresh").headers


class Rates(DemoFxProvider):
    def __init__(self) -> None:
        self.works = False

    def get_rate(self, currency: str, on_date: date) -> FxQuote:
        if not self.works:
            raise ProviderError("timed out")
        return super().get_rate(currency, on_date)


def test_a_missing_rate_is_reported_and_asked_for_again(
    app: FastAPI, client: TestClient, session: Session, imported: None
) -> None:
    app.state.fx_provider = rates = Rates()
    session.query(FxRate).delete()
    session.commit()
    assert ASKS_FOR_A_REFRESH in get(client)
    refresh(client)
    page = get(client)
    assert ASKS_FOR_A_REFRESH not in page
    assert "taux de change USD" in text_of(page)

    rates.works = True
    refresh(client, "/dividends?retry=1")
    page = get(client)
    assert "taux de change USD" not in text_of(page)
    assert key_figures(page)["Attendu sur 12 mois"][0] == "210,53 €"


def test_a_later_success_elsewhere_clears_the_failure(
    client: TestClient, session: Session, provider: Provider, aged
) -> None:
    aged(25)
    provider.dividends["SAN.PA"] = ProviderError("timed out")
    refresh(client)
    assert "Dividendes non mis à jour pour Sanofi" in text_of(get(client))
    aged(-1)  # as `python -m app.refresh` would, in another process
    assert "Dividendes non mis à jour" not in text_of(get(client))


def test_a_ticker_changed_back_is_asked_for_again(
    client: TestClient, session: Session, settings: Settings, provider: Provider
) -> None:
    provider.dividends["SAN.PA"] = []  # as a wrong ticker would answer
    expected.run(client.app.state.session_factory, provider, DemoFxProvider(), settings)
    session.expire_all()
    sanofi = session.scalar(select(Asset).where(Asset.ticker == "SAN.PA"))
    expected.forget(session, sanofi)
    session.commit()
    provider.asked.clear()
    refresh(client)
    assert provider.asked == ["SAN.PA"]


def test_a_failure_waits_even_without_a_cache(
    client: TestClient, settings: Settings, provider: Provider, aged, monkeypatch
) -> None:
    settings.price_ttl_minutes = 0
    aged(25)
    provider.dividends["SAN.PA"] = ProviderError("timed out")
    refresh(client)
    # The page is drawn again a few seconds later: it must not ask at once, and so on.
    seconds_later = utc_now() + timedelta(seconds=5)
    monkeypatch.setattr(expected, "utc_now", lambda: seconds_later)
    assert ASKS_FOR_A_REFRESH not in get(client)
