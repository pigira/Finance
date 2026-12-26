"""Importing Envelopes: what each row of the file would become (the plan, shown as a preview,
which writes nothing), then saving it. Works like income_import.py."""

import hashlib
from dataclasses import dataclass
from datetime import date
from threading import Lock

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.i18n import t
from app.models import DEFAULT_ENVELOPE_NAME, Envelope
from app.schemas import EnvelopeForm
from app.services.csv_file import Cells, FileRow, read_rows, why_invalid
from app.services.envelopes import COST_FIELDS, apply_fields
from app.timeutil import local_today

REQUIRED_COLUMNS = ["name", "envelope_type"]

# What becomes of a row.
NEW = "new"
KNOWN = "known"  # the same Envelope is already there
REFUSED = "refused"


@dataclass(frozen=True)
class PlannedRow:
    row: FileRow[EnvelopeForm]
    status: str
    reason: str | None = None  # of a refusal

    @property
    def entry(self) -> EnvelopeForm | None:
        return self.row.entry

    @property
    def costs(self) -> dict[str, float]:
        """The cost properties filled in, by column."""
        values = {name: getattr(self.entry, name) for name in COST_FIELDS}
        return {name: value for name, value in values.items() if value is not None}


@dataclass(frozen=True)
class ImportPlan:
    rows: list[PlannedRow]
    # The "Compte par défaut" of a new database, never used, when this import takes its place.
    replaced: Envelope | None

    def of_status(self, status: str) -> list[PlannedRow]:
        return [row for row in self.rows if row.status == status]

    @property
    def to_import(self) -> list[PlannedRow]:
        return self.of_status(NEW)

    @property
    def is_default_deleted(self) -> bool:
        """Rather than given the values of the file."""
        names = {row.entry.name for row in self.to_import}
        return self.replaced is not None and self.replaced.name not in names

    @property
    def signature(self) -> str:
        """Changes with anything that was shown."""
        shown = [(row.row.line, row.status) for row in self.rows], self.is_default_deleted
        return hashlib.sha256(repr(shown).encode()).hexdigest()


def plan_import(session: Session, settings: Settings, text: str) -> ImportPlan:
    """Never writes. Raises FormError when the file as a whole is refused. There is nothing to
    choose: names are unique, so that a duplicate cannot be accepted."""
    today = local_today(settings.display_timezone)
    file_rows = read_rows(text, REQUIRED_COLUMNS, "name", lambda cells: _form(cells, today))
    stored = {envelope.name: envelope for envelope in session.scalars(select(Envelope))}
    placeholder = _untouched_default(list(stored.values()))

    planned = []
    lines: dict[str, int] = {}  # of the names seen in the file
    for row in file_rows:
        form = row.entry
        if form is None:
            planned.append(PlannedRow(row, REFUSED, row.error))
            continue
        if form.name in lines:
            reason = t("Ce nom est déjà sur la ligne {line}", line=lines[form.name])
            planned.append(PlannedRow(row, REFUSED, reason))
            continue
        lines[form.name] = row.line
        known = stored.get(form.name)
        if known is not None and _is_same(known, form):
            planned.append(PlannedRow(row, KNOWN))
            if known is placeholder:
                placeholder = None  # the file wants it as it is
        elif known is not None and known is not placeholder:
            reason = t("Un compte porte déjà ce nom, avec d'autres valeurs")
            planned.append(PlannedRow(row, REFUSED, reason))
        else:
            planned.append(PlannedRow(row, NEW))
    is_replaced = any(row.status == NEW for row in planned)
    return ImportPlan(planned, placeholder if is_replaced else None)


def _form(cells: Cells, today: date) -> EnvelopeForm:
    """Raises ValueError, with a message to show, when the row is invalid."""
    values = {
        "name": cells.text("name"),
        "envelope_type": cells.text("envelope_type").lower(),
        "broker": cells.text("broker"),
        "opening_date": cells.day("opening_date"),
        "country": cells.text("country"),
        **{name: cells.real(name) for name in COST_FIELDS},
    }
    try:
        return EnvelopeForm.model_validate(values, context={"today": today})
    except ValidationError as exc:
        raise ValueError(why_invalid(exc)) from None


def _values(envelope: Envelope | EnvelopeForm) -> list[object]:
    names = ("name", "envelope_type", "broker", "opening_date", "country", *COST_FIELDS)
    return [getattr(envelope, name) for name in names]


def _is_same(known: Envelope, form: EnvelopeForm) -> bool:
    """A file without the country, such as an older export, says nothing about it."""
    if form.country is None:
        form = form.model_copy(update={"country": known.country})
    return _values(known) == _values(form)


def _untouched_default(stored: list[Envelope]) -> Envelope | None:
    """The Envelope a new database starts with, as long as it is alone, empty and unchanged."""
    if len(stored) != 1:
        return None
    (envelope,) = stored
    untouched = EnvelopeForm(name=DEFAULT_ENVELOPE_NAME, envelope_type="cto")
    is_used = envelope.transactions or envelope.income
    return envelope if not is_used and _values(envelope) == _values(untouched) else None


# Two confirmations at once would both find that nothing was imported yet.
_import_lock = Lock()


def run_import(
    session: Session, settings: Settings, text: str, *, previewed: str
) -> tuple[ImportPlan, bool]:
    """Save what the plan imports, all of it or nothing. The boolean says whether it did: not
    when the plan is no longer the one shown (`previewed`, its signature), nor when there is
    nothing to import."""
    with _import_lock:
        plan = plan_import(session, settings, text)
        if plan.signature != previewed or not plan.to_import:
            return plan, False
        try:
            if plan.replaced is not None:
                session.delete(plan.replaced)
                session.flush()  # its name may be taken again
            for row in plan.to_import:
                envelope = Envelope()
                apply_fields(envelope, row.entry)
                session.add(envelope)
            session.commit()
        except Exception:
            session.rollback()
            raise
        return plan, True
