"""Create the database of the dividends demo:

    python -m app.seed_dividends

It holds the fictional accounts and transactions of fixtures/, and no Income: importing
fixtures/dividendes_demo.csv is what the demo is for. It always writes
data/demo_dividendes.db, whatever DATABASE_URL says, and refuses to run when that database
already contains transactions.
"""

import csv
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import select

from app.config import Settings
from app.db import init_db, make_engine, make_session_factory
from app.models import Transaction
from app.providers import build_fx_provider, build_price_provider
from app.providers.demo import FIXTURES_DIR
from app.schemas import EnvelopeForm, LotForm, SaleForm
from app.services import backfill, envelopes, expected, lots, pricing, sales
from app.timeutil import freeze_today

DATABASE_PATH = Path("data/demo_dividendes.db")
DEMO_TODAY = date(2026, 6, 30)


def demo_settings(path: Path) -> Settings:
    """Not read from the environment: nothing can point this at the real database."""
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{path}",
        price_provider="demo",
        fx_provider="demo",
        demo_today=DEMO_TODAY,
    )


def main(path: Path = DATABASE_PATH) -> int:
    settings = demo_settings(path)
    freeze_today(settings.demo_today)
    engine = make_engine(settings.database_url)
    init_db(engine)
    session_factory = make_session_factory(engine)
    price_provider = build_price_provider(settings)
    fx_provider = build_fx_provider(settings)

    with session_factory() as session:
        if session.scalar(select(Transaction.id).limit(1)) is not None:
            print(f"{path} already contains transactions: nothing was changed.")
            return 1

        context = {"today": DEMO_TODAY}
        envelope_by_name = {}
        for row in _rows("comptes_demo.csv"):
            taxes = envelopes.default_exit_tax_fields(row["envelope_type"])
            form = EnvelopeForm.model_validate({**row, **taxes}, context=context)
            envelope_by_name[form.name] = envelopes.create_envelope(session, form)

        rows = _rows("transactions_demo.csv")
        for row in rows:
            envelope = envelope_by_name[row["envelope"]]
            if row["type"] == "sell":
                asset = lots.find_asset(session, row["isin"], row["exchange"])
                form = SaleForm.model_validate(row, context=context)
                sales.create_sale(session, asset, envelope, form)
            else:
                form = LotForm.model_validate({**row, "envelope_id": envelope.id}, context=context)
                lots.create_lot(session, form, settings)
        pricing.refresh_all(session, price_provider, fx_provider, settings)
    backfill.run(session_factory, price_provider, fx_provider, settings)
    expected.run(session_factory, price_provider, fx_provider, settings)
    engine.dispose()

    print(f"Dividends demo created in {path}: {len(rows)} transactions, as of {DEMO_TODAY}.")
    return 0


def _rows(name: str) -> list[dict[str, str]]:
    with (FIXTURES_DIR / name).open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


if __name__ == "__main__":
    sys.exit(main())
