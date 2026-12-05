"""Bybit v5 connector (spot / linear executions)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any, Dict, List
from urllib.parse import urlencode

import aiohttp

from ..config import Config
from ..models import Trade
from .base import Exchange, ExchangeError, split_symbol

log = logging.getLogger("exchange.bybit")

RECV_WINDOW = "10000"
PAGE_LIMIT = 100
MAX_PAGES = 500


class Bybit(Exchange):
    name = "bybit"
    label = "ByBit"
    window_ms = 7 * 24 * 3600 * 1000 - 1000  # API limit: 7 days between start and end

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def configured(self) -> bool:
        return bool(self.cfg.bybit_api_key and self.cfg.bybit_api_secret)

    def scopes(self) -> List[str]:
        return list(self.cfg.bybit_categories)

    def _sign(self, ts: str, query: str) -> str:
        payload = ts + self.cfg.bybit_api_key + RECV_WINDOW + query
        return hmac.new(self.cfg.bybit_api_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()

    async def _get(self, session: aiohttp.ClientSession, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        query = urlencode(params)  # exactly this string is signed AND sent
        ts = str(int(time.time() * 1000))
        headers = {
            "X-BAPI-API-KEY": self.cfg.bybit_api_key,
            "X-BAPI-TIMESTAMP": ts,
            "X-BAPI-RECV-WINDOW": RECV_WINDOW,
            "X-BAPI-SIGN": self._sign(ts, query),
        }
        url = "%s%s?%s" % (self.cfg.bybit_base_url, path, query)
        try:
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200:
                    raise ExchangeError("Bybit HTTP %s" % resp.status)
                data = await resp.json(content_type=None)
        except aiohttp.ClientError as exc:
            raise ExchangeError("Bybit network error (%s)" % type(exc).__name__) from exc
        if data.get("retCode") != 0:
            raise ExchangeError("Bybit API error %s: %s" % (data.get("retCode"), str(data.get("retMsg"))[:120]))
        return data["result"]

    async def fetch_window(self, session, scope, start_ms, end_ms) -> List[Trade]:
        out: List[Trade] = []
        cursor = ""
        for _ in range(MAX_PAGES):
            params: Dict[str, Any] = {
                "category": scope,
                "startTime": start_ms,
                "endTime": end_ms,
                "limit": PAGE_LIMIT,
            }
            if cursor:
                params["cursor"] = cursor
            result = await self._get(session, "/v5/execution/list", params)
            for row in result.get("list", []):
                t = self._parse(row, scope, self.cfg.base_asset)
                if t:
                    out.append(t)
            cursor = result.get("nextPageCursor") or ""
            if not cursor:
                break
        return out

    @staticmethod
    def _parse(row: Dict[str, Any], category: str, base_asset: str = "BTC"):
        if row.get("execType", "Trade") != "Trade":
            return None  # funding, fee rebates, etc.
        side = str(row.get("side", "")).lower()
        if side not in ("buy", "sell"):
            return None
        base, quote = split_symbol(row["symbol"])
        if base.upper() != base_asset.upper():
            return None  # dashboard tracks only the configured base asset
        fee = row.get("execFee")
        return Trade(
            exchange="bybit",
            trade_id=str(row["execId"]),
            symbol="%s-%s" % (base, quote),
            base=base,
            quote=quote,
            side=side,
            price=float(row["execPrice"]),
            qty=float(row["execQty"]),
            ts_ms=int(row["execTime"]),
            market=category,
            fee=float(fee) if fee not in (None, "") else None,
            fee_currency=row.get("feeCurrency") or None,
            order_id=row.get("orderId"),
            is_maker=row.get("isMaker"),
            raw=row,
        )
