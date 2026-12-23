// Grow -> us: payment status (first payment via notifyUrl, and monthly renewals via the Grow dashboard
// webhook). Grow does not sign these calls, so: (1) the URL carries a long secret, (2) the paid sum
// must match what this payment page was opened for (or, on a renewal, what this member paid before), (3) every transaction is recorded once (Grow retries), and
// (4) the first payment is acknowledged with approveTransaction, as Grow requires.
// Deploy with --no-verify-jwt (Grow cannot send a Supabase token).
import { createClient } from "jsr:@supabase/supabase-js@2";
import { deepFind, extendEnd, flatData, isGift, isPeriod, isPlan, nestForm, planFromSum, safeEqual } from "../_shared/billing.ts";

const ok = (msg = "ok") => new Response(msg, { status: 200 });

Deno.serve(async (req) => {
  const url = new URL(req.url);
  const secret = Deno.env.get("GROW_WEBHOOK_SECRET") ?? "";
  if (!secret || !safeEqual(url.searchParams.get("k") ?? "", secret)) return new Response("forbidden", { status: 403 });
  if (req.method !== "POST") return new Response("method", { status: 405 });

  // Grow posts form fields (not JSON) for createPaymentProcess callbacks; dashboard webhooks may be JSON
  let payload: Record<string, unknown>;
  const ctype = req.headers.get("content-type") ?? "";
  try {
    if (ctype.includes("json")) payload = await req.json();
    else {
      const fd = await req.formData();
      payload = nestForm([...fd.entries()].map(([k, v]) => [k, String(v)] as [string, string]));
    }
  } catch {
    return new Response("bad body", { status: 400 });
  }

  const status = deepFind(payload, ["status", "statusCode"]);
  const txId = deepFind(payload, ["transactionId", "transactionCode", "asmachta"]);
  const sum = Number(deepFind(payload, ["sum", "paymentSum"]) ?? "NaN");
  const userId = deepFind(payload, ["cField1"]);
  const cPlan = deepFind(payload, ["cField2"]);
  const cPeriod = deepFind(payload, ["cField3"]);
  const cOpened = deepFind(payload, ["cField4"]);
  const ddId = deepFind(payload, ["directDebitId", "regular_payment_id"]);
  const email = (deepFind(payload, ["payerEmail", "email"]) ?? "").toLowerCase();

  const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);
  if (!txId) return ok("no transaction id");
  const { data: seen } = await db.from("payments").select("transaction_id").eq("transaction_id", txId).maybeSingle();
  if (seen) return ok("duplicate");

  // who paid: our own field on the first payment; the recurring id or e-mail on renewals
  let sub: Record<string, unknown> | null = null;
  if (userId) sub = (await db.from("subscriptions").select("*").eq("user_id", userId).maybeSingle()).data;
  if (!sub && ddId) sub = (await db.from("subscriptions").select("*").eq("direct_debit_id", ddId).maybeSingle()).data;
  if (!sub && email) sub = (await db.from("subscriptions").select("*").ilike("payer_email", email).limit(1).maybeSingle()).data;
  const owner = userId ?? (sub?.user_id as string | undefined) ?? null;

  // the plan this sum belongs to: the payment page it was opened with; a renewal: the last charge of the same sum; else our price list
  let priced = Number.isFinite(sum) ? planFromSum(sum) : null;
  let coupon: string | null = null;
  if (owner && Number.isFinite(sum)) {
    if (userId && /^[0-9a-f-]{36}$/i.test(cOpened ?? "")) {
      const { data: o } = await db.from("checkouts").select("*").eq("id", cOpened!).eq("user_id", owner).maybeSingle();
      if (o) {
        priced = Math.abs(Number(o.sum) - sum) < 0.01 ? { plan: o.plan, period: o.period } : null;
        coupon = o.coupon;
      }
    } else if (!userId) {
      const { data: b } = await db.from("payments").select("plan,period").eq("user_id", owner).eq("sum", sum)
        .in("kind", ["first", "renewal"]).order("created_at", { ascending: false }).limit(1).maybeSingle();
      if (b && isPlan(b.plan) && isPeriod(b.period)) priced = { plan: b.plan, period: b.period };
    }
  }
  const plan = isPlan(cPlan) ? cPlan : priced?.plan;
  const period = isPeriod(cPeriod) ? cPeriod : priced?.period;
  const paid = !(status === "0" || status === "-1");      // Grow sends status 1 on success; 0 = failure
  const valid = paid && owner && plan && period && priced && priced.plan === plan && priced.period === period;

  await db.from("payments").insert({
    transaction_id: txId, user_id: owner, plan, period, sum: Number.isFinite(sum) ? sum : null,
    kind: !valid ? "rejected" : userId ? "first" : "renewal", raw: payload,
  });
  if (!valid) {
    console.warn("grow payment not applied", { txId, sum, plan, period, owner, status });
    return ok("recorded");
  }

  const end = extendEnd((sub?.current_period_end as string | undefined) ?? null, period!);
  const { error } = await db.from("subscriptions").upsert({
    user_id: owner, plan, period, status: "active", current_period_end: end,
    direct_debit_id: ddId ?? (isGift(sub?.direct_debit_id) ? null : (sub?.direct_debit_id as string | undefined) ?? null),   // paid: no longer a gift
    payer_email: email || (sub?.payer_email as string | undefined) || null, updated_at: new Date().toISOString(),
  });
  if (error) {
    console.error("subscription upsert failed", error);
    return new Response("db error", { status: 500 });      // Grow will retry
  }

  if (coupon) await db.rpc("coupon_paid", { p_code: coupon, p_user: owner });

  // close the loop for createPaymentProcess callbacks (the charge stands even if this fails)
  if (userId) {
    const sandbox = Deno.env.get("GROW_SANDBOX") === "1";
    const base = sandbox ? "https://sandbox.meshulam.co.il" : "https://secure.meshulam.co.il";
    const f = new FormData();
    const pageCode = Deno.env.get(period === "monthly" ? "GROW_PAGE_CODE_RECURRING" : "GROW_PAGE_CODE_REGULAR") ?? "";
    f.set("pageCode", pageCode);
    for (const [k, v] of Object.entries(flatData(payload))) if (!f.has(k)) f.set(k, v);
    try {
      const r = await fetch(`${base}/api/light/server/1.0/approveTransaction`, { method: "POST", body: f });
      if (!r.ok) console.warn("approveTransaction HTTP", r.status);
    } catch (e) {
      console.warn("approveTransaction failed", e);
    }
  }
  return ok();
});
