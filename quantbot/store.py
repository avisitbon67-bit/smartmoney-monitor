"""SQLite journal: bot state, orders, equity history and the smart-money data tables.
Everything the bot knows about the outside world is persisted here with the date it became
public, which is what keeps the insider / 13F / options signals free of look-ahead."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS equity (ts TEXT, venue TEXT, equity REAL, cash REAL);
CREATE TABLE IF NOT EXISTS orders (
  ts TEXT, venue TEXT, symbol TEXT, side TEXT, qty REAL, type TEXT, reduce_only INT,
  client_id TEXT, tag TEXT, ok INT, status TEXT, order_id TEXT, filled_qty REAL,
  avg_price REAL, fee REAL, message TEXT);
CREATE TABLE IF NOT EXISTS signals (
  asof TEXT, sleeve TEXT, symbol TEXT, score REAL, target_w REAL,
  PRIMARY KEY (asof, sleeve, symbol));
CREATE TABLE IF NOT EXISTS insider_txn (
  accession TEXT, idx INT, symbol TEXT, issuer_cik TEXT, owner_cik TEXT, owner_name TEXT,
  is_officer INT, is_director INT, is_ten_pct INT, officer_title TEXT, txn_date TEXT,
  filing_date TEXT, code TEXT, acq_disp TEXT, shares REAL, price REAL, value REAL,
  owned_after REAL, is_10b5_1 INT, PRIMARY KEY (accession, idx));
CREATE INDEX IF NOT EXISTS ix_ins_sym ON insider_txn(symbol, filing_date);
CREATE TABLE IF NOT EXISTS inst_holding (
  filer_cik TEXT, filer_name TEXT, period TEXT, filing_date TEXT, cusip TEXT, issuer TEXT,
  shares REAL, value REAL, PRIMARY KEY (filer_cik, period, cusip));
CREATE TABLE IF NOT EXISTS cusip_map (cusip TEXT PRIMARY KEY, symbol TEXT);
CREATE TABLE IF NOT EXISTS opt_daily (
  asof TEXT, symbol TEXT, net_signed_premium REAL, flagged_premium REAL, call_volume REAL,
  put_volume REAL, n_flagged INT, score REAL, PRIMARY KEY (asof, symbol));
CREATE TABLE IF NOT EXISTS overlay_daily (
  asof TEXT, symbol TEXT, combined REAL, insider REAL, options REAL, institution REAL,
  PRIMARY KEY (asof, symbol));
"""

INSIDER_COLS = ["accession", "idx", "symbol", "issuer_cik", "owner_cik", "owner_name", "is_officer",
                "is_director", "is_ten_pct", "officer_title", "txn_date", "filing_date", "code",
                "acq_disp", "shares", "price", "value", "owned_after", "is_10b5_1"]
INST_COLS = ["filer_cik", "filer_name", "period", "filing_date", "cusip", "issuer", "shares", "value"]
OPT_COLS = ["asof", "symbol", "net_signed_premium", "flagged_premium", "call_volume", "put_volume",
            "n_flagged", "score"]


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # ---- key/value state
    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return json.loads(row["v"]) if row else default

    def kv_set(self, key: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (key, json.dumps(value)))
        self.db.commit()

    # ---- journal
    def log_equity(self, ts: str, venue: str, equity: float, cash: float) -> None:
        self.db.execute("INSERT INTO equity VALUES (?,?,?,?)", (ts, venue, equity, cash))
        self.db.commit()

    def log_order(self, ts: str, o, res) -> None:
        self.db.execute(
            "INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, o.venue, o.symbol, o.side.value, o.qty, o.order_type, int(o.reduce_only), o.client_id,
             o.tag, int(res.ok), res.status, res.order_id, res.filled_qty, res.avg_price, res.fee, res.message))
        self.db.commit()

    def log_signals(self, asof: str, sleeve: str, scores: dict[str, float], targets: dict[str, float]) -> None:
        rows = [(asof, sleeve, s, sc, targets.get(s, 0.0)) for s, sc in scores.items()]
        self.db.executemany("INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?)", rows)
        self.db.commit()

    # ---- smart-money tables
    def _upsert(self, table: str, cols: list[str], rows: Iterable[dict]) -> int:
        data = [tuple(r.get(c) for c in cols) for r in rows]
        if data:
            q = f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"
            self.db.executemany(q, data)
            self.db.commit()
        return len(data)

    def upsert_insider(self, rows: Iterable[dict]) -> int:
        return self._upsert("insider_txn", INSIDER_COLS, rows)

    def insider_rows(self, symbols: list[str], filed_from: str, filed_to: str) -> list[dict]:
        if not symbols:
            return []
        q = (f"SELECT * FROM insider_txn WHERE symbol IN ({','.join('?' * len(symbols))}) "
             "AND filing_date>=? AND filing_date<=? ORDER BY filing_date")
        return [dict(r) for r in self.db.execute(q, (*symbols, filed_from, filed_to))]

    def insider_seen(self, accession: str) -> bool:
        return self.db.execute("SELECT 1 FROM insider_txn WHERE accession=? LIMIT 1", (accession,)).fetchone() is not None

    def upsert_13f(self, rows: Iterable[dict]) -> int:
        return self._upsert("inst_holding", INST_COLS, rows)

    def inst_rows(self, filing_to: str, ciks: list[str] | None = None) -> list[dict]:
        q, args = "SELECT * FROM inst_holding WHERE filing_date<=?", [filing_to]
        if ciks:
            q += f" AND filer_cik IN ({','.join('?' * len(ciks))})"
            args += ciks
        return [dict(r) for r in self.db.execute(q, args)]

    def set_cusip_map(self, mapping: dict[str, str]) -> None:
        self.db.executemany("INSERT OR REPLACE INTO cusip_map VALUES (?,?)", list(mapping.items()))
        self.db.commit()

    def cusip_map(self) -> dict[str, str]:
        return {r["cusip"]: r["symbol"] for r in self.db.execute("SELECT * FROM cusip_map")}

    def upsert_options_daily(self, rows: Iterable[dict]) -> int:
        return self._upsert("opt_daily", OPT_COLS, rows)

    def options_history(self, symbol: str, before: str, n: int) -> list[dict]:
        q = "SELECT * FROM opt_daily WHERE symbol=? AND asof<? ORDER BY asof DESC LIMIT ?"
        return [dict(r) for r in self.db.execute(q, (symbol, before, n))]

    def options_score(self, symbol: str, asof: str) -> float | None:
        r = self.db.execute("SELECT score FROM opt_daily WHERE symbol=? AND asof=?", (symbol, asof)).fetchone()
        return float(r["score"]) if r else None

    def log_overlay(self, asof: str, scores: dict) -> None:
        rows = [(asof, s, o.combined, o.insider, o.options, o.institution) for s, o in scores.items()]
        self.db.executemany("INSERT OR REPLACE INTO overlay_daily VALUES (?,?,?,?,?,?)", rows)
        self.db.commit()
