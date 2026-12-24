"""Create demo data:

    PRICE_PROVIDER=mock python -m app.seed_demo

Six assets covering every case the app handles: a USD stock with two lots
(one from an ESPP, one from an RSU),
an Amsterdam-listed EUR ETF, the same ETF bought in London where it is quoted
in pence (GBX), and an unlisted fund whose price is typed by hand. With PRICE_PROVIDER=mock the
resulting figures are exactly the reference values of the specification.
Two more ETFs show Sales, and leave those figures alone: one sold in part, over two
purchases, and one bought and sold in USD, now a Closed position.
They are spread over three envelopes: two CTOs at two brokers and a PER, each with
the exit tax its type suggests.

Every date is fixed and in the past, so the data stays valid whatever day it is created.

The command refuses to run on a database that already contains transactions.
"""

import sys
from datetime import date

from sqlalchemy import func, select

from app.config import get_settings
from app.db import init_db, make_engine, make_session_factory
from app.models import Envelope, Transaction
from app.providers import build_fx_provider, build_price_provider
from app.schemas import EnvelopeForm, LotForm, SaleForm
from app.services import backfill, envelopes, lots, pricing, sales

DEMO_FUND_ISIN = "ZZ000PECULE5"  # made-up ISIN ("ZZ" is not a country) with a valid check digit

MICROSOFT = {
    "isin": "US5949181045",
    "name": "Microsoft Corporation",
    "asset_type": "stock",
    "ticker": "MSFT",
    "exchange": "NMS",
    "currency": "USD",
}
MSCI_WORLD = {
    "isin": "IE00B4L5Y983",
    "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
    "asset_type": "etf",
    "ticker": "IWDA.AS",
    "exchange": "AMS",
    "currency": "EUR",
}
MSCI_WORLD_LONDON = {
    # Same ISIN as above on another exchange: a distinct asset (other price, other currency).
    **MSCI_WORLD,
    "ticker": "SWDA.L",
    "exchange": "LSE",
    "currency": "GBX",  # quoted in pence: stored as GBP with price_scale 0.01
}
ALL_WORLD = {
    "isin": "IE00BK5BQT80",
    "name": "Vanguard FTSE All-World UCITS ETF USD Accumulation",
    "asset_type": "etf",
    "ticker": "VWCE.DE",
    "exchange": "GER",
    "currency": "EUR",
}
ALL_WORLD_LONDON = {**ALL_WORLD, "ticker": "VWRA.L", "exchange": "LSE", "currency": "USD"}
PENSION_FUND = {
    "isin": DEMO_FUND_ISIN,
    "name": "Fonds de pension employeur (démo)",
    "asset_type": "fund",
    "currency": "EUR",
    "manual_price": True,
}

DEMO_ENVELOPES: list[dict[str, object]] = [
    {"name": "CTO Courtier A", "envelope_type": "cto", "broker": "Courtier A"},
    {"name": "CTO Courtier B", "envelope_type": "cto", "broker": "Courtier B"},
    {"name": "PER employeur", "envelope_type": "per", "opening_date": date(2021, 9, 1)},
]

# Unit prices and fees are in the asset currency (pounds, not pence, for London).
DEMO_LOTS: list[dict[str, object]] = [
    {
        **MICROSOFT,
        "trade_date": date(2024, 3, 15),
        "quantity": 10,
        "unit_price": 400.00,
        "origin": "espp",
        "market_price": 444.44,
        "espp_discount_pct": 10,
        "fees": 1.00,
        "fx_rate": 1.0900,
        "fx_source": "ecb",
        "envelope": "CTO Courtier A",
    },
    {
        **MICROSOFT,
        "trade_date": date(2025, 6, 2),
        "quantity": 5,
        "unit_price": 450.00,
        "origin": "rsu",
        "fees": 1.00,
        "fx_rate": 1.1400,
        "fx_source": "ecb",
        "envelope": "CTO Courtier A",
    },
    {
        **MSCI_WORLD,
        "trade_date": date(2023, 9, 12),
        "quantity": 10,
        "unit_price": 80.00,
        "fees": 2.00,
        "envelope": "CTO Courtier B",
    },
    {
        **MSCI_WORLD_LONDON,
        "trade_date": date(2024, 11, 4),
        "quantity": 4,
        "unit_price": 78.40,
        "fees": 0.0,
        "fx_rate": 0.8400,
        "fx_source": "manual",
        "envelope": "CTO Courtier B",
    },
    {
        **PENSION_FUND,
        "trade_date": date(2022, 1, 31),
        "quantity": 120.5,
        "unit_price": 10.00,
        "fees": 0.0,
        "envelope": "PER employeur",
    },
    {
        **ALL_WORLD,
        "trade_date": date(2023, 10, 16),
        "quantity": 8,
        "unit_price": 98.50,
        "fees": 2.00,
        "envelope": "CTO Courtier B",
    },
    {
        **ALL_WORLD,
        "trade_date": date(2024, 8, 5),
        "quantity": 6,
        "unit_price": 112.40,
        "fees": 2.00,
        "envelope": "CTO Courtier B",
    },
    {
        **ALL_WORLD_LONDON,
        "trade_date": date(2024, 1, 15),
        "quantity": 12,
        "unit_price": 115.00,
        "fees": 3.00,
        "fx_rate": 1.0945,
        "fx_source": "ecb",
        "envelope": "CTO Courtier A",
    },
]
# Each one names the listing and the envelope of the Position it is sold from.
DEMO_SALES: list[dict[str, object]] = [
    {
        # All of the first purchase and part of the second (FIFO).
        **ALL_WORLD,
        "trade_date": date(2025, 3, 10),
        "quantity": 10,
        "unit_price": 121.00,
        "fees": 2.50,
        "envelope": "CTO Courtier B",
    },
    {
        # The whole Position: it is closed.
        **ALL_WORLD_LONDON,
        "trade_date": date(2024, 11, 18),
        "quantity": 12,
        "unit_price": 134.50,
        "fees": 3.00,
        "fx_rate": 1.0583,
        "fx_source": "ecb",
        "envelope": "CTO Courtier A",
    },
]
PENSION_FUND_CURRENT_PRICE = 11.37


def main() -> int:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)

    session_factory = make_session_factory(engine)
    price_provider = build_price_provider(settings)
    fx_provider = build_fx_provider(settings)

    with session_factory() as session:
        existing = session.scalar(select(func.count()).select_from(Transaction))
        if existing:
            print(f"The database already contains {existing} transaction(s): nothing was changed.")
            print("Point DATABASE_URL at a new file to create a separate demo database.")
            return 1

        envelope_by_name: dict[str, Envelope] = {}
        for values in DEMO_ENVELOPES:
            envelope = envelopes.create_envelope(
                session,
                EnvelopeForm.model_validate(
                    {
                        **values,
                        **envelopes.default_exit_tax_fields(str(values["envelope_type"])),
                    }
                ),
            )
            envelope_by_name[envelope.name] = envelope

        for values in DEMO_LOTS:
            lot = {**values, "envelope_id": envelope_by_name[str(values["envelope"])].id}
            transaction = lots.create_lot(session, LotForm.model_validate(lot), settings)
            if transaction.asset.manual_price:
                pricing.set_manual_price(
                    session, transaction.asset, PENSION_FUND_CURRENT_PRICE, settings
                )

        for values in DEMO_SALES:
            asset = lots.find_asset(session, str(values["isin"]), str(values["exchange"]))
            envelope = envelope_by_name[str(values["envelope"])]
            sales.create_sale(session, asset, envelope, SaleForm.model_validate(values))

        asset_count = len(lots.all_assets(session))
        report = pricing.refresh_all(session, price_provider, fx_provider, settings)
    backfill.run(session_factory, price_provider, fx_provider, settings)

    print(
        f"Demo data created in {settings.database_url}: {len(DEMO_LOTS)} purchases, "
        f"{len(DEMO_SALES)} sales, {asset_count} assets."
    )
    print(
        f"Prices: {report.prices_updated} fetched, {report.prices_failed} failed "
        f"(provider: {settings.price_provider})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
