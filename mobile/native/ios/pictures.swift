// Renders the iPhone widgets to pictures on the build machine: swiftc Shared/*.swift LordWidget/{MarketClock,WidgetData,Views}.swift main.swift
import AppKit
import SwiftUI

let iso = ISO8601DateFormatter()
func t(_ s: String) -> Date { iso.date(from: s)! }
func ms(_ s: String) -> Int { Int(t(s).timeIntervalSince1970 * 1000) }
let now = t("2026-12-23T12:12:00Z")
for (at, title, line) in [("2026-12-23T12:12:00Z", "טרום מסחר", "נפתח ב-16:30"), ("2026-12-23T14:30:00Z", "המסחר פתוח", "נסגר ב-23:00"), ("2026-12-23T21:30:00Z", "אחרי המסחר", "נפתח מחר ב-16:30"),
                          ("2026-12-24T17:00:00Z", "המסחר פתוח", "נסגר ב-20:00"), ("2026-12-25T15:00:00Z", "חג בבורסה", "נפתח ביום שני ב-16:30"), ("2026-12-27T08:00:00Z", "המסחר סגור", "נפתח מחר ב-16:30"),
                          ("2027-03-15T13:00:00Z", "טרום מסחר", "נפתח ב-15:30")] {
    let k = MarketClock(t(at)); precondition(k.title == title && k.line(t(at)) == line && k.change > t(at), "\(at): \(k.title), \(k.line(t(at)))")
}
let json = """
{"v":1,"at":\(ms("2026-12-23T12:10:00Z")),"idx":{"^GSPC":{"v":6894.1,"pc":0.0042,"sp":[1,3,2,4]},"ES=F":{"v":6912.5,"pc":0.0031,"sp":[2,3,2,4,5,4,6]},"NQ=F":{"v":25480.25,"pc":0.0056,"sp":[1,1,2,4,5,4,6]},"ILS=X":{"v":3.214,"pc":-0.0018,"sp":[6,5,5,4,4,3,2]}},
"px":{"AAPL":[250,0.01]},"econ":[{"t":\(ms("2026-12-23T12:00:00Z")),"he":"עבר","imp":"high"},{"t":\(ms("2026-12-23T13:30:00Z")),"he":"תוצר (GDP) ומדד Core PCE","imp":"high"}],
"heads":[{"h":"מדד PCE בארה\\"ב וסגירה מוקדמת לפני חג המולד","t":\(ms("2026-12-23T12:02:00Z"))},{"h":"המיזוג בין טסלה ל-SpaceX עוד לא הוכרע","t":\(ms("2026-12-23T11:37:00Z"))}]}
"""
func data(_ amount: Bool, _ held: Bool = true) -> WidgetData {
    WidgetData(data: json.data(using: .utf8), portfolio: held ? "{\"h\":{\"AAPL\":[10,200],\"ZZZ\":[5,100]},\"amount\":\(amount),\"cur\":\"usd\"}" : "", extra: "{\"ZZZ\":[110,-0.02]}".data(using: .utf8))
}
let p = data(true).portfolio!
precondition(abs(p.value - 3050) < 0.01 && abs(p.plPct - 0.22) < 1e-6 && p.money == "$3,050" && data(false, false).portfolio == nil, "portfolio \(p)")

let logo = Image(nsImage: NSImage(contentsOfFile: CommandLine.arguments[1])!), out = CommandLine.arguments[2]
@MainActor func shot<V: View>(_ name: String, _ w: CGFloat, _ h: CGFloat, _ bg: (Bool) -> Color, _ v: (Bool) -> V) {
    for dark in [false, true] {
        let r = ImageRenderer(content: v(dark).padding(16).frame(width: w, height: h).background(bg(dark)).clipShape(RoundedRectangle(cornerRadius: 22)).environment(\.colorScheme, dark ? .dark : .light))
        let g = CGContext(data: nil, width: Int(w * 3), height: Int(h * 3), bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        g.scaleBy(x: 3, y: 3)
        r.render(rasterizationScale: 3) { _, draw in draw(g) }      // into a bitmap of ours: a build machine may have no GPU
        try! NSBitmapImageRep(cgImage: g.makeImage()!).representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: "\(out)/ios-\(name)-\(dark ? "night" : "day").png"))
    }
}
let bg = { (d: Bool) in Palette(dark: d).bg }
let refresh = Image(systemName: "arrow.clockwise").font(.system(size: 16, weight: .bold)).frame(width: 36, height: 36)
@MainActor func all() {
    shot("large", 338, 354, bg) { LargeView(d: data(false), now: now, dark: $0, logo: logo, refresh: refresh) }
    shot("large-amount", 364, 382, bg) { LargeView(d: data(true), now: now, dark: $0, logo: logo, refresh: refresh) }
    shot("large-small-phone", 321, 324, bg) { LargeView(d: data(false, false), now: now, dark: $0, logo: logo, refresh: refresh) }
    shot("medium", 338, 158, bg) { MediumView(d: data(false), now: now, dark: $0) }
    shot("portfolio", 158, 158, { _ in Palette.strip }) { _ in PortfolioView(p: data(false).portfolio) }
    shot("portfolio-amount", 158, 158, { _ in Palette.strip }) { _ in PortfolioView(p: data(true).portfolio) }
    shot("portfolio-none", 148, 148, { _ in Palette.strip }) { _ in PortfolioView(p: nil) }
    shot("event", 158, 158, bg) { EventView(e: data(false).events(after: now).first, now: now, dark: $0, empty: false) }
}
MainActor.assumeIsolated { all() }
