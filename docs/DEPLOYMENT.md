# Deployment Notes

## Local Backend

Life Reel AI is primarily a local app. Run:

```sh
sh run.sh
```

or:

```sh
sh start_background.sh
```

Then open `http://127.0.0.1:8765`.

## GitHub Pages

Pages can host the static `web/index.html` for a UI preview. The scan/analyze APIs will not work unless a backend is running and reachable at the same origin. For privacy reasons, the recommended setup is still local.

## Release Build

The Android APK is a wrapper for the local web UI. It does not bundle your photos, records, API keys, or model credentials.

## APK Wrapper Notes

The APK is a minimal WebView wrapper for `http://127.0.0.1:8765`. It is not a standalone backend and does not bundle Python, photos, records, or model credentials.

Validation performed for the published wrapper:

- Java source compiles with the Termux `javac + dx` toolchain.
- APK signing verifies with `apksigner`.
- Binary manifest is readable with `aapt dump xmltree`.

Known limitation: this lightweight Termux build path uses the platform `aapt` available on-device. It cannot emit some modern manifest attributes such as `android:exported`. If your Android version refuses installation, use the browser at `http://127.0.0.1:8765` after starting the backend, or rebuild the wrapper with a full Android SDK/Gradle setup.
