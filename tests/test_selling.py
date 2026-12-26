"""Selling from the interface: the Sale form, "Vendre", the "Ventes" section, Closed positions."""

import csv
import json
import re
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import NBSP
from app.models import Envelope, Transaction
from app.services import pricing
from app.services.portfolio import build_portfolio
from tests.conftest import (
    ETF_SALE,
    EUR_ETF_LOT,
    FULL_ETF_SALE,
    GBX_ETF_LOT,
    MSFT_LOT_A,
    MSFT_LOT_B,
    MSFT_SALE,
    OVERSOLD,
    add_lot,
    sell,
)

# ---- what the portfolio lists ---------------------------------------------------


def test_sales_are_listed_most_recent_first_with_those_of_closed_positions(
    session: Session, settings: Settings, etf_lot: int
) -> None:
    msft = add_lot(session, settings, MSFT_LOT_A)
    first = sell(session, etf_lot, FULL_ETF_SALE)
    last = sell(session, msft, {**MSFT_SALE, "quantity": "2"})
    same_day = sell(session, msft, {**MSFT_SALE, "quantity": "1"})
    session.expire_all()

    view = build_portfolio(session, settings)
    assert [sale.transaction.id for sale in view.sales] == [same_day.id, last.id, first.id]
    # 10 x 95 - 1 of fees, bought 10 x 80 + 2 of fees.
    assert view.sales[-1].result.pl_eur == pytest.approx(147)
    assert view.sales[-1].result.pl_pct == pytest.approx(147 / 802)


def test_the_envelope_bar_ends_with_the_envelopes_left_empty(
    session: Session, settings: Settings, pea: Envelope
) -> None:
    closed = add_lot(session, settings, EUR_ETF_LOT)
    still_open = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    sell(session, closed, FULL_ETF_SALE)
    sell(session, still_open, ETF_SALE)
    session.expire_all()

    bar = build_portfolio(session, settings).envelope_bar
    assert [entry.envelope.name for entry in bar] == ["PEA", "Compte par défaut"]
    for entry in bar:
        view = build_portfolio(session, settings, envelope_id=entry.envelope.id)
        assert len(view.sales) == 1


def test_only_a_portfolio_without_any_transaction_is_empty(
    session: Session, settings: Settings, etf_lot: int
) -> None:
    sell(session, etf_lot, FULL_ETF_SALE)
    session.expire_all()
    view = build_portfolio(session, settings)
    assert view.consolidated_positions == []
    assert not view.is_empty


# ---- the Sale form --------------------------------------------------------------


def form_state(html: str) -> dict:
    """What the page hands to the Alpine component of the Sale form."""
    return json.loads(re.search(r"x-data='saleForm\((.*?)\)'", html, re.S)[1])


def new_sale_url(lot: Transaction) -> str:
    return f"/sales/new?asset_id={lot.asset_id}&envelope_id={lot.envelope_id}"


def create_url(lot: Transaction) -> str:
    return f"/sales?asset_id={lot.asset_id}&envelope_id={lot.envelope_id}"


def test_the_new_sale_form_is_locked_on_its_position(
    client: TestClient, session: Session, settings: Settings, pea: Envelope
) -> None:
    lot = session.get(Transaction, add_lot(session, settings, MSFT_LOT_A | {"envelope_id": "2"}))
    response = client.get(new_sale_url(lot))
    assert response.status_code == 200
    html = response.text
    assert "<title>Vendre · Pécule</title>" in html
    for locked in ("Microsoft Corporation", "US5949181045", "NMS", "USD", "PEA"):
        assert re.search(rf'value="{locked}"\s+readonly', html), locked

    state = form_state(html)
    assert re.fullmatch(r"\d\d/\d\d/\d{4}", state["tradeDate"])
    assert (state["quantity"], state["unitPrice"], state["fees"]) == ("", "", "")
    # Suggested from the order fees of the Envelope: no entry fee on a Sale.
    assert not state["feesTyped"]
    assert state["feeSchedule"] == {"orderPct": 0.5, "orderMinEur": 2, "entryPct": 0}
    # The FX rate of the day is fetched as soon as the page is loaded.
    slot = html.split('id="fx-slot"')[1].split(">")[0]
    assert 'hx-get="/fragments/fx-rate?sale=true"' in slot
    assert 'hx-trigger="load, fx-refresh' in slot


def test_the_open_quantity_follows_the_date_of_the_sale(
    client: TestClient, session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "02/01/2025", "quantity": "2,5"})
    add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id), "quantity": "50"})
    sale = sell(session, etf_lot, ETF_SALE)
    lot = session.get(Transaction, etf_lot)

    steps = form_state(client.get(new_sale_url(lot)).text)["openQuantities"]
    assert steps == [
        {"from": "2023-09-12", "quantity": "10", "label": "10"},
        {"from": "2024-01-10", "quantity": "6", "label": "6"},
        {"from": "2025-01-02", "quantity": "8,5", "label": "8,5"},
    ]
    # The Sale being edited does not count as already sold.
    steps = form_state(client.get(f"/sales/{sale.id}/edit").text)["openQuantities"]
    assert [step["quantity"] for step in steps] == ["10", "12,5"]


def test_selling_everything_leaves_no_float_residue(
    client: TestClient, session: Session, settings: Settings
) -> None:
    for quantity in ("0,1", "0,2"):
        lot_id = add_lot(session, settings, {**EUR_ETF_LOT, "quantity": quantity})
    lot = session.get(Transaction, lot_id)
    (step,) = form_state(client.get(new_sale_url(lot)).text)["openQuantities"]
    assert step["quantity"] == "0,3"
    response = client.post(create_url(lot), data={**ETF_SALE, "quantity": step["quantity"]})
    assert response.status_code == 200
    assert "Aucune position ouverte" in response.text


def test_an_empty_position_has_an_open_quantity_of_zero(
    client: TestClient, session: Session, settings: Settings
) -> None:
    lot_id = add_lot(session, settings, {**EUR_ETF_LOT, "quantity": "0,3"})
    for quantity in ("0,1", "0,2"):  # 0.3 - 0.1 - 0.2 is a little less than 0
        sell(session, lot_id, {**ETF_SALE, "quantity": quantity})
    lot = session.get(Transaction, lot_id)
    last = form_state(client.get(new_sale_url(lot)).text)["openQuantities"][-1]
    assert (last["quantity"], last["label"]) == ("0", "0")


def test_create_a_sale(client: TestClient, session: Session, settings: Settings) -> None:
    lot = session.get(Transaction, add_lot(session, settings, GBX_ETF_LOT))
    values = {
        "trade_date": "10/03/2025",
        "quantity": "3",
        "unit_price": "81,20",
        "fees": "1,50",
        "fx_rate": "0,8350",
        "fx_source": "mock",
    }
    response = client.post(create_url(lot), data=values, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/")

    session.expire_all()
    sale = session.get(Transaction, lot.id + 1)
    # Typed in pounds although quoted in pence.
    assert (sale.type, sale.unit_price, sale.fees) == ("sell", 81.2, 1.5)
    assert (sale.fx_rate, sale.fx_source) == (0.835, "mock")
    assert (sale.asset_id, sale.envelope_id) == (lot.asset_id, lot.envelope_id)
    assert "en livres" in unescape(client.get(new_sale_url(lot)).text)


def test_a_refused_sale_shows_the_form_again(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    lot = session.get(Transaction, etf_lot)
    values = {**ETF_SALE, "quantity": "11", "fees_typed": ""}
    response = client.post(create_url(lot), data=values)
    assert response.status_code == 422
    assert OVERSOLD in response.text
    state = form_state(response.text)
    assert (state["quantity"], state["fees"], state["feesTyped"]) == ("11", "1,00", False)

    response = client.post(create_url(lot), data={**ETF_SALE, "unit_price": ""})
    assert response.status_code == 422
    assert "Valeur invalide ou manquante" in response.text

    # Backdated: enough was held that day, but a later Sale would then lack shares.
    client.post(create_url(lot), data=FULL_ETF_SALE)
    response = client.post(create_url(lot), data={**ETF_SALE, "trade_date": "01/12/2023"})
    assert response.status_code == 422
    assert "la vente du 10/01/2024 (quantité 10) dépasserait" in response.text


def test_a_refused_sale_remembers_whether_its_fees_were_typed(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    lot = session.get(Transaction, etf_lot)
    assert 'name="fees_typed"' in client.get(new_sale_url(lot)).text
    # Empty fees: cleared by the user, or nothing could be suggested yet.
    for fees, typed in (("1,00", "1"), ("", "1"), ("1,00", ""), ("", "")):
        values = {**ETF_SALE, "unit_price": "", "fees": fees, "fees_typed": typed}
        state = form_state(client.post(create_url(lot), data=values).text)
        assert (state["fees"], state["feesTyped"]) == (fees, typed == "1")


def test_edit_a_sale(client: TestClient, session: Session, settings: Settings) -> None:
    lot_id = add_lot(session, settings, MSFT_LOT_A)
    sale = sell(session, lot_id, {**MSFT_SALE, "quantity": "2"})
    html = client.get(f"/sales/{sale.id}/edit").text
    assert "<title>Modifier une vente · Pécule</title>" in html
    state = form_state(html)
    assert (state["tradeDate"], state["quantity"], state["unitPrice"]) == ("01/09/2025", "2", "500")
    assert (state["fees"], state["feesTyped"], state["fxRate"]) == ("6", True, "1,1")
    # Its own rate stays: none is fetched when the page opens.
    assert 'hx-trigger="fx-refresh' in html

    # Asset and Envelope are not editable, whatever is sent.
    data = {**MSFT_SALE, "quantity": "3", "fees": "0", "asset_id": "9", "envelope_id": "9"}
    response = client.post(f"/sales/{sale.id}", data=data, follow_redirects=False)
    assert response.status_code == 303
    session.expire_all()
    assert (sale.quantity, sale.fees, sale.asset.ticker, sale.envelope_id) == (3, 0, "MSFT", 1)

    response = client.post(f"/sales/{sale.id}", data={**data, "quantity": "11"})
    assert response.status_code == 422
    assert OVERSOLD in response.text


def test_only_a_sale_or_a_position_opens_the_sale_pages(
    client: TestClient, session: Session, etf_lot: int, pea: Envelope
) -> None:
    for unknown in (etf_lot, 999):
        assert client.get(f"/sales/{unknown}/edit").status_code == 404
        assert client.post(f"/sales/{unknown}", data=ETF_SALE).status_code == 404
        assert client.delete(f"/sales/{unknown}").status_code == 404
    for asset_id, envelope_id in ((1, pea.id), (1, 99), (99, 1)):
        query = f"asset_id={asset_id}&envelope_id={envelope_id}"
        assert client.get(f"/sales/new?{query}").status_code == 404
        assert client.post(f"/sales?{query}", data=ETF_SALE).status_code == 404


def test_the_fx_fragment_speaks_of_a_sale(client: TestClient) -> None:
    query = "currency=USD&trade_date=01/09/2025"
    html = client.get(f"/fragments/fx-rate?sale=true&{query}").text
    assert "Taux de change à la vente" in html and "du jour de vente" in html
    assert "achat" not in html
    purchase = unescape(client.get(f"/fragments/fx-rate?{query}").text)
    assert "Taux de change à l'achat" in purchase and "du jour d'achat" in purchase
    no_date = client.get("/fragments/fx-rate?sale=true&currency=USD").text
    assert "Indiquez la date de vente" in no_date


# ---- "Vendre" on the positions ----------------------------------------------------


def test_a_position_in_one_envelope_opens_the_form_directly(
    client: TestClient, etf_lot: int
) -> None:
    html = client.get("/").text
    assert html.count('href="/sales/new?asset_id=1&amp;envelope_id=1"') == 1
    assert "Vendre depuis quel compte" not in html


def test_a_position_in_several_envelopes_asks_which_one(
    client: TestClient, session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id), "quantity": "2,5"})
    sell(session, etf_lot, ETF_SALE)
    menu = client.get("/").text.split('id="menu-1"')[1].split("</div>")[0]
    entries = re.findall(r'envelope_id=(\d)">\s*<span>(.*?)</span>\s*<span.*?>(.*?)</span>', menu)
    assert entries == [("1", "Compte par défaut", "6"), ("2", "PEA", "2,5")]
    # From one Envelope, there is nothing to ask.
    in_pea = client.get(f"/?envelope={pea.id}").text
    assert "Vendre depuis quel compte" not in in_pea
    assert f'href="/sales/new?asset_id=1&amp;envelope_id={pea.id}"' in in_pea


def test_the_origin_filter_does_not_reduce_what_can_be_sold(
    client: TestClient, session: Session, settings: Settings, pea: Envelope
) -> None:
    rsu = {**MSFT_LOT_B, "origin": "rsu"}
    add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, rsu)
    add_lot(session, settings, {**MSFT_LOT_A, "envelope_id": str(pea.id)})
    html = client.get("/?origin=rsu").text
    # FIFO ignores the origin: every Envelope, with its whole Open quantity.
    menu = html.split('id="menu-1"')[1].split("</div>")[0]
    assert re.findall(r'<span class="menu-note">(.*?)</span>', menu) == ["15", "10"]


# ---- the "Ventes" section ----------------------------------------------------------


def sales_section(html: str) -> str:
    return html.split('class="card sales-card')[1] if 'class="card sales-card' in html else ""


def test_the_sales_section_lists_the_sales_of_the_selection(
    client: TestClient, session: Session, settings: Settings, pea: Envelope
) -> None:
    lot_a = add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, MSFT_LOT_B)
    assert "Ventes" not in client.get("/").text

    closed = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    msft_sale = sell(session, lot_a, MSFT_SALE)
    sell(session, closed, FULL_ETF_SALE)

    flat = sales_section(client.get("/").text)
    default = sales_section(client.get("/?envelope=1").text)
    emptied = sales_section(client.get(f"/?envelope={pea.id}").text)
    for text in ("01/09/2025", "Microsoft", "Compte par défaut", f"500,00{NBSP}$"):
        assert text in flat
    # Figures of test_fifo.py, with their FX split.
    for text in (f"+988,62{NBSP}€", f"−9,79{NBSP}€", "Perf. devise locale"):
        assert text in flat and text in default and text not in emptied
    assert f"+147,00{NBSP}€" in flat and f"+18,33{NBSP}%" in flat
    assert flat.index("Microsoft") < flat.index("iShares")
    assert f'href="/sales/{msft_sale.id}/edit"' in flat
    assert f'hx-delete="/sales/{msft_sale.id}"' in flat

    # The PEA holds no open Position any more. The Envelope is named only from "Tous".
    assert "iShares" in emptied and "iShares" not in default
    assert ">Compte</th>" in flat and ">Compte</th>" not in default


def test_the_origin_filter_leaves_the_sales_alone(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    sell(session, etf_lot, ETF_SALE)
    html = client.get("/?origin=espp").text
    assert "Aucun achat d'origine ESPP" in unescape(html)
    assert "10/01/2024" in sales_section(html)


def test_delete_a_sale_redraws_the_dashboard_with_its_filter(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    sale = sell(session, etf_lot, FULL_ETF_SALE)
    headers = {"HX-Current-URL": "http://127.0.0.1:8000/?origin=standard"}
    response = client.delete(f"/sales/{sale.id}", headers=headers)
    assert response.status_code == 200
    assert response.text.lstrip().startswith('<div id="portfolio-content"')
    assert "iShares" in response.text  # the Position is open again
    assert "Total filtré : Standard" in response.text
    assert not sales_section(response.text)


def test_a_dashboard_with_only_closed_positions(
    client: TestClient, app: FastAPI, session: Session, settings: Settings
) -> None:
    lot = add_lot(session, settings, MSFT_LOT_A)
    sell(session, lot, {**MSFT_SALE, "quantity": "10"})
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)
    for url in ("/", "/?origin=espp"):
        html = client.get(url).text
        assert "Votre portefeuille est vide" not in html
        assert "Valeur totale" in html
        assert "Aucune position ouverte" in html
        assert "Répartition" not in html and "origin-filter" not in html
        assert "Microsoft" in sales_section(html)
        # The FX split of the Sale is there; the total is about open Positions.
        assert "Perf. devise locale" in sales_section(html)
        assert "Effet de change total" not in html


def test_an_asset_leaves_the_dashboard_when_all_its_positions_are_closed(
    client: TestClient, session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    in_pea = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    sell(session, etf_lot, FULL_ETF_SALE)
    positions = client.get("/").text.split('class="card sales-card')[0]
    assert "iShares" in positions
    assert "envelope_id=2" in positions and "envelope_id=1" not in positions

    sell(session, in_pea, FULL_ETF_SALE)
    assert "iShares" not in client.get("/").text.split('class="card sales-card')[0]
    # Bought again, it is the same Asset.
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "01/02/2026"})
    session.expire_all()
    (position,) = build_portfolio(session, settings).consolidated_positions
    assert (position.asset.id, position.result.quantity) == (1, 10)


# ---- CSV export -----------------------------------------------------------------


def test_the_export_holds_a_sale_as_typed(client: TestClient, pea: Envelope) -> None:
    lot = {**GBX_ETF_LOT, "envelope_id": str(pea.id)}
    client.post("/lots", data={**lot, "origin": "rsu"})
    sale = {
        "trade_date": "10/02/2025",
        "quantity": "1,5",
        "unit_price": "81,25",
        "fees": "3",
        "fx_rate": "0,8325",
        "fx_source": "ecb",
    }
    client.post(f"/sales?asset_id=1&envelope_id={pea.id}", data=sale)

    export = client.get("/export/transactions.csv").text
    bought, sold = csv.DictReader(export.splitlines())
    # The purchase keeps its original quantity: what is left of it is computed.
    assert (bought["type"], bought["quantity"], bought["origin"]) == ("buy", "4.0", "rsu")
    del sold["created_at"]
    assert sold == {
        "transaction_id": "2",
        "isin": "IE00B4L5Y983",
        "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
        "asset_type": "etf",
        "ticker": "SWDA.L",
        "exchange": "LSE",
        "currency": "GBP",
        "type": "sell",
        "trade_date": "2025-02-10",
        "quantity": "1.5",
        "unit_price": "81.25",
        "fees": "3.0",
        "fx_rate": "0.8325",
        "fx_source": "ecb",
        "envelope": "PEA",
        "ongoing_charges_pct": "",
        "origin": "",  # how a Lot was acquired: a Sale has none
        "market_price": "",
        "espp_discount_pct": "",
        "manual_price": "0",
        "price_scale": "0.01",
        "typed_price": "",
        "typed_price_date": "",
    }
    assert "Tous les achats et toutes les ventes" in client.get("/settings").text
