"""What a Tax report computes: pure functions, no I/O, no database.

The Taxable gain is computed beside FIFO, never instead of it (docs/adr/0003). The rates and
the boxes of a return are in tax_rules.py.
"""

from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from app.calc import QUANTITY_TOLERANCE, safe_ratio

HALF_A_CENT = 0.005  # below, an amount in EUR is shown as zero


@dataclass(frozen=True)
class Purchase:
    quantity: float
    cost_eur: float  # fees included


@dataclass(frozen=True)
class Disposal:
    quantity: float
    proceeds_eur: float  # net of the fees


@dataclass(frozen=True)
class PoolMovement:
    """A purchase or a Sale of one security, among those that share one average price."""

    key: Hashable  # how the caller recognises it
    day: date
    content: Purchase | Disposal

    @property
    def is_sale(self) -> bool:
        return isinstance(self.content, Disposal)


@dataclass(frozen=True)
class PoolStep:
    """One movement, and what it left."""

    key: Hashable
    day: date
    is_sale: bool
    quantity: float
    amount_eur: float  # cost of a purchase, net proceeds of a Sale
    held: float
    average_eur: float


@dataclass(frozen=True)
class TaxableSale:
    quantity: float
    average_eur: float  # weighted average acquisition price, per share
    cost_eur: float
    proceeds_eur: float
    steps: list[PoolStep]  # from the first purchase to this Sale included

    @property
    def gain_eur(self) -> float:
        return self.proceeds_eur - self.cost_eur


def taxable_sales(history: Sequence[PoolMovement]) -> dict[Hashable, TaxableSale]:
    """The Sales of `history` at the weighted average acquisition price, by key. A Sale leaves
    the average as it was. As for FIFO, purchases count before the Sales of the same day, other
    ties follow the order given, and only what was held counts as sold."""
    held = cost_eur = 0.0
    steps: list[PoolStep] = []
    sales: dict[Hashable, TaxableSale] = {}
    for movement in sorted(history, key=lambda m: (m.day, m.is_sale)):
        content = movement.content
        average_eur = safe_ratio(cost_eur, held)
        if isinstance(content, Purchase):
            quantity, amount_eur = content.quantity, content.cost_eur
            held += quantity
            cost_eur += amount_eur
            average_eur = safe_ratio(cost_eur, held)
        else:
            quantity = min(content.quantity, held)
            is_oversold = content.quantity - held > QUANTITY_TOLERANCE
            share = safe_ratio(quantity, content.quantity) if is_oversold else 1.0
            amount_eur = content.proceeds_eur * share
            held -= quantity
            if held <= QUANTITY_TOLERANCE:  # a float residue is not a share
                held = 0.0
            cost_eur = held * average_eur
        steps.append(
            PoolStep(
                movement.key,
                movement.day,
                movement.is_sale,
                quantity,
                amount_eur,
                held,
                average_eur,
            )
        )
        if movement.is_sale:
            sales[movement.key] = TaxableSale(
                quantity, average_eur, quantity * average_eur, amount_eur, list(steps)
            )
    return sales


@dataclass(frozen=True)
class NetGains:
    taxable_eur: float
    prior_used_eur: float  # of the losses of the years before
    loss_eur: float  # of the year, to carry forward (positive)

    @property
    def net_eur(self) -> float:
        """Of the Sales of the year, before the losses of the years before."""
        return self.taxable_eur + self.prior_used_eur - self.loss_eur


def offset_losses(gains_eur: Iterable[float], prior_losses_eur: float) -> NetGains:
    """The losses of the year are taken off its gains first, then those of the years before.
    A net amount below half a cent is a float residue: neither a gain nor a loss."""
    net = sum(gains_eur, 0.0)
    if abs(net) < HALF_A_CENT:
        net = 0.0
    used = min(max(net, 0.0), prior_losses_eur)
    return NetGains(max(net, 0.0) - used, used, max(-net, 0.0))


def credit_for_foreign_tax(
    gross_eur: float, withheld_eur: float, *, treaty_rate: float | None, french_rate: float
) -> float:
    """The part of the tax withheld abroad that lowers the French tax: no more than the treaty
    allows, nor than the French tax on the same income. None: no treaty rate is known. Negative
    for a cancellation, which takes back a credit counted before."""
    if treaty_rate is None or gross_eur * withheld_eur <= 0:
        return 0.0
    sign = 1 if gross_eur > 0 else -1
    return sign * min(abs(withheld_eur), abs(gross_eur) * min(treaty_rate, french_rate))
