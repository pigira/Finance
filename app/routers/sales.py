"""Sale form: sell from a Position, edit and delete a Sale."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.formatting import format_date, format_input_number, format_quantity
from app.i18n import t
from app.models import Asset, Envelope, Transaction
from app.providers.base import quoted_currency_code
from app.schemas import SaleForm, form_errors
from app.services import history, sales
from app.services.errors import FormError
from app.timeutil import local_today
from app.web import (
    fee_schedule,
    from_asset,
    fx_field_context,
    get_settings,
    is_private,
    page_context,
    read_form,
    redirect_after_save,
    render,
    render_current_content,
    trade_form_state,
    trade_values,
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
    return _render_form(
        request, session, sale.asset, sale.envelope, values=trade_values(sale), sale=sale
    )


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
    return redirect_after_save(request, asset)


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
    return redirect_after_save(request, sale.asset)


@router.delete("/sales/{sale_id}", response_class=HTMLResponse)
def delete_sale(
    request: Request, sale_id: int, session: Session = Depends(get_session)
) -> Response:
    """HTMX: delete the Sale and answer with the page it was asked from."""
    sale = _get_sale_or_404(session, sale_id)
    flash_error = None
    try:
        sales.delete_sale(session, sale)
    except FormError as exc:
        flash_error = exc.private_message if is_private(request) else exc.message
    return render_current_content(request, session, flash_error)


# ---- helpers -----------------------------------------------------------------


def _validate(data: dict[str, str], settings: Settings) -> SaleForm:
    today = local_today(settings.display_timezone)
    return SaleForm.model_validate(data, context={"today": today})


def _messages(error: ValidationError | FormError) -> dict[str, str]:
    if isinstance(error, FormError):
        return {error.field: error.message}
    return form_errors(error)


def _get_sale_or_404(session: Session, sale_id: int) -> Transaction:
    sale = session.get(Transaction, sale_id)
    if sale is None or not sale.is_sale:
        raise HTTPException(status_code=404, detail=t("Vente introuvable"))
    return sale


def _get_position_or_404(
    session: Session, asset_id: int, envelope_id: int
) -> tuple[Asset, Envelope]:
    """A Position closed meanwhile is accepted: the form then says that nothing is left."""
    asset = session.get(Asset, asset_id)
    envelope = session.get(Envelope, envelope_id)
    if asset is None or envelope is None or not history.open_quantities(asset, envelope):
        raise HTTPException(status_code=404, detail=t("Position introuvable"))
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
        **trade_form_state(values, is_new=sale is None),
        "priceCurrency": asset.currency,
        "feeSchedule": fee_schedule(envelope, sale=True),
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
        from_asset=from_asset(request),
        sale=sale,
        asset=asset,
        envelope=envelope,
        quoted_currency=quoted_currency_code(asset.currency, asset.price_scale),
        form_state=form_state,
        today_iso=local_today(request.app.state.settings.display_timezone).isoformat(),
        **fx_field_context({**values, "currency": asset.currency}, sale=True),
    )
    return render(request, "sale_form.html", context, status_code=422 if errors else 200)
