"""Command-line entry points: demo data and cron refresh."""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import refresh, seed_demo
from app.config import get_settings
from app.db import make_engine, make_session_factory
from app.isin import is_valid_isin
from app.models import Asset, Envelope, Transaction
from app.services.portfolio import build_asset_page, build_portfolio


@pytest.fixture
def cli_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point the CLI modules (which read the environment) at a temporary database."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/cli.db")
    monkeypatch.setenv("PRICE_PROVIDER", "mock")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_seed_demo_then_refresh(cli_database: None, capsys: pytest.CaptureFixture[str]) -> None:
    assert seed_demo.main() == 0

    settings = get_settings()
    with make_session_factory(make_engine(settings.database_url))() as session:
        assert session.scalar(select(func.count()).select_from(Asset)) == 6
        assert session.scalar(select(func.count()).select_from(Transaction)) == 10

        view = build_portfolio(session, settings)
        by_type = {position.asset.asset_type for position in view.consolidated_positions}
        assert by_type == {"stock", "etf", "fund"}
        currencies = {position.asset.currency for position in view.consolidated_positions}
        assert currencies == {"EUR", "USD", "GBP"}
        assert any(position.asset.manual_price for position in view.consolidated_positions)
        by_ticker = {position.asset.ticker: position for position in view.consolidated_positions}
        msft = by_ticker["MSFT"]
        assert msft.result.pl_eur == pytest.approx(1172.98, abs=0.01)
        msft_page = build_asset_page(session, settings, msft.asset.id)
        assert [group.origin for group in msft_page.origin_groups] == ["espp", "rsu"]
        assert not any(position.is_stale for position in view.consolidated_positions)

    # Running it again must not duplicate anything.
    assert seed_demo.main() == 1
    assert "nothing was changed" in capsys.readouterr().out

    assert refresh.main() == 0
    # Four of the five listed assets: the Closed position is left out.
    out = capsys.readouterr().out
    assert "prices: 4 updated, 0 failed" in out
    assert "dividends: " in out and out.rstrip().endswith("0 failed")


def test_demo_shows_a_partial_sale_and_a_foreign_closed_position(cli_database: None) -> None:
    assert seed_demo.main() == 0

    settings = get_settings()
    with make_session_factory(make_engine(settings.database_url))() as session:
        view = build_portfolio(session, settings)
        closed, partial = sorted(view.sales, key=lambda sale: sale.transaction.trade_date)

        # In USD, everything sold: 1 611 / 1.0583 received, 1 383 / 1.0945 paid.
        assert (closed.transaction.asset.ticker, closed.is_foreign) == ("VWRA.L", True)
        assert closed.result.pl_eur == pytest.approx(258.66, abs=0.01)
        assert closed.result.fx_effect_eur != 0

        # 10 of 14 sold, over two purchases: 1 207.50 received, 790 + 225.47 paid.
        assert partial.transaction.asset.ticker == "VWCE.DE"
        assert partial.result.pl_eur == pytest.approx(192.03, abs=0.01)

        held = {row.asset.ticker: row.result.quantity for row in view.consolidated_positions}
        assert "VWRA.L" not in held
        assert held["VWCE.DE"] == pytest.approx(4)


def test_demo_fund_isin_is_valid() -> None:
    assert is_valid_isin(seed_demo.DEMO_FUND_ISIN)


def test_demo_envelopes_get_the_exit_tax_of_their_type(cli_database: None) -> None:
    assert seed_demo.main() == 0
    settings = get_settings()
    with make_session_factory(make_engine(settings.database_url))() as session:
        taxes = {
            envelope.name: envelope.exit_tax_rate_before_pct
            for envelope in session.scalars(select(Envelope))
        }
    assert taxes["CTO Courtier A"] == 31.4
    assert taxes["CTO Courtier B"] == 31.4
    assert taxes["PER employeur"] is None  # no default for a PER
