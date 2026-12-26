"""The templates to download: the format of each import, reduced to the columns worth filling in,
with example rows. Those are recognised by their Envelope (csv_file.EXAMPLE) and never imported.
The same in both Interface languages, like the exports."""

import csv
import io

from app.services import income_file
from app.services.csv_file import EXAMPLE


def transactions_template() -> str:
    """A purchase and a Sale in EUR, an ESPP purchase in USD whose FX rate is left to the import,
    a fund without quotes."""
    purchase = {
        "isin": "ZZ000PECULE5",
        "name": "Exemple ETF",
        "asset_type": "etf",
        "ticker": "EXEMPLE.PA",
        "exchange": "PAR",
        "currency": "EUR",
        "type": "buy",
        "trade_date": "2024-03-15",
        "quantity": "10",
        "unit_price": "80.25",
        "fees": "1.99",
        "fx_rate": "",
        "envelope": EXAMPLE,
        "ongoing_charges_pct": "0.2",
        "origin": "standard",
        "market_price": "",
        "espp_discount_pct": "",
        "manual_price": "0",
    }
    sale = {
        "type": "sell",
        "trade_date": "2025-06-02",
        "quantity": "4",
        "unit_price": "95",
        "origin": "",
    }
    espp = {
        "name": "Exemple Inc",
        "asset_type": "stock",
        "ticker": "EXEMPLE",
        "exchange": "NMS",
        "currency": "USD",
        "unit_price": "90",
        "fees": "0",
        "ongoing_charges_pct": "",
        "origin": "espp",
        "market_price": "100",
        "espp_discount_pct": "10",
    }
    fund = {
        "name": "Exemple Fonds",
        "asset_type": "fund",
        "ticker": "",
        "exchange": "",
        "manual_price": "1",
    }
    return _csv(",", [purchase, {**purchase, **sale}, {**purchase, **espp}, {**purchase, **fund}])


def envelopes_template() -> str:
    return _csv(
        ",",
        [
            {
                "name": EXAMPLE,
                "envelope_type": "pea",
                "broker": "Exemple Bourse",
                "opening_date": "2019-02-04",
                "management_fee_pct": "",
                "custody_fee_pct": "0.1",
                "custody_fee_per_position_eur": "",
                "account_fee_eur": "",
                "order_fee_pct": "0.5",
                "order_fee_min_eur": "1.99",
                "entry_fee_pct": "",
                "exit_tax_rate_before_pct": "31.4",
                "exit_tax_threshold_years": "5",
                "exit_tax_rate_after_pct": "18.6",
                "country": "FR",
            },
            {"name": EXAMPLE, "envelope_type": "cto", "exit_tax_rate_before_pct": "31.4"},
        ],
    )


def income_template() -> str:
    dividend = {
        **dict.fromkeys(income_file.COLUMNS, ""),
        "date_paiement": "2025-05-14",
        "compte": EXAMPLE,
        "type": "dividende",
        "titre": "Exemple SA",
        "isin": "ZZ000PECULE5",
        "devise": "EUR",
        "brut": "30.00",
        "retenue": "4.50",
        "net": "25.50",
    }
    reinvested = {
        "type": "dividende_reinvesti",
        "brut": "12.00",
        "retenue": "",
        "net": "12.00",
        "parts_reinvesties": "0.2",
        "valeur_liquidative": "60.00",
    }
    interest = {"type": "interet", "titre": "Interets", "isin": "", "retenue": ""}
    return _csv(";", [dividend, {**dividend, **reinvested}, {**dividend, **interest, "net": "30"}])


def _csv(delimiter: str, rows: list[dict[str, str]]) -> str:
    """The first row has every column."""
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer, list(rows[0]), restval="", delimiter=delimiter, lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()
