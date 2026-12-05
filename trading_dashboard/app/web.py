"""aiohttp web app: JSON API + static UI (served through HA ingress)."""
from __future__ import annotations

import logging
import os
import time
import json
import uuid
import re
from pathlib import Path
from urllib.parse import quote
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
MAX_DOCUMENT_BYTES = 15 * 1024 * 1024
ALLOWED_DOCUMENT_TYPES = {
    ".eml": "message/rfc822", ".pdf": "application/pdf", ".html": "text/html",
    ".htm": "text/html", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".webp": "image/webp", ".txt": "text/plain",
}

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
    document_dir = os.path.join(cfg.data_dir, "documents")
    os.makedirs(document_dir, exist_ok=True)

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

    @routes.get("/api/documents")
    async def get_documents(request: web.Request):
        trade_id = _int(request, "trade_id", None, lo=1)
        return web.json_response({"documents": db.list_documents(trade_id)})

    @routes.post("/api/documents")
    async def post_document(request: web.Request):
        # Multipart upload: one file and one JSON array of linked trade database IDs.
        try:
            form = await request.post()
            uploaded = form.get("file")
            if uploaded is None or not hasattr(uploaded, "file"):
                raise web.HTTPBadRequest(reason="missing file")
            original_name = Path(str(uploaded.filename or "document")).name
            suffix = Path(original_name).suffix.lower()
            if suffix not in ALLOWED_DOCUMENT_TYPES:
                raise web.HTTPBadRequest(reason="unsupported file type")
            raw = uploaded.file.read(MAX_DOCUMENT_BYTES + 1)
            if not raw:
                raise web.HTTPBadRequest(reason="empty file")
            if len(raw) > MAX_DOCUMENT_BYTES:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_DOCUMENT_BYTES, actual_size=len(raw))
            try:
                trade_ids = json.loads(str(form.get("trade_ids", "[]")))
                if not isinstance(trade_ids, list) or not trade_ids:
                    raise ValueError()
                trade_ids = [int(x) for x in trade_ids]
            except (ValueError, TypeError, json.JSONDecodeError):
                raise web.HTTPBadRequest(reason="select at least one valid trade")
            import hashlib
            digest = hashlib.sha256(raw).hexdigest()
            existing = db.get_document_by_sha256(digest)
            if existing:
                raise web.HTTPConflict(reason="this file is already archived (document #%s)" % existing["id"])
            stored_name = uuid.uuid4().hex + suffix
            path = os.path.join(document_dir, stored_name)
            with open(path, "xb") as fh:
                fh.write(raw)
            try:
                doc_id = db.add_document(stored_name, original_name, ALLOWED_DOCUMENT_TYPES[suffix],
                                          len(raw), digest, trade_ids)
            except Exception:
                os.unlink(path)
                raise
            return web.json_response({"id": doc_id, "uploaded": True}, status=201)
        except web.HTTPException:
            raise
        except Exception as exc:
            log.warning("document upload failed: %s", exc)
            raise web.HTTPBadRequest(reason="invalid upload")

    @routes.get("/api/documents/{document_id:\\d+}/file")
    async def get_document_file(request: web.Request):
        document_id = int(request.match_info["document_id"])
        doc = db.get_document(document_id)
        if not doc:
            raise web.HTTPNotFound()
        path = os.path.join(document_dir, doc["stored_name"])
        if not os.path.isfile(path):
            raise web.HTTPNotFound(reason="document file missing")
        # Always download untrusted HTML/EML rather than rendering it in the authenticated UI origin.
        safe_name = re.sub(r"[\\r\\n\\x00-\\x1f\\x7f]", "_", doc["original_name"]).replace('"', "_")
        return web.FileResponse(path, headers={
            "Content-Type": doc["media_type"],
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(safe_name, safe=""),
            "X-Content-Type-Options": "nosniff",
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

    app = web.Application(middlewares=[security], client_max_size=MAX_DOCUMENT_BYTES + 1024 * 1024)
    app.add_routes(routes)
    app.router.add_static("/static", STATIC_DIR, follow_symlinks=False)
    return app
