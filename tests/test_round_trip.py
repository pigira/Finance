"""The three exports rebuild everything in an empty database: Envelopes, then purchases and
Sales, then Income."""

import csv
import re
from datetime import timedelta
from html import unescape
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import seed_dividends
from app.config import Settings
from app.main import create_app
from app.models import Envelope, Income
from app.providers.demo import FIXTURES_DIR
from app.services import backfill, pricing
from app.timeutil import local_today, utc_now
from tests.conftest import (
    BASE_URL,
    ETF_SALE,
    EUR_ETF_LOT,
    GBX_ETF_LOT,
    MANUAL_FUND_LOT,
    MSFT_LOT_A,
    MSFT_LOT_B,
    MSFT_SALE,
    Importer,
    add_lot,
    sell,
)

EXPORTS = ("envelopes", "transactions", "income")
NOT_KEPT = ("transaction_id", "envelope_id", "created_at")
INCOME_COLUMNS = (
    "date_paiement;compte;type;titre;isin;devise;brut;retenue;net;parts_reinvesties;"
    "valeur_liquidative;source\n"
)
INCOME = f"""{INCOME_COLUMNS}\
2024-06-13;CTO Démo;dividende;Microsoft;US5949181045;USD;10.00;1.50;8.50;;;test
2024-12-16;PEA;dividende_reinvesti;ETF Monde;IE00B4L5Y983;EUR;18.00;0;18.00;0.2;90;test
2025-03-14;PEA;dividende_reinvesti;ETF Monde;IE00B4L5Y983;EUR;9.50;0;9.50;0.1;95;test
2024-07-01;CTO Démo;interet;Interest;;EUR;3.00;0;3.00;;;test
2024-08-01;CTO Démo;indemnite;Interest;;EUR;-2.00;0;-2.00;;;test
"""


def import_income(client: TestClient, text: str) -> int:
    page = client.post("/income/preview", data={"content": text, "file_name": "x.csv"}).text
    signature = re.search(r'name="signature" value="(\w+)"', page)[1]
    data = {"content": text, "file_name": "x.csv", "signature": signature}
    answer = client.post("/income/import", data=data, follow_redirects=False)
    assert answer.status_code == 303, answer.text
    return int(answer.headers["location"].partition("?imported=")[2])


def exports(client: TestClient) -> dict[str, str]:
    return {name: client.get(f"/export/{name}.csv").text for name in EXPORTS}


def data_of(text: str) -> list[dict[str, str]]:
    """Without the ids and the creation dates."""
    delimiter = ";" if ";" in text.split("\n")[0] else ","
    rows = csv.DictReader(text.splitlines(), delimiter=delimiter)
    return [{k: v for k, v in row.items() if k not in NOT_KEPT} for row in rows]


def figures(client: TestClient, url: str) -> str:
    """Every text of the page, but for the time of the last refresh and the ids."""
    page = client.get(url).text
    page = re.sub(r"<script.*?</script>|<header class=\"topbar.*?</header>", "", page, flags=re.S)
    texts = unescape(re.sub(r"<[^>]*>", " ", page))
    return re.sub(r"Dernière mise à jour.*?\d\d:\d\d", "", " ".join(texts.split()))


def restore(files: dict[str, str], client: TestClient) -> None:
    for name in ("envelopes", "transactions"):
        importer = Importer(client, name)
        page = importer.preview(files[name])
        assert importer.refused(page) == {}
        # An untouched "Compte par défaut" is already there.
        already = importer.counts(page)["Déjà présentes"]
        assert importer.run(files[name]) == len(data_of(files[name])) - already
        assert importer.run(files[name]) == 0  # twice adds nothing
    assert import_income(client, files["income"]) == len(data_of(files["income"]))


def fetch_past_prices(app: FastAPI) -> None:
    """They are a cache, filled when the dashboard is opened."""
    state = app.state
    backfill.run(state.session_factory, state.price_provider, state.fx_provider, state.settings)


@pytest.fixture
def empty(tmp_path: Path, settings: Settings) -> FastAPI:
    url = f"sqlite:///{tmp_path}/empty.db"
    return create_app(settings.model_copy(update={"database_url": url}))


@pytest.fixture
def everything(
    app: FastAPI, client: TestClient, session: Session, settings: Settings, pea: Envelope
) -> None:
    """Every kind of data the exports hold."""
    default = {"name": "CTO Démo", "envelope_type": "cto", "broker": "Courtier, Démo"}
    client.post("/settings/envelopes/1", data={**default, "exit_tax_rate_before_pct": "31,4"})
    in_pea = {"envelope_id": str(pea.id)}
    espp = {"origin": "espp", "market_price": "444,44", "espp_discount_pct": "10"}
    add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, {**MSFT_LOT_B, **espp})
    add_lot(session, settings, {**MSFT_LOT_A, "origin": "rsu", "trade_date": "15/04/2024"})
    etf = add_lot(session, settings, {**EUR_ETF_LOT, **in_pea, "ongoing_charges_pct": "0,2"})
    add_lot(session, settings, {**EUR_ETF_LOT, **in_pea})  # the same order twice
    # Typed by hand before its dividend was imported: attached, not created.
    drip = {"trade_date": "17/12/2024", "quantity": "0,2", "unit_price": "90", "origin": "drip"}
    add_lot(session, settings, {**EUR_ETF_LOT, **in_pea, **drip, "fees": ""})
    add_lot(session, settings, GBX_ETF_LOT)
    add_lot(session, settings, MANUAL_FUND_LOT)
    sell(session, etf, ETF_SALE)
    sell(session, 1, MSFT_SALE)
    assert import_income(client, INCOME) == 5
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)
    fund = next(row for row in (4, 3, 2, 1) if "Fonds" in client.get(f"/assets/{row}").text)
    assert client.post(f"/assets/{fund}/price", data={"price": "14,10"}).status_code == 200
    # Typed earlier: the gains of the periods depend on them.
    today = local_today(settings.display_timezone)
    for days, price in ((40, 13.0), (400, 12.0)):
        day = today - timedelta(days=days)
        pricing.store_price(session, fund, day, price, "manual", utc_now())
    session.commit()


def test_everything_is_the_same_after_the_round_trip(
    client: TestClient, everything: None, empty: FastAPI
) -> None:
    files = exports(client)
    with TestClient(empty, base_url=BASE_URL) as other:
        restore(files, other)
        again = exports(other)
        for name in EXPORTS:
            assert data_of(again[name]) == data_of(files[name]), name
        for url in ("/", "/?origin=drip", "/?origin=espp", "/dividendes"):
            assert figures(other, url) == figures(client, url), url
        assert "14,10" in figures(other, "/")

    def links(app: FastAPI) -> list[tuple]:
        with app.state.session_factory() as session:
            rows = session.scalars(select(Income).order_by(Income.pay_date))
            return [(r.pay_date, r.lot and (r.lot.trade_date, r.lot.quantity)) for r in rows]

    assert links(empty) == links(client.app)
    assert sum(lot is not None for _, lot in links(empty)) == 2


def test_the_dividends_demo_round_trips(dividends_demo: Settings, tmp_path: Path) -> None:
    income = (FIXTURES_DIR / "dividendes_demo.csv").read_text(encoding="utf-8")
    app = create_app(dividends_demo)
    with TestClient(app, base_url=BASE_URL) as client:
        import_income(client, income)
        fetch_past_prices(app)
        files, dashboard = exports(client), figures(client, "/")
    empty = create_app(seed_dividends.demo_settings(tmp_path / "empty.db"))
    with TestClient(empty, base_url=BASE_URL) as other:
        restore(files, other)
        assert {k: data_of(v) for k, v in exports(other).items()} == {
            k: data_of(v) for k, v in files.items()
        }
        fetch_past_prices(empty)
        assert figures(other, "/") == dashboard
