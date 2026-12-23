// POST {plan, period} with the member's Supabase session -> {url} of a Grow payment page.
// Monthly plans use the Grow "premium recurring" page code (Grow charges every month by itself);
// yearly plans use a regular page code (one charge, access for a year).
// Secrets (Supabase > Edge Functions > Secrets): GROW_USER_ID, GROW_PAGE_CODE_RECURRING,
// GROW_PAGE_CODE_REGULAR, GROW_API_KEY (if Grow gave one), GROW_SANDBOX ("1" while testing),
// GROW_WEBHOOK_SECRET, GROW_RECURRING_PAYMENTS (default 12), APP_URL.
import { createClient } from "jsr:@supabase/supabase-js@2";
import { discounted, isPeriod, isPlan, normPhone, PLAN_HE, plainText, pricesFrom, validFullName } from "../_shared/billing.ts";

const CORS = {
  "Access-Control-Allow-Origin": Deno.env.get("APP_ORIGIN") ?? "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { ...CORS, "Content-Type": "application/json" } });

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return json({ error: "method" }, 405);

  const supa = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_ANON_KEY")!, {
    global: { headers: { Authorization: req.headers.get("Authorization") ?? "" } },
  });
  const { data: { user } } = await supa.auth.getUser();
  if (!user) return json({ error: "login_required" }, 401);

  let body: { plan?: unknown; period?: unknown; fullName?: unknown; phone?: unknown; coupon?: unknown };
  try { body = await req.json(); } catch { return json({ error: "bad_json" }, 400); }
  if (!isPlan(body.plan) || !isPeriod(body.period)) return json({ error: "bad_plan" }, 400);

  const meta = (user.user_metadata ?? {}) as Record<string, string>;
  const fullName = plainText(String(body.fullName ?? meta.full_name ?? ""));
  const phone = normPhone(String(body.phone ?? meta.phone ?? ""));
  if (!validFullName(fullName)) return json({ error: "full_name" }, 400);     // Grow: at least two names
  if (!phone) return json({ error: "phone" }, 400);                            // Grow: Israeli mobile

  const sandbox = Deno.env.get("GROW_SANDBOX") === "1";
  const base = sandbox ? "https://sandbox.meshulam.co.il" : "https://secure.meshulam.co.il";
  const monthly = body.period === "monthly";
  const pageCode = Deno.env.get(monthly ? "GROW_PAGE_CODE_RECURRING" : "GROW_PAGE_CODE_REGULAR");
  if (!pageCode || !Deno.env.get("GROW_USER_ID")) return json({ error: "payments_not_configured" }, 503);

  // the price of today, less a coupon; what was asked for is written down, and the payment is checked against it
  const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);
  const set = await db.from("admin_settings").select("value").eq("key", "prices").maybeSingle();
  if (set.error) return json({ error: "db" }, 503);
  let sum = pricesFrom(set.data?.value)[body.plan][body.period];
  let coupon: string | null = null;
  if (body.coupon) {
    const code = String(body.coupon).trim().toUpperCase();
    const { data: c } = await db.from("coupons").select("*").eq("code", code).maybeSingle();
    const { data: used } = await db.from("coupon_uses").select("code").eq("code", code).eq("user_id", user.id).maybeSingle();
    const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Jerusalem" });
    if (!c || used || !c.active || c.kind !== "percent" || c.used >= c.max_uses || (c.until && c.until < today) || (c.plan && c.plan !== body.plan)) return json({ error: "coupon" }, 400);
    sum = discounted(sum, c.value);
    coupon = code;
  }
  const opened = await db.from("checkouts").insert({ user_id: user.id, plan: body.plan, period: body.period, sum, coupon }).select("id").single();
  if (opened.error) return json({ error: "db" }, 503);

  const app = Deno.env.get("APP_URL") ?? "";
  const notify = `${Deno.env.get("SUPABASE_URL")}/functions/v1/grow-webhook?k=${Deno.env.get("GROW_WEBHOOK_SECRET")}`;
  const f = new FormData();
  f.set("pageCode", pageCode);
  f.set("userId", Deno.env.get("GROW_USER_ID")!);
  const apiKey = Deno.env.get("GROW_API_KEY");
  if (apiKey) f.set("apiKey", apiKey);
  f.set("sum", String(sum));
  f.set("description", plainText(`Lords Alerts מנוי ${PLAN_HE[body.plan]} ${monthly ? "חודשי" : "שנתי"}`));
  if (monthly) f.set("paymentNum", Deno.env.get("GROW_RECURRING_PAYMENTS") ?? "12");
  f.set("successUrl", `${app}?paid=1`);
  f.set("cancelUrl", `${app}?paid=0`);
  f.set("notifyUrl", notify);
  f.set("pageField[fullName]", fullName);
  f.set("pageField[phone]", phone);
  if (user.email) f.set("pageField[email]", user.email);
  f.set("cField1", user.id);
  f.set("cField2", body.plan);
  f.set("cField3", body.period);
  f.set("cField4", opened.data.id);

  const r = await fetch(`${base}/api/light/server/1.0/createPaymentProcess`, { method: "POST", body: f });
  const out = await r.json().catch(() => null);
  if (!out || String(out.status) !== "1" || !out.data?.url) {
    console.error("grow createPaymentProcess failed", r.status, JSON.stringify(out));
    return json({ error: "grow", message: out?.err?.message ?? "" }, 502);
  }
  return json({ url: out.data.url });
});
