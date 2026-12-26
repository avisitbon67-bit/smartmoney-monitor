"""Reads the bot's own database (a copy) and shows insider trades that belong to another company. Changes nothing."""
import sqlite3, glob
db = sqlite3.connect(glob.glob("state/*.sqlite")[0]); q = lambda s, *a: db.execute(s, a).fetchall()
W = "FROM insider_txn t JOIN companies c USING(symbol) WHERE CAST(t.issuer_cik AS INT)<>CAST(c.cik AS INT) AND t.issuer_cik<>''"
print("IDX rows", q("SELECT COUNT(*) FROM insider_txn"), "other issuer", q("SELECT COUNT(*) " + W))
print("IDX buys and sells, 90 days, by symbol", q("SELECT symbol, code, COUNT(*), ROUND(SUM(value)/1e6,1) " + W + " AND code IN ('P','S') AND filing_date>=date('now','-90 day') GROUP BY 1,2 ORDER BY 4 DESC"))
print("IDX all buys and sells 90d", q("SELECT code, COUNT(*), ROUND(SUM(value)/1e6,1) FROM insider_txn t JOIN companies c USING(symbol) WHERE code IN ('P','S') AND filing_date>=date('now','-90 day') GROUP BY 1"))
for s in ("BX", "BRK-B", "GILD", "KKR"):
    for r in q("SELECT symbol, issuer_cik, (SELECT cik FROM companies WHERE symbol=t.symbol), owner_name, code, price, ROUND(value/1e6,1), txn_date FROM insider_txn t WHERE symbol=? AND code IN ('P','S') AND value>500000 AND filing_date>=date('now','-35 day') ORDER BY value DESC LIMIT 4", s): print("IDX", r)
funds = q("SELECT COUNT(DISTINCT filer_cik) FROM inst_holding WHERE period='2026-09-30'"); print("IDX funds with Q3", funds)

import sys; sys.path.insert(0, ".")
from quantbot.monitor.collectors import fix_issuers
from quantbot.monitor.db import MonitorStore
st = MonitorStore(glob.glob("state/*.sqlite")[0])          # the runner's copy, thrown away
print("IDX moved in the copy", fix_issuers(st), "left", q("SELECT COUNT(*) " + W))
print("IDX where the Berkshire trades went", q("SELECT symbol, COUNT(*), ROUND(SUM(value)/1e6,1) FROM insider_txn WHERE owner_name LIKE 'BERKSHIRE HATHAWAY%' AND code='P' AND filing_date>=date('now','-90 day') GROUP BY 1"))
