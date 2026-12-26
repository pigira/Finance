"""Shared fixtures. Every test runs offline, on its own temporary database."""

import os
import re
import tempfile
from collections.abc import Iterator
from datetime import date
from html import unescape
from pathlib import Path

# `app.main` builds a module-level application from the environment when it is
# imported. Point it at a throw-away database and at the mock providers
# *before* that import, so that importing it never touches real data or the network.
_IMPORT_DIR = tempfile.mkdtemp(prefix="pecule-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_IMPORT_DIR}/import-time.db"
os.environ["PRICE_PROVIDER"] = "mock"
os.environ["FX_PROVIDER"] = "auto"
os.environ["BACKGROUND_REFRESH_HOURS"] = "0"

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import seed_dividends  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import Envelope, Transaction  # noqa: E402
from app.schemas import EnvelopeForm, LotForm, SaleForm  # noqa: E402
from app.services import backfill, envelopes, expected, fetching, lots, pricing, sales  # noqa: E402
from app.services.portfolio import PortfolioView  # noqa: E402
from app.timeutil import freeze_today  # noqa: E402

# The app only answers to its own host names (see app/security.py).
BASE_URL = "http://127.0.0.1:8000"

# Every new database starts with "Compte par défaut", whose id is therefore 1.
DEFAULT_ENVELOPE_ID = "1"

TODAY = date(2026, 11, 16)  # for the forms: nothing can be dated later

MSFT = {
    "isin": "US5949181045",
    "name": "Microsoft Corporation",
    "asset_type": "stock",
    "ticker": "MSFT",
    "exchange": "NMS",
    "currency": "USD",
}
MSFT_LOT_A = {
    **MSFT,
    "envelope_id": DEFAULT_ENVELOPE_ID,
    "trade_date": "15/03/2024",
    "quantity": "10",
    "unit_price": "400,00",
    "fees": "1,00",
    "fx_rate": "1,0900",
    "fx_source": "ecb",
}
MSFT_LOT_B = {
    **MSFT,
    "envelope_id": DEFAULT_ENVELOPE_ID,
    "trade_date": "02/06/2025",
    "quantity": "5",
    "unit_price": "450,00",
    "fees": "1,00",
    "fx_rate": "1,1400",
    "fx_source": "ecb",
}
EUR_ETF_LOT = {
    "envelope_id": DEFAULT_ENVELOPE_ID,
    "isin": "IE00B4L5Y983",
    "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
    "asset_type": "etf",
    "ticker": "IWDA.AS",
    "exchange": "AMS",
    "currency": "EUR",
    "trade_date": "12/09/2023",
    "quantity": "10",
    "unit_price": "80,00",
    "fees": "2,00",
}
GBX_ETF_LOT = {
    "envelope_id": DEFAULT_ENVELOPE_ID,
    # The same ETF bought in London, where it is quoted in pence.
    "isin": "IE00B4L5Y983",
    "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
    "asset_type": "etf",
    "ticker": "SWDA.L",
    "exchange": "LSE",
    "currency": "GBX",
    "trade_date": "04/11/2024",
    "quantity": "4",
    "unit_price": "78,40",
    "fees": "0",
    "fx_rate": "0,8400",
    "fx_source": "manual",
}
MANUAL_FUND_LOT = {
    "envelope_id": DEFAULT_ENVELOPE_ID,
    "isin": "ZZ000PECULE5",
    "name": "Fonds de pension employeur",
    "asset_type": "fund",
    "currency": "EUR",
    "manual_price": "on",
    "trade_date": "31/01/2022",
    "quantity": "120,5",
    "unit_price": "10,00",
}

# Sales of the Lots above. Their Realized P/L is worked out by hand in test_fifo.py.
ETF_SALE = {"trade_date": "10/01/2024", "quantity": "4", "unit_price": "95,00", "fees": "1,00"}
FULL_ETF_SALE = {**ETF_SALE, "quantity": "10"}
MSFT_SALE = {
    "trade_date": "01/09/2025",
    "quantity": "12",
    "unit_price": "500,00",
    "fees": "6,00",
    "fx_rate": "1,1000",
    "fx_source": "ecb",
}
OVERSOLD = "Quantité supérieure à la position ouverte à cette date"


@pytest.fixture(autouse=True)
def _clean_failure_registry() -> Iterator[None]:
    """The "last failure" registries are module-level: reset them around each test."""
    pricing.price_failures.clear()
    pricing.fx_failures.clear()
    backfill.clear_memory()
    expected.clear_memory()
    yield
    pricing.price_failures.clear()
    pricing.fx_failures.clear()
    backfill.clear_memory()
    expected.clear_memory()


@pytest.fixture(autouse=True)
def _running_clock() -> Iterator[None]:
    """The dividends demo stops it for the whole process."""
    yield
    freeze_today(None)


@pytest.fixture(autouse=True)
def _no_pause_before_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetching, "RETRY_PAUSE_SECONDS", 0)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # ignore a developer's local .env
        database_url=f"sqlite:///{tmp_path}/test.db",
        price_provider="mock",
        fx_provider="mock",
        background_refresh_hours=0,
    )


@pytest.fixture(scope="session")
def _seeded_dividends_demo(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """The database of the demo script, made once."""
    path = tmp_path_factory.mktemp("demo") / "demo.db"
    assert seed_dividends.main(path) == 0
    return path.read_bytes()


@pytest.fixture
def dividends_demo(tmp_path: Path, _seeded_dividends_demo: bytes) -> Settings:
    """Settings on a copy of the dividends demo. A module about it uses them as `settings`."""
    path = tmp_path / "demo.db"
    path.write_bytes(_seeded_dividends_demo)
    settings = seed_dividends.demo_settings(path)
    settings.background_refresh_hours = 0
    return settings


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=BASE_URL) as test_client:
        yield test_client


@pytest.fixture
def session(app: FastAPI) -> Iterator[Session]:
    with app.state.session_factory() as db_session:
        yield db_session


def shown(markup: str) -> str:
    """Its text, for the Period the page starts with (YTD)."""
    return re.sub(r"<.*?>", "", re.sub(r"<span[^>]* hidden>.*?</span>", "", markup))


def lot_form(values: dict[str, str]) -> LotForm:
    return LotForm.model_validate(values, context={"today": TODAY})


def sale_form(values: dict[str, str]) -> SaleForm:
    return SaleForm.model_validate(values, context={"today": TODAY})


def add_lot(session: Session, settings: Settings, form_values: dict[str, str]) -> int:
    """Create a lot straight through the service layer; returns its id."""
    return lots.create_lot(session, lot_form(form_values), settings).id


def sell(session: Session, lot_id: int, values: dict[str, str]) -> Transaction:
    """Sell from the Position the lot belongs to."""
    lot = session.get(Transaction, lot_id)
    return sales.create_sale(session, lot.asset, lot.envelope, sale_form(values))


@pytest.fixture
def pea(session: Session) -> Envelope:
    """A second Envelope, with order fees."""
    form = EnvelopeForm(name="PEA", envelope_type="pea", order_fee_pct="0,5", order_fee_min_eur="2")
    return envelopes.create_envelope(session, form)


@pytest.fixture
def etf_lot(session: Session, settings: Settings) -> int:
    """10 shares of the EUR ETF, bought on 12/09/2023 in "Compte par défaut"."""
    return add_lot(session, settings, EUR_ETF_LOT)


@pytest.fixture
def demo_portfolio(app: FastAPI, session: Session, settings: Settings) -> None:
    """MSFT (2 lots, USD), an EUR ETF, a GBX ETF and a manual fund, all priced."""
    for form_values in (MSFT_LOT_A, MSFT_LOT_B, EUR_ETF_LOT, GBX_ETF_LOT, MANUAL_FUND_LOT):
        add_lot(session, settings, form_values)
    pricing.refresh_all(session, app.state.price_provider, app.state.fx_provider, settings)


def assert_the_total_gain_adds_up(view: PortfolioView) -> None:
    """The Total gain comes from the history (app/gains.py), the figures shown beside it from
    the FIFO allocation: they must agree."""
    total, realized = view.total_gain, view.realized
    assert total.gain_eur == pytest.approx(view.totals.pl_eur + realized.pl_eur + view.income_eur)
    # Everything ever bought, but for the Lots that a Reinvested dividend paid for.
    linked = [row.lot for row in view.income if row.lot]
    paid = sum((lot.quantity * lot.unit_price + lot.fees) / (lot.fx_rate or 1) for lot in linked)
    cost_eur = view.totals.cost_eur + realized.cost_eur - paid
    if cost_eur < 0.01:
        assert total.performance is None
    else:
        assert total.performance == pytest.approx(total.gain_eur / cost_eur)


class Importer:
    """Imports a CSV file as a user does: upload, preview, choices, confirmation."""

    example = "EXEMPLE - ligne a supprimer"  # the account of the example rows

    def __init__(self, client: TestClient, kind: str) -> None:
        self.client = client
        self.url = f"/import/{kind}"

    def preview(self, text: str, **choices: str) -> str:
        """What the page says."""
        data = {"content": text, "file_name": "demo.csv", **choices}
        answer = self.client.post(f"{self.url}/preview", data=data)
        assert answer.status_code == 200, answer.text
        return unescape(answer.text)

    @staticmethod
    def counts(page: str) -> dict[str, int]:
        summary = page.split('<dl class="facts">')[1].split("</dl>")[0]
        return {k: int(v) for k, v in re.findall(r"<dt>(.*?)</dt><dd>(\d+)</dd>", summary)}

    @staticmethod
    def refused(page: str) -> dict[int, str]:
        """The reasons, by line number."""
        found = re.findall(
            r'<strong>Ligne (\d+)</strong>.*?<span class="income-warning">(.*?)</span></li>',
            page,
            flags=re.S,
        )
        return {int(line): re.sub(r"<[^>]*>", "", reason).strip() for line, reason in found}

    def confirm(self, text: str, **choices: str):
        """Import what a preview with the same choices has just shown."""
        signature = re.search(r'name="signature" value="(\w+)"', self.preview(text, **choices))[1]
        data = {"content": text, "file_name": "demo.csv", "signature": signature, **choices}
        return self.client.post(self.url, data=data, follow_redirects=False)

    def run(self, text: str, **choices: str) -> int:
        """How many rows were imported."""
        answer = self.confirm(text, **choices)
        if answer.status_code == 422:
            assert "Aucune ligne à importer" in answer.text, answer.text
            return 0
        assert answer.status_code == 303, answer.text
        return int(answer.headers["location"].partition("?imported=")[2])

    def template(self) -> str:
        answer = self.client.get(f"{self.url}/template.csv")
        assert answer.status_code == 200
        return answer.text
