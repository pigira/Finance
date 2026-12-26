"""What a set of holdings gained: the Total gain, the Period gains and the points of the chart.
Pure functions, no I/O, no database: services/curves.py describes the holdings.

    gain = value - Net contributions + Income that was not reinvested

A Reinvested dividend is already in the value, through the Lot it paid for. That Lot is left out
of the Net contributions, at its cost on its own date (see docs/adr/0002). The Total gain is the
gain "since purchase", the Period that starts before everything.

A Period gain is only right when it is worked out on the first day of its Period and on every day
with a purchase or a Sale. `Holdings` adds these days itself: callers only suggest days to draw.
"""

from collections.abc import Collection, Hashable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property

from app.calc import (
    KnownValues,
    Lot,
    Movement,
    Series,
    allocate,
    days_to_keep,
    in_fifo_order,
    last_at,
    months_before,
    open_quantities,
)

ONE_DAY = timedelta(days=1)
SMALLEST_CAPITAL_EUR = 0.01  # below: zero, but for the float residues of what was sold


# ---- what is held -----------------------------------------------------------------


@dataclass(frozen=True)
class PositionHistory:
    """One Position over time: one Asset in one Envelope, still open or not."""

    movements: Sequence[Movement]  # in order of entry, as for `calc.allocate`; at least one
    prices: KnownValues
    rates: KnownValues | None  # None for an EUR asset


@dataclass(frozen=True)
class ReceivedIncome:
    pay_date: date
    net_eur: float
    # The key of the Lot that a Reinvested dividend paid for: that of its Movement.
    linked_lot: Hashable | None


# ---- what it gained ---------------------------------------------------------------


@dataclass(frozen=True)
class HistoryPoint:
    """At the end of `day`."""

    day: date
    value_eur: float
    contributions_eur: float  # Net contributions since the first purchase
    bought_eur: float  # the same without taking the Sales off: all that was ever bought
    income_eur: float  # all the Income received so far
    reinvested_eur: float  # the part of it that paid for Lots: already in the value

    @property
    def gain_eur(self) -> float:
        """The Total gain."""
        kept_as_cash = self.income_eur - self.reinvested_eur
        return self.value_eur - self.contributions_eur + kept_as_cash


@dataclass(frozen=True)
class PeriodGain:
    """From the start of a Period to `day`."""

    day: date
    gain_eur: float
    # The value at the start, plus everything bought since: a Sale takes nothing off.
    invested_eur: float

    @property
    def performance(self) -> float | None:
        """The Period performance; since the first purchase, the Total performance. None when
        nothing was held nor bought."""
        if self.invested_eur < SMALLEST_CAPITAL_EUR:
            return None
        return self.gain_eur / self.invested_eur


@dataclass(frozen=True)
class PartCurve:
    first: date  # its first purchase
    points: list[HistoryPoint]  # on the same days as the whole
    # By code of Period, for each point of the whole in it: the Period performance of the part.
    # 0 the day before its first purchase, None before that.
    performances: dict[str, list[float | None]]


@dataclass(frozen=True)
class Curve:
    points: list[HistoryPoint]  # from the first purchase to today
    # By code of Period: what was gained from its start to each of its points.
    gains: dict[str, list[PeriodGain]]
    parts: list[PartCurve]  # as many as asked for, in the same order


@dataclass(frozen=True)
class Holdings:
    """Some Positions, Closed ones included, and the Income they are shown with. A linked Lot
    and its Income go together."""

    positions: Sequence[PositionHistory]
    income: Sequence[ReceivedIncome]  # in any order; some may belong to no Position (interest)
    today: date

    def gains(self) -> dict[str, PeriodGain]:
        """The gain of each whole Period, by code. "all", since the first purchase, is the Total
        gain. All zero without any Position nor Income."""
        points = self._points(self._covered(self._trade_days | set(self.starts.values())))
        return {code: gains[-1] for code, gains in self._gains(points).items()}

    def curve(self, days: Iterable[date], parts: Sequence["Holdings"] = ()) -> Curve | None:
        """None without any Position. `days`: those worth a point, such as the days with a known
        price; the older ones are thinned out. `parts` splits it: together they must hold all of
        its Positions, each once, and each part at least one."""
        if not self.positions:
            return None
        # And the day before: the step made by a purchase, a Sale or an Income must not look
        # like a slope.
        steps = self._trade_days | {day for day, _total in self._income_so_far}
        needed = steps | {day - ONE_DAY for day in steps} | set(self.starts.values())
        shown = days_to_keep(self._covered(needed | set(days)), self.today, also=needed)
        points = self._points(shown)
        return Curve(points, self._gains(points), [self._part(part, shown) for part in parts])

    @cached_property
    def first(self) -> date:
        """The first purchase; without any, the first Income; without any either, today."""
        days = self._trade_days or {row.pay_date for row in self.income}
        return min(days, default=self.today)

    @cached_property
    def starts(self) -> dict[str, date]:
        """The day whose closing value each Period starts from, by code; at the earliest the day
        before the first purchase: nothing was held yet, so that the purchase and its fees are
        part of the Period."""
        before_all = self.first - ONE_DAY
        calendar = _calendar_starts(self.today)
        return {code: max(day, before_all) for code, day in calendar.items()} | {"all": before_all}

    @cached_property
    def _trade_days(self) -> set[date]:
        return {move.trade_date for position in self.positions for move in position.movements}

    @cached_property
    def _income_so_far(self) -> Series:
        return _running_total((row.pay_date, row.net_eur) for row in self.income)

    def _covered(self, days: Collection[date]) -> list[date]:
        """Those from the first purchase to today, and today."""
        return sorted(day for day in {*days, self.today} if self.first <= day <= self.today)

    def _points(self, days: Sequence[date]) -> list[HistoryPoint]:
        linked_lots = {row.linked_lot for row in self.income if row.linked_lot is not None}
        values = [0.0] * len(days)
        contributions = [0.0] * len(days)
        bought = [0.0] * len(days)
        reinvested = [0.0] * len(days)
        for position in self.positions:
            quantities = open_quantities(position.movements)
            paid_in = _net_contributions(position.movements, linked_lots)
            lots = [
                (move.key in linked_lots, (move.trade_date, move.content.cost_eur))
                for move in position.movements
                if isinstance(move.content, Lot)
            ]
            linked_costs = _running_total(cost for is_linked, cost in lots if is_linked)
            costs = _running_total(cost for is_linked, cost in lots if not is_linked)
            for index, day in enumerate(days):
                contributions[index] += last_at(paid_in, day) or 0.0
                bought[index] += last_at(costs, day) or 0.0
                reinvested[index] += last_at(linked_costs, day) or 0.0
                quantity = last_at(quantities, day)
                if quantity:
                    price = position.prices.on(day) or 0.0
                    rate = position.rates.on(day) if position.rates else None
                    values[index] += quantity * price / (rate or 1.0)
        return [
            HistoryPoint(
                day=day,
                value_eur=values[index],
                contributions_eur=contributions[index],
                bought_eur=bought[index],
                income_eur=last_at(self._income_so_far, day) or 0.0,
                reinvested_eur=reinvested[index],
            )
            for index, day in enumerate(days)
        ]

    def _gains(self, points: Sequence[HistoryPoint]) -> dict[str, list[PeriodGain]]:
        """The Period gain at each of `points` from the start of each Period on, by code."""
        return {
            code: _period_gains(points, start, self._income_before(code))
            for code, start in self.starts.items()
        }

    def _income_before(self, code: str) -> float:
        """The Income already received when a Period starts. Interest can come before the first
        purchase: "since purchase" counts it, being the Total gain, and so does any other Period
        in which it was paid. Hence the days of the calendar here."""
        if code == "all":
            return 0.0
        return last_at(self._income_so_far, _calendar_starts(self.today)[code]) or 0.0

    def _part(self, part: "Holdings", days: Sequence[date]) -> PartCurve:
        points = part._points(days)
        # From its own first purchase, like the figure of its row: its last point is that figure.
        own_gains = part._gains([point for point in points if point.day >= part.first])
        performances: dict[str, list[float | None]] = {}
        for code, start in self.starts.items():
            known: dict[date, float | None] = {part.first - ONE_DAY: 0.0}
            known |= {gain.day: gain.performance for gain in own_gains[code]}
            performances[code] = [known.get(day) for day in days if day >= start]
        return PartCurve(part.first, points, performances)


# ---- the maths ----------------------------------------------------------------------


def _calendar_starts(today: date) -> dict[str, date]:
    """Where each Period but "all" starts, whenever the first purchase was. YTD starts from the
    last close of the previous year."""
    return {
        "1w": today - timedelta(days=7),
        "1m": months_before(today, 1),
        "3m": months_before(today, 3),
        "ytd": date(today.year - 1, 12, 31),
        "1y": months_before(today, 12),
        "5y": months_before(today, 60),
    }


def _period_gains(
    points: Sequence[HistoryPoint], start: date, income_before: float
) -> list[PeriodGain]:
    """Purchases and Sales count from the end of their day, like the value. Only the very first
    purchase opens its Period, and counts in full from the start."""
    inside = [point for point in points if point.day >= start]
    if not inside:
        return []
    opening = inside[0]
    if opening.day > start:  # nothing was held yet
        opening = HistoryPoint(opening.day, 0.0, 0.0, 0.0, income_before, 0.0)
    return [
        PeriodGain(
            day=point.day,
            gain_eur=point.gain_eur - opening.gain_eur,
            invested_eur=opening.value_eur + point.bought_eur - opening.bought_eur,
        )
        for point in inside
    ]


def _net_contributions(
    history: Sequence[Movement], linked_lots: Collection[Hashable]
) -> list[tuple[date, float]]:
    """Net contributions of a Position in EUR, at the end of each day on which they changed:
    fees counted, each purchase and Sale at its own FX rate. The linked Lots add nothing."""
    realized = allocate(history).realized
    by_date: dict[date, float] = {}
    total = 0.0
    for movement in in_fifo_order(history):
        content = movement.content
        if isinstance(content, Lot):
            total += 0.0 if movement.key in linked_lots else content.cost_eur
        else:
            # Not from the Sale itself: only the quantity that was held counts as sold.
            total -= realized[movement.key].proceeds_eur
        by_date[movement.trade_date] = total
    return list(by_date.items())


def _running_total(amounts: Iterable[tuple[date, float]]) -> list[tuple[date, float]]:
    """The sum of `amounts` so far, at the end of each day that has one, oldest first."""
    by_date: dict[date, float] = {}
    total = 0.0
    for day, amount in sorted(amounts):
        total += amount
        by_date[day] = total
    return list(by_date.items())
