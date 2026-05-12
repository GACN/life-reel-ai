#!/usr/bin/env python3
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "web"
DATA_ROOT = ROOT / "data"
STATE_PATH = DATA_ROOT / "state.json"
RECORDS_PATH = DATA_ROOT / "records.json"
OUTPUT_DIR = ROOT / "exports"

WEB_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
    ".heic", ".heif", ".avif", ".tif", ".tiff",
    ".dng", ".cr2", ".cr3", ".nef", ".arw", ".rw2", ".orf", ".raf",
}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".3gp", ".mts", ".m2ts"}
DOCUMENT_EXTS = {".pdf"}
MODEL_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
LOCK = threading.Lock()


def clamp_concurrency(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 4
    return max(1, min(5, parsed))


@dataclass
class PhotoItem:
    id: str
    path: str
    kind: str
    title: str
    album: str
    taken_at: int
    taken_at_text: str
    lat: float | None
    lng: float | None
    location_text: str
    width: int | None
    height: int | None
    status: str
    ai_comment: str
    user_comment: str
    approved_at: int | None
    packaged_at: int | None
    source_dir: str
    source_dir_index: int
    time_source: str


def ensure_dirs() -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def load_state() -> dict[str, Any]:
    ensure_dirs()
    if not STATE_PATH.exists():
        return normalize_state({
            "config": {
                "takeout_dirs": [],
                "user_id": "",
                "owner_hint": "Describe the main person, point of view, and any identity clues you want the model to use.",
                "vision_base_url": "",
                "vision_model": "",
                "auto_approve": False,
            },
            "cursor": 0,
            "items": [],
            "last_package": "",
        })
    return normalize_state(json.loads(STATE_PATH.read_text(encoding="utf-8")))


def normalize_state(state: dict[str, Any]) -> dict[str, Any]:
    config = state.setdefault("config", {})
    dirs = config.get("takeout_dirs")
    if not isinstance(dirs, list):
        dirs = []
    legacy_dir = config.get("takeout_dir")
    if isinstance(legacy_dir, str) and legacy_dir.strip() and legacy_dir.strip() not in dirs:
        dirs.append(legacy_dir.strip())
    config["takeout_dirs"] = [str(p).strip() for p in dirs if str(p).strip()]
    config.pop("takeout_dir", None)
    config.pop("earliest_link", None)
    config.pop("latest_link", None)
    config.setdefault("user_id", "")
    config.setdefault("owner_hint", "Describe the main person, point of view, and any identity clues you want the model to use.")
    config.setdefault("vision_base_url", "")
    config.setdefault("vision_model", "")
    config.setdefault("auto_approve", False)
    config["concurrency"] = clamp_concurrency(config.get("concurrency", 4))
    state.setdefault("cursor", 0)
    state.setdefault("items", [])
    state.setdefault("last_package", "")
    return state


def save_state(state: dict[str, Any]) -> None:
    ensure_dirs()
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def load_records() -> dict[str, dict[str, Any]]:
    ensure_dirs()
    if not RECORDS_PATH.exists():
        return {}
    try:
        data = json.loads(RECORDS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            records = data.get("records", {})
            if isinstance(records, dict):
                return {str(k): dict(v) for k, v in records.items() if isinstance(v, dict)}
        return {}
    except Exception:
        return {}


def save_records(records: dict[str, dict[str, Any]]) -> None:
    ensure_dirs()
    payload = {
        "schema": 1,
        "updated_at": int(time.time()),
        "records": records,
    }
    tmp = RECORDS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(RECORDS_PATH)


def item_to_record(item: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    keys = [
        "id", "path", "kind", "title", "album", "taken_at", "taken_at_text",
        "lat", "lng", "location_text", "width", "height", "status",
        "ai_comment", "user_comment", "approved_at", "packaged_at",
        "source_dir", "source_dir_index", "time_source",
    ]
    record = {key: item.get(key) for key in keys}
    record["updated_at"] = int(time.time())
    if extra:
        record.update(extra)
    return record


def upsert_record(item: dict[str, Any], extra: dict[str, Any] | None = None) -> None:
    record_id = item.get("id")
    if not record_id:
        return
    records = load_records()
    previous = records.get(record_id, {})
    merged = {**previous, **item_to_record(item, extra)}
    records[record_id] = merged
    save_records(records)


def sync_records_from_state(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    records = load_records()
    changed = False
    for item in state.get("items", []):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item.get("ai_comment") or item.get("user_comment") or item.get("status") in {"approved", "excluded"}:
            previous = records.get(item["id"], {})
            records[item["id"]] = {**previous, **item_to_record(item)}
            changed = True
    if changed:
        save_records(records)
    return records


def merge_record_into_state_item(state: dict[str, Any], record: dict[str, Any]) -> None:
    record_id = record.get("id")
    if not record_id:
        return
    for item in state.get("items", []):
        if item.get("id") == record_id:
            for key in ("status", "ai_comment", "user_comment", "approved_at", "packaged_at"):
                if key in record:
                    item[key] = record[key]
            return


def json_response(handler: BaseHTTPRequestHandler, payload: Any, status: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
        return


def read_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    size = int(handler.headers.get("Content-Length", "0") or "0")
    if size <= 0:
        return {}
    return json.loads(handler.rfile.read(size).decode("utf-8"))


def item_id(path: Path) -> str:
    h = hashlib.sha256()
    h.update(str(path).encode("utf-8", errors="ignore"))
    try:
        st = path.stat()
        h.update(str(st.st_size).encode())
        h.update(str(int(st.st_mtime)).encode())
    except OSError:
        pass
    return h.hexdigest()[:20]


def sidecar_candidates(path: Path) -> list[Path]:
    exact = [path.with_name(path.name + ".json"), path.with_suffix(".json")]
    found = [p for p in exact if p.exists()]
    if found:
        return found
    return sorted(path.parent.glob(path.name[:46] + "*.json"))[:3]


def read_sidecar(path: Path) -> dict[str, Any]:
    for candidate in sidecar_candidates(path):
        try:
            return json.loads(candidate.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


def plausible_datetime(dt: datetime) -> bool:
    return 1990 <= dt.year <= datetime.now().year + 1


def parse_datetime_from_filename(path: Path) -> datetime | None:
    name = path.stem
    candidates: list[tuple[int, int, int, int, int, int]] = []
    patterns = [
        # IMG_20170618_145533, PXL_20231201_083522123, 20231201-083522
        r"(?<!\d)(20\d{2}|19\d{2})([01]\d)([0-3]\d)[_\-\sT\.]*([0-2]\d)([0-5]\d)([0-5]\d)(?:\d{1,6})?(?!\d)",
        # 2017-06-18 14-55-33, 2017.06.18_14.55.33
        r"(?<!\d)(20\d{2}|19\d{2})[-_\. ]([01]?\d)[-_\. ]([0-3]?\d)[T _\-.]+([0-2]?\d)[-_\. ]([0-5]?\d)[-_\. ]([0-5]?\d)(?!\d)",
        # 20170618 only
        r"(?<!\d)(20\d{2}|19\d{2})([01]\d)([0-3]\d)(?!\d)",
        # 2017-06-18 only
        r"(?<!\d)(20\d{2}|19\d{2})[-_\. ]([01]?\d)[-_\. ]([0-3]?\d)(?!\d)",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, name):
            parts = [int(p) for p in match.groups()]
            while len(parts) < 6:
                parts.append(0)
            candidates.append(tuple(parts[:6]))
    for parts in candidates:
        try:
            dt = datetime(*parts)
            if plausible_datetime(dt):
                return dt
        except ValueError:
            continue

    # Some Android/social apps include Unix timestamps in seconds or ms.
    for match in re.finditer(r"(?<!\d)(1[3-9]\d{8}|2\d{9}|1[3-9]\d{11}|2\d{12})(?!\d)", name):
        raw = match.group(1)
        try:
            ts = int(raw)
            if len(raw) >= 13:
                ts = ts // 1000
            dt = datetime.fromtimestamp(ts)
            if plausible_datetime(dt):
                return dt
        except Exception:
            continue
    return None


def parse_taken_time(path: Path, sidecar: dict[str, Any]) -> tuple[datetime, str]:
    for key in ("photoTakenTime", "creationTime"):
        value = sidecar.get(key)
        if isinstance(value, dict) and value.get("timestamp"):
            try:
                dt = datetime.fromtimestamp(int(value["timestamp"]))
                if plausible_datetime(dt):
                    return dt, f"takeout:{key}"
            except Exception:
                pass
    filename_dt = parse_datetime_from_filename(path)
    if filename_dt is not None:
        return filename_dt, "filename"
    stat_dt = datetime.fromtimestamp(path.stat().st_mtime)
    return stat_dt, "file_mtime"


def parse_geo(sidecar: dict[str, Any]) -> tuple[float | None, float | None, str]:
    for key in ("geoDataExif", "geoData"):
        value = sidecar.get(key)
        if not isinstance(value, dict):
            continue
        lat = value.get("latitude")
        lng = value.get("longitude")
        if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
            if abs(lat) > 0.000001 or abs(lng) > 0.000001:
                return float(lat), float(lng), f"{lat:.6f}, {lng:.6f}"
    return None, None, ""


def ffprobe_dimensions(path: Path) -> tuple[int | None, int | None]:
    if shutil.which("ffprobe") is None:
        return None, None
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "json",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            text=True,
        )
        data = json.loads(result.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
        return stream.get("width"), stream.get("height")
    except Exception:
        return None, None


def scan_one_dir(takeout_dir: str, source_dir_index: int, old_by_id: dict[str, dict[str, Any]]) -> list[PhotoItem]:
    root = Path(takeout_dir).expanduser()
    if not root.exists():
        raise ValueError(f"目录不存在: {root}")
    items: list[PhotoItem] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        lower = path.name.lower()
        if lower.endswith(".json") or ".trashed" in lower:
            continue
        ext = path.suffix.lower()
        mime, _ = mimetypes.guess_type(str(path))
        if ext in IMAGE_EXTS or (mime and mime.startswith("image/")):
            kind = "image"
        elif ext in VIDEO_EXTS or (mime and mime.startswith("video/")):
            kind = "video"
        elif ext in DOCUMENT_EXTS or mime == "application/pdf":
            kind = "document"
        else:
            continue
        sidecar = read_sidecar(path)
        dt, time_source = parse_taken_time(path, sidecar)
        lat, lng, location = parse_geo(sidecar)
        width, height = ffprobe_dimensions(path)
        pid = item_id(path)
        old = old_by_id.get(pid, {})
        old_status = old.get("status", "pending")
        items.append(
            PhotoItem(
                id=pid,
                path=str(path),
                kind=kind,
                title=path.name,
                album=path.parent.name,
                taken_at=int(dt.timestamp()),
                taken_at_text=dt.strftime("%Y-%m-%d %H:%M:%S"),
                lat=lat,
                lng=lng,
                location_text=location,
                width=width,
                height=height,
                status=old_status,
                ai_comment=old.get("ai_comment", ""),
                user_comment=old.get("user_comment", ""),
                approved_at=old.get("approved_at"),
                packaged_at=old.get("packaged_at"),
                source_dir=str(root),
                source_dir_index=source_dir_index,
                time_source=old.get("time_source", time_source),
            )
        )
    return items


def scan_photos(takeout_dirs: list[str], old_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = load_records()
    old_by_id = {item["id"]: item for item in old_items}
    for record_id, record in records.items():
        if record.get("status") == "excluded":
            old_by_id[record_id] = {**old_by_id.get(record_id, {}), **record}
    items: list[PhotoItem] = []
    for index, takeout_dir in enumerate(takeout_dirs):
        if str(takeout_dir).strip():
            items.extend(scan_one_dir(str(takeout_dir).strip(), index, old_by_id))
    items.sort(key=lambda x: (x.source_dir_index, x.taken_at, x.path))
    return [asdict(item) for item in items]


def media_preview_path(item: dict[str, Any]) -> Path:
    path = Path(item["path"])
    ext = path.suffix.lower()
    if item["kind"] == "image" and ext in WEB_IMAGE_EXTS:
        return path
    preview_dir = DATA_ROOT / "previews"
    preview_dir.mkdir(parents=True, exist_ok=True)
    preview = preview_dir / f"{item['id']}.jpg"
    if preview.exists():
        return preview
    if shutil.which("ffmpeg") is None:
        return path
    if item["kind"] in {"image", "document"}:
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(preview),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return preview if preview.exists() else path
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            "1",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(preview),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return preview if preview.exists() else path


def image_data_url(path: Path) -> str:
    if path.suffix.lower() not in MODEL_IMAGE_EXTS:
        raise ValueError(f"当前格式不能作为图片发给视觉模型: {path.suffix}")
    data = path.read_bytes()
    mime, _ = mimetypes.guess_type(str(path))
    mime = mime or "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def fallback_comment(item: dict[str, Any], config: dict[str, Any]) -> str:
    year = datetime.fromtimestamp(item["taken_at"]).year
    loc = f" 在 {item['location_text']}" if item.get("location_text") else ""
    owner = config.get("owner_hint") or "我"
    return (
        f"{year} 年的一张回忆。时间是 {item['taken_at_text']}{loc}，"
        f"来自相册「{item['album']}」。请结合画面确认：这里可能记录了当时的我、身边的人、环境和正在发生的事。"
        f"人物线索：{owner}"
    )


def call_vision_model(item: dict[str, Any], config: dict[str, Any], api_key: str) -> str:
    base_url = (config.get("vision_base_url") or "").rstrip("/")
    model = config.get("vision_model") or ""
    if not base_url or not model or not api_key:
        return fallback_comment(item, config)
    preview = media_preview_path(item)
    if preview.suffix.lower() not in MODEL_IMAGE_EXTS:
        return fallback_comment(item, config)
    prompt = (
        "你是私人相册整理助手。请用中文为这张照片写一条像朋友圈/回忆卡片一样的记录，"
        "语气要像我自己回头看这张照片时写下来的，不要像机器标签。"
        "要求：1. 不要编造具体人名；2. 根据画面判断场景、人物关系、情绪、可能在做什么；"
        "3. 如果用户线索说明了本人外貌或拍摄视角，可以谨慎写成可能是我本人；4. 结合已知时间、文件名、相册名、GPS；"
        "5. 比普通标题更详细一点，像看图说话，但别夸张编故事；6. 输出 1 段自然评论，120 到 220 字。\n"
        f"用户线索：{config.get('owner_hint')}\n"
        f"拍摄时间：{item['taken_at_text']}\n"
        f"时间来源：{item.get('time_source') or 'unknown'}\n"
        f"文件名：{item.get('title')}\n"
        f"相册：{item['album']}\n"
        f"GPS：{item.get('location_text') or '无'}\n"
    )
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_data_url(preview)}},
                ],
            }
        ],
        "max_tokens": 520,
    }
    request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        return fallback_comment(item, config) + f"\n\n[模型调用失败，已用保守评论：{exc}]"


def yaml_scalar(value: Any, indent: int = 0) -> str:
    pad = " " * indent
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if "\n" in text:
        return "|\n" + "\n".join(pad + "  " + line for line in text.splitlines())
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump_yaml(data: Any, indent: int = 0) -> str:
    pad = " " * indent
    if isinstance(data, dict):
        lines = []
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                lines.append(f"{pad}{key}:")
                lines.append(dump_yaml(value, indent + 2))
            else:
                lines.append(f"{pad}{key}: {yaml_scalar(value, indent)}")
        return "\n".join(lines)
    if isinstance(data, list):
        if not data:
            return f"{pad}[]"
        lines = []
        for value in data:
            if isinstance(value, (dict, list)):
                lines.append(f"{pad}-")
                lines.append(dump_yaml(value, indent + 2))
            else:
                lines.append(f"{pad}- {yaml_scalar(value, indent)}")
        return "\n".join(lines)
    return f"{pad}{yaml_scalar(data, indent)}"


def safe_name(text: str, limit: int = 48) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in text)
    return (cleaned.strip("_") or "photo")[:limit]


def append_fact(path: Path, ts_id: int, item: dict[str, Any], content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    dt = datetime.fromtimestamp(item["taken_at"])
    entry = f'## <id:ts_{ts_id}> {dt.strftime("%H:%M:%S")} "{{}}"\n\n{content}\n'
    if path.exists() and path.read_text(encoding="utf-8").strip():
        with path.open("a", encoding="utf-8") as f:
            f.write("\n" + entry)
    else:
        path.write_text(entry, encoding="utf-8")


def build_package(state: dict[str, Any], only_unpacked: bool) -> str:
    user_id = state["config"].get("user_id") or "GooglePhotos"
    records = sync_records_from_state(state)
    approved = [i for i in records.values() if i.get("status") == "approved" and not i.get("excluded_at")]
    # Memex restore writes daily Fact files by date. To avoid a later chunk
    # replacing an earlier chunk from the same day, every export is a cumulative
    # snapshot of all approved items so far. The UI still feels incremental
    # because scanning/review state continues from where the user paused.
    _ = only_unpacked
    if not approved:
        raise ValueError("没有可打包的已确认照片")

    tmp = Path(tempfile.mkdtemp(prefix="memex_review_pkg_"))
    try:
        root = tmp / "package"
        assets = root / "workspace" / "Facts" / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        (root / "settings.json").write_text(
            json.dumps({"user_id": user_id}, ensure_ascii=False),
            encoding="utf-8",
        )

        day_counts: dict[str, int] = {}
        packaged_time = int(time.time())
        for item in sorted(approved, key=lambda x: (x["taken_at"], x["path"])):
            dt = datetime.fromtimestamp(item["taken_at"])
            day_key = dt.strftime("%Y/%m/%d")
            ts_id = day_counts.get(day_key, 0) + 1
            day_counts[day_key] = ts_id
            year, month, day = dt.strftime("%Y"), dt.strftime("%m"), dt.strftime("%d")

            preview = media_preview_path(item)
            image_names: list[str] = []
            if preview.suffix.lower() in WEB_IMAGE_EXTS | MODEL_IMAGE_EXTS:
                ext = preview.suffix.lower().lstrip(".") or "jpg"
                asset_name = f"img_{dt.strftime('%Y%m%d')}_ts_{ts_id}_no_1_{safe_name(Path(item['path']).stem)}.{ext}"
                shutil.copy2(preview, assets / asset_name)
                image_names.append(asset_name)

            comment = item.get("user_comment") or item.get("ai_comment") or fallback_comment(item, state["config"])
            gps = f"\nGPS: {item['location_text']}" if item.get("location_text") else ""
            source = f"\n原始文件: {item['path']}"
            image_markdown = f"\n\n![image](fs://{image_names[0]})" if image_names else ""
            content = f"{comment}{image_markdown}\n\n相册: {item['album']}{gps}{source}"
            fact_id = f"{year}/{month}/{day}.md#ts_{ts_id}"
            append_fact(root / "workspace" / "Facts" / year / month / f"{day}.md", ts_id, item, content)

            card = {
                "fact_id": fact_id,
                "timestamp": int(item["taken_at"]),
                "status": "completed",
                "tags": ["Life Reel AI", "AI Memory", str(dt.year)],
                "ui_configs": [
                    {
                        "template_id": "classic_card",
                        "data": {
                            "content": comment,
                            "images": [f"fs://{name}" for name in image_names],
                            "tags": ["Life Reel AI", str(dt.year)],
                        },
                    }
                ],
                "title": f"{dt.strftime('%Y-%m-%d')} {item['album']}",
                **({"user_fixed_location": {"lat": item["lat"], "lng": item["lng"]}} if item.get("lat") is not None and item.get("lng") is not None else {}),
            }
            card_path = root / "workspace" / "Cards" / year / month / f"{day}_ts_{ts_id}.yaml"
            card_path.parent.mkdir(parents=True, exist_ok=True)
            card_path.write_text(dump_yaml(card) + "\n", encoding="utf-8")
            item["packaged_at"] = packaged_time
            records[item["id"]] = {**item, "packaged_at": packaged_time, "updated_at": packaged_time}
            merge_record_into_state_item(state, records[item["id"]])

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output = OUTPUT_DIR / f"memex_google_photos_reviewed_{stamp}.memex"
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in root.rglob("*"):
                if path.is_file():
                    zf.write(path, path.relative_to(root).as_posix())
        state["last_package"] = str(output)
        save_records(records)
        save_state(state)
        return str(output)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def apply_analysis_result(record_id: str, comment: str, auto_approve: bool) -> bool:
    with LOCK:
        state = load_state()
        item = next((i for i in state["items"] if i.get("id") == record_id), None)
        if not item or item.get("status") == "excluded":
            return False
        item["ai_comment"] = comment
        if auto_approve and item.get("status") == "pending":
            item["status"] = "approved"
            item["approved_at"] = int(time.time())
            item["user_comment"] = item.get("user_comment") or comment
        upsert_record(item, {"event": "analyze_batch"})
        save_state(state)
        return True


def analyze_batch(payload: dict[str, Any]) -> dict[str, Any]:
    ids = payload.get("ids")
    if isinstance(ids, str):
        ids = [ids]
    if not isinstance(ids, list):
        ids = []
    requested_ids = [str(value) for value in ids if str(value).strip()]
    if not requested_ids:
        raise ValueError("没有可分析的照片")

    api_key = payload.get("api_key") or os.environ.get("OPENAI_API_KEY", "")
    concurrency = clamp_concurrency(payload.get("concurrency", 4))
    auto_approve = bool(payload.get("auto_approve", True))

    with LOCK:
        state = load_state()
        state["config"]["concurrency"] = concurrency
        state["config"]["auto_approve"] = bool(state["config"].get("auto_approve") or auto_approve)
        save_state(state)
        by_id = {item.get("id"): item for item in state.get("items", [])}
        jobs = [
            (record_id, dict(by_id[record_id]), dict(state["config"]))
            for record_id in requested_ids
            if record_id in by_id and by_id[record_id].get("status") == "pending"
        ]

    if not jobs:
        with LOCK:
            return {"changed": 0, "results": [], "state": load_state()}

    results: list[dict[str, Any]] = []
    max_workers = min(concurrency, len(jobs))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(call_vision_model, item, config, api_key): record_id
            for record_id, item, config in jobs
        }
        for future in as_completed(future_map):
            record_id = future_map[future]
            try:
                comment = future.result()
                applied = apply_analysis_result(record_id, comment, auto_approve)
                results.append({"id": record_id, "ok": True, "applied": applied, "comment": comment})
            except Exception as exc:
                results.append({"id": record_id, "ok": False, "error": str(exc)})

    with LOCK:
        return {"changed": sum(1 for result in results if result.get("applied")), "results": results, "state": load_state()}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        file_path = WEB_ROOT / ("index.html" if parsed.path == "/" else parsed.path.lstrip("/"))
        if not file_path.exists() or not file_path.is_file():
            self.send_error(404)
            return
        mime, _ = mimetypes.guess_type(str(file_path))
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(file_path.stat().st_size))
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/state":
            with LOCK:
                json_response(self, load_state())
            return
        if parsed.path == "/api/media":
            qs = urllib.parse.parse_qs(parsed.query)
            item_id_value = (qs.get("id") or [""])[0]
            with LOCK:
                state = load_state()
                item = next((i for i in state["items"] if i["id"] == item_id_value), None)
            if not item:
                self.send_error(404)
                return
            path = media_preview_path(item)
            mime, _ = mimetypes.guess_type(str(path))
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.end_headers()
            try:
                with path.open("rb") as f:
                    shutil.copyfileobj(f, self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                return
            return
        file_path = WEB_ROOT / ("index.html" if parsed.path == "/" else parsed.path.lstrip("/"))
        if not file_path.exists() or not file_path.is_file():
            self.send_error(404)
            return
        mime, _ = mimetypes.guess_type(str(file_path))
        body = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        try:
            payload = read_body(self)
            if self.path == "/api/analyze_batch":
                json_response(self, analyze_batch(payload))
                return
            with LOCK:
                state = load_state()
                if self.path == "/api/config":
                    state["config"].update(payload)
                    state = normalize_state(state)
                    save_state(state)
                    json_response(self, state)
                    return
                if self.path == "/api/scan":
                    state["config"].update(payload)
                    state = normalize_state(state)
                    state["items"] = scan_photos(state["config"].get("takeout_dirs", []), state["items"])
                    save_state(state)
                    json_response(self, state)
                    return
                if self.path == "/api/update":
                    pid = payload.get("id")
                    for item in state["items"]:
                        if item["id"] == pid:
                            for key in ("status", "ai_comment", "user_comment"):
                                if key in payload:
                                    item[key] = payload[key]
                            if item["status"] == "approved" and not item.get("approved_at"):
                                item["approved_at"] = int(time.time())
                            upsert_record(item, {"event": "update"})
                            break
                    save_state(state)
                    json_response(self, state)
                    return
                if self.path == "/api/exclude":
                    ids = payload.get("ids")
                    if isinstance(ids, str):
                        ids = [ids]
                    if not isinstance(ids, list):
                        ids = []
                    now = int(time.time())
                    changed = 0
                    for item in state["items"]:
                        if item.get("id") in ids:
                            item["status"] = "excluded"
                            item["excluded_at"] = now
                            upsert_record(item, {"event": "exclude", "excluded_at": now})
                            changed += 1
                    save_state(state)
                    json_response(self, {"changed": changed, "state": state})
                    return
                if self.path == "/api/analyze":
                    pid = payload.get("id")
                    api_key = payload.get("api_key") or os.environ.get("OPENAI_API_KEY", "")
                    item = next((i for i in state["items"] if i["id"] == pid), None)
                    if not item:
                        raise ValueError("照片不存在")
                    comment = call_vision_model(item, state["config"], api_key)
                    item["ai_comment"] = comment
                    if state["config"].get("auto_approve"):
                        item["status"] = "approved"
                        item["approved_at"] = int(time.time())
                        item["user_comment"] = item.get("user_comment") or comment
                    upsert_record(item, {"event": "analyze"})
                    save_state(state)
                    json_response(self, {"comment": comment, "state": state})
                    return
                if self.path == "/api/package":
                    output = build_package(state, bool(payload.get("only_unpacked", False)))
                    json_response(self, {"output": output, "state": load_state()})
                    return
            self.send_error(404)
        except Exception as exc:
            json_response(self, {"error": str(exc)}, status=500)


def main() -> int:
    ensure_dirs()
    host = "127.0.0.1"
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Life Reel AI running: http://{host}:{port}")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
