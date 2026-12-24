"""One selection drives the page: Tous › Compte › Actif."""

import re
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import NBSP, NNBSP
from app.models import Envelope
from app.services import pricing
from app.services.portfolio import PortfolioView, build_portfolio
from tests.conftest import (
    BASE_URL,
    ETF_SALE,
    EUR_ETF_LOT,
    FULL_ETF_SALE,
    MSFT_LOT_A,
    MSFT_LOT_B,
    MSFT_SALE,
    add_lot,
    sell,
)

DEFAULT, PEA, CLOSED = 1, 2, 3  # ids of the Envelopes below
MSFT, ETF = 1, 2  # ids of the Assets


@pytest.fixture
def three_envelopes(app: FastAPI, session: Session, settings: Settings, pea: Envelope) -> None:
    """Priced at 500 USD (1.10 USD per EUR) and 95 EUR:
    - "Compte par défaut": MSFT, 10 bought and 2 sold; the ETF, 10 bought and 4 sold;
    - "PEA": 5 MSFT from an RSU;
    - "Ancien CTO": the ETF, sold in full.
    """
    old = Envelope(name="Ancien CTO", envelope_type="cto")
    session.add(old)
    session.commit()
    msft = add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, {**MSFT_LOT_B, "envelope_id": str(PEA), "origin": "rsu"})
    etf = add_lot(session, settings, EUR_ETF_LOT)
    closed = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(old.id)})
    sell(session, msft, {**MSFT_SALE, "quantity": "2"})
    sell(session, etf, ETF_SALE)
    sell(session, closed, FULL_ETF_SALE)
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)
    session.expire_all()


# ---- figures ------------------------------------------------------------------------


def test_an_envelope_narrows_every_figure_to_what_it_holds(
    three_envelopes: None, session: Session, settings: Settings
) -> None:
    view = build_portfolio(session, settings, envelope_id=PEA)
    # 5 x 500 / 1.10; cost (5 x 450 + 1) / 1.14.
    assert view.totals.value_eur == pytest.approx(2272.73, abs=0.01)
    assert view.totals.pl_eur == pytest.approx(298.17, abs=0.01)
    assert [position.asset.id for position in view.table.positions] == [MSFT]
    assert view.sales == []
    assert view.total_performance.pl_eur == view.totals.pl_eur
    assert [item.label for item in view.allocations["asset"]] == ["Microsoft Corporation"]
    assert view.costs.order_fee_eur == pytest.approx(11.36, abs=0.01)  # 0.5 % of the value


def test_the_envelopes_add_up_to_everything(
    three_envelopes: None, session: Session, settings: Settings
) -> None:
    def figures(view: PortfolioView) -> list[float]:
        return [
            view.totals.value_eur,
            view.totals.cost_eur,
            view.totals.pl_eur,
            view.totals.fx_effect_eur,
            view.realized.pl_eur,
            view.realized.fx_effect_eur,
            view.total_performance.pl_eur,
            view.costs.annual_cost_eur,
            view.costs.exit_cost_eur or 0.0,
            len(view.sales),
        ]

    everything = build_portfolio(session, settings)
    # MSFT 13 x 500 / 1.10 and the ETF 6 x 95; three Sales: 169.51 + 58.20 + 147.00.
    assert everything.totals.value_eur == pytest.approx(6479.09, abs=0.01)
    assert everything.realized.pl_eur == pytest.approx(374.71, abs=0.01)
    parts = [
        figures(build_portfolio(session, settings, envelope_id=entry.envelope.id))
        for entry in everything.envelope_bar
    ]
    assert len(parts) == 3
    assert [sum(column) for column in zip(*parts, strict=True)] == pytest.approx(
        figures(everything)
    )


@pytest.mark.parametrize(
    ("envelope_id", "quantity", "unrealized", "realized"),
    [
        (None, 13, 998.02, 169.51),  # the Consolidated position
        (DEFAULT, 8, 699.85, 169.51),
        (PEA, 5, 298.17, 0),
    ],
)
def test_an_asset_covers_the_selected_envelope_or_all_of_them(
    three_envelopes: None,
    session: Session,
    settings: Settings,
    envelope_id: int | None,
    quantity: float,
    unrealized: float,
    realized: float,
) -> None:
    level = build_portfolio(session, settings, envelope_id=envelope_id)
    view = build_portfolio(session, settings, envelope_id=envelope_id, asset_id=MSFT)
    assert view.selected_position.result.quantity == quantity
    assert view.totals.pl_eur == pytest.approx(unrealized, abs=0.01)
    assert view.realized.pl_eur == pytest.approx(realized, abs=0.01)
    assert view.total_performance.pl_eur == pytest.approx(unrealized + realized, abs=0.01)
    # The other Assets stay in the table, to switch to one of them.
    assert view.table == level.table and view.allocations == level.allocations


def test_what_cannot_be_selected_is_ignored(
    three_envelopes: None, session: Session, settings: Settings
) -> None:
    empty = Envelope(name="Vide", envelope_type="cto")
    session.add(empty)
    session.commit()
    for envelope_id in (empty.id, 99):
        assert (
            build_portfolio(session, settings, envelope_id=envelope_id).selection.envelope is None
        )
    # No ETF in the PEA; it is closed in "Ancien CTO".
    for envelope_id in (PEA, CLOSED):
        selection = build_portfolio(
            session, settings, envelope_id=envelope_id, asset_id=ETF
        ).selection
        assert (selection.envelope.id, selection.asset) == (envelope_id, None)


# ---- the page -----------------------------------------------------------------------


def page(client: TestClient, url: str = "/") -> str:
    return unescape(client.get(url).text)


def bar(html: str) -> list[tuple[str, str, str]]:
    """(pressed, name, value) of each entry of the Envelope bar."""
    entries = re.findall(
        r"<button.*?</button>", html.split('id="envelope-bar"')[1].split("</div>")[0], re.S
    )
    return [
        (
            re.search(r'aria-pressed="(.*?)"', entry)[1],
            *re.findall(r'"envelope-tab-(?:name|value)">(.*?)</span>', entry),
        )
        for entry in entries
    ]


def breadcrumb(html: str) -> list[str]:
    if 'class="breadcrumb"' not in html:
        return []
    trail = html.split('class="breadcrumb"')[1].split("</nav>")[0]
    return re.findall(r'class="crumb.*?>(.*?)</', trail, re.S)


def target(html: str, element_id: str) -> str:
    """The address that a button asks for."""
    return re.search(rf'<button[^>]*id="{element_id}"[^>]*hx-get="(.*?)"', html, re.S)[1]


def key_figures(html: str) -> str:
    return html.split('class="key-figures"')[1].split("</section>")[0]


def rows(html: str) -> list[str]:
    table = html.split('id="positions-table"')[1].split("</section>")[0]
    return table.split('<tbody class="position')[1:]


def test_the_bar_lists_every_envelope_with_transactions_and_its_value(
    three_envelopes: None, client: TestClient, session: Session
) -> None:
    session.add(Envelope(name="Vide", envelope_type="cto"))
    session.commit()
    html = page(client)
    assert bar(html) == [
        ("true", "Tous", f"6{NNBSP}479,09{NBSP}€"),
        ("false", "Compte par défaut", f"4{NNBSP}206,36{NBSP}€"),
        ("false", "PEA", f"2{NNBSP}272,73{NBSP}€"),
        ("false", "Ancien CTO", f"0,00{NBSP}€"),
    ]
    assert breadcrumb(html) == []
    # The bar keeps the whole values, whatever is selected.
    selected = page(client, target(html, f"envelope-{PEA}"))
    assert [entry[1:] for entry in bar(selected)] == [entry[1:] for entry in bar(html)]
    assert [entry[1] for entry in bar(selected) if entry[0] == "true"] == ["PEA"]


def test_an_envelope_filters_the_whole_page(three_envelopes: None, client: TestClient) -> None:
    html = page(client, f"/?envelope={PEA}")
    assert f"2{NNBSP}272,73{NBSP}€" in key_figures(html)
    assert f"1 position · 35,08{NBSP}% du portefeuille" in key_figures(html)
    assert "Plus-value réalisée" not in key_figures(html)
    assert "iShares" not in html
    assert 'id="sales-title"' not in html
    assert breadcrumb(html) == ["Tous", "PEA"]


def test_an_envelope_with_only_closed_positions_shows_its_sales(
    three_envelopes: None, client: TestClient
) -> None:
    html = page(client, f"/?envelope={CLOSED}")
    assert "Aucune position ouverte" in html
    assert f"+147,00{NBSP}€" in key_figures(html)
    sales = html.split('id="sales-title"')[1]
    assert sales.count("/edit") == 1 and "iShares" in sales
    assert 'id="allocation-title"' not in html


def test_a_row_selects_its_asset_and_expands(three_envelopes: None, client: TestClient) -> None:
    closed = page(client)
    assert all('aria-expanded="true"' not in row for row in rows(closed))

    html = page(client, target(closed, f"toggle-{MSFT}"))
    msft, etf = rows(html)
    assert 'aria-expanded="true"' in msft and 'aria-expanded="false"' in etf
    assert not re.search(r'<tr class="details-row"[^>]* hidden>', msft)
    assert re.search(r'<tr class="details-row"[^>]* hidden>', etf)
    assert breadcrumb(html) == ["Tous", "Microsoft Corporation"]
    assert "Quantité : 13" in key_figures(html)
    assert f"5{NNBSP}909,09{NBSP}€" in key_figures(html)
    # Only its own Sale is left.
    sales = html.split('id="sales-title"')[1].split("</section>")[0]
    assert "Microsoft" in sales and "iShares" not in sales

    # A second click goes back up; the other row switches to its Asset.
    assert target(html, f"toggle-{MSFT}") == "/"
    assert target(html, f"toggle-{ETF}") == f"/?asset={ETF}"


def test_the_breadcrumb_goes_back_one_or_more_levels(
    three_envelopes: None, client: TestClient
) -> None:
    html = page(client, f"/?envelope={DEFAULT}&asset={MSFT}&origin=standard")
    assert breadcrumb(html) == ["Tous", "Compte par défaut", "Microsoft Corporation"]
    assert "Quantité : 8" in key_figures(html)
    assert target(html, "crumb-all") == "/?origin=standard"
    assert target(html, "crumb-envelope") == f"/?envelope={DEFAULT}&origin=standard"
    assert target(html, f"envelope-{PEA}") == f"/?envelope={PEA}&origin=standard"


def test_the_origin_filter_combines_with_the_selection(
    three_envelopes: None, client: TestClient
) -> None:
    html = page(client, f"/?envelope={DEFAULT}&asset={MSFT}")
    filtered = target(html, "origin-filter-rsu")
    assert filtered == f"/?envelope={DEFAULT}&asset={MSFT}&origin=rsu"
    # The RSU is in the PEA: nothing here, and the key figures do not move.
    html = page(client, filtered)
    assert "Aucun achat d'origine RSU" in html
    assert "Quantité : 8" in key_figures(html)
    assert target(html, "origin-filter-all") == f"/?envelope={DEFAULT}&asset={MSFT}"

    (msft,) = rows(page(client, "/?origin=rsu"))
    assert f"2{NNBSP}272,73{NBSP}€" in msft


def test_the_selection_survives_a_redraw_and_nothing_else(
    three_envelopes: None, client: TestClient
) -> None:
    url = f"/?envelope={PEA}&asset={MSFT}"
    headers = {"HX-Current-URL": f"{BASE_URL}{url}"}
    refreshed = unescape(client.post("/refresh", headers=headers).text)
    assert breadcrumb(refreshed) == ["Tous", "PEA", "Microsoft Corporation"]
    # The page compares it with its own, to drop an answer to an older selection.
    assert f'data-url="{url}"' in refreshed

    # Its last Lot deleted, the PEA has no transaction left: back to everything.
    after = unescape(client.delete("/lots/2", headers=headers).text)
    assert 'data-url="/"' in after and breadcrumb(after) == []
    assert breadcrumb(page(client)) == []


def test_a_malformed_selection_is_ignored(three_envelopes: None, client: TestClient) -> None:
    for query in ("envelope=abc", "asset=²", "envelope=", f"envelope={'9' * 5000}"):
        response = client.get(f"/?{query}")
        assert response.status_code == 200, query
        assert breadcrumb(response.text) == []


def test_nothing_is_left_of_the_grouped_view(three_envelopes: None, client: TestClient) -> None:
    sources = {
        "page": page(client),
        "css": client.get("/static/css/app.css").text,
        "js": client.get("/static/js/app.js").text,
    }
    for name, text in sources.items():
        for trace in ("Par compte", "positionsView", "positions-view", "view-by-", "group-head"):
            assert trace not in text, (name, trace)
