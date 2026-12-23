# Adds the widgets' extension to the generated Xcode project. Run by prepare.sh from mobile/ios/App (xcodeproj comes with CocoaPods).
require "xcodeproj"
p = Xcodeproj::Project.open("App.xcodeproj")
app = p.targets.find { |t| t.name == "App" }
group = p.main_group.find_subpath("App")
shared = p.main_group.new_group("Shared", "Shared").new_file("LordStore.swift")
app.add_file_references([group.new_file("LordWidgetPlugin.swift"), shared])

w = p.new_target(:app_extension, "LordWidget", :ios, "16.0", nil, :swift)
g = p.main_group.new_group("LordWidget", "LordWidget")
w.add_file_references(%w[MarketClock WidgetData Views LordWidget].map { |f| g.new_file("#{f}.swift") } + [shared])
w.add_resources([g.new_file("Assets.xcassets")])
w.add_system_framework(%w[WidgetKit SwiftUI])
ours = app.build_configurations.to_h { |c| [c.name, c.build_settings] }
w.build_configurations.each do |c|
  c.build_settings.merge!(
    "PRODUCT_BUNDLE_IDENTIFIER" => "com.lordinvesting.alerts.widget", "PRODUCT_NAME" => "$(TARGET_NAME)", "INFOPLIST_FILE" => "LordWidget/Info.plist",
    "CODE_SIGN_ENTITLEMENTS" => "LordAlerts.entitlements", "CODE_SIGN_STYLE" => "Automatic", "SWIFT_VERSION" => "5.0", "TARGETED_DEVICE_FAMILY" => "1,2",
    "MARKETING_VERSION" => ours[c.name]["MARKETING_VERSION"], "CURRENT_PROJECT_VERSION" => ours[c.name]["CURRENT_PROJECT_VERSION"],
    "SKIP_INSTALL" => "YES", "APPLICATION_EXTENSION_API_ONLY" => "YES",
    "LD_RUNPATH_SEARCH_PATHS" => ["$(inherited)", "@executable_path/Frameworks", "@executable_path/../../Frameworks"])
end
app.build_configurations.each { |c| c.build_settings["CODE_SIGN_ENTITLEMENTS"] = "LordAlerts.entitlements" }
app.add_dependency(w)
embed = app.new_copy_files_build_phase("Embed Widgets")
embed.symbol_dst_subfolder_spec = :plug_ins
embed.add_file_reference(w.product_reference).settings = { "ATTRIBUTES" => ["RemoveHeadersOnCopy"] }
p.save
