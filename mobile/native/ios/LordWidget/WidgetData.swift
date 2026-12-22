import Foundation

/// What the widgets show: free/widget.json from the bot, and the holdings the page saved on this phone.
struct WidgetData {
    struct Index { let name: String, v: Double, pc: Double?, spark: [Double] }
    struct Event { let t: Date, name: String, high: Bool }
    struct Head { let t: Date?, text: String }
    struct Portfolio { var value = 0.0, day = 0.0, cost = 0.0, priced = 0, amount = false, ils = false, fx = 0.0
        var pl: Double { value - cost }
        var plPct: Double { cost > 0 ? pl / cost : 0 }
        var dayPct: Double { value - day > 0 ? day / (value - day) : 0 }
        var money: String { (ils ? "₪" : "$") + WidgetData.grouped(abs(ils ? value * fx : value), 0) }
    }
    private let d: [String: Any], pf: [String: Any], extra: [String: Any]

    init(data: Data?, portfolio: String, extra: Data?) { d = Self.obj(data); pf = Self.obj(portfolio.data(using: .utf8)); self.extra = Self.obj(extra) }
    static func saved() -> WidgetData { let b = LordStore.box; return WidgetData(data: b.data(forKey: "data"), portfolio: LordStore.portfolio, extra: b.data(forKey: "extra")) }

    private static func obj(_ x: Data?) -> [String: Any] { guard let x, let o = try? JSONSerialization.jsonObject(with: x) as? [String: Any] else { return [:] }; return o }
    private static func num(_ x: Any?) -> Double? { (x as? NSNumber)?.doubleValue }
    private static func date(_ x: Any?) -> Date? { num(x).map { Date(timeIntervalSince1970: $0 / 1000) } }

    var updated: Date? { Self.date(d["at"]) }

    /// While Wall Street is closed the futures stand in for the two indices, as on the app's home screen.
    func index(_ i: Int, open: Bool) -> Index? {
        let s = [("^GSPC", "ES=F"), ("^NDX", "NQ=F"), ("ILS=X", "ILS=X")][i]
        guard let all = d["idx"] as? [String: [String: Any]] else { return nil }
        let cash = all[s.0], o = open ? cash : all[s.1] ?? cash
        guard let o, let v = Self.num(o["v"]) else { return nil }
        let line = { (x: [String: Any]?) in (x?["sp"] as? [Any] ?? []).compactMap(Self.num) }
        return Index(name: Self.names[i], v: v, pc: Self.num(o["pc"]), spark: line(o).count > 1 ? line(o) : line(cash))
    }
    static let names = ["S&P 500", "נאסד\"ק 100", "דולר / שקל"]

    func events(after now: Date) -> [Event] {
        (d["econ"] as? [[String: Any]] ?? []).compactMap { e in
            guard let t = Self.date(e["t"]), t > now else { return nil }
            return Event(t: t, name: e["he"] as? String ?? "", high: e["imp"] as? String == "high")
        }
    }
    var heads: [Head] { (d["heads"] as? [[String: Any]] ?? []).compactMap { h in (h["h"] as? String).map { Head(t: Self.date(h["t"]), text: $0) } } }

    /// The same sums as pfStats() in the page. Nil when nothing is held or no price is known yet.
    var portfolio: Portfolio? {
        guard let h = pf["h"] as? [String: [Any]] else { return nil }
        let px = d["px"] as? [String: [Any]] ?? [:], more = extra as? [String: [Any]] ?? [:]
        var p = Portfolio()
        for (s, a) in h {
            guard a.count > 1, let q = Self.num(a[0]), let k = Self.num(a[1]), let w = px[s] ?? more[s], let v = Self.num(w.first) else { continue }
            p.value += q * v; p.cost += q * k; p.priced += 1
            if w.count > 1, let c = Self.num(w[1]) { p.day += q * v - q * v / (1 + c) }
        }
        guard p.priced > 0 else { return nil }
        p.fx = Self.num((d["idx"] as? [String: [String: Any]])?["ILS=X"]?["v"]) ?? 0
        p.amount = pf["amount"] as? Bool ?? false
        p.ils = pf["cur"] as? String == "ils" && p.fx > 0
        return p
    }

    static func grouped(_ v: Double, _ digits: Int) -> String {
        let f = NumberFormatter(); f.locale = Locale(identifier: "en_US"); f.numberStyle = .decimal; f.minimumFractionDigits = digits; f.maximumFractionDigits = digits
        return f.string(from: NSNumber(value: v)) ?? "–"
    }
    static func number(_ v: Double) -> String { grouped(v, abs(v) < 10 ? 4 : 2) }
    static func sign(_ r: Double, _ digits: Int) -> Int { let lim = 0.005 / pow(10, Double(digits)); return r >= lim ? 1 : r <= -lim ? -1 : 0 }
    static func pct(_ r: Double, _ digits: Int) -> String { let s = sign(r, digits); return (s > 0 ? "▲ " : s < 0 ? "▼ " : "") + String(format: "%.\(digits)f%%", abs(r) * 100) }

    /// Downloads the small file, and the wide price list only when a held stock is not in it.
    static func fetch() async -> WidgetData {
        let b = LordStore.box
        if let data = await get("free/widget.json"), obj(data)["idx"] != nil {
            b.set(data, forKey: "data")
            let px = obj(data)["px"] as? [String: Any] ?? [:], held = (obj(LordStore.portfolio.data(using: .utf8))["h"] as? [String: Any] ?? [:]).keys
            let missing = held.filter { px[$0] == nil }, old = obj(b.data(forKey: "extra"))
            let stale = Date().timeIntervalSince1970 - b.double(forKey: "extra_at") > 3 * 3600      // these prices change once a day
            if !missing.isEmpty, stale || missing.contains(where: { old[$0] == nil }), let wide = await get("free/wpx.json") {
                let all = obj(wide), out = Dictionary(uniqueKeysWithValues: missing.map { ($0, all[$0] ?? [Any]()) })
                b.set(try? JSONSerialization.data(withJSONObject: out), forKey: "extra"); b.set(Date().timeIntervalSince1970, forKey: "extra_at")
            }
        }
        return saved()
    }
    private static func get(_ path: String) async -> Data? {
        let i = Bundle.main.infoDictionary ?? [:]
        guard let base = i["LordDataURL"] as? String, let key = i["LordDataKey"] as? String, !base.isEmpty,
              let url = URL(string: "\(base)/storage/v1/object/data/\(path)?t=\(Int(Date().timeIntervalSince1970 / 60))") else { return nil }
        var r = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 12)
        r.setValue(key, forHTTPHeaderField: "apikey"); r.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
        guard let (data, res) = try? await URLSession.shared.data(for: r), (res as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return data
    }
}
