"""Expected dividends of one Position: pure functions, no I/O, no database.

Only what a provider published is stored. Everything here is derived from it, from the Lots
and Sales and from the Income, on every read (as in docs/adr/0001).

Projection
----------
Every published dividend is expected again a year later. A real or announced Ex-dividend date
replaces one projection only, the closest within 30 days. Past dates are projected too, so that
each recent dividend replaces its own projection rather than the next one.

Settling
--------
A payment settles the closest earlier Ex-dividend date on which the Position was held, up to
120 days before it. Payments that cancel each other settle nothing.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from app.calc import months_before
from app.providers.base import PublishedDividend

# Statuses. A confirmed date does not make the amount certain.
ESTIMATED = "estime"
CONFIRMED = "confirme"
PENDING = "attendu"  # "En attente" in the interface, for less than 60 days
NOT_RECEIVED = "attendu_non_recu"

REPLACES_WITHIN = timedelta(days=30)
SETTLES_WITHIN = timedelta(days=120)
NOT_RECEIVED_AFTER = timedelta(days=60)
SMALLEST_PAYMENT = 0.005  # below: zero, but for the float residues of a cancellation

# What a Position held from each date on which it changed, oldest first (calc.open_quantities).
Quantities = Sequence[tuple[date, float]]


@dataclass(frozen=True)
class ExpectedDividend:
    ex_date: date
    pay_date: date | None
    amount_per_share: float | None  # before withholding; None: never published
    amount_is_estimated: bool
    currency: str
    quantity: float
    status: str

    @property
    def amount(self) -> float | None:
        if self.amount_per_share is None:
            return None
        return self.amount_per_share * self.quantity


@dataclass(frozen=True)
class _Dated:
    """A published dividend with its amount found, or a projection."""

    ex_date: date
    pay_date: date | None
    amount: float | None
    currency: str
    is_projection: bool
    amount_is_estimated: bool


def plan(
    published: Iterable[PublishedDividend], quantities: Quantities, today: date
) -> list[ExpectedDividend]:
    """What is expected over the next 12 months, from tomorrow on, oldest first."""
    first_day, last_day = _plan_window(today)
    return [
        _expected(row, quantity, ESTIMATED if row.is_projection else CONFIRMED)
        for row in _with_projections(published)
        if first_day <= row.ex_date <= last_day
        and (quantity := _held_the_day_before(quantities, row.ex_date))
    ]


def _plan_window(today: date) -> tuple[date, date]:
    """The first and the last day of the plan."""
    return today + timedelta(days=1), months_before(today, -12)


def plan_months(today: date) -> list[date]:
    """The first day of each month that `plan` covers. The 12 months from tomorrow on touch
    13 of them, unless they start with a month: the first and the last are then partial."""
    first_day, last_day = _plan_window(today)
    month = first_day.replace(day=1)
    months = []
    while month <= last_day:
        months.append(month)
        month = months_before(month, -1)
    return months


def pending(
    published: Iterable[PublishedDividend],
    quantities: Quantities,
    payments: Iterable[tuple[date, float]],
    first_income: date | None,
    today: date,
) -> list[ExpectedDividend]:
    """What the last 12 months should have paid and did not, oldest first.

    `payments`: date and net amount of the dividends received by this Position.
    `first_income`: the first Income known in the Envelope. Before it, a missing payment
    only means that nothing was imported yet.
    """
    if first_income is None:
        return []
    past = [
        (row, quantity)
        for row in _with_projections(published)
        if not row.is_projection
        and row.ex_date <= today
        and (quantity := _held_the_day_before(quantities, row.ex_date))
    ]
    settled = _settled([row.ex_date for row, _ in past], payments)
    start = max(months_before(today, 12), first_income)
    return [
        _expected(
            row,
            quantity,
            NOT_RECEIVED if today - row.ex_date > NOT_RECEIVED_AFTER else PENDING,
        )
        for row, quantity in past
        if row.ex_date > start and row.ex_date not in settled
    ]


def _with_projections(published: Iterable[PublishedDividend]) -> list[_Dated]:
    """Everything published, and the projections that none of it replaces, by date."""
    events = sorted(published, key=lambda event: event.ex_date)
    projected = [months_before(event.ex_date, -12) for event in events]  # same positions
    replaced = _replaced([event.ex_date for event in events], projected)

    rows: list[_Dated] = []
    last_paid: _Dated | None = None
    for n, event in enumerate(events):
        amount, currency = event.amount, event.currency
        if amount is None:
            # The dividend it repeats came earlier: its own amount is already found.
            model = rows[replaced[n]] if n in replaced else last_paid
            if model is not None:
                amount, currency = model.amount, model.currency
        is_estimated = event.amount is None
        row = _Dated(
            ex_date=event.ex_date,
            pay_date=event.pay_date,
            amount=amount,
            currency=currency,
            is_projection=False,
            amount_is_estimated=is_estimated,
        )
        rows.append(row)
        if not is_estimated:
            last_paid = row

    taken = set(replaced.values())
    rows += [
        _Dated(
            ex_date=day,
            pay_date=None,
            amount=rows[n].amount,
            currency=rows[n].currency,
            is_projection=True,
            amount_is_estimated=True,
        )
        for n, day in enumerate(projected)
        if n not in taken
    ]
    return sorted(rows, key=lambda row: row.ex_date)


def _replaced(ex_dates: list[date], projected: list[date]) -> dict[int, int]:
    """Which projection each Ex-dividend date replaces (positions in both lists). The closest
    pairs are made first, so that a date never takes the projection of a closer one."""
    pairs = sorted(
        (abs(ex_date - day), n, p)
        for n, ex_date in enumerate(ex_dates)
        for p, day in enumerate(projected)
        if abs(ex_date - day) <= REPLACES_WITHIN
    )
    replaced: dict[int, int] = {}
    taken: set[int] = set()
    for _, n, p in pairs:
        if n not in replaced and p not in taken:
            replaced[n] = p
            taken.add(p)
    return replaced


def _held_the_day_before(quantities: Quantities, ex_date: date) -> float:
    return next((held for day, held in reversed(quantities) if day < ex_date), 0.0)


def _settled(ex_dates: list[date], payments: Iterable[tuple[date, float]]) -> set[date]:
    received: dict[date, float] = {}
    for pay_date, net in payments:
        ex_date = max((day for day in ex_dates if day < pay_date), default=None)
        if ex_date is not None and pay_date - ex_date <= SETTLES_WITHIN:
            received[ex_date] = received.get(ex_date, 0.0) + net
    return {ex_date for ex_date, net in received.items() if net > SMALLEST_PAYMENT}


def _expected(row: _Dated, quantity: float, status: str) -> ExpectedDividend:
    return ExpectedDividend(
        ex_date=row.ex_date,
        pay_date=row.pay_date,
        amount_per_share=row.amount,
        amount_is_estimated=row.amount_is_estimated,
        currency=row.currency,
        quantity=quantity,
        status=status,
    )
