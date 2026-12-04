from __future__ import annotations

from typing import List

from ..config import Config
from .base import Exchange
from .bybit import Bybit
from .revolut import RevolutX


def build_exchanges(cfg: Config) -> List[Exchange]:
    """Register new exchange connectors here."""
    return [ex for ex in (Bybit(cfg), RevolutX(cfg)) if ex.configured()]
