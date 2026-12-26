"""Importing purchases and Sales: what each row of the file would become (the plan, shown as a
preview, which writes nothing), then saving it. Works like income_import.py.

An Asset already known keeps its properties: the file only describes the new ones.
"""

import hashlib
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from itertools import accumulate
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app import calc
from app.calc import EUR
from app.config import Settings
from app.i18n import t
from app.models import Asset, Envelope, PriceHistory, Transaction
from app.providers.base import FxProvider, FxQuote
from app.services import history, income, lots, pricing, transaction_file
from app.services.csv_file import FileRow
from app.services.fx import rates_for_import
from app.services.transaction_file import TransactionEntry
from app.timeutil import local_today, utc_now

# What becomes of a row.
NEW = "new"
DUPLICATE = "duplicate"  # the same as another row of the file: imported only if ticked
KNOWN = "known"  # the same as a stored transaction: imported only if ticked
BLOCKED = "blocked"  # its Envelope does not exist
REFUSED = "refused"  # invalid, or a Sale above the Open quantity

ACCEPT_CHOICE = "accept:"  # + line, present when ticked: name of a choice in the preview page

Key = tuple[object, ...]
Listing = tuple[str, str]  # ISIN and exchange


@dataclass
class PlannedRow:
    row: FileRow[TransactionEntry]
    status: str
    envelope: Envelope | None = None
    asset: Asset | None = None  # None: created by the import
    reason: str | None = None  # why it is blocked or refused
    warnings: list[str] = field(default_factory=list)
    stored_copies: int = 0
    is_copy: bool = False  # it can be ticked, and still is one once refused for being in excess
    is_accepted: bool = False  # a copy that is ticked

    @property
    def entry(self) -> TransactionEntry | None:
        return self.row.entry

    @property
    def will_be_imported(self) -> bool:
        return self.status == NEW or (self.status in (DUPLICATE, KNOWN) and self.is_accepted)


@dataclass
class ImportPlan:
    rows: list[PlannedRow]

    def of_status(self, status: str) -> list[PlannedRow]:
        return [row for row in self.rows if row.status == status]

    @property
    def to_import(self) -> list[PlannedRow]:
        return [row for row in self.rows if row.will_be_imported]

    @property
    def signature(self) -> str:
        """Changes with anything that was shown, except what is ticked: that needs no second
        look, unless it changes what becomes of another row. The copies already stored count,
        so that the same confirmation sent twice does not add a ticked row twice."""
        shown = [
            (
                row.row.line,
                row.status,
                row.envelope and row.envelope.id,
                row.asset and row.asset.id,
                row.stored_copies,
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
    file_rows = transaction_file.read(text, local_today(settings.display_timezone))
    envelopes = {envelope.name: envelope for envelope in session.scalars(select(Envelope))}
    assets = {(asset.isin, asset.exchange): asset for asset in session.scalars(select(Asset))}
    # The currency of each listing: as stored, or that of its first valid purchase in the file.
    currencies = {listing: asset.currency for listing, asset in assets.items()}
    for entry in (row.entry for row in file_rows):
        if entry is None or entry.is_sale:
            continue
        envelope = envelopes.get(entry.envelope_name)
        if envelope is not None and not _is_before_opening(entry, envelope):
            currencies.setdefault(entry.listing, entry.form.currency)
    stored = Counter(
        _key_of_stored(row)
        for row in session.scalars(select(Transaction).options(joinedload(Transaction.asset)))
    )
    seen: Counter[Key] = Counter()
    ids: dict[Key, set[str]] = defaultdict(set)

    planned = []
    for row in file_rows:
        entry = row.entry
        if entry is None:
            planned.append(PlannedRow(row, REFUSED, reason=row.error))
            continue
        envelope = envelopes.get(entry.envelope_name)
        if envelope is None:
            reason = t("Compte inconnu : « {name} »", name=entry.envelope_name)
            planned.append(PlannedRow(row, BLOCKED, reason=reason))
            continue
        plan = PlannedRow(row, NEW, envelope, assets.get(entry.listing))
        planned.append(plan)
        plan.reason = _why_refused(entry, envelope, currencies)
        if plan.reason is not None:
            plan.status = REFUSED
            continue

        # The first copies are those already stored. Then only the first of all is new, unless
        # each has its own id: an export of two orders that happen to be the same.
        key = _key(envelope.id, entry)
        rank = seen[key]
        seen[key] += 1
        plan.stored_copies = stored[key]
        if rank < stored[key]:
            plan.status = KNOWN
        elif rank > 0 and (not entry.transaction_id or entry.transaction_id in ids[key]):
            plan.status = DUPLICATE
        ids[key].add(entry.transaction_id)
        plan.is_copy = plan.status != NEW
        plan.is_accepted = f"{ACCEPT_CHOICE}{row.line}" in choices
        plan.warnings = _warnings(plan, currencies)
    _refuse_oversold(planned)
    return ImportPlan(planned)


def _key(envelope_id: int, entry: TransactionEntry) -> Key:
    """Two rows with the same key are copies of each other. The FX rate does not count: it may
    be left empty in the file."""
    form = entry.form
    origin = None if entry.is_sale else form.origin
    trade = (form.trade_date, form.quantity, form.unit_price, form.fees)
    return (envelope_id, *entry.listing, origin, *_rounded(*trade))


def _key_of_stored(row: Transaction) -> Key:
    origin = None if row.is_sale else row.origin
    trade = (row.trade_date, row.quantity, row.unit_price, row.fees)
    return (row.envelope_id, row.asset.isin, row.asset.exchange, origin, *_rounded(*trade))


def _rounded(day: date, *numbers: float) -> Key:
    """A spreadsheet drops the last digits of a number."""
    return (day, *(round(number, 8) for number in numbers))


def _is_before_opening(entry: TransactionEntry, envelope: Envelope) -> bool:
    """A purchase dated before its Envelope was opened."""
    opened_on = envelope.opening_date
    return not entry.is_sale and opened_on is not None and entry.form.trade_date < opened_on


def _why_refused(
    entry: TransactionEntry, envelope: Envelope, currencies: dict[Listing, str]
) -> str | None:
    form = entry.form
    if _is_before_opening(entry, envelope):
        return t("Date antérieure à l'ouverture du compte")
    currency = currencies.get(entry.listing, form.currency)
    if currency != form.currency:
        return lots.other_currency_message(form.exchange, currency)
    return None


def _warnings(plan: PlannedRow, currencies: dict[Listing, str]) -> list[str]:
    isin, exchange = plan.entry.listing
    others = [other for other in currencies if other[0] == isin and other[1] != exchange]
    if plan.asset is None and others:
        return [
            t("Cet ISIN est déjà connu sur une autre place de cotation : un autre actif sera créé")
        ]
    return []


def _refuse_oversold(planned: list[PlannedRow]) -> None:
    """Refuse the Sales that would exceed the Open quantity at their date, or make a stored one
    exceed it. The rows to import are judged together with what is stored."""
    positions: dict[tuple[Listing, int], list[PlannedRow]] = defaultdict(list)
    for row in planned:
        if row.will_be_imported:
            positions[row.entry.listing, row.envelope.id].append(row)
    for (_, envelope_id), rows in positions.items():
        sales = [row for row in rows if row.entry.is_sale]
        if not sales:
            continue
        asset = rows[0].asset
        stored = [
            transaction
            for transaction in (asset.transactions if asset else [])
            if transaction.envelope_id == envelope_id
        ]
        lots = [_movement(row) for row in rows if not row.entry.is_sale]
        room = _Room(history.movements(stored) + lots)
        # One by one, the oldest first: only those in excess are refused.
        for row in sorted(sales, key=lambda row: row.entry.form.trade_date):
            movement = _movement(row)
            oversold = room.sell(movement)
            if oversold is not None:
                row.status = REFUSED
                error = history.oversold_error([oversold], movement.key)
                row.reason = error.private_message


class _Room:
    """What can still be sold of a Position, whose Sales are added the oldest first. The same
    answer as calc.allocate, without replaying the whole Position for each of them."""

    def __init__(self, movements: list[calc.Movement]) -> None:
        self._movements = calc.in_fifo_order(movements)
        self._days = [movement.trade_date for movement in self._movements]
        self._held: list[float] = []  # after each movement
        held = 0.0
        for movement in self._movements:
            quantity = movement.content.quantity
            held += quantity if isinstance(movement.content, calc.Lot) else -quantity
            if abs(held) <= calc.QUANTITY_TOLERANCE:
                held = 0.0  # drops float residues
            self._held.append(held)
        # The least that is held from each movement on.
        self._least = list(accumulate(reversed(self._held), min))[::-1]
        self._sold = 0.0  # by the Sales added so far: none is later than the next one

    def sell(self, sale: calc.Movement) -> calc.Movement | None:
        """Add this Sale; or, when there is not enough for it, the first Sale left without
        enough shares: this one, or a stored one that comes after it."""
        needed = self._sold + sale.content.quantity - calc.QUANTITY_TOLERANCE
        after = bisect_right(self._days, sale.trade_date)
        held = self._held[after - 1] if after else 0.0
        if held < needed:
            return sale
        if after < len(self._least) and self._least[after] < needed:
            later = range(after, len(self._held))
            return self._movements[next(n for n in later if self._held[n] < needed)]
        self._sold += sale.content.quantity
        return None


def _movement(row: PlannedRow) -> calc.Movement:
    kind = calc.Sale if row.entry.is_sale else calc.Lot
    return history.movement_of_form(("line", row.row.line), row.entry.form, kind)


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
) -> tuple[ImportPlan, bool]:
    """Save what the plan imports, all of it or nothing. The boolean says whether it did: not
    when the plan is no longer the one shown (`previewed`, its signature), nor when there is
    nothing to import. Raises FormError when a rate is missing."""
    with _import_lock:
        plan = plan_import(session, settings, text, choices)
        if plan.signature != previewed or not plan.to_import:
            return plan, False
        needed = {
            (row.entry.form.currency, row.entry.form.trade_date)
            for row in plan.to_import
            if row.entry.needs_rate
        }
        # First every rate: looking one up commits it to the cache.
        rates = rates_for_import(session, fx_provider, settings, needed)
        try:
            _save(session, plan, rates)
            session.commit()
        except Exception:
            session.rollback()
            raise
        return plan, True


def _save(
    session: Session,
    plan: ImportPlan,
    rates: dict[tuple[str, date], FxQuote],
) -> None:
    rows = plan.to_import
    created = _create_assets(session, rows)
    _store_typed_prices(session, plan, created)
    # In the order of the file, which breaks the ties of a day.
    for row in rows:
        asset = row.asset or created[row.entry.listing]
        session.add(_transaction(row, asset, rates))
    positions = {
        (asset.id, row.envelope.id): (asset, row.envelope)
        for row in rows
        if not row.entry.is_sale
        for asset in [row.asset or created[row.entry.listing]]
    }
    for asset, envelope in positions.values():
        income.attach_to_asset(session, asset, envelope)


def _create_assets(session: Session, rows: list[PlannedRow]) -> dict[Listing, Asset]:
    """The new Assets, each described by its first row with a ticker, or by its first row; what
    that one leaves empty may be on another."""
    by_listing: dict[Listing, list[TransactionEntry]] = defaultdict(list)
    for row in rows:
        if row.asset is None:
            by_listing[row.entry.listing].append(row.entry)
    created = {}
    for listing, entries in by_listing.items():
        form = next((entry.form for entry in entries if entry.form.ticker), entries[0].form)
        charges = (entry.form.ongoing_charges_pct for entry in entries)
        discounts = (entry.espp_discount_pct for entry in entries)
        asset = Asset(
            isin=form.isin,
            exchange=form.exchange,
            currency=form.currency,
            price_scale=form.price_scale,
            name=form.name,
            asset_type=form.asset_type,
            ticker=form.ticker or None,
            manual_price=form.manual_price,
            ongoing_charges_pct=_first(charges),
            espp_discount_pct=_first(discounts),
        )
        session.add(asset)
        created[listing] = asset
    session.flush()  # the prices need the ids
    return created


def _store_typed_prices(session: Session, plan: ImportPlan, created: dict[Listing, Asset]) -> None:
    """The typed prices of the Assets the import is about. An export writes them on a single row,
    which may itself be left out: they are read from every valid one. A known Asset only gains
    the days it lacks."""
    assets = created | {row.entry.listing: row.asset for row in plan.to_import if row.asset}
    typed: dict[Listing, dict[date, float]] = defaultdict(dict)
    for entry in (row.entry for row in plan.rows):
        if entry is not None and entry.typed_prices:
            typed[entry.listing].update(entry.typed_prices)
    for listing, asset in assets.items():
        if not asset.manual_price or listing not in typed:
            continue
        of_asset = select(PriceHistory.price_date).where(PriceHistory.asset_id == asset.id)
        known_days = set(session.scalars(of_asset))
        for day, price in typed[listing].items():
            if day not in known_days:
                raw_price = price / asset.price_scale
                pricing.store_price(session, asset.id, day, raw_price, "manual", utc_now())


def _first(values):
    """The first one that is filled in."""
    return next((value for value in values if value is not None), None)


def _transaction(
    row: PlannedRow, asset: Asset, rates: dict[tuple[str, date], FxQuote]
) -> Transaction:
    form = row.entry.form
    rate, source = form.fx_rate, form.fx_source
    if row.entry.needs_rate:
        quote = rates[form.currency, form.trade_date]
        rate, source = quote.rate, quote.source
    return Transaction(
        asset=asset,
        envelope=row.envelope,
        type="sell" if row.entry.is_sale else "buy",
        origin=form.origin,
        trade_date=form.trade_date,
        quantity=form.quantity,
        unit_price=form.unit_price,
        market_price=form.market_price,
        fees=form.fees,
        fx_rate=None if asset.currency == EUR else rate,
        fx_source=None if asset.currency == EUR else source,
    )
