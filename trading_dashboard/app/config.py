"""Configuration loading (HA add-on options -> Config)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import List, Tuple

PAIR_RE = re.compile(r"^[A-Z0-9]{2,10}-[A-Z0-9]{2,10}$")
ASSET_RE = re.compile(r"^[A-Z0-9]{2,10}$")


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    data_dir: str = "/data"
    config_dir: str = "/config"

    base_asset: str = "BTC"
    backfill_days: int = 30
    sync_interval_minutes: int = 5

    bybit_api_key: str = ""
    bybit_api_secret: str = ""
    bybit_base_url: str = "https://api.bybit.com"
    bybit_categories: List[str] = field(default_factory=lambda: ["spot"])

    revolut_api_key: str = ""
    revolut_private_key_file: str = "revolut_private.pem"
    revolut_base_url: str = "https://revx.revolut.com"
    revolut_pairs: List[str] = field(default_factory=lambda: ["BTC-USD", "BTC-EUR", "BTC-USDC"])

    price_base_url: str = "https://api.exchange.coinbase.com"
    fx_base_url: str = "https://api.frankfurter.dev"

    log_level: str = "info"

    host: str = "127.0.0.1"
    port: int = 8099
    # Only these peers may talk to the web UI (HA ingress gateway + loopback).
    allowed_remotes: Tuple[str, ...] = ("172.30.32.2", "127.0.0.1", "::1")

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "trades.db")

    @property
    def revolut_key_path(self) -> str:
        p = self.revolut_private_key_file
        return p if os.path.isabs(p) else os.path.join(self.config_dir, p)


def _https(url: str, name: str) -> str:
    url = url.rstrip("/")
    if not url.startswith("https://") and os.environ.get("DEV_ALLOW_HTTP") != "1":
        raise ConfigError("%s must be an https:// URL" % name)
    return url


def load_config(options_path: str = "") -> Config:
    options_path = options_path or os.environ.get("OPTIONS_PATH", "/data/options.json")
    opts = {}
    if os.path.exists(options_path):
        with open(options_path, "r", encoding="utf-8") as fh:
            opts = json.load(fh)

    cfg = Config(
        data_dir=os.environ.get("DATA_DIR", "/data"),
        config_dir=os.environ.get("CONFIG_DIR", "/config"),
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8099")),
    )
    extra = os.environ.get("ALLOWED_REMOTES")
    if extra:
        cfg.allowed_remotes = tuple(x.strip() for x in extra.split(",") if x.strip())

    cfg.base_asset = str(opts.get("base_asset", cfg.base_asset)).upper()
    cfg.backfill_days = int(opts.get("backfill_days", cfg.backfill_days))
    cfg.sync_interval_minutes = int(opts.get("sync_interval_minutes", cfg.sync_interval_minutes))
    cfg.bybit_api_key = str(opts.get("bybit_api_key", "") or "")
    cfg.bybit_api_secret = str(opts.get("bybit_api_secret", "") or "")
    cfg.bybit_base_url = _https(str(opts.get("bybit_base_url", cfg.bybit_base_url)), "bybit_base_url")
    cfg.bybit_categories = [str(x) for x in opts.get("bybit_categories", cfg.bybit_categories)]
    cfg.revolut_api_key = str(opts.get("revolut_api_key", "") or "")
    cfg.revolut_private_key_file = str(opts.get("revolut_private_key_file", cfg.revolut_private_key_file))
    cfg.revolut_base_url = _https(str(opts.get("revolut_base_url", cfg.revolut_base_url)), "revolut_base_url")
    cfg.revolut_pairs = [str(x).upper() for x in opts.get("revolut_pairs", cfg.revolut_pairs)]
    cfg.price_base_url = _https(str(opts.get("price_base_url", cfg.price_base_url)), "price_base_url")
    cfg.fx_base_url = _https(str(opts.get("fx_base_url", cfg.fx_base_url)), "fx_base_url")
    cfg.log_level = str(opts.get("log_level", cfg.log_level)).lower()

    if not ASSET_RE.match(cfg.base_asset):
        raise ConfigError("invalid base_asset")
    if not 1 <= cfg.backfill_days <= 730:
        raise ConfigError("backfill_days must be 1..730")
    if not 1 <= cfg.sync_interval_minutes <= 1440:
        raise ConfigError("sync_interval_minutes must be 1..1440")
    for p in cfg.revolut_pairs:
        if not PAIR_RE.match(p):
            raise ConfigError("invalid revolut pair: %r" % p)
    for c in cfg.bybit_categories:
        if c not in ("spot", "linear"):
            raise ConfigError("invalid bybit category: %r" % c)
    return cfg
