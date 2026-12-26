"""The "Fiscalité" page: the Tax report of a country and a year, its printable version, its CSV
and the details the owner may add."""

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import get_session
from app.formatting import format_input_number
from app.schemas import TaxDetailsForm, form_errors
from app.services import tax_report
from app.tax_rules import TAX_COUNTRIES, years_with_rules
from app.web import (
    COOKIE_SECONDS,
    csv_response,
    get_settings,
    int_or_none,
    page_context,
    read_form,
    render,
)

router = APIRouter(prefix="/fiscalite")

# The last choice, kept like the Interface language.
COUNTRY_COOKIE = "pecule_tax_country"
YEAR_COOKIE = "pecule_tax_year"


def tax_url(country: str, year: int, page: str = "") -> str:
    return f"/fiscalite{page}?country={country}&year={year}"


def _chosen(values: Mapping[str, str], country: str, year: str) -> tuple[str | None, int | None]:
    """The country and the year found under these names; None for an unknown one."""
    code, number = values.get(country), int_or_none(values.get(year))
    return code if code in TAX_COUNTRIES else None, number


@router.get("", response_class=HTMLResponse)
def tax_page(
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """The address says which report; without it, the one seen last."""
    country, year = _chosen(request.query_params, "country", "year")
    last_country, last_year = _chosen(request.cookies, COUNTRY_COOKIE, YEAR_COOKIE)
    country = country or last_country
    years = tax_report.year_choices(session, settings, country or "")
    year = next((y for y in (year, last_year) if y in years), years[1])  # the last full one

    report = tax_report.build(session, settings, country, year) if country else None
    context = page_context(
        request,
        session,
        "tax",
        report=report,
        country=country,
        year=year,
        years=years,
        tax_countries=TAX_COUNTRIES,
        known_years=years_with_rules(country or ""),
        tax_url=tax_url,
        printed=False,
    )
    response = render(request, "tax.html", context)
    if country:
        for name, value in ((COUNTRY_COOKIE, country), (YEAR_COOKIE, str(year))):
            response.set_cookie(name, value, max_age=COOKIE_SECONDS, samesite="lax")
    return response


@router.get("/imprimer", response_class=HTMLResponse)
def printable_page(
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """The same report, to print or to save as a PDF. It hides nothing, like the exports."""
    report = _report_of(request, session, settings)
    if report is None:
        return _back_to_page(request)
    context: dict[str, Any] = {"report": report, "tax_url": tax_url, "printed": True}
    return render(request, "tax_print.html", context, hide_amounts=False)


@router.get("/rapport.csv")
def report_csv(
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    report = _report_of(request, session, settings)
    if report is None:
        return _back_to_page(request)
    name = f"rapport-fiscal-{report.country}-{report.year}.csv"
    return csv_response(name, tax_report.report_csv(report))


@router.get("/details", response_class=HTMLResponse)
def details_page(
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    report = _report_of(request, session, settings)
    if report is None:
        return _back_to_page(request)
    details = tax_report.read_details(session, report.country, report.year)
    values = {name: format_input_number(v) for name, v in details.model_dump().items()}
    return _render_details(request, session, report.country, report.year, values)


@router.post("/details", response_class=HTMLResponse)
def save_details(
    request: Request,
    data: dict[str, str] = Depends(read_form),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    report = _report_of(request, session, settings)
    if report is None:
        return _back_to_page(request)
    try:
        form = TaxDetailsForm.model_validate(data)
    except ValidationError as exc:
        return _render_details(
            request, session, report.country, report.year, data, form_errors(exc)
        )
    tax_report.save_details(session, report.country, report.year, form)
    return RedirectResponse(tax_url(report.country, report.year), status_code=303)


def _report_of(
    request: Request, session: Session, settings: Settings
) -> tax_report.FrenchReport | None:
    """The one the address asks for; None when there are no rules for it."""
    country, year = _chosen(request.query_params, "country", "year")
    if country is None or year is None:
        return None
    return tax_report.build(session, settings, country, year)


def _back_to_page(request: Request) -> RedirectResponse:
    """The page says why there is nothing."""
    country, year = _chosen(request.query_params, "country", "year")
    known = country is not None and year is not None
    return RedirectResponse(tax_url(country, year) if known else "/fiscalite", status_code=303)


def _render_details(
    request: Request,
    session: Session,
    country: str,
    year: int,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
) -> HTMLResponse:
    context = page_context(
        request,
        session,
        "tax",
        values=values,
        errors=errors or {},
        year=year,
        action=tax_url(country, year, "/details"),
        back_url=tax_url(country, year),
    )
    return render(request, "tax_details.html", context, status_code=422 if errors else 200)
