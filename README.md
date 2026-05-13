# Life Reel AI

Life Reel AI is a local-first photo fact extraction, timeline, and story-planning tool. It helps you scan a photo/video folder, use an OpenAI-compatible multimodal model to extract objective facts, organize those facts into a life timeline, and optionally generate an original story outline from the timeline.

The project is designed to keep private data local. The public repository contains only the app code and blank runtime data files. Do not commit real photos, generated records, API keys, logs, or story exports.

## What It Does

- **Photo Analysis**: scan a folder, preview media, exclude sensitive items, and extract objective facts.
- **Life Timeline**: organize extracted facts by time, life stage, theme, and relationship category.
- **Story Lab**: generate original story planning material from the timeline without changing the fact database.
- **Configuration**: set your own OpenAI-compatible endpoint, model name, API key, concurrency, and prompts.
- **TXT Export**: download generated story material as a plain text file.

## Privacy Model

- The app runs locally at `http://127.0.0.1:8765`.
- API keys are stored only in browser `localStorage` if you enter them in the UI.
- The repository does not include any default API provider or secret key.
- The app sends media previews only when you explicitly analyze an item or run batch analysis.
- Original files are never deleted. UI delete/exclude means “do not analyze or include in timeline.”

## Quick Start: Local Web App

```sh
git clone https://github.com/GACN/life-reel-ai.git
cd life-reel-ai
sh run.sh
```

Open:

```text
http://127.0.0.1:8765
```

On Termux or Android shell environments, you can keep it running in the background:

```sh
sh start_background.sh
```

## Basic Workflow

1. Open `Configuration`.
2. Enter your OpenAI-compatible `Base URL`, model name, and API key.
3. Adjust the objective-fact prompt if needed.
4. Open `Photo Analysis`.
5. Add a photo/video folder path.
6. Click `Scan`.
7. Delete/exclude items you do not want to analyze.
8. Click `Batch Objective Analysis` or analyze items one by one.
9. Open `Life Timeline` to inspect the organized data.
10. Open `Story Lab` to generate optional story planning material and download TXT.

## Model Requirements

The model endpoint must support:

```text
POST {base_url}/chat/completions
```

For photo analysis, the endpoint must accept OpenAI-compatible multimodal messages with `image_url` content. For Story Lab, text-only chat completion support is enough.

## Runtime Files

These files are local runtime data and should not be committed with private content:

- `data/state.json`: UI state and non-secret configuration.
- `data/records.json`: extracted fact records.
- `data/activity.log`: scan/analyze/story logs.
- `data/previews/`: generated media previews.
- `data/story_project.json`: generated story project state.
- `exports/`: TXT and package outputs.

The repository ships with empty/safe placeholder versions where needed.

## Android APK

The Release page includes an Android APK wrapper. The APK opens the local Life Reel AI web interface and provides instructions for starting the local backend. On Android, Python execution still requires a local environment such as Termux unless you deploy a separate backend.

Recommended Android flow:

1. Install Termux.
2. Clone this repository in Termux.
3. Run `sh start_background.sh`.
4. Install the APK from Releases.
5. Open the APK and configure your model endpoint.

## GitHub Pages Demo

GitHub Pages serves the static frontend for preview/documentation. Full photo scanning and model calls require the local backend because browsers cannot scan arbitrary device folders by themselves.

## Security Checklist Before Publishing Your Fork

- Remove `data/records.json` if it contains real facts.
- Remove `data/state.json` if it contains private folder paths.
- Remove generated previews, logs, and exports.
- Do not commit API keys.
- Do not commit raw photo/video archives.

## License

MIT
