"""Builds everything the "Dividendes" page shows: what was received, what is expected month by
month, and what is pending. Reads the database only, like portfolio.py."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from itertools import groupby

from sqlalchemy.orm import Session

from app import calc
from app.config import Settings
from app.models import Envelope, Income
from app.services import expected, history
from app.services.income import all_income
from app.services.portfolio import MAX_NAMED_SLICES, OTHER_SLICE_COLOR, distinct_label
from app.timeutil import local_today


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
        by_month = groupby(self.expected.plan, key=lambda row: row.dividend.ex_date.replace(day=1))
        return [MonthView(first_day, list(rows)) for first_day, rows in by_month]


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
    view = expected.build(session, settings, now)
    income = all_income(session)
    return DividendsView(
        today=local_today(settings.display_timezone, now),
        income=income,
        expected=view,
        yield_on_cost=_yield_on_cost(view),
        history=_build_history(income, envelope_id, asset_id, year),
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
    income: list[Income], envelope_id: int | None, asset_id: int | None, year: int | None
) -> HistoryView:
    envelopes = sorted({row.envelope for row in income}, key=lambda envelope: envelope.name)
    assets = sorted({row.asset for row in income if row.asset}, key=lambda asset: asset.name)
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
        chart=_build_chart(rows, _ranked_envelopes(income)),
    )


def _ranked_envelopes(income: list[Income]) -> list[Envelope]:
    """The one that received the most first. Never reduced by the filters: the colour of an
    Envelope depends on its rank here."""
    received: dict[Envelope, float] = {}
    for row in income:
        received[row.envelope] = received.get(row.envelope, 0.0) + row.net_eur
    return sorted(received, key=lambda envelope: (-received[envelope], envelope.name))


def _build_chart(rows: list[Income], ranked: Sequence[Envelope]) -> YearlyChart:
    if not rows:
        return YearlyChart([], [])
    paid_in = [row.pay_date.year for row in rows]
    years = list(range(min(paid_in), max(paid_in) + 1))  # a year without Income included
    shown = {row.envelope for row in rows}

    def series(label: str, color_slot: int, envelopes: Sequence[Envelope]) -> YearlySeries:
        amounts = [
            sum(r.net_eur for r in rows if r.pay_date.year == year and r.envelope in envelopes)
            for year in years
        ]
        return YearlySeries(label, color_slot, amounts)

    named = ranked[:MAX_NAMED_SLICES]
    chart = [series(e.name, slot, [e]) for slot, e in enumerate(named, start=1) if e in shown]
    others = [envelope for envelope in ranked[MAX_NAMED_SLICES:] if envelope in shown]
    if others:
        label = others[0].name if len(others) == 1 else f"Autres ({len(others)})"
        chart.append(series(label, OTHER_SLICE_COLOR, others))
    return YearlyChart(years, chart)
