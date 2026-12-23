"""The portfolio view: Consolidated positions, and Positions grouped by Envelope."""

import re
from datetime import date, datetime
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import NBSP, NNBSP
from app.schemas import EnvelopeForm
from app.services import envelopes, lots, pricing
from app.services.portfolio import build_portfolio
from tests.conftest import EUR_ETF_LOT, MSFT_LOT_A, MSFT_LOT_B, add_lot


@pytest.fixture
def two_ctos(app: FastAPI, session: Session, settings: Settings) -> None:
    """MSFT split over two CTOs, the EUR ETF in the first one; "Compte par défaut" stays empty."""
    first = envelopes.create_envelope(
        session, EnvelopeForm(name="CTO Courtier A", envelope_type="cto")
    )
    second = envelopes.create_envelope(
        session, EnvelopeForm(name="CTO Courtier B", envelope_type="cto")
    )
    add_lot(session, settings, {**MSFT_LOT_A, "envelope_id": str(first.id)})
    add_lot(session, settings, {**MSFT_LOT_B, "envelope_id": str(second.id)})
    add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(first.id)})
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)


def test_positions_are_grouped_by_envelope_with_subtotals(
    two_ctos: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings)

    # Largest envelope first; an envelope without open Position is left out.
    groups = view.envelope_groups
    assert [group.envelope.name for group in groups] == ["CTO Courtier A", "CTO Courtier B"]

    first, second = groups
    assert [position.asset.ticker for position in first.positions] == ["MSFT", "IWDA.AS"]
    assert first.positions[0].result.value_eur == pytest.approx(4545.45, abs=0.01)  # lot A only
    assert first.positions[1].result.value_eur == pytest.approx(950.00, abs=0.01)
    assert first.totals.value_eur == pytest.approx(5495.45, abs=0.01)
    assert first.totals.pl_eur == pytest.approx(874.81 + 148.00, abs=0.01)  # MSFT lot A + ETF

    assert [position.asset.ticker for position in second.positions] == ["MSFT"]
    assert second.totals.value_eur == pytest.approx(2272.73, abs=0.01)  # lot B only

    assert view.totals.value_eur == pytest.approx(7768.18, abs=0.01)


def test_envelope_subtotals_add_up_to_the_portfolio_totals(
    two_ctos: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings)
    for figure in ("value_eur", "cost_eur", "pl_eur"):
        subtotals = sum(getattr(group.totals, figure) for group in view.envelope_groups)
        assert subtotals == pytest.approx(getattr(view.totals, figure), abs=0.005), figure


def test_a_consolidated_position_sums_its_envelopes_and_names_them(
    two_ctos: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings)
    msft, etf = view.consolidated_positions

    assert msft.result.value_eur == pytest.approx(6818.18, abs=0.01)
    assert msft.result.pl_eur == pytest.approx(1172.98, abs=0.01)
    assert [envelope.name for envelope in msft.envelopes] == ["CTO Courtier A", "CTO Courtier B"]
    assert [envelope.name for envelope in etf.envelopes] == ["CTO Courtier A"]


@pytest.fixture
def cto_a_with_costs(two_ctos: None, session: Session) -> None:
    """CTO Courtier A charges an order fee and custody, and its gains are taxed at 31.4 %.
    CTO Courtier B has no cost property at all; the ETF has 0.20 % ongoing charges."""
    cto_a = next(e for e in envelopes.all_envelopes(session) if e.name == "CTO Courtier A")
    cto_a.order_fee_pct, cto_a.order_fee_min_eur = 0.5, 2.0
    cto_a.custody_fee_per_position_eur = 3.0
    cto_a.exit_tax_rate_before_pct = 31.4
    etf = next(a for a in lots.all_assets(session) if a.ticker == "IWDA.AS")
    etf.ongoing_charges_pct = 0.20
    session.commit()


def test_estimated_costs_of_positions_envelopes_and_portfolio(
    cto_a_with_costs: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings)
    cto_a, cto_b = view.envelope_groups
    msft_in_a, etf = cto_a.positions

    # MSFT lot A: value 4 545.45, cost 3 670.64. Order fee 0.5 % = 22.73, custody 3 per line.
    # ETF: value 950.00, cost 802.00. Order fee 4.75; custody 3 + 0.20 % of 950 = 4.90.
    # Taxable 852.09 + 143.25 = 995.33, x 31.4 % = 312.54, split 267.55 / 44.98.
    assert msft_in_a.costs.annual_cost_eur == pytest.approx(3.00, abs=0.01)
    assert msft_in_a.costs.order_fee_eur == pytest.approx(22.73, abs=0.01)
    assert msft_in_a.costs.exit_tax_eur == pytest.approx(267.55, abs=0.01)
    assert msft_in_a.costs.exit_cost_eur == pytest.approx(22.73 + 267.55, abs=0.01)
    assert etf.costs.annual_cost_eur == pytest.approx(4.90, abs=0.01)
    assert etf.costs.exit_tax_eur == pytest.approx(44.98, abs=0.01)
    assert cto_a.costs.annual_cost_eur == pytest.approx(7.90, abs=0.01)
    assert cto_a.costs.exit_cost_eur == pytest.approx(340.01, abs=0.01)

    # CTO Courtier B: no fee, and its tax is unknown, not zero.
    assert cto_b.costs.annual_cost_eur == 0
    assert cto_b.costs.exit_tax_eur is None

    # A Consolidated position, and the portfolio, add up their parts; with CTO Courtier B's
    # tax unknown, their exit cost is the known part, a lower bound.
    msft = view.consolidated_positions[0]
    assert msft.costs.annual_cost_eur == pytest.approx(3.00, abs=0.01)
    assert msft.costs.exit_cost_eur == pytest.approx(22.73 + 267.55, abs=0.01)
    assert not msft.costs.exit_tax_complete
    assert view.costs.annual_cost_eur == pytest.approx(7.90, abs=0.01)
    assert view.costs.exit_cost_eur == pytest.approx(340.01, abs=0.01)
    assert not view.costs.exit_tax_complete


def test_the_oldest_purchase_dates_an_envelope_without_opening_date(
    app: FastAPI, session: Session, settings: Settings
) -> None:
    pea = envelopes.create_envelope(session, EnvelopeForm(name="PEA", envelope_type="pea"))
    pea.exit_tax_rate_before_pct, pea.exit_tax_threshold_years = 31.4, 5
    pea.exit_tax_rate_after_pct = 18.6
    session.commit()
    add_lot(
        session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id), "trade_date": "10/01/2021"}
    )
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)
    today = datetime(2026, 11, 21, 11, 0)

    # Bought on 10/01/2021: more than 5 years ago, so 18.6 % of the 148.00 gain.
    (group,) = build_portfolio(session, settings, now=today).envelope_groups
    assert group.costs.exit_tax_eur == pytest.approx(27.53, abs=0.01)

    # An opening date typed in wins: opened 01/06/2022, not 5 years yet, 31.4 %.
    pea.opening_date = date(2022, 6, 1)
    session.commit()
    (group,) = build_portfolio(session, settings, now=today).envelope_groups
    assert group.costs.exit_tax_eur == pytest.approx(46.47, abs=0.01)


def test_allocation_by_envelope_and_envelopes_without_exit_tax(
    cto_a_with_costs: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings)

    by_envelope = [
        (s.label, round(s.value_eur, 2), s.color_slot) for s in view.allocations["envelope"]
    ]
    assert by_envelope == [("CTO Courtier A", 5495.45, 1), ("CTO Courtier B", 2272.73, 2)]

    # Named where a total is only a lower bound because of them.
    assert view.envelopes_without_exit_tax == ["CTO Courtier B"]
    msft, etf = view.consolidated_positions
    assert msft.envelopes_without_exit_tax == ["CTO Courtier B"]
    assert etf.envelopes_without_exit_tax == []


# ---- the dashboard ----------------------------------------------------------------


def test_the_dashboard_offers_both_groupings(client: TestClient, two_ctos: None) -> None:
    html = client.get("/").text
    assert "setPositionsView('asset')" in html
    assert "setPositionsView('envelope')" in html
    by_asset, by_envelope = html.split('id="positions-by-envelope"')

    # "Par actif": each row names its envelope, or says how many it spans.
    assert '<span class="asset-envelope">2 comptes</span>' in by_asset
    assert '<span class="asset-envelope">CTO Courtier A</span>' in by_asset

    # "Par compte": one group per envelope holding something, largest first, with a subtotal.
    assert "Compte par défaut" not in by_envelope
    assert by_envelope.index("CTO Courtier A") < by_envelope.index("CTO Courtier B")
    assert f"Sous-total{NBSP}: CTO Courtier A" in by_envelope
    assert f"5{NNBSP}495,45{NBSP}€" in by_envelope
    assert f"+1{NNBSP}022,81{NBSP}€" in by_envelope  # its P/L
    assert f"2{NNBSP}272,73{NBSP}€" in by_envelope
    # The subtotal also says what was invested: MSFT lot A 3 670,64 € + ETF 802,00 €.
    assert f"investi 4{NNBSP}472,64{NBSP}€" in by_envelope


def test_each_row_of_an_envelope_names_it_for_screen_readers(
    client: TestClient, two_ctos: None
) -> None:
    by_envelope = client.get("/").text.split('id="positions-by-envelope"')[1]
    # The visible envelope name is the group header; each row repeats it, unseen.
    assert by_envelope.count('<span class="sr-only">CTO Courtier A : </span>') == 2
    assert by_envelope.count('<span class="sr-only">CTO Courtier B : </span>') == 1


def test_the_allocation_card_has_a_tab_per_envelope(client: TestClient, two_ctos: None) -> None:
    html = client.get("/").text
    assert "show('envelope')" in html
    assert ">Par compte</button>" in html.split('id="allocation-title"')[1].split("</header>")[0]
    assert "x-show=\"tab === 'envelope'\"" in html


def test_positions_show_their_annual_and_exit_costs(
    client: TestClient, cto_a_with_costs: None
) -> None:
    html = unescape(client.get("/").text)
    by_asset, by_envelope = html.split('id="positions-by-envelope"')
    for table in (by_asset, by_envelope):
        assert 'data-sort="annualCost"' in table and 'data-sort="exitCost"' in table

    # "Par compte": MSFT in CTO Courtier A, its exit cost fully known, and its breakdown.
    assert f"290,28{NBSP}€" in by_envelope  # 22.73 order fee + 267.55 tax
    assert f"Courtage à la vente : 22,73{NBSP}€" in by_envelope
    assert f"Impôt latent : 267,55{NBSP}€" in by_envelope
    assert f"Frais du compte : 4,90{NBSP}€" not in by_envelope  # the ETF's 4.90 is split:
    assert f"Frais du compte : 3,00{NBSP}€ · Frais courants : 1,90{NBSP}€" in by_envelope
    # MSFT in CTO Courtier B: its tax is unknown.
    assert "Fiscalité non renseignée pour ce compte" in by_envelope

    # "Par actif": MSFT spans both, so its exit cost is a lower bound that says why.
    assert f"≥{NBSP}290,28{NBSP}€" in by_asset
    assert "hors fiscalité de : CTO Courtier B" in by_asset


def test_a_kpi_card_sums_up_the_estimated_costs(client: TestClient, cto_a_with_costs: None) -> None:
    kpis = unescape(client.get("/").text).split('class="kpis"')[1].split("</section>")[0]
    assert "Coûts estimés" in kpis
    assert f"7,90{NBSP}€ / an" in kpis
    # CTO Courtier B's tax is unknown: the exit cost is a lower bound, and says why.
    assert f"sortie ≥{NBSP}340,01{NBSP}€" in kpis
    assert "hors fiscalité de : CTO Courtier B" in kpis


def test_costs_never_change_the_pl(
    cto_a_with_costs: None, session: Session, settings: Settings
) -> None:
    totals = build_portfolio(session, settings).totals
    # The reference P/L of MSFT (+1 172.98) and of the ETF (+148.00), costs or not.
    assert totals.pl_eur == pytest.approx(1172.98 + 148.00, abs=0.01)


def test_cost_tooltips_are_read_by_screen_readers(
    client: TestClient, cto_a_with_costs: None
) -> None:
    by_envelope = unescape(client.get("/").text).split('id="positions-by-envelope"')[1]
    # The breakdown exists as text, not only in a hover bubble.
    assert f'<span class="sr-only"> : Courtage à la vente : 22,73{NBSP}€' in by_envelope
    # A dash says what it means.
    assert '<span aria-hidden="true">—</span><span class="sr-only">inconnu</span>' in by_envelope


def test_tooltips_say_what_is_unknown_and_what_is_a_lower_bound(
    client: TestClient, cto_a_with_costs: None
) -> None:
    html = unescape(client.get("/").text)
    by_asset, by_envelope = html.split('id="positions-by-envelope"')
    # One Position: its own Envelope.
    assert "Fiscalité non renseignée pour ce compte" in by_envelope
    # A lower bound is not "a maximum": the caveat is only on complete figures.
    tips = re.findall(r'data-tip="([^"]*)"', by_asset)
    lower_bound_tip = next(tip for tip in tips if "hors fiscalité de" in tip)
    assert "majorant" not in lower_bound_tip
    assert "Abattements ignorés : c'est un majorant" in by_envelope  # MSFT in CTO Courtier A


def test_a_total_with_no_known_tax_names_the_envelopes(client: TestClient, two_ctos: None) -> None:
    kpis = unescape(client.get("/").text).split('class="kpis"')[1].split("</section>")[0]
    assert "Fiscalité non renseignée : CTO Courtier A, CTO Courtier B" in kpis


def test_an_unknown_exit_cost_sorts_by_its_order_fee(
    client: TestClient, cto_a_with_costs: None, session: Session
) -> None:
    cto_b = next(e for e in envelopes.all_envelopes(session) if e.name == "CTO Courtier B")
    cto_b.order_fee_min_eur = 5.0
    session.commit()
    by_envelope = client.get("/").text.split('id="positions-by-envelope"')[1]
    cto_b_group = by_envelope.split("CTO Courtier B")[1]
    assert 'data-exit-cost="5.0"' in cto_b_group


# ---- origin: subtotals and filter ------------------------------------------------------

# The market is at 500 USD and 1.10 USD per EUR (see providers/mock.py).
ESPP_LOT = {**MSFT_LOT_A, "origin": "espp", "unit_price": "360", "market_price": "400"}
RSU_LOT = {**MSFT_LOT_B, "origin": "rsu"}


@pytest.fixture
def msft_by_origin(app: FastAPI, session: Session, settings: Settings) -> None:
    """MSFT from an ESPP, an RSU and an ordinary purchase in one CTO, plus a standard ETF."""
    for lot in (ESPP_LOT, RSU_LOT, MSFT_LOT_A, EUR_ETF_LOT):
        add_lot(session, settings, lot)
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)


def test_subtotals_by_origin_add_up_to_the_consolidated_position(
    msft_by_origin: None, session: Session, settings: Settings
) -> None:
    msft = build_portfolio(session, settings).consolidated_positions[0]
    groups = msft.origin_groups
    assert [(g.origin, g.result.quantity) for g in groups] == [
        ("standard", 10),
        ("espp", 10),
        ("rsu", 5),
    ]
    for figure in ("value_eur", "cost_eur", "pl_eur", "discount_gain_eur"):
        subtotals = sum(getattr(group.result, figure) for group in groups)
        assert subtotals == pytest.approx(getattr(msft.result, figure)), figure
    assert [round(g.result.discount_gain_eur, 2) for g in groups] == [0, 366.97, 0]


def test_the_filter_reduces_the_table_but_not_the_kpis_nor_the_donuts(
    msft_by_origin: None, session: Session, settings: Settings
) -> None:
    everything = build_portfolio(session, settings)
    view = build_portfolio(session, settings, origin="espp")

    (msft,) = view.table.positions
    (group,) = view.table.envelope_groups
    assert (msft.result.quantity, msft.costs, group.costs) == (10, None, None)
    assert view.table.totals.value_eur == group.totals.value_eur == msft.result.value_eur
    assert view.table.totals.discount_gain_eur == pytest.approx(366.97, abs=0.01)

    assert view.totals == everything.totals
    assert view.costs == everything.costs
    assert view.allocations == everything.allocations


def test_the_espp_discount_is_left_out_of_the_exit_tax_only(
    app: FastAPI, session: Session, settings: Settings
) -> None:
    envelopes.all_envelopes(session)[0].exit_tax_rate_before_pct = 31.4
    add_lot(session, settings, ESPP_LOT)
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)

    lot = lots.all_assets(session)[0].transactions[0]
    espp = build_portfolio(session, settings)
    lot.origin = "standard"  # same prices, but this discount was never taxed
    standard = build_portfolio(session, settings)

    assert espp.totals == standard.totals
    saved = standard.costs.exit_tax_eur - espp.costs.exit_tax_eur
    assert saved == pytest.approx(0.314 * 366.97, abs=0.01)


def test_the_page_shows_origins_and_keeps_its_filter_on_redraw(
    msft_by_origin: None, client: TestClient
) -> None:
    html = unescape(client.get("/").text)
    assert "Sous-total : ESPP" in html and "Sous-total : RSU" in html
    assert f"dont décote +366,97{NBSP}€" in html
    assert "Total filtré" not in html

    filtered = client.get("/?origin=espp").text
    assert "Total filtré : ESPP" in filtered
    assert 'id="origin-filter-espp" aria-pressed="true"' in filtered
    assert "iShares" not in table_of(filtered)

    page = {"HX-Current-URL": "http://127.0.0.1:8000/?origin=espp"}
    assert "Total filtré : ESPP" in client.post("/refresh", headers=page).text
    # Deleting the last ESPP lot leaves the filter bar, to get out of the filter.
    after = unescape(client.delete("/lots/1", headers=page).text)
    assert "Aucun achat d'origine ESPP" in after
    assert "origin-filter-all" in after


def table_of(html: str) -> str:
    return html[html.index('id="positions-table"') :]


def test_an_unknown_origin_means_no_filter(msft_by_origin: None, client: TestClient) -> None:
    assert "Total filtré" not in client.get("/?origin=gift").text
