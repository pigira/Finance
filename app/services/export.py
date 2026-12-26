"""CSV exports of the transactions, the envelopes and the Income (a plain-text backup of what the
owner typed or imported). Each can be imported again (transaction_import.py,
envelope_import.py, income_import.py)."""

import csv
import io

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models import Asset, Envelope, PriceHistory, Transaction
from app.services import income, income_file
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
    # On the first row of an Asset without quotes, the prices typed for it, by date
    # ("2026-06-01=13.0 2026-11-16=14.1"): no provider can give them back.
    "typed_prices",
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
    typed_prices = _typed_prices(session)
    for transaction in session.scalars(statement):
        asset = transaction.asset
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
                typed_prices.pop(asset.id, ""),
            ]
        )
    return buffer.getvalue()


def _typed_prices(session: Session) -> dict[int, str]:
    """By Asset id. The gains of a Period depend on the older ones too."""
    statement = (
        select(PriceHistory, Asset.price_scale)
        .join(Asset, PriceHistory.asset_id == Asset.id)
        .where(Asset.manual_price, ~PriceHistory.is_backfilled)
        .order_by(PriceHistory.price_date)
    )
    texts: dict[int, list[str]] = {}
    for row, price_scale in session.execute(statement):
        text = f"{row.price_date.isoformat()}={plain_number(row.price * price_scale)}"
        texts.setdefault(row.asset_id, []).append(text)
    return {asset_id: " ".join(prices) for asset_id, prices in texts.items()}


ENVELOPE_COLUMNS = [
    "envelope_id",
    "name",
    "envelope_type",
    "broker",
    "opening_date",
    *COST_FIELDS,
    "created_at",
    "country",  # added later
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
                envelope.country or "",
            ]
        )
    return buffer.getvalue()


def income_csv(session: Session) -> str:
    """All the Income, the oldest first."""
    return income_file.write(reversed(income.all_income(session)))
