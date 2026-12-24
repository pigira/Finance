"""Sale form: sell from a Position, edit and delete a Sale."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.formatting import format_date, format_input_number, format_quantity
from app.models import Asset, Envelope, Transaction
from app.providers.base import quoted_currency_code
from app.schemas import SaleForm, french_errors
from app.services import history, sales
from app.services.errors import FormError
from app.timeutil import local_today
from app.web import (
    fx_field_context,
    get_settings,
    page_context,
    read_form,
    render,
    render_dashboard,
)

router = APIRouter()


# ---- pages -------------------------------------------------------------------


@router.get("/sales/new", response_class=HTMLResponse)
def new_sale_page(
    request: Request,
    asset_id: int,
    envelope_id: int,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    asset, envelope = _get_position_or_404(session, asset_id, envelope_id)
    values = {"trade_date": format_date(local_today(settings.display_timezone))}
    return _render_form(request, session, asset, envelope, values=values)


@router.get("/sales/{sale_id}/edit", response_class=HTMLResponse)
def edit_sale_page(
    request: Request, sale_id: int, session: Session = Depends(get_session)
) -> HTMLResponse:
    sale = _get_sale_or_404(session, sale_id)
    values = {
        "trade_date": format_date(sale.trade_date),
        "quantity": format_input_number(sale.quantity),
        "unit_price": format_input_number(sale.unit_price),
        "fees": format_input_number(sale.fees),
        "fx_rate": format_input_number(sale.fx_rate),
        "fx_source": sale.fx_source or "",
    }
    return _render_form(request, session, sale.asset, sale.envelope, values=values, sale=sale)


# ---- actions -----------------------------------------------------------------


@router.post("/sales", response_class=HTMLResponse)
def create_sale(
    request: Request,
    asset_id: int,
    envelope_id: int,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    asset, envelope = _get_position_or_404(session, asset_id, envelope_id)
    try:
        sales.create_sale(session, asset, envelope, _validate(data, settings))
    except (ValidationError, FormError) as exc:
        return _render_form(request, session, asset, envelope, values=data, errors=_messages(exc))
    return RedirectResponse("/", status_code=303)


@router.post("/sales/{sale_id}", response_class=HTMLResponse)
def update_sale(
    request: Request,
    sale_id: int,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    sale = _get_sale_or_404(session, sale_id)
    try:
        sales.update_sale(session, sale, _validate(data, settings))
    except (ValidationError, FormError) as exc:
        return _render_form(
            request,
            session,
            sale.asset,
            sale.envelope,
            values=data,
            errors=_messages(exc),
            sale=sale,
        )
    return RedirectResponse("/", status_code=303)


@router.delete("/sales/{sale_id}", response_class=HTMLResponse)
def delete_sale(
    request: Request, sale_id: int, session: Session = Depends(get_session)
) -> HTMLResponse:
    """HTMX: delete the Sale and answer with the refreshed portfolio fragment."""
    sale = _get_sale_or_404(session, sale_id)
    flash_error = None
    try:
        sales.delete_sale(session, sale)
    except FormError as exc:
        flash_error = exc.message
    return render_dashboard(request, session, flash_error)


# ---- helpers -----------------------------------------------------------------


def _validate(data: dict[str, str], settings: Settings) -> SaleForm:
    today = local_today(settings.display_timezone)
    return SaleForm.model_validate(data, context={"today": today})


def _messages(error: ValidationError | FormError) -> dict[str, str]:
    if isinstance(error, FormError):
        return {error.field: error.message}
    return french_errors(error)


def _get_sale_or_404(session: Session, sale_id: int) -> Transaction:
    sale = session.get(Transaction, sale_id)
    if sale is None or sale.type != "sell":
        raise HTTPException(status_code=404, detail="Vente introuvable")
    return sale


def _get_position_or_404(
    session: Session, asset_id: int, envelope_id: int
) -> tuple[Asset, Envelope]:
    """A Position closed meanwhile is accepted: the form then says that nothing is left."""
    asset = session.get(Asset, asset_id)
    envelope = session.get(Envelope, envelope_id)
    if asset is None or envelope is None or not history.open_quantities(asset, envelope):
        raise HTTPException(status_code=404, detail="Position introuvable")
    return asset, envelope


def _render_form(
    request: Request,
    session: Session,
    asset: Asset,
    envelope: Envelope,
    *,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    sale: Transaction | None = None,
) -> HTMLResponse:
    # Initial state of the Alpine component that drives the form (see app.js).
    form_state: dict[str, Any] = {
        "priceCurrency": asset.currency,
        "tradeDate": values.get("trade_date", ""),
        "quantity": values.get("quantity", ""),
        "unitPrice": values.get("unit_price", ""),
        "fees": values.get("fees", ""),
        "fxRate": values.get("fx_rate", ""),
        "fxSource": values.get("fx_source", ""),
        # The entry fee of the Envelope is for purchases only.
        "feeSchedule": {
            "orderPct": envelope.order_fee_pct or 0,
            "orderMinEur": envelope.order_fee_min_eur or 0,
            "entryPct": 0,
        },
        # Same rule as on the purchase form (see lots.py).
        "feesTyped": sale is not None
        or (values.get("fees", "") != "" and values.get("fees_suggested") != "1"),
        # The reminder "Position ouverte" follows the date typed in the form.
        "openQuantities": [
            {
                "from": day.isoformat(),
                "quantity": format_input_number(quantity),
                "label": format_quantity(quantity),
            }
            for day, quantity in history.open_quantities(asset, envelope, without=sale)
        ],
    }
    context = page_context(
        request,
        session,
        "portfolio",
        errors=errors or {},
        sale=sale,
        asset=asset,
        envelope=envelope,
        quoted_currency=quoted_currency_code(asset.currency, asset.price_scale),
        form_state=form_state,
        today_iso=local_today(request.app.state.settings.display_timezone).isoformat(),
        **fx_field_context({**values, "currency": asset.currency}, sale=True),
    )
    return render(request, "sale_form.html", context, status_code=422 if errors else 200)
