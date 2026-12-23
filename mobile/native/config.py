"""Fits the generated native project to the widgets (called by prepare.sh): python3 native/config.py android|ios

SUPABASE_URL and SUPABASE_ANON_KEY come from the workflow. They are the same two values the public page carries: the key
opens only the "free" folder, and the database rules protect the rest."""
import os
import plistlib
import sys
from pathlib import Path
from xml.sax.saxutils import escape

url, key = os.environ.get("SUPABASE_URL", "").rstrip("/"), os.environ.get("SUPABASE_ANON_KEY", "")
if not (url and key):
    print("::warning::no SUPABASE_URL / SUPABASE_ANON_KEY: the app builds, but the widgets have no data")


def swap(path: Path, old: str, new: str) -> None:
    s = path.read_text(encoding="utf-8")
    if s.count(old) != 1:
        sys.exit(f"{path}: expected exactly one {old!r}")
    path.write_text(s.replace(old, new), encoding="utf-8")


if sys.argv[1] == "android":
    app = Path("android/app")
    swap(app / "src/main/AndroidManifest.xml", "    </application>", Path("native/android/manifest.xml").read_text(encoding="utf-8") + "    </application>")
    (app / "src/main/res/values/lord_widget_config.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <string name="lord_data_url" translatable="false">{escape(url)}</string>\n'
        f'    <string name="lord_data_key" translatable="false">{escape(key)}</string>\n</resources>\n', encoding="utf-8")
    swap(app / "build.gradle", "    buildTypes {", "    testOptions { unitTests { includeAndroidResources = true } }\n    buildTypes {")
    swap(app / "build.gradle", '    testImplementation "junit:junit:$junitVersion"', '    testImplementation "junit:junit:$junitVersion"\n    testImplementation "org.robolectric:robolectric:4.16"')
    # the phone's own opening screen: the gold B on the light ground of the app's opening screen, in dark mode too (it was the icon on black)
    swap(app / "src/main/res/values/styles.xml", '        <item name="android:background">@drawable/splash</item>',
         '        <item name="windowSplashScreenBackground">#E3ECF7</item>\n        <item name="windowSplashScreenAnimatedIcon">@drawable/lord_splash_mark</item>\n'
         '        <item name="postSplashScreenTheme">@style/AppTheme.NoActionBar</item>')
else:
    app = Path("ios/App")
    p = app / "LordWidget/Info.plist"
    d = plistlib.loads(p.read_bytes())
    d.update(LordDataURL=url, LordDataKey=key)
    p.write_bytes(plistlib.dumps(d))
    p = app / "App/Info.plist"
    d = plistlib.loads(p.read_bytes())
    d["CFBundleURLTypes"] = [{"CFBundleURLName": "com.lordinvesting.alerts", "CFBundleURLSchemes": ["lordalerts"]}]
    p.write_bytes(plistlib.dumps(d))
