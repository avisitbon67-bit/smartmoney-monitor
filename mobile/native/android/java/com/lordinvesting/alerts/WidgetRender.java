package com.lordinvesting.alerts;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.os.Build;
import android.os.Bundle;
import android.util.SizeF;
import android.view.View;
import android.widget.RemoteViews;
import java.util.LinkedHashMap;
import java.util.Map;
import org.json.JSONObject;

/** Draws the widgets from the saved data. */
final class WidgetRender {
    static final String EXTRA_TAB = "lord_tab", REFRESH = "com.lordinvesting.alerts.WIDGET_REFRESH", REDRAW = "com.lordinvesting.alerts.WIDGET_REDRAW";
    /** Heights in dp from which the market widget shows more. */
    static final int NEWS_LINE = 156, LARGE = 292, ONE_NEWS = 352, TWO_NEWS = 384, LONG_NEWS = 432;

    static void updateAll(Context c) {
        AppWidgetManager m = AppWidgetManager.getInstance(c);
        for (Class<?> k : new Class<?>[] {LordWidgets.Market.class, LordWidgets.Portfolio.class, LordWidgets.Event.class})
            for (int id : m.getAppWidgetIds(new ComponentName(c, k))) update(c, m, id, k);
        redrawAtNextChange(c);
    }

    static boolean any(Context c) {
        AppWidgetManager m = AppWidgetManager.getInstance(c);
        for (Class<?> k : new Class<?>[] {LordWidgets.Market.class, LordWidgets.Portfolio.class, LordWidgets.Event.class})
            if (m.getAppWidgetIds(new ComponentName(c, k)).length > 0) return true;
        return false;
    }

    private static void update(Context c, AppWidgetManager m, int id, Class<?> k) {
        WidgetData d = WidgetData.load(c); long now = System.currentTimeMillis(); RemoteViews v;
        if (k == LordWidgets.Portfolio.class) v = portfolio(c, d);
        else if (k == LordWidgets.Event.class) v = event(c, d, now);
        else if (Build.VERSION.SDK_INT >= 31) {
            Map<SizeF, RemoteViews> by = new LinkedHashMap<>();
            for (int h : new int[] {100, NEWS_LINE, LARGE, ONE_NEWS, TWO_NEWS, LONG_NEWS}) by.put(new SizeF(200, h), market(c, d, now, h));
            v = new RemoteViews(by);
        } else {
            Bundle o = m.getAppWidgetOptions(id); boolean land = c.getResources().getConfiguration().orientation == 2;
            v = market(c, d, now, o.getInt(land ? AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT : AppWidgetManager.OPTION_APPWIDGET_MAX_HEIGHT, 180));
        }
        m.updateAppWidget(id, v);
    }

    static RemoteViews market(Context c, WidgetData d, long now, int h) {
        boolean large = h >= LARGE; MarketClock k = MarketClock.of(now); boolean open = MarketClock.OPEN.equals(k.kind);
        RemoteViews v = new RemoteViews(c.getPackageName(), large ? R.layout.lord_widget_large : R.layout.lord_widget_medium);
        v.setTextViewText(R.id.w_state, k.title());
        v.setTextViewText(R.id.w_state_line, k.line(now));
        tint(c, v, R.id.w_dot, "setColorFilter", open ? R.color.w_up : MarketClock.CLOSED.equals(k.kind) ? R.color.w_sub : R.color.w_amber);
        v.setTextViewText(R.id.w_updated, updated(d, now));
        int[][] t = {{R.id.w_n0, R.id.w_v0, R.id.w_p0, R.id.w_s0}, {R.id.w_n1, R.id.w_v1, R.id.w_p1, R.id.w_s1}, {R.id.w_n2, R.id.w_v2, R.id.w_p2, R.id.w_s2}};
        String[] names = {"S&P 500", "נאסד\"ק 100", "דולר / שקל"};
        for (int i = 0; i < 3; i++) {
            WidgetData.Index x = d.index(i, open);
            v.setTextViewText(t[i][0], names[i]);
            v.setTextViewText(t[i][1], x == null ? "–" : WidgetData.number(x.v));
            v.setTextViewText(t[i][2], x == null || !x.hasPc ? "" : WidgetData.pct(x.pc, 2));
            int col = x == null ? R.color.w_sub : color(x.pc, 2);
            tint(c, v, t[i][2], "setTextColor", col);
            if (large) { if (x != null && x.spark != null) { v.setImageViewBitmap(t[i][3], spark(c, x.spark)); tint(c, v, t[i][3], "setColorFilter", col); v.setViewVisibility(t[i][3], View.VISIBLE); } else v.setViewVisibility(t[i][3], View.INVISIBLE); }
        }
        v.setOnClickPendingIntent(R.id.w_root, open(c, "overview", 1));
        if (large) {
            holdings(c, v, d); v.setOnClickPendingIntent(R.id.w_pf, open(c, "watch", 2));
            JSONObject e = d.event(now);
            v.setTextViewText(R.id.w_ev_name, e == null ? none(d) : e.optString("he"));
            v.setTextViewText(R.id.w_ev_time, e == null ? "" : MarketClock.when(e.optLong("t"), now, false));
            impact(v, e); v.setOnClickPendingIntent(R.id.w_ev, open(c, "econ", 3));
            v.setOnClickPendingIntent(R.id.w_refresh, PendingIntent.getBroadcast(c, 9, new Intent(REFRESH).setClass(c, LordWidgets.Market.class), PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        }
        int show = h >= TWO_NEWS ? 2 : h >= ONE_NEWS || (!large && h >= NEWS_LINE) ? 1 : 0, shown = 0;
        int[][] n = {{R.id.w_h0, R.id.w_t0, R.id.w_row0}, {R.id.w_h1, R.id.w_t1, R.id.w_row1}};
        for (int i = 0; i < (large ? 2 : 1); i++) {
            JSONObject x = i < show ? d.head(i) : null;
            v.setViewVisibility(n[i][2], x == null ? View.GONE : View.VISIBLE); if (x == null) continue;
            shown++; v.setTextViewText(n[i][0], x.optString("h")); v.setInt(n[i][0], "setMaxLines", h >= LONG_NEWS ? 2 : 1); v.setTextViewText(n[i][1], x.isNull("t") ? "" : MarketClock.hhmm(x.optLong("t")));
        }
        v.setViewVisibility(R.id.w_news, shown == 0 ? View.GONE : View.VISIBLE);
        if (large) v.setViewVisibility(R.id.w_line, shown == 2 ? View.VISIBLE : View.GONE);
        v.setOnClickPendingIntent(R.id.w_news, open(c, "news", 4));
        return v;
    }

    /** The blue strip: percentages, and amounts only when the member turned them on. */
    private static void holdings(Context c, RemoteViews v, WidgetData d) {
        WidgetData.Portfolio p = d.portfolio();
        v.setViewVisibility(R.id.w_pf_none, p == null ? View.VISIBLE : View.GONE);
        v.setViewVisibility(R.id.w_pf_side, p == null ? View.GONE : View.VISIBLE);
        v.setViewVisibility(R.id.w_pf_big, p == null ? View.GONE : View.VISIBLE);
        v.setTextViewText(R.id.w_pf_title, p == null || p.amount ? "התיק שלי" : "התיק שלי · יומי");
        if (p == null) return;
        v.setTextViewText(R.id.w_pf_big, p.amount ? WidgetData.money(p, p.value) : WidgetData.pct(p.dayPct, 2));
        v.setViewVisibility(R.id.w_pf_day_row, p.amount ? View.VISIBLE : View.GONE);
        v.setTextViewText(R.id.w_pf_day, WidgetData.pct(p.dayPct, 2));
        v.setTextViewText(R.id.w_pf_all, WidgetData.pct(p.plPct, 1));
    }

    static RemoteViews portfolio(Context c, WidgetData d) {
        RemoteViews v = new RemoteViews(c.getPackageName(), R.layout.lord_widget_portfolio); WidgetData.Portfolio p = d.portfolio();
        v.setViewVisibility(R.id.w_pf_none, p == null ? View.VISIBLE : View.GONE);
        v.setViewVisibility(R.id.w_pf_big, p == null ? View.GONE : View.VISIBLE);
        v.setViewVisibility(R.id.w_pf_side, p == null ? View.GONE : View.VISIBLE);
        if (p != null) {
            v.setTextViewText(R.id.w_pf_big, p.amount ? WidgetData.money(p, p.value) : WidgetData.pct(p.dayPct, 2));
            v.setTextViewText(R.id.w_pf_label, p.amount ? "שינוי יומי" : "רווח/הפסד כולל");
            v.setTextViewText(R.id.w_pf_all, p.amount ? WidgetData.pct(p.dayPct, 2) : WidgetData.pct(p.plPct, 1));
            v.setTextViewText(R.id.w_pf_title, p.amount ? "התיק שלי" : "התיק שלי · יומי");
        }
        v.setOnClickPendingIntent(R.id.w_root, open(c, "watch", 2));
        return v;
    }

    static RemoteViews event(Context c, WidgetData d, long now) {
        RemoteViews v = new RemoteViews(c.getPackageName(), R.layout.lord_widget_event); JSONObject e = d.event(now);
        v.setTextViewText(R.id.w_ev_day, e == null ? "" : MarketClock.day(e.optLong("t"), now));
        v.setTextViewText(R.id.w_ev_time, e == null ? "–" : MarketClock.hhmm(e.optLong("t")));
        v.setTextViewText(R.id.w_ev_name, e == null ? none(d) : e.optString("he"));
        impact(v, e); v.setOnClickPendingIntent(R.id.w_root, open(c, "econ", 3));
        return v;
    }

    private static void impact(RemoteViews v, JSONObject e) {
        boolean high = e != null && "high".equals(e.optString("imp"));
        v.setViewVisibility(R.id.w_ev_imp, e == null ? View.INVISIBLE : View.VISIBLE);
        v.setImageViewResource(R.id.w_ev_imp, high ? R.drawable.lord_imp_high : R.drawable.lord_imp_medium);
        v.setContentDescription(R.id.w_ev_imp, high ? "השפעה גבוהה" : "השפעה בינונית");
    }

    private static String none(WidgetData d) { return d.empty() ? "עוד אין נתונים" : "אין אירועים קרובים"; }

    private static String updated(WidgetData d, long now) {
        long at = d.updated(); if (at == 0) return d.error;
        if (d.error.length() > 0 && now - at > 3600000L) return d.error;
        return "עודכן " + (now - at > 86400000L ? "לפני יותר מיום" : MarketClock.hhmm(at));
    }

    /** From Android 12 the launcher resolves the color itself, so it follows dark mode without a redraw. */
    private static void tint(Context c, RemoteViews v, int id, String method, int res) {
        if (Build.VERSION.SDK_INT >= 31) v.setColor(id, method, res); else v.setInt(id, method, c.getColor(res));
    }

    private static int color(double r, int digits) { int s = WidgetData.sign(r, digits); return s > 0 ? R.color.w_up : s < 0 ? R.color.w_down : R.color.w_sub; }

    static Bitmap spark(Context c, float[] a) {
        float k = c.getResources().getDisplayMetrics().density; int w = Math.round(84 * k), h = Math.round(22 * k); float lo = a[0], hi = a[0], pad = 2 * k;
        for (float x : a) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
        Path p = new Path(); float r = hi - lo == 0 ? 1 : hi - lo;
        for (int i = 0; i < a.length; i++) { float x = pad + (w - 2 * pad) * i / (a.length - 1), y = h - pad - (a[i] - lo) / r * (h - 2 * pad); if (i == 0) p.moveTo(x, y); else p.lineTo(x, y); }
        Paint q = new Paint(Paint.ANTI_ALIAS_FLAG); q.setStyle(Paint.Style.STROKE); q.setStrokeWidth(1.8f * k); q.setStrokeJoin(Paint.Join.ROUND); q.setStrokeCap(Paint.Cap.ROUND); q.setColor(0xFFFFFFFF);
        Bitmap b = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888); new Canvas(b).drawPath(p, q); return b;
    }

    private static PendingIntent open(Context c, String tab, int code) {
        Intent i = new Intent(c, MainActivity.class).setAction("lord.open." + tab).putExtra(EXTRA_TAB, tab).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return PendingIntent.getActivity(c, code, i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    /** The status text and the next event must not wait for the next download: redraw when Wall Street opens or closes, or the event starts. */
    private static void redrawAtNextChange(Context c) {
        AlarmManager a = (AlarmManager) c.getSystemService(Context.ALARM_SERVICE);
        PendingIntent p = PendingIntent.getBroadcast(c, 8, new Intent(REDRAW).setClass(c, LordWidgets.Market.class), PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        if (a == null) return;
        if (!any(c)) { a.cancel(p); return; }
        long now = System.currentTimeMillis(), t = MarketClock.of(now).change; JSONObject e = WidgetData.load(c).event(now);
        if (e != null) t = Math.min(t, e.optLong("t"));
        a.setWindow(AlarmManager.RTC, t + 1000, 10 * 60000L, p);
    }
}
