"""An exchange rate to show in a report, such as AUD to JPY for the Hakuba topic.

The European Central Bank publishes its rates once each working day. They are
read through Frankfurter (frankfurter.dev), which is free and needs no key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import httpx

from research.extractor import USER_AGENT

log = logging.getLogger(__name__)

_RATE_URL = "https://api.frankfurter.dev/v2/providers/ecb/rate/{base}/{quote}"


@dataclass(frozen=True)
class ExchangeRate:
    base: str
    quote: str
    rate: float | None = None        # quote per 1 base; None if it couldn't be read
    day: date | None = None          # the working day it was published for


def fetch_exchange_rate(
    pair: str, *, timeout_seconds: float = 15, transport: httpx.BaseTransport | None = None,
) -> ExchangeRate:
    """The latest rate for a pair such as "AUD/JPY". It never raises: a report is
    still worth posting without the rate, and says that it couldn't be read."""
    base, quote = pair.split("/")
    try:
        with httpx.Client(timeout=timeout_seconds, transport=transport, headers={"User-Agent": USER_AGENT}) as client:
            response = client.get(_RATE_URL.format(base=base, quote=quote))
            response.raise_for_status()
            data = response.json()
        rate, day = float(data["rate"]), date.fromisoformat(data["date"])
        if rate <= 0:
            raise ValueError(f"rate {rate}")
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        log.warning("Exchange rate %s could not be read: %s: %s", pair, type(exc).__name__, exc)
        return ExchangeRate(base, quote)
    return ExchangeRate(base, quote, rate, day)
