"""Income on the dividends demo (fixtures/), as of 30/06/2026: import, linked Lots, pages."""

import json
import re
from collections import defaultdict
from collections.abc import Iterator
from datetime import date
from html import unescape
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import seed_dividends
from app.config import Settings
from app.formatting import HIDDEN, NBSP
from app.main import create_app
from app.models import Asset, Envelope, FxRate, Income, Transaction
from app.providers.base import FxProvider, ProviderError
from app.providers.demo import FIXTURES_DIR
from app.schemas import EnvelopeForm
from app.services import envelopes
from app.services.income_file import COLUMNS
from app.services.portfolio import build_portfolio
from app.web import PRIVATE_COOKIE
from tests.conftest import (
    BASE_URL,
    add_lot,
    assert_the_total_gain_adds_up,
    sale_form,
    shown,
)
from tests.conftest import sales as sales_service

DEMO_FILE = (FIXTURES_DIR / "dividendes_demo.csv").read_text(encoding="utf-8")
DUPLICATE_FILE = (FIXTURES_DIR / "dividendes_demo_doublon.csv").read_text(encoding="utf-8")
EXPECTED = json.loads((FIXTURES_DIR / "attendu.json").read_text(encoding="utf-8"))
HEADER = ";".join(COLUMNS) + "\n"
REINVESTED = (
    "2025-12-15;Demo AV;dividende_reinvesti;iShares Core S&P 500 Dist;IE0031442068;EUR;"
    "12.00;0.00;12.00;0.200;60.000;demo\n"
)
IUSA = {
    "isin": "IE0031442068",
    "name": "iShares Core S&P 500 Dist",
    "asset_type": "etf",
    "ticker": "IUSA.AS",
    "exchange": "AMS",
    "currency": "EUR",
}


@pytest.fixture
def settings(dividends_demo: Settings) -> Settings:
    return dividends_demo


def preview(client: TestClient, text: str, **choices: str) -> str:
    """What the page says, after an upload or with choices made on it."""
    if choices:
        answer = client.post("/income/preview", data={"content": text, **choices})
    else:
        answer = client.post("/income/preview", files={"file": ("revenus.csv", text.encode())})
    assert answer.status_code == 200, answer.text
    return unescape(answer.text)


def counts(page: str) -> dict[str, int]:
    summary = page.split('<dl class="facts">')[1].split("</dl>")[0]
    return {k: int(v) for k, v in re.findall(r"<dt>(.*?)</dt><dd>(\d+)</dd>", summary)}


def confirm(client: TestClient, text: str, choices: dict[str, str] | None = None):
    """Import what a preview with the same choices has just shown."""
    choices = choices or {}
    page = preview(client, text, file_name="revenus.csv", **choices)
    signature = re.search(r'name="signature" value="(\w+)"', page)[1]
    data = {"content": text, "file_name": "revenus.csv", "signature": signature, **choices}
    return client.post("/income/import", data=data, follow_redirects=False)


def import_file(client: TestClient, text: str, choices: dict[str, str] | None = None) -> int:
    """How many rows were imported."""
    answer = confirm(client, text, choices)
    if answer.status_code == 422:
        assert "Aucune ligne à importer" in answer.text
        return 0
    assert answer.status_code == 303, answer.text
    return int(answer.headers["location"].removeprefix("/income/import?imported="))


def all_rows(session: Session) -> list[Income]:
    session.expire_all()
    return list(session.scalars(select(Income).order_by(Income.id)))


def envelope(session: Session, name: str) -> Envelope:
    return session.scalar(select(Envelope).where(Envelope.name == name))


def lot_values(session: Session, asset: dict[str, str], account: str, **changes: str):
    lot = {"trade_date": "2025-12-15", "quantity": "0.2", "unit_price": "60", "origin": "drip"}
    return {**asset, **lot, "envelope_id": str(envelope(session, account).id), **changes}


def income_row(**changes: str) -> str:
    values = {
        "date_paiement": "2026-03-02",
        "compte": "Demo PEA",
        "type": "dividende",
        "titre": "Sanofi",
        "isin": "FR0000120578",
        "devise": "EUR",
        "brut": "",
        "retenue": "",
        "net": "10",
        "parts_reinvesties": "",
        "valeur_liquidative": "",
        "source": "",
    }
    return ";".join({**values, **changes}.values()) + "\n"


# ---- the demo --------------------------------------------------------------------


def test_the_demo_script_never_overwrites(tmp_path: Path, capsys) -> None:
    path = tmp_path / "again.db"
    assert seed_dividends.main(path) == 0
    assert seed_dividends.main(path) == 1
    assert "nothing was changed" in capsys.readouterr().out


def test_a_frozen_date_needs_the_demo_provider() -> None:
    with pytest.raises(ValueError, match="DEMO_TODAY"):
        Settings(_env_file=None, price_provider="yahoo", demo_today=date(2026, 6, 30))


# ---- import ----------------------------------------------------------------------


def test_the_demo_file_is_imported_once(client: TestClient, session: Session) -> None:
    assert import_file(client, DEMO_FILE) == EXPECTED["lignes_importees"] == 17
    assert counts(preview(client, DEMO_FILE))["Déjà importées"] == 17
    assert import_file(client, DEMO_FILE) == 0

    rows = all_rows(session)
    net: dict[str, float] = defaultdict(float)
    for row in rows:
        net[f"{row.envelope.name} | {row.type} | {row.currency}"] += row.net
    assert net == pytest.approx(EXPECTED["nets_par_compte_type_devise"])
    assert sum(row.net_eur for row in rows) == pytest.approx(EXPECTED["recu_total_eur"], abs=0.005)
    in_2026 = sum(row.net_eur for row in rows if row.pay_date.year == 2026)
    assert in_2026 == pytest.approx(EXPECTED["recu_2026_eur"], abs=0.005)
    # In EUR, no rate, as for the lots.
    assert {(r.currency, r.fx_rate, r.fx_source) for r in rows} == {
        ("EUR", None, None),
        ("USD", 1.2, "demo"),
    }


def test_the_export_imports_nothing_again(client: TestClient, session: Session) -> None:
    import_file(client, DEMO_FILE)
    exported = client.get("/export/income.csv").text
    assert exported.splitlines()[0] == HEADER.strip()
    assert len(exported.splitlines()) == 18
    assert import_file(client, exported) == 0


def test_the_export_restores_everything_elsewhere(
    client: TestClient, _seeded_dividends_demo: bytes, tmp_path: Path
) -> None:
    import_file(client, DEMO_FILE)
    exported = client.get("/export/income.csv").text
    (tmp_path / "other.db").write_bytes(_seeded_dividends_demo)
    other = create_app(seed_dividends.demo_settings(tmp_path / "other.db"))
    other_client = TestClient(other, base_url=BASE_URL)
    assert import_file(other_client, exported) == 17
    assert other_client.get("/export/income.csv").text == exported


def test_the_preview_writes_nothing(client: TestClient, session: Session) -> None:
    def everything() -> list[int]:
        tables = (Income, Transaction, FxRate, Asset, Envelope)
        return [session.scalar(select(func.count()).select_from(table)) for table in tables]

    before = everything()
    assert counts(preview(client, DEMO_FILE))["Nouvelles lignes"] == 17
    assert everything() == before


def test_a_duplicate_is_reported_then_imported_if_ticked(
    client: TestClient, session: Session
) -> None:
    page = preview(client, DUPLICATE_FILE)
    assert counts(page) == {
        "Nouvelles lignes": 2,
        "Doublons dans le fichier": EXPECTED["doublon"]["doublons_signales"],
        "À compléter": 0,
        "Refusées": 0,
        "Déjà importées": 0,
    }
    assert re.search(r'name="accept:4" value="1">', page)  # not ticked

    assert import_file(client, DUPLICATE_FILE) == 2
    assert import_file(client, DUPLICATE_FILE) == 0  # still there, still not ticked
    assert import_file(client, DUPLICATE_FILE, {"accept:4": "1"}) == 1
    assert counts(preview(client, DUPLICATE_FILE))["Doublons dans le fichier"] == 0
    assert import_file(client, DUPLICATE_FILE, {"accept:4": "1"}) == 0
    assert len(all_rows(session)) == 3


def test_an_invalid_row_does_not_block_the_others(client: TestClient) -> None:
    text = HEADER + income_row(date_paiement="2027-01-01") + income_row()
    page = preview(client, text)
    assert (counts(page)["Refusées"], counts(page)["Nouvelles lignes"]) == (1, 1)
    assert "Ligne 2" in page and "Date de paiement dans le futur" in page
    assert import_file(client, text) == 1


def test_a_cancellation_is_accepted(client: TestClient, session: Session) -> None:
    text = HEADER + income_row() + income_row(date_paiement="2026-03-05", net="-10")
    assert import_file(client, text) == 2
    assert sum(row.net for row in all_rows(session)) == 0


def test_an_unknown_account_is_chosen_once(client: TestClient, session: Session) -> None:
    text = HEADER + income_row(compte="PEA X") + income_row(compte="PEA X", net="11")
    page = preview(client, text)
    assert counts(page)["À compléter"] == 2
    assert page.count('name="envelope:PEA X"') == 1
    assert import_file(client, text) == 0

    choice = {"envelope:PEA X": str(envelope(session, "Demo PEA").id)}
    # Choosing and importing at once: the rows it adds are shown first.
    signature = re.search(r'name="signature" value="(\w+)"', page)[1]
    answer = client.post("/income/import", data={"content": text, "signature": signature, **choice})
    assert answer.status_code == 422 and "L'aperçu a changé" in unescape(answer.text)
    assert all_rows(session) == []

    assert import_file(client, text, choice) == 2
    assert {row.envelope.name for row in all_rows(session)} == {"Demo PEA"}


def test_the_asset_is_asked_when_two_listings_are_held(
    client: TestClient, session: Session, settings: Settings
) -> None:
    sanofi = {
        "isin": "FR0000120578",
        "name": "Sanofi Francfort",
        "asset_type": "stock",
        "ticker": "SNW.DE",
        "exchange": "GER",
        "currency": "EUR",
    }
    add_lot(session, settings, lot_values(session, sanofi, "Demo PEA", origin="standard"))
    german = session.scalar(select(Asset).where(Asset.exchange == "GER"))
    text = HEADER + income_row()
    page = preview(client, text)
    assert counts(page)["À compléter"] == 1
    assert "Sanofi Francfort (SNW.DE)" in page
    assert import_file(client, text, {"asset:2": str(german.id)}) == 1
    assert all_rows(session)[0].asset_id == german.id


def test_the_asset_is_looked_for_in_the_account_only(client: TestClient, session: Session) -> None:
    text = HEADER + income_row(compte="Demo CTO")  # Sanofi is held in the PEA
    assert "revenu importé sans titre" in preview(client, text)
    assert import_file(client, text) == 1
    assert all_rows(session)[0].asset is None


def test_a_missing_rate_refuses_everything(
    app: FastAPI, client: TestClient, session: Session
) -> None:
    class Unreachable(FxProvider):
        name = "ecb"

        def get_rate(self, currency, on_date):
            raise ProviderError("unreachable")

        def get_rates(self, currency, start, end):
            raise ProviderError("unreachable")

    app.state.fx_provider = Unreachable()
    row = income_row(compte="Demo CTO", devise="CHF")
    answer = confirm(client, HEADER + REINVESTED + row)
    assert answer.status_code == 422
    assert "EUR/CHF introuvable au 02/03/2026 : rien n'a été importé" in unescape(answer.text)
    assert all_rows(session) == []


def test_an_unusable_file_goes_back_to_the_choice_of_a_file(client: TestClient) -> None:
    for files, reason in [
        ({"file": ("a.csv", "é".encode("latin-1"))}, "UTF-8"),
        ({"file": ("a.csv", b"a;b")}, "Colonnes manquantes"),
        ({"file": ("", b"")}, "Choisissez un fichier"),
    ]:
        answer = client.post("/income/preview", files=files)
        assert answer.status_code == 422
        assert reason in answer.text and 'type="file"' in answer.text


# ---- Reinvested dividends and linked Lots ------------------------------------------


@pytest.fixture
def reinvested(client: TestClient, session: Session) -> Income:
    assert import_file(client, HEADER + REINVESTED) == 1
    (row,) = all_rows(session)
    return row


def test_a_reinvested_dividend_creates_a_drip_lot(reinvested: Income) -> None:
    lot = reinvested.lot
    assert reinvested.lot_created
    assert (lot.origin, lot.quantity, lot.unit_price, lot.fees) == ("drip", 0.2, 60.0, 0.0)
    assert (lot.trade_date, lot.envelope.name) == (date(2025, 12, 15), "Demo AV")


def test_its_price_is_converted_into_the_currency_of_the_asset(
    client: TestClient, session: Session
) -> None:
    row = REINVESTED.replace("EUR;12.00;0.00;12.00;0.200;60", "USD;14.4;0;14.4;0.200;72")
    assert import_file(client, HEADER + row) == 1
    (income,) = all_rows(session)
    assert income.lot.unit_price == pytest.approx(60)
    assert income.lot.fx_rate is None
    assert ";0.2;72" in client.get("/export/income.csv").text


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ("0.200;60.000", ";", "Parts réinvesties ou valeur liquidative manquantes"),
        ("IE0031442068", "US0378331005", "Aucun achat de cet ISIN dans ce compte"),
        ("IE0031442068", "", "ISIN manquant"),
    ],
)
def test_a_reinvested_dividend_that_cannot_make_a_lot_is_refused(
    client: TestClient, before: str, after: str, reason: str
) -> None:
    text = HEADER + REINVESTED.replace(before, after)
    page = preview(client, text)
    assert counts(page)["Refusées"] == 1 and reason in page
    assert import_file(client, text) == 0


def test_a_gap_between_the_shares_and_the_net_is_only_a_warning(client: TestClient) -> None:
    text = HEADER + REINVESTED.replace("0.200", "0.210")
    assert "s'écarte du net de plus de 1 %" in preview(client, text)
    assert import_file(client, text) == 1


def test_no_lot_before_the_opening_of_the_account(client: TestClient, session: Session) -> None:
    form = EnvelopeForm(name="Récent", envelope_type="cto", opening_date="2026-01-01")
    recent = envelopes.create_envelope(session, form)
    values = lot_values(session, IUSA, "Récent", trade_date="2026-02-02", origin="standard")
    add_lot(session, client.app.state.settings, values)
    page = preview(client, HEADER + REINVESTED.replace("Demo AV", recent.name))
    assert "antérieure à l'ouverture du compte" in page


@pytest.mark.parametrize(
    ("day", "quantity", "is_similar"),
    [
        ("2025-12-22", "0.2", True),
        ("2025-12-23", "0.2", False),
        ("2025-12-15", "0.202", True),
        ("2025-12-15", "0.203", False),
    ],
)
def test_a_similar_lot_is_attached_instead(
    client: TestClient,
    session: Session,
    settings: Settings,
    day: str,
    quantity: str,
    is_similar: bool,
) -> None:
    values = lot_values(session, IUSA, "Demo AV", trade_date=day, quantity=quantity)
    lot_id = add_lot(session, settings, values)
    assert ("Rattacher à celui du" in preview(client, HEADER + REINVESTED)) is is_similar
    assert import_file(client, HEADER + REINVESTED) == 1
    (row,) = all_rows(session)
    assert (row.lot_id == lot_id) is is_similar
    assert row.lot_created is not is_similar


def test_the_similar_lot_can_be_declined_and_serves_once(
    client: TestClient, session: Session, settings: Settings
) -> None:
    lot_id = add_lot(session, settings, lot_values(session, IUSA, "Demo AV"))
    declined = {"lot:2": "new"}
    twice = HEADER + REINVESTED + REINVESTED.replace("2025-12-15", "2025-12-16")
    assert import_file(client, twice, declined) == 2
    first, second = all_rows(session)
    assert first.lot_created and first.lot_id != lot_id
    assert (second.lot_id, second.lot_created) == (lot_id, False)


def test_deleting_the_income_deletes_the_lot_it_created(
    client: TestClient, session: Session, reinvested: Income
) -> None:
    lot_id = reinvested.lot_id
    assert client.delete(f"/income/{reinvested.id}").status_code == 200
    assert all_rows(session) == []
    assert session.get(Transaction, lot_id) is None


def test_it_is_refused_when_a_sale_needs_the_lot(
    client: TestClient, session: Session, reinvested: Income
) -> None:
    lot = reinvested.lot
    form = sale_form({"trade_date": "2026-02-02", "quantity": "20.2", "unit_price": "60"})
    sales_service.create_sale(session, lot.asset, lot.envelope, form)
    page = unescape(client.delete(f"/income/{reinvested.id}").text)
    assert "la vente du 02/02/2026" in page and "Modification refusée" in page
    assert len(all_rows(session)) == 1


def test_deleting_the_income_only_detaches_a_lot_already_entered(
    client: TestClient, session: Session, settings: Settings
) -> None:
    lot_id = add_lot(session, settings, lot_values(session, IUSA, "Demo AV"))
    import_file(client, HEADER + REINVESTED)
    assert "seule sa quantité" in unescape(client.delete(f"/lots/{lot_id}").text)
    client.delete(f"/income/{all_rows(session)[0].id}")
    assert session.get(Transaction, lot_id) is not None
    client.delete(f"/lots/{lot_id}")
    session.expire_all()
    assert session.get(Transaction, lot_id) is None


def test_a_linked_lot_is_read_only_except_for_a_split(
    client: TestClient, session: Session, reinvested: Income
) -> None:
    lot = reinvested.lot
    form = client.get(f"/lots/{lot.id}/edit").text
    assert f"/assets/{lot.asset_id}#income-{reinvested.id}" in form
    assert 'name="unit_price"' not in form

    # Whatever else is posted is ignored.
    data = {"quantity": "0,6", "unit_price": "1", "trade_date": "2020-01-01", "envelope_id": "1"}
    assert client.post(f"/lots/{lot.id}", data=data, follow_redirects=False).status_code == 303
    session.refresh(lot)
    assert (lot.quantity, lot.unit_price) == (0.6, pytest.approx(20))
    assert (lot.trade_date, lot.envelope.name) == (date(2025, 12, 15), "Demo AV")
    assert import_file(client, HEADER + REINVESTED) == 0

    for typed in ("", "0", "-1", "abc"):
        assert client.post(f"/lots/{lot.id}", data={"quantity": typed}).status_code == 422


def test_a_correction_cannot_leave_a_sale_without_shares(
    client: TestClient, session: Session, reinvested: Income
) -> None:
    lot = reinvested.lot
    form = sale_form({"trade_date": "2026-02-02", "quantity": "20.2", "unit_price": "60"})
    sales_service.create_sale(session, lot.asset, lot.envelope, form)
    answer = client.post(f"/lots/{lot.id}", data={"quantity": "0,1"})
    assert answer.status_code == 422 and "Modification refusée" in answer.text


# ---- an Asset entered later --------------------------------------------------------


def test_income_gets_its_asset_with_the_first_purchase(
    client: TestClient, session: Session, settings: Settings
) -> None:
    iusa = {"titre": "S&P", "isin": "IE0031442068"}
    text = HEADER + income_row(**iusa) + income_row(**iusa, compte="Demo CTO")
    assert import_file(client, text) == 2
    assert [row.asset for row in all_rows(session)] == [None, None]
    add_lot(session, settings, lot_values(session, IUSA, "Demo PEA", origin="standard"))
    in_pea, in_cto = all_rows(session)
    assert in_pea.asset.ticker == "IUSA.AS"
    assert in_cto.asset is None  # another account
    assert import_file(client, text) == 0


# ---- pages -------------------------------------------------------------------------


@pytest.fixture
def imported(client: TestClient) -> Iterator[None]:
    assert import_file(client, DEMO_FILE) == 17
    yield


def section(page: str) -> str:
    return unescape(page).split('id="income-title"')[1].split("</section>")[0]


def test_the_section_follows_the_selection(
    client: TestClient, session: Session, imported: None
) -> None:
    pea = envelope(session, "Demo PEA").id
    apple = session.scalar(select(Asset).where(Asset.ticker == "AAPL")).id
    assert section(client.get("/").text).count('class="position"') == 17
    assert f"225,62{NBSP}€ nets reçus" in section(client.get("/").text)
    assert section(client.get(f"/?envelope={pea}").text).count('class="position"') == 3
    assert section(client.get(f"/?asset={apple}").text).count('class="position"') == 6
    assert section(client.get(f"/assets/{apple}").text).count('class="position"') == 6


def test_there_is_no_section_without_income(client: TestClient) -> None:
    assert "income-title" not in client.get("/").text


def test_the_gains_count_income_and_the_contributions_do_not(
    client: TestClient, session: Session, settings: Settings
) -> None:
    expected = EXPECTED["valeurs_de_controle"]

    def figures() -> tuple[float, float]:
        session.expire_all()
        view = build_portfolio(session, settings)
        return view.total_gain.gain_eur, view.curve.points[-1].contributions_eur

    gain, contributions = figures()
    assert gain == pytest.approx(expected["gain_total_hors_revenus_eur"])
    import_file(client, DEMO_FILE)
    assert figures() == (
        pytest.approx(expected["gain_total_eur"], abs=0.005),
        pytest.approx(contributions),  # the Reinvested dividend added a Lot, not a contribution
    )
    assert contributions == pytest.approx(expected["versements_eur"], abs=0.005)
    view = build_portfolio(session, settings)
    assert view.totals.value_eur == pytest.approx(expected["valeur_totale_eur"], abs=0.005)
    percentage = expected["performance_totale_pct"]
    assert view.total_gain.performance * 100 == pytest.approx(percentage, abs=0.005)
    assert view.totals.pl_eur + view.realized.pl_eur == pytest.approx(250)  # without dividends
    for name, amount in expected["gain_total_par_compte_eur"].items():
        own = build_portfolio(session, settings, envelope_id=envelope(session, name).id)
        assert own.total_gain.gain_eur == pytest.approx(amount, abs=0.005)


def assert_the_gains_agree(session: Session, settings: Settings) -> None:
    """The Total gain with the figures it is made of, and with the end of the chart, everywhere."""
    session.expire_all()
    everything = build_portfolio(session, settings)
    envelope_ids = [None] + [entry.envelope.id for entry in everything.envelope_bar]
    for envelope_id in envelope_ids:
        level = build_portfolio(session, settings, envelope_id=envelope_id)
        for asset_id in [None] + [position.asset.id for position in level.positions]:
            view = build_portfolio(session, settings, envelope_id=envelope_id, asset_id=asset_id)
            assert_the_total_gain_adds_up(view)
            if view.curve:
                assert view.curve.points[-1].gain_eur == pytest.approx(view.total_gain.gain_eur)
                for code, gains in view.curve.gains.items():
                    in_period = view.progress.gains[code]
                    assert gains[-1].gain_eur == pytest.approx(in_period.gain_eur)
                    assert gains[-1].performance == pytest.approx(in_period.performance)


def test_every_total_gain_adds_up_and_ends_the_chart(
    session: Session, settings: Settings, imported: None
) -> None:
    assert_the_gains_agree(session, settings)


def test_income_counts_in_the_period_of_its_payment(
    session: Session, settings: Settings, imported: None
) -> None:
    gains = build_portfolio(session, settings).progress.gains
    # The prices of the demo are flat this year: Income is all there is.
    assert gains["ytd"].gain_eur == pytest.approx(EXPECTED["recu_2026_eur"], abs=0.005)


def test_an_attached_lot_leaves_the_contributions(
    client: TestClient, session: Session, settings: Settings
) -> None:
    def contributions() -> float:
        session.expire_all()
        return build_portfolio(session, settings).curve.points[-1].contributions_eur

    before = contributions()
    # Bought 5 days before the payment, for 0,06 EUR more than was paid.
    values = lot_values(session, IUSA, "Demo AV", trade_date="2025-12-10", unit_price="60.3")
    add_lot(session, settings, values)
    assert contributions() == pytest.approx(before + 12.06)  # typed by hand: still counts
    import_file(client, HEADER + REINVESTED)
    assert contributions() == pytest.approx(before)
    assert_the_gains_agree(session, settings)

    client.delete(f"/income/{all_rows(session)[0].id}")
    assert contributions() == pytest.approx(before + 12.06)


def test_income_paid_before_the_first_purchase(
    client: TestClient, session: Session, settings: Settings
) -> None:
    default = envelope(session, "Compte par défaut")
    interest = {"compte": default.name, "type": "interet", "isin": ""}
    text = HEADER + "".join(
        income_row(**interest, date_paiement=day, net=net)
        for day, net in [("2023-01-10", "100"), ("2026-02-10", "10"), ("2026-06-29", "1")]
    )
    import_file(client, text)
    values = lot_values(session, IUSA, default.name, trade_date="2026-06-25", origin="standard")
    add_lot(session, settings, {**values, "quantity": "1"})
    assert_the_gains_agree(session, settings)

    view = build_portfolio(session, settings, envelope_id=default.id)
    own = view.totals.pl_eur  # of the purchase
    gains = {code: gain.gain_eur - own for code, gain in view.progress.gains.items()}
    expected = {"1w": 1, "1m": 1, "3m": 1, "ytd": 11, "1y": 11, "5y": 111, "all": 111}
    assert gains == pytest.approx(expected)


def test_the_gains_of_an_envelope_with_income_only(
    client: TestClient, session: Session, settings: Settings
) -> None:
    default = envelope(session, "Compte par défaut")
    interest = {"compte": default.name, "type": "interet", "isin": ""}
    old = income_row(**interest, date_paiement="2025-03-02", net="7")
    import_file(client, HEADER + income_row(**interest) + old)
    view = build_portfolio(session, settings, envelope_id=default.id)
    assert view.total_gain.gain_eur == 17
    assert view.total_gain.performance is None
    assert view.progress.gains["ytd"].gain_eur == 10
    assert view.curve is None
    assert_the_gains_agree(session, settings)


def test_income_that_cancels_out_has_no_percentage(
    client: TestClient, session: Session, settings: Settings
) -> None:
    """Interest paid, then taken back: no gain, and still nothing to compare it with."""
    default = envelope(session, "Compte par défaut")
    interest = {"compte": default.name, "type": "interet", "isin": ""}
    taken_back = income_row(**interest, date_paiement="2026-03-02", net="-10")
    import_file(client, HEADER + income_row(**interest) + taken_back)
    total = build_portfolio(session, settings, envelope_id=default.id).total_gain
    assert (total.gain_eur, total.performance) == (0, None)
    page = client.get(f"/?envelope={default.id}").text
    card = page.split("Performance totale</h2>")[1].split("</article>")[0]
    assert "pourcentage non calculable" in card


def test_an_account_with_income_cannot_be_deleted(client: TestClient, session: Session) -> None:
    default = envelope(session, "Compte par défaut")
    import_file(client, HEADER + income_row(compte=default.name, type="interet", isin=""))
    answer = client.post(f"/settings/envelopes/{default.id}/delete")
    assert answer.status_code == 422 and "contient des revenus" in unescape(answer.text)


def test_an_account_with_income_only_is_in_the_bar(client: TestClient, session: Session) -> None:
    default = envelope(session, "Compte par défaut")
    import_file(client, HEADER + income_row(compte=default.name, type="interet", isin=""))
    page = unescape(client.get("/").text)
    tab = page.split(f'id="envelope-{default.id}"')[1].split("</button>")[0]
    assert default.name in tab and f"0,00{NBSP}€" in tab
    selected = client.get(f"/?envelope={default.id}")
    assert selected.status_code == 200
    assert 'id="history"' not in selected.text
    assert section(selected.text).count('class="position"') == 1


def test_a_portfolio_with_income_only(client: TestClient, session: Session) -> None:
    default = envelope(session, "Compte par défaut")
    import_file(client, HEADER + income_row(compte=default.name, type="interet", isin=""))
    for sold in (True, False):  # the Sales first: they need the Lots
        for row in session.scalars(select(Transaction).where(Transaction.is_sale == sold)):
            session.delete(row)
        session.commit()
    page = client.get("/")
    assert page.status_code == 200
    assert "portefeuille est vide" not in page.text and "income-title" in page.text


def key_figure(page: str, label: str) -> str:
    return shown(unescape(page).split(f"{label}</h2>")[1].split("</article>")[0])


def test_the_key_figures_state_the_income(
    client: TestClient, session: Session, imported: None
) -> None:
    page = client.get("/").text
    total = key_figure(page, "Gain total")
    assert f"+475,62{NBSP}€" in total
    assert f"dont 21,67{NBSP}€ sans titre" in total
    for label in ("Plus-value latente", "Plus-value réalisée"):
        assert "hors revenus" in key_figure(page, label)
    assert "hors dividendes" not in page and "non compris dans les gains" not in page
    # Nothing was sold in this Envelope, but its Total performance is not that of the P/L.
    av = envelope(session, "Demo AV").id
    page = client.get(f"/?envelope={av}").text
    assert f"+212,00{NBSP}€" in key_figure(page, "Performance totale")
    assert "sans titre" not in key_figure(page, "Gain total")

    client.cookies.set(PRIVATE_COOKIE, "1")
    assert f"dont {HIDDEN} sans titre" in key_figure(client.get("/").text, "Gain total")


def test_income_whose_last_purchase_was_deleted_is_stated_too(
    client: TestClient, session: Session, settings: Settings
) -> None:
    lot_id = add_lot(session, settings, lot_values(session, IUSA, "Demo PEA", origin="standard"))
    lot = session.get(Transaction, lot_id)
    other_lots = [row.id for row in lot.asset.transactions if row.id != lot_id]
    import_file(client, HEADER + income_row(titre="S&P", isin=IUSA["isin"]))
    assert "sans titre" not in key_figure(client.get("/").text, "Gain total")
    for own_id in [lot_id, *other_lots]:
        client.delete(f"/lots/{own_id}")
    assert f"dont 10,00{NBSP}€ sans titre" in key_figure(client.get("/").text, "Gain total")


def test_the_chart_states_the_income(client: TestClient, imported: None) -> None:
    page = client.get("/").text
    chart = page.split('id="history"')[1].split("</section>")[0]
    data = json.loads(chart.split('x-ref="data">')[1].split("</script>")[0])
    _day, value, contributions, income, gain = data["points"][-1]
    assert income == pytest.approx(EXPECTED["recu_total_eur"], abs=0.005)
    assert gain == pytest.approx(475.62, abs=0.005)
    assert value - contributions + income - gain == pytest.approx(12, abs=0.001)  # reinvested
    assert "Dont revenus</th>" in chart
    assert "plus les revenus non réinvestis" in unescape(chart)


def test_the_chart_is_the_same_without_income(client: TestClient) -> None:
    chart = client.get("/").text.split('id="history"')[1].split("</section>")[0]
    assert "revenus" not in chart
    assert "L'écart entre les deux est le gain total." in unescape(chart)


def test_private_mode_hides_amounts_and_quantities(
    client: TestClient, session: Session, imported: None
) -> None:
    iusa = session.scalar(select(Asset).where(Asset.ticker == "IUSA.AS")).id
    client.cookies.set(PRIVATE_COOKIE, "1")
    # A price per share stays, as everywhere.
    amount = re.compile(rf"(?<! à )\b[\d,]+{NBSP}[€$]")
    for page in (
        section(client.get("/").text),
        section(client.get(f"/assets/{iusa}").text),
        preview(client, DEMO_FILE + REINVESTED.replace("12-15", "12-18")).split("<form")[1],
    ):
        visible = re.sub(r"<input[^>]*>", "", page)
        assert HIDDEN in visible
        assert f"{HIDDEN} parts à 60,00{NBSP}€" in visible
        assert re.findall(amount, visible.replace(f"60,00{NBSP}€", "")) == []


def test_paramètres_leads_to_the_import_and_the_export(client: TestClient, imported: None) -> None:
    page = client.get("/settings").text
    assert 'href="/income/import"' in page and 'href="/export/income.csv"' in page
    assert "17 revenus" in page
