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
