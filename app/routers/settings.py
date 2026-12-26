"""Paramètres: the settings page and its "Comptes" section (add, edit, delete envelopes)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.countries import country_choices
from app.db import get_session
from app.formatting import format_date, format_input_number
from app.i18n import t
from app.models import Asset, Envelope, Income, Transaction
from app.schemas import EnvelopeForm, form_errors
from app.services import envelopes
from app.services.errors import FormError
from app.timeutil import local_today
from app.web import (
    LANGUAGE_FIELD,
    get_fx_provider,
    get_price_provider,
    get_settings,
    page_context,
    read_form,
    remember_language,
    render,
)

router = APIRouter()


# ---- pages -------------------------------------------------------------------


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    return _render_settings(request, session)


@router.get("/settings/envelopes/new", response_class=HTMLResponse)
def new_envelope_page(
    request: Request, envelope_type: str = "cto", session: Session = Depends(get_session)
) -> HTMLResponse:
    """Empty form, prefilled with the defaults of the type (?envelope_type=pea...)."""
    if envelope_type not in envelopes.ENVELOPE_TYPE_LABELS:
        envelope_type = "cto"
    return _render_form(request, session, values=_default_values(envelope_type))


@router.get("/settings/envelopes/{envelope_id}/edit", response_class=HTMLResponse)
def edit_envelope_page(
    request: Request, envelope_id: int, session: Session = Depends(get_session)
) -> HTMLResponse:
    envelope = _get_envelope_or_404(session, envelope_id)
    return _render_form(request, session, values=_envelope_values(envelope), envelope=envelope)


# ---- actions -----------------------------------------------------------------


@router.post("/settings/language")
def choose_language(data: dict[str, str] = Depends(read_form)) -> RedirectResponse:
    """The Interface language, applied at once. An unknown one changes nothing."""
    # The fragment gives the focus back near the buttons.
    response = RedirectResponse("/settings#display", status_code=303)
    remember_language(response, data.get(LANGUAGE_FIELD))
    return response


@router.post("/settings/envelopes", response_class=HTMLResponse)
def create_envelope(
    request: Request,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    try:
        envelopes.create_envelope(session, _validate(data, settings))
    except ValidationError as exc:
        return _render_form(request, session, values=data, errors=form_errors(exc))
    except FormError as exc:
        session.rollback()
        return _render_form(request, session, values=data, errors={exc.field: exc.message})
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/envelopes/{envelope_id}", response_class=HTMLResponse)
def update_envelope(
    request: Request,
    envelope_id: int,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    envelope = _get_envelope_or_404(session, envelope_id)
    try:
        envelopes.update_envelope(session, envelope, _validate(data, settings))
    except ValidationError as exc:
        errors = form_errors(exc)
        return _render_form(request, session, values=data, errors=errors, envelope=envelope)
    except FormError as exc:
        session.rollback()
        errors = {exc.field: exc.message}
        return _render_form(request, session, values=data, errors=errors, envelope=envelope)
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/envelopes/{envelope_id}/defaults", response_class=HTMLResponse)
def reapply_defaults(
    request: Request,
    envelope_id: int,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
) -> HTMLResponse:
    """The "Réappliquer les valeurs par défaut" button: the form comes back as typed, with
    the exit tax of the type picked in it. Nothing is saved until "Enregistrer"."""
    envelope = _get_envelope_or_404(session, envelope_id)
    envelope_type = data.get("envelope_type", "")
    if envelope_type not in envelopes.ENVELOPE_TYPE_LABELS:
        envelope_type = envelope.envelope_type
    values = {**data, **_default_values(envelope_type)}
    return _render_form(request, session, values=values, envelope=envelope)


@router.post("/settings/envelopes/{envelope_id}/delete", response_class=HTMLResponse)
def delete_envelope(
    request: Request, envelope_id: int, session: Session = Depends(get_session)
) -> HTMLResponse:
    try:
        envelopes.delete_envelope(session, _get_envelope_or_404(session, envelope_id))
    except FormError as exc:
        session.rollback()
        return _render_settings(request, session, envelope_error=exc.message)
    return RedirectResponse("/settings", status_code=303)


# ---- helpers -----------------------------------------------------------------


def _validate(data: dict[str, str], settings: Settings) -> EnvelopeForm:
    """Validate the posted form; "today" is taken in the display time zone."""
    today = local_today(settings.display_timezone)
    return EnvelopeForm.model_validate(data, context={"today": today})


def _get_envelope_or_404(session: Session, envelope_id: int) -> Envelope:
    envelope = session.get(Envelope, envelope_id)
    if envelope is None:
        raise HTTPException(status_code=404, detail=t("Compte introuvable"))
    return envelope


def _envelope_values(envelope: Envelope) -> dict[str, str]:
    """Form values of an existing envelope (edit mode)."""
    return {
        "name": envelope.name,
        "envelope_type": envelope.envelope_type,
        "broker": envelope.broker or "",
        "country": envelope.country or "",
        "opening_date": format_date(envelope.opening_date) if envelope.opening_date else "",
        **{name: format_input_number(getattr(envelope, name)) for name in envelopes.COST_FIELDS},
    }


def _default_values(envelope_type: str) -> dict[str, str]:
    """Form values suggested by an envelope type: its exit tax (fees have no default)."""
    defaults = envelopes.default_exit_tax_fields(envelope_type)
    return {
        "envelope_type": envelope_type,
        **{name: format_input_number(value) for name, value in defaults.items()},
    }


def _render_settings(
    request: Request, session: Session, *, envelope_error: str | None = None
) -> HTMLResponse:
    """The settings page; `envelope_error` explains a refused change to the envelopes."""
    context = page_context(
        request,
        session,
        "settings",
        price_provider_name=get_price_provider(request).name,
        fx_provider_name=get_fx_provider(request).name,
        asset_count=session.scalar(select(func.count()).select_from(Asset)),
        lot_count=session.scalar(select(func.count(Transaction.id)).where(Transaction.is_lot)),
        sale_count=session.scalar(select(func.count(Transaction.id)).where(Transaction.is_sale)),
        income_count=session.scalar(select(func.count(Income.id))),
        envelopes=envelopes.all_envelopes(session),
        envelope_types=envelopes.ENVELOPE_TYPE_LABELS,
        effective_opening_date=envelopes.effective_opening_date,
        envelope_error=envelope_error,
    )
    return render(request, "settings.html", context, status_code=422 if envelope_error else 200)


def _render_form(
    request: Request,
    session: Session,
    *,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    envelope: Envelope | None = None,
) -> HTMLResponse:
    context = page_context(
        request,
        session,
        "settings",
        values=values,
        errors=errors or {},
        envelope=envelope,
        envelope_types=envelopes.ENVELOPE_TYPE_LABELS,
        countries=country_choices(),
        defaults_as_of=envelopes.DEFAULTS_AS_OF,
        tax_defaults={code: _default_values(code) for code in envelopes.ENVELOPE_TYPE_LABELS},
    )
    return render(request, "envelope_form.html", context, status_code=422 if errors else 200)
