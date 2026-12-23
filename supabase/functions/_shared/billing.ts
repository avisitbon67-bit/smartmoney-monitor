// Pure billing logic shared by the edge functions (no I/O, unit-tested with node).

export type Plan = "news" | "insiders" | "pro";
export type Period = "monthly" | "yearly";

// ILS. Yearly = 10 months' price (2 months free).
export const PRICES: Record<Plan, Record<Period, number>> = {
  news: { monthly: 99, yearly: 990 },
  insiders: { monthly: 199, yearly: 1990 },
  pro: { monthly: 399, yearly: 3990 },
};
export const PLAN_HE: Record<Plan, string> = { news: "חדשות", insiders: "בעלי עניין", pro: "פרו" };

export function isPlan(x: unknown): x is Plan {
  return x === "news" || x === "insiders" || x === "pro";
}
export function isPeriod(x: unknown): x is Period {
  return x === "monthly" || x === "yearly";
}

/** The owner's prices from his panel; a missing or senseless one keeps ours. */
export function pricesFrom(raw: unknown): Record<Plan, Record<Period, number>> {
  const out = JSON.parse(JSON.stringify(PRICES)) as typeof PRICES;
  const good = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v) && v >= 10 && v <= 20000;
  for (const plan of Object.keys(PRICES) as Plan[]) {
    const p = (raw && typeof raw === "object" ? (raw as Record<string, unknown>)[plan] : null) as { m?: unknown; y?: unknown } | null;
    if (good(p?.m)) out[plan].monthly = p!.m as number;
    if (good(p?.y)) out[plan].yearly = p!.y as number;
  }
  return out;
}

/** Price after a discount coupon, in whole agorot. */
export function discounted(sum: number, percent: number): number {
  return percent >= 1 && percent <= 90 ? Math.round(sum * (100 - percent)) / 100 : sum;
}

/** A subscription that was given for free (its marker is no Grow recurring charge). */
export const isGift = (id: unknown): boolean => id === "tester" || id === "gift";

/** Which plan/period a paid sum corresponds to (null = unknown amount: never grant access). */
export function planFromSum(sum: number): { plan: Plan; period: Period } | null {
  for (const plan of Object.keys(PRICES) as Plan[]) {
    for (const period of ["monthly", "yearly"] as Period[]) {
      if (Math.abs(PRICES[plan][period] - sum) < 0.01) return { plan, period };
    }
  }
  return null;
}

/** New end of the paid period: from the later of now / current end, one month or one year on. */
export function extendEnd(currentEnd: string | null, period: Period, now: Date = new Date()): string {
  const cur = currentEnd ? new Date(currentEnd) : null;
  const base = cur && cur > now ? new Date(cur) : new Date(now);
  if (period === "monthly") base.setUTCMonth(base.getUTCMonth() + 1);
  else base.setUTCFullYear(base.getUTCFullYear() + 1);
  return base.toISOString();
}

/** Grow posts form fields such as data[customFields][cField1]; rebuild them as nested objects. */
export function nestForm(entries: Iterable<[string, string]>): Record<string, unknown> {
  const root: Record<string, unknown> = {};
  for (const [key, value] of entries) {
    const parts = key.replace(/\]/g, "").split("[");
    let node: Record<string, unknown> = root;
    parts.forEach((p, i) => {
      if (i === parts.length - 1) node[p] = value;
      else {
        if (typeof node[p] !== "object" || node[p] === null) node[p] = {};
        node = node[p] as Record<string, unknown>;
      }
    });
  }
  return root;
}

/** First value found for any of ``names`` anywhere in a nested object (case-insensitive keys). */
export function deepFind(obj: unknown, names: string[]): string | null {
  const want = names.map((n) => n.toLowerCase());
  const stack: unknown[] = [obj];
  while (stack.length) {
    const cur = stack.shift();
    if (!cur || typeof cur !== "object") continue;
    for (const [k, v] of Object.entries(cur as Record<string, unknown>)) {
      if (want.includes(k.toLowerCase()) && v !== null && v !== undefined && typeof v !== "object" && String(v) !== "") {
        return String(v);
      }
    }
    for (const v of Object.values(cur as Record<string, unknown>)) if (v && typeof v === "object") stack.push(v);
  }
  return null;
}

/** Flat key/value pairs of the callback's data (what approveTransaction expects back). */
export function flatData(obj: Record<string, unknown>): Record<string, string> {
  const data = (obj["data"] && typeof obj["data"] === "object" ? obj["data"] : obj) as Record<string, unknown>;
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(data)) if (v !== null && typeof v !== "object") out[k] = String(v);
  return out;
}

export function validFullName(s: string): boolean {
  return s.trim().split(/\s+/).filter((w) => w.length >= 2).length >= 2;
}
export function normPhone(s: string): string | null {
  const d = s.replace(/[^0-9]/g, "").replace(/^972/, "0");
  return /^05\d{8}$/.test(d) ? d : null;
}

/** Grow forbids special characters in parameters: keep letters (incl. Hebrew), digits and spaces. */
export function plainText(s: string): string {
  return s.replace(/[^\p{L}\p{N} ]/gu, " ").replace(/\s+/g, " ").trim();
}

/** Constant-time string comparison for the webhook secret. */
export function safeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}
