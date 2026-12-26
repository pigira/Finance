"""Importing purchases and Sales from a CSV file: preview, duplicates, refusals, FX rates."""

import re
import time
from datetime import date
from html import unescape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Asset, Envelope, FxRate, Income, PriceHistory, Transaction
from app.providers.base import FxProvider, ProviderError
from tests.conftest import (
    ETF_SALE,
    EUR_ETF_LOT,
    MSFT_LOT_A,
    OVERSOLD,
    Importer,
    add_lot,
    sell,
)

COLUMNS = [
    *("transaction_id", "isin", "name", "asset_type", "ticker", "exchange", "currency", "type"),
    *("trade_date", "quantity", "unit_price", "fees", "fx_rate", "envelope", "origin"),
    *("market_price", "espp_discount_pct", "manual_price", "typed_prices"),
]
HEADER = ",".join(COLUMNS) + "\n"
ETF = {
    "isin": EUR_ETF_LOT["isin"],
    "name": "ETF Monde Démo",
    "asset_type": "etf",
    "ticker": "IWDA.AS",
    "exchange": "AMS",
    "currency": "EUR",
    "type": "buy",
    "trade_date": "2024-01-10",
    "quantity": "10",
    "unit_price": "80",
    "fees": "2",
    "envelope": "Compte par défaut",
}
USD = {"currency": "USD", "ticker": "MSFT", "exchange": "NMS", "isin": MSFT_LOT_A["isin"]}


def row(**changes: str) -> str:
    values = {**dict.fromkeys(COLUMNS, ""), **ETF, **changes}
    return ",".join(values[name] for name in COLUMNS) + "\n"


BUY = row()
SELL = row(type="sell", trade_date="2024-03-01", quantity="4", unit_price="95", fees="1")


@pytest.fixture
def importer(client: TestClient) -> Importer:
    return Importer(client, "transactions")


def stored(session: Session) -> list[tuple[str, date, float]]:
    session.expire_all()
    rows = session.scalars(select(Transaction).order_by(Transaction.id))
    return [(row.type, row.trade_date, row.quantity) for row in rows]


def test_a_purchase_and_its_sale_are_imported(importer: Importer, session: Session) -> None:
    page = importer.preview(HEADER + BUY + SELL)
    assert importer.counts(page) == {
        "Nouvelles lignes": 2,
        "Doublons dans le fichier": 0,
        "Bloquées": 0,
        "Refusées": 0,
        "Déjà présentes": 0,
    }
    assert stored(session) == []

    assert importer.run(HEADER + BUY + SELL) == 2
    assert stored(session) == [
        ("buy", date(2024, 1, 10), 10.0),
        ("sell", date(2024, 3, 1), 4.0),
    ]
    (asset,) = session.scalars(select(Asset))
    assert (asset.name, asset.ticker, asset.exchange) == ("ETF Monde Démo", "IWDA.AS", "AMS")
    assert (asset.manual_price, asset.price_scale) == (False, 1.0)


def test_the_preview_writes_nothing(importer: Importer, session: Session) -> None:
    importer.preview(HEADER + row(**USD))
    for table in (Transaction, Asset, FxRate, PriceHistory):
        assert session.scalar(select(func.count()).select_from(table)) == 0


def test_a_new_asset_gets_its_price_at_once(importer: Importer, session: Session) -> None:
    importer.run(HEADER + BUY)
    assert session.scalar(select(func.count()).select_from(PriceHistory)) == 1


def test_a_file_saved_by_a_french_excel(importer: Importer, session: Session) -> None:
    text = (HEADER + row(trade_date="10/01/2024", unit_price="80.25")).replace(",", ";")
    assert importer.run(text.replace("80.25", "80,25")) == 1
    (lot,) = session.scalars(select(Transaction))
    assert (lot.trade_date, lot.unit_price) == (date(2024, 1, 10), 80.25)


# ---- known Assets ----------------------------------------------------------------


def test_a_known_asset_keeps_its_properties(
    importer: Importer, session: Session, etf_lot: int
) -> None:
    importer.run(HEADER + row(name="Autre nom", ticker="AUTRE"))
    (asset,) = session.scalars(select(Asset))
    session.refresh(asset)
    assert (asset.name, asset.ticker) == (EUR_ETF_LOT["name"], "IWDA.AS")
    assert len(stored(session)) == 2


def test_the_same_listing_has_one_currency(
    importer: Importer, session: Session, etf_lot: int
) -> None:
    page = importer.preview(HEADER + row(currency="USD") + row(exchange="PAR") +
                            row(exchange="PAR", currency="USD"))  # fmt: skip
    refused = importer.refused(page)
    assert refused.keys() == {2, 4}
    assert "existe déjà sur AMS en EUR" in refused[2]
    assert "existe déjà sur PAR en EUR" in refused[4]
    assert "Cet ISIN est déjà connu sur une autre place" in page  # line 3 makes another Asset


def test_a_ticker_missing_on_one_row_is_taken_from_another(
    importer: Importer, session: Session
) -> None:
    importer.run(HEADER + row(ticker="") + row(quantity="3"))
    (asset,) = session.scalars(select(Asset))
    assert (asset.ticker, asset.manual_price) == ("IWDA.AS", False)


def test_a_refused_sale_does_not_choose_the_currency(importer: Importer) -> None:
    page = importer.preview(HEADER + row(type="sell", currency="USD") + BUY)
    assert importer.refused(page).keys() == {2}


def test_a_refused_purchase_does_not_choose_the_currency(
    importer: Importer, session: Session
) -> None:
    session.scalar(select(Envelope)).opening_date = date(2024, 1, 1)
    session.commit()
    too_early = row(currency="USD", fx_rate="1.1", trade_date="2023-06-01")
    refused = importer.refused(importer.preview(HEADER + too_early + BUY))
    assert refused == {2: "Date antérieure à l'ouverture du compte"}


# ---- duplicates -------------------------------------------------------------------


def test_the_same_file_twice_adds_nothing(importer: Importer, session: Session) -> None:
    assert importer.run(HEADER + BUY + SELL) == 2
    assert importer.counts(importer.preview(HEADER + BUY + SELL))["Déjà présentes"] == 2
    assert importer.run(HEADER + BUY + SELL) == 0
    assert len(stored(session)) == 2


def test_a_row_already_there_can_be_accepted(importer: Importer, session: Session) -> None:
    importer.run(HEADER + BUY)
    assert importer.run(HEADER + BUY, **{"accept:2": "1"}) == 1
    assert len(stored(session)) == 2
    # Both copies are counted from now on.
    page = importer.preview(HEADER + BUY + BUY)
    assert importer.counts(page)["Déjà présentes"] == 2


def test_the_same_confirmation_sent_again_adds_nothing(
    importer: Importer, session: Session, client: TestClient
) -> None:
    importer.run(HEADER + BUY)
    page = importer.preview(HEADER + BUY, **{"accept:2": "1"})
    signature = page.split('name="signature" value="')[1].split('"')[0]
    data = {"content": HEADER + BUY, "signature": signature, "accept:2": "1"}
    answers = [
        client.post("/import/transactions", data=data, follow_redirects=False) for _ in range(2)
    ]
    assert [answer.status_code for answer in answers] == [303, 422]
    assert len(stored(session)) == 2


def test_a_copy_in_the_file_is_imported_only_if_accepted(
    importer: Importer, session: Session
) -> None:
    text = HEADER + BUY + BUY
    counts = importer.counts(importer.preview(text))
    assert (counts["Nouvelles lignes"], counts["Doublons dans le fichier"]) == (1, 1)
    assert importer.run(text, **{"accept:3": "1"}) == 2
    assert importer.run(text) == 0
    assert len(stored(session)) == 2


def test_copies_with_their_own_ids_are_two_orders(importer: Importer, session: Session) -> None:
    """As an export has them: two identical orders of the same day are both restored."""
    text = HEADER + row(transaction_id="7") + row(transaction_id="8")
    assert importer.run(text) == 2
    assert importer.run(text) == 0
    assert (
        importer.counts(importer.preview(HEADER + row(transaction_id="7") * 2))["Déjà présentes"]
        == 2
    )


# ---- blocked rows -----------------------------------------------------------------


def test_an_unknown_envelope_blocks_its_rows(
    importer: Importer, session: Session, client: TestClient
) -> None:
    text = HEADER + row(envelope="PEA Démo") + BUY
    page = importer.preview(text)
    assert importer.counts(page)["Bloquées"] == 1
    assert importer.refused(page) == {2: "Compte inconnu : « PEA Démo »"}
    assert 'href="/settings/envelopes/new"' in page and 'href="/import/envelopes"' in page

    client.post("/settings/envelopes", data={"name": "PEA Démo", "envelope_type": "pea"})
    assert importer.run(text) == 2


# ---- Sales above the Open quantity ------------------------------------------------


def test_a_sale_is_judged_with_the_whole_file(importer: Importer) -> None:
    """Whatever the order of the rows, and purchases before Sales on the same day."""
    same_day = row(type="sell", quantity="10")
    assert importer.refused(importer.preview(HEADER + same_day + BUY)) == {}
    too_early = row(type="sell", trade_date="2024-01-09")
    page = importer.preview(HEADER + too_early + BUY + SELL)
    assert importer.refused(page) == {2: OVERSOLD}


def test_a_sale_is_judged_with_what_is_stored(
    importer: Importer, session: Session, etf_lot: int
) -> None:
    sell(session, etf_lot, ETF_SALE)  # 4 of 10, on 10/01/2024
    text = HEADER + row(type="sell", trade_date="2024-03-01", quantity="6")
    assert importer.refused(importer.preview(text)) == {}
    text = HEADER + row(type="sell", trade_date="2024-03-01", quantity="6.5")
    assert importer.refused(importer.preview(text)) == {2: OVERSOLD}
    # An earlier Sale is refused for the sake of the one already there.
    text = HEADER + row(type="sell", trade_date="2023-12-01", quantity="7")
    assert "la vente du 10/01/2024 dépasserait" in importer.refused(importer.preview(text))[2]


def test_only_the_sales_in_excess_are_refused(importer: Importer) -> None:
    sales = [row(type="sell", trade_date=f"2024-0{month}-01", quantity="6") for month in (4, 2, 3)]
    page = importer.preview(HEADER + BUY + "".join(sales))
    assert importer.refused(page) == {3: OVERSOLD, 5: OVERSOLD}  # the one of February goes first


def test_a_sale_in_excess_does_not_slow_down_a_large_file(importer: Importer) -> None:
    """It took 17 s when the whole Position was replayed for each Sale."""
    days = range(1500)
    buys = [row(quantity="1", unit_price=f"{day + 1}") for day in days]
    sale = {"type": "sell", "trade_date": "2024-03-01", "quantity": "1"}
    sales = [row(**sale, unit_price=f"{day + 1}") for day in days]
    started = time.perf_counter()
    page = importer.preview(HEADER + "".join(buys + sales) + row(**sale, unit_price="9999"))
    assert time.perf_counter() - started < 6
    assert importer.refused(page) == {3002: OVERSOLD}


def test_a_sale_needs_its_purchase_in_the_same_envelope(
    importer: Importer, client: TestClient
) -> None:
    client.post("/settings/envelopes", data={"name": "PEA Démo", "envelope_type": "pea"})
    text = HEADER + BUY + row(type="sell", quantity="1", envelope="PEA Démo")
    assert importer.refused(importer.preview(text)) == {3: OVERSOLD}


def test_a_sale_that_depends_on_an_accepted_copy_is_shown_again(importer: Importer) -> None:
    text = HEADER + BUY + BUY + row(type="sell", trade_date="2024-03-01", quantity="15")
    assert importer.refused(importer.preview(text)) == {4: OVERSOLD}
    assert importer.run(text, **{"accept:3": "1"}) == 3


def test_an_accepted_copy_in_excess_is_shown_once_and_keeps_its_tick(
    importer: Importer, session: Session
) -> None:
    """As a browser does: each confirmation sends what the page before it holds."""
    sale = row(type="sell", trade_date="2024-03-01", quantity="8")
    importer.run(HEADER + BUY + sale)
    text = HEADER + BUY + sale + row(**USD)

    def send(page: str, **ticked: str):
        signature = re.search(r'name="signature" value="(\w+)"', page)[1]
        data = {"content": text, "signature": signature, **ticked}
        return importer.client.post(importer.url, data=data, follow_redirects=False)

    answer = send(importer.preview(text), **{"accept:3": "1"})
    assert answer.status_code == 422
    page = unescape(answer.text)
    assert OVERSOLD in importer.refused(page)[3]
    ticked = re.findall(r'<input type="checkbox" name="(accept:\d+)" value="1" checked>', page)
    assert ticked == ["accept:3"]

    assert send(page, **dict.fromkeys(ticked, "1")).status_code == 303
    assert [kind for kind, _, _ in stored(session)] == ["buy", "sell", "buy"]


def test_a_refused_copy_can_be_unticked(importer: Importer) -> None:
    sale = row(type="sell", trade_date="2024-03-01", quantity="8")
    importer.run(HEADER + BUY + sale)
    page = importer.preview(HEADER + sale, **{"accept:2": "1"})
    assert importer.counts(page)["Refusées"] == 1
    assert "Mettre à jour l'aperçu" in page
    # A row refused for itself has nothing to tick.
    assert "accept:" not in importer.preview(HEADER + row(type="sell", quantity="11"))


def test_an_import_confirmed_on_another_preview_is_shown_again(
    importer: Importer, session: Session, client: TestClient
) -> None:
    data = {"content": HEADER + BUY, "signature": "other"}
    answer = client.post("/import/transactions", data=data)
    assert answer.status_code == 422
    assert "L'aperçu a changé" in unescape(answer.text)
    assert stored(session) == []


# ---- refused rows -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"isin": "IE00B4L5Y984"}, "isin : ISIN invalide"),
        ({"name": ""}, "name : Nom requis"),
        ({"asset_type": "bond"}, "asset_type : Valeur invalide ou manquante"),
        ({"currency": "EURO"}, "currency : Devise invalide"),
        ({"type": "gift"}, "Type inconnu : « gift »"),
        ({"trade_date": ""}, "trade_date : Valeur invalide ou manquante"),
        ({"trade_date": "10/01/2024"}, "Date illisible"),
        ({"trade_date": "2999-01-01"}, "La date d'achat ne peut pas être dans le futur"),
        (
            {"trade_date": "2999-01-01", "type": "sell"},
            "La date de vente ne peut pas être dans le futur",
        ),
        ({"quantity": "0"}, "quantity : Doit être supérieur à 0"),
        ({"quantity": "ten"}, "Nombre invalide dans « quantity »"),
        ({"unit_price": ""}, "unit_price : Valeur invalide ou manquante"),
        ({"fees": "-1"}, "fees : Ne peut pas être négatif"),
        ({**USD, "fx_rate": "0"}, "fx_rate : Taux de change EUR/USD requis"),
        ({"origin": "espp"}, "market_price : Cours requis pour un achat ESPP"),
        ({"espp_discount_pct": "100"}, "espp_discount_pct : Entre 0 et 100 % (exclu)"),
        ({"manual_price": "maybe"}, "Valeur invalide dans « manual_price »"),
        ({"typed_prices": "2024-01-10=12 13"}, "Valeur invalide dans « typed_prices »"),
        ({"typed_prices": "2999-01-01=12"}, "Valeur invalide dans « typed_prices »"),
        ({"typed_prices": "2024-01-10=0"}, "Valeur invalide dans « typed_prices »"),
        ({"envelope": ""}, "Compte manquant"),
    ],
)
def test_a_refused_row_says_why_with_its_line(
    importer: Importer, changes: dict[str, str], reason: str
) -> None:
    refused = importer.refused(importer.preview(HEADER + BUY + row(**changes)))
    assert refused.keys() == {3}
    assert reason in refused[3]


def test_a_purchase_before_the_opening_of_the_envelope(
    importer: Importer, session: Session
) -> None:
    session.scalar(select(Envelope)).opening_date = date(2024, 1, 11)
    session.commit()
    refused = importer.refused(importer.preview(HEADER + BUY))
    assert refused == {2: "Date antérieure à l'ouverture du compte"}


# ---- FX rates ----------------------------------------------------------------------


def test_a_missing_rate_is_fetched_at_the_trade_date(importer: Importer, session: Session) -> None:
    text = HEADER + row(**USD) + row(**USD, fx_rate="1.09", quantity="3")
    assert "Taux EUR/USD cherché à cette date" in importer.preview(text)
    assert importer.run(text) == 2
    fetched, typed = session.scalars(select(Transaction).order_by(Transaction.id))
    rate = session.get(FxRate, ("USD", date(2024, 1, 10)))
    assert (fetched.fx_rate, fetched.fx_source) == (rate.rate, rate.source)
    assert (typed.fx_rate, typed.fx_source) == (1.09, "manual")


def test_nothing_is_saved_when_a_rate_is_missing(
    app: FastAPI, importer: Importer, session: Session
) -> None:
    class Unreachable(FxProvider):
        name = "ecb"

        def get_rate(self, currency, on_date):
            raise ProviderError("unreachable")

        def get_rates(self, currency, start, end):
            raise ProviderError("unreachable")

    app.state.fx_provider = Unreachable()
    answer = importer.confirm(HEADER + BUY + row(**USD))
    assert answer.status_code == 422
    assert "EUR/USD introuvable au 10/01/2024 : rien n'a été importé" in unescape(answer.text)
    assert stored(session) == []
    assert session.scalar(select(func.count()).select_from(Asset)) == 0


# ---- prices in pence, prices typed by hand ------------------------------------------


def test_pence_and_manual_prices(importer: Importer, session: Session) -> None:
    fund = {"isin": "ZZ000PECULE5", "ticker": "", "exchange": "", "asset_type": "fund"}
    text = HEADER + row(currency="GBX", exchange="LSE", fx_rate="0.84") + row(**fund)
    assert importer.run(text) == 2
    pence, fund_asset = session.scalars(select(Asset).order_by(Asset.id))
    assert (pence.currency, pence.price_scale, pence.manual_price) == ("GBP", 0.01, False)
    # Without a ticker nothing can be asked for: the price is typed by hand.
    assert (fund_asset.ticker, fund_asset.manual_price) == (None, True)


def typed_prices(session: Session) -> dict[date, float]:
    session.expire_all()
    rows = session.scalars(select(PriceHistory).where(PriceHistory.source == "manual"))
    return {row.price_date: row.price for row in rows}


FUND = {"isin": "ZZ000PECULE5", "ticker": "", "exchange": "", "asset_type": "fund"}


def test_the_typed_prices_are_kept_when_their_row_is_left_out(
    importer: Importer, session: Session
) -> None:
    """The export writes them on one row of the Asset, whose Envelope may be missing."""
    blocked = row(**FUND, envelope="PEA Démo", typed_prices="2024-06-01=13.0 2024-11-16=14.1")
    assert importer.run(HEADER + blocked + row(**FUND, trade_date="2024-02-01")) == 1
    assert typed_prices(session) == {date(2024, 6, 1): 13.0, date(2024, 11, 16): 14.1}


def test_a_known_asset_only_gains_the_typed_prices_it_lacks(
    importer: Importer, session: Session
) -> None:
    importer.run(HEADER + row(**FUND, typed_prices="2024-06-01=13.0"))
    again = row(**FUND, trade_date="2024-02-01", typed_prices="2024-06-01=99 2024-11-16=14.1")
    assert importer.run(HEADER + again) == 1
    assert typed_prices(session) == {date(2024, 6, 1): 13.0, date(2024, 11, 16): 14.1}


def test_an_older_export_is_read(importer: Importer, session: Session, client: TestClient) -> None:
    """Without the columns added later."""
    text = "\n".join(
        [
            "transaction_id,isin,name,asset_type,ticker,exchange,currency,type,trade_date,quantity,"
            "unit_price,fees,fx_rate,fx_source,envelope,created_at",
            "1,US5949181045,Microsoft,stock,MSFT,NMS,USD,buy,2024-03-15,1e-05,400.0,1.0,1.09,ecb,"
            "Compte par défaut,2024-03-15T12:00:00",
        ]
    )
    assert importer.run(text) == 1
    (lot,) = session.scalars(select(Transaction))
    assert (lot.quantity, lot.fx_source, lot.origin) == (0.00001, "ecb", "standard")


def test_income_waiting_for_its_purchase_is_attached(
    importer: Importer, session: Session, client: TestClient
) -> None:
    income = (
        "date_paiement;compte;type;titre;isin;devise;brut;retenue;net;parts_reinvesties;"
        "valeur_liquidative;source\n"
        f"2024-06-13;Compte par défaut;dividende;ETF;{ETF['isin']};EUR;5;0;5;;;\n"
    )
    page = client.post("/income/preview", data={"content": income}).text
    signature = page.split('name="signature" value="')[1].split('"')[0]
    client.post("/income/import", data={"content": income, "signature": signature})
    assert session.scalar(select(Income)).asset_id is None

    importer.run(HEADER + BUY)
    session.expire_all()
    assert session.scalar(select(Income)).asset.isin == ETF["isin"]


# ---- the template -------------------------------------------------------------------


def test_the_template_is_not_imported_until_filled_in(importer: Importer, session: Session) -> None:
    text = importer.template()
    page = importer.preview(text)
    assert set(importer.refused(page).values()) == {"Ligne d'exemple du modèle"}
    assert importer.run(text) == 0
    assert (
        importer.run(text.replace(importer.example, "Compte par défaut"))
        == len(text.splitlines()) - 1
    )


def test_private_mode_hides_the_quantities(importer: Importer, client: TestClient) -> None:
    client.cookies.set("pecule_private", "1")
    page = importer.preview(HEADER + row(quantity="12345"))
    table = page.split('<table class="positions')[1].split("</table>")[0]
    assert "•••" in table and "345" not in table


def test_a_lot_added_by_hand_counts_as_a_copy(
    importer: Importer, session: Session, settings, client: TestClient
) -> None:
    add_lot(session, settings, {**EUR_ETF_LOT, "trade_date": "10/01/2024"})
    assert importer.counts(importer.preview(HEADER + BUY))["Déjà présentes"] == 1
