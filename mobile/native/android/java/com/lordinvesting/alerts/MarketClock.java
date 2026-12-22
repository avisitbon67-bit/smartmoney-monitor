package com.lordinvesting.alerts;

import java.util.Arrays;
import java.util.Calendar;
import java.util.GregorianCalendar;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import java.util.TimeZone;

/** Wall Street's trading status. The same rules and holidays as mktState() in dashboard.html (a test compares the lists). */
final class MarketClock {
    static final String OPEN = "open", PRE = "pre", POST = "post", CLOSED = "closed";
    static final TimeZone NY = TimeZone.getTimeZone("America/New_York"), IL = TimeZone.getTimeZone("Asia/Jerusalem");
    static final Set<String> OFF = new HashSet<>(Arrays.asList(
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"));
    static final Set<String> HALF = new HashSet<>(Arrays.asList("2026-11-27", "2026-12-24", "2027-11-26"));

    final String kind;
    final boolean holiday;
    final long at;      // when it opens (or closes, while open)
    final long change;  // the next moment the status changes

    private MarketClock(String kind, long at, long change, boolean holiday) { this.kind = kind; this.at = at; this.change = change; this.holiday = holiday; }

    private static String ymd(Calendar c) { return String.format(Locale.US, "%04d-%02d-%02d", c.get(Calendar.YEAR), c.get(Calendar.MONTH) + 1, c.get(Calendar.DAY_OF_MONTH)); }
    private static boolean trading(Calendar c) { int d = c.get(Calendar.DAY_OF_WEEK); return d != Calendar.SATURDAY && d != Calendar.SUNDAY && !OFF.contains(ymd(c)); }
    private static long at(Calendar day, int h, int m) {
        Calendar c = new GregorianCalendar(NY); c.clear();
        c.set(day.get(Calendar.YEAR), day.get(Calendar.MONTH), day.get(Calendar.DAY_OF_MONTH), h, m); return c.getTimeInMillis();
    }

    static MarketClock of(long now) {
        Calendar d = new GregorianCalendar(NY); d.setTimeInMillis(now);
        boolean today = trading(d), off = OFF.contains(ymd(d)), half = HALF.contains(ymd(d));
        long pre = at(d, 4, 0), open = at(d, 9, 30), close = at(d, half ? 13 : 16, 0), post = at(d, half ? 17 : 20, 0);
        if (today && now < pre) return new MarketClock(CLOSED, open, pre, false);
        if (today && now < open) return new MarketClock(PRE, open, open, false);
        if (today && now < close) return new MarketClock(OPEN, close, close, false);
        Calendar n = (Calendar) d.clone(); n.set(Calendar.HOUR_OF_DAY, 12);
        do n.add(Calendar.DAY_OF_MONTH, 1); while (!trading(n));
        if (today && now < post) return new MarketClock(POST, at(n, 9, 30), post, false);
        return new MarketClock(CLOSED, at(n, 9, 30), at(n, 4, 0), off);
    }

    String title() {
        switch (kind) {
            case OPEN: return "המסחר פתוח";
            case PRE: return "טרום מסחר";
            case POST: return "אחרי המסחר";
            default: return holiday ? "חג בבורסה" : "המסחר סגור";
        }
    }

    String line(long now) { return OPEN.equals(kind) ? "נסגר ב-" + hhmm(at) : "וול סטריט נפתחת " + when(at, now, true); }

    static String hhmm(long t) { Calendar c = new GregorianCalendar(IL); c.setTimeInMillis(t); return String.format(Locale.US, "%02d:%02d", c.get(Calendar.HOUR_OF_DAY), c.get(Calendar.MINUTE)); }

    /** "היום", "מחר", "יום שני" or "4.1", by the calendar day in Israel. */
    static String day(long t, long now) {
        Calendar a = new GregorianCalendar(IL), b = new GregorianCalendar(IL); a.setTimeInMillis(t); b.setTimeInMillis(now);
        if (ymd(a).equals(ymd(b))) return "היום";
        b.add(Calendar.DAY_OF_MONTH, 1);
        if (ymd(a).equals(ymd(b))) return "מחר";
        if (t - now > 6 * 86400000L) return a.get(Calendar.DAY_OF_MONTH) + "." + (a.get(Calendar.MONTH) + 1);
        return "יום " + new String[] {"ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"}[a.get(Calendar.DAY_OF_WEEK) - 1];
    }

    static String when(long t, long now, boolean on) {
        String d = day(t, now);
        if (on) return d.equals("היום") ? "ב-" + hhmm(t) : (d.startsWith("יום") ? "ב" + d : d.equals("מחר") ? d : "ב-" + d) + " ב-" + hhmm(t);
        return d + " " + hhmm(t);
    }
}
