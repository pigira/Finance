"""Share splits and past closes: pure functions, no I/O, no database.

A provider divides every close before a split by its ratio, bonus shares included (one new
share for ten: 1.1). The quantities are used as typed, so a past value is only right with closes
in the same unit as them:

* quantities left as they were on the day (new shares are entered on their own, or were paid in
  cash): the close really quoted that day;
* purchases corrected after the split, as the README asks for: the divided close.

The prices typed with the purchases and Sales tell which: one of the two is close to them.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import combinations

from app.providers.base import ShareSplit


@dataclass(frozen=True)
class Close:
    day: date
    price: float
    read_on: date  # it is divided by the splits known by then, not by the later ones


def match_quantities(
    closes: Sequence[Close], splits: Iterable[ShareSplit], trades: Iterable[tuple[date, float]]
) -> list[float]:
    """The price of each of `closes`, in the unit of the quantities as typed.
    `trades`: the day and the market price per share of purchases and Sales."""
    splits = list(splits)
    quoted = {
        close.day: close.price
        * _ratio(split for split in splits if close.day < split.ex_date <= close.read_on)
        for close in closes
    }
    known = [(day, price, quoted[day]) for day, price in trades if price > 0 and day in quoted]
    corrected = _corrected(splits, known)
    return [
        quoted[close.day] / _ratio(split for split in corrected if close.day < split.ex_date)
        for close in closes
    ]


def _corrected(
    splits: Sequence[ShareSplit], trades: Sequence[tuple[date, float, float]]
) -> tuple[ShareSplit, ...]:
    """The splits for which the trades before them were corrected: those that bring the quotes
    closest to the typed prices. `trades`: day, typed price, price quoted that day."""
    told = [split for split in splits if any(day < split.ex_date for day, _, _ in trades)]

    def distance(chosen: tuple[ShareSplit, ...]) -> float:
        return sum(
            abs(math.log(typed * _ratio(s for s in chosen if day < s.ex_date) / quote))
            for day, typed, quote in trades
        )

    choices = (chosen for size in range(len(told) + 1) for chosen in combinations(told, size))
    return min(choices, key=distance)  # the first, hence the fewest, when equal


def _ratio(splits: Iterable[ShareSplit]) -> float:
    return math.prod(split.ratio for split in splits)
