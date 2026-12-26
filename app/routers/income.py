"""Income ("Revenus"): importing a CSV file after a preview, and deleting a row."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.i18n import t
from app.models import Income
from app.providers.base import FxProvider, PriceProvider
from app.routers.imports import why_not_done
from app.services import envelopes, income, income_import, pricing
from app.services.errors import FormError
from app.services.income_file import COLUMNS
from app.services.income_import import ImportPlan, plan_import, run_import
from app.web import (
    get_fx_provider,
    get_price_provider,
    get_settings,
    int_or_none,
    is_private,
    page_context,
    posted_file,
    read_form,
    read_upload,
    render,
    render_current_content,
)

router = APIRouter()


@router.get("/income/import", response_class=HTMLResponse)
def import_page(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    """Choose a file. `?imported=17`: what the import that led here has just done."""
    imported = int_or_none(request.query_params.get("imported"))
    return _render_upload(request, session, imported=imported)


@router.post("/income/preview", response_class=HTMLResponse)
def preview(
    request: Request,
    upload: tuple[str, bytes] | None = Depends(read_upload),
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """What the file would import. Sent again by the preview itself, whose form holds the
    content of the file and the choices made so far. Writes nothing."""
    try:
        data = posted_file(upload, data)
        plan = plan_import(session, settings, data["content"], data)
    except FormError as exc:
        return _render_upload(request, session, error=exc.message)
    return _render_preview(request, session, plan, data)


@router.post("/income/import", response_class=HTMLResponse)
def confirm_import(
    request: Request,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    price_provider: PriceProvider = Depends(get_price_provider),
    fx_provider: FxProvider = Depends(get_fx_provider),
):
    text = data.get("content", "")
    try:
        plan, is_done = run_import(
            session,
            fx_provider,
            settings,
            text,
            data,
            previewed=data.get("signature", ""),
            file_name=data.get("file_name", ""),
        )
    except FormError as exc:
        if exc.field == "file":
            return _render_upload(request, session, error=exc.message)
        plan = plan_import(session, settings, text, data)
        return _render_preview(request, session, plan, data, error=exc.message)
    if not is_done:
        error = why_not_done(plan, data.get("signature", ""))
        return _render_preview(request, session, plan, data, error=error)

    if any(row.is_reinvested for row in plan.to_import):
        # A new Lot may open again a Position whose price was no longer refreshed.
        pricing.refresh_all(session, price_provider, fx_provider, settings)
    return RedirectResponse(f"/income/import?imported={len(plan.to_import)}", status_code=303)


@router.delete("/income/{income_id}", response_class=HTMLResponse)
def delete_income(
    request: Request, income_id: int, session: Session = Depends(get_session)
) -> Response:
    """HTMX: delete the row and answer with the page it was asked from."""
    row = session.get(Income, income_id)
    if row is None:
        raise HTTPException(status_code=404, detail=t("Revenu introuvable"))
    flash_error = None
    try:
        income.delete_income(session, row)
    except FormError as exc:
        flash_error = exc.private_message if is_private(request) else exc.message
    return render_current_content(request, session, flash_error)


# ---- helpers -----------------------------------------------------------------


def _render_upload(
    request: Request,
    session: Session,
    *,
    error: str | None = None,
    imported: int | None = None,
) -> HTMLResponse:
    context = page_context(
        request, session, "settings", error=error, imported=imported, columns=COLUMNS
    )
    return render(request, "income_import.html", context, status_code=422 if error else 200)


def _render_preview(
    request: Request,
    session: Session,
    plan: ImportPlan,
    data: dict[str, str],
    error: str | None = None,
) -> HTMLResponse:
    context: dict[str, Any] = page_context(
        request,
        session,
        "settings",
        import_url="/income/import",
        preview_url="/income/preview",
        plan=plan,
        content=data["content"],
        file_name=data.get("file_name", ""),
        error=error,
        envelopes=envelopes.all_envelopes(session),
        names=income_import,
    )
    return render(request, "income_preview.html", context, status_code=422 if error else 200)
