"""Portfolio maths: pure functions, no I/O, no FastAPI, no database.

Conventions
-----------
* "local" means the asset's listing currency (USD for MSFT, GBP for an LSE ETF).
* An FX rate is always "units of foreign currency per 1 EUR" (EURUSD = 1.0900
  means 1 EUR buys 1.09 USD). Converting a local amount to EUR therefore
  *divides* by the rate. For an EUR asset the rate is 1.0.
* Everything is a float; rounding happens only when values are displayed.

FX decomposition
----------------
The EUR return of a foreign asset is split into two factors:

    1 + pl_pct = (1 + local_perf) * (1 + fx_effect)

    local_perf = value_local / cost_local - 1    (what the asset did in its currency)
    fx_effect  = r_buy / r_now - 1               (what the currency did against EUR)

fx_effect is positive when the foreign currency got stronger: fewer units of
it are now needed per EUR (r_now < r_buy), so the holding is worth more EUR.

The same split exists as EUR amounts that add up exactly to pl_eur:

    pl_local_eur  = (value_local - cost_local) / r_buy   (local gain at the purchase rate)
    fx_effect_eur = value_local / r_now - value_local / r_buy

Sales
-----
A Sale consumes the oldest Lots of its Position first (FIFO, see docs/adr/0001). The
allocation is derived from the whole history by `allocate`, never stored. A Lot sold in
part is cut in proportion to quantity, purchase fees included; the fees of a Sale are
shared the same way between the Lots it consumes, and lower its proceeds.

Realized P/L is the P/L above with the proceeds in place of today's value and the rate of
the Sale in place of today's rate, so its FX split is the same.

Discount gain
-------------
    discount gain = (market price - unit price) x quantity, on the acquisition date

converted at the purchase rate, fees excluded. The cost basis stays the unit price, so
this gain is already part of the P/L: it is shown beside it, never added to it.

Estimated costs
---------------
What holding a Position in its Envelope costs, at today's values (see
GLOSSARY.md). Percentages are given as typed (0.5 means 0.5 %), amounts in EUR.

    annual cost = (management % + custody % + ongoing charges %) x value
                  + custody fee per Position + account fee x value / Envelope value
    order fee   = max(order fee % x value, order fee minimum)   (selling it all at once)
    exit tax    = rate x max(0, sum over the Envelope of
                  (value - cost - discount already taxed - order fee)),
                  split over the Positions with a gain, in proportion to that gain
    exit cost   = order fee + its share of the exit tax

An Envelope whose exit tax is not filled in has an unknown tax (None), never 0. A
total over several Envelopes keeps the part that is known, flagged as incomplete.

Value over time
---------------
    value(day)             = sum of Open quantity x price x 1 / FX rate, all three on that day
    Net contributions(day) = cost of the Lots bought so far - proceeds of the Sales so far
    Total gain(day)        = value - Net contributions + Income not reinvested
                           = Unrealized P/L + Realized P/L + Income

Income counts from its payment date on, net, at the FX rate of that date. A Lot paid for by a
recorded Reinvested dividend (a "linked" Lot) is left out of the Net contributions: its cost is
the part of the Income that was reinvested (docs/adr/0002).

Purchases and Sales count from their own day on. A published price or rate holds until the
next one; where none is published, the known prices are joined by straight lines.
"""

from bisect import bisect_right
from collections.abc import Collection, Hashable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import cached_property

EUR = "EUR"

# Quantities closer than this are the same: 0.1 + 0.2 bought is 0.3 sold, although the
# floats differ. It is also the precision of a quantity in the forms (8 decimals).
QUANTITY_DECIMALS = 8
QUANTITY_TOLERANCE = 10**-QUANTITY_DECIMALS


@dataclass(frozen=True)
class Lot:
    """One purchase, as entered by the user."""

    quantity: float
    unit_price: float  # in the asset currency
    fees: float  # in the asset currency
    fx_rate_buy: float  # asset-currency units per 1 EUR at purchase; 1.0 for EUR
    # Per share on the acquisition date, asset currency. None: same as unit_price.
    market_price: float | None = None

    @property
    def cost_eur(self) -> float:
        return (self.quantity * self.unit_price + self.fees) / self.fx_rate_buy


@dataclass(frozen=True)
class Sale:
    """One Sale, as entered by the user."""

    quantity: float
    unit_price: float  # in the asset currency
    fees: float  # in the asset currency
    fx_rate: float  # asset-currency units per 1 EUR on the day of the Sale; 1.0 for EUR


@dataclass(frozen=True)
class Movement:
    """A Lot or a Sale in the history of one Position."""

    key: Hashable  # how the caller recognises it in an Allocation
    trade_date: date
    content: Lot | Sale


@dataclass(frozen=True)
class Market:
    """Current market data for one asset."""

    last_price: float  # raw quote, as published (8250 for a quote in pence)
    price_scale: float  # quote unit -> asset currency (0.01 for GBX, else 1.0)
    fx_rate_now: float  # asset-currency units per 1 EUR now; 1.0 for EUR


@dataclass(frozen=True)
class LotResult:
    quantity: float
    cost_local: float
    cost_eur: float
    value_local: float
    value_eur: float
    pl_eur: float
    pl_pct: float
    local_perf: float
    fx_effect: float
    pl_local_eur: float
    fx_effect_eur: float
    # Part of the P/L, not an addition to it.
    discount_gain_local: float
    discount_gain_eur: float


@dataclass(frozen=True)
class SaleResult:
    """What a Sale realized, over all the Lots it consumed."""

    quantity: float
    cost_local: float
    cost_eur: float  # cost of the quantity sold, at the FX rate of each purchase
    proceeds_local: float  # net of the fees of the Sale
    proceeds_eur: float  # at the FX rate of the Sale
    pl_eur: float
    pl_pct: float  # on the cost of the quantity sold
    local_perf: float
    fx_effect: float
    pl_local_eur: float
    fx_effect_eur: float
    # Part of the P/L, not an addition to it.
    discount_gain_local: float
    discount_gain_eur: float


@dataclass(frozen=True)
class Allocation:
    """The history of one Position, once every Sale has consumed its Lots."""

    # What is left of each Lot, oldest first. A Lot sold in full is absent.
    open_lots: dict[Hashable, Lot]
    realized: dict[Hashable, SaleResult]  # one per Sale, oldest first
    # Sales above the Open quantity at their date, oldest first. The services refuse to
    # save one; should one exist anyway, only the quantity held counts as sold.
    oversold: list[Movement]


@dataclass(frozen=True)
class AssetResult:
    quantity: float
    cost_local: float
    cost_eur: float
    value_local: float
    value_eur: float
    pl_eur: float
    pl_pct: float
    pru_eur: float  # "prix de revient unitaire": average EUR cost per unit, fees included
    local_perf: float
    fx_effect: float
    pl_local_eur: float
    fx_effect_eur: float
    discount_gain_local: float
    discount_gain_eur: float


@dataclass(frozen=True)
class PortfolioResult:
    value_eur: float
    cost_eur: float  # Invested: the open quantity only
    pl_eur: float
    pl_pct: float
    fx_effect_eur: float
    fx_effect_pct: float
    discount_gain_eur: float


@dataclass(frozen=True)
class RealizedResult:
    """What several Sales realized together, whatever their Asset or currency."""

    cost_eur: float  # cost of the quantities sold
    pl_eur: float
    pl_pct: float
    fx_effect_eur: float
    fx_effect_pct: float


@dataclass(frozen=True)
class TotalPerformance:
    """Unrealized plus Realized P/L, plus Income."""

    pl_eur: float
    # On the cost of every Lot ever bought, sold quantities included, but for the linked ones.
    # None for a gain without any such Lot: there is nothing to compare it with.
    pl_pct: float | None


def safe_ratio(numerator: float, denominator: float) -> float:
    """Divide, returning 0.0 instead of failing when the denominator is 0."""
    if denominator == 0:
        return 0.0
    return numerator / denominator


def scaled_price(market: Market) -> float:
    """Last price in the asset currency (8250 GBp * 0.01 = 82.50 GBP)."""
    return market.last_price * market.price_scale


def compute_lot(lot: Lot, market: Market) -> LotResult:
    """Value one purchase at the current market price and FX rate."""
    return _value_lot(lot, lot.quantity * scaled_price(market), market.fx_rate_now)


def _value_lot(lot: Lot, value_local: float, r_now: float) -> LotResult:
    """P/L of a Lot against what it is worth (or was sold for), at the FX rate `r_now`."""
    r_buy = lot.fx_rate_buy

    # Fees are part of the cost: they lower the P/L from day one.
    cost_local = lot.quantity * lot.unit_price + lot.fees
    cost_eur = cost_local / r_buy
    value_eur = value_local / r_now
    pl_eur = value_eur - cost_eur

    # What the holding would be worth in EUR had the FX rate not moved since purchase.
    value_eur_at_buy_rate = value_local / r_buy

    market_price = lot.unit_price if lot.market_price is None else lot.market_price
    discount_gain_local = (market_price - lot.unit_price) * lot.quantity

    return LotResult(
        quantity=lot.quantity,
        cost_local=cost_local,
        cost_eur=cost_eur,
        value_local=value_local,
        value_eur=value_eur,
        pl_eur=pl_eur,
        pl_pct=safe_ratio(pl_eur, cost_eur),
        local_perf=safe_ratio(value_local, cost_local) - 1 if cost_local else 0.0,
        fx_effect=r_buy / r_now - 1,
        pl_local_eur=value_eur_at_buy_rate - cost_eur,
        fx_effect_eur=value_eur - value_eur_at_buy_rate,
        discount_gain_local=discount_gain_local,
        discount_gain_eur=discount_gain_local / r_buy,
    )


def compute_asset(lots: Sequence[LotResult]) -> AssetResult:
    """Aggregate the lots of one asset.

    Percentages are recomputed from the sums. Averaging the lots' percentages
    would be wrong because the lots do not have the same size.
    """
    quantity = sum(lot.quantity for lot in lots)
    cost_local = sum(lot.cost_local for lot in lots)
    cost_eur = sum(lot.cost_eur for lot in lots)
    value_local = sum(lot.value_local for lot in lots)
    value_eur = sum(lot.value_eur for lot in lots)
    pl_eur = sum(lot.pl_eur for lot in lots)

    pl_pct = safe_ratio(pl_eur, cost_eur)
    local_perf = safe_ratio(value_local, cost_local) - 1 if cost_local else 0.0
    # Chosen so that (1 + local_perf) * (1 + fx_effect) - 1 == pl_pct also holds per asset.
    fx_effect = safe_ratio(1 + pl_pct, 1 + local_perf) - 1 if local_perf != -1 else 0.0

    return AssetResult(
        quantity=quantity,
        cost_local=cost_local,
        cost_eur=cost_eur,
        value_local=value_local,
        value_eur=value_eur,
        pl_eur=pl_eur,
        pl_pct=pl_pct,
        pru_eur=safe_ratio(cost_eur, quantity),
        local_perf=local_perf,
        fx_effect=fx_effect,
        pl_local_eur=sum(lot.pl_local_eur for lot in lots),
        fx_effect_eur=sum(lot.fx_effect_eur for lot in lots),
        discount_gain_local=sum(lot.discount_gain_local for lot in lots),
        discount_gain_eur=sum(lot.discount_gain_eur for lot in lots),
    )


def compute_portfolio(assets: Sequence[AssetResult]) -> PortfolioResult:
    """Portfolio KPIs: plain sums across assets (every amount is already in EUR)."""
    value_eur = sum(asset.value_eur for asset in assets)
    cost_eur = sum(asset.cost_eur for asset in assets)
    pl_eur = sum(asset.pl_eur for asset in assets)
    fx_effect_eur = sum(asset.fx_effect_eur for asset in assets)

    # Mixed currencies cannot be summed in "local" terms, so the portfolio FX
    # effect is expressed against the value the portfolio would have today at
    # the purchase FX rates.
    value_eur_at_buy_rates = value_eur - fx_effect_eur

    return PortfolioResult(
        value_eur=value_eur,
        cost_eur=cost_eur,
        pl_eur=pl_eur,
        pl_pct=safe_ratio(pl_eur, cost_eur),
        fx_effect_eur=fx_effect_eur,
        fx_effect_pct=safe_ratio(fx_effect_eur, value_eur_at_buy_rates),
        discount_gain_eur=sum(asset.discount_gain_eur for asset in assets),
    )


# ---- Sales ----------------------------------------------------------------------


def allocate(history: Sequence[Movement]) -> Allocation:
    """Allocate the Sales of one Position (one Asset in one Envelope) to its Lots, FIFO.

    `history` is given in order of entry, which breaks ties: Lots and Sales are taken by
    date and, on the same day, Lots before Sales.
    """
    open_lots: dict[Hashable, Lot] = {}
    realized: dict[Hashable, SaleResult] = {}
    oversold: list[Movement] = []
    for movement in _in_fifo_order(history):
        if isinstance(movement.content, Lot):
            open_lots[movement.key] = movement.content
            continue
        sale = movement.content
        sold, missing = _consume(open_lots, sale.quantity)
        if missing:
            oversold.append(movement)
        realized[movement.key] = _compute_sale(sale, sold, missing)
    return Allocation(open_lots, realized, oversold)


def open_quantities(history: Sequence[Movement]) -> list[tuple[date, float]]:
    """The Open quantity of a Position at the end of each day on which it changed, oldest
    first. Same `history` and same rules as `allocate`: it is what the Lots have left."""
    open_lots: dict[Hashable, Lot] = {}
    by_date: dict[date, float] = {}
    for movement in _in_fifo_order(history):
        if isinstance(movement.content, Lot):
            open_lots[movement.key] = movement.content
        else:
            _consume(open_lots, movement.content.quantity)
        held = sum((lot.quantity for lot in open_lots.values()), 0.0)
        by_date[movement.trade_date] = round(held, QUANTITY_DECIMALS)  # drops float residues
    return list(by_date.items())


def _in_fifo_order(history: Sequence[Movement]) -> list[Movement]:
    """By date, Lots before Sales on the same day, then in the order given."""
    return sorted(history, key=lambda m: (m.trade_date, isinstance(m.content, Sale)))


def _consume(open_lots: dict[Hashable, Lot], quantity: float) -> tuple[list[Lot], float]:
    """Take `quantity` out of the oldest Lots, updating `open_lots`. Returns the parts
    taken, and the quantity that could not be (0 when the Lots were enough)."""
    sold: list[Lot] = []
    missing = quantity
    for key, lot in list(open_lots.items()):
        if lot.quantity - missing <= QUANTITY_TOLERANCE:
            sold.append(open_lots.pop(key))
            missing -= lot.quantity
            if missing <= QUANTITY_TOLERANCE:
                return sold, 0.0
        else:
            sold.append(_part_of(lot, missing))
            open_lots[key] = _part_of(lot, lot.quantity - missing)
            return sold, 0.0
    return sold, missing


def _part_of(lot: Lot, quantity: float) -> Lot:
    """`quantity` shares of a Lot, with their share of its purchase fees."""
    return replace(lot, quantity=quantity, fees=lot.fees * quantity / lot.quantity)


def _compute_sale(sale: Sale, sold: Sequence[Lot], missing: float) -> SaleResult:
    """Realized P/L of a Sale, from the parts of Lots it consumed."""
    proceeds_local = sale.quantity * sale.unit_price - sale.fees
    # Not sale.quantity: the parts may differ from it by a float residue, and the
    # proceeds must be shared out exactly.
    shared_over = sum(part.quantity for part in sold) + missing
    total = compute_asset(
        [
            _value_lot(part, proceeds_local * part.quantity / shared_over, sale.fx_rate)
            for part in sold
        ]
    )
    return SaleResult(
        quantity=total.quantity,
        cost_local=total.cost_local,
        cost_eur=total.cost_eur,
        proceeds_local=total.value_local,
        proceeds_eur=total.value_eur,
        pl_eur=total.pl_eur,
        pl_pct=total.pl_pct,
        local_perf=total.local_perf,
        fx_effect=total.fx_effect,
        pl_local_eur=total.pl_local_eur,
        fx_effect_eur=total.fx_effect_eur,
        discount_gain_local=total.discount_gain_local,
        discount_gain_eur=total.discount_gain_eur,
    )


def compute_realized(sales: Sequence[SaleResult]) -> RealizedResult:
    """Sum of several Sales. The FX effect in % follows `compute_portfolio`: it is measured
    against what the proceeds would have been at the purchase FX rates."""
    cost_eur = sum(sale.cost_eur for sale in sales)
    pl_eur = sum(sale.pl_eur for sale in sales)
    fx_effect_eur = sum(sale.fx_effect_eur for sale in sales)
    proceeds_at_buy_rates = sum(sale.proceeds_eur for sale in sales) - fx_effect_eur
    return RealizedResult(
        cost_eur=cost_eur,
        pl_eur=pl_eur,
        pl_pct=safe_ratio(pl_eur, cost_eur),
        fx_effect_eur=fx_effect_eur,
        fx_effect_pct=safe_ratio(fx_effect_eur, proceeds_at_buy_rates),
    )


def compute_total_performance(
    open_positions: PortfolioResult,
    realized: RealizedResult,
    income_eur: float = 0.0,
    reinvested_eur: float = 0.0,
) -> TotalPerformance:
    """`reinvested_eur`: the cost of the linked Lots, which the Income paid for."""
    pl_eur = open_positions.pl_eur + realized.pl_eur + income_eur
    # A Lot is either still open or sold, part by part: together, all that was ever bought.
    cost_eur = open_positions.cost_eur + realized.cost_eur - reinvested_eur
    if cost_eur < SMALLEST_CAPITAL_EUR:
        return TotalPerformance(pl_eur=pl_eur, pl_pct=None if pl_eur else 0.0)
    return TotalPerformance(pl_eur=pl_eur, pl_pct=pl_eur / cost_eur)


# ---- history --------------------------------------------------------------------

DAILY_MONTHS = 3  # recent enough for one point per day
SMALLEST_CAPITAL_EUR = 0.01  # below: zero, but for the float residues of what was sold


def months_before(day: date, months: int) -> date:
    """Same day `months` earlier, or the last day of that month when it is shorter."""
    month_index = day.year * 12 + day.month - 1 - months
    first = date(month_index // 12, month_index % 12 + 1, 1)
    next_month = (first + timedelta(days=31)).replace(day=1)
    return min(first + timedelta(days=day.day - 1), next_month - timedelta(days=1))


def days_to_keep(days: Iterable[date], today: date, also: Collection[date] = ()) -> list[date]:
    """The days worth a point on a curve, among `days`: all of them for the last 3 months;
    before that the last one of each week and of each year. The first one is kept, and so
    are those of `also`."""
    ordered = sorted(set(days))
    daily_from = months_before(today, DAILY_MONTHS)
    kept = []
    for index, day in enumerate(ordered):
        following = ordered[index + 1] if index + 1 < len(ordered) else None
        ends_a_span = (
            following is None
            or following.year != day.year
            or following.isocalendar()[:2] != day.isocalendar()[:2]
        )
        if index == 0 or day >= daily_from or ends_a_span or day in also:
            kept.append(day)
    return kept


# (day, value), oldest first.
Series = Sequence[tuple[date, float]]


def _last_at(series: Series, day: date) -> float | None:
    """The value on `day`, or the last one before it."""
    index = bisect_right(series, day, key=lambda known: known[0])
    return series[index - 1][1] if index else None


@dataclass(frozen=True)
class KnownValues:
    """What is known over time of a price (in the asset currency) or of an FX rate."""

    published: Series  # quotes: each holds until the next one
    # Prices of the purchases and Sales, and typed prices: they stand in for the quotes
    # before the first one.
    others: Series = ()
    # False: no longer quoted, `others` take over after the last quote too.
    is_quoted: bool = True

    def on(self, day: date) -> float | None:
        """None only when nothing is known at all."""
        if self.published and self.published[0][0] <= day:
            last_day = self.published[-1][0]
            if self.is_quoted or day <= last_day:
                return _last_at(self.published, day)
        return self._on_straight_lines(day)

    @cached_property
    def _all(self) -> Series:
        return sorted((dict(self.others) | dict(self.published)).items())

    def _on_straight_lines(self, day: date) -> float | None:
        """Flat before the first known value and after the last one."""
        known = self._all
        if not known:
            return None
        index = bisect_right(known, day, key=lambda value: value[0])
        if index == 0:
            return known[0][1]
        if index == len(known):
            return known[-1][1]
        (before, low), (after, high) = known[index - 1], known[index]
        return low + (high - low) * (day - before).days / (after - before).days


@dataclass(frozen=True)
class PositionHistory:
    """One Position over time: one Asset in one Envelope, still open or not."""

    movements: Sequence[Movement]  # in order of entry, as for `allocate`
    prices: KnownValues
    rates: KnownValues | None  # None for an EUR asset
    # Keys of its linked Lots: paid for by a recorded Reinvested dividend.
    linked_lots: Collection[Hashable] = ()


@dataclass(frozen=True)
class HistoryPoint:
    """At the end of `day`."""

    day: date
    value_eur: float
    contributions_eur: float  # Net contributions since the first purchase
    bought_eur: float  # the same without taking the Sales off: all that was ever bought
    income_eur: float = 0.0  # all the Income received so far
    reinvested_eur: float = 0.0  # the part of it that paid for Lots: already in the value

    @property
    def gain_eur(self) -> float:
        """The Total gain."""
        kept_as_cash = self.income_eur - self.reinvested_eur
        return self.value_eur - self.contributions_eur + kept_as_cash


def value_history(
    positions: Sequence[PositionHistory], days: Sequence[date], income: Series = ()
) -> list[HistoryPoint]:
    """Value, Net contributions and purchases of several Positions together, on each of `days`.
    `income`: all that was received so far, at each payment date (`running_total`)."""
    values = [0.0] * len(days)
    contributions = [0.0] * len(days)
    bought = [0.0] * len(days)
    reinvested = [0.0] * len(days)
    for position in positions:
        quantities = open_quantities(position.movements)
        paid_in = net_contributions(position.movements, position.linked_lots)
        lots = [
            (movement.key in position.linked_lots, (movement.trade_date, movement.content.cost_eur))
            for movement in position.movements
            if isinstance(movement.content, Lot)
        ]
        linked_costs = running_total(cost for is_linked, cost in lots if is_linked)
        costs = running_total(cost for is_linked, cost in lots if not is_linked)
        for index, day in enumerate(days):
            contributions[index] += _last_at(paid_in, day) or 0.0
            bought[index] += _last_at(costs, day) or 0.0
            reinvested[index] += _last_at(linked_costs, day) or 0.0
            quantity = _last_at(quantities, day)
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
            income_eur=_last_at(income, day) or 0.0,
            reinvested_eur=reinvested[index],
        )
        for index, day in enumerate(days)
    ]


def running_total(amounts: Iterable[tuple[date, float]]) -> list[tuple[date, float]]:
    """The sum of `amounts` so far, at the end of each day that has one, oldest first."""
    by_date: dict[date, float] = {}
    total = 0.0
    for day, amount in sorted(amounts):
        total += amount
        by_date[day] = total
    return list(by_date.items())


def net_contributions(
    history: Sequence[Movement], linked_lots: Collection[Hashable] = ()
) -> list[tuple[date, float]]:
    """Net contributions of a Position in EUR, at the end of each day on which they changed:
    fees counted, each purchase and Sale at its own FX rate. The Lots whose key is in
    `linked_lots` add nothing."""
    realized = allocate(history).realized
    by_date: dict[date, float] = {}
    total = 0.0
    for movement in _in_fifo_order(history):
        content = movement.content
        if isinstance(content, Lot):
            total += 0.0 if movement.key in linked_lots else content.cost_eur
        else:
            # Not from the Sale itself: only the quantity that was held counts as sold.
            total -= realized[movement.key].proceeds_eur
        by_date[movement.trade_date] = total
    return list(by_date.items())


def period_starts(today: date, first: date) -> dict[str, date]:
    """The day whose closing value each Period starts from, by code; at the earliest the day
    before `first`, the first purchase: nothing was held yet, so that the purchase and its
    fees are part of the Period. YTD starts from the last close of the previous year."""
    before_all = first - timedelta(days=1)
    starts = {code: max(start, before_all) for code, start in _calendar_starts(today).items()}
    return starts | {"all": before_all}


def _calendar_starts(today: date) -> dict[str, date]:
    """Where each Period but "all" starts, whenever the first purchase was."""
    return {
        "1w": today - timedelta(days=7),
        "1m": months_before(today, 1),
        "3m": months_before(today, 3),
        "ytd": date(today.year - 1, 12, 31),
        "1y": months_before(today, 12),
        "5y": months_before(today, 60),
    }


def income_before_periods(income: Series, today: date) -> dict[str, float]:
    """The Income already received when each Period starts, by code. Interest can come before
    the first purchase: "since purchase" counts it, being the Total gain, and so does any
    other Period in which it was paid. Hence the days of the calendar here."""
    before = {code: _last_at(income, day) or 0.0 for code, day in _calendar_starts(today).items()}
    return before | {"all": 0.0}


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


def period_gains(
    points: Sequence[HistoryPoint], start: date, income_before: float = 0.0
) -> list[PeriodGain]:
    """The Period gain at each of `points` from `start` on, the last one being that of the
    whole Period. `points` must include `start` (unless nothing was bought yet) and every
    day with a purchase or a Sale.

    Purchases and Sales count from the end of their day, like the value. Only the very first
    purchase opens its Period, and counts in full from the start.

    `income_before`: see `income_before_periods`; for a Period that starts before `points`.
    """
    inside = [point for point in points if point.day >= start]
    if not inside:
        return []
    opening = inside[0]
    if opening.day > start:  # nothing was held yet
        opening = HistoryPoint(opening.day, 0.0, 0.0, 0.0, income_before)

    gains = []
    for point in inside:
        gains.append(
            PeriodGain(
                day=point.day,
                gain_eur=point.gain_eur - opening.gain_eur,
                invested_eur=opening.value_eur + point.bought_eur - opening.bought_eur,
            )
        )
    return gains


# ---- estimated costs ------------------------------------------------------------


@dataclass(frozen=True)
class Position:
    """What the cost estimates need to know about one Position (an Asset in this Envelope)."""

    value_eur: float
    cost_eur: float
    ongoing_charges_pct: float = 0.0  # the Asset's own Ongoing charges
    # Discount already taxed as income at acquisition: the exit tax leaves it out.
    taxed_discount_eur: float = 0.0


@dataclass(frozen=True)
class ExitTax:
    """The tax on the Envelope's gains if it were emptied today."""

    rate_before_pct: float
    # Both set, or neither (a single rate, as in a CTO).
    threshold_years: int | None = None
    rate_after_pct: float | None = None

    def rate_pct(self, opened_on: date, today: date) -> float:
        """The rate after the threshold applies from its anniversary on."""
        if self.threshold_years is None or self.rate_after_pct is None:
            return self.rate_before_pct
        anniversary = _add_years(opened_on, self.threshold_years)
        return self.rate_after_pct if today >= anniversary else self.rate_before_pct


def _add_years(day: date, years: int) -> date:
    """Same day `years` later; 29 February becomes 28 February in a common year."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


@dataclass(frozen=True)
class EnvelopeCosts:
    """The cost properties of an Envelope; a fee it does not charge is 0."""

    management_fee_pct: float = 0.0
    custody_fee_pct: float = 0.0
    custody_fee_per_position_eur: float = 0.0
    account_fee_eur: float = 0.0
    order_fee_pct: float = 0.0
    order_fee_min_eur: float = 0.0
    exit_tax: ExitTax | None = None  # None: not filled in, the tax is unknown


@dataclass(frozen=True)
class CostEstimate:
    annual_envelope_fees_eur: float  # what the Envelope charges each year
    annual_ongoing_charges_eur: float  # what the Asset itself charges each year
    order_fee_eur: float  # selling the whole Position in one order
    # Its share of the Envelope's Latent exit tax. None: unknown. For a total, the part
    # that is known, and exit_tax_complete says whether some part was unknown: the total
    # is then a lower bound (an unknown tax is never negative).
    exit_tax_eur: float | None
    exit_tax_complete: bool = True

    @property
    def annual_cost_eur(self) -> float:
        return self.annual_envelope_fees_eur + self.annual_ongoing_charges_eur

    @property
    def exit_cost_eur(self) -> float | None:
        if self.exit_tax_eur is None:
            return None
        return self.order_fee_eur + self.exit_tax_eur


def estimate_costs(
    positions: Sequence[Position], costs: EnvelopeCosts, opened_on: date, today: date
) -> list[CostEstimate]:
    """Estimated costs of each Position of one Envelope, in the order given."""
    envelope_value = sum(position.value_eur for position in positions)
    envelope_fees = [
        (costs.management_fee_pct + costs.custody_fee_pct) / 100 * position.value_eur
        + costs.custody_fee_per_position_eur
        + costs.account_fee_eur * safe_ratio(position.value_eur, envelope_value)
        for position in positions
    ]
    order_fees = [
        max(costs.order_fee_pct / 100 * position.value_eur, costs.order_fee_min_eur)
        for position in positions
    ]
    exit_taxes = _exit_tax_shares(positions, order_fees, costs.exit_tax, opened_on, today)
    return [
        CostEstimate(
            annual_envelope_fees_eur=envelope_fee,
            annual_ongoing_charges_eur=position.ongoing_charges_pct / 100 * position.value_eur,
            order_fee_eur=fee,
            exit_tax_eur=tax,
            exit_tax_complete=tax is not None,
        )
        for position, envelope_fee, fee, tax in zip(
            positions, envelope_fees, order_fees, exit_taxes, strict=True
        )
    ]


def _exit_tax_shares(
    positions: Sequence[Position],
    order_fees: Sequence[float],
    exit_tax: ExitTax | None,
    opened_on: date,
    today: date,
) -> list[float | None]:
    """The tax on the Envelope's net gain, split over the Positions with a gain."""
    if exit_tax is None:
        return [None] * len(positions)
    gains = [
        position.value_eur - position.cost_eur - position.taxed_discount_eur - fee
        for position, fee in zip(positions, order_fees, strict=True)
    ]
    total_tax = exit_tax.rate_pct(opened_on, today) / 100 * max(0.0, sum(gains))
    positive_gains = sum(gain for gain in gains if gain > 0)
    return [total_tax * safe_ratio(max(0.0, gain), positive_gains) for gain in gains]


def add_up_costs(estimates: Sequence[CostEstimate]) -> CostEstimate:
    """Costs of several Positions together. An unknown exit tax leaves the known part as a
    lower bound (exit_tax_complete False); the tax is unknown only if no part is known."""
    known_taxes = [
        estimate.exit_tax_eur for estimate in estimates if estimate.exit_tax_eur is not None
    ]
    return CostEstimate(
        annual_envelope_fees_eur=sum(estimate.annual_envelope_fees_eur for estimate in estimates),
        annual_ongoing_charges_eur=sum(
            estimate.annual_ongoing_charges_eur for estimate in estimates
        ),
        order_fee_eur=sum(estimate.order_fee_eur for estimate in estimates),
        exit_tax_eur=sum(known_taxes) if known_taxes or not estimates else None,
        exit_tax_complete=all(estimate.exit_tax_complete for estimate in estimates),
    )
