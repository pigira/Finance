"""Builds the Tax report of a country and a year: the amounts to declare, their detail, the
estimated tax, and what is missing. Derived on every read, never stored (docs/adr/0003). Reads
the database only, but for `save_details`."""

import csv
import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload

from app import countries, tax_rules, taxation
from app.calc import EUR
from app.config import Settings
from app.i18n import name_key
from app.models import REINVESTED, Envelope, Income, TaxDetail, Transaction
from app.schemas import TaxDetailsForm
from app.services import history
from app.services.csv_file import plain_number
from app.services.envelopes import effective_opening_date
from app.tax_rules import Box, FrenchRules
from app.timeutil import local_today

# The only Envelope type taxed each year: the others are taxed when money is withdrawn, which
# Pécule does not track.
TAXED_EACH_YEAR = "cto"
CONTRACTS = ("assurance_vie", "per")
DIVIDENDS = ("dividende", REINVESTED)
COMPENSATION = "indemnite"
HALF_A_CENT = 0.005


@dataclass(frozen=True)
class IncomeRow:
    income: Income
    box: Box | None  # None: a Compensation, whose treatment depends on what it pays for
    gross_eur: float
    withheld_eur: float
    credit_eur: float  # the part of it that lowers the French tax
    credit_box: Box | None

    @property
    def net_eur(self) -> float:
        return self.gross_eur - self.withheld_eur


@dataclass(frozen=True)
class SaleRow:
    sale: Transaction
    result: taxation.TaxableSale
    realized_pl_eur: float  # FIFO: the one of the dashboard

    @property
    def differs_from_fifo(self) -> bool:
        return abs(self.result.gain_eur - self.realized_pl_eur) >= HALF_A_CENT


@dataclass(frozen=True)
class BoxTotal:
    box: Box
    amount: float  # in EUR, or a number of accounts
    detail: str  # the part of the page that lists its rows
    is_count: bool = False


@dataclass(frozen=True)
class TaxPart:
    """One rate on one base. `kind`: "gains" or "income"; `levy`: "income_tax" or "social"."""

    kind: str
    levy: str
    base_eur: float
    rate: float

    @property
    def amount_eur(self) -> float:
        return self.base_eur * self.rate


@dataclass(frozen=True)
class FrenchReport:
    country: str
    year: int
    rules: FrenchRules
    income: list[IncomeRow]
    sales: list[SaleRow]
    boxes: list[BoxTotal]
    parts: list[TaxPart]
    gains: taxation.NetGains
    credit_eur: float
    foreign_accounts: list[Envelope]
    untaxed_accounts: list[Envelope]  # taxed at withdrawal
    accounts_without_country: list[Envelope]
    prior_losses_eur: float | None  # None: not filled in
    already_paid_eur: float | None
    has_espp: bool

    @property
    def tax_eur(self) -> float:
        return sum(part.amount_eur for part in self.parts) - self.credit_eur

    @property
    def remaining_eur(self) -> float | None:
        """Negative: paid too much."""
        return None if self.already_paid_eur is None else self.tax_eur - self.already_paid_eur

    @property
    def dividends(self) -> list[IncomeRow]:
        return [row for row in self.income if row.income.type in DIVIDENDS]

    @property
    def interest(self) -> list[IncomeRow]:
        return [row for row in self.income if row.income.type == "interet"]

    @property
    def compensations(self) -> list[IncomeRow]:
        return [row for row in self.income if row.box is None]

    @property
    def uncredited_eur(self) -> float:
        """Withheld, and not a credit: above the treaty rate, or withheld by France."""
        return sum(row.withheld_eur - row.credit_eur for row in self.income if row.box)

    @property
    def has_income_abroad(self) -> bool:
        return any(row.box and is_abroad(row.income.envelope) for row in self.income)

    @property
    def needs_prior_losses(self) -> bool:
        has_gain = self.gains.taxable_eur + self.gains.prior_used_eur > 0
        return self.prior_losses_eur is None and has_gain

    @property
    def needs_already_paid(self) -> bool:
        return self.already_paid_eur is None and self.tax_eur >= HALF_A_CENT

    @property
    def is_complete(self) -> bool:
        return not (
            self.needs_prior_losses or self.needs_already_paid or self.accounts_without_country
        )


def is_abroad(envelope: Envelope) -> bool:
    """An Envelope without a country counts as held in France; the report says it is missing."""
    return envelope.country not in (None, countries.FRANCE)


def year_choices(session: Session, settings: Settings, country: str) -> list[int]:
    """The latest first: every year with a transaction, some Income or rules, to this one."""
    this_year = local_today(settings.display_timezone).year
    firsts = [
        session.scalar(select(func.min(Transaction.trade_date))),
        session.scalar(select(func.min(Income.pay_date))),
    ]
    years = [day.year for day in firsts if day] + tax_rules.years_with_rules(country)
    return list(range(this_year, min([this_year - 1, *years]) - 1, -1))


def build(session: Session, settings: Settings, country: str, year: int) -> FrenchReport | None:
    """None: there are no rules for that year."""
    rules = tax_rules.rules_of(country, year)
    if rules is None:
        return None
    envelopes = sorted(session.scalars(select(Envelope)), key=lambda e: name_key(e.name))
    details = read_details(session, country, year)
    prior_losses, already_paid = details.prior_losses, details.already_paid

    income = [_income_row(row, rules) for row in _income_of(session, year)]
    sales, has_espp = _sales_of(session, year)
    gains = taxation.offset_losses((row.result.gain_eur for row in sales), prior_losses or 0.0)
    open_accounts = [envelope for envelope in envelopes if _is_open_in(envelope, year)]
    foreign_accounts = [envelope for envelope in open_accounts if is_abroad(envelope)]

    # A cancellation of the year before can make a sum negative: there is no negative tax.
    income_base = max(sum(row.gross_eur for row in income if row.box), 0.0)
    credit = sum(row.credit_eur for row in income)
    return FrenchReport(
        country=country,
        year=year,
        rules=rules,
        income=income,
        sales=sales,
        boxes=_boxes(income, gains, foreign_accounts),
        parts=[
            TaxPart("gains", "income_tax", gains.taxable_eur, rules.income_tax_rate),
            TaxPart("gains", "social", gains.taxable_eur, rules.social_rate_on_gains),
            TaxPart("income", "income_tax", income_base, rules.income_tax_rate),
            TaxPart("income", "social", income_base, rules.social_rate_on_income),
        ],
        gains=gains,
        credit_eur=min(max(credit, 0.0), income_base * rules.rate_on_income),
        foreign_accounts=foreign_accounts,
        untaxed_accounts=[e for e in open_accounts if e.envelope_type != TAXED_EACH_YEAR],
        accounts_without_country=[e for e in open_accounts if e.country is None],
        prior_losses_eur=prior_losses,
        already_paid_eur=already_paid,
        has_espp=has_espp,
    )


def _is_open_in(envelope: Envelope, year: int) -> bool:
    """As far as Pécule knows: an Envelope has no closing date."""
    opened_on = effective_opening_date(envelope)
    return opened_on is None or opened_on.year <= year


# ---- Income ------------------------------------------------------------------------------


def _income_of(session: Session, year: int) -> list[Income]:
    """Of the Envelopes taxed each year, by payment date, the oldest first."""
    statement = (
        select(Income)
        .join(Income.envelope)
        .options(joinedload(Income.asset), joinedload(Income.envelope))
        .where(
            Envelope.envelope_type == TAXED_EACH_YEAR,
            Income.pay_date.between(date(year, 1, 1), date(year, 12, 31)),
        )
        .order_by(Income.pay_date, Income.id)
    )
    return list(session.scalars(statement))


def _income_row(income: Income, rules: FrenchRules) -> IncomeRow:
    rate = income.fx_rate or 1.0
    gross_eur, withheld_eur = income.gross / rate, income.withholding / rate
    if income.type == COMPENSATION:
        return IncomeRow(income, None, gross_eur, withheld_eur, 0.0, None)

    # The country of the issuer; interest without an ISIN comes from that of the Envelope.
    source = income.isin[:2] if income.isin else income.envelope.country or countries.FRANCE
    treaty = rules.treaty_rates.get(source)
    is_dividend = income.type in DIVIDENDS
    treaty_rate = treaty and (treaty.dividends if is_dividend else treaty.interest)
    credit_eur = taxation.credit_for_foreign_tax(
        gross_eur, withheld_eur, treaty_rate=treaty_rate, french_rate=rules.rate_on_income
    )
    if not is_dividend:
        box = tax_rules.INTEREST
    elif (income.asset is None or income.asset.asset_type == "stock") and (
        treaty or source == countries.FRANCE
    ):
        box = tax_rules.SHARE_DIVIDENDS
    else:
        box = tax_rules.OTHER_DISTRIBUTIONS
    credit_box = None
    if credit_eur:
        abroad = is_abroad(income.envelope)
        name = tax_rules.CREDIT_ABROAD if abroad else tax_rules.CREDIT_IN_FRANCE
        credit_box = tax_rules.FRENCH_BOXES[name]
    return IncomeRow(
        income, tax_rules.FRENCH_BOXES[box], gross_eur, withheld_eur, credit_eur, credit_box
    )


# ---- Sales -------------------------------------------------------------------------------


def _sales_of(session: Session, year: int) -> tuple[list[SaleRow], bool]:
    """The Sales of the year at the weighted average price, the oldest first; and whether an
    ESPP purchase counts in one of them.

    The average is that of one security (its ISIN, whatever the exchange) in one Envelope: the
    tax authority accepts one average per intermediary, which is what brokers report."""
    statement = (
        select(Transaction)
        .join(Transaction.envelope)
        .options(joinedload(Transaction.asset), joinedload(Transaction.envelope))
        .where(
            Envelope.envelope_type == TAXED_EACH_YEAR,
            Transaction.trade_date <= date(year, 12, 31),
        )
        .order_by(Transaction.id)
    )
    pools: dict[tuple[int, str], list[Transaction]] = {}
    for transaction in session.scalars(statement):
        key = (transaction.envelope_id, transaction.asset.isin)
        pools.setdefault(key, []).append(transaction)

    rows: list[SaleRow] = []
    has_espp = False
    for transactions in pools.values():
        sold = [t for t in transactions if t.is_sale and t.trade_date.year == year]
        if not sold:
            continue
        results = taxation.taxable_sales([_pool_movement(t) for t in transactions])
        realized = _realized_pl(transactions)
        rows += [SaleRow(sale, results[sale.id], realized[sale.id]) for sale in sold]
        used = {step.key for sale in sold for step in results[sale.id].steps}
        has_espp |= any(t.origin == "espp" and t.id in used for t in transactions if t.is_lot)
    return sorted(rows, key=lambda row: (row.sale.trade_date, row.sale.id)), has_espp


def _pool_movement(transaction: Transaction) -> taxation.PoolMovement:
    rate = (transaction.fx_rate or 1.0) if transaction.asset.currency != EUR else 1.0
    price = transaction.unit_price
    if transaction.is_lot and transaction.origin == "espp":
        # The discount was taxed as a salary: it is part of the acquisition price.
        price = transaction.market_price or price
    amount = transaction.quantity * price
    content: taxation.Purchase | taxation.Disposal
    if transaction.is_sale:
        content = taxation.Disposal(transaction.quantity, (amount - transaction.fees) / rate)
    else:
        content = taxation.Purchase(transaction.quantity, (amount + transaction.fees) / rate)
    return taxation.PoolMovement(transaction.id, transaction.trade_date, content)


def _realized_pl(transactions: Iterable[Transaction]) -> dict[int, float]:
    """By Sale id. FIFO works by Asset: two listings of a security are two histories."""
    by_asset: dict[int, list[Transaction]] = {}
    for transaction in transactions:
        by_asset.setdefault(transaction.asset_id, []).append(transaction)
    return {
        key: result.pl_eur
        for rows in by_asset.values()
        for key, result in history.replay(rows).realized.items()
    }


# ---- boxes -------------------------------------------------------------------------------


def _boxes(
    income: Sequence[IncomeRow], gains: taxation.NetGains, foreign_accounts: Sequence[Envelope]
) -> list[BoxTotal]:
    """Those with something to write in, in the order of FRENCH_BOXES."""
    boxes = tax_rules.FRENCH_BOXES
    contracts = sum(e.envelope_type in CONTRACTS for e in foreign_accounts)

    def gross(name: str) -> float:
        return sum(row.gross_eur for row in income if row.box is boxes[name])

    def credited(name: str) -> list[IncomeRow]:
        return [row for row in income if row.credit_box is boxes[name]]

    abroad = credited(tax_rules.CREDIT_ABROAD)
    found = {
        tax_rules.SHARE_DIVIDENDS: (gross(tax_rules.SHARE_DIVIDENDS), "dividends"),
        tax_rules.OTHER_DISTRIBUTIONS: (gross(tax_rules.OTHER_DISTRIBUTIONS), "dividends"),
        tax_rules.INTEREST: (gross(tax_rules.INTEREST), "interest"),
        tax_rules.CREDIT_IN_FRANCE: (
            sum(row.credit_eur for row in credited(tax_rules.CREDIT_IN_FRANCE)),
            "dividends",
        ),
        tax_rules.CREDIT_ABROAD: (sum(row.credit_eur for row in abroad), "dividends"),
        tax_rules.CREDIT_BASE_ABROAD: (sum(row.net_eur for row in abroad), "dividends"),
        tax_rules.GAIN: (gains.taxable_eur, "sales"),
        tax_rules.LOSS: (gains.loss_eur, "sales"),
        tax_rules.FOREIGN_ACCOUNTS: (len(foreign_accounts) - contracts, "accounts"),
        tax_rules.FOREIGN_CONTRACTS: (contracts, "accounts"),
    }
    return [
        BoxTotal(boxes[name], amount, detail, is_count=detail == "accounts")
        for name, (amount, detail) in found.items()
        if abs(amount) >= HALF_A_CENT
    ]


# ---- personal details ----------------------------------------------------------------------


def read_details(session: Session, country: str, year: int) -> TaxDetailsForm:
    rows = session.scalars(
        select(TaxDetail).where(TaxDetail.country == country, TaxDetail.year == year)
    )
    return TaxDetailsForm(**{row.name: row.amount_eur for row in rows})


def save_details(session: Session, country: str, year: int, form: TaxDetailsForm) -> None:
    session.execute(delete(TaxDetail).where(TaxDetail.country == country, TaxDetail.year == year))
    session.add_all(
        TaxDetail(country=country, year=year, name=name, amount_eur=amount)
        for name, amount in form.model_dump().items()
        if amount is not None
    )
    session.commit()


# ---- CSV -----------------------------------------------------------------------------------

CSV_COLUMNS = [
    "kind",
    "date",
    "account",
    "account_country",
    "isin",
    "name",
    "box",
    "currency",
    "fx_rate",
    "gross_eur",
    "withheld_eur",
    "net_eur",
    "credit_eur",
    "credit_box",
    "quantity",
    "amount_eur",
    "held_after",
    "average_price_eur",
    "acquisition_cost_eur",
    "taxable_gain_eur",
    "realized_pl_fifo_eur",
    "sale_id",
]
INCOME_KINDS = {
    "dividende": "dividend",
    REINVESTED: "reinvested_dividend",
    "interet": "interest",
    COMPENSATION: "compensation",
}


def report_csv(report: FrenchReport) -> str:
    """The detail: one row per Income, per Sale and per account abroad. The rows
    "average_purchase" and "average_sale" that follow a Sale (same `sale_id`) are what its
    average price is made of. The same in both languages, like the exports."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, CSV_COLUMNS, restval="", lineterminator="\n")
    writer.writeheader()
    for row in report.income:
        income = row.income
        writer.writerow(
            {
                "kind": INCOME_KINDS[income.type],
                "date": income.pay_date.isoformat(),
                **_account_cells(income.envelope),
                "isin": income.isin or "",
                "name": income.title,
                "box": row.box.code if row.box else "",
                "currency": income.currency,
                "fx_rate": plain_number(income.fx_rate),
                "gross_eur": _number(row.gross_eur),
                "withheld_eur": _number(row.withheld_eur),
                "net_eur": _number(row.net_eur),
                "credit_eur": _number(row.credit_eur),
                "credit_box": row.credit_box.code if row.credit_box else "",
            }
        )
    for row in report.sales:
        sale, result = row.sale, row.result
        shared = {
            **_account_cells(sale.envelope),
            "isin": sale.asset.isin,
            "name": sale.asset.name,
            "sale_id": sale.id,
        }
        writer.writerow(
            {
                **shared,
                "kind": "sale",
                "date": sale.trade_date.isoformat(),
                "box": tax_rules.FRENCH_BOXES[tax_rules.GAIN].code,
                "currency": sale.asset.currency,
                "fx_rate": plain_number(sale.fx_rate),
                "quantity": _number(result.quantity),
                "amount_eur": _number(result.proceeds_eur),
                "held_after": _number(result.steps[-1].held),
                "average_price_eur": _number(result.average_eur),
                "acquisition_cost_eur": _number(result.cost_eur),
                "taxable_gain_eur": _number(result.gain_eur),
                "realized_pl_fifo_eur": _number(row.realized_pl_eur),
            }
        )
        for step in result.steps[:-1]:
            writer.writerow(
                {
                    **shared,
                    "kind": "average_sale" if step.is_sale else "average_purchase",
                    "date": step.day.isoformat(),
                    "quantity": _number(step.quantity),
                    "amount_eur": _number(step.amount_eur),
                    "held_after": _number(step.held),
                    "average_price_eur": _number(step.average_eur),
                }
            )
    for envelope in report.foreign_accounts:
        writer.writerow({"kind": "foreign_account", **_account_cells(envelope)})
    return buffer.getvalue()


def _account_cells(envelope: Envelope) -> dict[str, str]:
    return {"account": envelope.name, "account_country": envelope.country or ""}


def _number(value: float) -> str:
    """Without the residues of the floats: 187.00000000000003."""
    return plain_number(round(value, 6))
