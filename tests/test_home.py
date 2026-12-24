"""The home page: what shows at once, and what waits behind a row, a menu or a button."""

import re
from html import unescape

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.formatting import NBSP, NNBSP
from app.models import Envelope
from tests.conftest import ETF_SALE, EUR_ETF_LOT, MSFT_LOT_A, MSFT_LOT_B, add_lot, sell, shown


def home(client: TestClient, url: str = "/") -> str:
    return unescape(client.get(url).text)


def positions_table(html: str) -> str:
    """The positions table alone."""
    return html.split('id="positions-table"')[1].split("</section>")[0]


def position(html: str, name: str) -> str:
    """The whole <tbody> of one Asset in the positions table: its row, its menu and its details."""
    bodies = positions_table(html).split('<tbody class="position"')[1:]
    return next(body for body in bodies if f'data-name="{name.lower()}' in body)


def collapsed(body: str) -> str:
    """What a closed row shows, its menu left out."""
    row = body.split('<tr class="position-row">')[1].split('<tr class="details-row"')[0]
    return re.sub(r'<div class="menu".*?</div>', "", row, flags=re.S)


def details(body: str) -> str:
    return body.split('<tr class="details-row"')[1]


def menu(body: str) -> str:
    return re.search(r'<div class="menu".*?</div>', body, re.S)[0]


# ---- positions: the row -------------------------------------------------------------


def test_the_table_has_four_columns_and_a_menu(client: TestClient, demo_portfolio: None) -> None:
    head = positions_table(home(client)).split("</thead>")[0]
    headers = [shown(cell) for cell in re.findall(r"<th.*?</th>", head)]
    assert headers == ["Actif", "Valeur", "Gain YTD", "Plus-value latente", "Actions"]


def test_a_closed_row_shows_the_essentials_only(client: TestClient, demo_portfolio: None) -> None:
    row = collapsed(position(home(client), "Microsoft"))
    for figure in (
        "Microsoft Corporation",
        "Compte par défaut",
        f"6{NNBSP}818,18{NBSP}€",
        f"+1{NNBSP}172,98{NBSP}€",
        f"+20,78{NBSP}%",
    ):
        assert figure in row
    for moved in ("US5949181045", "MSFT", "USD", f"376,35{NBSP}€", f"500,00{NBSP}$"):
        assert moved not in row


def test_two_assets_with_the_same_name_are_told_apart_by_their_ticker(
    client: TestClient, demo_portfolio: None
) -> None:
    html = home(client)
    names = re.findall(r'<span class="asset-name">(.*?)</span>', positions_table(html))
    etf = "iShares Core MSCI World UCITS ETF USD (Acc)"
    assert {f"{etf} · IWDA.AS", f"{etf} · SWDA.L", "Microsoft Corporation"} < set(names)
    assert f'aria-label="Actions : {etf} · SWDA.L"' in html


# ---- positions: the expanded area ----------------------------------------------------


def test_every_row_expands_even_with_a_single_lot(client: TestClient, demo_portfolio: None) -> None:
    table = positions_table(home(client))
    rows = table.count('<tr class="position-row">')
    assert rows == 4
    assert table.count('class="chevron"') == table.count('class="lots"') == rows
    # Collapsed by default, with `hidden`: HTMX would undo x-show after a refresh.
    openings = re.findall(r'<tr class="details-row".*?>', table)
    assert len(openings) == rows
    assert all(tag.endswith(" hidden>") and "x-show" not in tag for tag in openings)
    # Each button names the area it controls.
    for controlled in re.findall(r'aria-controls="(details-.*?)"', table):
        assert f'id="{controlled}"' in table


def test_the_expanded_area_holds_what_left_the_row(
    client: TestClient, demo_portfolio: None
) -> None:
    html = home(client)
    area = details(position(html, "Microsoft"))
    facts = dict(re.findall(r"<dt.*?>(.*?)</dt>\s*<dd.*?>(.*?)</dd>", area, re.S))
    assert facts["Quantité"].strip() == "15"
    assert f"376,35{NBSP}€" in facts["PRU"]
    assert f"500,00{NBSP}$" in facts["Dernier cours"] and "<time" in facts["Dernier cours"]
    assert f"0,00{NBSP}€" in facts["Coût annuel"]
    assert "Courtage à la vente" in facts["Coût de sortie"]
    assert (facts["ISIN"], facts["Ticker"], facts["Devise"]) == ("US5949181045", "MSFT", "USD")
    # The FX split, always there: both parts, in € and in %.
    for part in ("Perf. devise locale", "Effet de change"):
        assert "€" in facts[part] and "%" in facts[part]
    assert "15/03/2024" in area and "02/06/2025" in area

    fund = details(position(html, "Fonds de pension"))
    assert "Effet de change" not in fund and "Ticker" not in fund  # EUR, unlisted
    assert "manuel" in fund


def test_the_discount_gain_is_given_in_the_asset_currency_too(
    client: TestClient, session: Session, settings: Settings
) -> None:
    add_lot(
        session,
        settings,
        {**MSFT_LOT_A, "origin": "espp", "unit_price": "360", "market_price": "400"},
    )
    facts = details(position(home(client), "Microsoft")).split('class="lots"')[0]
    # 10 x (400 - 360) = 400 USD, at 1.09 USD per EUR.
    assert f"+366,97{NBSP}€" in facts and f"+400,00{NBSP}$" in facts


# ---- positions: the "⋯" menu -----------------------------------------------------------


def test_the_menu_of_a_single_lot_edits_and_deletes_it(
    client: TestClient, demo_portfolio: None
) -> None:
    html = home(client)
    actions = menu(position(html, "Fonds de pension"))
    for action in (
        "/lots/new?asset_id=4",
        "/sales/new?asset_id=4",
        'href="/lots/5/edit"',
        'hx-delete="/lots/5"',
        "Modifier le prix actuel",
    ):
        assert action in actions
    several_lots = menu(position(html, "Microsoft"))
    assert "/lots/new?asset_id=1" in several_lots
    for absent in ("/edit", "hx-delete", "Modifier le prix actuel"):
        assert absent not in several_lots


# ---- "Filtrer" and the removed controls ------------------------------------------------


def filter_control(html: str) -> tuple[str, str]:
    """The "Filtrer" button, without its markup, and the menu it opens."""
    button, rest = html.split('id="filter-button"')[1].split("</button>", 1)
    label = re.sub(r"<.*?>", "", button.split(">", 1)[1], flags=re.S)
    return " ".join(label.split()), rest.split("</div>")[0]


def test_the_origin_filter_waits_in_a_menu_and_shows_when_active(
    client: TestClient, session: Session, settings: Settings
) -> None:
    add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, {**MSFT_LOT_B, "origin": "rsu"})

    label, choices = filter_control(home(client))
    assert label == "Filtrer"
    assert re.findall(r">([^<>]+)</button>", choices) == [
        "Toutes",
        "Standard",
        "ESPP",
        "RSU",
        "DRIP",
    ]

    filtered = home(client, "/?origin=rsu")
    label, choices = filter_control(filtered)
    assert label == "Filtrer : RSU"
    assert 'id="origin-filter-rsu" aria-pressed="true"' in choices
    # A row reduced to one origin names it, and has no costs of its own.
    area = details(position(filtered, "Microsoft")).split('class="filtered-total"')[0]
    assert "<dt>Origine</dt><dd>RSU</dd>" in area
    assert area.count("non calculé par origine") == 2


def test_nothing_is_left_of_the_two_toggles(
    client: TestClient, session: Session, settings: Settings, demo_portfolio: None
) -> None:
    sell(session, 1, {**ETF_SALE, "trade_date": "01/09/2025", "fx_rate": "1,1"})
    sources = {
        "page": home(client),
        "css": client.get("/static/css/app.css").text,
        "js": client.get("/static/js/app.js").text,
    }
    for name, text in sources.items():
        for trace in ("pl-mode", "plMode", "when-eur", "when-pct", "fx-effect", "fxEffect"):
            assert trace not in text, (name, trace)
        assert "when-fx" not in text and 'role="switch"' not in text, name


# ---- key figures and order of the page ----------------------------------------------


def test_three_key_figures_and_the_rest_on_demand(
    client: TestClient, session: Session, settings: Settings, demo_portfolio: None
) -> None:
    def labels(html: str) -> list[str]:
        return [shown(label) for label in re.findall(r'kpi-label">(.*?)</h2>', html)]

    first, more = home(client).split('id="more-figures"')
    assert labels(first) == ["Valeur totale", "Gain YTD", "Gain total"]
    assert labels(more) == [
        "Investi",
        "Plus-value latente",
        "Effet de change total",
        "Coûts estimés",
    ]
    assert more.split(">")[0].endswith(" hidden")
    assert 'aria-controls="more-figures"' in first

    sell(session, 1, {**ETF_SALE, "trade_date": "01/09/2025", "fx_rate": "1,1"})
    first, more = home(client).split('id="more-figures"')
    assert labels(first) == ["Valeur totale", "Gain YTD", "Gain total"]
    assert labels(more) == [
        "Investi",
        "Plus-value latente",
        "Plus-value réalisée",
        "Performance totale",
        "Effet de change total",
        "Coûts estimés",
    ]


def test_the_total_gain_adds_what_was_realized_and_has_no_percentage(
    client: TestClient, session: Session, settings: Settings, etf_lot: int
) -> None:
    def total_gain() -> str:
        return home(client).split("Gain total</h2>")[1].split("</article>")[0]

    # No quote yet: valued at the purchase price, so only the 2 € of fees are lost.
    assert f"−2,00{NBSP}€" in total_gain()
    # 4 sold at 95 - 1 € fee: 379.00 for a cost of 320.80, +58.20. Left: 480 - 481.20.
    sell(session, etf_lot, ETF_SALE)
    assert f"+57,00{NBSP}€" in total_gain()
    assert "%" not in total_gain()


def test_the_order_of_the_page_and_its_single_mention_of_dividends(
    client: TestClient, session: Session, settings: Settings, etf_lot: int, pea: Envelope
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    sell(session, etf_lot, ETF_SALE)
    html = home(client)
    places = [
        html.index(landmark)
        for landmark in ("Gain total", 'id="positions-title"', 'id="sales-title"')
    ] + [html.index('id="allocation-title"')]
    assert places == sorted(places)
    assert html.count("hors dividendes") == 1
    assert "hors dividendes" in html.split("Gain total</h2>")[1].split("</article>")[0]
    # The donut no longer repeats the total.
    assert html.count("Valeur totale") == 1
