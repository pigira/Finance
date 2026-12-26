"""Importing Envelopes, purchases and Sales from a CSV file, after a preview, and the templates
of every import. Income has its own pages: income.py."""

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.i18n import t
from app.providers.base import FxProvider, PriceProvider
from app.services import envelope_import, pricing, transaction_import
from app.services.errors import FormError
from app.services.import_templates import (
    envelopes_template,
    income_template,
    transactions_template,
)
from app.web import (
    csv_response,
    get_fx_provider,
    get_price_provider,
    get_settings,
    int_or_none,
    page_context,
    posted_file,
    read_form,
    read_upload,
    render,
)

router = APIRouter()


# ---- the templates ---------------------------------------------------------------


@router.get("/import/transactions/template.csv")
def download_transactions_template() -> Response:
    return csv_response("modele-achats-ventes.csv", transactions_template())


@router.get("/import/envelopes/template.csv")
def download_envelopes_template() -> Response:
    return csv_response("modele-comptes.csv", envelopes_template())


@router.get("/income/import/template.csv")
def download_income_template() -> Response:
    return csv_response("modele-dividendes.csv", income_template())


# ---- Envelopes -------------------------------------------------------------------


@router.get("/import/envelopes", response_class=HTMLResponse)
def envelopes_page(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    """Choose a file. `?imported=3`: what the import that led here has just done."""
    return _render_upload(request, session, "envelopes")


@router.post("/import/envelopes/preview", response_class=HTMLResponse)
def preview_envelopes(
    request: Request,
    upload: tuple[str, bytes] | None = Depends(read_upload),
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """What the file would import. Writes nothing."""
    try:
        data = posted_file(upload, data)
        plan = envelope_import.plan_import(session, settings, data["content"])
    except FormError as exc:
        return _render_upload(request, session, "envelopes", error=exc.message)
    return _render_preview(request, session, "envelopes", plan, data)


@router.post("/import/envelopes", response_class=HTMLResponse)
def import_envelopes(
    request: Request,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    signature = data.get("signature", "")
    try:
        plan, is_done = envelope_import.run_import(
            session, settings, data.get("content", ""), previewed=signature
        )
    except FormError as exc:
        return _render_upload(request, session, "envelopes", error=exc.message)
    if not is_done:
        error = why_not_done(plan, signature)
        return _render_preview(request, session, "envelopes", plan, data, error=error)
    return RedirectResponse(f"/import/envelopes?imported={len(plan.to_import)}", status_code=303)


# ---- purchases and Sales ---------------------------------------------------------


@router.get("/import/transactions", response_class=HTMLResponse)
def transactions_page(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    return _render_upload(request, session, "transactions")


@router.post("/import/transactions/preview", response_class=HTMLResponse)
def preview_transactions(
    request: Request,
    upload: tuple[str, bytes] | None = Depends(read_upload),
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """What the file would import. Sent again by the preview itself, with what was ticked."""
    try:
        data = posted_file(upload, data)
        plan = transaction_import.plan_import(session, settings, data["content"], data)
    except FormError as exc:
        return _render_upload(request, session, "transactions", error=exc.message)
    return _render_preview(request, session, "transactions", plan, data)


@router.post("/import/transactions", response_class=HTMLResponse)
def import_transactions(
    request: Request,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    price_provider: PriceProvider = Depends(get_price_provider),
    fx_provider: FxProvider = Depends(get_fx_provider),
):
    text, signature = data.get("content", ""), data.get("signature", "")
    try:
        plan, is_done = transaction_import.run_import(
            session, fx_provider, settings, text, data, previewed=signature
        )
    except FormError as exc:
        if exc.field == "file":
            return _render_upload(request, session, "transactions", error=exc.message)
        plan = transaction_import.plan_import(session, settings, text, data)
        return _render_preview(request, session, "transactions", plan, data, error=exc.message)
    if not is_done:
        error = why_not_done(plan, signature)
        return _render_preview(request, session, "transactions", plan, data, error=error)

    # The prices of the new Assets, as after a purchase typed by hand.
    pricing.refresh_all(session, price_provider, fx_provider, settings)
    return RedirectResponse(f"/import/transactions?imported={len(plan.to_import)}", status_code=303)


# ---- helpers -----------------------------------------------------------------


def why_not_done(plan: Any, signature: str) -> str:
    """After a confirmation that imported nothing. `signature`: of the preview confirmed."""
    if plan.signature == signature:
        return t("Aucune ligne à importer.")
    return t("L'aperçu a changé : vérifiez-le, puis importez.")


def _render_upload(
    request: Request, session: Session, kind: str, *, error: str | None = None
) -> HTMLResponse:
    imported = None if error else int_or_none(request.query_params.get("imported"))
    context = page_context(request, session, "settings", error=error, imported=imported)
    return render(request, f"{kind}_import.html", context, status_code=422 if error else 200)


def _render_preview(
    request: Request,
    session: Session,
    kind: str,
    plan: Any,
    data: dict[str, str],
    error: str | None = None,
) -> HTMLResponse:
    context = page_context(
        request,
        session,
        "settings",
        import_url=f"/import/{kind}",
        preview_url=f"/import/{kind}/preview",
        plan=plan,
        content=data["content"],
        file_name=data.get("file_name", ""),
        error=error,
    )
    return render(request, f"{kind}_preview.html", context, status_code=422 if error else 200)
