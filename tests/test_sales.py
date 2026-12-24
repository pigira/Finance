"""Sales through the service layer: rules, history edits, and what the portfolio shows."""

from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Asset, Envelope, Transaction
from app.schemas import EnvelopeForm, LotForm, SaleForm
from app.services import envelopes, history, lots, pricing, sales
from app.services.errors import FormError
from app.services.portfolio import build_portfolio
from tests.conftest import EUR_ETF_LOT, MSFT_LOT_A, MSFT_LOT_B, add_lot

TODAY = date(2026, 11, 16)
OVERSOLD = "Quantité supérieure à la position ouverte à cette date"

# EUR_ETF_LOT: 10 shares bought on 12/09/2023.
ETF_SALE = {"trade_date": "10/01/2024", "quantity": "4", "unit_price": "95,00", "fees": "1,00"}
MSFT_SALE = {
    "trade_date": "01/09/2025",
    "quantity": "12",
    "unit_price": "500,00",
    "fees": "6,00",
    "fx_rate": "1,1000",
    "fx_source": "ecb",
}


def sale_form(values: dict[str, str]) -> SaleForm:
    return SaleForm.model_validate(values, context={"today": TODAY})


def lot_form(values: dict[str, str]) -> LotForm:
    return LotForm.model_validate(values, context={"today": TODAY})


def sell(session: Session, lot_id: int, values: dict[str, str]) -> Transaction:
    """Sell from the Position the lot belongs to."""
    lot = session.get(Transaction, lot_id)
    return sales.create_sale(session, lot.asset, lot.envelope, sale_form(values))


def database_rows(session: Session) -> list[tuple]:
    """Every column of the assets and transactions, as stored."""
    return [
        tuple(row)
        for model in (Asset, Transaction)
        for row in session.execute(select(*model.__table__.columns).order_by(model.id))
    ]


def assert_refused(session: Session, action, field: str, message: str) -> None:
    """The action raises this FormError and leaves the session and the database as they were."""
    before = database_rows(session)
    with pytest.raises(FormError) as refusal:
        action()
    assert (refusal.value.field, refusal.value.message) == (field, message)
    assert not session.new and not session.dirty and not session.deleted
    session.commit()  # what a later commit of the same session would save
    assert database_rows(session) == before


def broken_sale(day: str, quantity: str) -> str:
    return (
        f"Modification refusée : la vente du {day} (quantité {quantity}) dépasserait "
        "la position ouverte à cette date"
    )


@pytest.fixture
def pea(session: Session) -> Envelope:
    return envelopes.create_envelope(session, EnvelopeForm(name="PEA", envelope_type="pea"))


@pytest.fixture
def etf_lot(session: Session, settings: Settings) -> int:
    return add_lot(session, settings, EUR_ETF_LOT)


# ---- creating a Sale ------------------------------------------------------------


def test_a_sale_is_stored_in_the_envelope_of_its_position(
    session: Session, settings: Settings
) -> None:
    lot_id = add_lot(session, settings, MSFT_LOT_A)
    sale = sell(session, lot_id, {**MSFT_SALE, "quantity": "2,5"})
    session.expire_all()
    assert (sale.type, sale.trade_date, sale.quantity) == ("sell", date(2025, 9, 1), 2.5)
    assert (sale.unit_price, sale.fees, sale.fx_rate, sale.fx_source) == (500, 6, 1.1, "ecb")
    assert (sale.asset.ticker, sale.envelope.name) == ("MSFT", "Compte par défaut")


def test_a_foreign_sale_needs_an_fx_rate(session: Session, settings: Settings) -> None:
    lot_id = add_lot(session, settings, MSFT_LOT_A)
    for missing in ("", "0"):
        values = {**MSFT_SALE, "quantity": "1", "fx_rate": missing}
        assert_refused(
            session,
            lambda values=values: sell(session, lot_id, values),
            "fx_rate",
            "Taux de change EUR/USD requis",
        )

    typed = {**MSFT_SALE, "quantity": "1", "fx_source": ""}
    sale = sell(session, lot_id, typed)
    assert (sale.fx_rate, sale.fx_source) == (1.1, "manual")
    assert_refused(
        session,
        lambda: sales.update_sale(session, sale, sale_form({**typed, "fx_rate": ""})),
        "fx_rate",
        "Taux de change EUR/USD requis",
    )


def test_a_sale_in_euros_stores_no_rate(session: Session, etf_lot: int) -> None:
    sale = sell(session, etf_lot, {**ETF_SALE, "fx_rate": "1,2", "fx_source": "ecb"})
    assert (sale.fx_rate, sale.fx_source) == (None, None)


def test_sale_form_messages() -> None:
    with pytest.raises(ValidationError) as error:
        sale_form({"trade_date": "17/11/2026", "quantity": "0", "unit_price": "-1", "fees": "-1"})
    messages = {item["loc"][0]: item["msg"] for item in error.value.errors()}
    assert "La date de vente ne peut pas être dans le futur" in messages["trade_date"]
    assert "Doit être supérieur à 0" in messages["quantity"]
    assert "Doit être supérieur à 0" in messages["unit_price"]
    assert "Ne peut pas être négatif" in messages["fees"]


def test_a_sale_cannot_exceed_the_open_quantity_at_its_date(
    session: Session, settings: Settings, etf_lot: int
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "01/06/2024", "quantity": "5"})

    # 10 held in January, 15 since June.
    too_early = {**ETF_SALE, "quantity": "11"}
    assert_refused(session, lambda: sell(session, etf_lot, too_early), "quantity", OVERSOLD)
    before_any = {**ETF_SALE, "trade_date": "11/09/2023"}
    assert_refused(session, lambda: sell(session, etf_lot, before_any), "quantity", OVERSOLD)
    too_much = {**ETF_SALE, "trade_date": "02/06/2024", "quantity": "16"}
    assert_refused(session, lambda: sell(session, etf_lot, too_much), "quantity", OVERSOLD)

    sell(session, etf_lot, {**ETF_SALE, "trade_date": "02/06/2024", "quantity": "15"})


def test_a_backdated_sale_cannot_break_a_later_one(session: Session, etf_lot: int) -> None:
    sell(session, etf_lot, {**ETF_SALE, "trade_date": "01/03/2024", "quantity": "8"})
    assert_refused(
        session,
        lambda: sell(session, etf_lot, {**ETF_SALE, "quantity": "3"}),
        "form",
        broken_sale("01/03/2024", "8"),
    )


def test_a_sale_never_draws_on_another_envelope(
    session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    pea_lot = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    assert_refused(
        session,
        lambda: sell(session, pea_lot, {**ETF_SALE, "quantity": "11"}),
        "quantity",
        OVERSOLD,
    )


def test_everything_can_be_sold_despite_float_residues(
    session: Session, settings: Settings
) -> None:
    first = add_lot(session, settings, {**EUR_ETF_LOT, "quantity": "0,1"})
    add_lot(session, settings, {**EUR_ETF_LOT, "quantity": "0,2"})
    sell(session, first, {**ETF_SALE, "quantity": "0,3"})
    session.expire_all()
    assert pricing.held_assets(session) == []


def test_a_sale_can_consume_a_lot_bought_and_entered_later_the_same_day(
    session: Session, settings: Settings, etf_lot: int
) -> None:
    sell(session, etf_lot, {**ETF_SALE, "quantity": "10"})
    same_day = {**EUR_ETF_LOT, "trade_date": ETF_SALE["trade_date"], "quantity": "3"}
    later_entry = add_lot(session, settings, same_day)
    sell(session, later_entry, {**ETF_SALE, "quantity": "3"})
    # The first Sale now leans on that purchase too.
    assert_refused(
        session,
        lambda: lots.delete_lot(session, session.get(Transaction, later_entry)),
        "form",
        broken_sale("10/01/2024", "3"),
    )


# ---- editing and deleting a Sale --------------------------------------------------


def test_edit_a_sale(session: Session, etf_lot: int) -> None:
    sale = sell(session, etf_lot, ETF_SALE)
    # Its own quantity does not count against it.
    edited = {**ETF_SALE, "trade_date": "11/01/2024", "quantity": "10", "unit_price": "90"}
    sales.update_sale(session, sale, sale_form(edited))
    session.expire_all()
    assert (sale.trade_date, sale.quantity, sale.unit_price) == (date(2024, 1, 11), 10, 90)

    over = {**edited, "quantity": "10,5"}
    assert_refused(
        session, lambda: sales.update_sale(session, sale, sale_form(over)), "quantity", OVERSOLD
    )


def test_editing_a_sale_cannot_break_a_later_one(session: Session, etf_lot: int) -> None:
    sale = sell(session, etf_lot, ETF_SALE)
    sell(session, etf_lot, {**ETF_SALE, "trade_date": "01/03/2024", "quantity": "6"})
    assert_refused(
        session,
        lambda: sales.update_sale(session, sale, sale_form({**ETF_SALE, "quantity": "5"})),
        "form",
        broken_sale("01/03/2024", "6"),
    )


def test_delete_a_sale(session: Session, etf_lot: int) -> None:
    sale = sell(session, etf_lot, {**ETF_SALE, "quantity": "10"})
    sales.delete_sale(session, sale)
    session.expire_all()
    assert [asset.ticker for asset in pricing.held_assets(session)] == ["IWDA.AS"]


# ---- editing the Lots behind a Sale -------------------------------------------------


def test_a_lot_edit_that_breaks_a_sale_is_refused_naming_the_first_one(
    session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    sell(session, etf_lot, {**ETF_SALE, "trade_date": "01/03/2024", "quantity": "2,5"})
    sell(session, etf_lot, ETF_SALE)  # entered second, but the first one by date
    lot = session.get(Transaction, etf_lot)
    refusal = broken_sale("10/01/2024", "4")

    for change in (
        {"quantity": "3"},
        {"trade_date": "11/01/2024"},
        {"envelope_id": str(pea.id)},  # moved away
        # Asset fields and the switch to a manual price must not be saved either.
        {"quantity": "3", "name": "Autre nom", "manual_price": "on", "ticker": ""},
    ):
        form = lot_form({**EUR_ETF_LOT, **change})
        assert_refused(
            session,
            lambda form=form: lots.update_lot(session, lot, form, settings),
            "form",
            refusal,
        )
    assert_refused(session, lambda: lots.delete_lot(session, lot), "form", refusal)

    # Enough for the first Sale, not for the second.
    form = lot_form({**EUR_ETF_LOT, "quantity": "6"})
    assert_refused(
        session,
        lambda: lots.update_lot(session, lot, form, settings),
        "form",
        broken_sale("01/03/2024", "2,5"),
    )


def test_a_sold_lot_can_be_corrected(session: Session, settings: Settings) -> None:
    lot_id = add_lot(session, settings, MSFT_LOT_A)
    sell(session, lot_id, {**MSFT_SALE, "quantity": "10"})
    corrected = {**MSFT_LOT_A, "unit_price": "390", "fees": "2", "fx_rate": "1,08"}
    lots.update_lot(session, session.get(Transaction, lot_id), lot_form(corrected), settings)
    session.expire_all()
    assert session.get(Transaction, lot_id).unit_price == 390


def test_a_lot_can_move_into_an_envelope_with_later_sales(
    session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    pea_values = {**EUR_ETF_LOT, "envelope_id": str(pea.id), "trade_date": "02/01/2024"}
    pea_lot = add_lot(session, settings, pea_values)
    sell(session, pea_lot, {**ETF_SALE, "quantity": "10"})

    moved = lot_form({**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    lots.update_lot(session, session.get(Transaction, etf_lot), moved, settings)
    # The Sale now consumes the older Lot, so the other one can go.
    lots.delete_lot(session, session.get(Transaction, pea_lot))


# ---- code that must tell purchases from Sales ------------------------------------------


def test_the_last_used_envelope_is_the_one_of_the_latest_purchase(
    session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    sell(session, etf_lot, ETF_SALE)
    assert envelopes.last_used_envelope(session).name == "PEA"


def test_an_envelope_with_sales_cannot_be_deleted(session: Session, etf_lot: int) -> None:
    sell(session, etf_lot, ETF_SALE)
    session.expire_all()
    with pytest.raises(FormError) as refusal:
        envelopes.delete_envelope(session, session.get(Envelope, 1))
    assert "contient des achats ou des ventes" in refusal.value.message


def test_an_asset_without_quote_is_valued_at_its_last_purchase_price(
    session: Session, settings: Settings
) -> None:
    lot_id = add_lot(session, settings, MSFT_LOT_A)
    sell(session, lot_id, {**MSFT_SALE, "quantity": "1", "unit_price": "999", "fx_rate": "2"})
    session.expire_all()
    (msft,) = build_portfolio(session, settings).consolidated_positions
    assert msft.last_price == 400
    assert msft.fx_rate_now == 1.09


# ---- the portfolio, with Sales ----------------------------------------------------------


def test_the_portfolio_shows_open_quantities(
    app: FastAPI, session: Session, settings: Settings, pea: Envelope
) -> None:
    lot_a = add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, MSFT_LOT_B)
    # Older than both, but in another Envelope: the Sale leaves it alone.
    elsewhere = {**MSFT_LOT_A, "trade_date": "02/01/2024", "envelope_id": str(pea.id)}
    add_lot(session, settings, elsewhere)
    etf = add_lot(session, settings, EUR_ETF_LOT)
    sell(session, lot_a, MSFT_SALE)
    sell(session, etf, {**ETF_SALE, "quantity": "10"})
    session.expire_all()

    report = pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)
    assert report.prices_updated == 1  # the ETF is no longer held

    view = build_portfolio(session, settings)
    (msft,) = view.consolidated_positions
    assert [lot.result.quantity for lot in msft.lots] == [10, 3]
    assert msft.result.quantity == 13
    # Lot B, 3 shares left: (3 x 450 + 0.60) / 1.14 = 1 184.74
    assert msft.lots[1].result.cost_eur == pytest.approx(1184.74, abs=0.01)

    by_envelope = {group.envelope.name: group for group in view.envelope_groups}
    assert by_envelope["Compte par défaut"].positions[0].result.quantity == 3
    assert len(by_envelope["Compte par défaut"].positions) == 1
    assert by_envelope["PEA"].positions[0].result.quantity == 10
    assert view.totals.cost_eur == pytest.approx(3670.64 + 1184.74, abs=0.01)


def test_realized_pl_is_derived_from_the_stored_history(
    session: Session, settings: Settings
) -> None:
    lot_a = add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, MSFT_LOT_B)
    sale = sell(session, lot_a, MSFT_SALE)
    session.expire_all()

    realized = history.replay(sale.asset.transactions).realized[sale.id]
    # Worked out by hand in test_fifo.py (same Lots, same Sale).
    assert realized.pl_eur == pytest.approx(988.62, abs=0.01)
    assert realized.fx_effect_eur == pytest.approx(-9.79, abs=0.01)


# ---- the existing pages, with Sales in the database ----------------------------------------


def test_a_refused_lot_change_is_explained_on_the_page(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    sell(session, etf_lot, ETF_SALE)
    refusal = broken_sale("10/01/2024", "4")

    response = client.delete(f"/lots/{etf_lot}")
    assert response.status_code == 200  # HTMX only swaps a successful answer
    assert refusal in response.text
    assert "iShares Core MSCI World" in response.text

    response = client.post(f"/lots/{etf_lot}", data={**EUR_ETF_LOT, "quantity": "3"})
    assert response.status_code == 422
    assert refusal in response.text


def test_the_purchase_pages_do_not_open_a_sale(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    sale = sell(session, etf_lot, ETF_SALE)
    assert client.get(f"/lots/{sale.id}/edit").status_code == 404
    assert client.post(f"/lots/{sale.id}", data=EUR_ETF_LOT).status_code == 404
    assert client.delete(f"/lots/{sale.id}").status_code == 404


def test_pages_count_purchases_and_show_what_is_left_of_a_lot(
    client: TestClient, session: Session, settings: Settings
) -> None:
    lot_a = add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, MSFT_LOT_B)
    sell(session, lot_a, {**MSFT_SALE, "quantity": "7"})
    assert "2 achats, 1 actif" in client.get("/settings").text
    lots_table = client.get("/").text.split('class="lots"')[1]
    assert '<td data-label="Quantité">3</td>' in lots_table
