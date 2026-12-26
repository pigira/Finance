"""Providers of the dividends demo (PRICE_PROVIDER=demo): the fictional prices, rates and
dividends of fixtures/yahoo_demo.json, the same on any date."""

import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.providers.base import (
    FxProvider,
    FxQuote,
    Listing,
    PricePoint,
    PriceProvider,
    PriceSeries,
    ProviderError,
    PublishedDividend,
    Quote,
    ShareSplit,
)

FIXTURES_DIR = Path(__file__).parents[2] / "fixtures"


@lru_cache
def _data() -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / "yahoo_demo.json").read_text(encoding="utf-8"))


class DemoProvider(PriceProvider):
    name = "demo"

    def search(self, isin: str) -> list[Listing]:
        return []

    def get_quote(self, ticker: str) -> Quote:
        price = _data()["prices"].get(ticker)
        if price is None:
            raise ProviderError(f"demo: no quote for {ticker}")
        # The file does not say in which currency: "" is "unknown", accepted as the Asset's.
        return Quote(ticker=ticker, price=price, currency="", price_scale=1.0)

    def get_history(self, ticker: str, start: date, end: date) -> PriceSeries:
        quote = self.get_quote(ticker)
        days = (start + timedelta(days=n) for n in range((end - start).days + 1))
        points = [PricePoint(day, quote.price) for day in days if day.weekday() < 5]
        return PriceSeries(points, quote.currency, quote.price_scale)

    def get_splits(self, ticker: str) -> list[ShareSplit]:
        return []

    def get_dividends(self, ticker: str) -> list[PublishedDividend]:
        events = _data()["events"].get(ticker)
        if events is None:
            return []
        return [
            PublishedDividend(date.fromisoformat(day), amount, events["currency"])
            for day, amount in events["history"]
        ]

    def get_announced_dividend(self, ticker: str) -> PublishedDividend | None:
        events = _data()["events"].get(ticker, {})
        announced = events.get("announced")
        if announced is None:
            return None
        return PublishedDividend(
            ex_date=date.fromisoformat(announced["ex_date"]),
            amount=announced["amount"],
            currency=events["currency"],
            pay_date=date.fromisoformat(announced["pay_date"]),
        )


class DemoFxProvider(FxProvider):
    name = "demo"

    def get_rate(self, currency: str, on_date: date) -> FxQuote:
        rate = _data()["fx"].get(currency)
        if rate is None:
            raise ProviderError(f"demo: unknown currency {currency}")
        return FxQuote(currency=currency, rate_date=on_date, rate=rate, source=self.name)

    def get_rates(self, currency: str, start: date, end: date) -> list[FxQuote]:
        days = (start + timedelta(days=n) for n in range((end - start).days + 1))
        return [self.get_rate(currency, day) for day in days]
