"""The gains of some holdings (app/gains.py), on plain data: no database, no prices to fetch."""

from datetime import date, timedelta

import pytest

from app.calc import KnownValues, Lot, Movement, Sale
from app.gains import Curve, Holdings, PeriodGain, PositionHistory, ReceivedIncome

TODAY = date(2026, 11, 16)
PERIODS = ["1w", "1m", "3m", "ytd", "1y", "5y", "all"]


def day(number: int) -> date:
    return date(2026, 1, number)


def buy(key: int, on: date, quantity: float, price: float, fees=0.0, rate=1.0) -> Movement:
    return Movement(key, on, Lot(quantity, price, fees, rate))


def sale(key: int, on: date, quantity: float, price: float, fees=0.0, rate=1.0) -> Movement:
    return Movement(key, on, Sale(quantity, price, fees, rate))


def position(
    movements: list[Movement], quotes: dict[date, float], rates: dict[date, float] | None = None
) -> PositionHistory:
    return PositionHistory(
        movements,
        KnownValues(sorted(quotes.items())),
        KnownValues(sorted(rates.items())) if rates else None,
    )


def cash(on: date, net_eur: float) -> ReceivedIncome:
    return ReceivedIncome(on, net_eur, linked_lot=None)


def lines(curve: Curve) -> dict[int, tuple[float, float]]:
    """Value and Net contributions, by day of January."""
    return {p.day.day: (round(p.value_eur, 2), round(p.contributions_eur, 2)) for p in curve.points}


def figures(gain: PeriodGain) -> tuple[float, float]:
    return pytest.approx(gain.gain_eur), pytest.approx(gain.invested_eur)


# ---- the two lines of the chart -----------------------------------------------------------


def test_a_purchase_and_a_sale_change_both_lines_on_their_day() -> None:
    movements = [
        buy(1, day(2), 10, 100, fees=5),
        buy(2, day(6), 5, 110, fees=5),
        sale(3, day(8), 12, 120, fees=10),
    ]
    quotes = {day(2): 100.0, day(5): 110.0, day(8): 120.0, day(9): 125.0}
    curve = Holdings([position(movements, quotes)], [], today=day(9)).curve(quotes)
    assert lines(curve) == {
        2: (1000, 1005),
        5: (1100, 1005),
        6: (1650, 1560),
        7: (1650, 1560),
        8: (360, 130),  # 1 560 - (12 x 120 - 10)
        9: (375, 130),
    }
    assert curve.points[-1].gain_eur == pytest.approx(245)


def test_a_position_sold_in_full_leaves_its_gain_in_the_contributions() -> None:
    movements = [buy(1, day(2), 10, 100), sale(2, day(5), 10, 130)]
    held = position(movements, {day(2): 100.0, day(5): 130.0})
    curve = Holdings([held], [], today=day(9)).curve([])
    assert lines(curve) == {2: (1000, 1000), 4: (1000, 1000), 5: (0, -300), 9: (0, -300)}


def test_a_foreign_position_uses_the_rate_of_each_day() -> None:
    movements = [buy(1, day(2), 10, 100, rate=1.25), sale(2, day(8), 5, 100, rate=1.0)]
    rates = {day(2): 1.25, day(5): 1.6, day(8): 1.0}
    curve = Holdings([position(movements, {day(2): 100.0}, rates)], [], today=day(8)).curve(rates)
    assert lines(curve) == {2: (800, 800), 5: (625, 800), 7: (625, 800), 8: (500, 300)}


def test_an_excess_sale_only_counts_what_was_held() -> None:
    movements = [buy(1, day(2), 10, 100), sale(2, day(5), 20, 100)]
    curve = Holdings([position(movements, {day(2): 100.0})], [], today=day(5)).curve([])
    assert lines(curve)[5] == (0, 0)


# ---- the days ----------------------------------------------------------------------------


def test_the_days_that_the_maths_needs_are_always_there() -> None:
    """Whatever days are suggested, and even where the older ones are thinned out."""
    bought, sold, paid = date(2020, 3, 3), date(2021, 6, 9), date(2022, 9, 14)
    held = position([buy(1, bought, 10, 100), sale(2, sold, 4, 120)], {bought: 100.0})
    holdings = Holdings([held], [cash(paid, 7)], TODAY)
    every_day = [bought + timedelta(days=n) for n in range((TODAY - bought).days + 100)]
    for suggested in ([], every_day):
        days = {point.day for point in holdings.curve(suggested).points}
        steps = {bought, sold, paid, sold - timedelta(days=1), paid - timedelta(days=1)}
        starts = {start for code, start in holdings.starts.items() if code != "all"}
        assert steps | {start for start in starts if start >= bought} | {TODAY} <= days
        assert min(days) == bought and max(days) == TODAY
    assert len(days) < 500  # thinned out


def test_periods_start_just_before_the_first_purchase_at_the_earliest() -> None:
    def starts(first: date) -> dict[str, date]:
        return Holdings([position([buy(1, first, 1, 1)], {})], [], TODAY).starts

    recent = starts(date(2026, 3, 2))
    assert list(recent) == PERIODS
    assert recent["1w"] == date(2026, 11, 9)
    assert recent["1m"] == date(2026, 10, 16)
    assert recent["3m"] == date(2026, 8, 16)
    assert recent["ytd"] == recent["1y"] == recent["5y"] == recent["all"] == date(2026, 3, 1)
    assert starts(date(2020, 3, 2))["ytd"] == date(2025, 12, 31)


# ---- the Period gains ----------------------------------------------------------------------


def test_a_purchase_counts_in_full_whenever_it_was_made() -> None:
    """The example of GitHub issue #11, on what was put in: buying more is not a gain."""
    movements = [buy(1, date(2025, 6, 2), 100, 100), buy(2, date(2026, 12, 1), 100, 100)]
    held = position(movements, {date(2025, 6, 2): 100.0, date(2026, 12, 31): 105.0})
    ytd = Holdings([held], [], today=date(2026, 12, 31)).gains()["ytd"]
    assert ytd.gain_eur == pytest.approx(1000)
    assert ytd.performance == pytest.approx(0.05)


def test_the_first_purchase_opens_the_period_with_its_fees() -> None:
    # Bought on 10 March for 1 000 € + 10 € of fees; 2 000 € more half-way through.
    first, second, today = date(2026, 3, 10), date(2026, 3, 20), date(2026, 3, 30)
    movements = [buy(1, first, 10, 100, fees=10), buy(2, second, 20, 100)]
    held = position(movements, {first: 100.0, today: 103.0})
    holdings = Holdings([held], [], today)
    opened = holdings.curve([]).gains["ytd"][0]
    assert (opened.day, *figures(opened)) == (first, -10, 1_010)
    assert figures(holdings.gains()["ytd"]) == (80, 3_010)


def test_a_sale_does_not_lower_what_the_gain_is_compared_with() -> None:
    # 100 € become 500 €, sold on 2 January: +400 %, however long ago that was.
    movements = [buy(1, date(2025, 5, 2), 1, 100), sale(2, day(2), 1, 500)]
    held = position(movements, {date(2025, 5, 2): 100.0, day(2): 500.0})
    ytd = Holdings([held], [], TODAY).gains()["ytd"]
    assert figures(ytd) == (400, 100)
    assert ytd.performance == 4


def test_ytd_on_the_first_of_january_is_the_gain_of_that_day() -> None:
    # Worth 1 000 € the day before. 500 € bought the same day are no gain.
    movements = [buy(1, date(2024, 5, 2), 10, 90), buy(2, day(1), 5, 100)]
    held = position(movements, {date(2025, 12, 31): 100.0, day(1): 102.0})
    ytd = Holdings([held], [], today=day(1)).gains()["ytd"]
    assert ytd.gain_eur == pytest.approx(30)
    assert ytd.performance == pytest.approx(30 / 1_500)


def test_no_percentage_when_nothing_was_held_nor_bought() -> None:
    movements = [buy(1, date(2024, 5, 2), 1, 300), sale(2, date(2025, 5, 2), 1, 500)]
    gains = Holdings([position(movements, {date(2024, 5, 2): 300.0})], [], TODAY).gains()
    assert (gains["ytd"].gain_eur, gains["ytd"].performance) == (0, None)
    assert (gains["all"].gain_eur, gains["all"].performance) == (200, pytest.approx(200 / 300))


def test_the_total_gain_is_measured_on_everything_ever_bought() -> None:
    bought, sold = date(2023, 9, 12), date(2024, 1, 10)
    movements = [buy(1, bought, 10, 80, fees=2), sale(2, sold, 4, 90, fees=1)]
    total = Holdings([position(movements, {bought: 80.0, TODAY: 95.0})], [], TODAY).gains()["all"]
    # 6 x 95 + (4 x 90 - 1) - 802, on the 802 the ten shares cost with their fees.
    assert figures(total) == (127, 802)
    assert total.performance == pytest.approx(0.158354, abs=1e-6)


def test_the_chart_ends_with_the_gain_of_each_period() -> None:
    movements = [
        buy(1, date(2020, 3, 3), 10, 100, fees=5, rate=1.1),
        sale(2, date(2026, 10, 20), 4, 150, fees=2, rate=1.2),
        buy(3, date(2026, 11, 12), 3, 140, rate=1.15),
    ]
    quotes = {date(2020, 3, 3): 100.0, date(2025, 12, 30): 130.0, TODAY: 160.0}
    held = position(movements, quotes, {date(2020, 3, 3): 1.1, TODAY: 1.2})
    holdings = Holdings([held], [cash(date(2026, 11, 13), 8)], TODAY)
    curve = holdings.curve(quotes)
    assert {code: gains[-1] for code, gains in curve.gains.items()} == holdings.gains()
    assert curve.points[-1].gain_eur == pytest.approx(holdings.gains()["all"].gain_eur)


# ---- the Income (docs/adr/0002) ------------------------------------------------------------


def test_a_dividend_paid_in_cash_is_a_gain_and_no_contribution() -> None:
    held = position([buy(1, day(2), 10, 100)], {day(2): 100.0})
    holdings = Holdings([held], [cash(day(6), 30)], today=day(9))
    assert figures(holdings.gains()["all"]) == (30, 1000)
    assert lines(holdings.curve([]))[9] == (1000, 1000)


def test_a_reinvested_dividend_counts_once() -> None:
    """Through its Lot, which is no contribution; what the Lot did not cost is kept in cash."""
    bought, reinvested = buy(1, day(2), 10, 100), buy(2, day(6), 1, 98)
    held = position([bought, reinvested], {day(2): 100.0})
    paid = ReceivedIncome(day(5), 100, linked_lot=2)
    holdings = Holdings([held], [paid], today=day(9))
    # 11 shares at 100 €, for 1 000 €, and 2 € of cash.
    assert figures(holdings.gains()["all"]) == (102, 1000)
    assert lines(holdings.curve([]))[9] == (1100, 1000)

    typed_by_hand = Holdings([held], [], today=day(9)).gains()["all"]
    assert figures(typed_by_hand) == (2, 1098)


def test_income_before_the_first_purchase_counts_in_the_periods_it_was_paid_in() -> None:
    first = date(2026, 11, 12)
    held = position([buy(1, first, 1, 100)], {first: 100.0})
    paid = [cash(date(2026, 11, 10), 1), cash(date(2026, 2, 10), 10), cash(date(2020, 1, 10), 100)]
    holdings = Holdings([held], paid, TODAY)
    gains = {code: gain.gain_eur for code, gain in holdings.gains().items()}
    assert gains == {"1w": 1, "1m": 1, "3m": 1, "ytd": 11, "1y": 11, "5y": 11, "all": 111}
    assert holdings.curve([]).points[0].day == first


def test_income_alone_is_a_gain_without_percentage_nor_chart() -> None:
    holdings = Holdings([], [cash(date(2025, 3, 2), 7), cash(day(5), 10)], TODAY)
    gains = holdings.gains()
    assert (gains["ytd"].gain_eur, gains["all"].gain_eur) == (10, 17)
    assert gains["all"].performance is None
    assert holdings.curve([day(5)]) is None


def test_nothing_at_all_gained_nothing() -> None:
    holdings = Holdings([], [], TODAY)
    gains = holdings.gains()
    assert list(gains) == PERIODS
    assert {(gain.gain_eur, gain.performance) for gain in gains.values()} == {(0, None)}
    assert holdings.curve([]) is None


# ---- the parts of "Détailler" ----------------------------------------------------------------


def test_the_parts_add_up_and_each_has_its_own_performance() -> None:
    old = position([buy(1, date(2025, 5, 2), 10, 10)], {date(2025, 5, 2): 10.0, TODAY: 12.0})
    recent = position([buy(2, date(2026, 11, 12), 10, 10)], {date(2026, 11, 12): 10.0, TODAY: 11.0})
    paid = [cash(date(2026, 11, 13), 5)]
    split = [Holdings([old], [], TODAY), Holdings([recent], paid, TODAY)]
    whole = Holdings([old, recent], paid, TODAY)
    curve = whole.curve([date(2026, 11, 14)], split)

    for index, point in enumerate(curve.points):
        for figure in ("value_eur", "contributions_eur", "gain_eur"):
            parts = [getattr(part.points[index], figure) for part in curve.parts]
            assert sum(parts) == pytest.approx(getattr(point, figure))
    for part, alone in zip(curve.parts, split, strict=True):
        assert part.first == alone.first
        for code, gain in alone.gains().items():
            assert len(part.performances[code]) == len(curve.gains[code])
            assert part.performances[code][-1] == pytest.approx(gain.performance)


def test_the_performance_of_a_part_starts_from_zero_the_day_before_its_first_purchase() -> None:
    old = position([buy(1, date(2025, 5, 2), 10, 10)], {date(2025, 5, 2): 10.0})
    recent = position([buy(2, date(2026, 11, 12), 10, 10)], {date(2026, 11, 12): 10.0, TODAY: 11.0})
    split = [Holdings([old], [], TODAY), Holdings([recent], [], TODAY)]
    curve = Holdings([old, recent], [], TODAY).curve([], split)
    days = [gain.day for gain in curve.gains["1w"]]
    week = dict(zip(days, curve.parts[1].performances["1w"], strict=True))
    assert week == {
        date(2026, 11, 9): None,
        date(2026, 11, 11): 0,
        date(2026, 11, 12): 0,
        TODAY: pytest.approx(0.1),
    }
