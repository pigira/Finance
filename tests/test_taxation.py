"""The Taxable gain at the weighted average price, the losses and the foreign tax credit."""

from datetime import date

import pytest

from app.taxation import (
    Disposal,
    PoolMovement,
    Purchase,
    credit_for_foreign_tax,
    offset_losses,
    taxable_sales,
)


def bought(key: str, day: date, quantity: float, price: float, fees: float = 0) -> PoolMovement:
    return PoolMovement(key, day, Purchase(quantity, quantity * price + fees))


def sold(key: str, day: date, quantity: float, price: float, fees: float = 0) -> PoolMovement:
    return PoolMovement(key, day, Disposal(quantity, quantity * price - fees))


# The two examples of BOI-RPPM-PVBMI-20-10-20-40, after § 50.
BOFIP = [
    bought("a", date(2015, 1, 5), 100, 95),
    bought("b", date(2017, 1, 5), 200, 105),
    bought("c", date(2018, 1, 5), 100, 107),
    sold("first", date(2022, 7, 5), 150, 110),
    bought("d", date(2023, 9, 5), 50, 100),
    bought("e", date(2023, 11, 5), 300, 107.5),
    sold("second", date(2023, 12, 5), 200, 108),
]


def test_the_worked_example_of_the_tax_authority():
    sales = taxable_sales(BOFIP)
    assert sales["first"].average_eur == pytest.approx(103)
    assert sales["first"].gain_eur == pytest.approx(1050)
    assert sales["second"].average_eur == pytest.approx(105)
    assert sales["second"].gain_eur == pytest.approx(600)


def test_a_sale_can_be_followed_from_the_purchases_that_made_its_average():
    steps = taxable_sales(BOFIP)["second"].steps
    assert [step.key for step in steps] == ["a", "b", "c", "first", "d", "e", "second"]
    assert [step.held for step in steps] == [100, 300, 400, 250, 300, 600, 400]
    # A Sale leaves the average as it was.
    assert steps[3].average_eur == pytest.approx(steps[2].average_eur)


def test_the_fees_are_in_the_cost_and_out_of_the_proceeds():
    history = [
        bought("lot", date(2024, 1, 2), 10, 100, fees=20),
        sold("sale", date(2025, 1, 2), 4, 150, fees=5),
    ]
    sale = taxable_sales(history)["sale"]
    assert sale.cost_eur == pytest.approx(408)  # 4 x (1 020 / 10)
    assert sale.proceeds_eur == pytest.approx(595)
    assert sale.gain_eur == pytest.approx(187)


def test_free_shares_lower_the_average():
    """BOI-RPPM-PVBMI-20-10-20-20 § 120: 1 000 shares for 300 000, then 200 for nothing."""
    history = [
        bought("lot", date(2020, 1, 2), 1000, 300),
        bought("bonus", date(2022, 1, 2), 200, 0),
        sold("sale", date(2025, 1, 2), 100, 260),
    ]
    assert taxable_sales(history)["sale"].average_eur == pytest.approx(250)


def test_the_average_starts_again_once_everything_is_sold():
    history = [
        bought("lot", date(2020, 1, 2), 0.1, 100),
        bought("lot2", date(2020, 1, 3), 0.2, 100),
        sold("all", date(2021, 1, 2), 0.3, 120),
        bought("again", date(2022, 1, 2), 10, 50),
        sold("sale", date(2025, 1, 2), 5, 60),
    ]
    assert taxable_sales(history)["sale"].average_eur == pytest.approx(50)


def test_a_purchase_counts_before_a_sale_of_the_same_day():
    day = date(2025, 3, 3)
    history = [sold("sale", day, 5, 20), bought("lot", day, 10, 10)]
    assert taxable_sales(history)["sale"].gain_eur == pytest.approx(50)


def test_only_what_was_held_counts_as_sold():
    history = [
        bought("lot", date(2024, 1, 2), 10, 100),
        sold("sale", date(2025, 1, 2), 20, 150),
        sold("nothing", date(2025, 1, 3), 1, 150),
    ]
    sales = taxable_sales(history)
    assert sales["sale"].quantity == 10
    assert sales["sale"].gain_eur == pytest.approx(500)
    assert sales["nothing"].gain_eur == 0


# ---- losses --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gains", "prior", "taxable", "used", "loss"),
    [
        ([1000, -400], 0, 600, 0, 0),
        ([1000, -400], 200, 400, 200, 0),
        ([1000, -400], 5000, 0, 600, 0),  # the rest stays available
        ([100, -400], 50, 0, 0, 300),  # those of the year first: nothing of the older is used
        ([], 50, 0, 0, 0),
        ([5.7e-14], 50, 0, 0, 0),  # a float residue is neither a gain
        ([-1.1e-16], 0, 0, 0, 0),  # nor a loss
        ([100.004, -100], 0, 0, 0, 0),  # nor is less than half a cent
    ],
)
def test_losses_reduce_the_gains_of_the_year_never_below_zero(gains, prior, taxable, used, loss):
    result = offset_losses(gains, prior)
    assert (result.taxable_eur, result.prior_used_eur, result.loss_eur) == (taxable, used, loss)


# ---- foreign tax ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gross", "withheld", "treaty", "credit"),
    [
        (100, 15, 0.15, 15),
        (100, 30, 0.15, 15),  # no more than the treaty allows
        (100, 10, 0.15, 10),  # no more than what was withheld
        (100, 30, 0.50, 30),
        (100, 40, 0.50, 30),  # no more than the French tax
        (100, 26, None, 0),  # no treaty, or an unknown country
        (-100, -15, 0.15, -15),  # a cancellation takes back what was counted
        (0, -5, 0.15, 0),  # a refund: it was above the treaty rate
    ],
)
def test_the_credit_for_the_foreign_tax_has_three_limits(gross, withheld, treaty, credit):
    found = credit_for_foreign_tax(gross, withheld, treaty_rate=treaty, french_rate=0.30)
    assert found == pytest.approx(credit)
