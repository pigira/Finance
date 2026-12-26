"""Display formatting in the Interface language. This is the only place of the server where
numbers are rounded; the script has the same rules (static/js/format.js).

French (fr-FR): "1 234,56 €", "+23,83 %". Group separators are narrow no-break spaces and the
unit is glued to the number with a no-break space, so a value never wraps.
English (en-GB): "€1,234.56", "+23.83%". Dates are dd/mm/yyyy in both.
"""

from datetime import date, datetime

from app.i18n import N_, is_english, t
from app.timeutil import to_local

NBSP = " "  # no-break space, between a number and its unit
NNBSP = " "  # narrow no-break space, thousands separator
MINUS = "−"  # real minus sign: same width as "+", so columns stay aligned

HIDDEN = "•••"  # in place of an amount or a quantity, in Private mode

MONTHS = (
    *(N_("janvier"), N_("février"), N_("mars"), N_("avril"), N_("mai"), N_("juin")),
    *(N_("juillet"), N_("août"), N_("septembre"), N_("octobre"), N_("novembre"), N_("décembre")),
)

CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "JPY": "¥"}


def _rounded(value: float, decimals: int) -> float:
    rounded = round(value, decimals)
    return 0.0 if rounded == 0 else rounded  # turns -0.0 into 0.0


def format_number(value: float, decimals: int = 2, signed: bool = False) -> str:
    """1234.5 -> "1 234,50" or "1,234.50". With signed=True a positive value gets a "+"."""
    rounded = _rounded(value, decimals)
    return _sign(rounded, signed) + _digits(rounded, decimals)


def _digits(value: float, decimals: int) -> str:
    """Without the sign, grouped by thousands."""
    text = f"{abs(value):,.{decimals}f}"
    return text if is_english() else text.replace(",", NNBSP).replace(".", ",")


def _sign(rounded: float, signed: bool) -> str:
    if rounded < 0:
        return MINUS
    return "+" if rounded > 0 and signed else ""


def format_money(value: float, currency: str = "EUR", signed: bool = False) -> str:
    """1234.5 -> "1 234,50 €" or "€1,234.50". Unknown currencies show their ISO code."""
    rounded = _rounded(value, 2)
    symbol = CURRENCY_SYMBOLS.get(currency)
    if not is_english():
        return f"{format_number(value, 2, signed)}{NBSP}{symbol or currency}"
    unit = symbol or currency + NBSP
    return _sign(rounded, signed) + unit + _digits(rounded, 2)


def format_percent(ratio: float, signed: bool = False) -> str:
    """0.2383 -> "23,83 %" or "23.83%"."""
    space = "" if is_english() else NBSP
    return f"{format_number(ratio * 100, 2, signed)}{space}%"


def format_quantity(value: float) -> str:
    """Up to 6 decimals, without trailing zeros: 10.0 -> "10", 0.5 -> "0,5" or "0.5"."""
    text = format_number(value, 6)
    point = "." if is_english() else ","
    if point in text:
        text = text.rstrip("0").rstrip(point)
    return text


def format_rate(value: float) -> str:
    """FX rate with the usual 4 decimals: 1.09 -> "1,0900" or "1.0900"."""
    return format_number(value, 4)


def format_date(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def format_month(value: date) -> str:
    """ "Août 2026" or "August 2026"."""
    month = t(MONTHS[value.month - 1])
    return f"{month[0].upper()}{month[1:]} {value.year}"


def format_datetime(utc_naive: datetime, tz_name: str) -> str:
    """Stored UTC datetime -> "16/11/2026 22:27" in the display time zone."""
    return to_local(utc_naive, tz_name).strftime("%d/%m/%Y %H:%M")


def format_short_datetime(utc_naive: datetime, tz_name: str, now_utc: datetime) -> str:
    """Time only when it is today ("22:27"), otherwise the date ("14/11/2026")."""
    local = to_local(utc_naive, tz_name)
    if local.date() == to_local(now_utc, tz_name).date():
        return local.strftime("%H:%M")
    return local.strftime("%d/%m/%Y")


def format_input_number(value: float | None) -> str:
    """Value of a form field: no grouping, the decimal separator of the language, no trailing
    zeros."""
    if value is None:
        return ""
    text = f"{value:.8f}".rstrip("0").rstrip(".")
    return text if is_english() else text.replace(".", ",")


def trend(value: float, decimals: int = 2) -> str:
    """'up', 'down' or 'flat', decided on the value as it will be displayed.

    -0.004 EUR is displayed "0,00 €": it must not get a red "down" arrow.
    """
    rounded = _rounded(value, decimals)
    if rounded > 0:
        return "up"
    if rounded < 0:
        return "down"
    return "flat"


def percent_trend(ratio: float) -> str:
    return trend(ratio * 100)
