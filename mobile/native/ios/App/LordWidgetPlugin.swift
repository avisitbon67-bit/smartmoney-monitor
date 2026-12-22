import Capacitor
import UIKit
import WidgetKit

/// The page hands the widgets the member's holdings, and hears which section a tap on a widget asked for.
@objc(LordWidgetPlugin)
class LordWidgetPlugin: CAPPlugin, CAPBridgedPlugin {
    let identifier = "LordWidgetPlugin"
    let jsName = "LordWidget"
    let pluginMethods: [CAPPluginMethod] = [CAPPluginMethod(name: "setPortfolio", returnType: CAPPluginReturnPromise)]

    @objc func setPortfolio(_ call: CAPPluginCall) {
        guard let json = call.getString("json"), json.utf8.count < 60000 else { call.reject("json"); return }
        LordStore.portfolio = json
        WidgetCenter.shared.reloadAllTimelines()
        call.resolve()
    }

    func open(_ tab: String) { notifyListeners("open", data: ["tab": tab], retainUntilConsumed: true) }
}

class LordBridgeViewController: CAPBridgeViewController {
    private let widgets = LordWidgetPlugin()
    override func capacitorDidLoad() { bridge?.registerPluginInstance(widgets) }

    /// lordalerts://watch, from a tap on a widget. Returns false for any other link.
    @discardableResult func openWidgetLink(_ url: URL) -> Bool {
        guard url.scheme == "lordalerts", let tab = url.host else { return false }
        loadViewIfNeeded()
        widgets.open(tab)
        return true
    }
}
