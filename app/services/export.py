"""CSV exports of the transactions, the envelopes and the Income (a plain-text backup of what the
owner typed or imported). Each can be imported again (transaction_import.py,
envelope_import.py, income_import.py)."""

import csv
import io

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models import Envelope, Transaction
from app.services import income, income_file, pricing
from app.services.csv_file import plain_number
from app.services.envelopes import COST_FIELDS

CSV_COLUMNS = [
    "transaction_id",
    "isin",
    "name",
    "asset_type",
    "ticker",
    "exchange",
    "currency",
    "type",
    "trade_date",
    "quantity",
    "unit_price",
    "fees",
    "fx_rate",
    "fx_source",
    "envelope",
    "created_at",
    # Added later: last, so older exports keep their columns.
    "ongoing_charges_pct",
    "origin",
    "market_price",
    "espp_discount_pct",
    "manual_price",
    "price_scale",
    # The last price typed for an Asset without quotes: no provider can give it back.
    "typed_price",
    "typed_price_date",
]


def transactions_csv(session: Session) -> str:
    """Machine-readable CSV: comma separated, ISO dates, "." as decimal separator."""
    statement = (
        select(Transaction)
        .options(joinedload(Transaction.asset), joinedload(Transaction.envelope))
        .order_by(Transaction.trade_date, Transaction.id)
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    prices = pricing.latest_prices(session)
    for transaction in session.scalars(statement):
        asset = transaction.asset
        typed = prices.get(asset.id) if asset.manual_price else None
        writer.writerow(
            [
                transaction.id,
                asset.isin,
                asset.name,
                asset.asset_type,
                asset.ticker or "",
                asset.exchange,
                asset.currency,
                transaction.type,
                transaction.trade_date.isoformat(),
                plain_number(transaction.quantity),
                plain_number(transaction.unit_price),
                plain_number(transaction.fees),
                plain_number(transaction.fx_rate),
                transaction.fx_source or "",
                transaction.envelope.name,
                transaction.created_at.isoformat(timespec="seconds"),
                plain_number(asset.ongoing_charges_pct),
                # How a Lot was acquired: a Sale has none (the column holds its default).
                "" if transaction.is_sale else transaction.origin,
                plain_number(transaction.market_price),
                plain_number(asset.espp_discount_pct),
                int(asset.manual_price),
                plain_number(asset.price_scale),
                plain_number(typed.price * asset.price_scale) if typed else "",
                typed.price_date.isoformat() if typed else "",
            ]
        )
    return buffer.getvalue()


ENVELOPE_COLUMNS = [
    "envelope_id",
    "name",
    "envelope_type",
    "broker",
    "opening_date",
    *COST_FIELDS,
    "created_at",
]


def envelopes_csv(session: Session) -> str:
    """Every envelope with all its properties, same conventions as transactions_csv."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(ENVELOPE_COLUMNS)
    for envelope in session.scalars(select(Envelope).order_by(Envelope.id)):
        writer.writerow(
            [
                envelope.id,
                envelope.name,
                envelope.envelope_type,
                envelope.broker or "",
                envelope.opening_date.isoformat() if envelope.opening_date else "",
                *(plain_number(getattr(envelope, name)) for name in COST_FIELDS),
                envelope.created_at.isoformat(timespec="seconds"),
            ]
        )
    return buffer.getvalue()


def income_csv(session: Session) -> str:
    """All the Income, the oldest first."""
    return income_file.write(reversed(income.all_income(session)))
