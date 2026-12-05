"""SQLite persistence.

IMPORTANT: there is intentionally NO code path that deletes or expires trades.
History is kept forever (no retention). Do not add one without a good reason.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .models import Trade

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    exchange     TEXT NOT NULL,
    trade_id     TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    base         TEXT NOT NULL,
    quote        TEXT NOT NULL,
    market       TEXT,
    side         TEXT NOT NULL CHECK (side IN ('buy','sell')),
    price        REAL NOT NULL,
    qty          REAL NOT NULL,
    ts_ms        INTEGER NOT NULL,
    fee          REAL,
    fee_currency TEXT,
    order_id     TEXT,
    is_maker     INTEGER,
    raw          TEXT,
    inserted_at  INTEGER NOT NULL,
    UNIQUE (exchange, trade_id)
);
CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades (ts_ms);
CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades (symbol, ts_ms);

CREATE TABLE IF NOT EXISTS sync_state (
    exchange    TEXT NOT NULL,
    scope       TEXT NOT NULL,
    from_ms     INTEGER,
    until_ms    INTEGER,
    last_run_ms INTEGER,
    last_error  TEXT,
    PRIMARY KEY (exchange, scope)
);

CREATE TABLE IF NOT EXISTS candles (
    gran INTEGER NOT NULL,    -- seconds
    ts   INTEGER NOT NULL,    -- bucket start, unix seconds
    o REAL NOT NULL, h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL, v REAL NOT NULL,
    PRIMARY KEY (gran, ts)
);

CREATE TABLE IF NOT EXISTS candle_cover (
    gran    INTEGER PRIMARY KEY,
    from_ts INTEGER NOT NULL,
    to_ts   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS fx_rates (
    currency TEXT NOT NULL,
    day      TEXT NOT NULL,   -- YYYY-MM-DD
    usd_rate REAL NOT NULL,   -- 1 unit of currency in USD
    PRIMARY KEY (currency, day)
);

CREATE TABLE IF NOT EXISTS documents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    stored_name  TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    media_type   TEXT NOT NULL,
    size_bytes   INTEGER NOT NULL,
    sha256       TEXT NOT NULL,
    added_at_ms  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS document_trades (
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    trade_id    INTEGER NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    PRIMARY KEY (document_id, trade_id)
);
CREATE INDEX IF NOT EXISTS idx_document_trades_trade ON document_trades (trade_id);
"""


class Database:
    def __init__(self, path: str, base_asset: str = "BTC"):
        self.base_asset = base_asset.upper()
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                self._conn.close()

    # ---- trades -------------------------------------------------------
    def insert_trades(self, trades: Iterable[Trade]) -> int:
        """Insert trades, ignoring duplicates. Returns number of NEW rows."""
        now = int(time.time() * 1000)
        trades = (t for t in trades if t.base.upper() == self.base_asset)
        rows = [
            (
                t.exchange, t.trade_id, t.symbol, t.base, t.quote, t.market, t.side,
                t.price, t.qty, t.ts_ms, t.fee, t.fee_currency, t.order_id,
                None if t.is_maker is None else int(t.is_maker),
                json.dumps(t.raw, separators=(",", ":")), now,
            )
            for t in trades
        ]
        if not rows:
            return 0
        with self._lock:
            before = self._conn.total_changes
            self._conn.executemany(
                "INSERT OR IGNORE INTO trades (exchange, trade_id, symbol, base, quote, market,"
                " side, price, qty, ts_ms, fee, fee_currency, order_id, is_maker, raw, inserted_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            self._conn.commit()
            return self._conn.total_changes - before

    def list_trades(
        self,
        from_ms: Optional[int] = None,
        to_ms: Optional[int] = None,
        exchange: Optional[str] = None,
        symbol: Optional[str] = None,
        limit: int = 20000,
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM trades WHERE base = ?"
        args: List[Any] = [self.base_asset]
        if from_ms is not None:
            sql += " AND ts_ms >= ?"
            args.append(from_ms)
        if to_ms is not None:
            sql += " AND ts_ms <= ?"
            args.append(to_ms)
        if exchange:
            sql += " AND exchange = ?"
            args.append(exchange)
        if symbol:
            sql += " AND symbol = ?"
            args.append(symbol)
        sql += " ORDER BY ts_ms ASC, id ASC LIMIT ?"
        args.append(limit)
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def trade_quotes(self) -> List[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT DISTINCT quote FROM trades WHERE base=?", (self.base_asset,))]

    def min_trade_ts(self, quote: str) -> Optional[int]:
        with self._lock:
            r = self._conn.execute("SELECT MIN(ts_ms) FROM trades WHERE quote=? AND base=?", (quote, self.base_asset)).fetchone()
            return r[0]

    # ---- sync state ---------------------------------------------------
    def get_state(self, exchange: str, scope: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM sync_state WHERE exchange=? AND scope=?", (exchange, scope)
            ).fetchone()
            return dict(r) if r else None

    def set_state(self, exchange: str, scope: str, from_ms: Optional[int], until_ms: Optional[int],
                  error: Optional[str]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO sync_state (exchange, scope, from_ms, until_ms, last_run_ms, last_error)"
                " VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(exchange, scope) DO UPDATE SET from_ms=excluded.from_ms,"
                " until_ms=excluded.until_ms, last_run_ms=excluded.last_run_ms,"
                " last_error=excluded.last_error",
                (exchange, scope, from_ms, until_ms, int(time.time() * 1000), error),
            )
            self._conn.commit()

    def all_states(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM sync_state ORDER BY exchange, scope")]

    # ---- fx -----------------------------------------------------------
    def upsert_fx(self, currency: str, rates: Iterable[Tuple[str, float]]) -> None:
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO fx_rates (currency, day, usd_rate) VALUES (?,?,?)",
                [(currency, d, r) for d, r in rates],
            )
            self._conn.commit()

    def fx_max_day(self, currency: str) -> Optional[str]:
        with self._lock:
            r = self._conn.execute("SELECT MAX(day) FROM fx_rates WHERE currency=?", (currency,)).fetchone()
            return r[0]

    def all_fx(self) -> Dict[str, List[Tuple[str, float]]]:
        out: Dict[str, List[Tuple[str, float]]] = {}
        with self._lock:
            for r in self._conn.execute("SELECT currency, day, usd_rate FROM fx_rates ORDER BY day"):
                out.setdefault(r[0], []).append((r[1], r[2]))
        return out

    # ---- candles ------------------------------------------------------
    def upsert_candles(self, gran: int, rows: Iterable[Tuple[int, float, float, float, float, float]]) -> None:
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO candles (gran, ts, o, h, l, c, v) VALUES (?,?,?,?,?,?,?)",
                [(gran,) + tuple(r) for r in rows],
            )
            self._conn.commit()

    def get_candles(self, gran: int, from_ts: int, to_ts: int) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT ts, o, h, l, c, v FROM candles WHERE gran=? AND ts>=? AND ts<=? ORDER BY ts",
                (gran, from_ts, to_ts),
            )
            return [dict(r) for r in cur]

    def get_cover(self, gran: int) -> Optional[Tuple[int, int]]:
        with self._lock:
            r = self._conn.execute("SELECT from_ts, to_ts FROM candle_cover WHERE gran=?", (gran,)).fetchone()
            return (r[0], r[1]) if r else None

    def set_cover(self, gran: int, from_ts: int, to_ts: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO candle_cover (gran, from_ts, to_ts) VALUES (?,?,?)",
                (gran, from_ts, to_ts),
            )
            self._conn.commit()

    # ---- documents ----------------------------------------------------
    def add_document(self, stored_name: str, original_name: str, media_type: str,
                     size_bytes: int, sha256: str, trade_ids: Iterable[int]) -> int:
        now = int(time.time() * 1000)
        ids = sorted({int(x) for x in trade_ids})
        if not ids:
            raise ValueError("at least one trade must be linked")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO documents (stored_name, original_name, media_type, size_bytes, sha256, added_at_ms) "
                "VALUES (?,?,?,?,?,?)",
                (stored_name, original_name, media_type, size_bytes, sha256, now),
            )
            doc_id = int(cur.lastrowid)
            valid = {r[0] for r in self._conn.execute(
                "SELECT id FROM trades WHERE id IN (%s)" % ",".join("?" for _ in ids), ids
            )}
            if valid != set(ids):
                self._conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
                self._conn.commit()
                raise ValueError("unknown trade id")
            self._conn.executemany(
                "INSERT INTO document_trades (document_id, trade_id) VALUES (?,?)",
                [(doc_id, trade_id) for trade_id in ids],
            )
            self._conn.commit()
            return doc_id

    def list_documents(self, trade_id: Optional[int] = None) -> List[Dict[str, Any]]:
        sql = ("SELECT d.*, GROUP_CONCAT(dt.trade_id) AS trade_ids "
               "FROM documents d JOIN document_trades dt ON dt.document_id=d.id")
        args: List[Any] = []
        if trade_id is not None:
            sql += " WHERE d.id IN (SELECT document_id FROM document_trades WHERE trade_id=?)"
            args.append(trade_id)
        sql += " GROUP BY d.id ORDER BY d.added_at_ms DESC"
        with self._lock:
            rows = [dict(r) for r in self._conn.execute(sql, args).fetchall()]
        for row in rows:
            row["trade_ids"] = [int(x) for x in row["trade_ids"].split(",") if x]
        return rows

    def get_document_by_sha256(self, sha256: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM documents WHERE sha256=? ORDER BY id LIMIT 1", (sha256,)).fetchone()
            return dict(row) if row else None

    def get_document(self, document_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
            return dict(row) if row else None

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            r = self._conn.execute("SELECT COUNT(*), MIN(ts_ms), MAX(ts_ms) FROM trades WHERE base=?", (self.base_asset,)).fetchone()
        return {"trade_count": r[0], "first_trade_ms": r[1], "last_trade_ms": r[2]}
