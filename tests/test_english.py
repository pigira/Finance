"""The English interface: its setting, and nothing French left on any page."""

import re
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import HIDDEN
from app.main import create_app
from app.models import Envelope
from app.services import backfill
from app.translations import ENGLISH
from app.web import LANGUAGE_COOKIE, PRIVATE_COOKIE
from tests.conftest import (
    BASE_URL,
    ETF_SALE,
    EUR_ETF_LOT,
    MANUAL_FUND_LOT,
    MSFT_LOT_A,
    add_lot,
    sell,
)

COLUMNS = (
    "date_paiement;compte;type;isin;titre;devise;brut;retenue;net;parts_reinvesties;"
    "valeur_liquidative;source"
)


# ---- the setting ---------------------------------------------------------------


def choose(client: TestClient, language: str):
    return client.post("/settings/language", data={"language": language})


def pressed(markup: str) -> list[str]:
    return re.findall(r'value="(\w+)"[^>]*aria-pressed="true"', markup)


def test_choosing_a_language_applies_at_once_and_everywhere(client: TestClient) -> None:
    page = client.get("/settings").text
    assert pressed(page) == ["fr"]
    assert page.index("Affichage") < page.index("Sources de données")

    english = choose(client, "en").text
    assert '<html lang="en"' in english
    assert '<h1 class="page-title">Settings</h1>' in english
    assert pressed(english) == ["en"]
    assert "Your portfolio is empty" in client.get("/").text

    french = choose(client, "fr").text
    assert '<html lang="fr"' in french
    assert pressed(french) == ["fr"]
    assert "Votre portefeuille est vide" in client.get("/").text


def test_the_title_of_the_setting_is_bilingual_in_both_languages(client: TestClient) -> None:
    for language in ("fr", "en"):
        text = re.sub(r"<[^>]*>", "", choose(client, language).text)
        for word in ("Langue / Language", "Français", "English"):
            assert word in text


def test_the_choice_outlives_the_browser_and_the_app(
    client: TestClient, settings: Settings
) -> None:
    answer = client.post("/settings/language", data={"language": "en"}, follow_redirects=False)
    assert answer.status_code == 303
    assert "Max-Age=31536000" in answer.headers["set-cookie"]
    with TestClient(create_app(settings), base_url=BASE_URL, cookies=client.cookies) as restarted:
        assert '<html lang="en"' in restarted.get("/").text


def test_an_unknown_language_changes_nothing(client: TestClient) -> None:
    choose(client, "en")
    answer = client.post("/settings/language", data={"language": "de"}, follow_redirects=False)
    assert LANGUAGE_COOKIE not in answer.headers.get("set-cookie", "")
    assert '<html lang="en"' in client.get("/settings").text


# ---- nothing French is left ----------------------------------------------------

# What is never translated: names typed or imported, legal names, the bilingual setting, and
# the columns and values of the CSV files.
NOT_TRANSLATED = (
    r"Pécule|Compte par défaut|Fonds de pension employeur(?: \(démo\))?|Assurance-vie"
    r"|Langue / Language|Français|Boursorama|Dividende Démo|revenus\.csv|retenue \(withheld\)"
    r"|EUNL\.DE|Missing columns: [\w, ]+|Invalid number in “brut”|EXEMPLE - ligne a supprimer"
    r"|“prélèvement forfaitaire unique”|“imprimé fiscal unique”|Loi n° 2025-1403"
)
FRENCH = re.compile(
    r"[à-öø-ÿœÀ-ÖØ-ßŒ«»]"
    r"|\b(?:le|la|les|des|du|de|un|une|et|ou|au|aux|dans|sur|sans|avec|par|pour|vos|votre|est"
    r"|ce|cet|cette|ces|pas|achats?|ventes?|comptes?|actifs?|revenus?|frais|taux|cours|devise"
    r"|valeur|gain de|ligne|brut|retenue|tous|toutes|jj|aaaa|investi|vendu|sortie|manuel"
    r"|supprimer|modifier|annuler|enregistrer|importer|exporter)\b|\w \?\s| [:;]\s|\bex\.",
    re.IGNORECASE,
)


UNTRANSLATED = {french for french, english in ENGLISH.items() if french != english}


def french_left(markup: str) -> list[str]:
    """What is French among the texts seen or heard, attributes included."""
    markup = re.sub(r"<script.*?</script>|<style.*?</style>", "", markup, flags=re.S)
    attributes = r"(?:title|aria-label|placeholder|alt|data-tip|data-confirm|hx-confirm|data-label)"
    spoken = re.findall(rf'\s{attributes}="([^"]*)"', markup)
    # The tags inside a sentence go; the others separate two texts.
    seen = re.sub(r"<code>.*?</code>", "", markup, flags=re.S)
    seen = re.sub(r"</?(?:span|strong|a|time)\b[^>]*>", "", seen)
    texts = [unescape(text) for text in spoken + re.split(r"<[^>]*>", seen)]
    texts = [re.sub(NOT_TRANSLATED, "X", " ".join(text.split())) for text in texts]
    return [text for text in texts if text in UNTRANSLATED or FRENCH.search(text + " ")]


@pytest.fixture
def full_portfolio(app: FastAPI, session: Session, settings: Settings, client: TestClient) -> None:
    """Every kind of row: Sales, origins, a manual price, a foreign currency, Income."""
    etf = add_lot(session, settings, {**EUR_ETF_LOT, "origin": "espp", "market_price": "90,00"})
    sell(session, etf, ETF_SALE)
    add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, {**MSFT_LOT_A, "origin": "rsu", "trade_date": "15/04/2024"})
    add_lot(session, settings, MANUAL_FUND_LOT)
    sell(session, etf, {**ETF_SALE, "trade_date": "10/01/2025", "quantity": "1"})
    backfill.run(
        app.state.session_factory, app.state.price_provider, app.state.fx_provider, settings
    )
    session.add(Envelope(name="CTO Berlin", envelope_type="cto", country="DE"))
    session.commit()
    session.expire_all()
    client.post("/income/import", data={"content": INCOME, "file_name": "revenus.csv",
                                        "signature": signature(client, INCOME)})  # fmt: skip


INCOME = f"""{COLUMNS}
2024-06-13;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
2024-07-01;Compte par défaut;interet;;Interest;EUR;3.00;0;3.00;;;test
2024-08-01;Compte par défaut;indemnite;;Interest;EUR;2.00;0;2.00;;;test
2025-06-13;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;3.00;7.00;;;test
2025-08-01;Compte par défaut;indemnite;;Interest;EUR;2.00;0;2.00;;;test
"""


def signature(client: TestClient, content: str) -> str:
    page = preview(client, content).text
    return re.search(r'name="signature" value="([^"]*)"', page).group(1)


def preview(client: TestClient, content: str):
    return client.post("/income/preview", data={"content": content, "file_name": "revenus.csv"})


PAGES = [
    "/", "/?envelope=1", "/?asset=1", "/?asset=2", "/?origin=espp", "/?origin=drip", "/assets/1",
    "/assets/2", "/assets/3", "/assets/999", "/dividendes", "/dividendes?year=2024",
    "/dividendes?year=1999", "/fiscalite?country=fr&year=2025", "/fiscalite?country=nl&year=2025",
    "/fiscalite/imprimer?country=fr&year=2025", "/fiscalite/details?country=fr&year=2025",
    "/lots/new", "/lots/1/edit", "/lots/3/edit",
    "/sales/new?asset_id=2&envelope_id=1", "/sales/2/edit", "/settings", "/settings/envelopes/new",
    "/settings/envelopes/1/edit", "/income/import", "/import/envelopes", "/import/transactions",
    "/import/envelopes?imported=2", "/import/transactions?imported=1",
    "/settings/envelopes/999/edit",
    "/fragments/listings?isin=IE00B4L5Y983", "/fragments/listings?isin=no",
    "/fragments/fx-rate?currency=USD&trade_date=16/03/2024", "/fragments/fx-rate?currency=USD",
    "/fragments/fx-rate?currency=USD&trade_date=15/03/2024&sale=true",
]  # fmt: skip


def test_the_check_sees_french(client: TestClient, full_portfolio: None) -> None:
    for url in ("/", "/assets/1", "/dividendes", "/lots/new", "/settings", "/income/import"):
        assert len(french_left(client.get(url).text)) > 10, url


@pytest.mark.parametrize("private", [False, True])
def test_no_french_is_left_on_any_page(
    client: TestClient, full_portfolio: None, private: bool
) -> None:
    choose(client, "en")
    if private:
        client.cookies.set(PRIVATE_COOKIE, "1")
    left = {url: french_left(client.get(url).text) for url in PAGES}
    assert {url: texts for url, texts in left.items() if texts} == {}


def test_no_french_is_left_on_the_empty_pages(client: TestClient) -> None:
    choose(client, "en")
    for url in (
        "/",
        "/dividendes",
        "/fiscalite",
        "/fiscalite?country=fr&year=2025",
        "/settings",
        "/income/import",
        "/import/envelopes",
        "/lots/new",
    ):
        assert french_left(client.get(url).text) == [], url


def test_no_french_is_left_in_the_dividends_demo(dividends_demo: Settings) -> None:
    with TestClient(create_app(dividends_demo), base_url=BASE_URL) as client:
        choose(client, "en")
        client.post("/dividends")
        for url in ("/dividendes", "/", "/settings"):
            assert french_left(client.get(url).text) == [], url


BAD_INCOME = f"""{COLUMNS}
2024-06-13;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
2024-06-13;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
2024-06-14;Unknown;dividende;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende;;No code;EUR;10.00;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende;FR0000120271;Not held;EUR;10.00;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende_reinvesti;US5949181045;Microsoft;USD;10;0;10;1;10;test
2024-06-15;Compte par défaut;dividende_reinvesti;US5949181045;Microsoft;USD;10;0;10;;;test
2024-06-15;Compte par défaut;dividende_reinvesti;US5949181045;Microsoft;USD;-1;0;-1;1;1;test
2099-06-15;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
15.06.2024;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
2024-06-15;;dividende;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
2024-06-15;Compte par défaut;coupon;US5949181045;Microsoft;USD;10.00;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende;;;USD;10.00;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende;US5949181045;Microsoft;dollar;10.00;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende;US5949181045;Microsoft;USD;ten;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende;US5949181045;Microsoft;USD;;1.50;8.50;;;test
2024-06-15;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;1.50;;;;test
2024-06-15;Compte par défaut;dividende;US5949181045;Microsoft;USD;10.00;1.50;1.50;;;test
2024-06-15;too few
"""


TRANSACTIONS = """transaction_id,isin,name,asset_type,ticker,exchange,currency,type,trade_date,\
quantity,unit_price,fees,fx_rate,envelope,origin,manual_price,price_scale
"""
BAD_TRANSACTIONS = f"""{TRANSACTIONS}\
,US0378331005,Apple,stock,AAPL,NMS,USD,buy,2024-01-10,1,100,0,,Compte par défaut,,,
,US0378331005,Apple,stock,AAPL,NMS,USD,buy,2024-01-10,1,100,0,,Compte par défaut,,,
,US0378331005,Apple,stock,AAPL,NMS,USD,buy,2024-01-10,1,100,0,,Unknown,,,
,US0378331005,Apple,stock,AAPL,NMS,EUR,buy,2024-01-10,1,100,0,,Compte par défaut,,,
,US0378331005,Apple,stock,AAPL,NMS,USD,sell,2024-01-11,9,100,0,,Compte par défaut,,,
,US0378331005,Apple,stock,AAPL.X,XYZ,USD,buy,2024-01-10,1,100,0,1.1,Compte par défaut,rsu,,
,US0378331005,Apple,stock,AAPL,NMS,USD,gift,2024-01-10,1,100,0,,Compte par défaut,,,
,US0378331006,,bond,AAPL,NMS,USD,buy,2099-01-10,0,,-1,0,Compte par défaut,espp,,
,US0378331005,Apple,stock,AAPL,NMS,USD,buy,2024-01-10,1,100,0,,Compte par défaut,,maybe,
,US0378331005,Apple,stock,AAPL,NMS,USD,buy,2024-01-10,1,100,0,,Compte par défaut,,,7
,US0378331005,Apple,stock,AAPL,NMS,USD,buy,2024-01-10,1,100,0,,EXEMPLE - ligne a supprimer,,,
"""
BAD_ENVELOPES = """name,envelope_type,broker,opening_date,order_fee_pct,exit_tax_threshold_years
Mine,pea,Bank,2019-02-04,0.5,
Mine,cto,,,,
Other,livret,,2099-01-01,300,
Tax,cto,,,,5
Compte par défaut,pea,,,,
"""


def preview_of(client: TestClient, kind: str, content: str):
    return client.post(f"/import/{kind}/preview", data={"content": content, "file_name": "a.csv"})


def test_no_french_is_left_in_the_imports(client: TestClient, full_portfolio: None) -> None:
    choose(client, "en")
    known = client.get("/export/transactions.csv").text
    signature = {"signature": "old", "content": BAD_ENVELOPES}
    answers = {
        "bad columns": preview_of(client, "envelopes", "a;b"),
        "no rows": preview_of(client, "envelopes", "name,envelope_type"),
        "envelopes": preview_of(client, "envelopes", BAD_ENVELOPES),
        "transactions": preview_of(client, "transactions", BAD_TRANSACTIONS),
        "known": preview_of(client, "transactions", known),
        "changed": client.post("/import/envelopes", data=signature),
    }
    left = {name: french_left(answer.text) for name, answer in answers.items()}
    assert {name: texts for name, texts in left.items() if texts} == {}
    page = unescape(answers["transactions"].text)
    for text in ("Unknown account: “Unknown”", "Duplicates in the file (1)", "Refused (7)"):
        assert text in page


def test_no_french_is_left_when_the_default_account_goes(client: TestClient) -> None:
    choose(client, "en")
    page = preview_of(client, "envelopes", "name,envelope_type\nMine,pea\n").text
    assert "will be deleted" in page
    assert french_left(page) == []


def test_no_french_is_left_in_the_errors(client: TestClient, full_portfolio: None) -> None:
    choose(client, "en")
    language = {"language": "en"}
    answers = {
        "empty purchase": client.post("/lots", data=language),
        "bad purchase": client.post("/lots", data={
            **EUR_ETF_LOT, "isin": "IE00B4L5Y984", "quantity": "1,5", "unit_price": "x",
            "trade_date": "01/01/2099", "currency": "EURO", "origin": "espp", **language}),
        "empty sale": client.post("/sales?asset_id=2&envelope_id=1", data=language),
        "too large a sale": client.post("/sales?asset_id=2&envelope_id=1", data={
            "trade_date": "01/09/2025", "quantity": "1000", "unit_price": "5", "fx_rate": "1.1",
            **language}),
        "bad account": client.post("/settings/envelopes", data={
            "envelope_type": "cto", "exit_tax_rate_before_pct": "300", "order_fee_pct": "-1",
            "opening_date": "2024", **language}),
        "same name": client.post("/settings/envelopes", data={
            "name": "Compte par défaut", "envelope_type": "cto", **language}),
        "account in use": client.post("/settings/envelopes/1/delete"),
        "purchase already sold": client.delete("/lots/1"),
        "bad price": client.post("/assets/3/price", data={"price": "1,5"}),
        "zero price": client.post("/assets/3/price", data={"price": "0"}),
        "no file": client.post("/income/preview", data=language),
        "bad columns": preview(client, "a;b\n1;2"),
        "bad rows": preview(client, BAD_INCOME),
    }  # fmt: skip
    left = {name: french_left(answer.text) for name, answer in answers.items()}
    assert {name: texts for name, texts in left.items() if texts} == {}
    assert "Invalid ISIN" in unescape(answers["bad purchase"].text)
    assert "Refused (" in answers["bad rows"].text


def test_the_forms_ask_for_dates_as_day_month_year(client: TestClient, etf_lot: int) -> None:
    choose(client, "en")
    sale = "/sales/new?asset_id=1&envelope_id=1"
    for url in ("/lots/new", sale, "/settings/envelopes/new"):
        assert 'placeholder="dd/mm/yyyy"' in client.get(url).text


# ---- the same files, the same hidden figures ------------------------------------


def test_the_exports_are_the_same_in_both_languages(
    client: TestClient, full_portfolio: None
) -> None:
    def exports() -> list[tuple[bytes, str]]:
        answers = [
            client.get(f"/export/{name}.csv") for name in ("transactions", "envelopes", "income")
        ]
        return [(answer.content, answer.headers["content-disposition"]) for answer in answers]

    choose(client, "fr")
    french = exports()
    choose(client, "en")
    assert exports() == french


@pytest.mark.parametrize("language", ["fr", "en"])
def test_an_exported_income_file_is_read_in_both_languages(
    client: TestClient, full_portfolio: None, language: str
) -> None:
    choose(client, language)
    page = preview(client, client.get("/export/income.csv").content.decode("utf-8-sig")).text
    already = {"fr": "Déjà importées", "en": "Already imported"}[language]
    assert re.search(rf"<dt>{already}</dt><dd>5</dd>", page)


def test_private_mode_hides_the_same_figures_in_both_languages(
    client: TestClient, full_portfolio: None
) -> None:
    client.cookies.set(PRIVATE_COOKIE, "1")
    urls = ("/", "/?envelope=1", "/?asset=2", "/assets/1", "/assets/2", "/dividendes")

    def hidden() -> list[int]:
        return [client.get(url).text.count(HIDDEN) for url in urls]

    choose(client, "fr")
    french = hidden()
    choose(client, "en")
    assert hidden() == french
    assert all(french)


def test_names_are_sorted_as_a_reader_expects(client: TestClient) -> None:
    """Whatever the capitals and the accents, in both languages."""
    for name in ("Zed", "Éclair", "alpha", "Beta"):
        client.post("/settings/envelopes", data={"name": name, "envelope_type": "cto"})
    for language in ("fr", "en"):
        choose(client, language)
        names = re.findall(r"<strong>([^<]*)</strong>", client.get("/settings").text)
        assert names == ["alpha", "Beta", "Compte par défaut", "Éclair", "Zed"]
