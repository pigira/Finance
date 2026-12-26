"""HTMX endpoints. Each one answers with an HTML fragment, never a full page."""

from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.calc import EUR
from app.config import Settings
from app.db import get_session
from app.formatting import format_date, format_input_number
from app.i18n import N_, t
from app.isin import is_valid_isin, normalize_isin
from app.models import Asset
from app.providers.base import (
    FxProvider,
    PriceProvider,
    ProviderError,
    is_iso_currency,
    parse_currency_input,
    quoted_currency_code,
)
from app.schemas import CommaRefused, parse_date, parse_decimal
from app.services import backfill, expected, pricing
from app.services.fx import get_rate_for_date
from app.services.portfolio import last_refresh_at
from app.web import (
    current_address,
    current_content,
    get_fx_provider,
    get_price_provider,
    get_settings,
    render,
    render_current_content,
)

router = APIRouter()

# The "Dividendes" page then asks for its figures again (partials/dividends_expected.html).
DIVIDENDS_LOADED = "dividends-loaded"

# The rate prefilled in a form, by the source that gave it.
FX_RATE_MESSAGES = {
    "ecb": N_("Taux BCE applicable le {date}"),
    "yahoo": N_("Taux Yahoo Finance applicable le {date}"),
    "mock": N_("Taux de démonstration applicable le {date}"),
    "demo": N_("Taux de démonstration applicable le {date}"),
}


@router.post("/refresh", response_class=HTMLResponse)
def refresh(
    request: Request,
    auto: bool = False,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    price_provider: PriceProvider = Depends(get_price_provider),
    fx_provider: FxProvider = Depends(get_fx_provider),
) -> HTMLResponse:
    """Refresh stale prices, then answer with the new "last refresh" label and,
    when the request comes from the dashboard or from the page of an Asset, that page
    itself (as an out-of-band swap).

    `auto=1` is sent by the automatic refresh on page load: it does not retry
    tickers that have just failed. The "Actualiser" button does.
    """
    if not auto:
        # The page then asks for them: see load_history and load_dividends.
        backfill.retry_failed()
        expected.retry_failed()
    pricing.refresh_all(session, price_provider, fx_provider, settings, retry_failed=not auto)

    content = current_content(request, session) or {"content_template": None}
    refreshed_at = last_refresh_at(session, settings.display_timezone)
    context = {"last_refresh_at": refreshed_at, "oob": True, **content}
    response = render(request, "partials/refresh_response.html", context)
    if current_address(request).path == "/dividendes":
        response.headers["HX-Trigger"] = DIVIDENDS_LOADED
    return response


@router.post("/history")
def load_history(
    request: Request,
    retry: bool = False,
    settings: Settings = Depends(get_settings),
    price_provider: PriceProvider = Depends(get_price_provider),
    fx_provider: FxProvider = Depends(get_fx_provider),
) -> Response:
    """Fetch the past prices and rates that the curves miss. The dashboard asks for it once
    displayed, and shows its chart again on "history-loaded". `retry=1` is sent by the
    "Réessayer" button: it does not wait before trying again what just failed."""
    if retry:
        backfill.retry_failed()
    backfill.run(request.app.state.session_factory, price_provider, fx_provider, settings)
    return Response(status_code=204, headers={"HX-Trigger": "history-loaded"})


@router.post("/dividends")
def load_dividends(
    request: Request,
    retry: bool = False,
    settings: Settings = Depends(get_settings),
    price_provider: PriceProvider = Depends(get_price_provider),
    fx_provider: FxProvider = Depends(get_fx_provider),
) -> Response:
    """Fetch the published dividends not read for 24 hours. The "Dividendes" page asks for it
    once displayed. `retry=1` is sent by the "Réessayer" button."""
    if retry:
        expected.retry_failed()
    session_factory = request.app.state.session_factory
    expected.run(session_factory, price_provider, fx_provider, settings, only_due=True)
    return Response(status_code=204, headers={"HX-Trigger": DIVIDENDS_LOADED})


@router.get("/fragments/listings", response_class=HTMLResponse)
def listing_candidates(
    request: Request,
    isin: str = "",
    price_provider: PriceProvider = Depends(get_price_provider),
) -> HTMLResponse:
    """ "Rechercher la cotation": candidate listings of an ISIN."""
    isin = normalize_isin(isin)
    context: dict[str, object] = {"isin": isin, "candidates": [], "error": None}

    if not is_valid_isin(isin):
        context["error"] = t("Saisissez d'abord un ISIN valide (12 caractères).")
    else:
        try:
            listings = price_provider.search(isin)
        except ProviderError:
            listings = []
            context["error"] = t(
                "Recherche indisponible pour le moment. "
                "Saisissez le ticker, la place et la devise à la main."
            )
        context["candidates"] = [
            {
                "ticker": listing.ticker,
                "exchange": listing.exchange,
                "exchange_name": listing.exchange_name or listing.exchange,
                # What goes into the form's currency field ("GBX" for a quote in pence).
                "currency": quoted_currency_code(listing.currency, listing.price_scale),
                "name": listing.name,
                "asset_type": listing.asset_type,
                "isin_match": listing.isin_match,
            }
            for listing in listings
        ]
    return render(request, "partials/listing_candidates.html", context)


@router.get("/fragments/fx-rate", response_class=HTMLResponse)
def fx_rate_field(
    request: Request,
    currency: str = "",
    trade_date: str = "",
    sale: bool = False,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    fx_provider: FxProvider = Depends(get_fx_provider),
) -> HTMLResponse:
    """The FX rate field of the purchase and Sale forms, prefilled for (currency, date)."""
    iso_currency, _scale = parse_currency_input(currency)
    if not is_iso_currency(iso_currency) or iso_currency == EUR:
        return HTMLResponse("")  # no FX rate needed (or not answerable yet)

    context = {
        "fx_currency": iso_currency,
        "fx_value": "",
        "fx_source": "manual",
        "fx_of_sale": sale,
        "errors": {},
    }
    try:
        on_date: date = parse_date(trade_date)
    except ValueError:
        context["fx_message"] = (
            t("Indiquez la date de vente pour préremplir le taux.")
            if sale
            else t("Indiquez la date d'achat pour préremplir le taux.")
        )
        return render(request, "partials/fx_field.html", context)

    try:
        quote = get_rate_for_date(session, fx_provider, settings, iso_currency, on_date)
    except ProviderError:
        context["fx_message"] = t(
            "Taux indisponible : saisissez celui appliqué par votre courtier."
        )
        context["fx_failed"] = True
        return render(request, "partials/fx_field.html", context)

    known = FX_RATE_MESSAGES.get(quote.source)
    if known:
        message = t(known, date=format_date(on_date))
    else:
        message = t(
            "Taux {source} applicable le {date}", source=quote.source, date=format_date(on_date)
        )
    if quote.rate_date != on_date:
        # Weekend or holiday: the provider answered with an earlier publication.
        message = t(
            "{rate} (publié le {published}, dernier jour ouvré précédent)",
            rate=message,
            published=format_date(quote.rate_date),
        )
    context.update(
        fx_value=format_input_number(round(quote.rate, 6)),
        fx_source=quote.source,
        fx_message=t("{rate}. Modifiable : indiquez le taux réel de votre courtier.", rate=message),
    )
    return render(request, "partials/fx_field.html", context)


@router.post("/assets/{asset_id}/price", response_class=HTMLResponse)
def set_manual_price(
    request: Request,
    asset_id: int,
    price: str = Form(""),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Inline edit of the current price of a manual-price asset."""
    asset = session.get(Asset, asset_id)
    if asset is None or not asset.manual_price:
        raise HTTPException(status_code=404, detail=t("Actif à prix manuel introuvable"))

    flash_error = None
    try:
        value = parse_decimal(price)
    except CommaRefused as exc:
        value, flash_error = None, t("Prix invalide pour {name}. {reason}", name=asset.name,
                                     reason=str(exc))  # fmt: skip
    except ValueError:
        value = None
    if value is None or value <= 0:
        flash_error = flash_error or t(
            "Prix invalide pour {name} : saisissez un nombre supérieur à 0.", name=asset.name
        )
    else:
        pricing.set_manual_price(session, asset, value, settings)

    return render_current_content(request, session, flash_error)
