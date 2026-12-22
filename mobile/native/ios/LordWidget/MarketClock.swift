import Foundation

/// Wall Street's trading status. The same rules and holidays as mktState() in dashboard.html (a test compares the lists).
struct MarketClock {
    enum Kind { case open, pre, post, closed }
    static let off: Set<String> = [
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"]
    static let half: Set<String> = ["2026-11-27", "2026-12-24", "2027-11-26"]

    let kind: Kind, at: Date, change: Date, holiday: Bool

    private static func calendar(_ zone: String) -> Calendar { var c = Calendar(identifier: .gregorian); c.timeZone = TimeZone(identifier: zone)!; return c }
    private static let ny = calendar("America/New_York"), il = calendar("Asia/Jerusalem")
    private static func ymd(_ d: Date, _ c: Calendar) -> String { let p = c.dateComponents([.year, .month, .day], from: d); return String(format: "%04d-%02d-%02d", p.year!, p.month!, p.day!) }
    private static func trading(_ d: Date) -> Bool { let w = ny.component(.weekday, from: d); return w != 1 && w != 7 && !off.contains(ymd(d, ny)) }
    private static func time(_ day: Date, _ h: Int, _ m: Int) -> Date { ny.date(bySettingHour: h, minute: m, second: 0, of: day)! }

    init(_ now: Date) {
        let c = MarketClock.self, day = c.ymd(now, c.ny), today = c.trading(now), short = c.half.contains(day)
        let pre = c.time(now, 4, 0), open = c.time(now, 9, 30), close = c.time(now, short ? 13 : 16, 0), post = c.time(now, short ? 17 : 20, 0)
        var n = c.time(now, 12, 0)
        repeat { n = c.ny.date(byAdding: .day, value: 1, to: n)! } while !c.trading(n)
        let next = c.time(n, 9, 30)
        if today && now < pre { (kind, at, change, holiday) = (.closed, open, pre, false) }
        else if today && now < open { (kind, at, change, holiday) = (.pre, open, open, false) }
        else if today && now < close { (kind, at, change, holiday) = (.open, close, close, false) }
        else if today && now < post { (kind, at, change, holiday) = (.post, next, post, false) }
        else { (kind, at, change, holiday) = (.closed, next, c.time(n, 4, 0), c.off.contains(day)) }
    }

    var title: String {
        switch kind { case .open: return "המסחר פתוח"; case .pre: return "טרום מסחר"; case .post: return "אחרי המסחר"; case .closed: return holiday ? "חג בבורסה" : "המסחר סגור" }
    }
    func line(_ now: Date) -> String {
        if kind == .open { return "נסגר ב-" + Self.hhmm(at) }
        let d = Self.day(at, now), t = "ב-" + Self.hhmm(at)
        return "וול סטריט נפתחת " + (d == "היום" ? t : (d.hasPrefix("יום") ? "ב" + d : d == "מחר" ? d : "ב-" + d) + " " + t)
    }
    static func hhmm(_ d: Date) -> String { let p = il.dateComponents([.hour, .minute], from: d); return String(format: "%02d:%02d", p.hour!, p.minute!) }
    /// "היום", "מחר", "יום שני" or "4.1", by the calendar day in Israel.
    static func day(_ t: Date, _ now: Date) -> String {
        if ymd(t, il) == ymd(now, il) { return "היום" }
        if ymd(t, il) == ymd(il.date(byAdding: .day, value: 1, to: now)!, il) { return "מחר" }
        let p = il.dateComponents([.day, .month, .weekday], from: t)
        if t.timeIntervalSince(now) > 6 * 86400 { return "\(p.day!).\(p.month!)" }
        return "יום " + ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"][p.weekday! - 1]
    }
}
