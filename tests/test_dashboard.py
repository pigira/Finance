"""The dashboard once something was sold: KPI cards, subtotals of Realized P/L, estimated costs."""

import re
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import NBSP, NNBSP
from app.models import Envelope
from app.schemas import EnvelopeForm
from app.services import envelopes, lots, pricing
from app.services.portfolio import build_portfolio
from tests.conftest import (
    ETF_SALE,
    EUR_ETF_LOT,
    FULL_ETF_SALE,
    MSFT_LOT_A,
    MSFT_LOT_B,
    MSFT_SALE,
    add_lot,
    sell,
)

NEW_CARDS = ("Plus-value réalisée", "Performance totale")


@pytest.fixture
def msft_lot(app: FastAPI, session: Session, settings: Settings) -> int:
    """MSFT (2 Lots) and the EUR ETF in "Compte par défaut", all priced: 500 USD at 1.10
    USD per EUR, and 95 EUR."""
    lot_id = add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, MSFT_LOT_B)
    add_lot(session, settings, EUR_ETF_LOT)
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)
    return lot_id


@pytest.fixture
def etf_lot(msft_lot: int) -> int:
    """Here, the ETF of the priced portfolio above."""
    return msft_lot + 2


@pytest.fixture
def partly_sold(session: Session, msft_lot: int, etf_lot: int) -> None:
    """12 of the 15 MSFT and 4 of the 10 ETF shares are sold (figures of test_fifo.py)."""
    sell(session, msft_lot, MSFT_SALE)
    sell(session, etf_lot, ETF_SALE)
    session.expire_all()


def kpi_cards(client: TestClient) -> dict[str, str]:
    """Label -> HTML of each card, in the order shown."""
    section = unescape(client.get("/").text).split('class="kpis"')[1].split("</section>")[0]
    cards = section.split("<article")[1:]
    return {re.search(r'kpi-label">(.*?)\s*<', card)[1]: card for card in cards}


# ---- figures ----------------------------------------------------------------------


def test_realized_pl_and_total_performance_of_the_portfolio(
    partly_sold: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings)
    # Invested: 3 MSFT of the second Lot (1 184.74) and 6 ETF shares (481.20).
    assert view.totals.cost_eur == pytest.approx(1665.94, abs=0.01)
    assert view.realized.pl_eur == pytest.approx(988.62 + 58.20, abs=0.01)
    assert view.realized.fx_effect_eur == pytest.approx(-9.79, abs=0.01)
    # Unrealized 178.90 + 88.80. Everything bought: 3 670.64 + 1 974.56 + 802.00.
    assert view.total_performance.pl_eur == pytest.approx(1314.52, abs=0.01)
    assert view.total_performance.pl_pct == pytest.approx(1314.52 / 6447.20, abs=1e-5)


def test_the_origin_filter_leaves_total_performance_alone(
    partly_sold: None, session: Session, settings: Settings
) -> None:
    filtered = build_portfolio(session, settings, origin="espp")
    assert filtered.total_performance == build_portfolio(session, settings).total_performance


def test_realized_pl_is_subtotalled_by_envelope(
    partly_sold: None, session: Session, settings: Settings, pea: Envelope
) -> None:
    closed = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    sell(session, closed, FULL_ETF_SALE)
    session.expire_all()

    default, emptied = build_portfolio(session, settings).sales_by_envelope
    assert default.totals.pl_eur == pytest.approx(1046.82, abs=0.01)
    assert default.has_foreign_sale
    # 10 x 95 - 1, bought 802.
    assert (emptied.envelope.name, emptied.has_foreign_sale) == ("PEA", False)
    assert emptied.totals.pl_eur == pytest.approx(147.00, abs=0.01)
    assert emptied.totals.pl_pct == pytest.approx(147 / 802)


# ---- KPI cards --------------------------------------------------------------------


def test_the_new_cards_appear_with_the_first_sale(
    client: TestClient, session: Session, msft_lot: int, etf_lot: int
) -> None:
    assert list(kpi_cards(client)) == [
        "Valeur totale",
        "Investi",
        "Plus-value latente",
        "Effet de change total",
        "Coûts estimés",
    ]
    sell(session, msft_lot, MSFT_SALE)
    sell(session, etf_lot, ETF_SALE)
    cards = kpi_cards(client)
    assert list(cards) == [
        "Valeur totale",
        "Investi",
        "Plus-value latente",
        "Effet de change total",
        "Plus-value réalisée",
        "Performance totale",
        "Coûts estimés",
    ]

    assert f"1{NNBSP}665,94{NBSP}€" in cards["Investi"]
    assert "positions ouvertes" in cards["Investi"].lower()

    realized = cards["Plus-value réalisée"]
    assert "(hors dividendes)" in realized
    assert "Calculée en FIFO, ce n'est pas la plus-value imposable" in realized
    assert f"+1{NNBSP}046,82{NBSP}€" in realized and f"+21,89{NBSP}%" in realized
    # Always shown, whatever the "Effet de change" toggle.
    assert "when-fx-on" not in realized
    fx_part = realized.split("dont effet de change")[1]
    assert f"−9,79{NBSP}€" in fx_part and f"−0,17{NBSP}%" in fx_part

    total = cards["Performance totale"]
    assert f"+1{NNBSP}314,52{NBSP}€" in total and f"+20,39{NBSP}%" in total


def test_the_realized_card_has_no_fx_part_without_a_foreign_sale(
    client: TestClient, session: Session, etf_lot: int
) -> None:
    sell(session, etf_lot, ETF_SALE)
    assert "effet de change" not in kpi_cards(client)["Plus-value réalisée"]


def test_the_cards_with_only_closed_positions(
    client: TestClient, session: Session, settings: Settings
) -> None:
    lot = add_lot(session, settings, MSFT_LOT_A)
    sell(session, lot, {**MSFT_SALE, "quantity": "10"})
    cards = kpi_cards(client)
    assert "Effet de change total" not in cards
    assert f">0,00{NBSP}€" in cards["Investi"]
    # Proceeds 4 994 / 1.10 = 4 540.00, cost 3 670.64: all the performance is realized.
    for label in NEW_CARDS:
        assert f"+869,36{NBSP}€" in cards[label], label
        assert f"+23,68{NBSP}%" in cards[label], label
    assert f"0,00{NBSP}€ / an" in cards["Coûts estimés"]


# ---- "Ventes", "Par compte" -----------------------------------------------------------


def test_the_sales_by_envelope_close_with_a_subtotal(
    client: TestClient, session: Session, settings: Settings, partly_sold: None, pea: Envelope
) -> None:
    closed = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    sell(session, closed, FULL_ETF_SALE)

    flat, grouped = client.get("/").text.split('id="sales-by-envelope"')
    assert "Sous-total" not in flat.split('class="card sales-card')[1]
    default, emptied = re.findall(r'<tr class="subtotal-row">.*?</tr>', grouped, re.S)
    assert f"Sous-total{NBSP}: Compte par défaut" in default
    assert f"+1{NNBSP}046,82{NBSP}€" in default and f"+21,89{NBSP}%" in default
    assert f"−9,79{NBSP}€" in default.split("when-fx-on")[1]
    assert f"Sous-total{NBSP}: PEA" in emptied
    assert f"+147,00{NBSP}€" in emptied and f"+18,33{NBSP}%" in emptied
    assert "when-fx-on" not in emptied


# ---- estimated costs: the open quantity only -----------------------------------------


@pytest.fixture
def costs_filled_in(session: Session, msft_lot: int) -> None:
    """Order fee 0.5 % (at least 2), custody 3 per Position, gains taxed at 31.4 %; the
    ETF has 0.20 % ongoing charges."""
    envelope = envelopes.all_envelopes(session)[0]
    envelope.order_fee_pct, envelope.order_fee_min_eur = 0.5, 2.0
    envelope.custody_fee_per_position_eur = 3.0
    envelope.exit_tax_rate_before_pct = 31.4
    etf = next(a for a in lots.all_assets(session) if a.ticker == "IWDA.AS")
    etf.ongoing_charges_pct = 0.20
    session.commit()


def test_costs_cover_what_is_left_after_a_partial_sale(
    costs_filled_in: None, partly_sold: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings)
    msft, etf = view.envelope_groups[0].positions
    # MSFT: 3 left, value 1 363.64, gain 178.90, order fee 6.82.
    # ETF: 6 left, value 570.00, gain 88.80, order fee 2.85.
    assert msft.costs.order_fee_eur == pytest.approx(6.82, abs=0.01)
    assert msft.costs.exit_tax_eur == pytest.approx(54.03, abs=0.01)  # 172.08 x 31.4 %
    assert etf.costs.annual_cost_eur == pytest.approx(4.14, abs=0.01)  # 3 + 0.20 % of 570
    assert etf.costs.exit_tax_eur == pytest.approx(26.99, abs=0.01)  # 85.95 x 31.4 %
    assert view.costs.annual_cost_eur == pytest.approx(7.14, abs=0.01)


def test_a_closed_position_costs_nothing_and_its_realized_pl_is_not_taxed(
    costs_filled_in: None, session: Session, settings: Settings, msft_lot: int, etf_lot: int
) -> None:
    sell(session, msft_lot, MSFT_SALE)
    sell(session, etf_lot, FULL_ETF_SALE)
    session.expire_all()
    view = build_portfolio(session, settings)
    assert view.costs.annual_cost_eur == pytest.approx(3.00)  # custody of MSFT alone
    assert view.costs.order_fee_eur == pytest.approx(6.82, abs=0.01)
    assert view.costs.exit_tax_eur == pytest.approx(54.03, abs=0.01)


def test_the_exit_tax_leaves_out_the_espp_discount_of_the_open_quantity_only(
    costs_filled_in: None, session: Session, settings: Settings
) -> None:
    pee = envelopes.create_envelope(session, EnvelopeForm(name="PEE", envelope_type="cto"))
    pee.exit_tax_rate_before_pct = 31.4
    session.commit()
    espp = {**MSFT_LOT_A, "origin": "espp", "unit_price": "360", "market_price": "400"}
    lot = add_lot(session, settings, {**espp, "envelope_id": str(pee.id)})
    sell(session, lot, {**MSFT_SALE, "quantity": "4"})
    session.expire_all()

    groups = build_portfolio(session, settings).envelope_groups
    (group,) = [group for group in groups if group.envelope.id == pee.id]
    # 6 left: value 2 727.27, cost 2 160.60 / 1.09 = 1 982.20, discount 240 / 1.09 = 220.18.
    assert group.costs.exit_tax_eur == pytest.approx(524.89 * 0.314, abs=0.01)


def test_the_exit_tax_tooltip_says_it_covers_open_positions_only(
    client: TestClient, session: Session, costs_filled_in: None, msft_lot: int
) -> None:
    def tip() -> str:
        return re.search(r'data-tip="([^"]*)"', kpi_cards(client)["Coûts estimés"])[1]

    assert "sur les positions ouvertes uniquement" in tip()
    assert "c'est un majorant" in tip()
    # Gains already realized are left out too: the figure may now be too low.
    sell(session, msft_lot, MSFT_SALE)
    assert "sur les positions ouvertes uniquement" in tip()
    assert "majorant" not in tip()
