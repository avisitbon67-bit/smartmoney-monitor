// deno test --allow-net=none tests/brokers.test.ts : the broker adapters, with invented reports and no network
import { type Db, handle, type Link } from "../supabase/functions/brokers/handler.ts";
import { BrokerError, type Exec, flexReport, open, parseFlex, seal, snapExecs, snapSign } from "../supabase/functions/brokers/lib.ts";
const eq = (a: unknown, b: unknown, m = "") => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(`${m} ${JSON.stringify(a)} != ${JSON.stringify(b)}`); };
const code = async (f: () => unknown) => { try { await f(); } catch (e) { if (e instanceof BrokerError) return e.code; throw e; } return "none"; };
const T = "123456789012345678901234";
const tr = (o: Record<string, string>) => `<Trade ${Object.entries({ accountId: "U1", currency: "USD", assetCategory: "STK", multiplier: "1", levelOfDetail: "EXECUTION", ...o }).map(([k, v]) => `${k}="${v}"`).join(" ")} />`;
const rep = (x: string) => `<FlexQueryResponse queryName="j" type="AF"><FlexStatements count="1"><FlexStatement accountId="U1"><Trades>${x}</Trades></FlexStatement></FlexStatements></FlexQueryResponse>`;
const REPORT = rep([
  tr({ symbol: "AMD", dateTime: "20260105;093120", quantity: "100", tradePrice: "100", ibCommission: "-1", buySell: "BUY", openCloseIndicator: "O", ibExecID: "a1" }),
  tr({ symbol: "AMD", dateTime: "20260105;093120", quantity: "100", tradePrice: "100", buySell: "BUY", levelOfDetail: "ORDER" }),
  tr({ symbol: "AMD", dateTime: "20260105;103120", quantity: "-100", tradePrice: "102", ibCommission: "-1.5", buySell: "SELL", openCloseIndicator: "C", ibExecID: "a2" }),
  tr({ symbol: "USD.ILS", assetCategory: "CASH", dateTime: "20260105;103120", quantity: "500", tradePrice: "3.1", buySell: "BUY", ibExecID: "a3" }),
  tr({ symbol: "AAPL  260220C00200000", assetCategory: "OPT", multiplier: "100", dateTime: "20260106;100000", quantity: "-2", tradePrice: "3", ibCommission: "-1", buySell: "SELL", openCloseIndicator: "O", ibExecID: "a4" }),
].join(""));
const OKR = "<FlexStatementResponse timestamp='x'><Status>Success</Status><ReferenceCode>777</ReferenceCode><Url>https://evil.example/</Url></FlexStatementResponse>";
const FAIL = (c: string) => `<FlexStatementResponse><Status>${c === "1019" ? "Warn" : "Fail"}</Status><ErrorCode>${c}</ErrorCode><ErrorMessage>m</ErrorMessage></FlexStatementResponse>`;
const flex = (seq: string[], log: string[] = []) => (u: string) => { log.push(u); return Promise.resolve(new Response(seq.shift()!)); };
const nowait = () => Promise.resolve();

Deno.test("flex: waits for the report, only talks to IBKR", async () => {
  const log: string[] = [], x = await flexReport(T, "123", flex([FAIL("1018"), OKR, FAIL("1019"), REPORT], log), nowait);
  eq(x, REPORT); eq(log.map((u) => new URL(u).hostname), Array(4).fill("ndcdyn.interactivebrokers.com")); eq(new URL(log[3]).searchParams.get("q"), "777");
  eq(await code(() => flexReport(T, "1", flex([FAIL("1012")]), nowait)), "ib_expired"); eq(await code(() => flexReport(T, "1", flex(Array(20).fill(FAIL("1019"))), nowait)), "ib_slow");
  eq(await code(() => flexReport(T, "1", () => Promise.reject(new Error("url with token " + T)), nowait)), "broker_down");
});
Deno.test("flex: executions only, no currency conversions", () => {
  const r = parseFlex(REPORT); eq(r.execs.map((e) => [e.sym, e.s, e.q, e.p, e.fee, e.t, e.mult, e.oc]), [["AMD", 1, 100, 100, 1, "2026-01-05T09:31", 1, "O"], ["AMD", -1, 100, 102, 1.5, "2026-01-05T10:31", 1, "C"], ["AAPL  260220C00200000", -1, 2, 3, 1, "2026-01-06T10:00", 100, "O"]]); eq(r.skipped, 1);
  eq(parseFlex(rep("")).execs, []);
  try { parseFlex("<FlexQueryResponse></FlexQueryResponse>"); throw 0; } catch (e) { eq((e as BrokerError).code, "ib_no_trades_section"); }
  try { parseFlex(rep('<Trade symbol="A" quantity="1" />')); throw 0; } catch (e) { eq([(e as BrokerError).code, (e as BrokerError).info], ["ib_fields", "Date/Time, TradePrice"]); }
});
Deno.test("the token is encrypted and bound to the member", async () => {
  const s = await seal("m", "u1", { token: T }); if (s.includes(T) || atob(s.split(".")[1]).includes(T)) throw new Error("plain"); eq(await open("m", "u1", s), { token: T });
  eq(await code(() => open("m", "u2", s)), "reconnect"); eq(await code(() => open("other", "u1", s)), "reconnect");
});
Deno.test("snaptrade: signature and rows", async () => {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode("ck"), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]), want = new Uint8Array(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode('{"content":{"a":1,"b":2},"path":"/x","query":"q=1"}')));
  eq(await snapSign("ck", "/x", "q=1", { b: 2, a: 1 }), btoa(String.fromCharCode(...want)));
  const r = snapExecs([{ id: "1", type: "BUY", units: 5, price: 10, fee: 0, trade_date: "2026-01-05T14:31:00Z", symbol: { symbol: "TSLA" }, currency: { code: "USD" } }, { id: "2", type: "SELL", units: -5, price: 11, trade_date: "2026-01-06T00:00:00Z", symbol: { symbol: "TSLA" } }, { id: "3", type: "DIVIDEND" }], "acc");
  eq(r.execs.map((e) => [e.s, e.q, e.t, e.tz]), [[1, 5, "2026-01-05T14:31", "utc"], [-1, 5, "2026-01-06T00:00", "date"]]); eq(r.skipped, 1);
});
Deno.test("connect, sync, limits and disconnect", async () => {
  const L: Record<string, Link> = {}, X: Record<string, Exec> = {}; let clock = Date.parse("2026-12-23T10:00:00Z");
  const db: Db = { links: () => Promise.resolve(Object.values(L).map((x) => ({ ...x }))), saveLink: (_, b, v) => { L[b] = { ...(L[b] ?? { broker: b, synced_at: null, tried_at: null, error: null }), ...v } as Link; return Promise.resolve(); }, drop: (_, b) => { delete L[b]; for (const k in X) delete X[k]; return Promise.resolve(); }, execs: () => Promise.resolve(Object.values(X)), saveExecs: (_, _b, e) => { e.forEach((x) => X[x.id] = x); return Promise.resolve(); } };
  const env = (seq: string[]) => ({ master: "m", fetch: flex(seq) as never, wait: nowait, now: () => clock });
  eq(await code(() => handle(db, "u", { action: "connect_ibkr", token: T, query: "1234" }, env([FAIL("1015")]))), "ib_token"); eq(Object.keys(L), []);
  eq(await code(() => handle(db, "u", { action: "connect_ibkr", token: "1&q=2", query: "1234" }, env([]))), "bad_token");
  const c = await handle(db, "u", { action: "connect_ibkr", token: T, query: "1234" }, env([OKR, REPORT])) as { execs: Exec[] }; eq(c.execs.length, 3); if (JSON.stringify([c, L]).includes(T)) throw new Error("token leaked");
  eq(JSON.stringify(await handle(db, "u", { action: "status" }, env([]))).includes("secret"), false);
  eq((await handle(db, "u", { action: "sync", broker: "ibkr" }, env([])) as { recent: boolean }).recent, true); clock += 120000;
  eq((await handle(db, "u", { action: "sync", broker: "ibkr" }, env([OKR, REPORT])) as { execs: Exec[] }).execs.length, 3); clock += 120000;
  eq(await code(() => handle(db, "u", { action: "sync", broker: "ibkr" }, env([FAIL("1012")]))), "ib_expired"); eq(L.ibkr.error, "ib_expired");
  eq(await code(() => handle(db, "u", { action: "connect_snap" }, env([]))), "not_ready"); await handle(db, "u", { action: "disconnect", broker: "ibkr" }, env([])); eq(Object.keys(L), []);
});
