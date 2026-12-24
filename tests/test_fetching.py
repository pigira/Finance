"""Parallel requests to a provider, and the second try of those that fail."""

from collections import Counter

from app.providers.base import ProviderError
from app.services.fetching import fetch_all


def test_only_what_failed_is_tried_again() -> None:
    asked: Counter[str] = Counter()

    def fetch(item: str) -> str:
        asked[item] += 1
        if item == "flaky" and asked[item] == 1:
            raise ProviderError("timed out")
        if item == "dead":
            raise RuntimeError("no such ticker")
        return item.upper()

    fine, flaky, dead = fetch_all(fetch, ["fine", "flaky", "dead"])
    assert (fine, flaky) == ("FINE", "FLAKY")
    assert isinstance(dead, ProviderError) and "no such ticker" in str(dead)
    assert asked == {"fine": 1, "flaky": 2, "dead": 2}


def test_nothing_to_fetch() -> None:
    assert fetch_all(str, []) == []
