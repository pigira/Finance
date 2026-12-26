"""The CSV file of Income: reading it, and writing it back (export). Nothing here knows the
database; what a row becomes is decided in income_import.py."""

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.calc import EUR
from app.i18n import t
from app.isin import normalize_isin
from app.models import INCOME_TYPES, REINVESTED, Income
from app.providers.base import is_iso_currency, parse_currency_input
from app.services.errors import FormError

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
# The preview page sends the file back as a form field, which Starlette caps at 1 MB.
MAX_FILE_BYTES = 500_000
TOLERANCE = Decimal("0.01")  # between gross - withholding and net

_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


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


@dataclass(frozen=True)
class FileRow:
    line: int  # in the file, the header being line 1
    cells: dict[str, str]  # as read, to show an invalid row
    entry: IncomeEntry | None
    error: str | None  # why there is no entry


def decode(content: bytes) -> str:
    """Raises FormError when the file as a whole cannot be used."""
    if len(content) > MAX_FILE_BYTES:
        raise FormError(
            "file", t("Fichier trop volumineux ({size} Ko au maximum)", size=MAX_FILE_BYTES // 1000)
        )
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FormError("file", t("Fichier illisible : il doit être encodé en UTF-8")) from None


def read(text: str, today: date) -> list[FileRow]:
    """Every row, valid or not. Raises FormError when it is not such a file."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=";", strict=True)
    rows = []
    try:
        header = [name.strip().lower() for name in next(reader, [])]
        missing = [name for name in COLUMNS if name not in header]
        if missing:
            raise FormError(
                "file",
                t(
                    "Colonnes manquantes : {columns}. Le séparateur attendu est le point-virgule.",
                    columns=", ".join(missing),
                ),
            )
        line = reader.line_num
        for values in reader:
            # A quoted cell may span several lines: a row is named after its first one.
            first_line, line = line + 1, reader.line_num
            if not any(value.strip() for value in values):
                continue
            cells = {name: value.strip() for name, value in zip(header, values, strict=False)}
            try:
                if len(values) != len(header):
                    raise ValueError(t("Nombre de colonnes inattendu"))
                rows.append(FileRow(first_line, cells, _entry(cells, today), None))
            except ValueError as exc:
                rows.append(FileRow(first_line, cells, None, str(exc)))
    except csv.Error:
        raise FormError(
            "file", t("Fichier illisible à la ligne {line}", line=reader.line_num)
        ) from None
    if not rows:
        raise FormError("file", t("Ce fichier ne contient aucun revenu"))
    return rows


def _entry(cells: dict[str, str], today: date) -> IncomeEntry:
    """Raises ValueError, with a message to show, when the row is invalid."""
    pay_date = _date(cells["date_paiement"])
    if pay_date > today:
        raise ValueError(t("Date de paiement dans le futur"))
    if not cells["compte"]:
        raise ValueError(t("Compte manquant"))
    kind = cells["type"].lower()
    if kind not in INCOME_TYPES:
        raise ValueError(t("Type inconnu : « {type} »", type=cells["type"]))
    isin = normalize_isin(cells["isin"]) or None
    title = " ".join(cells["titre"].split())[:200] or isin
    if title is None:
        raise ValueError(t("Titre ou ISIN manquant"))
    currency, scale = parse_currency_input(cells["devise"])
    if not is_iso_currency(currency) or scale != 1.0:
        raise ValueError(t("Devise invalide : « {currency} »", currency=cells["devise"]))

    net = _number(cells, "net")
    if net is None:
        raise ValueError(t("Net manquant"))
    gross, withholding = _number(cells, "brut"), _number(cells, "retenue")
    if gross is None and withholding is None:
        gross = net
    if gross is None:
        raise ValueError(t("Brut manquant"))
    withholding = withholding or Decimal(0)
    if abs(gross - withholding - net) > TOLERANCE:
        raise ValueError(t("Le net n'est pas égal au brut moins la retenue"))
    if kind == REINVESTED and net <= 0:
        raise ValueError(t("Un dividende réinvesti doit avoir un net positif"))

    shares, share_price = _number(cells, "parts_reinvesties"), _number(cells, "valeur_liquidative")
    return IncomeEntry(
        pay_date=pay_date,
        envelope_name=cells["compte"],
        type=kind,
        title=title,
        isin=isin,
        currency=currency,
        gross=float(gross),
        withholding=float(withholding),
        net=float(net),
        shares=None if shares is None else float(shares),
        share_price=None if share_price is None else float(share_price),
        source=cells["source"][:200],
    )


def _date(text: str) -> date:
    try:
        if _ISO_DATE.fullmatch(text):
            return date.fromisoformat(text)
    except ValueError:
        pass
    raise ValueError(t("Date illisible : « {date} » (attendu : aaaa-mm-jj)", date=text))


def _number(cells: dict[str, str], name: str) -> Decimal | None:
    text = cells[name]
    if not text:
        return None
    # At most 20 characters: no amount is longer, and a float cannot overflow.
    if len(text) > 20 or not _NUMBER.fullmatch(text):
        raise ValueError(t("Nombre invalide dans « {column} »", column=name))
    return Decimal(text)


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
                _text(row.gross),
                _text(row.withholding),
                _text(row.net),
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
    return _text(lot.quantity), _text(price)


def _text(value: float) -> str:
    """Every digit, never as "1e-07"."""
    return f"{Decimal(repr(value)):f}"
