#!/usr/bin/env bash
# Single-command Gradle Release APK builder for Resell Intel UK (com.resellintel.app).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

export ANDROID_HOME="${ANDROID_HOME:-/opt/android-sdk}"
export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-${ANDROID_HOME}}"

echo "=== [1/6] Installing latest Capacitor npm dependencies ==="
npm install

if [[ ! -d "${SCRIPT_DIR}/android" ]]; then
  echo "=== [2/6] Initializing Capacitor Android platform ==="
  npx cap add android
else
  echo "=== [2/6] Android platform already initialized ==="
fi

echo "=== [3/6] Syncing Capacitor plugins & config ==="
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

echo "=== [4/6] Ensuring release signing keystore ==="
KEYSTORE_PATH="${SCRIPT_DIR}/release-keystore.jks"
KEYSTORE_PROPS="${SCRIPT_DIR}/android/keystore.properties"
if [[ ! -f "${KEYSTORE_PATH}" || ! -f "${KEYSTORE_PROPS}" ]]; then
  STORE_PASS="${APK_KEYSTORE_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')}"
  keytool -genkeypair -v \
    -keystore "${KEYSTORE_PATH}" \
    -alias resellintel \
    -keyalg RSA \
    -keysize 2048 \
    -validity 10000 \
    -storepass "${STORE_PASS}" \
    -keypass "${STORE_PASS}" \
    -dname "CN=Resell Intel UK, OU=Mobile, O=ResellIntel, L=London, ST=England, C=GB"
  chmod 600 "${KEYSTORE_PATH}"
  cat << EOF > "${KEYSTORE_PROPS}"
storeFile=${KEYSTORE_PATH}
storePassword=${STORE_PASS}
keyAlias=resellintel
keyPassword=${STORE_PASS}
EOF
  chmod 600 "${KEYSTORE_PROPS}"
fi

echo "=== [5/6] Building signed Release APK via Gradle (assembleRelease) ==="
cd "${SCRIPT_DIR}/android"
chmod +x ./gradlew
./gradlew assembleRelease --no-daemon

APK_SRC="${SCRIPT_DIR}/android/app/build/outputs/apk/release/app-release.apk"
APK_OUT="${SCRIPT_DIR}/resell-intel-release.apk"

if [[ ! -f "${APK_SRC}" ]]; then
  echo "ERROR: Expected signed release APK not found at ${APK_SRC}" >&2
  exit 1
fi

cp "${APK_SRC}" "${APK_OUT}"
cp "${APK_SRC}" "${SCRIPT_DIR}/resell-intel.apk"
mkdir -p "${SCRIPT_DIR}/../releases"
cp "${APK_SRC}" "${SCRIPT_DIR}/../releases/resell-intel-release.apk"

# Verify the v2/v3 APK signature with the newest installed build-tools apksigner
APKSIGNER="$(command -v apksigner || ls -1d "${ANDROID_HOME}"/build-tools/*/apksigner 2>/dev/null | sort -V | tail -n1 || true)"
if [[ -n "${APKSIGNER}" && -x "${APKSIGNER}" ]]; then
  echo "=== Verifying signature with ${APKSIGNER} ==="
  "${APKSIGNER}" verify --verbose --print-certs "${APK_OUT}"
else
  echo "WARNING: apksigner not found; skipping signature verification."
fi
echo "=== [6/6] Release build complete: ${APK_OUT} ($(du -h "${APK_OUT}" | cut -f1)) -> releases/resell-intel-release.apk ==="
