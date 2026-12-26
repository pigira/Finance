"""The French Tax report of 2025, on fictional accounts. Every expected amount is worked out by
hand in the comments."""

import csv
import re
from datetime import date
from html import unescape

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import HIDDEN, NBSP
from app.models import Envelope, Income
from app.schemas import EnvelopeForm
from app.services import envelopes, tax_report
from app.web import PRIVATE_COOKIE
from tests.conftest import EUR_ETF_LOT, MSFT, add_lot, sell

REPORT = "/fiscalite?country=fr&year=2025"
CSV = "/fiscalite/rapport.csv?country=fr&year=2025"
PRINT = "/fiscalite/imprimer?country=fr&year=2025"
DETAILS = "/fiscalite/details?country=fr&year=2025"


def account(session: Session, name: str, kind: str, country: str | None) -> Envelope:
    form = EnvelopeForm(name=name, envelope_type=kind, country=country)
    return envelopes.create_envelope(session, form)


def lot(envelope: Envelope, asset: dict, day: str, quantity: str, price: str, **others) -> dict:
    return {
        **asset,
        "envelope_id": str(envelope.id),
        "trade_date": day,
        "quantity": quantity,
        "unit_price": price,
        "fees": "0",
        **others,
    }


def receive(session: Session, envelope: Envelope, kind: str, day: date, gross: float,
            withheld: float = 0, isin: str | None = None, title: str = "Titre",
            currency: str = "EUR", fx_rate: float | None = None) -> None:  # fmt: skip
    session.add(
        Income(envelope=envelope, type=kind, pay_date=day, gross=gross, withholding=withheld,
               net=gross - withheld, isin=isin, title=title, currency=currency, fx_rate=fx_rate,
               source="test")
    )  # fmt: skip
    session.commit()


ETF = {k: EUR_ETF_LOT[k] for k in ("isin", "name", "asset_type", "ticker", "exchange", "currency")}


@pytest.fixture
def fictional(session: Session, settings: Settings) -> dict[str, Envelope]:
    france = account(session, "CTO Paris", "cto", "FR")
    abroad = account(session, "CTO Berlin", "cto", "DE")
    pea = account(session, "PEA Test", "pea", "FR")

    # The example of the BOFiP: average 103, gain 150 x (110 - 103) = 1 050.
    # FIFO: 16 500 - (100 x 95 + 50 x 105) = 1 750.
    first = add_lot(session, settings, lot(france, ETF, "05/01/2022", "100", "95"))
    add_lot(session, settings, lot(france, ETF, "05/01/2023", "200", "105"))
    add_lot(session, settings, lot(france, ETF, "05/01/2024", "100", "107"))
    sell(session, first, {"trade_date": "01/07/2025", "quantity": "150", "unit_price": "110"})
    # 4 010 for 10 shares at 1 USD for 1 EUR; 5 sold for 1 750 / 1.25 = 1 400: 1 400 - 2 005.
    dollars = {"fees": "10", "fx_rate": "1", "fx_source": "manual"}
    foreign = add_lot(session, settings, lot(abroad, MSFT, "05/01/2024", "10", "400", **dollars))
    sell(session, foreign, {"trade_date": "01/09/2025", "quantity": "5", "unit_price": "350",
                            "fx_rate": "1.25"})  # fmt: skip
    # In a PEA, nothing is taxed.
    exempt = add_lot(session, settings, lot(pea, ETF, "05/01/2024", "10", "100"))
    sell(session, exempt, {"trade_date": "01/09/2025", "quantity": "5", "unit_price": "900"})

    day = date(2025, 6, 12)
    # 125 USD, 30 % withheld: 100 EUR, 30 withheld, of which the treaty allows 15.
    receive(session, abroad, "dividende", day, 125, 37.5, MSFT["isin"], "Microsoft", "USD", 1.25)
    receive(session, france, "dividende", day, 50, 0, "FR0000120271", "Action")
    receive(session, france, "dividende", day, 40, 0, ETF["isin"], "Fonds")
    session.scalars(select(Income).where(Income.title == "Fonds")).one().asset = session.get(
        type(france.transactions[0]), first
    ).asset
    receive(session, abroad, "interet", day, 10, title="Interest")
    receive(session, france, "indemnite", day, 2, title="Rompu")
    receive(session, pea, "dividende", day, 777, 0, ETF["isin"], "PEA")
    receive(session, france, "dividende", date(2024, 12, 31), 888, 0, "FR0000120271", "Avant")
    receive(session, france, "dividende", date(2026, 1, 1), 999, 0, "FR0000120271", "Après")
    return {"france": france, "abroad": abroad, "pea": pea}


def build(session: Session, settings: Settings) -> tax_report.FrenchReport:
    session.expire_all()
    report = tax_report.build(session, settings, "fr", 2025)
    assert report is not None
    return report


def amounts(report: tax_report.FrenchReport) -> dict[str, float]:
    return {total.box.code: round(total.amount, 2) for total in report.boxes}


# ---- amounts ---------------------------------------------------------------------------


def test_each_amount_goes_to_its_box(session: Session, settings: Settings, fictional: dict) -> None:
    assert amounts(build(session, settings)) == {
        "2DC": 150,  # 100 + 50, before any withholding
        "2TS": 40,  # a fund, whatever its country
        "2TR": 10,
        "8VL": 15,
        "8PL": 70,  # 100 - 30
        "3VG": 445,  # 1 050 - 605
        "8UU": 1,  # one account
    }


def test_the_estimated_tax(session: Session, settings: Settings, fictional: dict) -> None:
    report = build(session, settings)
    # Gains: 445 x (12.8 % + 18.6 %) = 139.73. Income: 200 x (12.8 % + 17.2 %) = 60. Credit: 15.
    assert report.tax_eur == pytest.approx(139.73 + 60 - 15)
    assert sum(part.amount_eur for part in report.parts) - report.credit_eur == pytest.approx(
        184.73
    )


def test_the_taxable_gain_is_shown_beside_the_realized_pl(
    session: Session, settings: Settings, fictional: dict
) -> None:
    sale, loss = build(session, settings).sales
    assert (sale.result.average_eur, sale.result.gain_eur) == pytest.approx((103, 1050))
    assert sale.realized_pl_eur == pytest.approx(1750)
    assert sale.differs_from_fifo
    assert loss.result.gain_eur == loss.realized_pl_eur == pytest.approx(-605)
    assert not loss.differs_from_fifo


def test_two_accounts_have_their_own_averages(
    session: Session, settings: Settings, fictional: dict
) -> None:
    other = add_lot(session, settings, lot(fictional["abroad"], ETF, "05/01/2024", "10", "50"))
    sell(session, other, {"trade_date": "01/10/2025", "quantity": "10", "unit_price": "60"})
    sales = build(session, settings).sales
    assert sales[-1].result.average_eur == pytest.approx(50)
    assert sales[0].result.average_eur == pytest.approx(103)


def test_two_listings_of_a_security_share_one_average(
    session: Session, settings: Settings, fictional: dict
) -> None:
    """Fungible, whatever the exchange: 10 at 200 join the 250 left at 103."""
    london = {**ETF, "ticker": "SWDA.L", "exchange": "LSE"}
    other = add_lot(session, settings, lot(fictional["france"], london, "01/08/2025", "10", "200"))
    sell(session, other, {"trade_date": "01/10/2025", "quantity": "10", "unit_price": "200"})
    average = (250 * 103 + 10 * 200) / 260
    assert build(session, settings).sales[-1].result.average_eur == pytest.approx(average)


def test_an_espp_purchase_counts_at_its_market_price(
    session: Session, settings: Settings, fictional: dict
) -> None:
    """The discount is taxed as a salary: it is not a gain a second time."""
    espp = {"origin": "espp", "market_price": "100"}
    asset = {**ETF, "isin": "US0378331005", "name": "Employeur", "asset_type": "stock"}
    bought = add_lot(session, settings, lot(fictional["france"], asset, "02/01/2025", "10", "85",
                                            **espp))  # fmt: skip
    sell(session, bought, {"trade_date": "01/10/2025", "quantity": "10", "unit_price": "110"})
    report = build(session, settings)
    assert report.sales[-1].result.gain_eur == pytest.approx(100)
    assert report.has_espp


def test_losses_do_not_lower_the_tax_on_dividends(session: Session, settings: Settings) -> None:
    france = account(session, "CTO Paris", "cto", "FR")
    bought = add_lot(session, settings, lot(france, ETF, "05/01/2024", "10", "100"))
    sell(session, bought, {"trade_date": "01/07/2025", "quantity": "10", "unit_price": "60"})
    receive(session, france, "dividende", date(2025, 5, 5), 100, 0, "FR0000120271")
    report = build(session, settings)
    assert amounts(report) == {"2DC": 100, "3VH": 400}
    assert report.tax_eur == pytest.approx(30)


def test_the_credit_of_an_account_in_france_has_its_own_box(
    session: Session, settings: Settings
) -> None:
    france = account(session, "CTO Paris", "cto", "FR")
    receive(session, france, "dividende", date(2025, 5, 5), 100, 15, "US5949181045")
    # What is withheld on a French share is no foreign tax.
    receive(session, france, "dividende", date(2025, 5, 5), 100, 30, "FR0000120271")
    report = build(session, settings)
    assert amounts(report) == {"2DC": 200, "2AB": 15}
    assert report.uncredited_eur == pytest.approx(30)


def test_a_share_from_a_country_without_a_treaty(session: Session, settings: Settings) -> None:
    france = account(session, "CTO Paris", "cto", "FR")
    receive(session, france, "dividende", date(2025, 5, 5), 100, 0, "KYG017191142")
    assert amounts(build(session, settings)) == {"2TS": 100}


def test_an_unattached_dividend_has_the_type_known_elsewhere(
    client: TestClient, session: Session, settings: Settings
) -> None:
    """Never bought in this account, but the fund is known from another one."""
    france = account(session, "CTO Paris", "cto", "FR")
    pea = account(session, "PEA Test", "pea", "FR")
    add_lot(session, settings, lot(pea, ETF, "05/01/2024", "10", "100"))
    receive(session, france, "dividende", date(2025, 5, 5), 100, 0, ETF["isin"])
    report = build(session, settings)
    assert amounts(report) == {"2TS": 100}
    assert report.unknown_types == 0
    assert "type inconnu" not in text_of(client.get(REPORT).text)


def test_a_dividend_of_an_unknown_type_is_to_be_checked(
    client: TestClient, session: Session, settings: Settings
) -> None:
    france = account(session, "CTO Paris", "cto", "FR")
    receive(session, france, "dividende", date(2025, 5, 5), 100, 0, ETF["isin"])
    # Without a treaty, a share and a fund go to the same box.
    receive(session, france, "dividende", date(2025, 5, 5), 30, 0, "KYG017191142")
    report = build(session, settings)
    assert amounts(report) == {"2DC": 100, "2TS": 30}
    assert report.unknown_types == 1
    for url in (REPORT, PRINT):
        page = text_of(client.get(url).text)
        assert page.count("type inconnu, à vérifier") == 1
        assert "1 dividende vient d'un titre que Pécule ne connaît pas" in page
    rows = csv.DictReader(client.get(CSV).text.splitlines())
    assert [(r["box"], r["to_check"]) for r in rows] == [("2DC", "asset_type"), ("2TS", "")]


def test_a_sale_at_cost_is_neither_a_gain_nor_a_loss(
    client: TestClient, session: Session, settings: Settings
) -> None:
    """In floats, 6 then 3 shares at 0.10 leave -1.1e-16."""
    france = account(session, "CTO Paris", "cto", "FR")
    bought = add_lot(session, settings, lot(france, ETF, "05/01/2024", "6", "0,1"))
    add_lot(session, settings, lot(france, ETF, "06/01/2024", "3", "0,1"))
    sell(session, bought, {"trade_date": "01/07/2025", "quantity": "9", "unit_price": "0,1"})
    report = build(session, settings)
    assert amounts(report) == {}
    assert not report.needs_prior_losses
    assert "Moins-value à reporter" not in text_of(client.get(REPORT).text)
    (sale,) = [r for r in csv.DictReader(client.get(CSV).text.splitlines()) if r["kind"] == "sale"]
    assert sale["box"] == "3VG"


def test_a_loss_and_typed_amounts_are_in_the_csv(
    client: TestClient, session: Session, settings: Settings, fictional: dict
) -> None:
    def rows() -> list[dict[str, str]]:
        return list(csv.DictReader(client.get(CSV).text.splitlines()))

    client.post(DETAILS, data={"prior_losses": "145", "already_paid": "20,50"})
    declared = [float(r["taxable_gain_eur"]) for r in rows() if r["box"] == "3VG"]
    assert sum(declared) == pytest.approx(300)
    paid = [r["amount_eur"] for r in rows() if r["kind"] == "tax_already_paid"]
    assert paid == ["20.5"]

    other = add_lot(
        session, settings, lot(fictional["france"], MSFT, "05/01/2024", "10", "400", fx_rate="1",
                               fx_source="manual")
    )  # fmt: skip
    sell(session, other, {"trade_date": "01/10/2025", "quantity": "10", "unit_price": "200",
                          "fx_rate": "1"})  # fmt: skip
    assert amounts(build(session, settings))["3VH"] == 1555  # 445 - 2 000
    assert {r["box"] for r in rows() if r["kind"] == "sale"} == {"3VH"}


def test_a_cancellation_lowers_neither_another_box_nor_the_tax_on_it(
    session: Session, settings: Settings
) -> None:
    france = account(session, "CTO Paris", "cto", "FR")
    receive(session, france, "dividende", date(2025, 5, 5), -100, -15, "US5949181045")
    receive(session, france, "interet", date(2025, 5, 5), 60)
    report = build(session, settings)
    assert amounts(report) == {"2TR": 60}
    assert report.tax_eur == pytest.approx(18)
    assert (report.credit_eur, report.cancelled_eur) == pytest.approx((0, 100))


def test_the_report_says_when_it_counts_less_credit_than_the_boxes(
    client: TestClient, session: Session, settings: Settings
) -> None:
    abroad = account(session, "CTO Berlin", "cto", "DE")
    receive(session, abroad, "dividende", date(2025, 5, 5), 100, 15, "US5949181045")
    assert "l'estimation n'en déduit que" not in text_of(client.get(REPORT).text)
    receive(session, abroad, "dividende", date(2025, 6, 5), -90, 0, "US5949181045")
    report = build(session, settings)
    assert amounts(report)["8VL"] == 15
    assert report.credit_eur == pytest.approx(3)  # 30 % of the 10 that are left
    page = text_of(client.get(REPORT).text)
    assert "totalisent 15,00 €, mais l'estimation n'en déduit que 3,00 €" in page


def test_the_credit_on_interest_leads_to_its_rows(client: TestClient, session: Session) -> None:
    abroad = account(session, "CTO Berlin", "cto", "DE")
    receive(session, abroad, "interet", date(2025, 5, 5), 100, 10, "IT0005083057")
    page = client.get(REPORT).text
    links = set(re.findall(r'href="#(tax-[^"]*)"', page))
    assert links == {"tax-income", "tax-envelopes"}
    assert all(f'id="{link}"' in page for link in links)


def test_the_reason_of_the_difference_is_the_right_one(
    client: TestClient, session: Session, settings: Settings
) -> None:
    france = account(session, "CTO Paris", "cto", "FR")
    espp = {"origin": "espp", "market_price": "100"}
    bought = add_lot(session, settings, lot(france, ETF, "02/01/2025", "10", "85", **espp))
    sell(session, bought, {"trade_date": "01/10/2025", "quantity": "10", "unit_price": "110"})
    page = text_of(client.get(REPORT).text)
    assert "cet écart est définitif" in page
    assert "premier entré, premier sorti" not in page


def test_an_account_that_received_income_was_open(session: Session, settings: Settings) -> None:
    abroad = account(session, "CTO Berlin", "cto", "DE")
    add_lot(session, settings, lot(abroad, ETF, "05/01/2026", "1", "100"))
    assert "8UU" not in amounts(build(session, settings))
    receive(session, abroad, "interet", date(2025, 5, 5), 10)
    assert amounts(build(session, settings))["8UU"] == 1


# ---- what is missing -------------------------------------------------------------------


def test_an_account_without_a_country_makes_the_report_incomplete(
    client: TestClient, session: Session, settings: Settings, fictional: dict
) -> None:
    client.post(DETAILS, data={"prior_losses": "0", "already_paid": "0"})
    assert build(session, settings).is_complete is False  # "Compte par défaut"
    page = unescape(client.get(REPORT).text)
    assert "Incomplet" in page and "Compte par défaut" in page

    session.get(Envelope, 1).country = "FR"
    session.commit()
    assert build(session, settings).is_complete
    assert "Incomplet" not in unescape(client.get(REPORT).text)


def test_personal_details_are_optional_and_kept_per_year(
    client: TestClient, session: Session, settings: Settings, fictional: dict
) -> None:
    before = build(session, settings)
    assert before.prior_losses_eur is None and before.remaining_eur is None
    assert before.tax_eur == pytest.approx(184.73)

    answer = client.post(
        DETAILS, data={"prior_losses": "145", "already_paid": "20,50"}, follow_redirects=False
    )
    assert (answer.status_code, answer.headers["location"]) == (303, REPORT)
    after = build(session, settings)
    # 300 x 31.4 % = 94.20, + 60 - 15
    assert amounts(after)["3VG"] == 300
    assert after.tax_eur == pytest.approx(139.20)
    assert after.remaining_eur == pytest.approx(118.70)
    assert 'value="145"' in client.get(DETAILS).text

    client.post(DETAILS, data={"prior_losses": "", "already_paid": ""})
    assert build(session, settings).prior_losses_eur is None


def test_a_missing_fx_rate_makes_the_report_incomplete(
    client: TestClient, session: Session, settings: Settings
) -> None:
    session.get(Envelope, 1).country = "FR"
    receive(session, session.get(Envelope, 1), "interet", date(2025, 5, 5), 100, currency="JPY")
    client.post(DETAILS, data={"prior_losses": "0", "already_paid": "0"})
    assert not build(session, settings).is_complete
    assert "le taux de change de 1 opération" in text_of(client.get(REPORT).text)


def test_a_wrong_detail_is_refused(client: TestClient, session: Session) -> None:
    answer = client.post(DETAILS, data={"prior_losses": "-5", "already_paid": "x"})
    assert answer.status_code == 422
    page = unescape(answer.text)
    assert "Ne peut pas être négatif" in page and "Nombre invalide" in page


# ---- the page --------------------------------------------------------------------------


def text_of(markup: str) -> str:
    markup = re.sub(r"<script.*?</script>", "", markup, flags=re.S)
    return " ".join(re.sub(r"<[^>]*>", " ", unescape(markup)).replace(NBSP, " ").split())


def test_nothing_is_chosen_at_first_then_the_choice_is_remembered(
    client: TestClient, fictional: dict
) -> None:
    page = text_of(client.get("/fiscalite").text)
    assert "Choisissez un pays" in page and "Impôt estimé" not in page

    assert "Impôt estimé" in text_of(client.get(REPORT).text)
    assert "Impôt estimé" in text_of(client.get("/fiscalite").text)


def test_an_unknown_choice_is_ignored(client: TestClient) -> None:
    for url in ("/fiscalite?country=xx", "/fiscalite?country=xx&year=abc"):
        answer = client.get(url)
        assert answer.status_code == 200
        assert "Choisissez un pays" in text_of(answer.text)


@pytest.mark.parametrize("query", ["country=fr&year=2024", "country=nl&year=2025"])
def test_a_year_without_rules_says_so(client: TestClient, fictional: dict, query: str) -> None:
    page = text_of(client.get(f"/fiscalite?{query}").text)
    assert "Pas encore de règles" in page
    assert "Impôt estimé" not in page
    for path in ("imprimer", "rapport.csv", "details"):
        answer = client.get(f"/fiscalite/{path}?{query}", follow_redirects=False)
        assert (answer.status_code, answer.headers["location"]) == (303, f"/fiscalite?{query}")


def test_the_page_says_what_it_is_worth(client: TestClient, fictional: dict) -> None:
    page = text_of(client.get(REPORT).text)
    assert "Estimation, à vérifier" in page
    assert "184,73 €" in page
    assert "premier entré, premier sorti" in page  # why the gain differs from the Realized P/L
    assert "PEA" in page and "retraits" in page
    assert "CTO Berlin" in page and "3916" in page
    assert "bofip.impots.gouv.fr" in client.get(REPORT).text


def test_a_year_without_anything(client: TestClient) -> None:
    page = text_of(client.get(REPORT).text)
    assert "0,00 €" in page
    assert "Rien à déclarer" in page


def test_private_mode_hides_the_page_but_not_the_downloads(
    client: TestClient, fictional: dict
) -> None:
    files = client.get(CSV).text
    client.cookies.set(PRIVATE_COOKIE, "1")
    page = unescape(client.get(REPORT).text)
    assert HIDDEN in page
    # The average price of one share says nothing of what is held (as the PRU elsewhere).
    page = re.sub(r'data-label="Prix moyen[^"]*">.*?</td>', "", page, flags=re.S)
    assert re.findall(rf"\d{NBSP}[€$£]", page) == []
    printed = unescape(client.get(PRINT).text)
    assert HIDDEN not in printed and f"184,73{NBSP}€" in printed
    assert client.get(CSV).text == files


def test_the_printed_page_has_the_same_figures_without_the_frame(
    client: TestClient, fictional: dict
) -> None:
    printed = client.get(PRINT)
    assert printed.status_code == 200
    assert 'class="sidebar"' not in printed.text
    assert "184,73 €" in text_of(printed.text)


# ---- the CSV ---------------------------------------------------------------------------


def test_every_amount_can_be_added_up_from_the_csv(client: TestClient, fictional: dict) -> None:
    answer = client.get(CSV)
    assert answer.headers["content-type"].startswith("text/csv")
    assert 'filename="rapport-fiscal-fr-2025.csv"' in answer.headers["content-disposition"]
    rows = list(csv.DictReader(answer.text.splitlines()))

    def total(column: str, **wanted: str) -> float:
        found = [r for r in rows if all(r[k] == v for k, v in wanted.items())]
        return sum(float(row[column] or 0) for row in found)

    assert total("gross_eur", box="2DC") == pytest.approx(150)
    assert total("gross_eur", box="2TS") == pytest.approx(40)
    assert total("credit_eur", credit_box="8VL") == pytest.approx(15)
    assert total("net_eur", net_box="8PL") == pytest.approx(70)
    assert total("taxable_gain_eur", kind="sale") == pytest.approx(445)
    assert total("realized_pl_fifo_eur", kind="sale") == pytest.approx(1145)
    purchases = [r for r in rows if r["kind"] == "average_purchase" and r["isin"] == ETF["isin"]]
    assert [float(r["average_price_eur"]) for r in purchases] == pytest.approx([95, 305 / 3, 103])
    assert [(r["envelope"], r["box"]) for r in rows if r["kind"] == "foreign_envelope"] == [
        ("CTO Berlin", "8UU")
    ]


# ---- the country of an account ------------------------------------------------------------


def test_the_country_of_an_account_is_typed_exported_and_imported(client: TestClient) -> None:
    form = {"name": "CTO Berlin", "envelope_type": "cto"}
    client.post("/settings/envelopes", data={**form, "country": "DE"})
    assert '<option value="DE" selected' in client.get("/settings/envelopes/2/edit").text
    text = client.get("/export/envelopes.csv").text
    assert text.splitlines()[0].endswith(",created_at,country")
    assert text.splitlines()[2].endswith(",DE")

    refused = client.post("/settings/envelopes", data={**form, "name": "x", "country": "QQ"})
    assert refused.status_code == 422 and "Pays inconnu" in refused.text


def test_an_older_export_still_matches_an_account_with_a_country(client: TestClient) -> None:
    client.post(
        "/settings/envelopes", data={"name": "CTO", "envelope_type": "cto", "country": "DE"}
    )
    old = "name,envelope_type\nCTO,cto\n"
    page = client.post("/import/envelopes/preview", data={"content": old, "file_name": "a"}).text
    assert re.search(r"<dt>Déjà présentes</dt><dd>1</dd>", page)
