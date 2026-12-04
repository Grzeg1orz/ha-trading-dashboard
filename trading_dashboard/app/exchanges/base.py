"""Exchange connector interface.

To add a new exchange: subclass `Exchange`, implement `scopes()` and
`fetch_window()`, then register it in `exchanges/__init__.py::build_exchanges`.
"""
from __future__ import annotations

import abc
import logging
from typing import List

import aiohttp

from ..models import Trade

log = logging.getLogger("exchange")

# Known quote currencies, longest first - used to split symbols like "BTCUSDT".
KNOWN_QUOTES = ["USDT", "USDC", "USDE", "EUR", "USD", "GBP", "PLN", "BTC", "ETH", "DAI", "TRY", "BRL"]


class ExchangeError(Exception):
    """Raised for any connector failure. The message must be safe to show in the UI."""


def split_symbol(symbol: str):
    """'BTCUSDT' -> ('BTC','USDT'); 'BTC-USD' / 'BTC/USD' / 'BTCPERP' handled too."""
    s = symbol.upper()
    for sep in ("-", "/", "_"):
        if sep in s:
            b, q = s.split(sep, 1)
            return b, q
    if s.endswith("PERP"):
        return s[:-4], "USDC"
    for q in sorted(KNOWN_QUOTES, key=len, reverse=True):
        if s.endswith(q) and len(s) > len(q):
            return s[: -len(q)], q
    return s, ""


class Exchange(abc.ABC):
    name: str = ""
    label: str = ""
    # Max time range (ms) accepted by the API in a single window.
    window_ms: int = 7 * 24 * 3600 * 1000

    @abc.abstractmethod
    def configured(self) -> bool:
        """True when credentials are present."""

    @abc.abstractmethod
    def scopes(self) -> List[str]:
        """Independent sync units (e.g. one per product category or pair)."""

    @abc.abstractmethod
    async def fetch_window(
        self, session: aiohttp.ClientSession, scope: str, start_ms: int, end_ms: int
    ) -> List[Trade]:
        """Return ALL trades in [start_ms, end_ms] for the scope (handle pagination)."""
