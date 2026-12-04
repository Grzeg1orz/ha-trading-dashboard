"""Market data: BTC/USD candles (Coinbase public API) and FX rates (Frankfurter / ECB).

Candles are cached forever in SQLite (no retention), only missing ranges are fetched.
The price series is a *reference* BTC/USD chart; your own fills are overlaid on it.
"""
from __future__ import annotations

import asyncio
import bisect
import datetime as dt
import logging
import time
from typing import Dict, List, Optional, Tuple

import aiohttp

from .config import Config
from .db import Database

log = logging.getLogger("market")

GRANULARITIES = (900, 3600, 21600, 86400)  # Coinbase-supported subset
CB_MAX_CANDLES = 300
MAX_CANDLES_PER_REQUEST = 8000
USD_PEGGED = {"USD", "USDC", "USDT", "USDE", "DAI", "FDUSD", "PYUSD"}


class MarketError(Exception):
    pass


class MarketData:
    def __init__(self, cfg: Config, db: Database):
        self.cfg = cfg
        self.db = db
        self._lock = asyncio.Lock()
        self._fx: Dict[str, Tuple[List[str], List[float]]] = {}
        self._reload_fx()

    # ---- candles ------------------------------------------------------
    async def _fetch_cb(self, session: aiohttp.ClientSession, gran: int, start: int, end: int):
        """Fetch [start, end] (unix s) in <=300-candle chunks."""
        rows = []
        step = CB_MAX_CANDLES * gran
        cur = start
        while cur < end:
            nxt = min(cur + step, end)
            iso = lambda ts: dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            url = "%s/products/%s-USD/candles?granularity=%d&start=%s&end=%s" % (
                self.cfg.price_base_url, self.cfg.base_asset, gran, iso(cur), iso(nxt))
            try:
                async with session.get(url, headers={"User-Agent": "ha-trading-dashboard"}) as resp:
                    if resp.status != 200:
                        raise MarketError("candle source HTTP %s" % resp.status)
                    data = await resp.json(content_type=None)
            except aiohttp.ClientError as exc:
                raise MarketError("candle source network error (%s)" % type(exc).__name__) from exc
            for r in data:  # [time, low, high, open, close, volume]
                rows.append((int(r[0]), float(r[3]), float(r[2]), float(r[1]), float(r[4]), float(r[5])))
            cur = nxt
            await asyncio.sleep(0.15)  # stay well under public rate limit
        return rows

    async def ensure_candles(self, session: aiohttp.ClientSession, gran: int, from_ts: int, to_ts: int) -> None:
        if gran not in GRANULARITIES:
            raise MarketError("unsupported granularity")
        now = int(time.time())
        to_ts = min(to_ts, now)
        from_ts = from_ts - from_ts % gran
        if to_ts <= from_ts:
            return
        if (to_ts - from_ts) // gran > MAX_CANDLES_PER_REQUEST:
            raise MarketError("range too large for this granularity")
        async with self._lock:
            cover = self.db.get_cover(gran)
            if cover is None:
                fetch = [(from_ts, to_ts)]
                new_cover = (from_ts, to_ts)
            else:
                cf, ct = cover
                fetch = []
                if from_ts < cf:
                    fetch.append((from_ts, cf))
                # always re-fetch from the last (possibly partial) candle onwards
                tail_start = max(ct - gran, cf)
                if to_ts > tail_start:
                    fetch.append((tail_start, to_ts))
                new_cover = (min(cf, from_ts), max(ct, to_ts))
            for s, e in fetch:
                rows = await self._fetch_cb(session, gran, s, e)
                self.db.upsert_candles(gran, rows)
            if fetch:
                self.db.set_cover(gran, *new_cover)

    def candles(self, gran: int, from_ts: int, to_ts: int) -> List[Dict]:
        return self.db.get_candles(gran, from_ts, to_ts)

    # ---- FX -----------------------------------------------------------
    def _reload_fx(self) -> None:
        self._fx = {}
        for cur, rows in self.db.all_fx().items():
            self._fx[cur] = ([d for d, _ in rows], [r for _, r in rows])

    async def ensure_fx(self, session: aiohttp.ClientSession, currency: str, since_ms: int) -> None:
        """Make sure daily currency->USD rates exist from (since - 7d) up to today."""
        currency = currency.upper()
        if currency in USD_PEGGED:
            return
        today = dt.datetime.now(dt.timezone.utc).date()
        start = dt.datetime.fromtimestamp(since_ms / 1000, dt.timezone.utc).date() - dt.timedelta(days=7)
        have_max = self.db.fx_max_day(currency)
        if have_max:
            start = max(start, dt.date.fromisoformat(have_max) - dt.timedelta(days=3))
        url = "%s/v1/%s..%s?base=%s&symbols=USD" % (self.cfg.fx_base_url, start, today, currency)
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    log.warning("FX source HTTP %s for %s", resp.status, currency)
                    return
                data = await resp.json(content_type=None)
        except aiohttp.ClientError as exc:
            log.warning("FX source error for %s (%s)", currency, type(exc).__name__)
            return
        rates = [(day, float(v["USD"])) for day, v in (data.get("rates") or {}).items() if "USD" in v]
        if rates:
            self.db.upsert_fx(currency, rates)
            self._reload_fx()

    def to_usd_rate(self, currency: str, ts_ms: int) -> Optional[float]:
        """Return 1 unit of `currency` in USD at the time, or None if unknown."""
        currency = currency.upper()
        if currency in USD_PEGGED:
            return 1.0
        series = self._fx.get(currency)
        if not series:
            return None
        days, rates = series
        day = dt.datetime.fromtimestamp(ts_ms / 1000, dt.timezone.utc).date().isoformat()
        i = bisect.bisect_right(days, day) - 1
        return rates[max(i, 0)]
