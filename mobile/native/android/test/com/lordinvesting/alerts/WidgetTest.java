package com.lordinvesting.alerts;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Rect;
import android.view.View;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.RemoteViews;
import android.widget.TextView;
import java.io.File;
import java.io.FileOutputStream;
import java.time.Instant;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.GraphicsMode;

/** The status clock, the portfolio sums, and a picture of every widget in every size (build/widget-pictures). */
@RunWith(RobolectricTestRunner.class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = 34)
public class WidgetTest {
    static long t(String iso) { return Instant.parse(iso).toEpochMilli(); }
    static final long NOW = t("2026-12-23T12:12:00Z");
    static final String PF = "{\"h\":{\"AAPL\":[10,200],\"ZZZ\":[5,100]},\"amount\":%s,\"cur\":\"usd\"}", EXTRA = "{\"ZZZ\":[110,-0.02]}";
    static final String DATA = "{\"v\":1,\"at\":" + (NOW - 120000) + ",\"idx\":{"
        + "\"^GSPC\":{\"v\":6894.1,\"pc\":0.0042,\"sp\":[1,3,2,4,5,4,6]},\"^NDX\":{\"v\":25402.7,\"pc\":0.0061,\"sp\":[1,3,2,4,5,4,6]},"
        + "\"ES=F\":{\"v\":6912.5,\"pc\":0.0031,\"sp\":[2,3,2,4,5,4,6]},\"NQ=F\":{\"v\":25480.25,\"pc\":0.0056,\"sp\":[1,1,2,4,5,4,6]},\"ILS=X\":{\"v\":3.214,\"pc\":-0.0018,\"sp\":[6,5,5,4,4,3,2]}},"
        + "\"px\":{\"AAPL\":[250,0.01]},\"econ\":[{\"t\":" + (NOW - 60000) + ",\"he\":\"עבר\",\"imp\":\"high\"},{\"t\":" + t("2026-12-23T13:30:00Z") + ",\"he\":\"תוצר (GDP) ומדד Core PCE\",\"imp\":\"high\"}],"
        + "\"heads\":[{\"h\":\"מדד PCE בארה\\\"ב וסגירה מוקדמת לפני חג המולד\",\"t\":" + t("2026-12-23T12:02:00Z") + "},{\"h\":\"המיזוג בין טסלה ל-SpaceX עוד לא הוכרע\",\"t\":" + t("2026-12-23T11:37:00Z") + "}]}";

    /** The very code the phone runs, against the live file. Skipped on a machine without the address. */
    @Test public void live() {
        Context c = RuntimeEnvironment.getApplication();
        org.junit.Assume.assumeTrue(c.getString(R.string.lord_data_url).length() > 0);
        WidgetData.savePortfolio(c, "{\"h\":{\"AAPL\":[1,100],\"GME\":[2,20],\"NOSUCH\":[1,1]}}");
        boolean ok = WidgetData.fetch(c); WidgetData d = WidgetData.load(c);
        System.out.println("LIVE ok=" + ok + " error=" + d.error + " updated=" + d.updated() + " held priced=" + (d.portfolio() == null ? 0 : d.portfolio().priced) + " extra=" + d.extra);
        assertTrue(d.error, ok); assertTrue(d.index(0, false) != null && d.index(2, false) != null && d.head(0) != null);
        assertTrue(d.portfolio() != null && d.portfolio().priced == 2);
    }

    @Test public void clock() {
        String[][] c = {   // moment, status, title, line
            {"2026-12-23T12:12:00Z", "pre", "טרום מסחר", "נפתח ב-16:30"},
            {"2026-12-23T14:30:00Z", "open", "המסחר פתוח", "נסגר ב-23:00"},
            {"2026-12-23T21:30:00Z", "post", "אחרי המסחר", "נפתח מחר ב-16:30"},
            {"2026-12-24T17:00:00Z", "open", "המסחר פתוח", "נסגר ב-20:00"},
            {"2026-12-25T15:00:00Z", "closed", "חג בבורסה", "נפתח ביום שני ב-16:30"},
            {"2026-12-27T08:00:00Z", "closed", "המסחר סגור", "נפתח מחר ב-16:30"},
            {"2027-03-15T13:00:00Z", "pre", "טרום מסחר", "נפתח ב-15:30"},   // US summer time only
        };
        for (String[] x : c) { long now = t(x[0]); MarketClock m = MarketClock.of(now); assertEquals(x[0], x[1], m.kind); assertEquals(x[2], m.title()); assertEquals(x[3], m.line(now)); assertTrue(m.change > now); }
    }

    @Test public void portfolio() {
        WidgetData.Portfolio p = new WidgetData(DATA, String.format(PF, "true"), EXTRA).portfolio();
        assertEquals(3050, p.value, 0.01); assertEquals(550, p.pl, 0.01); assertEquals(0.22, p.plPct, 1e-6);
        assertEquals(2500 - 2500 / 1.01 + 550 - 550 / 0.98, p.day, 0.01); assertEquals("$3,050", WidgetData.money(p, p.value));
        assertNull(new WidgetData(DATA, "{\"h\":{}}", "").portfolio()); assertNull(new WidgetData("", "", "").portfolio());
        assertEquals("▼ 0.18%", WidgetData.pct(-0.0018, 2)); assertEquals("0.00%", WidgetData.pct(0.00001, 2));
    }

    private void shot(String name, int w, int h, String pf, String data) throws Exception {
        for (String mode : new String[] {"notnight", "night"}) {
            RuntimeEnvironment.setQualifiers("+iw-ldrtl-" + mode + "-xxhdpi");
            Context c = RuntimeEnvironment.getApplication(); WidgetData d = new WidgetData(data, pf, EXTRA); float k = c.getResources().getDisplayMetrics().density;
            RemoteViews v = name.startsWith("portfolio") ? WidgetRender.portfolio(c, d) : name.startsWith("event") ? WidgetRender.event(c, d, NOW) : WidgetRender.market(c, d, NOW, h);
            FrameLayout f = new FrameLayout(c); View root = v.apply(c, f); f.addView(root, new FrameLayout.LayoutParams(-1, -1));
            int pw = Math.round(w * k), ph = Math.round(h * k);
            f.measure(View.MeasureSpec.makeMeasureSpec(pw, View.MeasureSpec.EXACTLY), View.MeasureSpec.makeMeasureSpec(ph, View.MeasureSpec.EXACTLY)); f.layout(0, 0, pw, ph);
            Bitmap b = Bitmap.createBitmap(pw, ph, Bitmap.Config.ARGB_8888); f.draw(new Canvas(b));
            File dir = new File("build/widget-pictures"); dir.mkdirs();
            try (FileOutputStream o = new FileOutputStream(new File(dir, name + "-" + mode + ".png"))) { b.compress(Bitmap.CompressFormat.PNG, 100, o); }
            inside(name, f, f, (int) (10 * k));
        }
    }

    /** No visible text or picture may leave the widget. */
    private void inside(String name, ViewGroup top, ViewGroup g, int pad) {
        for (int i = 0; i < g.getChildCount(); i++) {
            View x = g.getChildAt(i); if (x.getVisibility() != View.VISIBLE) continue;
            if (x instanceof ViewGroup) { inside(name, top, (ViewGroup) x, pad); continue; }
            Rect r = new Rect(0, 0, x.getWidth(), x.getHeight()); top.offsetDescendantRectToMyCoords(x, r);
            String s = name + " " + (x instanceof TextView ? ((TextView) x).getText() : x.getClass().getSimpleName()) + " " + r;
            assertTrue(s, r.left >= 0 && r.right <= top.getWidth() && r.bottom <= top.getHeight() - pad && r.top >= 0);
            if (x instanceof TextView && ((TextView) x).length() > 0) assertTrue("cut: " + s, ((TextView) x).getLayout() == null || ((TextView) x).getLayout().getLineTop(1) <= x.getHeight() + 2);
        }
    }

    @Test public void pictures() throws Exception {
        String off = String.format(PF, "false"), on = String.format(PF, "true");
        shot("market-long", 362, 470, off, DATA); shot("market-large", 362, 412, off, DATA); shot("market-one", 340, 354, on, DATA); shot("market-min", 300, 292, off, DATA);
        shot("market-medium", 362, 180, off, DATA); shot("market-strip", 300, 124, off, DATA); shot("market-new", 362, 412, "", ""); shot("market-nopf", 362, 412, "{\"h\":{}}", DATA);
        shot("portfolio-pct", 172, 172, off, DATA); shot("portfolio-amount", 172, 172, on, DATA); shot("portfolio-none", 150, 150, "", DATA); shot("event", 172, 172, off, DATA); shot("event-small", 140, 140, off, DATA);
    }
}
