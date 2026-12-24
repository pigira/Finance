"""Several provider requests in parallel, and a second try for those that fail."""

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

from app.providers.base import ProviderError

logger = logging.getLogger(__name__)

Item = TypeVar("Item")
Result = TypeVar("Result")

MAX_PARALLEL_REQUESTS = 8
# Most failures are momentary (a timeout, too many requests at once): ask again a little
# later, fewer at a time.
RETRY_PAUSE_SECONDS = 1.5
MAX_PARALLEL_RETRIES = 4


def fetch_all(fetch: Callable[[Item], Result], items: list[Item]) -> list[Result | ProviderError]:
    """`fetch` each item. An error is returned in the place of the result, never raised."""

    def fetch_one(item: Item) -> Result | ProviderError:
        try:
            return fetch(item)
        except ProviderError as exc:
            return exc
        except Exception as exc:  # a buggy provider must not break the page
            logger.exception("unexpected provider error for %s", item)
            return ProviderError(f"unexpected error: {exc}")

    if not items:
        return []
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_REQUESTS) as pool:
        results = list(pool.map(fetch_one, items))

    failed = [n for n, result in enumerate(results) if isinstance(result, ProviderError)]
    if failed:
        logger.info("%d of %d requests failed, trying them again", len(failed), len(items))
        time.sleep(RETRY_PAUSE_SECONDS)
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL_RETRIES) as pool:
            retried = pool.map(fetch_one, [items[n] for n in failed])
            for n, result in zip(failed, retried, strict=True):
                results[n] = result
    return results
