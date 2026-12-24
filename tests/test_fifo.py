"""FIFO allocation of Sales to Lots, and Realized P/L (calc layer)."""

from datetime import date

import pytest

from app import calc
from app.calc import Lot, Movement, Sale

LOT_A = Lot(quantity=10, unit_price=400.00, fees=1.00, fx_rate_buy=1.0900)
LOT_B = Lot(quantity=5, unit_price=450.00, fees=1.00, fx_rate_buy=1.1400)
EUR_LOT = Lot(quantity=10, unit_price=80.00, fees=2.00, fx_rate_buy=1.0)


def approx(value: float) -> object:
    return pytest.approx(value, abs=0.0001)


def eur_lot(quantity: float) -> Lot:
    return Lot(quantity=quantity, unit_price=10.0, fees=0.0, fx_rate_buy=1.0)


def eur_sale(quantity: float) -> Sale:
    return Sale(quantity=quantity, unit_price=12.0, fees=0.0, fx_rate=1.0)


def test_a_partial_sale_splits_the_purchase_fees_of_its_lot() -> None:
    sale = Sale(quantity=4, unit_price=95.00, fees=1.00, fx_rate=1.0)
    allocation = calc.allocate(
        [Movement("lot", date(2024, 1, 10), EUR_LOT), Movement("sale", date(2024, 6, 3), sale)]
    )

    realized = allocation.realized["sale"]
    assert realized.quantity == 4
    assert realized.cost_eur == approx(320.80)  # 4 x 80 + 4/10 of the 2.00 fees
    assert realized.proceeds_eur == approx(379.00)  # 4 x 95 - 1.00
    assert realized.pl_eur == approx(58.20)
    assert realized.pl_pct == approx(0.181421)  # on the cost of the quantity sold
    assert realized.fx_effect_eur == 0

    remaining = allocation.open_lots["lot"]
    assert (remaining.quantity, remaining.unit_price) == (6, 80.00)
    assert remaining.fees == approx(1.20)


def test_a_foreign_sale_spans_lots_oldest_first_and_splits_its_fees() -> None:
    sale = Sale(quantity=12, unit_price=500.00, fees=6.00, fx_rate=1.1000)
    allocation = calc.allocate(
        [
            # Entered before the older purchase: FIFO follows the dates.
            Movement("B", date(2025, 6, 2), LOT_B),
            Movement("A", date(2024, 3, 15), LOT_A),
            Movement("sale", date(2025, 9, 1), sale),
        ]
    )

    # Lot A, 10 shares: cost 4 001 / 1.09 = 3 670.6422, proceeds (5 000 - 5) / 1.10 = 4 540.9091
    # Lot B, 2 shares: cost 900.40 / 1.14 = 789.8246, proceeds (1 000 - 1) / 1.10 = 908.1818
    realized = allocation.realized["sale"]
    assert realized.quantity == 12
    assert realized.cost_eur == approx(4460.4668)
    assert realized.proceeds_eur == approx(5449.0909)
    assert realized.pl_eur == approx(988.6241)
    # FX effect: 4 995 / 1.10 - 4 995 / 1.09 = -41.6597 and 999 / 1.10 - 999 / 1.14 = +31.8660
    assert realized.fx_effect_eur == approx(-9.7937)
    assert realized.pl_local_eur + realized.fx_effect_eur == approx(realized.pl_eur)
    recomposed = (1 + realized.local_perf) * (1 + realized.fx_effect) - 1
    assert recomposed == approx(realized.pl_pct)

    assert list(allocation.open_lots) == ["B"]
    assert allocation.open_lots["B"].quantity == 3
    assert allocation.open_lots["B"].fees == approx(0.60)


def test_successive_sales_continue_where_the_previous_one_stopped() -> None:
    allocation = calc.allocate(
        [
            Movement("lot", date(2024, 1, 10), EUR_LOT),
            Movement("first", date(2024, 2, 1), Sale(4, 90.00, 0.0, 1.0)),
            Movement("second", date(2024, 3, 1), Sale(6, 100.00, 0.0, 1.0)),
        ]
    )
    assert allocation.open_lots == {}
    assert allocation.realized["first"].pl_eur == approx(39.20)  # 360 - 320.80
    assert allocation.realized["second"].pl_eur == approx(118.80)  # 600 - 481.20


def test_a_float_residue_does_not_keep_a_position_open() -> None:
    day = date(2024, 1, 10)
    summed = [Movement(1, day, eur_lot(0.1)), Movement(2, day, eur_lot(0.2))]
    allocation = calc.allocate([*summed, Movement(3, day, eur_sale(0.3))])
    assert allocation.open_lots == {}
    assert allocation.oversold == []

    # The other way round: 0.1 ten times is a little less than 1.
    tenths = [Movement(n, day, eur_lot(0.1)) for n in range(10)]
    allocation = calc.allocate([*tenths, Movement("sale", day, eur_sale(1.0))])
    assert allocation.open_lots == {}
    assert allocation.oversold == []
    assert allocation.realized["sale"].quantity == approx(1.0)
    assert allocation.realized["sale"].proceeds_eur == approx(12.0)

    # Lots untouched by a Sale are kept, however small.
    assert list(calc.allocate([Movement(1, day, eur_lot(1e-9))]).open_lots) == [1]


def test_same_day_purchases_come_before_sales_then_by_order_of_entry() -> None:
    day = date(2024, 1, 10)
    allocation = calc.allocate(
        [
            Movement("sale", day, eur_sale(3)),  # entered first
            Movement("lot 1", day, eur_lot(2)),
            Movement("lot 2", day, eur_lot(2)),
        ]
    )
    assert allocation.oversold == []
    assert {key: lot.quantity for key, lot in allocation.open_lots.items()} == {"lot 2": 1}


def test_a_sale_above_the_open_quantity_at_its_date_is_reported() -> None:
    history = [
        Movement("lot 1", date(2024, 1, 10), eur_lot(5)),
        Movement("too much", date(2024, 2, 1), eur_sale(6)),
        Movement("lot 2", date(2024, 3, 1), eur_lot(10)),  # too late for the first Sale
        Movement("fine", date(2024, 4, 1), eur_sale(10)),
        Movement("nothing left", date(2024, 5, 1), eur_sale(1)),
    ]
    allocation = calc.allocate(history)
    assert [movement.key for movement in allocation.oversold] == ["too much", "nothing left"]
    # Only what was held counts as sold: 5 shares bought at 10, sold at 12.
    assert allocation.realized["too much"].quantity == 5
    assert allocation.realized["too much"].pl_eur == approx(10.0)
    assert allocation.realized["nothing left"].quantity == 0


def test_the_open_quantity_changes_with_each_date_of_the_history() -> None:
    day = date(2024, 2, 1)
    history = [
        Movement("sale", day, eur_sale(12)),  # leans on the purchase entered after it
        Movement("lot 1", date(2024, 1, 10), eur_lot(10)),
        Movement("lot 2", day, eur_lot(5)),
    ]
    assert calc.open_quantities(history) == [(date(2024, 1, 10), 10), (day, 3)]
    assert calc.open_quantities([]) == []


def test_a_sale_above_the_open_quantity_only_takes_what_is_held() -> None:
    history = [
        Movement("lot 1", date(2024, 1, 10), eur_lot(10)),
        Movement("too much", date(2024, 2, 1), eur_sale(15)),
        Movement("lot 2", date(2024, 3, 1), eur_lot(10)),
    ]
    assert [quantity for _day, quantity in calc.open_quantities(history)] == [10, 0, 10]


def test_the_discount_gain_follows_the_quantity_sold() -> None:
    espp = Lot(quantity=10, unit_price=85.0, fees=0.0, fx_rate_buy=1.25, market_price=100.0)
    allocation = calc.allocate(
        [
            Movement("espp", date(2024, 1, 10), espp),
            Movement("sale", date(2024, 6, 3), Sale(4, 110.0, 0.0, 1.10)),
        ]
    )
    assert allocation.realized["sale"].discount_gain_local == approx(60.0)  # 15 x 4
    assert allocation.realized["sale"].discount_gain_eur == approx(48.0)
    market = calc.Market(last_price=110.0, price_scale=1.0, fx_rate_now=1.10)
    open_part = calc.compute_lot(allocation.open_lots["espp"], market)
    assert open_part.discount_gain_eur == approx(72.0)  # 15 x 6 / 1.25


# ---- realized totals and Total performance ----------------------------------------


def test_realized_pl_of_several_sales_adds_up_with_its_fx_part() -> None:
    usd_sale = Sale(quantity=12, unit_price=500.00, fees=6.00, fx_rate=1.1000)
    usd = calc.allocate(
        [
            Movement("A", date(2024, 3, 15), LOT_A),
            Movement("B", date(2025, 6, 2), LOT_B),
            Movement("sale", date(2025, 9, 1), usd_sale),
        ]
    )
    eur = calc.allocate(
        [
            Movement("lot", date(2023, 9, 12), EUR_LOT),
            Movement("sale", date(2024, 1, 10), Sale(4, 95.00, 1.00, 1.0)),
        ]
    )
    realized = calc.compute_realized([usd.realized["sale"], eur.realized["sale"]])
    assert realized.cost_eur == approx(4781.2668)  # 4 460.4668 + 320.80
    assert realized.pl_eur == approx(1046.8241)  # 988.6241 + 58.20
    assert realized.pl_pct == approx(0.218943)
    # Against the proceeds at the purchase rates: 5 828.0909 + 9.7937.
    assert realized.fx_effect_eur == approx(-9.7937)
    assert realized.fx_effect_pct == pytest.approx(-0.0016776, abs=1e-7)


def test_total_performance_is_measured_on_everything_ever_bought() -> None:
    market = calc.Market(last_price=95.0, price_scale=1.0, fx_rate_now=1.0)
    history = [
        Movement("lot", date(2023, 9, 12), EUR_LOT),
        Movement("sale", date(2024, 1, 10), Sale(4, 90.00, 1.00, 1.0)),
    ]
    allocation = calc.allocate(history)
    open_part = calc.compute_portfolio(
        [calc.compute_asset([calc.compute_lot(allocation.open_lots["lot"], market)])]
    )
    realized = calc.compute_realized(list(allocation.realized.values()))
    total = calc.compute_total_performance(open_part, realized)
    # 6 x 95 + (4 x 90 - 1) - 802, on the 802 the ten shares cost with their fees.
    assert total.pl_eur == approx(127.00)
    assert total.pl_pct == approx(0.158354)


def test_nothing_bought_or_sold_does_not_divide_by_zero() -> None:
    realized = calc.compute_realized([])
    total = calc.compute_total_performance(calc.compute_portfolio([]), realized)
    assert (realized.pl_eur, realized.pl_pct, realized.fx_effect_pct) == (0, 0, 0)
    assert (total.pl_eur, total.pl_pct) == (0, 0)
