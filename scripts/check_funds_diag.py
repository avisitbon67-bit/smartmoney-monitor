import collections, sqlite3, statistics as S
db = sqlite3.connect("trial/t.sqlite"); q = lambda s, *a: db.execute(s, a).fetchall()
P = ("2026-06-30", "2026-09-30")
by = collections.defaultdict(lambda: collections.defaultdict(dict))
for sym, cik, per, sh in q("SELECT m.symbol, filer_cik, period, SUM(shares) FROM inst_holding h JOIN cusip_map m USING(cusip) WHERE period IN (?,?) GROUP BY 1,2,3", *P):
    by[sym][cik][per] = sh
print("== symbols whose median holder did not stay near 1")
sus = []
for s, d in sorted(by.items()):
    r = [v[P[1]] / v[P[0]] for v in d.values() if v.get(P[0]) and v.get(P[1])]
    new, gone = sum(P[0] not in v for v in d.values()), sum(P[1] not in v for v in d.values())
    m = S.median(r) if r else 0
    near = sum(abs(x / m - 1) < .05 for x in r) if m else 0
    if not .85 < m < 1.18 or new > .3 * len(d) or gone > .3 * len(d):
        sus.append(s); print(s, "median", round(m, 3), "near", near, "both", len(r), "new", new, "gone", gone)
print("== symbols with several cusips, or suspicious")
multi = [r[0] for r in q("SELECT symbol FROM cusip_map GROUP BY 1 HAVING COUNT(*)>1")]
for s in sorted(set(sus)):
    for c in q("SELECT h.cusip, MIN(issuer), period, COUNT(*), SUM(shares), SUM(value) FROM inst_holding h JOIN cusip_map m USING(cusip) WHERE symbol=? AND period IN (?,?) GROUP BY 1,3 ORDER BY 4 DESC LIMIT 8", s, *P):
        print(s, c)
print("== second cusips with weight (over 5% of the symbol's value)")
for s in multi:
    rows = q("SELECT h.cusip, MIN(issuer), COUNT(*), SUM(value) FROM inst_holding h JOIN cusip_map m USING(cusip) WHERE symbol=? AND period=? GROUP BY 1 ORDER BY 4 DESC", s, P[1])
    t = sum(r[3] for r in rows) or 1
    if len(rows) > 1 and rows[1][3] > .05 * t: print(s, rows[:4])
print("== value per share by symbol against the median (units)")
