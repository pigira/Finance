"""Share splits and past closes: pure functions, no I/O, no database.

A provider divides every close before a split by its ratio, bonus shares included (one new
share for ten: 1.1). The quantities are used as typed, so a past value is only right with closes
in the same unit as them:

* quantities left as they were on the day (new shares are entered on their own, or were paid in
  cash): the close really quoted that day;
* purchases corrected after the split, as the README asks for: the divided close.

The prices typed with the purchases and Sales tell which: one of the two is close to them. When
they do not tell clearly, the quantities are taken as left as they were.
"""

import math
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations

from app.providers.base import ShareSplit

# A smaller split cannot be told from the price moves of a day, or from a discount.
SMALLEST_RATIO_TOLD = 1.05  # not told itself
SMALLEST_RATIO_TOLD_DESPITE_A_DISCOUNT = 2.0  # told
# How far a typed price must be from the quote, towards the divided one, to be a corrected one:
# 1 is all the way. Half would be the nearest of the two.
CLEARLY_CORRECTED = 0.75
# The close of a Friday stands for the weekend, and for the holidays around it.
OLDEST_CLOSE = timedelta(days=7)


@dataclass(frozen=True)
class Close:
    day: date
    price: float
    read_on: date  # it is divided by the splits known by then, not by the later ones


@dataclass(frozen=True)
class Trade:
    """What a purchase or a Sale says of the market price of its day, per share."""

    day: date
    price: float
    may_be_discounted: bool = False  # a price paid below the market, by an unknown amount

    def tells(self, split: ShareSplit) -> bool:
        """Whether its price shows if it was corrected after `split`."""
        if self.day >= split.ex_date:
            return False
        ratio = max(split.ratio, 1 / split.ratio)
        if self.may_be_discounted:
            return ratio >= SMALLEST_RATIO_TOLD_DESPITE_A_DISCOUNT
        return ratio > SMALLEST_RATIO_TOLD


def match_quantities(
    closes: Sequence[Close], splits: Iterable[ShareSplit], trades: Iterable[Trade]
) -> list[float]:
    """The price of each of `closes` (oldest first), in the unit of the quantities as typed."""
    splits = list(splits)
    days = [close.day for close in closes]
    quoted = [
        close.price * _ratio(s for s in splits if close.day < s.ex_date <= close.read_on)
        for close in closes
    ]

    def quoted_for(trade: Trade) -> float | None:
        """The last close by the day of `trade`, in the unit of that day."""
        last = bisect_right(days, trade.day) - 1
        if last < 0 or trade.day - days[last] > OLDEST_CLOSE:
            return None
        return quoted[last] / _ratio(s for s in splits if days[last] < s.ex_date <= trade.day)

    known = [(t, quote) for t in trades if t.price > 0 and (quote := quoted_for(t))]
    corrected = _corrected(splits, known)
    return [
        price / _ratio(split for split in corrected if day < split.ex_date)
        for day, price in zip(days, quoted, strict=True)
    ]


def _corrected(
    splits: Sequence[ShareSplit], trades: Sequence[tuple[Trade, float]]
) -> tuple[ShareSplit, ...]:
    """The splits for which the trades before them were corrected: those that bring the quotes
    clearly closer to the typed prices. `trades`: each with the price quoted for its day."""
    told = [split for split in splits if any(trade.tells(split) for trade, _ in trades)]
    # What a split must bring them closer by, to count as corrected.
    margin = {
        split: (2 * CLEARLY_CORRECTED - 1)
        * abs(math.log(split.ratio))
        * sum(trade.tells(split) for trade, _ in trades)
        for split in told
    }

    def distance(chosen: tuple[ShareSplit, ...]) -> float:
        return sum(margin[split] for split in chosen) + sum(
            abs(math.log(trade.price * _ratio(s for s in chosen if trade.tells(s)) / quote))
            for trade, quote in trades
        )

    choices = (chosen for size in range(len(told) + 1) for chosen in combinations(told, size))
    return min(choices, key=distance)  # the first, hence the fewest, when equal


def _ratio(splits: Iterable[ShareSplit]) -> float:
    return math.prod(split.ratio for split in splits)
