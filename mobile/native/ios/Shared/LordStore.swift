import Foundation

/// Shared between the app and its widgets through the App Group.
enum LordStore {
    static let group = "group.com.lordinvesting.alerts"
    static var box: UserDefaults { UserDefaults(suiteName: group) ?? .standard }
    static var portfolio: String { get { box.string(forKey: "pf") ?? "" } set { box.set(newValue, forKey: "pf") } }
}
