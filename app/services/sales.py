"""Create, update and delete Sales. A Sale belongs to the Position it is sold from: its
Asset and its Envelope never change."""

from sqlalchemy.orm import Session

from app.calc import EUR
from app.models import Asset, Envelope, Transaction
from app.schemas import PROVIDER_FX_SOURCES, SaleForm
from app.services import history
from app.services.errors import FormError


def create_sale(session: Session, asset: Asset, envelope: Envelope, form: SaleForm) -> Transaction:
    """Sell from the Position of `asset` in `envelope`."""
    _check_fx_rate(asset, form)
    history.check_change(session, asset, form=form, envelope=envelope)
    sale = Transaction(asset=asset, envelope=envelope, type="sell")
    _apply_fields(sale, form)
    session.add(sale)
    session.commit()
    return sale


def update_sale(session: Session, sale: Transaction, form: SaleForm) -> Transaction:
    """Edit the date, quantity, price, fees or FX rate of a Sale."""
    _check_fx_rate(sale.asset, form)
    history.check_change(session, sale.asset, current=sale, form=form, envelope=sale.envelope)
    _apply_fields(sale, form)
    session.commit()
    return sale


def delete_sale(session: Session, sale: Transaction) -> None:
    """Delete a Sale: the Lots it consumed are open again."""
    history.check_change(session, sale.asset, current=sale)
    session.delete(sale)
    session.commit()


def _check_fx_rate(asset: Asset, form: SaleForm) -> None:
    if asset.currency != EUR and (form.fx_rate is None or form.fx_rate <= 0):
        raise FormError("fx_rate", f"Taux de change EUR/{asset.currency} requis")


def _apply_fields(sale: Transaction, form: SaleForm) -> None:
    sale.trade_date = form.trade_date
    sale.quantity = form.quantity
    sale.unit_price = form.unit_price
    sale.fees = form.fees
    if sale.asset.currency == EUR:
        sale.fx_rate = None
        sale.fx_source = None
    else:
        sale.fx_rate = form.fx_rate
        sale.fx_source = form.fx_source if form.fx_source in PROVIDER_FX_SOURCES else "manual"
