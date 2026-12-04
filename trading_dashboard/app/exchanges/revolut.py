"""Revolut X connector (private trades / fills per pair).

Auth (per Revolut X docs): Ed25519 signature over
    {timestamp_ms}{METHOD}{/api/1.0/...}{query_string}{body}
sent base64-encoded in X-Revx-Signature, plus X-Revx-API-Key and X-Revx-Timestamp.
"""
from __future__ import annotations

import base64
import logging
import time
from typing import Any, Dict, List
from urllib.parse import quote

import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from yarl import URL

from ..config import Config
from ..models import Trade
from .base import Exchange, ExchangeError

log = logging.getLogger("exchange.revolut")

PAGE_LIMIT = 1000
MAX_PAGES = 500


class RevolutX(Exchange):
    name = "revolut_x"
    label = "Revolut X"
    window_ms = 7 * 24 * 3600 * 1000

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._key = None

    def configured(self) -> bool:
        return bool(self.cfg.revolut_api_key) and bool(self.cfg.revolut_pairs)

    def scopes(self) -> List[str]:
        return list(self.cfg.revolut_pairs)

    def _load_key(self) -> Ed25519PrivateKey:
        if self._key is None:
            try:
                with open(self.cfg.revolut_key_path, "rb") as fh:
                    key = load_pem_private_key(fh.read(), password=None)
            except (OSError, ValueError) as exc:
                raise ExchangeError("Cannot load Revolut X private key from %s" % self.cfg.revolut_key_path) from exc
            if not isinstance(key, Ed25519PrivateKey):
                raise ExchangeError("Revolut X private key must be Ed25519")
            self._key = key
        return self._key

    def preload(self) -> None:
        """Read the key early (while still root); a missing key is reported on first sync instead."""
        try:
            self._load_key()
        except ExchangeError:
            pass

    def _headers(self, path: str, query: str) -> Dict[str, str]:
        ts = str(int(time.time() * 1000))
        message = (ts + "GET" + path + query).encode()
        sig = base64.b64encode(self._load_key().sign(message)).decode()
        return {"X-Revx-API-Key": self.cfg.revolut_api_key, "X-Revx-Timestamp": ts, "X-Revx-Signature": sig}

    async def fetch_window(self, session, scope, start_ms, end_ms) -> List[Trade]:
        path = "/api/1.0/trades/private/%s" % scope
        out: List[Trade] = []
        cursor = ""
        for _ in range(MAX_PAGES):
            query = "start_date=%d&end_date=%d&limit=%d" % (start_ms, end_ms, PAGE_LIMIT)
            if cursor:
                query += "&cursor=" + quote(cursor, safe="")
            url = URL(self.cfg.revolut_base_url + path + "?" + query, encoded=True)  # signed == sent
            try:
                async with session.get(url, headers=self._headers(path, query)) as resp:
                    if resp.status != 200:
                        raise ExchangeError("Revolut X HTTP %s (%s)" % (resp.status, scope))
                    data = await resp.json(content_type=None)
            except aiohttp.ClientError as exc:
                raise ExchangeError("Revolut X network error (%s)" % type(exc).__name__) from exc
            for row in data.get("data", []):
                t = self._parse(row)
                if t:
                    out.append(t)
            cursor = (data.get("metadata") or {}).get("next_cursor") or ""
            if not cursor:
                break
        return out

    @staticmethod
    def _parse(row: Dict[str, Any]):
        side = str(row.get("s", "")).lower()
        if side not in ("buy", "sell"):
            return None
        base, quote_ccy = row["aid"].upper(), row["pc"].upper()
        return Trade(
            exchange="revolut_x",
            trade_id=str(row["tid"]),
            symbol="%s-%s" % (base, quote_ccy),
            base=base,
            quote=quote_ccy,
            side=side,
            price=float(row["p"]),
            qty=float(row["q"]),
            ts_ms=int(row["tdt"]),
            market="spot",
            raw=row,
        )
