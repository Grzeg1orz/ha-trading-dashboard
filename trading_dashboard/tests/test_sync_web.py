import time

import pytest
from aiohttp import ClientSession
from aiohttp.test_utils import TestClient, TestServer

from app.exchanges.base import Exchange, ExchangeError
from app.market import MarketData
from app.models import Trade
from app.sync import DAY_MS, SyncService
from app.web import build_app



def mk(tid, ts, exchange="fake", quote="EUR", side="buy", price=40000.0):
    return Trade(exchange=exchange, trade_id=tid, symbol="BTC-" + quote, base="BTC", quote=quote,
                 side=side, price=price, qty=0.01, ts_ms=ts)


class FakeExchange(Exchange):
    name = "fake"
    label = "Fake"
    window_ms = 7 * DAY_MS

    def __init__(self, trades):
        self.trades = trades
        self.calls = []
        self.fail = False

    def configured(self):
        return True

    def scopes(self):
        return ["s1"]

    async def fetch_window(self, session, scope, start_ms, end_ms):
        self.calls.append((start_ms, end_ms))
        if self.fail:
            raise ExchangeError("boom")
        return [t for t in self.trades if start_ms <= t.ts_ms <= end_ms]


def test_db_dedupe_and_never_deletes(db):
    now = int(time.time() * 1000)
    assert db.insert_trades([mk("a", now), mk("b", now)]) == 2
    assert db.insert_trades([mk("a", now), mk("c", now)]) == 1  # duplicate ignored
    # a trade far outside any backfill window stays (no retention)
    db.insert_trades([mk("old", now - 400 * DAY_MS)])
    assert len(db.list_trades()) == 4
    import inspect, app.db as dbmod
    assert "DELETE" not in inspect.getsource(dbmod).upper().replace("NO CODE PATH THAT DELETES", "")


async def test_sync_backfill_then_incremental(cfg, db):
    now = int(time.time() * 1000)
    ex = FakeExchange([mk("t1", now - 20 * DAY_MS), mk("t2", now - 1 * DAY_MS), mk("t3", now - 60 * 1000)])
    svc = SyncService(cfg, db, [ex], MarketData(cfg, db))
    r = await svc.run_once()
    assert r["new_trades"] == 3
    assert len(ex.calls) >= 5  # 30 days / 7-day windows
    first_calls = len(ex.calls)
    r = await svc.run_once()
    assert r["new_trades"] == 0  # idempotent
    assert len(ex.calls) == first_calls + 1  # only one small incremental window
    assert ex.calls[-1][1] - ex.calls[-1][0] < DAY_MS
    st = db.get_state("fake", "s1")
    assert st["last_error"] is None


async def test_sync_extended_backfill_fetches_older(cfg, db):
    now = int(time.time() * 1000)
    ex = FakeExchange([mk("t1", now - 50 * DAY_MS), mk("t2", now - 2 * DAY_MS)])
    svc = SyncService(cfg, db, [ex], MarketData(cfg, db))
    await svc.run_once()
    assert len(db.list_trades()) == 1  # only within 30d
    cfg.backfill_days = 60
    await svc.run_once()
    assert len(db.list_trades()) == 2


async def test_sync_failure_keeps_progress_and_recovers(cfg, db):
    now = int(time.time() * 1000)
    ex = FakeExchange([mk("t1", now - 10 * DAY_MS)])
    ex.fail = True
    svc = SyncService(cfg, db, [ex], MarketData(cfg, db))
    await svc.run_once()
    st = db.get_state("fake", "s1")
    assert st["last_error"] == "boom"
    ex.fail = False
    await svc.run_once()
    assert len(db.list_trades()) == 1
    assert db.get_state("fake", "s1")["last_error"] is None


async def test_fx_conversion(cfg, db):
    md = MarketData(cfg, db)
    db.upsert_fx("EUR", [("2026-01-01", 1.10), ("2026-01-05", 1.20)])
    md._reload_fx()
    import datetime as dt
    ms = lambda d: int(dt.datetime.fromisoformat(d).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    assert md.to_usd_rate("EUR", ms("2026-01-03T12:00:00")) == 1.10
    assert md.to_usd_rate("EUR", ms("2026-01-06T12:00:00")) == 1.20
    assert md.to_usd_rate("USDC", 0) == 1.0
    assert md.to_usd_rate("PLN", 0) is None
    db.upsert_fx("PLN", [("2026-01-01", 0.25)])
    md._reload_fx()
    assert md.to_usd_rate("PLN", ms("2026-01-01T12:00:00")) == 0.25


async def test_web_api(cfg, db):
    now = int(time.time() * 1000)
    db.insert_trades([mk("t1", now - 5000, quote="USDC", side="sell", price=50000.0),\n                      mk("pln1", now - 5000, exchange="bybit", quote="PLN", side="buy", price=350000.0)])\n    import datetime as dt\n    trade_day = dt.datetime.fromtimestamp((now - 5000) / 1000, dt.timezone.utc).date().isoformat()\n    db.upsert_fx("PLN", [(trade_day, 0.25)])
    ex = FakeExchange([])
    md = MarketData(cfg, db)
    svc = SyncService(cfg, db, [ex], md)
    app = build_app(cfg, db, [ex], md, svc)
    async with TestClient(TestServer(app)) as c:
        r = await c.get("/api/trades")
        assert r.status == 200
        assert "frame-ancestors" in r.headers["Content-Security-Policy"]
        body = await r.json()
        assert body["trades"][0]["price_usd"] == 50000.0 and body["trades"][0]["side"] == "sell"\n        pln_trade = next(t for t in body["trades"] if t["trade_id"] == "pln1")\n        assert pln_trade["quote"] == "PLN" and pln_trade["fx_to_usd"] == 0.25\n        assert pln_trade["price_usd"] == 87500.0
        assert (await c.get("/api/trades?from_ms=abc")).status == 400
        assert (await c.get("/api/candles?gran=7")).status == 400
        assert (await c.get("/api/config")).status == 200
        assert (await c.get("/")).status == 200
        assert (await c.get("/static/../config.py")).status in (403, 404)
        # sync is non-blocking and returns 202
        assert (await c.post("/api/sync")).status == 202


async def test_web_rejects_foreign_peer(cfg, db):
    cfg.allowed_remotes = ("172.30.32.2",)  # test client connects from 127.0.0.1
    ex = FakeExchange([])
    md = MarketData(cfg, db)
    app = build_app(cfg, db, [ex], md, SyncService(cfg, db, [ex], md))
    async with TestClient(TestServer(app)) as c:
        assert (await c.get("/api/config")).status == 403
