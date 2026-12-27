// POST {action: status | connect_ibkr | connect_snap | sync | disconnect} with the member's session.
// Broker connections of the trading journal. Until BROKERS_OPEN=1 only the owner may connect.
// Secrets (all optional): BROKERS_OPEN, SNAPTRADE_CLIENT_ID and SNAPTRADE_CONSUMER_KEY (more brokers),
// BROKER_KEY (own encryption key; without it the key is derived from the service role key).
import { createClient } from "jsr:@supabase/supabase-js@2";
import { type Db, handle, type Link } from "./handler.ts";
import { BrokerError, type Exec } from "./lib.ts";

const E = (k: string) => Deno.env.get(k) ?? "";
const CORS = { "Access-Control-Allow-Origin": E("APP_ORIGIN") || "https://avisitbon67-bit.github.io", "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type", "Access-Control-Allow-Methods": "POST, OPTIONS", "Vary": "Origin" };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { ...CORS, "Content-Type": "application/json", "Cache-Control": "no-store" } });

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return json({ error: "method" }, 405);
  const me = createClient(E("SUPABASE_URL"), E("SUPABASE_ANON_KEY"), { global: { headers: { Authorization: req.headers.get("Authorization") ?? "" } } });
  const { data: { user } } = await me.auth.getUser();
  if (!user) return json({ error: "login_required" }, 401);
  if (E("BROKERS_OPEN") !== "1" && user.app_metadata?.role !== "owner") return json({ error: "closed" }, 403);
  // getUser() above already checked the token's signature; aal2 = the code was given. Only for accounts that turned it on.
  let aal = ""; try { aal = JSON.parse(atob((req.headers.get("Authorization") ?? "").split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).aal ?? ""; } catch { /* no aal */ }
  if (user.factors?.some((f) => f.status === "verified") && aal !== "aal2") return json({ error: "second_step" }, 403);
  let body: Record<string, unknown>;
  try { body = await req.json(); } catch { return json({ error: "bad_json" }, 400); }

  const sv = createClient(E("SUPABASE_URL"), E("SUPABASE_SERVICE_ROLE_KEY"), { auth: { persistSession: false } });
  const ok = <T>(r: { data: T; error: unknown }) => { if (r.error) throw new Error("db"); return r.data; };
  const db: Db = {
    links: async (u) => (ok(await sv.from("broker_links").select("broker,secret,synced_at,tried_at,error").eq("user_id", u)) ?? []) as Link[],
    saveLink: async (u, broker, v) => {
      if (v.secret) ok(await sv.from("broker_links").upsert({ user_id: u, broker, ...v }));
      else ok(await sv.from("broker_links").update(v).eq("user_id", u).eq("broker", broker));
    },
    drop: async (u, broker) => { ok(await sv.from("broker_links").delete().eq("user_id", u).eq("broker", broker)); },
    execs: async (u, broker) => {
      const out: Exec[] = [];
      for (let i = 0; ; i += 1000) {
        const d = (ok(await sv.from("broker_execs").select("data").eq("user_id", u).eq("broker", broker).order("t").order("exec_id").range(i, i + 999)) ?? []) as { data: Exec }[];
        out.push(...d.map((x) => x.data)); if (d.length < 1000) return out;
      }
    },
    saveExecs: async (u, broker, e, replace) => {
      // seq keeps the broker's order for rows with the same time
      if (replace) ok(await sv.from("broker_execs").delete().eq("user_id", u).eq("broker", broker));
      for (let i = 0; i < e.length; i += 500) ok(await sv.from("broker_execs").upsert(e.slice(i, i + 500).map((x, j) => ({ user_id: u, broker, exec_id: x.id, t: x.t + "#" + String(i + j).padStart(6, "0"), data: x }))));
    },
  };
  try {
    return json(await handle(db, user.id, body, { master: E("BROKER_KEY") || E("SUPABASE_SERVICE_ROLE_KEY"), snapId: E("SNAPTRADE_CLIENT_ID"), snapKey: E("SNAPTRADE_CONSUMER_KEY") }));
  } catch (e) {
    if (e instanceof BrokerError) return json({ error: e.code, info: e.info }, 400);
    console.error("brokers: internal error"); return json({ error: "server" }, 500);     // no details: they could hold a token
  }
});
