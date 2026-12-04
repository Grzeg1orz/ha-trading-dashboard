"""Entrypoint: python -m app.main"""
from __future__ import annotations

import asyncio
import logging
import os
import socket

from aiohttp import web

from .config import ConfigError, load_config
from .db import Database
from .exchanges import build_exchanges
from .market import MarketData
from .sync import SyncService
from .web import build_app


def _bind_host(default: str) -> str:
    """Inside the add-on container bind to the container's own internal IP (not 0.0.0.0)."""
    if os.environ.get("HOST"):
        return default
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return default


def main() -> None:
    try:
        cfg = load_config()
    except ConfigError as exc:
        raise SystemExit("Invalid configuration: %s" % exc)
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format='{"time":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    log = logging.getLogger("main")
    os.makedirs(cfg.data_dir, exist_ok=True)

    db = Database(cfg.db_path)
    exchanges = build_exchanges(cfg)
    if not exchanges:
        log.warning("no exchange configured - set API keys in the add-on configuration")
    market = MarketData(cfg, db)
    sync = SyncService(cfg, db, exchanges, market)
    app = build_app(cfg, db, exchanges, market, sync)

    async def on_start(_: web.Application):
        app["sync_task"] = asyncio.ensure_future(sync.loop())

    async def on_stop(_: web.Application):
        app["sync_task"].cancel()
        db.close()

    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)

    host = _bind_host(cfg.host)
    log.info("starting on %s:%d, exchanges=%s", host, cfg.port, [e.name for e in exchanges])
    web.run_app(app, host=host, port=cfg.port, print=None, access_log=None)


if __name__ == "__main__":
    main()
