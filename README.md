# Life Reel AI

Life Reel AI is a local web review tool for turning an old photo folder into an AI-described memory timeline.

It is designed for people who already have years of photos in folders, exports, or Google Photos Takeout archives and want to:

- scan an album folder locally,
- review photos like a life reel,
- send selected images to a cloud multimodal model,
- generate richer first-person memory descriptions,
- exclude sensitive photos before analysis,
- persist every analyzed/approved record locally,
- export approved memories as a `.memex` restore package for [Memex](https://github.com/memex-lab/memex).

The app does not upload your whole library by itself. It only sends the current image preview to the model endpoint you configure when you click analyze or enable automation.

## Features

- Folder queue: add one or more album/Takeout directories and process them in order.
- Timeline parsing: reads Google Takeout sidecar timestamps first, then parses common filename patterns, then falls back to file modified time.
- Preview conversion: uses `ffmpeg` when available to create previews for videos, HEIC/HEIF/AVIF/TIFF/RAW-like files, and PDFs.
- Sensitive-photo filtering: single delete, long-press multi-select, and per-folder expanded lists mark files as `excluded` without deleting originals.
- Parallel automation: auto mode can analyze and approve several pending photos at once, with a default concurrency of 4 and a UI clamp of 1 to 5.
- Durable records: every analyzed, approved, or excluded item is written to `data/records.json`.
- Memex export: approved records are exported as a cumulative `.memex` package.

## Quick Start

```sh
git clone https://github.com/GACN/life-reel-ai.git
cd life-reel-ai
sh run.sh
```

On Termux, use the background launcher if you want the local service to keep running while you return to the browser:

```sh
sh start_background.sh
```

Open:

```text
http://127.0.0.1:8765
```

Then:

1. Add one or more album folders.
2. Configure an OpenAI-compatible multimodal endpoint and model.
3. Add an owner hint, for example the main person or point of view to use.
4. Scan the folders.
5. Review or enable automation. The default automation concurrency is 4.
6. Exclude sensitive items before analysis.
7. Export approved memories as `.memex`.

## Model Endpoint

The backend calls:

```text
POST {base_url}/chat/completions
```

with OpenAI-compatible multimodal message content. API keys are not stored in this repository. The browser stores the key in `localStorage` for convenience; keep the app local to your own device.

## Data Files

Runtime data is intentionally ignored by Git:

- `data/state.json`: UI/config state.
- `data/records.json`: persistent memory records.
- `data/previews/`: generated image previews.
- `exports/*.memex`: generated Memex packages.

Do not commit real photo exports, records, API keys, or generated Memex packages.

## Memex Workflow

Memex currently accepts `.memex` restore packages through its backup/restore flow. Life Reel AI creates compatible packages so older photo libraries can be reviewed, narrated, and imported as timeline cards.

This is useful when a user starts using Memex after years of existing photos and wants an assisted migration path instead of manually submitting each old memory.

## Requirements

- Python 3.10+
- Optional but recommended: `ffmpeg` and `ffprobe`

No Python package dependencies are required; the server uses the standard library.

## Privacy Notes

- Original files are never deleted by the app.
- "Delete" in the UI means "exclude from upload/analysis/export."
- Only the selected/active preview is sent to the configured model endpoint.
- Review `data/records.json` before sharing exports or screenshots.

## License

MIT
