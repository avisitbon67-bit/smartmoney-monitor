"""SQLite tables of the monitor (on top of the bot's Store, which already holds Form 4 / 13F / options)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Iterable

from ..store import Store

MONITOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (symbol TEXT PRIMARY KEY, sector TEXT, cik INT, title TEXT);
CREATE TABLE IF NOT EXISTS holders13 (
  accession TEXT PRIMARY KEY, symbol TEXT, form TEXT, filing_date TEXT, holder TEXT, pct REAL,
  shares REAL, url TEXT);
CREATE INDEX IF NOT EXISTS ix_h13 ON holders13(symbol, filing_date);
CREATE TABLE IF NOT EXISTS reports (
  accession TEXT PRIMARY KEY, symbol TEXT, form TEXT, kind TEXT, filing_date TEXT, report_date TEXT,
  items TEXT, url TEXT);
CREATE INDEX IF NOT EXISTS ix_rep ON reports(symbol, filing_date);
CREATE TABLE IF NOT EXISTS fundamentals (
  symbol TEXT, metric TEXT, period_end TEXT, period_start TEXT, value REAL, filed TEXT, form TEXT,
  derived INT, PRIMARY KEY (symbol, metric, period_end));
CREATE TABLE IF NOT EXISTS opt_flagged (asof TEXT, symbol TEXT, ts TEXT, price REAL, contracts TEXT,
  PRIMARY KEY (asof, symbol));
CREATE TABLE IF NOT EXISTS job_runs (job TEXT PRIMARY KEY, started TEXT, finished TEXT, ok INT,
  n INT, message TEXT);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class MonitorStore(Store):
    def __init__(self, path):
        super().__init__(path)
        self.db.executescript(MONITOR_SCHEMA)
        self.db.commit()

    def rows(self, q: str, args: Iterable = ()) -> list[dict]:
        return [dict(r) for r in self.db.execute(q, tuple(args))]

    def upsert(self, table: str, cols: list[str], rows: Iterable[dict]) -> int:
        return self._upsert(table, cols, rows)

    def set_companies(self, rows: list[dict]) -> None:
        self.db.execute("DELETE FROM companies")
        self.upsert("companies", ["symbol", "sector", "cik", "title"], rows)

    def companies(self) -> list[dict]:
        return self.rows("SELECT * FROM companies ORDER BY sector, rowid")

    def seen(self, table: str, accession: str) -> bool:
        return self.db.execute(f"SELECT 1 FROM {table} WHERE accession=? LIMIT 1", (accession,)).fetchone() is not None

    def put_flagged(self, asof: str, symbol: str, price: float, contracts: list[dict]) -> None:
        self.db.execute("INSERT OR REPLACE INTO opt_flagged VALUES (?,?,?,?,?)",
                        (asof, symbol, now_utc(), price, json.dumps(contracts)))
        self.db.commit()

    def job_start(self, job: str) -> None:
        self.db.execute("INSERT INTO job_runs (job, started, ok, n, message) VALUES (?,?,NULL,0,'running') "
                        "ON CONFLICT(job) DO UPDATE SET started=excluded.started, message='running'",
                        (job, now_utc()))
        self.db.commit()

    def job_end(self, job: str, ok: bool, n: int, message: str = "") -> None:
        self.db.execute("UPDATE job_runs SET finished=?, ok=?, n=?, message=? WHERE job=?",
                        (now_utc(), int(ok), n, message[:500], job))
        self.db.commit()

    def jobs(self) -> list[dict]:
        return self.rows("SELECT * FROM job_runs ORDER BY job")
