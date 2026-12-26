"""Income already recorded: listing it, deleting it, and giving it its Asset later."""

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.i18n import N_
from app.models import Asset, Envelope, Income, Transaction
from app.services import history

TYPE_LABELS = {
    "dividende": N_("Dividende"),
    "dividende_reinvesti": N_("Dividende réinvesti"),
    "interet": N_("Intérêts"),
    "indemnite": N_("Indemnité"),
}


def all_income(session: Session) -> list[Income]:
    """The most recent first."""
    statement = (
        select(Income)
        .options(joinedload(Income.asset), joinedload(Income.envelope), joinedload(Income.lot))
        .order_by(Income.pay_date.desc(), Income.id.desc())
    )
    return list(session.scalars(statement))


def delete_income(session: Session, income: Income) -> None:
    """The Lot the import created goes with it, unless a Sale needs it (FormError). A Lot
    that was only attached stays, and can be edited again."""
    lot = income.lot if income.lot_created else None
    if lot is not None:
        history.check_delete(session, lot)
    session.delete(income)
    session.flush()  # the Lot is referenced until then
    if lot is not None:
        session.delete(lot)
    session.commit()


def attach_to_asset(session: Session, asset: Asset, envelope: Envelope) -> None:
    """Once a purchase of `asset` is in `envelope`: the Income imported there before, whose
    ISIN was unknown, is about it. Not when several listings of that ISIN are held there:
    nothing says which one. The caller commits."""
    session.flush()
    held = select(Asset.id).where(
        Asset.isin == asset.isin,
        Asset.transactions.any(Transaction.is_lot & (Transaction.envelope_id == envelope.id)),
    )
    if len(session.scalars(held).all()) != 1:
        return
    waiting = select(Income).where(
        Income.envelope_id == envelope.id, Income.isin == asset.isin, Income.asset_id.is_(None)
    )
    for income in session.scalars(waiting):
        income.asset = asset
