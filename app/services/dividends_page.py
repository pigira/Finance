"""Builds everything the "Dividendes" page shows: what was received, what is expected month by
month, and what is pending. Reads the database only, like portfolio.py."""

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session

from app import calc, dividends
from app.config import Settings
from app.i18n import name_key, t
from app.models import Envelope, Income
from app.services import expected, history
from app.services.income import all_income
from app.services.portfolio import MAX_NAMED_SLICES, OTHER_SLICE_COLOR, distinct_label
from app.timeutil import local_today, utc_now


@dataclass(frozen=True)
class MonthView:
    """The dividends whose Ex-dividend date is in one month."""

    first_day: date
    rows: list[expected.Row]

    @property
    def total_eur(self) -> float:
        return expected.total_eur(self.rows)

    @property
    def has_total(self) -> bool:
        """False: no amount is known, and zero would be wrong."""
        return any(row.amount_eur is not None for row in self.rows)


@dataclass(frozen=True)
class PlanPart:
    """What one Envelope (or several small ones together) expects in one month, either
    published or estimated."""

    label: str
    color_slot: int  # as in the yearly chart
    is_estimated: bool  # the amount, whatever the date
    amount_eur: float
    share: float  # of its month


@dataclass(frozen=True)
class PlanBar:
    """One month of the chart of the plan, even when nothing is expected in it."""

    month: MonthView
    parts: list[PlanPart]  # from the bottom of the bar
    share: float  # of the largest month: the size of the bar


@dataclass(frozen=True)
class PlanChart:
    bars: list[PlanBar]

    @property
    def legend(self) -> list[tuple[str, int]]:
        """The Envelopes drawn, as (label, colour slot), in the order of the bars."""
        drawn = {(part.label, part.color_slot) for bar in self.bars for part in bar.parts}
        # "Autres" has the slot 0, and comes last.
        return sorted(drawn, key=lambda entry: (entry[1] == OTHER_SLICE_COLOR, entry[1]))

    @property
    def has_estimates(self) -> bool:
        return any(part.is_estimated for bar in self.bars for part in bar.parts)


@dataclass(frozen=True)
class YearlySeries:
    """What one Envelope received each year (or several small ones together)."""

    label: str
    color_slot: int  # as in the allocation
    amounts: list[float]  # net, in EUR, one per year of the chart


@dataclass(frozen=True)
class YearlyChart:
    years: list[int]
    series: list[YearlySeries]

    @property
    def rows(self) -> list[tuple[int, list[float], float]]:
        """The same as a table: the year, one amount per series, their total."""
        by_year = zip(*(series.amounts for series in self.series), strict=True)
        return [
            (year, list(amounts), sum(amounts))
            for year, amounts in zip(self.years, by_year, strict=True)
        ]

    @property
    def data(self) -> dict[str, object]:
        """Embedded as JSON for the chart."""
        return asdict(self)


@dataclass(frozen=True)
class HistoryView:
    """The Income received, reduced by the filters."""

    # What can be chosen, as (value, label): only what has some Income, whatever the other
    # filters.
    envelope_choices: list[tuple[int, str]]
    asset_choices: list[tuple[int, str]]
    year_choices: list[tuple[int, str]]
    # What is chosen. None: no filter.
    envelope_id: int | None
    asset_id: int | None
    year: int | None

    rows: list[Income]  # the most recent first
    chart: YearlyChart

    @property
    def total_eur(self) -> float:
        return sum(row.net_eur for row in self.rows)


@dataclass(frozen=True)
class DividendsView:
    today: date
    income: list[Income]  # all of it, the most recent first
    expected: expected.ExpectedView
    plan_chart: PlanChart
    yield_on_cost: float | None  # None: nothing in the plan
    history: HistoryView
    refresh_is_due: bool
    failures: list[str]  # what the last refresh could not fetch

    @property
    def received_eur(self) -> float:
        return sum(row.net_eur for row in self.income)

    @property
    def received_this_year_eur(self) -> float:
        return sum(row.net_eur for row in self.income if row.pay_date.year == self.today.year)

    @property
    def months(self) -> list[MonthView]:
        """The plan, without the months in which nothing is expected."""
        return [bar.month for bar in self.plan_chart.bars if bar.month.rows]


def build(
    session: Session,
    settings: Settings,
    *,
    envelope_id: int | None = None,
    asset_id: int | None = None,
    year: int | None = None,
    now: datetime | None = None,
) -> DividendsView:
    """The filters reduce the history and its chart, nothing else. Unknown ones are ignored."""
    now = now or utc_now()  # read once: midnight must not pass between two parts of the page
    view = expected.build(session, settings, now)
    income = all_income(session)
    today = local_today(settings.display_timezone, now)
    ranked = _ranked_envelopes(income, view.plan)
    return DividendsView(
        today=today,
        income=income,
        expected=view,
        plan_chart=_build_plan_chart(view.plan, dividends.plan_months(today), ranked),
        yield_on_cost=_yield_on_cost(view),
        history=_build_history(income, ranked, envelope_id, asset_id, year),
        refresh_is_due=expected.refresh_is_due(session, settings, now),
        failures=expected.failures(session, settings, now),
    )


def _yield_on_cost(view: expected.ExpectedView) -> float | None:
    """What the plan expects, over what the Positions in it cost."""
    positions = {(row.asset, row.envelope) for row in view.plan}
    cost_eur = 0.0
    for asset, envelope in positions:
        rows = [row for row in asset.transactions if row.envelope_id == envelope.id]
        cost_eur += sum(lot.cost_eur for lot in history.replay(rows).open_lots.values())
    return calc.safe_ratio(view.plan_eur, cost_eur) if cost_eur else None


def _build_history(
    income: list[Income],
    ranked: Sequence[Envelope],
    envelope_id: int | None,
    asset_id: int | None,
    year: int | None,
) -> HistoryView:
    envelopes = sorted(
        {row.envelope for row in income}, key=lambda envelope: name_key(envelope.name)
    )
    assets = sorted(
        {row.asset for row in income if row.asset}, key=lambda asset: name_key(asset.name)
    )
    years = sorted({row.pay_date.year for row in income}, reverse=True)
    if envelope_id not in {envelope.id for envelope in envelopes}:
        envelope_id = None
    if asset_id not in {asset.id for asset in assets}:
        asset_id = None
    if year not in years:
        year = None
    rows = [
        row
        for row in income
        if envelope_id in (None, row.envelope_id)
        and asset_id in (None, row.asset_id)
        and year in (None, row.pay_date.year)
    ]
    return HistoryView(
        envelope_choices=[(envelope.id, envelope.name) for envelope in envelopes],
        asset_choices=[(asset.id, distinct_label(asset, assets)) for asset in assets],
        year_choices=[(paid_in, str(paid_in)) for paid_in in years],
        envelope_id=envelope_id,
        asset_id=asset_id,
        year=year,
        rows=rows,
        chart=_build_chart(rows, ranked),
    )


def _ranked_envelopes(income: list[Income], plan: list[expected.Row]) -> list[Envelope]:
    """The one that received the most first, then those that only expect something. Never
    reduced by the filters: the colour of an Envelope, in both charts, depends on its rank."""
    received: dict[Envelope, float] = defaultdict(float)
    for row in income:
        received[row.envelope] += row.net_eur
    planned: dict[Envelope, float] = defaultdict(float)
    for row in plan:
        if row.envelope not in received:
            planned[row.envelope] += row.amount_eur or 0.0
    return [
        envelope
        for amounts in (received, planned)
        for envelope in sorted(amounts, key=lambda e: (-amounts[e], name_key(e.name)))
    ]


def _envelope_groups(
    ranked: Sequence[Envelope], shown: Collection[Envelope]
) -> list[tuple[str, int, list[Envelope]]]:
    """How a chart splits the Envelopes it shows: label, colour slot, Envelopes."""
    named = enumerate(ranked[:MAX_NAMED_SLICES], start=1)
    groups = [(envelope.name, slot, [envelope]) for slot, envelope in named if envelope in shown]
    others = [envelope for envelope in ranked[MAX_NAMED_SLICES:] if envelope in shown]
    if others:
        label = others[0].name if len(others) == 1 else t("Autres ({count})", count=len(others))
        groups.append((label, OTHER_SLICE_COLOR, others))
    return groups


def _build_plan_chart(
    plan: list[expected.Row], first_days: list[date], ranked: Sequence[Envelope]
) -> PlanChart:
    known = [row for row in plan if row.amount_eur is not None]
    groups = _envelope_groups(ranked, {row.envelope for row in known})
    months = [
        MonthView(day, [row for row in plan if row.dividend.ex_date.replace(day=1) == day])
        for day in first_days
    ]
    largest = max((month.total_eur for month in months), default=0.0)

    def parts(month: MonthView) -> list[PlanPart]:
        found = []
        for label, slot, envelopes in groups:
            for is_estimated in (False, True):
                amount = expected.total_eur(
                    [
                        row
                        for row in month.rows
                        if row.envelope in envelopes
                        and row.dividend.amount_is_estimated == is_estimated
                    ]
                )
                if amount:
                    share = calc.safe_ratio(amount, month.total_eur)
                    found.append(PlanPart(label, slot, is_estimated, amount, share))
        return found

    return PlanChart([PlanBar(m, parts(m), calc.safe_ratio(m.total_eur, largest)) for m in months])


def _build_chart(rows: list[Income], ranked: Sequence[Envelope]) -> YearlyChart:
    if not rows:
        return YearlyChart([], [])
    paid_in = [row.pay_date.year for row in rows]
    years = list(range(min(paid_in), max(paid_in) + 1))  # a year without Income included

    def amounts(envelopes: list[Envelope]) -> list[float]:
        return [
            sum(r.net_eur for r in rows if r.pay_date.year == year and r.envelope in envelopes)
            for year in years
        ]

    groups = _envelope_groups(ranked, {row.envelope for row in rows})
    return YearlyChart(
        years, [YearlySeries(label, slot, amounts(members)) for label, slot, members in groups]
    )
