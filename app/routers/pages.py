"""Full pages: dashboard, page of an Asset, CSV export. Paramètres lives in settings.py."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.services import dividends_page
from app.services.export import envelopes_csv, income_csv, transactions_csv
from app.timeutil import local_today
from app.web import asset_content, get_settings, int_or_none, page_context, render, view_of

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def portfolio_page(
    request: Request,
    session: Session = Depends(get_session),
) -> HTMLResponse:
    """The parameters say what is selected: see `dashboard_url`."""
    view = view_of(request, session, request.query_params)
    return render(request, "portfolio.html", page_context(request, session, "portfolio", view=view))


@router.get("/assets/{asset_id}", response_class=HTMLResponse)
def asset_page(
    request: Request, asset_id: str, session: Session = Depends(get_session)
) -> HTMLResponse:
    """ "La fiche": everything about one Asset, even sold in full. `asset_id` is a text, so
    that a malformed one gives the same 404 page as an unknown one."""
    content = asset_content(request, session, asset_id)
    if content is None:
        context = page_context(request, session, "portfolio")
        return render(request, "asset_missing.html", context, status_code=404)
    return render(request, "asset.html", page_context(request, session, "portfolio", **content))


@router.get("/dividendes", response_class=HTMLResponse)
def dividends(
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """What was received and what is expected. The parameters are the filters of the history."""
    query = request.query_params
    view = dividends_page.build(
        session,
        settings,
        envelope_id=int_or_none(query.get("envelope")),
        asset_id=int_or_none(query.get("asset")),
        year=int_or_none(query.get("year")),
    )
    return render(request, "dividends.html", page_context(request, session, "dividends", view=view))


@router.get("/export/transactions.csv")
def export_transactions(
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return _csv_download("transactions", transactions_csv(session), settings)


@router.get("/export/envelopes.csv")
def export_envelopes(
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return _csv_download("comptes", envelopes_csv(session), settings)


@router.get("/export/income.csv")
def export_income(
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    return _csv_download("revenus", income_csv(session), settings)


def _csv_download(name: str, content: str, settings: Settings) -> Response:
    """A CSV file to save, dated with today's date: "transactions-2026-11-21.csv"."""
    filename = f"{name}-{local_today(settings.display_timezone).isoformat()}.csv"
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
