#!/usr/bin/env sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
ANDROID_RES_JAR="${ANDROID_RES_JAR:-/data/data/com.termux/files/usr/share/aapt/android.jar}"
BOOT_JAR="${BOOT_JAR:-/data/data/com.termux/files/usr/share/java/android.jar}"
OUT="$ROOT/android/build"
rm -rf "$OUT"
mkdir -p "$OUT/classes" "$OUT/dex" "$OUT/unsigned" "$OUT/signed"
aapt package -f -M "$ROOT/android/AndroidManifest.xml" -I "$ANDROID_RES_JAR" -F "$OUT/unsigned/base.apk"
javac -source 8 -target 8 -bootclasspath "$BOOT_JAR" -d "$OUT/classes" "$ROOT/android/src/com/lifereelai/app/MainActivity.java"
dx --dex --output="$OUT/dex/classes.dex" "$OUT/classes"
(cd "$OUT/dex" && zip -q "$OUT/unsigned/base.apk" classes.dex)
KEYSTORE="$OUT/debug.keystore"
keytool -genkeypair -keystore "$KEYSTORE" -storepass android -keypass android -alias androiddebugkey -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Life Reel AI,O=Life Reel AI,C=US" >/dev/null 2>&1
zipalign -f 4 "$OUT/unsigned/base.apk" "$OUT/signed/life-reel-ai-unsigned-aligned.apk"
apksigner sign --ks "$KEYSTORE" --ks-pass pass:android --key-pass pass:android --out "$ROOT/life-reel-ai.apk" "$OUT/signed/life-reel-ai-unsigned-aligned.apk"
apksigner verify --verbose "$ROOT/life-reel-ai.apk"
aapt dump xmltree "$ROOT/life-reel-ai.apk" AndroidManifest.xml >/dev/null
echo "$ROOT/life-reel-ai.apk"
