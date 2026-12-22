#!/usr/bin/env bash
# Generates the native projects from capacitor.config.json (run by the build workflows; nothing native is kept in git).
#   $1 = android | ios     VERSION_CODE = build number (GitHub run number)
set -euo pipefail
cd "$(dirname "$0")"
P="$1"; VC="${VERSION_CODE:-1}"; VN="1.0.${VC}"
npm ci --no-audit --no-fund
npx cap add "$P"
npx capacitor-assets generate --"$P" --iconBackgroundColor '#b4c5dd' --splashBackgroundColor '#dae5f4'
if [ "$P" = android ]; then
  sed -i "s/versionCode 1$/versionCode ${VC}/; s/versionName \"1.0\"/versionName \"${VN}\"/" android/app/build.gradle
  # the status-bar icon of a notification: white silhouette of the logo on transparent (Android shows a white square otherwise)
  mkdir -p android/app/src/main/res/drawable && cp ../quantbot/monitor/static/badge-96.png android/app/src/main/res/drawable/ic_stat_notify.png
  perl -0pi -e 's|(<application[^>]*>)|$1\n        <meta-data android:name="com.google.firebase.messaging.default_notification_icon" android:resource="\@drawable/ic_stat_notify" />|' android/app/src/main/AndroidManifest.xml
  [ -n "${GOOGLE_SERVICES_JSON:-}" ] && printf '%s' "$GOOGLE_SERVICES_JSON" > android/app/google-services.json || echo "::warning::no GOOGLE_SERVICES_JSON secret: the app builds, but phone notifications stay off"
  # the home-screen widgets (native/android): our MainActivity, the widgets, their entries in the manifest, and where their data is
  N=native/android; M=android/app/src/main
  cp -R $N/java/. $M/java/ && cp -R $N/res/. $M/res/
  python3 native/config.py android
  mkdir -p android/app/src/test/java && cp -R $N/test/. android/app/src/test/java/
else
  # the widgets (native/ios): an extension next to the app, sharing the holdings through an App Group
  N=native/ios; A=ios/App
  cp -R $N/LordWidget $N/Shared $N/LordAlerts.entitlements $A/ && cp $N/App/*.swift $A/App/
  python3 native/config.py ios
  (cd $A && ruby ../../native/ios/add_target.rb)
  [ -n "${GOOGLE_SERVICE_INFO_PLIST:-}" ] && printf '%s' "$GOOGLE_SERVICE_INFO_PLIST" > ios/App/App/GoogleService-Info.plist || echo "::warning::no GOOGLE_SERVICE_INFO_PLIST secret: the app builds, but phone notifications stay off"
fi
npx cap sync "$P"
