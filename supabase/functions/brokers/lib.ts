// Broker adapters for the trading journal. Read-only: nothing here can place an order.
// An execution: {id, sym, s: 1 buy | -1 sell, q, p, fee, t, tz: "ny"|"utc"|"date", mult, oc: "O"|"C"|"", ccy}
export type Exec = { id: string; sym: string; s: 1 | -1; q: number; p: number; fee: number; t: string; tz: string; mult: number; oc: string; ccy: string };
export type Fetch = (url: string, init?: RequestInit) => Promise<Response>;
export class BrokerError extends Error { constructor(public code: string, public info = "") { super(code); } }
const enc = new TextEncoder(), dec = new TextDecoder();
const b64 = (u: Uint8Array) => { let s = ""; for (const x of u) s += String.fromCharCode(x); return btoa(s); };
const unb64 = (s: string) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));

// ---------- encryption: AES-GCM, key derived from a server-only secret, bound to the member ----------
async function key(master: string) {
  const k = await crypto.subtle.importKey("raw", enc.encode(master), "HKDF", false, ["deriveKey"]);
  return crypto.subtle.deriveKey({ name: "HKDF", hash: "SHA-256", salt: enc.encode("lord-journal"), info: enc.encode("broker-secret-v1") },
    k, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
}
export async function seal(master: string, uid: string, obj: unknown) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const ct = await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: enc.encode(uid) }, await key(master), enc.encode(JSON.stringify(obj)));
  return b64(iv) + "." + b64(new Uint8Array(ct));
}
export async function open(master: string, uid: string, s: string) {
  try {
    const [iv, ct] = s.split(".").map(unb64);
    return JSON.parse(dec.decode(await crypto.subtle.decrypt({ name: "AES-GCM", iv, additionalData: enc.encode(uid) }, await key(master), ct)));
  } catch { throw new BrokerError("reconnect"); }
}

// ---------- Interactive Brokers: Flex Web Service v3 ----------
const FLEX = "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService";
const RETRY = new Set(["1001", "1004", "1005", "1006", "1007", "1008", "1009", "1018", "1019", "1021"]);
const FLEX_ERR: Record<string, string> = { "1011": "ib_inactive", "1012": "ib_expired", "1013": "ib_ip", "1014": "ib_query", "1015": "ib_token", "1010": "ib_query" };
const tag = (x: string, n: string) => new RegExp(`<${n}>\\s*([^<]*?)\\s*</${n}>`).exec(x)?.[1] ?? "";
export async function flexReport(token: string, query: string, f: Fetch = fetch, wait = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))) {
  const get = async (path: string, q: string) => {
    let r: Response;
    try { r = await f(`${FLEX}/${path}?t=${token}&q=${q}&v=3`, { headers: { "User-Agent": "LordJournal/1.0" }, signal: AbortSignal.timeout(30000) }); }
    catch { throw new BrokerError("broker_down"); }        // never pass the error on: its text can hold the address with the token
    if (!r.ok) { await r.body?.cancel(); throw new BrokerError("broker_down"); }
    return await r.text();
  };
  const step = async (path: string, q: string, ok: (x: string) => boolean) => {
    for (let i = 0; i < 9; i++) {
      const x = await get(path, q);
      if (ok(x)) return x;
      const c = tag(x, "ErrorCode");
      if (!RETRY.has(c)) throw new BrokerError(FLEX_ERR[c] ?? "ib_other", c);
      await wait(c === "1018" ? 11000 : 5000);
    }
    throw new BrokerError("ib_slow");
  };
  const ref = tag(await step("SendRequest", query, (x) => tag(x, "Status") === "Success" && /^\d+$/.test(tag(x, "ReferenceCode"))), "ReferenceCode");
  await wait(2500);
  return await step("GetStatement", ref, (x) => x.includes("<FlexQueryResponse"));
}
const ENT: Record<string, string> = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'" };
const attrs = (s: string) => { const o: Record<string, string> = {}; for (const m of s.matchAll(/([\w:]+)="([^"]*)"/g)) o[m[1]] = m[2].replace(/&(amp|lt|gt|quot|apos);/g, (_, k) => ENT[k]); return o; };
const n = (s?: string) => { const v = Number((s ?? "").replace(/,/g, "")); return s && isFinite(v) ? v : NaN; };
export function parseFlex(xml: string): { execs: Exec[]; skipped: number } {
  let rows = [...xml.matchAll(/<(Trade|TradeConfirm)\s([^>]*?)\/?>/g)].map((m) => attrs(m[2]));
  if (!rows.length) {
    if (!/<(Trades|TradeConfirms)\b/.test(xml)) throw new BrokerError("ib_no_trades_section");
    return { execs: [], skipped: 0 };
  }
  if (rows.some((r) => r.levelOfDetail === "EXECUTION")) rows = rows.filter((r) => r.levelOfDetail === "EXECUTION");
  else if (rows.some((r) => r.levelOfDetail)) {           // orders are whole and usable; summaries and closed lots would count trades twice
    rows = rows.filter((r) => r.levelOfDetail === "ORDER");
    if (!rows.length) throw new BrokerError("ib_fields", "Executions");
  }
  const need: [string, string[]][] = [["Symbol", ["symbol"]], ["Date/Time", ["dateTime"]], ["Quantity", ["quantity"]], ["TradePrice", ["tradePrice", "price"]]];
  const miss = need.filter(([, k]) => !rows.some((r) => k.some((x) => r[x]))).map(([x]) => x);
  if (miss.length) throw new BrokerError("ib_fields", miss.join(", "));
  const seen: Record<string, number> = {}, execs: Exec[] = []; let skipped = 0;
  for (const r of rows) {
    const cat = r.assetCategory ?? "STK", q = n(r.quantity), p = n(r.tradePrice ?? r.price), bs = (r.buySell ?? "").toUpperCase(), d = /^(\d{4})-?(\d{2})-?(\d{2})(?:[;,\sT]+(\d{2}):?(\d{2}))?/.exec(r.dateTime ?? "");
    if (cat === "CASH" || bs.includes("CA.") || !r.symbol || !(Math.abs(q) > 0) || !(p >= 0) || !d) { skipped++; continue; }   // currency conversions and cancelled trades
    const s = bs.startsWith("SELL") || (!bs && q < 0) ? -1 : 1, oc = r.openCloseIndicator ?? "";
    const base = r.ibExecID || r.execID || r.tradeID || r.transactionID || [r.accountId, r.symbol, r.dateTime, q, p].join("|");
    seen[base] = (seen[base] ?? 0) + 1;
    execs.push({ id: base + (seen[base] > 1 ? "#" + seen[base] : ""), sym: r.symbol.trim().toUpperCase(), s, q: Math.abs(q), p, fee: Math.abs(n(r.ibCommission ?? r.commission)) || 0,
      t: `${d[1]}-${d[2]}-${d[3]}T${d[4] ?? "00"}:${d[5] ?? "00"}`, tz: d[4] ? "ny" : "date", mult: n(r.multiplier) > 0 ? n(r.multiplier) : 1, oc: oc === "O" || oc === "C" ? oc : "", ccy: r.currency ?? "" });
  }
  return { execs, skipped };
}

// ---------- SnapTrade: one connection portal for many brokers, always opened as read-only ----------
const SNAP = "https://api.snaptrade.com";
const canon = (v: unknown): unknown => Array.isArray(v) ? v.map(canon) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => a < b ? -1 : 1).map(([k, x]) => [k, canon(x)])) : v;
export async function snapSign(consumerKey: string, path: string, query: string, body: unknown) {
  const k = await crypto.subtle.importKey("raw", enc.encode(encodeURI(consumerKey)), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return b64(new Uint8Array(await crypto.subtle.sign("HMAC", k, enc.encode(JSON.stringify(canon({ content: body ?? null, path, query }))))));
}
export class Snap {
  constructor(private id: string, private ck: string, private f: Fetch = fetch, private now = () => Math.floor(Date.now() / 1000)) {}
  async call(method: string, path: string, q: Record<string, string> = {}, body?: unknown) {
    const query = new URLSearchParams({ clientId: this.id, timestamp: String(this.now()), ...q }).toString();
    let r: Response;
    try {
      r = await this.f(`${SNAP}${path}?${query}`, { method, headers: { Signature: await snapSign(this.ck, path, query, body), ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined, signal: AbortSignal.timeout(30000) });
    } catch { throw new BrokerError("broker_down"); }
    if (!r.ok) { await r.body?.cancel(); throw new BrokerError(r.status === 429 ? "busy" : r.status === 401 || r.status === 403 ? "snap_auth" : "broker_down", String(r.status)); }
    return await r.json();
  }
  register = async (userId: string) => (await this.call("POST", "/snapTrade/registerUser", {}, { userId })).userSecret as string;
  login = async (userId: string, userSecret: string) => {
    const u = String((await this.call("POST", "/snapTrade/login", { userId, userSecret }, { connectionType: "read", connectionPortalVersion: "v4" })).redirectURI ?? "");
    if (!u.startsWith("https://")) throw new BrokerError("broker_down"); return u;
  };
  remove = (userId: string) => this.call("DELETE", "/snapTrade/deleteUser", { userId });
  async execs(userId: string, userSecret: string) {
    const acc = await this.call("GET", "/accounts", { userId, userSecret }) as Record<string, any>[], all: Exec[] = []; let skipped = 0;
    for (const a of acc) {
      const rows: Record<string, any>[] = [];
      for (let off = 0; off < 20000; off += 1000) {
        const r = await this.call("GET", `/accounts/${a.id}/activities`, { userId, userSecret, type: "BUY,SELL", limit: "1000", offset: String(off) });
        const d = (Array.isArray(r) ? r : r.data ?? []) as Record<string, any>[]; rows.push(...d); if (d.length < 1000) break;
      }
      const x = snapExecs(rows.reverse(), a.id); all.push(...x.execs); skipped += x.skipped;       // the answer is newest first
    }
    return { execs: all, skipped, accounts: acc.map((a) => String(a.institution_name ?? a.name ?? "")).filter(Boolean) };
  }
}
export function snapExecs(rows: Record<string, any>[], acc: string) {
  const execs: Exec[] = []; let skipped = 0;
  for (const r of rows) {
    const o = r.option_symbol, sym = o?.ticker ?? r.symbol?.symbol ?? r.symbol?.raw_symbol, q = Math.abs(Number(r.units)), p = Number(r.price), d = /^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}))?/.exec(r.trade_date ?? "");
    const ot = String(r.option_type ?? "").toUpperCase(), s = r.type === "SELL" ? -1 : r.type === "BUY" ? 1 : 0;
    if (!s || !sym || !(q > 0) || !(p >= 0) || !d) { skipped++; continue; }
    const timed = d[2] && d[2] !== "00:00";
    execs.push({ id: acc.slice(0, 8) + ":" + r.id, sym: String(sym).replace(/\s+/g, " ").toUpperCase(), s: s as 1 | -1, q, p, fee: Math.abs(Number(r.fee)) || 0, t: `${d[1]}T${d[2] ?? "00:00"}`, tz: timed ? "utc" : "date",
      mult: o ? (o.is_mini_option ? 10 : 100) : 1, oc: ot.includes("OPEN") ? "O" : ot.includes("CLOSE") ? "C" : "", ccy: r.currency?.code ?? "" });
  }
  return { execs, skipped };
}
