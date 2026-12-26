"""The history of a Position: its Lots and Sales, as calc.py replays them.

Everything about Sales is derived from it on every read (see docs/adr/0001): which Lots
are still open, and whether a change would leave a Sale without enough shares to sell.
"""

from collections.abc import Hashable, Iterable
from dataclasses import replace
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc
from app.calc import EUR
from app.formatting import format_date, format_quantity
from app.i18n import t
from app.models import Asset, Envelope, Transaction
from app.schemas import LotForm, SaleForm
from app.services.errors import FormError


def replay(transactions: Iterable[Transaction], fallback_rate: float = 1.0) -> calc.Allocation:
    """Allocate the Sales of one Asset in one Envelope. Keys are transaction ids.

    A foreign transaction always has a rate (the forms require it). `fallback_rate`
    stands in for it should one be missing anyway.
    """
    return calc.allocate(movements(transactions, fallback_rate))


def open_lots(asset: Asset, fallback_rate: float = 1.0) -> list[tuple[Transaction, calc.Lot]]:
    """The Lots of an Asset not sold in full, in every Envelope, oldest first, each with
    what is left of it."""
    remaining: dict[object, calc.Lot] = {}
    for allocation in _replay_envelopes(asset, fallback_rate):
        remaining.update(allocation.open_lots)
    lots = [(row, remaining[row.id]) for row in asset.transactions if row.id in remaining]
    return sorted(lots, key=lambda lot: (lot[0].trade_date, lot[0].id))


def sales(asset: Asset, fallback_rate: float = 1.0) -> list[tuple[Transaction, calc.SaleResult]]:
    """The Sales of an Asset, in every Envelope, each with what it realized."""
    realized: dict[object, calc.SaleResult] = {}
    for allocation in _replay_envelopes(asset, fallback_rate):
        realized.update(allocation.realized)
    return [(row, realized[row.id]) for row in asset.transactions if row.id in realized]


def _replay_envelopes(asset: Asset, fallback_rate: float) -> list[calc.Allocation]:
    """One allocation per Envelope: FIFO never crosses them."""
    by_envelope: dict[int, list[Transaction]] = {}
    for transaction in asset.transactions:
        by_envelope.setdefault(transaction.envelope_id, []).append(transaction)
    return [replay(transactions, fallback_rate) for transactions in by_envelope.values()]


def open_quantities(
    asset: Asset, envelope: Envelope, *, without: Transaction | None = None
) -> list[tuple[date, float]]:
    """The Open quantity of a Position from each date on which it changed, oldest first.
    `without`: a Sale being edited, which must not count as already sold."""
    rows = [
        row for row in asset.transactions if row.envelope_id == envelope.id and row is not without
    ]
    return calc.open_quantities(movements(rows))


# ---- checking a change ------------------------------------------------------------
#
# Every change to a Lot or a Sale is first simulated: it is refused (FormError) if a Sale
# would then exceed the Open quantity at its date. Call these before touching any object,
# so that a refusal leaves nothing to undo.

# The stored history of an Asset, in order of entry: id -> (Envelope id, movement).
_Entries = dict[int | None, tuple[int, calc.Movement]]
_NEW = None  # the key of a transaction that has no id yet


def check_add(session: Session, asset: Asset, envelope: Envelope, form: LotForm | SaleForm) -> None:
    """Before adding a Lot or a Sale of `asset` in `envelope`."""
    entries = _stored_entries(session, asset)
    entries[_NEW] = (envelope.id, _movement_of_form(_NEW, form))
    _refuse_oversold(entries, {envelope.id}, changed=_NEW)


def check_edit(
    session: Session, transaction: Transaction, envelope: Envelope, form: LotForm | SaleForm
) -> None:
    """Before `transaction` becomes what the form says, in `envelope` (another one than
    its own when a Lot is moved)."""
    entries = _stored_entries(session, transaction.asset)
    touched = {transaction.envelope_id, envelope.id}
    # Same key, so it keeps its place in the order of entry.
    entries[transaction.id] = (envelope.id, _movement_of_form(transaction.id, form))
    _refuse_oversold(entries, touched, changed=transaction.id)


def check_quantity(session: Session, transaction: Transaction, quantity: float) -> None:
    """Before only the quantity of a Lot changes."""
    entries = _stored_entries(session, transaction.asset)
    envelope_id, movement = entries[transaction.id]
    content = replace(movement.content, quantity=quantity)
    entries[transaction.id] = (envelope_id, replace(movement, content=content))
    _refuse_oversold(entries, {envelope_id}, changed=transaction.id)


def check_delete(session: Session, transaction: Transaction) -> None:
    """Before deleting a Lot or a Sale."""
    entries = _stored_entries(session, transaction.asset)
    del entries[transaction.id]
    _refuse_oversold(entries, {transaction.envelope_id}, changed=transaction.id)


def _stored_entries(session: Session, asset: Asset) -> _Entries:
    rows = session.scalars(
        select(Transaction).where(Transaction.asset_id == asset.id).order_by(Transaction.id)
    )
    return {row.id: (row.envelope_id, _movement(row)) for row in rows}


def _refuse_oversold(entries: _Entries, envelope_ids: set[int], changed: int | None) -> None:
    """Replay these Envelopes. `changed`: the key of what the user is changing, whose own
    excess is an error of its quantity field."""
    oversold: list[calc.Movement] = []
    for envelope_id in envelope_ids:
        history = [movement for owner_id, movement in entries.values() if owner_id == envelope_id]
        oversold += calc.allocate(history).oversold
    if not oversold:
        return

    raise oversold_error(oversold, changed)


def oversold_error(oversold: list[calc.Movement], changed: Hashable) -> FormError:
    """What to say of a change, of the movement `changed`, that leaves these Sales `oversold`."""
    first = min(oversold, key=lambda movement: movement.trade_date)
    if first.key == changed:
        return FormError("quantity", t("Quantité supérieure à la position ouverte à cette date"))
    day = format_date(first.trade_date)
    return FormError(
        "form",
        t(
            "Modification refusée : la vente du {date} (quantité {quantity}) "
            "dépasserait la position ouverte à cette date",
            date=day,
            quantity=format_quantity(first.content.quantity),
        ),
        private_message=t(
            "Modification refusée : la vente du {date} dépasserait la position ouverte "
            "à cette date",
            date=day,
        ),
    )


def movements(
    transactions: Iterable[Transaction], fallback_rate: float = 1.0
) -> list[calc.Movement]:
    """In order of entry, as calc.py expects them."""
    in_entry_order = sorted(transactions, key=lambda transaction: transaction.id)
    return [_movement(row, fallback_rate) for row in in_entry_order]


def _movement(transaction: Transaction, fallback_rate: float = 1.0) -> calc.Movement:
    is_foreign = transaction.asset.currency != EUR
    fx_rate = (transaction.fx_rate or fallback_rate) if is_foreign else 1.0
    content: calc.Lot | calc.Sale
    if transaction.is_sale:
        content = calc.Sale(
            quantity=transaction.quantity,
            unit_price=transaction.unit_price,
            fees=transaction.fees,
            fx_rate=fx_rate,
        )
    else:
        content = calc.Lot(
            quantity=transaction.quantity,
            unit_price=transaction.unit_price,
            fees=transaction.fees,
            fx_rate_buy=fx_rate,
            market_price=transaction.market_price,
        )
    return calc.Movement(transaction.id, transaction.trade_date, content)


def _movement_of_form(key: int | None, form: LotForm | SaleForm) -> calc.Movement:
    return movement_of_form(key, form, calc.Sale if isinstance(form, SaleForm) else calc.Lot)


def movement_of_form(
    key: Hashable, form: LotForm | SaleForm, kind: type[calc.Lot] | type[calc.Sale]
) -> calc.Movement:
    """What the form would save, as far as the Open quantity goes: rates play no part."""
    return calc.Movement(key, form.trade_date, kind(form.quantity, form.unit_price, form.fees, 1.0))
