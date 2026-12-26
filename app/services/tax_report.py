"""Builds the Tax report of a country and a year: the amounts to declare, their detail, the
estimated tax, and what is missing. Derived on every read, never stored (docs/adr/0003). Reads
the database only, but for `save_details`."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload

from app import countries, tax_rules, taxation
from app.calc import EUR
from app.config import Settings
from app.i18n import name_key
from app.models import REINVESTED, Asset, Envelope, Income, TaxDetail, Transaction
from app.schemas import TaxDetailsForm
from app.services import history
from app.services.envelopes import effective_opening_date
from app.tax_rules import Box, FrenchRules
from app.taxation import HALF_A_CENT
from app.timeutil import local_today

# The only Envelope type taxed each year: the others are taxed when money is withdrawn, which
# Pécule does not track.
TAXED_EACH_YEAR = "cto"
# Declared abroad in a box of their own.
INSURANCE_TYPES = ("assurance_vie", "per")
INCOME_BOXES = (tax_rules.SHARE_DIVIDENDS, tax_rules.OTHER_DISTRIBUTIONS, tax_rules.INTEREST)
CREDIT_BOXES = (tax_rules.CREDIT_ABROAD, tax_rules.CREDIT_IN_FRANCE)
DIVIDENDS = ("dividende", REINVESTED)
COMPENSATION = "indemnite"


@dataclass(frozen=True)
class IncomeRow:
    income: Income
    box: Box | None  # None: a Compensation, whose treatment depends on what it pays for
    gross_eur: float
    withheld_eur: float
    credit_eur: float  # the part of it that lowers the French tax
    credit_box: Box | None
    net_box: Box | None  # where the net amount goes too, as the base of the credit
    # No Asset tells a share from a fund, and the box depends on it: counted as a share.
    is_type_unknown: bool = False

    @property
    def net_eur(self) -> float:
        return self.gross_eur - self.withheld_eur


@dataclass(frozen=True)
class SaleRow:
    sale: Transaction
    result: taxation.TaxableSale
    realized_pl_eur: float  # FIFO: the one of the dashboard
    has_espp: bool  # an ESPP purchase counts in the average, at its Market price

    @property
    def differs_from_fifo(self) -> bool:
        return abs(self.result.gain_eur - self.realized_pl_eur) >= HALF_A_CENT

    @property
    def averages_purchases(self) -> bool:
        """With a single purchase, the average and FIFO give the same cost."""
        return sum(not step.is_sale for step in self.result.steps) > 1


@dataclass(frozen=True)
class BoxTotal:
    box: Box
    amount: float  # in EUR, or a number of Envelopes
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
    foreign_envelopes: list[Envelope]
    untaxed_envelopes: list[Envelope]  # taxed at withdrawal
    envelopes_without_country: list[Envelope]
    prior_losses_eur: float | None  # None: not filled in
    already_paid_eur: float | None
    cancelled_eur: float  # cancellations above what was received: in no box
    rows_without_rate: int  # in a foreign currency, counted as if in EUR

    @property
    def tax_eur(self) -> float:
        return sum(part.amount_eur for part in self.parts) - self.credit_eur

    @property
    def remaining_eur(self) -> float | None:
        """Negative: paid too much."""
        return None if self.already_paid_eur is None else self.tax_eur - self.already_paid_eur

    @property
    def income_eur(self) -> float:
        """Dividends and interest that are taxed, gross."""
        return next(part.base_eur for part in self.parts if part.kind == "income")

    @property
    def counted_income(self) -> list[IncomeRow]:
        return [row for row in self.income if row.box]

    @property
    def fifo_explains(self) -> bool:
        return any(row.differs_from_fifo and row.averages_purchases for row in self.sales)

    @property
    def espp_explains(self) -> bool:
        return any(row.differs_from_fifo and row.has_espp for row in self.sales)

    @property
    def has_espp(self) -> bool:
        return any(row.has_espp for row in self.sales)

    @property
    def compensations(self) -> list[IncomeRow]:
        return [row for row in self.income if row.box is None]

    @property
    def uncredited_eur(self) -> float:
        """Withheld, and not a credit: above the treaty rate, or withheld by France."""
        amount = sum(row.withheld_eur - row.credit_eur for row in self.counted_income)
        return amount if amount >= HALF_A_CENT else 0.0

    @property
    def credit_in_boxes_eur(self) -> float:
        """The foreign tax credit to declare: the sum of its rows."""
        boxes = [self.rules.boxes[name] for name in CREDIT_BOXES]
        return sum(total.amount for total in self.boxes if total.box in boxes)

    @property
    def is_credit_capped(self) -> bool:
        """Each credit is within the French tax on its own income, but cancellations lowered
        the income of the year: less is counted than the boxes hold."""
        return self.credit_in_boxes_eur - self.credit_eur >= HALF_A_CENT

    @property
    def unknown_types(self) -> int:
        return sum(row.is_type_unknown for row in self.income)

    @property
    def has_income_abroad(self) -> bool:
        return any(is_abroad(row.income.envelope) for row in self.counted_income)

    @property
    def sales_box(self) -> Box:
        """Where the Sales of the year end up, together."""
        name = tax_rules.LOSS if self.gains.loss_eur else tax_rules.GAIN
        return self.rules.boxes[name]

    @property
    def needs_prior_losses(self) -> bool:
        return self.prior_losses_eur is None and self.gains.net_eur > 0

    @property
    def needs_already_paid(self) -> bool:
        return self.already_paid_eur is None and self.tax_eur >= HALF_A_CENT

    @property
    def is_complete(self) -> bool:
        return not (
            self.needs_prior_losses
            or self.needs_already_paid
            or self.envelopes_without_country
            or self.rows_without_rate
        )


def is_abroad(envelope: Envelope) -> bool:
    """An Envelope without a country counts as held in France; the report says it is missing."""
    return envelope.country not in (None, countries.FRANCE)


def foreign_box(envelope: Envelope) -> str:
    """The name of the box that says an Envelope is held abroad."""
    is_insurance = envelope.envelope_type in INSURANCE_TYPES
    return tax_rules.FOREIGN_INSURANCE if is_insurance else tax_rules.FOREIGN_ENVELOPES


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

    received_income = _income_of(session, year)
    asset_types = _asset_types(session, received_income)
    income = [_income_row(row, rules, asset_types) for row in received_income]
    sales, sales_without_rate = _sales_of(session, year)
    gains = taxation.offset_losses((row.result.gain_eur for row in sales), prior_losses or 0.0)
    open_envelopes = _open_in(session, envelopes, year)
    foreign_envelopes = [envelope for envelope in open_envelopes if is_abroad(envelope)]

    boxes = _boxes(rules, income, gains, foreign_envelopes)
    # A box is never negative, and never lowers another one: neither does the tax.
    declared = {total.box: total.amount for total in boxes}
    income_base = sum(declared.get(rules.boxes[name], 0.0) for name in INCOME_BOXES)
    credit = sum(declared.get(rules.boxes[name], 0.0) for name in CREDIT_BOXES)
    received = sum(row.gross_eur for row in income if row.box)
    return FrenchReport(
        country=country,
        year=year,
        rules=rules,
        income=income,
        sales=sales,
        boxes=boxes,
        parts=[
            TaxPart("gains", "income_tax", gains.taxable_eur, rules.income_tax_rate),
            TaxPart("gains", "social", gains.taxable_eur, rules.social_rate_on_gains),
            TaxPart("income", "income_tax", income_base, rules.income_tax_rate),
            TaxPart("income", "social", income_base, rules.social_rate_on_income),
        ],
        gains=gains,
        credit_eur=min(credit, income_base * rules.rate_on_income),
        foreign_envelopes=foreign_envelopes,
        untaxed_envelopes=[e for e in open_envelopes if e.envelope_type != TAXED_EACH_YEAR],
        envelopes_without_country=[e for e in open_envelopes if e.country is None],
        prior_losses_eur=prior_losses,
        already_paid_eur=already_paid,
        cancelled_eur=income_base - received if income_base - received >= HALF_A_CENT else 0.0,
        rows_without_rate=sales_without_rate + sum(_lacks_rate(row.income) for row in income),
    )


def _open_in(session: Session, envelopes: Iterable[Envelope], year: int) -> list[Envelope]:
    """As far as Pécule knows: an Envelope has no closing date. One that received Income was open,
    whatever its opening date says."""
    received = select(Income.envelope_id).where(Income.pay_date <= date(year, 12, 31)).distinct()
    with_income = set(session.scalars(received))

    def is_open(envelope: Envelope) -> bool:
        opened_on = effective_opening_date(envelope)
        return opened_on is None or opened_on.year <= year or envelope.id in with_income

    return [envelope for envelope in envelopes if is_open(envelope)]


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


def _lacks_rate(row: Income | Transaction) -> bool:
    currency = row.currency if isinstance(row, Income) else row.asset.currency
    return currency != EUR and row.fx_rate is None


def _asset_types(session: Session, income: Iterable[Income]) -> dict[str, set[str]]:
    """By ISIN, from the Assets of every Envelope: Income has no Asset of its own when the
    security was never bought in its Envelope."""
    isins = {row.isin for row in income if row.isin and row.asset is None}
    types: dict[str, set[str]] = {}
    for isin, asset_type in session.execute(
        select(Asset.isin, Asset.asset_type).where(Asset.isin.in_(isins))
    ):
        types.setdefault(isin, set()).add(asset_type)
    return types


def _income_row(
    income: Income, rules: FrenchRules, asset_types: Mapping[str, set[str]]
) -> IncomeRow:
    rate = income.fx_rate or 1.0
    gross_eur, withheld_eur = income.gross / rate, income.withholding / rate
    if income.type == COMPENSATION:
        return IncomeRow(income, None, gross_eur, withheld_eur, 0.0, None, None)

    # The country of the issuer; interest without an ISIN comes from that of the Envelope.
    source = income.isin[:2] if income.isin else income.envelope.country or countries.FRANCE
    treaty = rules.treaty_rates.get(source)
    is_dividend = income.type in DIVIDENDS
    treaty_rate = treaty and (treaty.dividends if is_dividend else treaty.interest)
    credit_eur = taxation.credit_for_foreign_tax(
        gross_eur, withheld_eur, treaty_rate=treaty_rate, french_rate=rules.rate_on_income
    )
    types = {income.asset.asset_type} if income.asset else asset_types.get(income.isin or "", set())
    is_type_unknown = False
    if not is_dividend:
        box = tax_rules.INTEREST
    elif types <= {"stock"} and (treaty or source == countries.FRANCE):
        box = tax_rules.SHARE_DIVIDENDS
        is_type_unknown = not types
    else:
        box = tax_rules.OTHER_DISTRIBUTIONS
    credit_box = net_box = None
    if credit_eur and is_abroad(income.envelope):
        credit_box = rules.boxes[tax_rules.CREDIT_ABROAD]
        net_box = rules.boxes[tax_rules.CREDIT_BASE_ABROAD]
    elif credit_eur:
        credit_box = rules.boxes[tax_rules.CREDIT_IN_FRANCE]
    return IncomeRow(
        income,
        rules.boxes[box],
        gross_eur,
        withheld_eur,
        credit_eur,
        credit_box,
        net_box,
        is_type_unknown,
    )


# ---- Sales -------------------------------------------------------------------------------


def _sales_of(session: Session, year: int) -> tuple[list[SaleRow], int]:
    """The Sales of the year at the weighted average price, the oldest first; and how many
    transactions behind them lack their FX rate.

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
    without_rate: set[int] = set()
    for transactions in pools.values():
        sold = [t for t in transactions if t.is_sale and t.trade_date.year == year]
        if not sold:
            continue
        results = taxation.taxable_sales([_pool_movement(t) for t in transactions])
        realized = _realized_pl(transactions)
        for sale in sold:
            result = results[sale.id]
            used = [t for t in transactions if t.id in {step.key for step in result.steps}]
            has_espp = any(t.is_lot and t.origin == "espp" for t in used)
            rows.append(SaleRow(sale, result, realized[sale.id], has_espp))
            without_rate |= {t.id for t in used if _lacks_rate(t)}
    return sorted(rows, key=lambda row: (row.sale.trade_date, row.sale.id)), len(without_rate)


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
    rules: FrenchRules,
    income: Sequence[IncomeRow],
    gains: taxation.NetGains,
    foreign_envelopes: Sequence[Envelope],
) -> list[BoxTotal]:
    """Those with something to write in, in the order of the rules."""
    boxes = rules.boxes
    insurance = sum(foreign_box(e) == tax_rules.FOREIGN_INSURANCE for e in foreign_envelopes)

    def gross(name: str) -> float:
        return sum(row.gross_eur for row in income if row.box is boxes[name])

    def credited(name: str) -> list[IncomeRow]:
        return [row for row in income if row.credit_box is boxes[name]]

    abroad = credited(tax_rules.CREDIT_ABROAD)
    found = {
        tax_rules.SHARE_DIVIDENDS: (gross(tax_rules.SHARE_DIVIDENDS), "income"),
        tax_rules.OTHER_DISTRIBUTIONS: (gross(tax_rules.OTHER_DISTRIBUTIONS), "income"),
        tax_rules.INTEREST: (gross(tax_rules.INTEREST), "income"),
        tax_rules.CREDIT_IN_FRANCE: (
            sum(row.credit_eur for row in credited(tax_rules.CREDIT_IN_FRANCE)),
            "income",
        ),
        tax_rules.CREDIT_ABROAD: (sum(row.credit_eur for row in abroad), "income"),
        tax_rules.CREDIT_BASE_ABROAD: (sum(row.net_eur for row in abroad), "income"),
        tax_rules.GAIN: (gains.taxable_eur, "sales"),
        tax_rules.LOSS: (gains.loss_eur, "sales"),
        tax_rules.FOREIGN_ENVELOPES: (len(foreign_envelopes) - insurance, "envelopes"),
        tax_rules.FOREIGN_INSURANCE: (insurance, "envelopes"),
    }
    return [
        BoxTotal(boxes[name], amount, detail, is_count=detail == "envelopes")
        for name, (amount, detail) in found.items()
        if amount >= HALF_A_CENT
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
