"""One row of the CSV file of purchases and Sales, in the format of the export (export.py).
Nothing here knows the database; what a row becomes is decided in transaction_import.py."""

from dataclasses import dataclass
from datetime import date

from pydantic import ValidationError

from app.calc import EUR
from app.i18n import t
from app.providers.base import parse_currency_input, quoted_currency_code
from app.schemas import LotForm, SaleForm
from app.services.csv_file import Cells, FileRow, read_rows, why_invalid

# The others may be missing: a template has no technical column, an older export fewer columns.
REQUIRED_COLUMNS = [
    "isin",
    "name",
    "asset_type",
    "currency",
    "type",
    "trade_date",
    "quantity",
    "unit_price",
    "envelope",
]


@dataclass(frozen=True)
class TransactionEntry:
    """A valid row."""

    is_sale: bool
    envelope_name: str
    # Checked like a purchase typed in its form, a Sale too. Its envelope_id means nothing, and
    # neither does its rate when `needs_rate`.
    form: LotForm
    needs_rate: bool  # a foreign currency, whose rate was left empty
    transaction_id: str  # in the database it was exported from; empty when not filled in
    # Of the Asset. The form only keeps the discount of an ESPP Lot.
    espp_discount_pct: float | None
    typed_prices: dict[date, float]  # when it has no quotes

    @property
    def listing(self) -> tuple[str, str]:
        """What identifies the Asset."""
        return self.form.isin, self.form.exchange


def read(text: str, today: date) -> list[FileRow[TransactionEntry]]:
    """Every row, valid or not. Raises FormError when it is not such a file."""
    return read_rows(text, REQUIRED_COLUMNS, "envelope", lambda cells: _entry(cells, today))


def _entry(cells: Cells, today: date) -> TransactionEntry:
    """Raises ValueError, with a message to show, when the row is invalid."""
    kind = cells.text("type").lower()
    if kind not in ("buy", "sell"):
        raise ValueError(t("Type inconnu : « {type} »", type=cells.text("type")))
    if not cells.text("envelope"):
        raise ValueError(t("Compte manquant"))
    currency = _quoted_currency(cells)
    rate = cells.real("fx_rate")
    needs_rate = rate is None and parse_currency_input(currency)[0] != EUR
    trade = {
        "trade_date": cells.day("trade_date"),
        "quantity": cells.real("quantity"),
        "unit_price": cells.real("unit_price"),
        "fees": cells.real("fees"),
        "fx_rate": 1.0 if needs_rate else rate,
        "fx_source": cells.text("fx_source").lower(),
    }
    values = {
        **trade,
        "isin": cells.text("isin"),
        "name": cells.text("name"),
        "asset_type": cells.text("asset_type").lower(),
        "ticker": cells.text("ticker"),
        "exchange": cells.text("exchange"),
        "currency": currency,
        # Nobody can be asked for a price without a ticker. Older exports do not say it.
        "manual_price": _flag(cells, "manual_price") or not cells.text("ticker"),
        "ongoing_charges_pct": cells.real("ongoing_charges_pct"),
        "envelope_id": "0",
    }
    if kind == "buy":
        values["origin"] = cells.text("origin").lower() or "standard"
        values["market_price"] = cells.real("market_price")
    context = {"today": today}
    try:
        if kind == "sell":
            SaleForm.model_validate(trade, context=context)  # for the messages about a Sale
        form = LotForm.model_validate(values, context=context)
    except ValidationError as exc:
        raise ValueError(why_invalid(exc)) from None

    discount = cells.real("espp_discount_pct")
    if discount is not None and not 0 <= discount < 100:
        message = t("Entre 0 et 100 % (exclu)")
        raise ValueError(t("{column} : {message}", column="espp_discount_pct", message=message))
    return TransactionEntry(
        is_sale=kind == "sell",
        envelope_name=cells.text("envelope"),
        form=form,
        needs_rate=needs_rate,
        transaction_id=cells.text("transaction_id"),
        espp_discount_pct=discount,
        typed_prices=_typed_prices(cells, today),
    )


def _quoted_currency(cells: Cells) -> str:
    """The currency as the purchase form takes it: "GBX" for a quote in pence, which an export
    writes as GBP with a price_scale of 0.01."""
    text, scale = cells.text("currency"), cells.real("price_scale")
    currency, own_scale = parse_currency_input(text)
    if scale is None or scale == own_scale:
        return text
    quoted = quoted_currency_code(currency, scale)
    if parse_currency_input(quoted) != (currency, scale):
        raise ValueError(t("Valeur invalide dans « {column} »", column="price_scale"))
    return quoted


def _flag(cells: Cells, column: str) -> bool:
    text = cells.text(column)
    if text not in ("", "0", "1"):
        raise ValueError(t("Valeur invalide dans « {column} »", column=column))
    return text == "1"


def _typed_prices(cells: Cells, today: date) -> dict[date, float]:
    """ "2026-06-01=13.0 2026-11-16=14.1", as the export writes them."""
    prices = {}
    for text in cells.text("typed_prices").split():
        try:
            day_text, price_text = text.split("=")
            day, price = date.fromisoformat(day_text), float(price_text)
            if day > today or not 0 < price < float("inf"):
                raise ValueError
        except ValueError:
            message = t("Valeur invalide dans « {column} »", column="typed_prices")
            raise ValueError(message) from None
        prices[day] = price
    return prices
