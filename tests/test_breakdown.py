""" "Détailler": the curve of a selection, one level down."""

import json
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.isin import is_valid_isin
from app.models import Envelope, Transaction
from app.providers.mock import MockFxProvider, MockProvider
from app.schemas import EnvelopeForm
from app.services import backfill, envelopes, pricing
from app.services.curves import CurveView
from app.services.portfolio import build_portfolio
from tests.conftest import (
    ETF_SALE,
    EUR_ETF_LOT,
    FULL_ETF_SALE,
    GBX_ETF_LOT,
    MANUAL_FUND_LOT,
    MSFT_LOT_A,
    MSFT_SALE,
    TODAY,
    add_lot,
    sell,
)
from tests.test_curves import NOON


@pytest.fixture
def view(app: FastAPI, session: Session, settings: Settings):
    """The dashboard once prices are refreshed and the history is stored."""

    def build(**selection):
        prices, rates = MockProvider(TODAY), MockFxProvider(TODAY)
        pricing.refresh_all(session, prices, rates, settings, now=NOON)
        backfill.run(app.state.session_factory, prices, rates, settings, NOON)
        session.expire_all()
        return build_portfolio(session, settings, NOON, **selection)

    return build


@pytest.fixture
def buy_fund(session: Session, settings: Settings):
    """Buys the n-th of as many made-up Assets as needed, all typed by hand: each is worth
    `now` today, on a straight line from its purchase price."""

    def buy(n: int, price: float, now: float, on="02/01/2024", quantity="10", envelope_id=1) -> int:
        isin = next(c for digit in range(10) if is_valid_isin(c := f"FR{n:09d}{digit}"))
        lot_id = add_lot(
            session,
            settings,
            {
                **MANUAL_FUND_LOT,
                "isin": isin,
                "name": f"Fonds {n}",
                "envelope_id": str(envelope_id),
                "trade_date": on,
                "quantity": quantity,
                "unit_price": str(price),
            },
        )
        asset_id = session.get(Transaction, lot_id).asset_id
        pricing.store_price(session, asset_id, TODAY, now, "manual", NOON)
        session.commit()
        return lot_id

    return buy


def new_envelope(session: Session, name: str) -> int:
    form = EnvelopeForm(name=name, envelope_type="cto")
    return envelopes.create_envelope(session, form).id


def labels(curve: CurveView) -> list[str]:
    return [part.label for part in curve.parts]


def assert_parts_add_up(curve: CurveView) -> None:
    assert len(curve.parts) > 1
    for part in curve.parts:
        assert [point.day for point in part.points] == [point.day for point in curve.points]
    for index, total in enumerate(curve.points):
        points = [part.points[index] for part in curve.parts]
        assert sum(p.value_eur for p in points) == pytest.approx(total.value_eur)
        assert sum(p.contributions_eur for p in points) == pytest.approx(total.contributions_eur)


# ---- the parts add up ------------------------------------------------------------------


def test_the_parts_add_up_at_every_date(
    view, session: Session, settings: Settings, pea: Envelope, buy_fund
) -> None:
    msft = add_lot(session, settings, MSFT_LOT_A)
    etf = add_lot(session, settings, EUR_ETF_LOT)
    closed = add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    add_lot(session, settings, GBX_ETF_LOT)
    add_lot(session, settings, MANUAL_FUND_LOT)
    add_lot(session, settings, {**GBX_ETF_LOT, "envelope_id": str(pea.id)})
    add_lot(session, settings, {**MANUAL_FUND_LOT, "envelope_id": str(pea.id)})
    for n in range(1, 5):
        buy_fund(n, price=10, now=12, on=f"0{n}/06/2025")
    # Sold at a large profit, then sold in part, then sold in full.
    sell(session, msft, {**MSFT_SALE, "quantity": "9", "unit_price": "900"})
    sell(session, etf, ETF_SALE)
    sell(session, closed, FULL_ETF_SALE)

    for envelope_id in (None, 1, pea.id):
        assert_parts_add_up(view(envelope_id=envelope_id).curve)

    # These did happen: a part below zero while the others are above, and a part sold since.
    curve = view(envelope_id=1).curve
    assert any(part.points[-1].contributions_eur < 0 for part in curve.parts)
    assert any(part.points[-1].contributions_eur > 0 for part in curve.parts)
    others = view(envelope_id=pea.id).curve.parts[-1]
    assert max(point.value_eur for point in others.points) > 700
    assert others.points[-1].value_eur == 0


# ---- which curves ------------------------------------------------------------------------


def test_seven_assets_give_the_five_largest_and_the_rest(view, buy_fund) -> None:
    for n in range(1, 8):
        buy_fund(n, price=10, now=10 + n)
    curve = view(envelope_id=1).curve
    assert labels(curve) == ["Fonds 7", "Fonds 6", "Fonds 5", "Fonds 4", "Fonds 3", "Autres (2)"]
    assert curve.parts[-1].points[-1].value_eur == pytest.approx(10 * 11 + 10 * 12)


def test_five_assets_give_five_curves(view, buy_fund) -> None:
    for n in range(1, 6):
        buy_fund(n, price=10, now=10 + n)
    assert labels(view(envelope_id=1).curve) == [f"Fonds {n}" for n in (5, 4, 3, 2, 1)]


def test_an_asset_sold_since_is_in_the_others(view, session: Session, buy_fund) -> None:
    buy_fund(1, price=10, now=12)
    sold = buy_fund(2, price=10, now=12)
    sell(session, sold, {"trade_date": "01/07/2025", "quantity": "10", "unit_price": "15"})
    curve = view(envelope_id=1).curve
    assert labels(curve) == ["Fonds 1", "Autres (1)"]
    assert curve.parts[-1].sold_count == 1
    assert_parts_add_up(curve)


def test_the_whole_portfolio_is_split_by_envelope_only(view, session: Session, buy_fund) -> None:
    for n in range(1, 8):
        envelope_id = new_envelope(session, f"Compte {n}")
        buy_fund(n, price=10, now=10 + n, envelope_id=envelope_id)
        buy_fund(n + 10, price=10, now=10, envelope_id=envelope_id)
    curve = view().curve
    assert labels(curve) == [f"Compte {n}" for n in (7, 6, 5, 4, 3)] + ["Autres (2)"]
    assert_parts_add_up(curve)


def test_nothing_to_split(view, buy_fund) -> None:
    buy_fund(1, price=10, now=12)
    assert view().curve.parts == []  # a single Envelope
    assert view(envelope_id=1).curve.parts == []  # a single Asset
    buy_fund(2, price=10, now=12)
    assert len(view(envelope_id=1).curve.parts) == 2
    assert view(envelope_id=1, asset_id=1).curve.parts == []
    assert view(asset_id=1).curve.parts == []


def test_an_asset_has_the_colour_of_the_allocation(view, buy_fund) -> None:
    for n in range(1, 9):
        buy_fund(n, price=10, now=10 + n)
    result = view(envelope_id=1)
    colours = {item.label: item.color_slot for item in result.allocations["asset"]}
    named = result.curve.parts[:-1]
    assert len(named) == 5
    assert all(colours[part.label] == part.color_slot for part in named)
    assert result.curve.parts[-1].color_slot == result.allocations["asset"][-1].color_slot


# ---- performance -------------------------------------------------------------------------


def test_the_performance_of_the_others_is_that_of_one_group(view, buy_fund) -> None:
    for n in range(1, 6):
        buy_fund(n, price=100, now=100)
    buy_fund(6, price=10, now=20)  # 100 € became 200 €: +100 %
    buy_fund(7, price=30, now=30)  # 300 € are still 300 €: 0 %
    others = view(envelope_id=1).curve.parts[-1]
    assert others.label == "Autres (2)"
    # 100 € gained on 400 €: +25 %, where the average of both percentages is +50 %.
    assert others.performances["all"][-1] == pytest.approx(0.25)


def test_each_performance_ends_like_the_figure_of_its_row(
    view, session: Session, settings: Settings, pea: Envelope, buy_fund
) -> None:
    msft = add_lot(session, settings, MSFT_LOT_A)
    add_lot(session, settings, EUR_ETF_LOT)
    add_lot(session, settings, {**EUR_ETF_LOT, "envelope_id": str(pea.id)})
    buy_fund(1, price=10, now=12, on="12/11/2026")  # less than a week ago
    sell(session, msft, {**MSFT_SALE, "quantity": "4"})

    result = view(envelope_id=1)
    rows = {position.label: position.progress for position in result.positions}
    bar = {entry.envelope.name: entry.progress for entry in result.envelope_bar}
    for curve, expected in ((result.curve, rows), (view().curve, bar)):
        assert set(labels(curve)) == set(expected)
        for part in curve.parts:
            for code, gain in expected[part.label].gains.items():
                assert part.performances[code][-1] == pytest.approx(gain.performance)


def test_a_performance_starts_from_zero_the_day_before_the_first_purchase(view, buy_fund) -> None:
    buy_fund(1, price=10, now=12)
    buy_fund(2, price=10, now=11, on="12/11/2026")
    curve = view(envelope_id=1).curve
    week = next(period.start for period in curve.periods if period.code == "1w")
    days = [point.day for point in curve.points if point.day >= week]
    recent = dict(zip(days, curve.parts[1].performances["1w"], strict=True))
    assert recent[date(2026, 11, 9)] is None
    assert recent[date(2026, 11, 11)] == 0
    assert recent[TODAY] == pytest.approx(0.1)


# ---- the page ------------------------------------------------------------------------------


def history_section(client: TestClient, url: str) -> str:
    return client.get(url).text.split('id="history"')[1].split("</section>")[0]


def test_the_page_offers_the_breakdown_where_there_is_one(
    client: TestClient, session: Session, settings: Settings, etf_lot: int
) -> None:
    add_lot(session, settings, MSFT_LOT_A)
    client.post("/history")
    section = history_section(client, "/?envelope=1")
    assert "Détailler" in section
    data = json.loads(section.split('x-ref="data">')[1].split("</script>")[0])
    assert [part["color"] for part in data["parts"]] == [1, 2]
    for part in data["parts"]:
        assert part["label"] in section.split('id="history-parts"')[1].split("</ul>")[0]
        assert len(part["points"]) == len(data["points"])
        for code, ratios in part["performances"].items():
            assert len(ratios) == len(data["gains"][code])
    for url in ("/", "/?envelope=1&asset=1", "/?asset=1"):
        assert "Détailler" not in history_section(client, url)


def test_the_breakdown_belongs_to_one_selection(
    client: TestClient, session: Session, settings: Settings, etf_lot: int
) -> None:
    """app.js turns it off when this address changes: the origin filter is not part of it."""
    add_lot(session, settings, MSFT_LOT_A)
    client.post("/history")
    assert 'data-selection="/?envelope=1"' in history_section(client, "/?envelope=1&origin=rsu")
    assert 'data-selection="/"' in history_section(client, "/")
