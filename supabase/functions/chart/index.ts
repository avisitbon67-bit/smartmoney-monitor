// GET ?s=AAPL&r=1d|5d|1mo|6mo|1y|5y -> the stock page chart: {s, r, t:[unix seconds], c:[closes], pc, p, h52, l52, ts}.
// Prices come from Yahoo's public chart feed (about 15 minutes delayed). Public price data only, no member data,
// so the anon key is enough. Answers are cached by the browser for a short while (a minute for the day chart).
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "GET, OPTIONS",
};
// range -> [Yahoo interval, seconds the answer may be cached]
const RANGES: Record<string, [string, number]> = {
  "1d": ["5m", 60], "5d": ["30m", 300], "1mo": ["1d", 1800], "6mo": ["1d", 3600], "1y": ["1d", 3600], "5y": ["1wk", 21600],
};
const json = (body: unknown, status = 200, maxAge = 0) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { ...CORS, "Content-Type": "application/json", "Cache-Control": maxAge ? `public, max-age=${maxAge}` : "no-store" },
  });

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "GET") return json({ error: "method" }, 405);
  const u = new URL(req.url);
  const s = (u.searchParams.get("s") ?? "").toUpperCase().replace(/\./g, "-");
  const r = u.searchParams.get("r") ?? "1d";
  if (!/^[A-Z0-9^=\-]{1,12}$/.test(s) || !RANGES[r]) return json({ error: "bad_request" }, 400);
  const [interval, maxAge] = RANGES[r];
  const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(s)}?range=${r}&interval=${interval}&includePrePost=false`;
  let js;
  try {
    const yr = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0 (LordsAlerts chart)", "Accept": "application/json" } });
    if (!yr.ok) return json({ error: "source", status: yr.status }, 502);
    js = await yr.json();
  } catch {
    return json({ error: "source" }, 502);
  }
  const res = js?.chart?.result?.[0];
  if (!res) return json({ error: "not_found" }, 404);
  const m = res.meta ?? {}, ts: number[] = res.timestamp ?? [], cl: (number | null)[] = res.indicators?.quote?.[0]?.close ?? [];
  // o, h, l, v (thousands): the candle chart in the community; same length as c
  const q = res.indicators?.quote?.[0] ?? {}, r2 = (v: number) => Math.round(v * 100) / 100;
  const t: number[] = [], c: number[] = [], o: number[] = [], h: number[] = [], l: number[] = [], vol: number[] = [];
  ts.forEach((x, i) => {
    const v = cl[i];
    if (v == null || !isFinite(v)) return;
    const op = q.open?.[i] ?? v;
    t.push(x); c.push(r2(v)); o.push(r2(op)); h.push(r2(Math.max(q.high?.[i] ?? v, op, v))); l.push(r2(Math.min(q.low?.[i] ?? v, op, v)));
    vol.push(Math.round((q.volume?.[i] ?? 0) / 1000));
  });
  return json({
    s, r, t, c, o, h, l, v: vol,
    pc: m.chartPreviousClose ?? m.previousClose ?? null,   // the day chart's baseline: yesterday's close
    p: m.regularMarketPrice ?? (c.length ? c[c.length - 1] : null),
    h52: m.fiftyTwoWeekHigh ?? null, l52: m.fiftyTwoWeekLow ?? null,
    ts: m.regularMarketTime ?? null, tz: m.exchangeTimezoneName ?? "America/New_York",
  }, 200, maxAge);
});
