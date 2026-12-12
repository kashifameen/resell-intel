#!/usr/bin/env bash
# Single-command Gradle APK builder for Resell Intel UK (com.resellintel.app).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

export ANDROID_HOME="${ANDROID_HOME:-/opt/android-sdk}"
export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-${ANDROID_HOME}}"

echo "=== [1/5] Installing latest Capacitor npm dependencies ==="
npm install

if [[ ! -d "${SCRIPT_DIR}/android" ]]; then
  echo "=== [2/5] Initializing Capacitor Android platform ==="
  npx cap add android
else
  echo "=== [2/5] Android platform already initialized ==="
fi

echo "=== [3/5] Syncing Capacitor plugins & config ==="
npx cap sync android

# Ensure google-services.json is present if supplied via env or already placed
if [[ -n "${GOOGLE_SERVICES_JSON:-}" && -f "${GOOGLE_SERVICES_JSON}" ]]; then
  cp "${GOOGLE_SERVICES_JSON}" "${SCRIPT_DIR}/android/app/google-services.json"
fi

if [[ -f "${SCRIPT_DIR}/android/app/google-services.json" ]]; then
  echo "Verified android/app/google-services.json is present (Firebase FCM enabled)."
else
  echo "WARNING: android/app/google-services.json not found! Build will proceed without Firebase FCM."
fi

# Ensure custom dark icon & splash colors exist without duplicate resources
mkdir -p "${SCRIPT_DIR}/android/app/src/main/res/values"
cat << 'EOF' > "${SCRIPT_DIR}/android/app/src/main/res/values/colors.xml"
<?xml version="1.0" encoding="utf-8"?>
<resources>
    <color name="colorPrimary">#070b14</color>
    <color name="colorPrimaryDark">#070b14</color>
    <color name="colorAccent">#10b981</color>
</resources>
EOF
cat << 'EOF' > "${SCRIPT_DIR}/android/app/src/main/res/values/ic_launcher_background.xml"
<?xml version="1.0" encoding="utf-8"?>
<resources>
    <color name="ic_launcher_background">#070b14</color>
</resources>
EOF

echo "=== [4/5] Building resell-intel.apk via Gradle (assembleDebug) ==="
cd "${SCRIPT_DIR}/android"
chmod +x ./gradlew
./gradlew assembleDebug --no-daemon

APK_SRC="${SCRIPT_DIR}/android/app/build/outputs/apk/debug/app-debug.apk"
APK_OUT="${SCRIPT_DIR}/resell-intel.apk"

if [[ ! -f "${APK_SRC}" ]]; then
  echo "ERROR: Expected APK not found at ${APK_SRC}" >&2
  exit 1
fi

cp "${APK_SRC}" "${APK_OUT}"
echo "=== [5/5] Build complete: ${APK_OUT} ($(du -h "${APK_OUT}" | cut -f1)) ==="
