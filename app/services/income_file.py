"""The CSV file of Income: reading it, and writing it back (export). Nothing here knows the
database; what a row becomes is decided in income_import.py."""

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.calc import EUR
from app.i18n import t
from app.isin import normalize_isin
from app.models import INCOME_TYPES, REINVESTED, Income
from app.providers.base import is_iso_currency, parse_currency_input
from app.services.csv_file import Cells, FileRow, plain_number, read_rows

COLUMNS = [
    "date_paiement",
    "compte",
    "type",
    "titre",
    "isin",
    "devise",
    "brut",
    "retenue",
    "net",
    "parts_reinvesties",
    "valeur_liquidative",
    "source",
]
TOLERANCE = Decimal("0.01")  # between gross - withholding and net


@dataclass(frozen=True)
class IncomeEntry:
    """A valid row."""

    pay_date: date
    envelope_name: str
    type: str
    title: str
    isin: str | None
    currency: str
    gross: float
    withholding: float
    net: float
    shares: float | None  # of a Reinvested dividend, with their price
    share_price: float | None
    source: str  # empty when not filled in


def read(text: str, today: date) -> list[FileRow[IncomeEntry]]:
    """Every row, valid or not. Raises FormError when it is not such a file."""
    return read_rows(text, COLUMNS, "compte", lambda cells: _entry(cells, today))


def _entry(cells: Cells, today: date) -> IncomeEntry:
    """Raises ValueError, with a message to show, when the row is invalid."""
    pay_date = cells.day("date_paiement")
    if pay_date is None:
        raise ValueError(t("Date de paiement manquante"))
    if pay_date > today:
        raise ValueError(t("Date de paiement dans le futur"))
    if not cells.text("compte"):
        raise ValueError(t("Compte manquant"))
    kind = cells.text("type").lower()
    if kind not in INCOME_TYPES:
        raise ValueError(t("Type inconnu : « {type} »", type=cells.text("type")))
    isin = normalize_isin(cells.text("isin")) or None
    title = " ".join(cells.text("titre").split())[:200] or isin
    if title is None:
        raise ValueError(t("Titre ou ISIN manquant"))
    currency, scale = parse_currency_input(cells.text("devise"))
    if not is_iso_currency(currency) or scale != 1.0:
        raise ValueError(t("Devise invalide : « {currency} »", currency=cells.text("devise")))

    net = cells.number("net")
    if net is None:
        raise ValueError(t("Net manquant"))
    gross, withholding = cells.number("brut"), cells.number("retenue")
    if gross is None and withholding is None:
        gross = net
    if gross is None:
        raise ValueError(t("Brut manquant"))
    withholding = withholding or Decimal(0)
    if abs(gross - withholding - net) > TOLERANCE:
        raise ValueError(t("Le net n'est pas égal au brut moins la retenue"))
    if kind == REINVESTED and net <= 0:
        raise ValueError(t("Un dividende réinvesti doit avoir un net positif"))

    shares, share_price = cells.number("parts_reinvesties"), cells.number("valeur_liquidative")
    return IncomeEntry(
        pay_date=pay_date,
        envelope_name=cells.text("compte"),
        type=kind,
        title=title,
        isin=isin,
        currency=currency,
        gross=float(gross),
        withholding=float(withholding),
        net=float(net),
        shares=None if shares is None else float(shares),
        share_price=None if share_price is None else float(share_price),
        source=cells.text("source")[:200],
    )


# ---- export --------------------------------------------------------------------


def write(income: Iterable[Income]) -> str:
    """The same format: importing the result adds nothing."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(COLUMNS)
    for row in income:
        shares, share_price = _shares(row)
        writer.writerow(
            [
                row.pay_date.isoformat(),
                row.envelope.name,
                row.type,
                row.title,
                row.isin or "",
                row.currency,
                plain_number(row.gross),
                plain_number(row.withholding),
                plain_number(row.net),
                shares,
                share_price,
                row.source,
            ]
        )
    return buffer.getvalue()


def _shares(row: Income) -> tuple[str, str]:
    """From the linked Lot, hence as corrected after a split; its price is converted back
    into the currency of the Income."""
    lot = row.lot
    if lot is None:
        return "", ""
    price = lot.unit_price
    if lot.asset.currency != row.currency:
        lot_rate = 1.0 if lot.asset.currency == EUR else lot.fx_rate or 1.0
        price = round(price / lot_rate * (row.fx_rate or 1.0), 8)
    return plain_number(lot.quantity), plain_number(price)
