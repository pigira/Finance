"""ECB reference rates through the Frankfurter API (https://frankfurter.dev).

The ECB publishes one reference rate per currency on every TARGET business
day, around 16:00 CET. Frankfurter exposes them as, for instance:

    GET {base}/2024-03-16?base=EUR&symbols=USD
    -> {"amount": 1.0, "base": "EUR", "date": "2024-03-15", "rates": {"USD": 1.0892}}

2024-03-16 is a Saturday: the API answers with the rate of the previous
business day and says so in "date". We keep that effective date in
`FxQuote.rate_date`. The service layer additionally walks back day by day when
a provider returns nothing, so the app does not depend on this behaviour.

A range of dates is one request, whatever its length:

    GET {base}/2024-03-14..2024-03-18?base=EUR&symbols=USD
    -> {..., "rates": {"2024-03-14": {"USD": 1.0925}, "2024-03-15": {"USD": 1.0892}, ...}}
"""

from datetime import date
from typing import Any

import httpx

from app.providers.base import FxProvider, FxQuote, ProviderError


class FrankfurterProvider(FxProvider):
    name = "ecb"

    def __init__(
        self,
        base_url: str,
        timeout: float = 5.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = http_client or httpx.Client(timeout=timeout)

    def get_rate(self, currency: str, on_date: date) -> FxQuote | None:
        payload = self._get(on_date.isoformat(), currency)
        if payload is None:
            return None  # nothing published on or before that date
        try:
            return self._quote(currency, payload["date"], payload["rates"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError(f"Frankfurter: unexpected answer for {currency}") from exc

    def get_rates(self, currency: str, start: date, end: date) -> list[FxQuote]:
        payload = self._get(f"{start.isoformat()}..{end.isoformat()}", currency)
        if payload is None:
            return []
        try:
            quotes = [
                self._quote(currency, day, rates) for day, rates in sorted(payload["rates"].items())
            ]
        except (AttributeError, ValueError, KeyError, TypeError) as exc:
            raise ProviderError(f"Frankfurter: unexpected answer for {currency}") from exc
        # A range that starts on a weekend is answered from the Friday before it.
        return [quote for quote in quotes if start <= quote.rate_date <= end]

    def _get(self, dates: str, currency: str) -> Any:
        """The JSON answer for one date or a range; None when there is no rate."""
        url = f"{self._base_url}/{dates}"
        try:
            response = self._client.get(url, params={"base": "EUR", "symbols": currency})
        except httpx.HTTPError as exc:
            raise ProviderError(f"Frankfurter unreachable: {exc}") from exc

        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ProviderError(f"Frankfurter answered HTTP {response.status_code} for {currency}")
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(f"Frankfurter: unexpected answer for {currency}") from exc

    def _quote(self, currency: str, day: str, rates: dict[str, float]) -> FxQuote:
        rate = float(rates[currency])
        if rate <= 0:
            raise ProviderError(f"Frankfurter: invalid rate {rate} for {currency}")
        return FxQuote(currency, date.fromisoformat(day), rate, self.name)
