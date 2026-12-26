"""The Interface language: texts, formats and typed numbers."""

import re
from datetime import date
from html import unescape

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import formatting, i18n
from app.formatting import HIDDEN, MINUS, NBSP
from app.models import PriceHistory, Transaction
from app.schemas import parse_decimal
from app.web import LANGUAGE_COOKIE, PRIVATE_COOKIE
from tests.conftest import EUR_ETF_LOT, MANUAL_FUND_LOT


@pytest.fixture
def english(monkeypatch):
    monkeypatch.setitem(i18n.ENGLISH, "août", "August")
    with i18n.speaking("en"):
        yield


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        (lambda: formatting.format_money(1234.56), "€1,234.56"),
        (lambda: formatting.format_money(-5), f"{MINUS}€5.00"),
        (lambda: formatting.format_money(12, signed=True), "+€12.00"),
        (lambda: formatting.format_money(500, "USD"), "$500.00"),
        (lambda: formatting.format_money(12, "CHF"), f"CHF{NBSP}12.00"),
        (lambda: formatting.format_money(-12, "CHF"), f"{MINUS}CHF{NBSP}12.00"),
        (lambda: formatting.format_money(-0.004, signed=True), "€0.00"),
        (lambda: formatting.format_percent(0.2383, signed=True), "+23.83%"),
        (lambda: formatting.format_quantity(1234.5), "1,234.5"),
        (lambda: formatting.format_quantity(10), "10"),
        (lambda: formatting.format_rate(1.09), "1.0900"),
        (lambda: formatting.format_date(date(2024, 3, 15)), "15/03/2024"),
        (lambda: formatting.format_month(date(2026, 8, 1)), "August 2026"),
        (lambda: formatting.format_input_number(1234.5), "1234.5"),
    ],
)
def test_english_formats(english, written, expected) -> None:
    assert written() == expected


def test_a_text_is_french_unless_english_is_spoken_and_has_it(monkeypatch) -> None:
    monkeypatch.setitem(i18n.ENGLISH, "Compte {name}", "Account {name}")
    assert i18n.t("Compte {name}", name="PEA") == "Compte PEA"
    with i18n.speaking("en"):
        assert i18n.t("Compte {name}", name="PEA") == "Account PEA"
        assert i18n.t("Sans traduction") == "Sans traduction"


@pytest.mark.parametrize(
    ("language", "count", "expected"),
    [("fr", 0, "0 revenu"), ("fr", 1, "1 revenu"), ("fr", 2, "2 revenus"),
     ("en", 0, "0 revenus"), ("en", 1, "1 revenu"), ("en", 2, "2 revenus")],
)  # fmt: skip
def test_the_plural_follows_the_language(language, count, expected) -> None:
    with i18n.speaking(language):
        assert i18n.tn(count, "{count} revenu", "{count} revenus") == expected


def test_a_message_is_translated_when_shown_not_when_made(monkeypatch) -> None:
    message = i18n.Message("Cours en {currency}", currency="USD")
    monkeypatch.setitem(i18n.ENGLISH, "Cours en {currency}", "Price in {currency}")
    assert str(message) == "Cours en USD"
    with i18n.speaking("en"):
        assert f"{message}" == "Price in USD"


# ---- typed numbers -----------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("1,234", 1234), ("1,234.56", 1234.56), ("1234.56", 1234.56), ("1.5", 1.5), (".5", 0.5),
     ("12,345,678", 12345678), ("-1,000", -1000), ("", None)],
)  # fmt: skip
def test_english_reads_the_point_as_the_decimal_separator(english, typed, expected) -> None:
    assert parse_decimal(typed) == expected


@pytest.mark.parametrize("typed", ["1,5", "1,23", "12,3456", "1.234,5", ",5", "1,234,5", "0,500"])
def test_english_refuses_a_comma_that_is_not_between_thousands(english, typed) -> None:
    with pytest.raises(ValueError, match="séparateur décimal est le point"):
        parse_decimal(typed)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("1,5", 1.5), ("1 234,56", 1234.56), ("1234.56", 1234.56), ("1,234", 1.234)],
)
def test_french_reads_numbers_as_before(typed, expected) -> None:
    assert parse_decimal(typed) == expected


# ---- the cookie, and the forms -------------------------------------------------


def speak_english(client: TestClient) -> None:
    client.cookies.set(LANGUAGE_COOKIE, "en")


def field(markup: str, name: str) -> str:
    """The initial value of a field of the purchase or Sale form (the Alpine state)."""
    return re.search(rf'"{name}": "([^"]*)"', unescape(markup)).group(1)


def test_without_a_cookie_or_with_an_unknown_one_the_app_speaks_french(
    client: TestClient, etf_lot: int
) -> None:
    for headers in ({"Accept-Language": "en-GB"}, {"Cookie": f"{LANGUAGE_COOKIE}=de"}):
        page = client.get("/", headers=headers)
        assert '<html lang="fr"' in page.text
        assert f"80,20{NBSP}€" in client.get("/assets/1", headers=headers).text
        assert "set-cookie" not in page.headers


def test_the_cookie_is_read_and_renewed_by_the_server(client: TestClient, etf_lot: int) -> None:
    speak_english(client)
    page = client.get("/assets/1")
    assert '<html lang="en"' in page.text
    assert "€80.20" in page.text  # the PRU: 10 shares at 80 € and 2 € of fees
    assert f"{LANGUAGE_COOKIE}=en" in page.headers["set-cookie"]
    assert "Max-Age=31536000" in page.headers["set-cookie"]


def test_a_fragment_does_not_renew_the_cookie(client: TestClient, etf_lot: int) -> None:
    """A refresh takes seconds: its answer would undo a language chosen meanwhile."""
    speak_english(client)
    headers = {"HX-Request": "true", "HX-Current-URL": "http://127.0.0.1:8000/"}
    answer = client.post("/refresh", headers=headers)
    assert "€80" in answer.text  # still in the language of the request
    assert LANGUAGE_COOKIE not in answer.headers.get("set-cookie", "")


def test_the_edit_form_is_prefilled_as_english_reads_it(client: TestClient, session) -> None:
    lot = client.post("/lots", data={**EUR_ETF_LOT, "quantity": "1234,5"})
    assert lot.status_code == 200
    speak_english(client)
    form = client.get("/lots/1/edit").text
    assert field(form, "quantity") == "1234.5"
    assert '<input type="hidden" name="language" value="en">' in form


def test_a_purchase_typed_in_english_is_saved(client: TestClient, session: Session) -> None:
    speak_english(client)
    typed = {**EUR_ETF_LOT, "quantity": "1,234", "unit_price": "1,234.56", "fees": "1.5"}
    client.post("/lots", data={**typed, "language": "en"}, follow_redirects=False)
    lot = session.scalars(select(Transaction)).one()
    assert (lot.quantity, lot.unit_price, lot.fees) == (1234, 1234.56, 1.5)


@pytest.mark.parametrize(("shown_in", "cookie"), [("fr", "en"), ("en", "fr")])
def test_a_form_is_read_in_the_language_it_was_shown_in(
    client: TestClient, session: Session, shown_in: str, cookie: str
) -> None:
    """The language may have changed in another tab since."""
    client.cookies.set(LANGUAGE_COOKIE, cookie)
    typed = "12,5" if shown_in == "fr" else "12.5"
    data = {**EUR_ETF_LOT, "quantity": typed, "unit_price": "80", "fees": "", "language": shown_in}
    assert client.post("/lots", data=data, follow_redirects=False).status_code == 303
    assert session.scalars(select(Transaction)).one().quantity == 12.5


def test_a_refused_form_comes_back_as_it_was_shown(client: TestClient) -> None:
    client.cookies.set(LANGUAGE_COOKIE, "fr")
    data = {**EUR_ETF_LOT, "quantity": "1,5", "unit_price": "80.00", "language": "en"}
    answer = client.post("/lots", data=data)
    assert answer.status_code == 422
    assert '<html lang="en"' in answer.text
    assert "séparateur décimal est le point" in unescape(answer.text)
    assert field(answer.text, "quantity") == "1,5"  # as typed
    assert f"{LANGUAGE_COOKIE}=fr" in answer.headers["set-cookie"]  # the choice stays


def test_a_fragment_is_in_the_language_of_the_page_that_asks_for_it(
    client: TestClient, etf_lot: int
) -> None:
    speak_english(client)
    query = {"currency": "USD", "trade_date": "15/03/2024"}
    french = client.get("/fragments/fx-rate", params=query, headers={"Pecule-Language": "fr"})
    assert re.search(r'value="1,\d+"', french.text) or 'fxRate = "1,' in unescape(french.text)
    english = client.get("/fragments/fx-rate", params=query)
    assert 'fxRate = "1.' in unescape(english.text)


def test_a_manual_price_typed_in_english(client: TestClient, session: Session) -> None:
    client.post("/lots", data=MANUAL_FUND_LOT)
    speak_english(client)
    client.post("/assets/1/price", data={"price": "1,234.5"})
    assert session.scalars(select(PriceHistory)).one().price == 1234.5
    refused = client.post("/assets/1/price", data={"price": "1,5"}, headers={"HX-Current-URL": "/"})
    assert "séparateur décimal est le point" in unescape(refused.text)


def test_private_mode_hides_the_english_amounts(client: TestClient, demo_portfolio: None) -> None:
    speak_english(client)
    amount = r"(?:[€$£]|CHF\s)\d"
    per_share = r'data-label="(?:Prix unitaire|PRU)">.*?</td>|<dt[^>]*>PRU</dt>.*?</dd>'
    per_share += r"|Dernier cours</dt>.*?</dd>"

    def seen(url: str) -> str:
        markup = re.sub(r"<script.*?</script>", "", unescape(client.get(url).text), flags=re.S)
        return re.sub(per_share, "", markup, flags=re.S)

    for url in ("/", "/assets/1", "/assets/2"):
        assert re.search(amount, seen(url))
    client.cookies.set(PRIVATE_COOKIE, "1")
    for url in ("/", "/assets/1", "/assets/2"):
        assert not re.search(amount, seen(url))
        assert HIDDEN in seen(url)


def test_a_key_can_say_which_meaning_is_wanted(monkeypatch) -> None:
    monkeypatch.setitem(i18n.ENGLISH, "Actions##titres", "Stocks")
    assert i18n.t("Actions##titres") == "Actions"
    assert i18n.t("Actions") == "Actions"
    with i18n.speaking("en"):
        assert i18n.t("Actions##titres") == "Stocks"
