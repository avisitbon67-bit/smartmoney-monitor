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
  [ -n "${GOOGLE_SERVICES_JSON:-}" ] && printf '%s' "$GOOGLE_SERVICES_JSON" > android/app/google-services.json || echo "::warning::no GOOGLE_SERVICES_JSON secret: the app builds, but phone notifications stay off"
else
  [ -n "${GOOGLE_SERVICE_INFO_PLIST:-}" ] && printf '%s' "$GOOGLE_SERVICE_INFO_PLIST" > ios/App/App/GoogleService-Info.plist || echo "::warning::no GOOGLE_SERVICE_INFO_PLIST secret: the app builds, but phone notifications stay off"
fi
npx cap sync "$P"
