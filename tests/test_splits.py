"""Past closes around a share split or an allotment of bonus shares."""

from datetime import date, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import ShareSplitEvent, Transaction
from app.providers.base import PricePoint, PriceSeries, ProviderError, ShareSplit
from app.providers.mock import MockFxProvider, MockProvider
from app.services import backfill, lots, pricing
from app.services.portfolio import PortfolioView, build_portfolio
from app.splits import Close, match_quantities
from tests.conftest import EUR_ETF_LOT, add_lot, lot_form

NOON = datetime(2026, 11, 16, 11, 0)
TODAY = NOON.date()
END_OF_2025 = date(2025, 12, 31)
BONUS = ShareSplit(date(2026, 6, 8), 1.1)
BOUGHT = date(2024, 3, 13)


def quoted(day: date) -> float:
    """What the mock really quoted that day."""
    return MockProvider(TODAY).get_history("IWDA.AS", day, day).points[0].close


class Prices(MockProvider):
    """The mock, whose closes before a split are divided like those of Yahoo."""

    def __init__(self, *splits: ShareSplit) -> None:
        super().__init__(TODAY)
        self.splits = list(splits)
        self.splits_asked = 0
        self.splits_are_down = False

    def get_history(self, ticker: str, start: date, end: date) -> PriceSeries:
        series = super().get_history(ticker, start, end)
        points = []
        for point in series.points:
            close = point.close
            for split in self.splits:
                close /= split.ratio if point.day < split.ex_date else 1
            points.append(PricePoint(point.day, close))
        return PriceSeries(points, series.currency, series.price_scale)

    def get_splits(self, ticker: str) -> list[ShareSplit]:
        self.splits_asked += 1
        if self.splits_are_down:
            raise ProviderError("network down")
        return self.splits


@pytest.fixture
def view(app: FastAPI, session: Session, settings: Settings):
    def build(prices: Prices, now: datetime = NOON) -> PortfolioView:
        rates = MockFxProvider(TODAY)
        pricing.refresh_all(session, prices, rates, settings, now=now)
        backfill.run(app.state.session_factory, prices, rates, settings, now)
        session.expire_all()
        return build_portfolio(session, settings, now)

    return build


def buy(session: Session, settings: Settings, quantity: float, price: float) -> int:
    typed = {"trade_date": BOUGHT.strftime("%d/%m/%Y"), "fees": "0"}
    lot = {**EUR_ETF_LOT, **typed, "quantity": str(quantity), "unit_price": f"{price:.4f}"}
    return add_lot(session, settings, lot)


def test_bonus_shares_paid_in_cash_are_no_gain(view, session: Session, settings: Settings) -> None:
    """4 shares give no whole new one: the quantity never changes."""
    buy(session, settings, 4, quoted(BOUGHT))
    result = view(Prices(BONUS))
    gain = result.progress.gains["ytd"]
    assert gain.invested_eur == pytest.approx(4 * quoted(END_OF_2025))
    assert gain.gain_eur == pytest.approx(result.totals.value_eur - 4 * quoted(END_OF_2025))


def test_purchases_corrected_after_a_split_keep_the_divided_closes(
    view, session: Session, settings: Settings
) -> None:
    buy(session, settings, 40, quoted(BOUGHT) / 4)
    gain = view(Prices(ShareSplit(BONUS.ex_date, 4.0))).progress.gains["ytd"]
    assert gain.invested_eur == pytest.approx(40 * quoted(END_OF_2025) / 4)


def test_correcting_a_purchase_is_enough(view, session: Session, settings: Settings) -> None:
    split = ShareSplit(BONUS.ex_date, 4.0)
    lot = buy(session, settings, 10, quoted(BOUGHT))
    before = view(Prices(split)).progress.gains["ytd"].invested_eur
    corrected = {"quantity": "40", "unit_price": f"{quoted(BOUGHT) / 4:.4f}", "fees": "0"}
    form = lot_form({**EUR_ETF_LOT, **corrected, "trade_date": BOUGHT.strftime("%d/%m/%Y")})
    lots.update_lot(session, session.get(Transaction, lot), form, settings)
    after = view(Prices(split)).progress.gains["ytd"].invested_eur
    assert before == pytest.approx(after) == pytest.approx(10 * quoted(END_OF_2025))


def test_each_split_is_judged_on_its_own() -> None:
    bonus, split = ShareSplit(date(2024, 6, 10), 1.1), ShareSplit(date(2026, 6, 8), 4.0)
    first, second = date(2023, 5, 2), date(2025, 5, 2)
    # Quoted 110 then 120. Corrected for the split in four, not for the bonus shares.
    closes = [Close(first, 110 / 4.4, TODAY), Close(second, 120 / 4, TODAY)]
    trades = [(first, 27.6), (second, 29.9)]
    assert match_quantities(closes, [bonus, split], trades) == pytest.approx([27.5, 30])


def test_a_close_read_before_the_split_was_not_divided() -> None:
    day = date(2026, 6, 1)
    closes = [Close(day, 110, day), Close(date(2026, 6, 2), 100, TODAY)]
    assert match_quantities(closes, [BONUS], [(day, 110)]) == pytest.approx([110, 110])


def test_free_shares_say_nothing_about_the_unit() -> None:
    day = date(2026, 6, 1)
    assert match_quantities([Close(day, 100, TODAY)], [BONUS], [(day, 0)]) == pytest.approx([110])


def test_the_splits_are_read_once_a_day_and_replaced(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    prices = Prices(BONUS)
    view(prices)
    view(prices)
    assert prices.splits_asked == 1
    prices.splits = []  # published by mistake
    view(prices, NOON + timedelta(days=1))
    assert prices.splits_asked == 2
    assert session.scalars(select(ShareSplitEvent)).all() == []


def test_a_failure_keeps_the_known_splits_and_is_said_once(
    view, session: Session, settings: Settings, etf_lot: int
) -> None:
    prices = Prices(BONUS)
    view(prices)
    prices.splits_are_down = True
    result = view(prices, NOON + timedelta(days=1))
    assert len(result.curve.failed) == 1
    (stored,) = session.scalars(select(ShareSplitEvent))
    assert (stored.ex_date, stored.ratio) == (BONUS.ex_date, 1.1)
