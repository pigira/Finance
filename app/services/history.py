"""The history of a Position: its Lots and Sales, as calc.py replays them.

Everything about Sales is derived from it on every read (see docs/adr/0001): which Lots
are still open, and whether a change would leave a Sale without enough shares to sell.
"""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import calc
from app.calc import EUR
from app.formatting import format_date, format_quantity
from app.models import Asset, Envelope, Transaction
from app.schemas import LotForm, SaleForm
from app.services.errors import FormError


def replay(transactions: Iterable[Transaction], fallback_rate: float = 1.0) -> calc.Allocation:
    """Allocate the Sales of one Asset in one Envelope. Keys are transaction ids.

    A foreign transaction always has a rate (the forms require it). `fallback_rate`
    stands in for it should one be missing anyway.
    """
    in_entry_order = sorted(transactions, key=lambda transaction: transaction.id)
    return calc.allocate([_movement(row, fallback_rate) for row in in_entry_order])


def open_lots(asset: Asset, fallback_rate: float = 1.0) -> list[tuple[Transaction, calc.Lot]]:
    """The Lots of an Asset not sold in full, in every Envelope, oldest first, each with
    what is left of it."""
    by_envelope: dict[int, list[Transaction]] = {}
    for transaction in asset.transactions:
        by_envelope.setdefault(transaction.envelope_id, []).append(transaction)

    remaining: dict[object, calc.Lot] = {}
    for transactions in by_envelope.values():
        remaining.update(replay(transactions, fallback_rate).open_lots)
    lots = [(row, remaining[row.id]) for row in asset.transactions if row.id in remaining]
    return sorted(lots, key=lambda lot: (lot[0].trade_date, lot[0].id))


def check_change(
    session: Session,
    asset: Asset,
    *,
    current: Transaction | None = None,
    form: LotForm | SaleForm | None = None,
    envelope: Envelope | None = None,
) -> None:
    """Refuse a change that would make a Sale exceed the Open quantity at its date.

    `current` is the Lot or Sale edited or deleted (None: a new one), `form` and
    `envelope` what it becomes (None: deleted). The change is only simulated: call this
    before touching any object, so that a refusal leaves nothing to undo.
    """
    rows = session.scalars(
        select(Transaction).where(Transaction.asset_id == asset.id).order_by(Transaction.id)
    )
    # In order of entry. An edited row keeps its place, a new one comes last.
    changed_id = current.id if current is not None else None
    entries = {row.id: (row.envelope_id, _movement(row)) for row in rows}
    touched = set()
    if current is not None:
        touched.add(current.envelope_id)
    if form is None:
        entries.pop(changed_id, None)
    else:
        touched.add(envelope.id)
        entries[changed_id] = (envelope.id, _movement_of_form(changed_id, form))

    oversold: list[calc.Movement] = []
    for envelope_id in touched:
        history = [movement for owner_id, movement in entries.values() if owner_id == envelope_id]
        oversold += calc.allocate(history).oversold
    if not oversold:
        return

    first = min(oversold, key=lambda movement: movement.trade_date)
    if form is not None and first.key == changed_id:
        raise FormError("quantity", "Quantité supérieure à la position ouverte à cette date")
    raise FormError(
        "form",
        f"Modification refusée : la vente du {format_date(first.trade_date)} "
        f"(quantité {format_quantity(first.content.quantity)}) dépasserait "
        "la position ouverte à cette date",
    )


def _movement(transaction: Transaction, fallback_rate: float = 1.0) -> calc.Movement:
    is_foreign = transaction.asset.currency != EUR
    fx_rate = (transaction.fx_rate or fallback_rate) if is_foreign else 1.0
    content: calc.Lot | calc.Sale
    if transaction.type == "sell":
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
    """What the form would save, as far as the Open quantity goes: rates play no part."""
    kind = calc.Sale if isinstance(form, SaleForm) else calc.Lot
    return calc.Movement(key, form.trade_date, kind(form.quantity, form.unit_price, form.fees, 1.0))
