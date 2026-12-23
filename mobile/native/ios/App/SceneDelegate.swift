import UIKit
import Capacitor

/// Capacitor's own scene delegate, with our view controller (it registers the widgets' plugin) and the widgets' links.
class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?

    func scene(_ scene: UIScene, willConnectTo session: UISceneSession, options connectionOptions: UIScene.ConnectionOptions) {
        guard let windowScene = scene as? UIWindowScene else { return }
        let home = LordBridgeViewController()
        window = UIWindow(windowScene: windowScene)
        window?.rootViewController = home
        window?.makeKeyAndVisible()
        if let url = connectionOptions.urlContexts.first?.url, home.openWidgetLink(url) { return }
        SceneDelegateProxy.shared.scene(scene, willConnectTo: session, options: connectionOptions)
    }

    func scene(_ scene: UIScene, openURLContexts URLContexts: Set<UIOpenURLContext>) {
        if let url = URLContexts.first?.url, (window?.rootViewController as? LordBridgeViewController)?.openWidgetLink(url) == true { return }
        SceneDelegateProxy.shared.scene(scene, openURLContexts: URLContexts)
    }

    func scene(_ scene: UIScene, continue userActivity: NSUserActivity) {
        SceneDelegateProxy.shared.scene(scene, continue: userActivity)
    }
}
