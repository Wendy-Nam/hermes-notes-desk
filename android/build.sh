#!/usr/bin/env bash
# Standalone SDK build. No server, credentials, Gradle, or remote dependencies.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
: "${ANDROID_HOME:?Set ANDROID_HOME to an Android SDK with platform 36 and build-tools 36.0.0}"
BT="$ANDROID_HOME/build-tools/36.0.0"
PLAT="$ANDROID_HOME/platforms/android-36/android.jar"
test -f "$PLAT" && test -x "$BT/aapt2" || { echo 'Missing SDK platform 36 or build-tools 36.0.0' >&2; exit 1; }
mkdir -p build
W=$(mktemp -d "$PWD/build/tmp.XXXXXXXX")
trap 'rm -rf "$W"' EXIT
mkdir -p "$W/classes" "$W/dex"
manifest=AndroidManifest.xml
assets=web
sources=(src/*.java)
artifact=NotesDesk
if [[ ${1:-} == --web-shell ]]; then
  shift
  manifest=shell/AndroidManifest.xml
  assets=shell/assets
  sources=(src/Workspace.java src/Endpoint.java src/NotesApi.java src/Study.java shell/*.java)
  artifact=NotesDesk-Web
fi
"$BT/aapt2" compile --dir res -o "$W/res.zip"
"$BT/aapt2" link -o "$W/base.apk" -I "$PLAT" --manifest "$manifest" -A "$assets" "$W/res.zip"
javac --release 17 -encoding UTF-8 -cp "$PLAT" -d "$W/classes" "${sources[@]}"
jar cf "$W/app.jar" -C "$W/classes" .
"$BT/d8" --release --lib "$PLAT" --min-api 30 --output "$W/dex" "$W/app.jar"
(cd "$W/dex"; zip -q -X "$W/base.apk" classes*.dex)
"$BT/zipalign" -P 16 4 "$W/base.apk" "$W/aligned.apk"
if [[ ${1:-} == --unsigned ]]; then
  mv "$W/aligned.apk" build/$artifact-unsigned.apk
  echo "Unsigned: build/$artifact-unsigned.apk"
  exit 0
fi
# Generate a local development signing identity once, outside the repository.
KEY=${NOTESDESK_KEY_DIR:-$HOME/.android/notesdesk-local}
mkdir -p "$KEY"
if [[ ! -e "$KEY/dev.p12" && ! -e "$KEY/password" ]]; then
  openssl rand -hex 32 > "$KEY/password"
  keytool -genkeypair -keystore "$KEY/dev.p12" -storetype PKCS12 -storepass:file "$KEY/password" \
    -alias notesdesk -keyalg RSA -keysize 3072 -validity 7300 -dname 'CN=NotesDesk Local' </dev/null
fi
"$BT/apksigner" sign --ks "$KEY/dev.p12" --ks-key-alias notesdesk --ks-pass "file:$KEY/password" \
  --v4-signing-enabled false --out "$W/signed.apk" "$W/aligned.apk"
"$BT/apksigner" verify --verbose "$W/signed.apk"
"$BT/zipalign" -c -P 16 4 "$W/signed.apk"
mv "$W/signed.apk" build/$artifact.apk
echo "Local build: build/$artifact.apk"
