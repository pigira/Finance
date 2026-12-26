"""Private mode: no amount nor quantity held is shown; percentages and prices per share are."""

import re
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import HIDDEN, NBSP
from app.services import backfill
from app.web import PRIVATE_COOKIE
from tests.conftest import ETF_SALE, EUR_ETF_LOT, MSFT_LOT_A, add_lot, sell

PAGES = ["/", "/?envelope=1", "/?asset=1", "/?origin=standard", "/assets/1", "/assets/2"]
# Prices per share are amounts too, but say nothing of what is held.
PER_SHARE = (
    r'data-label="(?:Prix unitaire|PRU)">.*?</td>'
    r"|<dt[^>]*>PRU</dt>.*?</dd>"
    r"|Dernier cours</dt>.*?</dd>"
)


@pytest.fixture
def portfolio(app: FastAPI, session: Session, settings: Settings, demo_portfolio: None) -> None:
    """The demo portfolio, with a Sale, a discount and the past prices."""
    etf = add_lot(session, settings, {**EUR_ETF_LOT, "origin": "espp", "market_price": "90,00"})
    sell(session, etf, ETF_SALE)
    backfill.run(
        app.state.session_factory, app.state.price_provider, app.state.fx_provider, settings
    )
    session.expire_all()


def without_data(markup: str) -> str:
    """What can be seen or heard, tooltips included, without the prices per share."""
    markup = re.sub(r"<script.*?</script>", "", unescape(markup), flags=re.DOTALL)
    return re.sub(PER_SHARE, "", markup, flags=re.DOTALL)


def amounts(markup: str) -> list[str]:
    return re.findall(rf"\d{NBSP}[€$£]", without_data(markup))


@pytest.mark.parametrize("url", PAGES)
def test_no_amount_is_left(client: TestClient, portfolio: None, url: str) -> None:
    assert amounts(client.get(url).text)

    client.cookies.set(PRIVATE_COOKIE, "1")
    page = client.get(url).text
    assert amounts(page) == []
    assert HIDDEN in page
    assert re.search(rf"\d{NBSP}%", page)


def test_quantities_are_hidden_and_prices_per_share_stay(
    client: TestClient, portfolio: None
) -> None:
    client.cookies.set(PRIVATE_COOKIE, "1")
    page = unescape(client.get("/assets/1").text)
    for label in ("Quantité", "Quantité achetée", "Restante"):
        cells = re.findall(rf'data-label="{label}">(.*?)</td>', page)
        assert cells and all(cell.startswith(HIDDEN) for cell in cells), label
    assert f"400,00{NBSP}$" in page
    assert "Supprimer l'achat du 15/03/2024 (Microsoft Corporation) ?" in page


def test_a_hidden_gain_keeps_its_direction(client: TestClient, portfolio: None) -> None:
    client.cookies.set(PRIVATE_COOKIE, "1")
    total_gain = client.get("/").text.split("Gain total</h2>")[1].split("</article>")[0]
    assert "delta-up" in total_gain and "▲" in total_gain
    assert HIDDEN in total_gain and "(gain)" in total_gain


def test_a_refused_deletion_does_not_tell_the_quantity(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    sell(session, etf_lot, ETF_SALE)
    assert "(quantité 4)" in client.delete(f"/lots/{etf_lot}").text
    client.cookies.set(PRIVATE_COOKIE, "1")
    answer = client.delete(f"/lots/{etf_lot}").text
    assert "la vente du 10/01/2024 dépasserait" in answer
    assert "(quantité" not in answer


def test_the_mode_is_off_by_default_and_renewed_when_on(
    client: TestClient, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, MSFT_LOT_A)
    page = client.get("/")
    assert " data-private" not in page.text
    assert "set-cookie" not in page.headers

    client.cookies.set(PRIVATE_COOKIE, "1")
    page = client.get("/")
    assert " data-private" in page.text
    assert "Max-Age=31536000" in page.headers["set-cookie"]
    assert "httponly" not in page.headers["set-cookie"].lower()  # app.js reads it


def test_forms_hide_nothing(client: TestClient, etf_lot: int) -> None:
    client.cookies.set(PRIVATE_COOKIE, "1")
    form = client.get(f"/lots/{etf_lot}/edit").text
    assert HIDDEN not in form
    assert '"quantity": "10"' in unescape(form)


@pytest.mark.parametrize(
    "url", ["/", "/assets/1", "/dividendes", "/fiscalite?country=fr&year=2025"]
)
def test_the_script_knows_the_pages_to_load_again(
    client: TestClient, portfolio: None, url: str
) -> None:
    """Their amounts come from the server: the button alone would leave them in clear."""
    script = client.get("/static/js/app.js").text
    known = re.search(r'const FIGURES = "([^"]*)"', script)
    assert known and script.count("(FIGURES)") == 2  # Private mode, and the language
    page = client.get(url).text
    assert any(f'id="{name.strip(" #")}"' in page for name in known[1].split(","))
