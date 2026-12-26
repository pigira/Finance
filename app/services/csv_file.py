"""Reading a CSV file to import, whatever it holds: its separator, its rows, their cells. What
a row means is decided by the caller.

Commas and semicolons both separate. A French Excel saves semicolons, decimal commas and
dd/mm/yyyy dates: these are read when the separator is a semicolon, and only then, because
with commas "05/06/2026" may as well come from an American Excel."""

import csv
import io
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Generic, TypeVar

from pydantic import ValidationError

from app.i18n import t
from app.schemas import form_errors
from app.services.errors import FormError

# The preview page sends the file back as a form field, which Starlette caps at 1 MB.
MAX_FILE_BYTES = 500_000

# The Envelope of the example rows of the templates. The same in both languages, as the files.
EXAMPLE = "EXEMPLE - ligne a supprimer"

_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?(e[+-]?\d{1,2})?", re.IGNORECASE)
_MAX_DIGITS = 40  # no number is longer, and a float cannot overflow
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FRENCH_DATE = re.compile(r"\d{2}/\d{2}/\d{4}")


@dataclass(frozen=True)
class Cells:
    """One row, by column name. Reading a cell raises ValueError, with a message to show."""

    texts: Mapping[str, str]
    is_french: bool  # separated by semicolons

    def text(self, name: str) -> str:
        """Empty when the file has no such column."""
        return self.texts.get(name, "")

    def number(self, name: str) -> Decimal | None:
        text = self.text(name)
        if not text:
            return None
        if self.is_french:
            text = text.replace(",", ".")
        if len(text) > _MAX_DIGITS or not _NUMBER.fullmatch(text):
            raise ValueError(t("Nombre invalide dans « {column} »", column=name))
        return Decimal(text)

    def real(self, name: str) -> float | None:
        number = self.number(name)
        return None if number is None else float(number)

    def day(self, name: str) -> date | None:
        text = self.text(name)
        if not text:
            return None
        try:
            if _ISO_DATE.fullmatch(text):
                return date.fromisoformat(text)
            if self.is_french and _FRENCH_DATE.fullmatch(text):
                return datetime.strptime(text, "%d/%m/%Y").date()
        except ValueError:
            pass
        raise ValueError(t("Date illisible : « {date} » (attendu : aaaa-mm-jj)", date=text))


Entry = TypeVar("Entry")


@dataclass(frozen=True)
class FileRow(Generic[Entry]):
    line: int  # in the file, the header being line 1
    cells: Mapping[str, str]  # as read, to show an invalid row
    entry: Entry | None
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
        message = t(
            "Fichier illisible : il doit être encodé en UTF-8 "
            "(dans Excel, enregistrez-le en « CSV UTF-8 »)"
        )
        raise FormError("file", message) from None


def read_rows(
    text: str, required: list[str], envelope_column: str, parse: Callable[[Cells], Entry]
) -> list[FileRow[Entry]]:
    """Every row, valid or not. `parse` raises ValueError, with a message to show, when a row is
    invalid. `envelope_column`: the one that says which rows are the examples of the template.
    Raises FormError when it is not such a file."""
    is_french = ";" in text.partition("\n")[0]
    delimiter = ";" if is_french else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    rows: list[FileRow[Entry]] = []
    try:
        header = [name.strip().lower() for name in next(reader, [])]
        missing = [name for name in required if name not in header]
        if missing:
            raise FormError(
                "file",
                t(
                    "Colonnes manquantes : {columns}. "
                    "Le séparateur est la virgule ou le point-virgule.",
                    columns=", ".join(missing),
                ),
            )
        line = reader.line_num
        for values in reader:
            # A quoted cell may span several lines: a row is named after its first one.
            first_line, line = line + 1, reader.line_num
            if not any(value.strip() for value in values):
                continue
            texts = {name: value.strip() for name, value in zip(header, values, strict=False)}
            try:
                if len(values) != len(header):
                    raise ValueError(t("Nombre de colonnes inattendu"))
                if texts[envelope_column].casefold() == EXAMPLE.casefold():
                    raise ValueError(t("Ligne d'exemple du modèle"))
                rows.append(FileRow(first_line, texts, parse(Cells(texts, is_french)), None))
            except ValueError as exc:
                rows.append(FileRow(first_line, texts, None, str(exc)))
    except csv.Error:
        raise FormError(
            "file", t("Fichier illisible à la ligne {line}", line=reader.line_num)
        ) from None
    if not rows:
        raise FormError("file", t("Ce fichier ne contient aucune ligne"))
    return rows


def plain_number(value: float | None) -> str:
    """Every digit, never as "1e-07"; empty when it was left empty."""
    return "" if value is None else f"{Decimal(repr(value)):f}"


def why_invalid(error: ValidationError) -> str:
    """The messages of a form filled from a row, each with its column."""
    return t(" ; ").join(
        # "form": a rule about several columns, whose message says which.
        message if name == "form" else t("{column} : {message}", column=name, message=message)
        for name, message in form_errors(error).items()
    )
