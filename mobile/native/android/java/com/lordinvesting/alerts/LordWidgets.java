package com.lordinvesting.alerts;

import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;

/** The three widgets in the phone's list. The first grows from a strip to the full view as it is resized. */
public final class LordWidgets {
    static class Base extends AppWidgetProvider {
        @Override public void onUpdate(Context c, AppWidgetManager m, int[] ids) { WidgetRender.updateAll(c); RefreshJob.schedule(c); RefreshJob.now(c); }
        @Override public void onAppWidgetOptionsChanged(Context c, AppWidgetManager m, int id, Bundle o) { WidgetRender.updateAll(c); }
        @Override public void onDisabled(Context c) { if (!WidgetRender.any(c)) RefreshJob.stop(c); }

        @Override public void onReceive(Context c, Intent i) {
            super.onReceive(c, i);
            if (WidgetRender.REDRAW.equals(i.getAction())) { WidgetRender.updateAll(c); RefreshJob.now(c); }
            if (WidgetRender.REFRESH.equals(i.getAction())) {
                BroadcastReceiver.PendingResult r = goAsync(); Context a = c.getApplicationContext();
                Thread t = new Thread(() -> { try { boolean ok = WidgetData.fetch(a); WidgetRender.updateAll(a); if (!ok) RefreshJob.now(a); } finally { r.finish(); } }); t.start();
            }
        }
    }
    public static class Market extends Base {}
    public static class Portfolio extends Base {}
    public static class Event extends Base {}
    private LordWidgets() {}
}
