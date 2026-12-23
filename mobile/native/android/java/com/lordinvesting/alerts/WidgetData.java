package com.lordinvesting.alerts;

import android.content.Context;
import android.content.SharedPreferences;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Iterator;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONObject;

/** What the widgets show: free/widget.json from the bot, and the holdings the page saved on this phone. */
final class WidgetData {
    static final class Index { String name; double v, pc; boolean hasPc; float[] spark; }
    static final class Portfolio { double value, day, dayPct, pl, plPct; int priced; boolean amount, ils; double fx; }

    final JSONObject d, pf, extra;
    String error = "";

    WidgetData(String data, String portfolio, String prices) { d = obj(data); pf = obj(portfolio); extra = obj(prices); }

    static SharedPreferences prefs(Context c) { return c.getSharedPreferences("lord_widget", Context.MODE_PRIVATE); }
    static WidgetData load(Context c) { SharedPreferences p = prefs(c); WidgetData w = new WidgetData(p.getString("data", ""), p.getString("pf", ""), p.getString("extra", "")); w.error = p.getString("err", ""); return w; }
    static void savePortfolio(Context c, String json) { prefs(c).edit().putString("pf", json).commit(); }

    private static JSONObject obj(String s) { try { return new JSONObject(s); } catch (Exception e) { return new JSONObject(); } }

    boolean empty() { return !d.has("idx"); }
    long updated() { return d.optLong("at", 0); }

    /** While Wall Street is closed the futures stand in for the two indices, as on the app's home screen. */
    Index index(int i, boolean open) {
        String[][] s = {{"^GSPC", "ES=F", "S&P 500"}, {"^NDX", "NQ=F", "נאסד\"ק 100"}, {"ILS=X", "ILS=X", "דולר / שקל"}};
        JSONObject all = d.optJSONObject("idx"); if (all == null) return null;
        JSONObject o = open ? null : all.optJSONObject(s[i][1]);
        if (o == null) o = all.optJSONObject(s[i][0]);
        if (o == null || o.isNull("v")) return null;
        Index x = new Index(); x.name = s[i][2]; x.v = o.optDouble("v"); x.hasPc = !o.isNull("pc"); x.pc = o.optDouble("pc", 0);
        JSONArray sp = o.optJSONArray("sp");
        if (sp == null || sp.length() < 2) sp = all.optJSONObject(s[i][0]) == null ? null : all.optJSONObject(s[i][0]).optJSONArray("sp");
        if (sp != null && sp.length() > 1) { x.spark = new float[sp.length()]; for (int k = 0; k < x.spark.length; k++) x.spark[k] = (float) sp.optDouble(k, 0); }
        return x;
    }

    JSONObject event(long now) {
        JSONArray a = d.optJSONArray("econ");
        for (int i = 0; a != null && i < a.length(); i++) { JSONObject e = a.optJSONObject(i); if (e != null && e.optLong("t") > now) return e; }
        return null;
    }

    JSONObject head(int i) { JSONArray a = d.optJSONArray("heads"); return a == null ? null : a.optJSONObject(i); }

    private JSONArray price(String s) { JSONObject px = d.optJSONObject("px"); JSONArray a = px == null ? null : px.optJSONArray(s); return a != null ? a : extra.optJSONArray(s); }

    /** The same sums as pfStats() in the page. Null when nothing is held or no price is known yet. */
    Portfolio portfolio() {
        JSONObject h = pf.optJSONObject("h"); if (h == null) return null;
        Portfolio p = new Portfolio(); double cost = 0;
        for (Iterator<String> it = h.keys(); it.hasNext(); ) {
            String s = it.next(); JSONArray a = h.optJSONArray(s), q = price(s); if (a == null || q == null || q.isNull(0)) continue;
            double v = a.optDouble(0) * q.optDouble(0); if (Double.isNaN(v)) continue;
            p.value += v; cost += a.optDouble(0) * a.optDouble(1); p.priced++;
            if (!q.isNull(1)) p.day += v - v / (1 + q.optDouble(1));
        }
        if (p.priced == 0) return null;
        p.pl = p.value - cost; p.plPct = cost > 0 ? p.pl / cost : 0; double before = p.value - p.day; p.dayPct = before > 0 ? p.day / before : 0;
        JSONObject idx = d.optJSONObject("idx"), fx = idx == null ? null : idx.optJSONObject("ILS=X");
        p.fx = fx == null ? 0 : fx.optDouble("v", 0); p.amount = pf.optBoolean("amount"); p.ils = "ils".equals(pf.optString("cur")) && p.fx > 0;
        return p;
    }

    static String number(double v) { return String.format(Locale.US, Math.abs(v) < 10 ? "%,.4f" : "%,.2f", v); }
    static String pct(double r, int digits) {
        String n = String.format(Locale.US, "%." + digits + "f%%", Math.abs(r) * 100);
        return sign(r, digits) > 0 ? "▲ " + n : sign(r, digits) < 0 ? "▼ " + n : n;
    }
    static int sign(double r, int digits) { double lim = 0.005 / Math.pow(10, digits); return r >= lim ? 1 : r <= -lim ? -1 : 0; }
    static String money(Portfolio p, double usd) { return (p.ils ? "₪" : "$") + String.format(Locale.US, "%,.0f", Math.abs(p.ils ? usd * p.fx : usd)); }

    /** Downloads the small file, and the wide price list only when a held stock is not in it. Not on the main thread.
     *  The market data is saved first: a failure in the second file must not leave the widget empty. */
    static synchronized boolean fetch(Context c) {
        SharedPreferences p = prefs(c); JSONObject o;
        try {
            String s = get(c, "free/widget.json"); o = new JSONObject(s); if (!o.has("idx")) throw new java.io.IOException("קובץ ריק");
            p.edit().putString("data", s).putLong("got", System.currentTimeMillis()).remove("err").commit();
        } catch (Exception ex) { p.edit().putString("err", reason(c, ex)).commit(); return false; }
        try {
            JSONObject h = obj(p.getString("pf", "")).optJSONObject("h"), px = o.optJSONObject("px"), old = obj(p.getString("extra", "")), out = new JSONObject();
            if (h == null) return true;
            boolean missing = false, known = true;
            for (Iterator<String> it = h.keys(); it.hasNext(); ) { String k = it.next(); if (!px(px, k)) { missing = true; if (!old.has(k)) known = false; } }
            if (missing && (!known || System.currentTimeMillis() - p.getLong("extra_at", 0) > 3 * 3600000L)) {   // these prices change once a day
                JSONObject all = new JSONObject(get(c, "free/wpx.json"));
                for (Iterator<String> it = h.keys(); it.hasNext(); ) { String k = it.next(); if (!px(px, k)) out.put(k, all.has(k) ? all.get(k) : new JSONArray()); }
                p.edit().putString("extra", out.toString()).putLong("extra_at", System.currentTimeMillis()).commit();
            }
        } catch (Exception ex) { android.util.Log.w("LordWidget", "wide prices", ex); }
        return true;
    }

    /** A few words for the widget itself, so that an empty one says why. */
    private static String reason(Context c, Exception ex) {
        android.util.Log.w("LordWidget", "fetch", ex);
        String m = ex.getMessage(); if (m != null && m.startsWith("HTTP ")) return "שגיאת שרת " + m.substring(5);
        android.os.PowerManager w = (android.os.PowerManager) c.getSystemService(Context.POWER_SERVICE);
        if (w != null && w.isPowerSaveMode()) return "חיסכון בסוללה חוסם";
        return ex instanceof java.io.IOException ? "אין חיבור" : "שגיאה בנתונים";
    }

    /** While the app is open Android always gives it the network, also in battery saver: a good moment to fill the widgets. */
    static void fetchInApp(Context c, long olderThan) {
        Context a = c.getApplicationContext();
        if (!WidgetRender.any(a) || System.currentTimeMillis() - prefs(a).getLong("got", 0) < olderThan) return;
        new Thread(() -> { fetch(a); WidgetRender.updateAll(a); }).start();
    }
    private static boolean px(JSONObject px, String k) { return px != null && px.has(k); }

    private static String get(Context c, String path) throws Exception {
        String url = c.getString(R.string.lord_data_url), key = c.getString(R.string.lord_data_key);
        HttpURLConnection h = (HttpURLConnection) new URL(url + "/storage/v1/object/data/" + path + "?t=" + System.currentTimeMillis() / 60000).openConnection();
        try {
            h.setConnectTimeout(8000); h.setReadTimeout(12000); h.setRequestProperty("apikey", key); h.setRequestProperty("Authorization", "Bearer " + key);
            if (h.getResponseCode() != 200) throw new java.io.IOException("HTTP " + h.getResponseCode());
            ByteArrayOutputStream o = new ByteArrayOutputStream(); byte[] b = new byte[16384]; int n;
            try (InputStream in = h.getInputStream()) { while ((n = in.read(b)) > 0) { o.write(b, 0, n); if (o.size() > 8 << 20) throw new java.io.IOException("too big"); } }
            return o.toString("UTF-8");
        } finally { h.disconnect(); }
    }
}
