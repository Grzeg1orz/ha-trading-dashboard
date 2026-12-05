"""aiohttp web app: JSON API + static UI (served through HA ingress)."""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List

from aiohttp import ClientSession, ClientTimeout, web

from .config import Config
from .db import Database
from .exchanges.base import Exchange
from .market import GRANULARITIES, MarketData, MarketError
from .sync import SyncService

log = logging.getLogger("web")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
DAY_S = 86400
MAX_CANDLES = 8000

# style-src needs 'unsafe-inline': the chart library positions its DOM via inline styles.
# Scripts stay locked to 'self' (no inline/eval), which is what matters for XSS.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)


def build_app(cfg: Config, db: Database, exchanges: List[Exchange], market: MarketData, sync: SyncService) -> web.Application:
    @web.middleware
    async def security(request: web.Request, handler):
        # Only the HA ingress gateway (and loopback) may reach the UI. Authentication is done by HA.
        if request.remote not in cfg.allowed_remotes:
            log.warning("rejected connection from %s", request.remote)
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            resp = await handler(request)
        except web.HTTPException as exc:
            if exc.status < 400:
                raise
            resp = web.json_response({"error": exc.reason}, status=exc.status)
        except MarketError as exc:
            resp = web.json_response({"error": str(exc)}, status=502)
        except Exception:  # noqa: BLE001 - never leak internals to the client
            log.exception("unhandled error on %s", request.path)
            resp = web.json_response({"error": "internal error"}, status=500)
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    routes = web.RouteTableDef()

    def _int(request: web.Request, key: str, default=None, lo=None, hi=None):
        raw = request.query.get(key)
        if raw is None or raw == "":
            return default
        try:
            v = int(raw)
        except ValueError:
            raise web.HTTPBadRequest(reason="invalid %s" % key)
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            raise web.HTTPBadRequest(reason="invalid %s" % key)
        return v

    @routes.get("/")
    async def index(_: web.Request):
        return web.FileResponse(os.path.join(STATIC_DIR, "index.html"))

    @routes.get("/api/config")
    async def get_config(_: web.Request):
        return web.json_response({
            "base_asset": cfg.base_asset,
            "backfill_days": cfg.backfill_days,
            "granularities": list(GRANULARITIES),
            "exchanges": [{"name": e.name, "label": e.label} for e in exchanges],
            "stats": db.stats(),
            "server_time_ms": int(time.time() * 1000),
        })

    @routes.get("/api/status")
    async def get_status(_: web.Request):
        return web.json_response({**sync.status(), "stats": db.stats()})

    @routes.post("/api/sync")
    async def post_sync(_: web.Request):
        import asyncio
        asyncio.ensure_future(sync.run_once())
        return web.json_response({"started": True}, status=202)

    @routes.get("/api/candles")
    async def get_candles(request: web.Request):
        gran = _int(request, "gran", 3600)
        if gran not in GRANULARITIES:
            raise web.HTTPBadRequest(reason="invalid gran")
        now = int(time.time())
        to_ts = _int(request, "to", now, lo=0)
        from_ts = _int(request, "from", to_ts - 30 * DAY_S, lo=0)
        from_ts = max(from_ts, to_ts - MAX_CANDLES * gran)  # clamp instead of failing
        async with ClientSession(timeout=ClientTimeout(total=60)) as session:
            await market.ensure_candles(session, gran, from_ts, to_ts)
        rows = market.candles(gran, from_ts - from_ts % gran, to_ts)
        return web.json_response({
            "gran": gran,
            "from": from_ts,
            "candles": [{"time": r["ts"], "open": r["o"], "high": r["h"], "low": r["l"], "close": r["c"],
                         "volume": r["v"]} for r in rows],
        })

    @routes.get("/api/price")
    async def get_price(_: web.Request):
        """Latest BTC/USD reference price from the configured Coinbase Exchange API."""
        url = "%s/products/%s-USD/ticker" % (cfg.price_base_url, cfg.base_asset)
        async with ClientSession(timeout=ClientTimeout(total=10)) as session:
            async with session.get(url, headers={"User-Agent": "ha-trading-dashboard"}) as resp:
                if resp.status != 200:
                    raise MarketError("price source HTTP %s" % resp.status)
                data = await resp.json(content_type=None)
        return web.json_response({
            "price": float(data["price"]),
            "time": data.get("time"),
            "source": "Coinbase",
        })

    @routes.get("/api/trades")
    async def get_trades(request: web.Request):
        from_ms = _int(request, "from_ms", None, lo=0)
        to_ms = _int(request, "to_ms", None, lo=0)
        exchange = request.query.get("exchange") or None
        symbol = request.query.get("symbol") or None
        rows = db.list_trades(from_ms, to_ms, exchange, symbol)
        out: List[Dict[str, Any]] = []
        for r in rows:
            rate = market.to_usd_rate(r["quote"], r["ts_ms"])
            price_usd = r["price"] * rate if rate is not None else None
            out.append({
                "id": r["id"], "exchange": r["exchange"], "trade_id": r["trade_id"], "symbol": r["symbol"],
                "base": r["base"], "quote": r["quote"], "market": r["market"], "side": r["side"],
                "price": r["price"], "qty": r["qty"], "quote_amount": r["price"] * r["qty"],
                "ts_ms": r["ts_ms"], "fee": r["fee"], "fee_currency": r["fee_currency"],
                "order_id": r["order_id"], "is_maker": None if r["is_maker"] is None else bool(r["is_maker"]),
                "fx_to_usd": rate, "price_usd": price_usd,
            })
        labels = {e.name: e.label for e in exchanges}
        return web.json_response({"trades": out, "exchange_labels": labels})

    app = web.Application(middlewares=[security])
    app.add_routes(routes)
    app.router.add_static("/static", STATIC_DIR, follow_symlinks=False)
    return app
