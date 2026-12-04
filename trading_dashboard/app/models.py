"""Shared data models."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class Trade:
    """A single normalised execution (fill) from any exchange."""

    exchange: str  # "bybit" | "revolut_x" | ...
    trade_id: str  # unique per exchange
    symbol: str  # normalised "BASE-QUOTE", e.g. "BTC-EUR"
    base: str
    quote: str
    side: str  # "buy" | "sell"
    price: float  # in quote currency
    qty: float  # in base currency
    ts_ms: int
    market: Optional[str] = None  # e.g. "spot" / "linear"
    fee: Optional[float] = None
    fee_currency: Optional[str] = None
    order_id: Optional[str] = None
    is_maker: Optional[bool] = None
    raw: Dict[str, Any] = field(default_factory=dict)
