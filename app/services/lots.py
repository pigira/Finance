"""Create, update and delete purchases ("lots") and the assets they belong to."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.i18n import name_key, t
from app.models import Asset, Envelope, Transaction
from app.schemas import LotForm
from app.services import backfill, expected, history, income, pricing
from app.services.errors import FormError


def find_asset(session: Session, isin: str, exchange: str) -> Asset | None:
    """An asset is identified by (isin, exchange)."""
    statement = select(Asset).where(Asset.isin == isin, Asset.exchange == exchange)
    return session.scalar(statement)


def all_assets(session: Session) -> list[Asset]:
    """Every known asset, including those without any lot left (for autocomplete)."""
    return sorted(
        session.scalars(select(Asset)), key=lambda asset: (name_key(asset.name), asset.id)
    )


def create_lot(session: Session, form: LotForm, settings: Settings) -> Transaction:
    """Add a purchase. The asset is created on first use and reused afterwards."""
    envelope = _get_envelope(session, form)
    asset = find_asset(session, form.isin, form.exchange)
    if asset is None:
        asset = Asset(
            isin=form.isin,
            exchange=form.exchange,
            currency=form.currency,
            price_scale=form.price_scale,
            name=form.name,
            asset_type=form.asset_type,
            ticker=form.ticker or None,
            manual_price=form.manual_price,
            ongoing_charges_pct=form.ongoing_charges_pct,
            espp_discount_pct=form.espp_discount_pct,
        )
        session.add(asset)
    else:
        if asset.currency != form.currency:
            message = other_currency_message(asset.exchange, asset.currency)
            raise FormError("currency", message)
        history.check_add(session, asset, envelope, form)
        _apply_asset_fields(session, asset, form, settings, is_new_lot=True)

    transaction = Transaction(asset=asset, type="buy")
    _apply_lot_fields(transaction, form, envelope)
    session.add(transaction)
    income.attach_to_asset(session, asset, envelope)
    session.commit()
    return transaction


def other_currency_message(exchange: str, currency: str) -> str:
    """Why a purchase in another currency than the one of its listing is refused."""
    if exchange:
        return t(
            "Cet ISIN existe déjà sur {exchange} en {currency}. "
            "Indiquez une autre place de cotation pour créer un actif distinct.",
            exchange=exchange,
            currency=currency,
        )
    return t(
        "Cet ISIN existe déjà sans place de cotation en {currency}. "
        "Indiquez une autre place de cotation pour créer un actif distinct.",
        currency=currency,
    )


def update_lot(
    session: Session, transaction: Transaction, form: LotForm, settings: Settings
) -> Transaction:
    """Edit a purchase. ISIN, exchange and currency of its asset are not editable."""
    _check_not_linked(transaction)
    envelope = _get_envelope(session, form, current=transaction.envelope)
    # Before anything is changed: _apply_asset_fields may commit.
    history.check_edit(session, transaction, envelope, form)
    _apply_asset_fields(session, transaction.asset, form, settings)
    _apply_lot_fields(transaction, form, envelope)
    income.attach_to_asset(session, transaction.asset, envelope)
    session.commit()
    return transaction


def delete_lot(session: Session, transaction: Transaction) -> None:
    """Delete a purchase. The asset row is kept even when this was its last lot:
    it simply disappears from the positions and stays available for autocomplete."""
    _check_not_linked(transaction)
    history.check_delete(session, transaction)
    session.delete(transaction)
    session.commit()


def correct_split(session: Session, transaction: Transaction, quantity: float) -> None:
    """The one change allowed on a linked Lot: another quantity for the same total cost, so
    that the price per share follows (as after a split)."""
    history.check_quantity(session, transaction, quantity)
    ratio = transaction.quantity / quantity
    transaction.quantity = quantity
    transaction.unit_price *= ratio
    if transaction.market_price is not None:
        transaction.market_price *= ratio
    session.commit()


def _check_not_linked(transaction: Transaction) -> None:
    if transaction.income is not None:
        raise FormError(
            "form",
            t(
                "Cet achat vient d'un dividende réinvesti : seule sa quantité peut être "
                "corrigée, et il se supprime depuis « Revenus »."
            ),
        )


def _get_envelope(session: Session, form: LotForm, current: Envelope | None = None) -> Envelope:
    """The envelope chosen in the form. `current` is the lot's envelope when it is edited."""
    envelope = session.get(Envelope, form.envelope_id)
    if envelope is None:
        raise FormError("envelope_id", t("Compte inconnu"))
    if envelope.opening_date is not None and form.trade_date < envelope.opening_date:
        if current is not None and current.id != envelope.id:
            # The lot is being moved: the envelope is what the user changed.
            raise FormError("envelope_id", t("Compte ouvert après la date de cet achat"))
        raise FormError("trade_date", t("Date antérieure à l'ouverture du compte"))
    return envelope


def _apply_lot_fields(transaction: Transaction, form: LotForm, envelope: Envelope) -> None:
    transaction.trade_date = form.trade_date
    transaction.quantity = form.quantity
    transaction.unit_price = form.unit_price
    transaction.origin = form.origin
    transaction.market_price = form.market_price
    transaction.fees = form.fees
    transaction.fx_rate = form.fx_rate
    transaction.fx_source = form.fx_source
    transaction.envelope = envelope


def _apply_asset_fields(
    session: Session,
    asset: Asset,
    form: LotForm,
    settings: Settings,
    is_new_lot: bool = False,
) -> None:
    """Update the editable attributes of an existing asset (shared by all its lots).

    `is_new_lot`: a new purchase typed without picking the known asset sends the
    optional fields empty; they must not erase the values already stored.
    """
    asset.name = form.name
    asset.asset_type = form.asset_type
    ticker = form.ticker or None
    if ticker != asset.ticker:
        # Both are about another listing.
        backfill.forget(session, asset)
        expected.forget(session, asset)
    asset.ticker = ticker
    if form.ongoing_charges_pct is not None or not is_new_lot:
        asset.ongoing_charges_pct = form.ongoing_charges_pct
    # Only an ESPP lot shows this field: the other origins leave it alone.
    if form.espp_discount_pct is not None or (form.origin == "espp" and not is_new_lot):
        asset.espp_discount_pct = form.espp_discount_pct

    becomes_manual = form.manual_price and not asset.manual_price
    asset.manual_price = form.manual_price
    if becomes_manual and asset.price_scale != 1.0:
        # Manual prices are typed in the major unit. Re-express the last quote
        # (e.g. 8250 pence) in that unit (82.50 pounds), as today's price.
        last_price = pricing.latest_prices(session).get(asset.id)
        scaled_price = last_price.price * asset.price_scale if last_price else None
        pricing.set_price_scale(session, asset, 1.0)
        if scaled_price is not None:
            pricing.set_manual_price(session, asset, scaled_price, settings)
