import SwiftUI

/// The drawings alone, with no WidgetKit, so the build can also render them to pictures.
extension Color {
    static func hex(_ x: UInt32) -> Color { Color(red: Double(x >> 16 & 255) / 255, green: Double(x >> 8 & 255) / 255, blue: Double(x & 255) / 255) }
}
struct Palette {
    let dark: Bool
    private func c(_ l: UInt32, _ d: UInt32) -> Color { .hex(dark ? d : l) }
    var bg: Color { c(0xE6EEF9, 0x18233A) }
    var card: Color { c(0xFFFFFF, 0x24324F) }
    var ink: Color { c(0x070C1C, 0xF1F5FC) }
    var sub: Color { c(0x46556D, 0xAFBDD4) }
    var blue: Color { c(0x0549DE, 0x8DB4FF) }
    var up: Color { c(0x087A52, 0x58D6A0) }
    var down: Color { c(0xB2253B, 0xFF98A6) }
    var amber: Color { c(0x9A6A1C, 0xE0B25E) }
    var line: Color { c(0xD3DEEE, 0x3A4A6B) }
    static let strip = Color.hex(0x0A3FC4)
    func change(_ r: Double?, _ digits: Int = 2) -> Color { guard let r else { return sub }; let s = WidgetData.sign(r, digits); return s > 0 ? up : s < 0 ? down : sub }
}

/// Numbers always read left to right.
struct Num: View {
    let s: String, size: CGFloat, weight: Font.Weight
    init(_ s: String, _ size: CGFloat, _ weight: Font.Weight = .bold) { self.s = s; self.size = size; self.weight = weight }
    var body: some View { Text(verbatim: "\u{2066}\(s)\u{2069}").font(.system(size: size, weight: weight)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.55) }
}
struct Line: Shape {
    let a: [Double]
    func path(in r: CGRect) -> Path {
        var p = Path(); guard a.count > 1, let lo = a.min(), let hi = a.max() else { return p }
        for (i, v) in a.enumerated() {
            let q = CGPoint(x: r.minX + r.width * CGFloat(i) / CGFloat(a.count - 1), y: r.maxY - r.height * CGFloat(hi > lo ? (v - lo) / (hi - lo) : 0.5))
            if i == 0 { p.move(to: q) } else { p.addLine(to: q) }
        }
        return p
    }
}
struct Impact: View {
    let high: Bool, c: Palette
    var body: some View {
        HStack(alignment: .bottom, spacing: 2) { ForEach(0..<3, id: \.self) { i in RoundedRectangle(cornerRadius: 1.4).fill(i < 2 || high ? c.down : c.line).frame(width: 4.6, height: [7, 12, 18][i]) } }
            .environment(\.layoutDirection, .leftToRight).accessibilityElement().accessibilityLabel(high ? "השפעה גבוהה" : "השפעה בינונית")
    }
}
struct Tiles: View {
    let d: WidgetData, open: Bool, spark: Bool, c: Palette
    var body: some View {
        HStack(spacing: 8) { ForEach(0..<3, id: \.self) { i in let x = d.index(i, open: open)
            VStack(alignment: .leading, spacing: 1) {
                Text(verbatim: WidgetData.names[i]).font(.system(size: 12, weight: .semibold)).foregroundStyle(c.sub).lineLimit(1).minimumScaleFactor(0.8)
                Num(x.map { WidgetData.number($0.v) } ?? "–", 16).foregroundStyle(c.ink)
                Num(x?.pc.map { WidgetData.pct($0, 2) } ?? " ", 13).foregroundStyle(c.change(x?.pc))
                if spark { Line(a: x?.spark ?? []).stroke(c.change(x?.pc), style: StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round)).frame(height: 16).padding(.top, 3).environment(\.layoutDirection, .leftToRight).accessibilityHidden(true) }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 9).padding(.vertical, 8).background(c.card, in: RoundedRectangle(cornerRadius: 14))
        } }
    }
}
struct Dot: View { let k: MarketClock, c: Palette
    var body: some View { Circle().fill(k.kind == .open ? c.up : k.kind == .closed ? c.sub : c.amber).frame(width: 9, height: 9) } }
struct Updated: View { let d: WidgetData, now: Date, c: Palette
    var body: some View { Text(verbatim: d.updated.map { now.timeIntervalSince($0) > 86400 ? "עודכן לפני יותר מיום" : "עודכן " + MarketClock.hhmm($0) } ?? "").font(.system(size: 12, weight: .medium)).foregroundStyle(c.sub).lineLimit(1) } }
struct NewsRow: View { let h: WidgetData.Head, c: Palette
    var body: some View { HStack(alignment: .firstTextBaseline, spacing: 10) {
        if let t = h.t { Num(MarketClock.hhmm(t), 13).foregroundStyle(c.blue).fixedSize() }
        Text(verbatim: h.text).font(.system(size: 14, weight: .semibold)).foregroundStyle(c.ink).lineLimit(1).minimumScaleFactor(0.88)
        Spacer(minLength: 0) } } }
private let noHoldings = "מוסיפים פרטי קנייה באפליקציה, והתיק יופיע כאן"
/// A part of the widget that opens its own section. The Mac that draws the pictures cannot draw a Link.
struct Tap<V: View>: View {
    let to: String, content: V
    init(to: String, @ViewBuilder _ content: () -> V) { self.to = to; self.content = content() }
    var body: some View {
        #if os(iOS)
        Link(destination: lordURL(to)) { content }
        #else
        content
        #endif
    }
}
func lordURL(_ tab: String) -> URL { URL(string: "lordalerts://" + tab)! }

struct MediumView: View {
    let d: WidgetData, now: Date, dark: Bool
    var body: some View { let c = Palette(dark: dark), k = MarketClock(now)
        VStack(spacing: 0) {
            HStack(spacing: 7) { Dot(k: k, c: c); Text(verbatim: k.title).font(.system(size: 15, weight: .bold)).foregroundStyle(c.ink).fixedSize()
                Text(verbatim: k.line(now)).font(.system(size: 12, weight: .medium)).foregroundStyle(c.sub).lineLimit(1).minimumScaleFactor(0.8); Spacer(minLength: 4); Updated(d: d, now: now, c: c).fixedSize() }
            Spacer(minLength: 4)
            Tiles(d: d, open: k.kind == .open, spark: false, c: c)
            Spacer(minLength: 4)
            if let h = d.heads.first { Tap(to: "news") { NewsRow(h: h, c: c).padding(.horizontal, 4) } }
        }.environment(\.layoutDirection, .rightToLeft)
    }
}
struct LargeView<Refresh: View>: View {
    let d: WidgetData, now: Date, dark: Bool, logo: Image, refresh: Refresh
    var body: some View { let c = Palette(dark: dark), k = MarketClock(now)
        VStack(spacing: 0) {
            HStack(spacing: 9) { logo.resizable().frame(width: 36, height: 36).clipShape(RoundedRectangle(cornerRadius: 10)).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(spacing: 7) { Dot(k: k, c: c); Text(verbatim: k.title).font(.system(size: 16, weight: .bold)).foregroundStyle(c.ink) }
                    Text(verbatim: k.line(now)).font(.system(size: 12.5, weight: .medium)).foregroundStyle(c.sub).lineLimit(1).minimumScaleFactor(0.8) }
                Spacer(minLength: 4); Updated(d: d, now: now, c: c); refresh.foregroundStyle(c.blue) }
            Spacer(minLength: 6)
            Tiles(d: d, open: k.kind == .open, spark: true, c: c)
            Spacer(minLength: 6)
            Tap(to: "watch") { Strip(p: d.portfolio) }
            Spacer(minLength: 6)
            Tap(to: "econ") { let e = d.events(after: now).first, empty = d.updated == nil
                HStack(spacing: 11) { if let e { Impact(high: e.high, c: c) }
                    VStack(alignment: .leading, spacing: 1) { Text(verbatim: "האירוע הבא").font(.system(size: 12, weight: .medium)).foregroundStyle(c.sub)
                        Text(verbatim: e?.name ?? (empty ? "עוד אין נתונים" : "אין אירועים קרובים")).font(.system(size: 14.5, weight: .bold)).foregroundStyle(c.ink).lineLimit(1).minimumScaleFactor(0.85) }
                    Spacer(minLength: 4)
                    if let e { Text(verbatim: MarketClock.day(e.t, now) + " " + MarketClock.hhmm(e.t)).font(.system(size: 14.5, weight: .bold)).foregroundStyle(c.blue).fixedSize() } }.padding(.horizontal, 4) }
            if !d.heads.isEmpty { Spacer(minLength: 6)
                Tap(to: "news") { ViewThatFits(in: .vertical) { news(2, c); news(1, c) } } }
        }.environment(\.layoutDirection, .rightToLeft)
    }
    private func news(_ n: Int, _ c: Palette) -> some View {
        VStack(spacing: 0) { ForEach(Array(d.heads.prefix(n).enumerated()), id: \.offset) { i, h in
            if i > 0 { c.line.frame(height: 1) }
            NewsRow(h: h, c: c).padding(.vertical, 7) } }.padding(.horizontal, 12).background(c.card, in: RoundedRectangle(cornerRadius: 14))
    }
}
/// The blue strip: percentages, and amounts only when the member turned them on.
struct Strip: View {
    let p: WidgetData.Portfolio?
    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 1) { Text(verbatim: p == nil || p!.amount ? "התיק שלי" : "התיק שלי · יומי").font(.system(size: 13, weight: .semibold))
                if let p { Num(p.amount ? p.money : WidgetData.pct(p.dayPct, 2), 22) } else { Text(verbatim: noHoldings).font(.system(size: 12.5)).lineLimit(1).minimumScaleFactor(0.8) } }
            Spacer(minLength: 0)
            if let p { VStack(spacing: 3) { if p.amount { row("יומי", WidgetData.pct(p.dayPct, 2)) }; row("סך הכול", WidgetData.pct(p.plPct, 1)) }.fixedSize() }
        }.foregroundStyle(.white).padding(.horizontal, 13).padding(.vertical, 7).background(Palette.strip, in: RoundedRectangle(cornerRadius: 15))
    }
    private func row(_ l: String, _ v: String) -> some View { HStack(spacing: 14) { Text(verbatim: l).font(.system(size: 13)); Spacer(minLength: 0); Num(v, 13) } }
}
struct PortfolioView: View {
    let p: WidgetData.Portfolio?
    var body: some View {
        VStack(alignment: .leading, spacing: 0) { Text(verbatim: p == nil || p!.amount ? "התיק שלי" : "התיק שלי · יומי").font(.system(size: 14, weight: .semibold)).lineLimit(1).minimumScaleFactor(0.8)
            Spacer(minLength: 4)
            if let p { Num(p.amount ? p.money : WidgetData.pct(p.dayPct, 2), 30); Spacer(minLength: 4)
                Text(verbatim: p.amount ? "שינוי יומי" : "רווח/הפסד כולל").font(.system(size: 13)); Num(p.amount ? WidgetData.pct(p.dayPct, 2) : WidgetData.pct(p.plPct, 1), 16)
            } else { Text(verbatim: noHoldings).font(.system(size: 14, weight: .medium)); Spacer(minLength: 4) }
        }.foregroundStyle(.white).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading).environment(\.layoutDirection, .rightToLeft)
    }
}
struct EventView: View {
    let e: WidgetData.Event?, now: Date, dark: Bool, empty: Bool
    var body: some View { let c = Palette(dark: dark)
        VStack(alignment: .leading, spacing: 0) { HStack { Text(verbatim: "האירוע הבא").font(.system(size: 14, weight: .semibold)).foregroundStyle(c.ink); Spacer(minLength: 0); if let e { Impact(high: e.high, c: c) } }
            Spacer(minLength: 4)
            if let e { Text(verbatim: MarketClock.day(e.t, now)).font(.system(size: 14, weight: .bold)).foregroundStyle(c.blue); Num(MarketClock.hhmm(e.t), 30).foregroundStyle(c.blue); Spacer(minLength: 4) }
            Text(verbatim: e?.name ?? (empty ? "עוד אין נתונים" : "אין אירועים קרובים")).font(.system(size: 14, weight: .semibold)).foregroundStyle(c.ink).lineLimit(2).minimumScaleFactor(0.85)
        }.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading).environment(\.layoutDirection, .rightToLeft)
    }
}
