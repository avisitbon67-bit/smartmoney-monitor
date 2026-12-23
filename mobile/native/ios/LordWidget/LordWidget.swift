import AppIntents
import SwiftUI
import WidgetKit

struct Entry: TimelineEntry { let date: Date, d: WidgetData }

struct Provider: TimelineProvider {
    func placeholder(in context: Context) -> Entry { Entry(date: Date(), d: .saved()) }
    func getSnapshot(in context: Context, completion: @escaping (Entry) -> Void) { Task { completion(Entry(date: Date(), d: await WidgetData.fetch())) } }
    /// Drawn again when Wall Street opens or closes and when an event starts; fresh data about every 15 minutes while it trades, else every hour.
    func getTimeline(in context: Context, completion: @escaping (Timeline<Entry>) -> Void) {
        Task {
            let d = await WidgetData.fetch(), now = Date(), k = MarketClock(now), next = now.addingTimeInterval(k.kind == .open || k.kind == .pre ? 15 * 60 : 60 * 60)
            let turns = [k.change] + d.events(after: now).map(\.t)
            let dates = [now] + turns.filter { $0 < now.addingTimeInterval(12 * 3600) }.sorted().prefix(6)
            completion(Timeline(entries: dates.map { Entry(date: $0, d: d) }, policy: .after(next)))
        }
    }
}

@available(iOS 17.0, *)
struct RefreshIntent: AppIntent {
    static var title: LocalizedStringResource = "רענון"
    static var isDiscoverable = false
    func perform() async throws -> some IntentResult { .result() }      // WidgetKit loads the timeline again after every tap
}

private extension View {
    @ViewBuilder func ground(_ c: Color) -> some View {
        if #available(iOS 17.0, *) { containerBackground(c, for: .widget) } else { padding(14).frame(maxWidth: .infinity, maxHeight: .infinity).background(c) }
    }
}
struct MarketEntry: View {
    @Environment(\.widgetFamily) var family
    @Environment(\.colorScheme) var scheme
    let e: Entry
    var body: some View { let dark = scheme == .dark
        Group { if family == .systemLarge { LargeView(d: e.d, now: e.date, dark: dark, logo: Image("Logo"), refresh: refresh) } else { MediumView(d: e.d, now: e.date, dark: dark) } }
            .ground(Palette(dark: dark).bg).widgetURL(lordURL("overview"))
    }
    @ViewBuilder var refresh: some View {
        if #available(iOS 17.0, *) { Button(intent: RefreshIntent()) { Image(systemName: "arrow.clockwise").font(.system(size: 16, weight: .bold)).frame(width: 36, height: 36).contentShape(Rectangle()) }.buttonStyle(.plain).accessibilityLabel("רענון") }
    }
}
struct EventEntry: View {
    @Environment(\.colorScheme) var scheme
    let e: Entry
    var body: some View { EventView(e: e.d.events(after: e.date).first, now: e.date, dark: scheme == .dark, empty: e.d.updated == nil).ground(Palette(dark: scheme == .dark).bg).widgetURL(lordURL("econ")) }
}

struct MarketWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "LordMarket", provider: Provider()) { MarketEntry(e: $0) }
            .configurationDisplayName("שווקים").description("מדדים, מצב המסחר, חדשות, האירוע הבא והתיק שלי").supportedFamilies([.systemMedium, .systemLarge])
    }
}
struct PortfolioWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "LordPortfolio", provider: Provider()) { PortfolioView(p: $0.d.portfolio).ground(Palette.strip).widgetURL(lordURL("watch")) }
            .configurationDisplayName("התיק שלי").description("השינוי היומי והרווח וההפסד").supportedFamilies([.systemSmall])
    }
}
struct EventWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "LordEvent", provider: Provider()) { EventEntry(e: $0) }
            .configurationDisplayName("האירוע הבא").description("האירוע הכלכלי הבא בארה\"ב").supportedFamilies([.systemSmall])
    }
}
@main struct LordWidgets: WidgetBundle { var body: some Widget { MarketWidget(); PortfolioWidget(); EventWidget() } }
