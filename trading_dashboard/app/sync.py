"""Background trade synchronisation.

Per (exchange, scope) we persist the covered time range [from_ms, until_ms]:
  * first run   -> backfill `backfill_days` back from now
  * later runs  -> only fetch from `until_ms - overlap` to now (idempotent: duplicates ignored)
  * if `backfill_days` is increased, the older part is fetched too
State is saved after every successful window, so a failure never loses progress.
Nothing is ever deleted (no retention).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

import aiohttp

from .config import Config
from .db import Database
from .exchanges.base import Exchange, ExchangeError
from .market import MarketData

log = logging.getLogger("sync")

DAY_MS = 24 * 3600 * 1000
OVERLAP_MS = 2 * 3600 * 1000  # re-read last 2h to be safe about late-arriving fills


class SyncService:
    def __init__(self, cfg: Config, db: Database, exchanges: List[Exchange], market: MarketData):
        self.cfg = cfg
        self.db = db
        self.exchanges = exchanges
        self.market = market
        self._lock = asyncio.Lock()
        self.running = False
        self.last_cycle_ms: Optional[int] = None

    async def sync_scope(self, session: aiohttp.ClientSession, ex: Exchange, scope: str) -> int:
        now = int(time.time() * 1000)
        desired_start = now - self.cfg.backfill_days * DAY_MS
        st = self.db.get_state(ex.name, scope)
        new_rows = 0
        err: Optional[str] = None
        if st and st["from_ms"] is not None and st["until_ms"] is not None:
            f, u = st["from_ms"], st["until_ms"]
        else:
            f, u = desired_start, desired_start
        try:
            # 1) older history if the backfill window was extended
            while desired_start < f:
                w_start = max(desired_start, f - ex.window_ms)
                trades = await ex.fetch_window(session, scope, w_start, f)
                new_rows += self.db.insert_trades(trades)
                f = w_start
                self.db.set_state(ex.name, scope, f, u, None)
            # 2) forward sync up to now
            cur = max(u - OVERLAP_MS, f)
            while cur < now:
                w_end = min(cur + ex.window_ms, now)
                trades = await ex.fetch_window(session, scope, cur, w_end)
                new_rows += self.db.insert_trades(trades)
                u = w_end
                self.db.set_state(ex.name, scope, f, u, None)
                cur = w_end
        except ExchangeError as exc:
            err = str(exc)
            log.warning("sync %s/%s failed: %s", ex.name, scope, err)
            self.db.set_state(ex.name, scope, f, u, err)
        except Exception:  # noqa: BLE001 - keep the loop alive, details only in server log
            err = "internal error (see add-on log)"
            log.exception("sync %s/%s crashed", ex.name, scope)
            self.db.set_state(ex.name, scope, f, u, err)
        return new_rows

    async def run_once(self) -> Dict[str, Any]:
        if self._lock.locked():
            return {"skipped": True}
        async with self._lock:
            self.running = True
            total = 0
            try:
                timeout = aiohttp.ClientTimeout(total=30)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    for ex in self.exchanges:
                        for scope in ex.scopes():
                            total += await self.sync_scope(session, ex, scope)
                    await self._refresh_fx(session)
            finally:
                self.running = False
                self.last_cycle_ms = int(time.time() * 1000)
            if total:
                log.info("sync cycle: %d new trades", total)
            return {"new_trades": total}

    async def _refresh_fx(self, session: aiohttp.ClientSession) -> None:
        for quote in self.db.trade_quotes():
            first = self.db.min_trade_ts(quote)
            if first is not None:
                await self.market.ensure_fx(session, quote, first)

    async def loop(self) -> None:
        interval = self.cfg.sync_interval_minutes * 60
        while True:
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001
                log.exception("sync loop error")
            await asyncio.sleep(interval)

    def status(self) -> Dict[str, Any]:
        return {
            "running": self.running,
            "last_cycle_ms": self.last_cycle_ms,
            "interval_minutes": self.cfg.sync_interval_minutes,
            "backfill_days": self.cfg.backfill_days,
            "exchanges": [ex.name for ex in self.exchanges],
            "scopes": self.db.all_states(),
        }
