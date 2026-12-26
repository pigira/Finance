"""Importing Income: what each row of the file would become (the plan, shown as a preview,
which writes nothing), then saving it.

The plan is worked out again when the import is confirmed, from the file and the choices
the preview page sends back: nothing is kept in between.
"""

import hashlib
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.calc import EUR
from app.config import Settings
from app.formatting import format_date
from app.i18n import t
from app.models import REINVESTED, Asset, Envelope, Income, Transaction
from app.providers.base import FxProvider, FxQuote, ProviderError
from app.services import income_file
from app.services.errors import FormError
from app.services.fx import get_rate_for_date
from app.services.income_file import FileRow, IncomeEntry
from app.timeutil import local_today

# A DRIP Lot already entered is taken for the one of a Reinvested dividend when it is this close.
SAME_LOT_DAYS = timedelta(days=7)
SAME_LOT_QUANTITY = 0.01  # ratio
QUANTITY_EPSILON = 1e-8  # 0.202 - 0.2 is not exactly 0.002 (DECISIONS.md #67)
# Beyond this gap between shares x price and the net, the preview warns.
AMOUNT_WARNING = 0.01  # ratio

# What becomes of a row.
NEW = "new"
DUPLICATE = "duplicate"  # the same as another row of the file: imported only if ticked
KNOWN = "known"  # imported before
UNDECIDED = "undecided"  # waits for a choice
REFUSED = "refused"  # invalid, or a Reinvested dividend that cannot make a Lot

# Names of the choices, in the form of the preview page.
ENVELOPE_CHOICE = "envelope:"  # + name in the file -> id
ASSET_CHOICE = "asset:"  # + line -> id
LOT_CHOICE = "lot:"  # + line -> id, or CREATE_LOT
ACCEPT_CHOICE = "accept:"  # + line, present when ticked
CREATE_LOT = "new"

Key = tuple[object, ...]


@dataclass
class PlannedRow:
    row: FileRow
    status: str
    envelope: Envelope | None = None
    asset: Asset | None = None
    reason: str | None = None  # of a refusal
    warnings: list[str] = field(default_factory=list)
    asset_options: list[Asset] = field(default_factory=list)  # when there are several
    lot_options: list[Transaction] = field(default_factory=list)  # Lots it can be attached to
    lot: Transaction | None = None  # the chosen one. None: create it
    is_accepted: bool = False  # a duplicate that is ticked

    @property
    def entry(self) -> IncomeEntry | None:
        return self.row.entry

    @property
    def is_reinvested(self) -> bool:
        return self.entry is not None and self.entry.type == REINVESTED

    @property
    def will_be_imported(self) -> bool:
        return self.status == NEW or (self.status == DUPLICATE and self.is_accepted)


@dataclass
class ImportPlan:
    rows: list[PlannedRow]
    unknown_envelopes: dict[str, Envelope | None]  # name in the file -> the chosen one

    def of_status(self, status: str) -> list[PlannedRow]:
        return [row for row in self.rows if row.status == status]

    @property
    def to_import(self) -> list[PlannedRow]:
        return [row for row in self.rows if row.will_be_imported]

    @property
    def signature(self) -> str:
        """Changes with anything that was shown, except what is ticked and which Lot is
        chosen: those two need no second look."""
        shown = [
            (
                row.row.line,
                row.status,
                row.envelope and row.envelope.id,
                row.asset and row.asset.id,
                [lot.id for lot in row.lot_options],
            )
            for row in self.rows
        ]
        return hashlib.sha256(repr(shown).encode()).hexdigest()


# ---- the plan ------------------------------------------------------------------


def plan_import(
    session: Session, settings: Settings, text: str, choices: Mapping[str, str]
) -> ImportPlan:
    """Reads the database, never writes to it nor calls a provider. Raises FormError when the
    file as a whole is refused."""
    file_rows = income_file.read(text, local_today(settings.display_timezone))
    envelopes = {envelope.name: envelope for envelope in session.scalars(select(Envelope))}
    chosen: dict[str, Envelope | None] = {}
    for row in file_rows:
        if row.entry and row.entry.envelope_name not in envelopes:
            name = row.entry.envelope_name
            chosen[name] = _by_id(envelopes.values(), choices.get(ENVELOPE_CHOICE + name))

    imported = Counter(_key(row.envelope_id, row) for row in session.scalars(select(Income)))
    seen: Counter[Key] = Counter()
    taken: set[int] = set()  # the Lots that earlier rows are attached to
    assets = _assets_by_position(session)

    planned = []
    for row in file_rows:
        if row.entry is None:
            planned.append(PlannedRow(row, REFUSED, reason=row.error))
            continue
        name = row.entry.envelope_name
        envelope = envelopes.get(name) or chosen[name]
        if envelope is None:
            planned.append(PlannedRow(row, UNDECIDED))
            continue

        # The first copies are those already imported; then only the first of all is new.
        key = _key(envelope.id, row.entry)
        rank = seen[key]
        seen[key] += 1
        if rank < imported[key]:
            planned.append(PlannedRow(row, KNOWN, envelope))
            continue
        plan = PlannedRow(row, NEW if rank == 0 else DUPLICATE, envelope)
        plan.is_accepted = f"{ACCEPT_CHOICE}{row.line}" in choices
        _match_asset(plan, assets[envelope.id, row.entry.isin], choices)
        if plan.is_reinvested and plan.asset is not None:
            _match_lot(plan, choices, taken)
        planned.append(plan)
    return ImportPlan(planned, chosen)


def _key(envelope_id: int, row: Income | IncomeEntry) -> Key:
    """Two rows with the same key are copies of each other."""
    label = row.isin or row.title.casefold()
    return (envelope_id, row.pay_date, row.type, label, row.currency, round(row.net, 6))


def _by_id(candidates, chosen_id: str | None):
    return next((item for item in candidates if str(item.id) == chosen_id), None)


def _assets_by_position(session: Session) -> dict[tuple[int, str | None], list[Asset]]:
    """The Assets bought in each Envelope, even sold since, by ISIN."""
    statement = (
        select(Transaction.envelope_id, Asset)
        .join(Asset, Transaction.asset_id == Asset.id)
        .where(Transaction.is_lot)
        .distinct()
        .order_by(Asset.id)
    )
    assets: dict[tuple[int, str | None], list[Asset]] = defaultdict(list)
    for envelope_id, asset in session.execute(statement):
        assets[envelope_id, asset.isin].append(asset)
    return assets


def _match_asset(plan: PlannedRow, candidates: list[Asset], choices: Mapping[str, str]) -> None:
    entry = plan.entry
    if len(candidates) == 1:
        plan.asset = candidates[0]
    elif candidates:
        plan.asset_options = candidates
        plan.asset = _by_id(candidates, choices.get(f"{ASSET_CHOICE}{plan.row.line}"))
        if plan.asset is None:
            plan.status = UNDECIDED
    elif plan.is_reinvested:
        plan.status = REFUSED
        plan.reason = (
            t("Aucun achat de cet ISIN dans ce compte : saisissez-le d'abord")
            if entry.isin
            else t("ISIN manquant")
        )
    elif entry.isin:
        plan.warnings.append(
            t(
                "Aucun achat de cet ISIN dans ce compte : revenu importé sans titre, "
                "rattaché dès que vous saisirez cet achat"
            )
        )
    elif entry.type != "interet":
        plan.warnings.append(t("ISIN manquant : revenu importé sans titre"))


def _match_lot(plan: PlannedRow, choices: Mapping[str, str], taken: set[int]) -> None:
    """The Lot a Reinvested dividend is attached to, or whether one can be created."""
    entry, asset, envelope = plan.entry, plan.asset, plan.envelope
    if not entry.shares or not entry.share_price or min(entry.shares, entry.share_price) <= 0:
        plan.status = REFUSED
        plan.reason = t("Parts réinvesties ou valeur liquidative manquantes")
        return

    similar = [
        lot
        for lot in asset.transactions
        if lot.is_lot
        and lot.origin == "drip"
        and lot.envelope_id == envelope.id
        and lot.income is None
        and lot.id not in taken
        and abs(lot.trade_date - entry.pay_date) <= SAME_LOT_DAYS
        and abs(lot.quantity - entry.shares) <= SAME_LOT_QUANTITY * entry.shares + QUANTITY_EPSILON
    ]
    similar.sort(key=lambda lot: abs(lot.trade_date - entry.pay_date))
    plan.lot_options = similar
    choice = choices.get(f"{LOT_CHOICE}{plan.row.line}")
    if similar and choice != CREATE_LOT:
        plan.lot = _by_id(similar, choice) or similar[0]
        if plan.will_be_imported:
            taken.add(plan.lot.id)
    if plan.lot is None and envelope.opening_date and entry.pay_date < envelope.opening_date:
        plan.status = REFUSED
        plan.reason = t("Date antérieure à l'ouverture du compte")
        return
    if abs(entry.shares * entry.share_price - entry.net) > AMOUNT_WARNING * entry.net:
        plan.warnings.append(t("Parts × valeur liquidative s'écarte du net de plus de 1 %"))


# ---- saving --------------------------------------------------------------------

# Two confirmations at once would both find that nothing was imported yet.
_import_lock = Lock()


def run_import(
    session: Session,
    fx_provider: FxProvider,
    settings: Settings,
    text: str,
    choices: Mapping[str, str],
    *,
    previewed: str,
    file_name: str,
) -> tuple[ImportPlan, bool]:
    """Save what the plan imports, all of it or nothing. The boolean says whether it did: not
    when the plan is no longer the one shown (`previewed`, its signature), nor when there is
    nothing to import. Raises FormError when a rate is missing."""
    with _import_lock:
        plan = plan_import(session, settings, text, choices)
        if plan.signature != previewed or not plan.to_import:
            return plan, False
        # First every rate: looking one up commits it to the cache.
        rates = _rates(session, fx_provider, settings, plan.to_import)
        try:
            for row in plan.to_import:
                session.add(_income(row, rates, file_name))
            session.commit()
        except Exception:
            session.rollback()
            raise
        return plan, True


def _rates(
    session: Session, provider: FxProvider, settings: Settings, rows: list[PlannedRow]
) -> dict[Key, FxQuote]:
    needed = set()
    for row in rows:
        needed.add((row.entry.currency, row.entry.pay_date))
        if row.is_reinvested and row.lot is None:
            needed.add((row.asset.currency, row.entry.pay_date))
    rates = {}
    for currency, day in sorted(needed):
        if currency == EUR:
            continue
        try:
            rates[currency, day] = get_rate_for_date(session, provider, settings, currency, day)
        except ProviderError:
            raise FormError(
                "form",
                t(
                    "Taux de change EUR/{currency} introuvable au {date} : rien n'a été importé. "
                    "Réessayez plus tard.",
                    currency=currency,
                    date=format_date(day),
                ),
            ) from None
    return rates


def _income(row: PlannedRow, rates: dict[Key, FxQuote], file_name: str) -> Income:
    entry = row.entry
    quote = rates.get((entry.currency, entry.pay_date))
    lot = row.lot
    if row.is_reinvested and lot is None:
        lot = _new_lot(row, rates)
    return Income(
        envelope=row.envelope,
        asset=row.asset,
        isin=entry.isin,
        title=entry.title,
        lot=lot,
        lot_created=lot is not None and row.lot is None,
        type=entry.type,
        pay_date=entry.pay_date,
        gross=entry.gross,
        withholding=entry.withholding,
        net=entry.net,
        currency=entry.currency,
        fx_rate=quote.rate if quote else None,
        fx_source=quote.source if quote else None,
        source=entry.source or file_name[:200],
    )


def _new_lot(row: PlannedRow, rates: dict[Key, FxQuote]) -> Transaction:
    """The shares received, at their price in the currency of the Asset."""
    entry, asset = row.entry, row.asset
    paid_in = rates.get((entry.currency, entry.pay_date))
    quoted_in = rates.get((asset.currency, entry.pay_date))
    price = entry.share_price
    if entry.currency != asset.currency:
        price = price / (paid_in.rate if paid_in else 1.0) * (quoted_in.rate if quoted_in else 1.0)
    return Transaction(
        asset=asset,
        envelope=row.envelope,
        type="buy",
        origin="drip",
        trade_date=entry.pay_date,
        quantity=entry.shares,
        unit_price=price,
        fees=0.0,
        fx_rate=quoted_in.rate if quoted_in else None,
        fx_source=quoted_in.source if quoted_in else None,
    )
