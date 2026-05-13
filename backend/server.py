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
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "web"
DATA_ROOT = ROOT / "data"
STATE_PATH = DATA_ROOT / "state.json"
RECORDS_PATH = DATA_ROOT / "records.json"
OUTPUT_DIR = Path(os.environ.get("LIFE_REEL_OUTPUT_DIR", str(ROOT / "exports")))
LOG_PATH = DATA_ROOT / "activity.log"
STORY_PATH = DATA_ROOT / "story_project.json"
STORY_TXT_PATH = OUTPUT_DIR / "life_story_project.txt"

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


def append_log(message: str, event: str = "info") -> None:
    ensure_dirs_basic()
    line = json.dumps({
        "ts": int(time.time()),
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": event,
        "message": message,
    }, ensure_ascii=False)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def read_logs(limit: int = 120) -> list[dict[str, Any]]:
    if not LOG_PATH.exists():
        return []
    lines = LOG_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]
    logs = []
    for line in lines:
        try:
            logs.append(json.loads(line))
        except Exception:
            logs.append({"time": "", "event": "raw", "message": line})
    return logs


def ensure_dirs_basic() -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)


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
    ensure_dirs_basic()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    ensure_missing_preview()


def load_state() -> dict[str, Any]:
    ensure_dirs()
    if not STATE_PATH.exists():
        return normalize_state({
            "config": {
                "takeout_dirs": [],
                "user_id": "",
                "owner_hint": "The main person is the owner of this local media library. Avoid guessing real names.",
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
    config.setdefault("owner_hint", "The main person is the owner of this local media library. Avoid guessing real names.")
    config.setdefault("vision_base_url", "")
    config.setdefault("vision_model", "")
    config.setdefault("analysis_prompt", (
        "你是私人影像事实采集员。只描述照片或视频画面中能看见、能从文件名/相册/GPS合理推出的客观事实。"
        "不要写主观情绪、人生感悟、文学化表达或虚构剧情。输出中文，按以下结构写："
        "时间、地点、人物、动作、物体/环境、证据、不确定性。无法确认就写不确定。"
    ))
    config.setdefault("timeline_prompt", (
        "把新增相册解析结果整理成个人时间线。按真实拍摄时间排序，"
        "识别我与其他人物的关系、地点、事件主题和可合并的重复记忆。"
    ))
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
        "source_dir", "source_dir_index", "time_source", "objective_facts",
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


def parse_album_year(text: str) -> int | None:
    for match in re.finditer(r"(?:Photos from |相册|album[^0-9]*)(19\d{2}|20\d{2})|(?<!\d)(19\d{2}|20\d{2})(?!\d)", text, re.I):
        year = int(next(group for group in match.groups() if group))
        if 1990 <= year <= datetime.now().year + 1:
            return year
    return None


def parse_datetime_from_filename_with_album(path: Path, album: str = "") -> tuple[datetime | None, str]:
    full = parse_datetime_from_filename(path)
    if full is not None:
        return full, "filename"

    album_year = parse_album_year(f"{album} {path.parent.name} {path}")
    if album_year is None:
        return None, ""

    name = path.stem
    partial_patterns = [
        # V80216-155312, V80217_153513: use album year and MMDD-HHMMSS.
        r"(?<!\d)(?:[A-Za-z]+)?(?:\d)?([01]\d)([0-3]\d)[_\-\sT\.]+([0-2]\d)([0-5]\d)([0-5]\d)(?!\d)",
        # 0220-212707: MMDD-HHMMSS.
        r"(?<!\d)([01]\d)([0-3]\d)[_\-\sT\.]+([0-2]\d)([0-5]\d)([0-5]\d)(?!\d)",
        # 2018-02-16 style without time is covered above; this catches MMDD only.
        r"(?<!\d)([01]\d)([0-3]\d)(?!\d)",
    ]
    for pattern in partial_patterns:
        for match in re.finditer(pattern, name):
            parts = [int(p) for p in match.groups()]
            while len(parts) < 5:
                parts.append(0)
            month, day, hour, minute, second = parts[:5]
            try:
                dt = datetime(album_year, month, day, hour, minute, second)
                if plausible_datetime(dt):
                    return dt, "filename+album_year"
            except ValueError:
                continue

    try:
        return datetime(album_year, 1, 1, 12, 0, 0), "album_year_estimate"
    except ValueError:
        return None, ""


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
    filename_dt, filename_source = parse_datetime_from_filename_with_album(path, path.parent.name)
    if filename_dt is not None:
        return filename_dt, filename_source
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
    start = time.time()
    append_log(f"开始扫描目录：{root}", "scan")
    items: list[PhotoItem] = []
    seen_files = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        seen_files += 1
        if seen_files % 500 == 0:
            append_log(f"扫描中：{root}，已检查 {seen_files} 个文件，识别媒体 {len(items)} 个", "scan")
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
                time_source=time_source,
            )
        )
    append_log(f"完成扫描目录：{root}，检查 {seen_files} 个文件，识别媒体 {len(items)} 个，用时 {time.time() - start:.1f}s", "scan")
    return items


def scan_photos(takeout_dirs: list[str], old_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    start = time.time()
    append_log(f"开始扫描 {len([d for d in takeout_dirs if str(d).strip()])} 个目录", "scan")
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
    append_log(f"扫描结束：合计媒体 {len(items)} 个，用时 {time.time() - start:.1f}s", "scan")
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
    if not path.exists():
        return DATA_ROOT / "missing-preview.svg"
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


def ensure_missing_preview() -> None:
    placeholder = DATA_ROOT / "missing-preview.svg"
    if placeholder.exists():
        return
    placeholder.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480" viewBox="0 0 640 480">'
        '<rect width="640" height="480" fill="#eef0ec"/>'
        '<rect x="160" y="140" width="320" height="200" rx="8" fill="#ffffff" stroke="#cdd3cb"/>'
        '<circle cx="242" cy="210" r="34" fill="#d9e3d9"/>'
        '<path d="M190 308l82-78 64 58 38-36 76 56z" fill="#c6d2c8"/>'
        '<text x="320" y="382" text-anchor="middle" font-family="system-ui, sans-serif" font-size="24" fill="#62645f">原始媒体不在当前目录</text>'
        '</svg>',
        encoding="utf-8",
    )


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
        f"时间：{item['taken_at_text']}。\n"
        f"地点：{item['location_text'] or '未识别'}。\n"
        f"人物：{owner}；画面中的其他人物需要人工或模型进一步确认。\n"
        f"动作：未完成视觉识别，暂只能确认这是 {year} 年来自相册「{item['album']}」的媒体文件。\n"
        f"物体/环境：文件名 {item.get('title') or '未知'}，类型 {item.get('kind') or '未知'}。\n"
        f"证据：时间来源 {item.get('time_source') or 'unknown'}，原始路径 {item.get('path') or '未知'}{loc}。\n"
        f"不确定性：模型未给出画面级分析，以上为元数据事实。"
    )


def clean_comment(text: str) -> str:
    text = re.sub(r"\n\n\[模型调用失败[\s\S]*$", "", text or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def corrected_item_time(item: dict[str, Any]) -> tuple[int, str, str, bool]:
    raw_text = str(item.get("taken_at_text") or "")
    raw_ts = item.get("taken_at")
    needs_fix = raw_text.startswith("1980-01-01")
    if not needs_fix:
        try:
            dt = datetime.fromtimestamp(int(raw_ts))
            if plausible_datetime(dt):
                return int(dt.timestamp()), dt.strftime("%Y-%m-%d %H:%M:%S"), item.get("time_source") or "existing", False
        except Exception:
            needs_fix = True

    path = Path(str(item.get("path") or item.get("title") or ""))
    dt, source = parse_datetime_from_filename_with_album(path, str(item.get("album") or ""))
    if dt is not None:
        return int(dt.timestamp()), dt.strftime("%Y-%m-%d %H:%M:%S"), source, True

    try:
        ts = int(raw_ts)
        dt = datetime.fromtimestamp(ts)
        return ts, dt.strftime("%Y-%m-%d %H:%M:%S"), item.get("time_source") or "existing", False
    except Exception:
        dt = datetime.now()
        return int(dt.timestamp()), dt.strftime("%Y-%m-%d %H:%M:%S"), "unknown", True


def merge_timeline_items(state: dict[str, Any]) -> list[dict[str, Any]]:
    records = load_records()
    merged: dict[str, dict[str, Any]] = {}
    for item in state.get("items", []):
        if isinstance(item, dict) and item.get("id"):
            merged[str(item["id"])] = dict(item)
    for record_id, record in records.items():
        if isinstance(record, dict):
            merged[str(record_id)] = {**merged.get(str(record_id), {}), **record, "id": str(record_id)}
    return list(merged.values())


PEOPLE_RULES: list[tuple[str, str, str, list[str]]] = [
    ("classmates", "同学/校园伙伴", "照片里常和我处在校园、活动或学习场景，按语义推断为同学或校园伙伴。", ["同学", "同伴", "校园", "班级", "运动会", "社团"]),
    ("friends", "朋友", "评论里出现朋友、一起玩、聚会或同行线索。", ["朋友", "一起", "聚会", "同行", "玩"]),
    ("teachers", "老师/指导者", "出现老师、课堂、指导或教学场景。", ["老师", "教师", "课堂", "指导", "上课"]),
    ("roommates", "室友/住处伙伴", "出现在宿舍、房间或寝室语境里，推断为生活空间里的近距离关系。", ["宿舍", "寝室", "室友"]),
    ("family", "家人/亲戚", "出现家人、亲戚、爸妈或春节团聚线索。", ["家人", "亲戚", "妈妈", "爸爸", "爸妈", "春节", "过年"]),
    ("children", "孩子/晚辈", "画面或评论里有孩子、小朋友、游乐设施等线索。", ["孩子", "小朋友", "儿童", "晚辈", "游乐园"]),
    ("colleagues", "同事/工作关系", "出现同事、工作、公司或业务场景。", ["同事", "工作", "公司", "客户"]),
    ("strangers", "路人/公共场景人物", "有人物但没有稳定关系线索，按公共场景人物处理。", ["路人", "人群", "游客", "观众"]),
]

THEME_RULES: list[tuple[str, str, list[str]]] = [
    ("campus", "校园", ["campus", "学校", "校园", "宿舍", "教室", "运动会", "食堂"]),
    ("textile", "纺织/专业", ["纺", "织", "面料", "织样机", "实验室", "大赛", "设备", "机器"]),
    ("travel", "出行", ["景区", "动物园", "游乐园", "旅行", "车站", "路上", "逛"]),
    ("family", "家庭", ["家人", "亲戚", "春节", "过年", "孩子", "小朋友"]),
    ("work", "工作", ["工作", "公司", "客户", "会议", "项目"]),
    ("room", "房间/独处", ["房间", "桌上", "床", "宿舍", "模型", "乐高"]),
    ("food", "饮食", ["吃", "饭", "餐", "奶茶", "食堂"]),
    ("night", "夜晚", ["晚上", "夜", "全黑", "灯光"]),
]


def infer_people_and_themes(item: dict[str, Any], summary: str) -> tuple[list[dict[str, Any]], list[str], str]:
    text = " ".join([summary, str(item.get("title") or ""), str(item.get("album") or ""), str(item.get("location_text") or "")])
    people = [{"id": "me", "name": "Owner", "role": "Main timeline person", "confidence": 1.0}]
    for pid, name, reason, keywords in PEOPLE_RULES:
        if any(keyword in text for keyword in keywords):
            people.append({"id": pid, "name": name, "role": reason, "confidence": 0.62})
    if len(people) == 1 and any(keyword in text for keyword in ["我", "自己", "自拍", "随手拍", "记录"]):
        people.append({"id": "self", "name": "Solo owner", "role": "No clear other-person signal; grouped as solo or personal-interest timeline.", "confidence": 0.55})

    themes = [label for _tid, label, keywords in THEME_RULES if any(keyword in text for keyword in keywords)]
    if not themes:
        themes = ["日常"]

    location = str(item.get("location_text") or "")
    if not location:
        if "campus" in text:
            location = "Campus (text inferred)"
        elif any(keyword in text for keyword in ["宿舍", "寝室", "房间"]):
            location = "住处/宿舍（文本推断）"
        elif "动物园" in text:
            location = "动物园/景区（文本推断）"
        elif "游乐园" in text:
            location = "游乐园（文本推断）"
        elif any(keyword in text for keyword in ["学校", "校园", "教室"]):
            location = "校园（文本推断）"
    return people, themes, location


def season_for_year(year: int) -> tuple[str, str, str]:
    if year <= 2016:
        return "s1", "Season 1 2014-2016", "Early memories and scattered everyday records"
    if year <= 2019:
        return "s2", "Season 2 2017-2019", "Education, peers, interests, and early adulthood"
    if year <= 2022:
        return "s3", "Season 3 2020-2022", "Transitions, routines, and shifting life focus"
    return "s4", "Season 4 2023-present", "Current life, projects, and new memories"


def event_title(summary: str, item: dict[str, Any]) -> str:
    if summary:
        sentence = re.split(r"[。！？!?]", summary, maxsplit=1)[0].strip()
        if 6 <= len(sentence) <= 38:
            return sentence
        if len(sentence) > 38:
            return sentence[:36] + "..."
    return str(item.get("title") or "一段记忆")


def build_life_timeline(state: dict[str, Any]) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    fixed_time_count = 0
    for item in merge_timeline_items(state):
        if item.get("status") == "excluded":
            continue
        summary = clean_comment(item.get("objective_facts") or item.get("user_comment") or item.get("ai_comment") or "")
        if not summary and item.get("status") not in {"approved", "skipped"}:
            continue
        taken_at, taken_at_text, time_source, fixed_time = corrected_item_time(item)
        fixed_time_count += 1 if fixed_time else 0
        dt = datetime.fromtimestamp(taken_at)
        sid, slabel, sdesc = season_for_year(dt.year)
        people, themes, location = infer_people_and_themes(item, summary)
        event = {
            "id": item.get("id"),
            "title": event_title(summary, item),
            "summary": summary or fallback_comment(item, state.get("config", {})),
            "taken_at": taken_at,
            "taken_at_text": taken_at_text,
            "year": dt.year,
            "month": dt.month,
            "season_id": sid,
            "season": slabel,
            "season_desc": sdesc,
            "album": item.get("album") or "",
            "kind": item.get("kind") or "",
            "status": item.get("status") or "unknown",
            "path": item.get("path") or "",
            "media_url": f"/api/media?id={urllib.parse.quote(str(item.get('id') or ''))}",
            "location": location,
            "time_source": time_source,
            "time_fixed": fixed_time,
            "people": people,
            "themes": themes,
        }
        events.append(event)

    events.sort(key=lambda event: (event["taken_at"], event["path"]))

    season_meta: dict[str, dict[str, Any]] = {}
    people_meta: dict[str, dict[str, Any]] = {}
    relationship_counts: Counter[tuple[str, str]] = Counter()
    theme_counts: Counter[str] = Counter()
    years: Counter[int] = Counter()
    for event in events:
        years[event["year"]] += 1
        theme_counts.update(event["themes"])
        season = season_meta.setdefault(event["season_id"], {
            "id": event["season_id"],
            "label": event["season"],
            "desc": event["season_desc"],
            "count": 0,
            "years": set(),
        })
        season["count"] += 1
        season["years"].add(event["year"])
        for person in event["people"]:
            meta = people_meta.setdefault(person["id"], {
                "id": person["id"],
                "name": person["name"],
                "role": person["role"],
                "count": 0,
                "seasons": set(),
                "themes": Counter(),
            })
            meta["count"] += 1
            meta["seasons"].add(event["season_id"])
            meta["themes"].update(event["themes"])
        for person in event["people"]:
            if person["id"] != "me":
                relationship_counts[("me", person["id"])] += 1

    seasons = []
    for sid in ["s1", "s2", "s3", "s4"]:
        label = season_for_year({"s1": 2014, "s2": 2017, "s3": 2020, "s4": 2023}[sid])[1]
        desc = season_for_year({"s1": 2014, "s2": 2017, "s3": 2020, "s4": 2023}[sid])[2]
        meta = season_meta.get(sid, {"id": sid, "label": label, "desc": desc, "count": 0, "years": set()})
        seasons.append({**meta, "years": sorted(meta["years"])})

    people = []
    for meta in people_meta.values():
        themes = [name for name, _count in meta["themes"].most_common(5)]
        people.append({**meta, "seasons": sorted(meta["seasons"]), "themes": themes})
    people.sort(key=lambda person: (-person["count"], person["name"]))

    relationships = []
    for (source, target), count in relationship_counts.most_common():
        source_meta = people_meta.get(source, {"name": source})
        target_meta = people_meta.get(target, {"name": target})
        relationships.append({
            "source": source,
            "source_name": source_meta["name"],
            "target": target,
            "target_name": target_meta["name"],
            "count": count,
            "label": f"{source_meta['name']} x {target_meta['name']}",
        })

    return {
        "generated_at": int(time.time()),
        "stats": {
            "events": len(events),
            "approved": sum(1 for event in events if event["status"] == "approved"),
            "pending_or_partial": sum(1 for event in events if event["status"] != "approved"),
            "time_fixed": fixed_time_count,
            "years": dict(sorted(years.items())),
            "themes": dict(theme_counts.most_common()),
        },
        "config": {
            "user_id": state.get("config", {}).get("user_id") or "Owner",
            "vision_base_url": state.get("config", {}).get("vision_base_url") or "",
            "vision_model": state.get("config", {}).get("vision_model") or "",
            "concurrency": state.get("config", {}).get("concurrency") or 4,
            "analysis_prompt": state.get("config", {}).get("analysis_prompt") or "",
            "timeline_prompt": state.get("config", {}).get("timeline_prompt") or "",
            "api_key_saved": bool(state.get("config", {}).get("api_key_saved")),
        },
        "seasons": seasons,
        "people": people,
        "relationships": relationships,
        "events": events,
    }


def extract_import_records(dataset: Any) -> list[dict[str, Any]]:
    if isinstance(dataset, dict) and isinstance(dataset.get("records"), dict):
        return [dict(value, id=str(key)) for key, value in dataset["records"].items() if isinstance(value, dict)]
    if isinstance(dataset, dict) and isinstance(dataset.get("items"), list):
        return [dict(value) for value in dataset["items"] if isinstance(value, dict)]
    if isinstance(dataset, list):
        return [dict(value) for value in dataset if isinstance(value, dict)]
    return []


def import_dataset(payload: dict[str, Any]) -> dict[str, Any]:
    dataset = payload.get("dataset", payload)
    incoming = extract_import_records(dataset)
    if not incoming:
        raise ValueError("没有识别到 records 或 items 数据")

    records = load_records()
    path_to_id = {record.get("path"): record_id for record_id, record in records.items() if record.get("path")}
    added = updated = duplicate = 0
    now = int(time.time())
    for item in incoming:
        path = str(item.get("path") or "")
        record_id = str(item.get("id") or path_to_id.get(path) or "")
        if not record_id:
            record_id = item_id(Path(path or item.get("title") or f"import-{now}-{added}"))
        if path and path_to_id.get(path) and path_to_id[path] != record_id:
            record_id = path_to_id[path]
        previous = records.get(record_id)
        normalized = {**item, "id": record_id, "updated_at": now, "event": "import_dataset"}
        if previous:
            if json.dumps(previous, ensure_ascii=False, sort_keys=True) == json.dumps(normalized, ensure_ascii=False, sort_keys=True):
                duplicate += 1
            else:
                records[record_id] = {**previous, **normalized}
                updated += 1
        else:
            records[record_id] = normalized
            added += 1
        if path:
            path_to_id[path] = record_id
    save_records(records)
    return {"added": added, "updated": updated, "duplicate": duplicate, "total_records": len(records)}


def test_provider(payload: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    config = state.get("config", {})
    base_url = (payload.get("vision_base_url") or config.get("vision_base_url") or "").rstrip("/")
    model = payload.get("vision_model") or config.get("vision_model") or ""
    api_key = payload.get("api_key") or os.environ.get("OPENAI_API_KEY", "")
    if not base_url or not model or not api_key:
        raise ValueError("缺少 Base URL、模型名或 API Key")
    request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": "只回复 OK"}],
            "max_tokens": 8,
        }).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = str((data.get("choices") or [{}])[0].get("message", {}).get("content", "")).strip()
    usable = content.upper() == "OK"
    paused = any(keyword in content for keyword in ["暂停", "token", "公益"])
    return {
        "reachable": True,
        "usable": usable and not paused,
        "paused": paused,
        "model": data.get("model") or model,
        "message": content,
    }


def call_text_model(prompt: str, config: dict[str, Any], api_key: str, max_tokens: int = 2400) -> str:
    base_url = (config.get("vision_base_url") or "").rstrip("/")
    model = config.get("vision_model") or ""
    if not base_url or not model or not api_key:
        raise ValueError("缺少 Base URL、模型名或 API Key")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
    }
    request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = str((data.get("choices") or [{}])[0].get("message", {}).get("content", "")).strip()
    if any(keyword in content for keyword in ["公益 token 暂停", "公益token暂停", "服务器有点卡"]):
        raise ValueError(content)
    return content


def read_docx_text(path: Path, limit: int = 12000) -> str:
    if not path.exists():
        return ""
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
        text = re.sub(r"<w:tab[^>]*/>", "\t", xml)
        text = re.sub(r"</w:p>", "\n", text)
        text = re.sub(r"<[^>]+>", "", text)
        text = (
            text.replace("&amp;", "&")
            .replace("&lt;", "<")
            .replace("&gt;", ">")
            .replace("&quot;", '"')
            .replace("&apos;", "'")
        )
        return re.sub(r"\n{3,}", "\n\n", text).strip()[:limit]
    except Exception:
        return ""


def read_pdf_text(path: Path, limit: int = 8000) -> str:
    if not path.exists():
        return ""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(path))
        parts = []
        for page in reader.pages[:12]:
            parts.append(page.extract_text() or "")
        return "\n".join(parts).strip()[:limit]
    except Exception:
        return ""


def story_reference_notes() -> dict[str, str]:
    docx_text = read_docx_text(ROOT / "docs/dialogue-reference.docx", 1200)
    pdf_text = read_pdf_text(ROOT / "docs/script-reference.pdf", 900)
    return {
        "dialogue_reference": docx_text,
        "script_reference": pdf_text,
        "style_guardrail": (
            "只学习高层结构特征：青春群像、尴尬但真诚的对话、校园/家庭/朋友关系交叉、"
            "每集一个明确情感或成长议题。不要复制、翻译、改写原剧台词、场景或具体表达。"
        ),
    }


def build_story_seed(state: dict[str, Any]) -> dict[str, Any]:
    timeline = build_life_timeline(state)
    seasons = []
    for season in timeline["seasons"]:
        events = [event for event in timeline["events"] if event["season_id"] == season["id"]]
        themes = Counter(theme for event in events for theme in event["themes"])
        people = Counter(person["name"] for event in events for person in event["people"] if person["id"] != "me")
        samples = events[:6]
        seasons.append({
            "id": season["id"],
            "label": season["label"],
            "desc": season["desc"],
            "count": season["count"],
            "themes": [name for name, _ in themes.most_common(6)],
            "people": [name for name, _ in people.most_common(6)],
            "beats": [
                {
                    "date": event["taken_at_text"],
                    "title": event["title"],
                    "summary": event["summary"],
                    "themes": event["themes"],
                }
                for event in samples
            ],
        })
    return {
        "generated_at": int(time.time()),
        "premise": "Based on the private visual fact library, this can later be adapted into an original coming-of-age story.",
        "principle": "事实层只提供证据和事件，创作层可以改写人物、台词和戏剧结构，但应保留事实来源可追溯。",
        "seasons": seasons,
        "characters": timeline["people"],
        "relationships": timeline["relationships"],
    }


def compact_timeline_for_prompt(timeline: dict[str, Any], season_id: str | None = None, limit_per_season: int = 10) -> str:
    lines = []
    for season in timeline["seasons"]:
        if season_id and season["id"] != season_id:
            continue
        events = [event for event in timeline["events"] if event["season_id"] == season["id"]]
        lines.append(f"\n## {season['label']}：{season['desc']}（{len(events)}条事实）")
        for event in events[:limit_per_season]:
            people = "、".join(person["name"] for person in event["people"][:4])
            themes = "、".join(event["themes"][:4])
            summary = clean_comment(event["summary"])[:80]
            lines.append(f"- {event['taken_at_text']} | {event['title']} | 人物:{people} | 主题:{themes} | {summary}")
    return "\n".join(lines)


def story_stats_for_prompt(timeline: dict[str, Any]) -> str:
    lines = []
    for season in timeline["seasons"]:
        events = [event for event in timeline["events"] if event["season_id"] == season["id"]]
        themes = Counter(theme for event in events for theme in event["themes"])
        people = Counter(person["name"] for event in events for person in event["people"] if person["id"] != "me")
        titles = "；".join(event["title"][:28] for event in events[:5])
        lines.append(
            f"{season['label']}：{season['desc']}。事实数{len(events)}。"
            f"主题：{'、'.join(name for name, _ in themes.most_common(5))}。"
            f"人物线：{'、'.join(name for name, _ in people.most_common(5))}。"
            f"代表事件：{titles}"
        )
    return "\n".join(lines)


def default_story_outline(seed: dict[str, Any]) -> str:
    lines = [
        "# 中国版青春成长故事项目",
        "",
        seed["premise"],
        "",
        "## 四季规划",
    ]
    for season in seed["seasons"]:
        lines.append(f"\n### {season['label']}")
        lines.append(f"定位：{season['desc']}")
        lines.append(f"主要主题：{'、'.join(season['themes']) or '待分析'}")
        lines.append(f"可能人物线：{'、'.join(season['people']) or '待分析'}")
        lines.append("8集雏形：")
        beats = season["beats"] or []
        for index in range(8):
            beat = beats[index % len(beats)] if beats else {"title": "待补充", "summary": "等待更多事实数据"}
            lines.append(f"{index + 1}. 围绕“{beat['title']}”展开：{clean_comment(beat['summary'])[:120]}")
    return "\n".join(lines)


def save_story_project(project: dict[str, Any]) -> None:
    ensure_dirs()
    STORY_PATH.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        project.get("title", "Life Story Project"),
        "",
        project.get("outline", ""),
    ]
    if project.get("episodes"):
        lines.append("\n# 分集大纲")
        for ep in project["episodes"]:
            lines.append(f"\n## {ep.get('season_label', '')} E{ep.get('episode', '')} {ep.get('title', '')}")
            lines.append(ep.get("summary", ""))
    if project.get("dialogue"):
        lines.append("\n# 台词草稿")
        lines.append(project["dialogue"])
    if project.get("script"):
        lines.append("\n# 剧本草稿")
        lines.append(project["script"])
    STORY_TXT_PATH.write_text("\n".join(lines), encoding="utf-8")


def load_story_project() -> dict[str, Any]:
    if STORY_PATH.exists():
        try:
            return json.loads(STORY_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def generate_story_project(payload: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    mode = str(payload.get("mode") or "outline")
    api_key = payload.get("api_key") or os.environ.get("OPENAI_API_KEY", "")
    season_id = payload.get("season_id")
    timeline = build_life_timeline(state)
    seed = build_story_seed(state)
    refs = story_reference_notes()
    selected_season = season_id if isinstance(season_id, str) and season_id != "all" else None
    compact = compact_timeline_for_prompt(timeline, selected_season, limit_per_season=8)
    stats_only = story_stats_for_prompt(timeline)
    current = load_story_project()

    base = (
        "你是原创中文青春成长剧项目策划。请基于用户的个人事实时间线，生成中国语境的原创故事方案。"
        "可以吸收参考材料的高层叙事经验，但不要复制、翻译、改写任何原剧台词、场景、桥段或具体表达。\n"
        f"创作边界：{refs['style_guardrail']}\n"
        "Main character: the owner-inspired protagonist should be treated as a fictionalized original character.\n"
        "输出中文，结构清晰，可直接放到页面里。\n"
    )
    reference = (
        "\n参考材料只用于高层创作方法，不引用原文："
        "1. 台词要短句、口语化，人物常用回避、试探、打断来表现尴尬。"
        "2. 每集围绕一个青春成长议题，把校园、家庭、朋友和亲密关系交叉推进。"
        "3. 剧本格式使用场景标题、动作描写、角色名、对白，不照搬参考剧本。"
    )

    if mode == "episodes":
        season_label = next((s["label"] for s in timeline["seasons"] if s["id"] == season_id), "所选季")
        prompt = (
            base
            + f"\n请把 {season_label} 规划成 8 集。每集需要：标题、核心事件、人物关系推进、关键场景、结尾钩子。"
            + "\n必须严格基于下面事实时间线，允许戏剧化改编但要注明改编方向。\n"
            + compact
            + reference
        )
    elif mode == "dialogue":
        prompt = (
            base
            + "\n请为所选季的第1集写原创台词草稿。要求：青春群像、口语化、尴尬但真诚；不要仿写任何现成台词。"
            + "\n先列角色表，再写 4 到 6 场对话，每场包含地点、人物、对白。"
            + "\n已有项目内容：\n"
            + json.dumps(current, ensure_ascii=False)[:5000]
            + "\n事实时间线：\n"
            + compact
            + reference
        )
    elif mode == "script":
        prompt = (
            base
            + "\n请把已有台词草稿扩展为原创剧本格式草稿。包含场号、内外景、时间、动作描写、对白。"
            + "\n不要复用参考剧本的具体文本或场景。"
            + "\n已有项目内容：\n"
            + json.dumps(current, ensure_ascii=False)[:9000]
            + "\n事实时间线：\n"
            + compact
            + reference
        )
    else:
        prompt = (
            base
            + "\n请先完成全剧四季总规划：每季主题、人物映射、8集结构、主角成长线、关系线。"
            + "\n人物映射可以参考青春成长剧功能角色：主角、好友、暗恋/亲密关系对象、直率朋友、家庭压力来源、老师/权威、同学群像。"
            + "\n事实统计摘要：\n"
            + stats_only
            + reference
        )

    append_log(f"开始故事创作模型生成：{mode}", "story")
    try:
        content = call_text_model(prompt, state.get("config", {}), api_key, max_tokens=1400)
        source = "model"
    except Exception as exc:
        append_log(f"故事创作模型失败：{exc}", "story")
        content = default_story_outline(seed) + f"\n\n[模型调用失败，已使用本地规则生成：{exc}]"
        source = "fallback"

    project = {
        **current,
        "title": "Life Reel Story Project",
        "updated_at": int(time.time()),
        "source": source,
        "seed": seed,
    }
    if mode == "episodes":
        project["episodes_text"] = content
    elif mode == "dialogue":
        project["dialogue"] = content
    elif mode == "script":
        project["script"] = content
    else:
        project["outline"] = content
    save_story_project(project)
    append_log(f"完成故事创作生成：{mode}，来源 {source}", "story")
    return {"project": project, "download": str(STORY_TXT_PATH), "source": source}


def call_vision_model(item: dict[str, Any], config: dict[str, Any], api_key: str) -> str:
    base_url = (config.get("vision_base_url") or "").rstrip("/")
    model = config.get("vision_model") or ""
    if not base_url or not model or not api_key:
        return fallback_comment(item, config)
    preview = media_preview_path(item)
    if preview.suffix.lower() not in MODEL_IMAGE_EXTS:
        return fallback_comment(item, config)
    prompt = (
        (config.get("analysis_prompt") or "")
        + "\n要求：1. 不要编造具体人名；2. 不要写成memory-card feeling；3. If the likely owner appears, write that the person may be the owner;"
        "4. 明确区分画面证据、文件名证据、GPS证据和推断；5. 输出 120 到 260 字。\n"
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
                "tags": ["Google Photos", "AI facts", str(dt.year)],
                "ui_configs": [
                    {
                        "template_id": "classic_card",
                        "data": {
                            "content": comment,
                            "images": [f"fs://{name}" for name in image_names],
                            "tags": ["Google Photos", str(dt.year)],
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
        item["objective_facts"] = comment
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
                append_log(f"完成分析：{record_id}", "analyze")
                results.append({"id": record_id, "ok": True, "applied": applied, "comment": comment})
            except Exception as exc:
                append_log(f"分析失败：{record_id}，{exc}", "analyze")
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
        if parsed.path == "/api/timeline":
            with LOCK:
                json_response(self, build_life_timeline(load_state()))
            return
        if parsed.path == "/api/logs":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                limit = int((qs.get("limit") or ["120"])[0])
            except ValueError:
                limit = 120
            json_response(self, {"logs": read_logs(max(1, min(500, limit)))})
            return
        if parsed.path == "/api/story_seed":
            with LOCK:
                json_response(self, build_story_seed(load_state()))
            return
        if parsed.path == "/api/story_project":
            with LOCK:
                project = load_story_project()
                if not project:
                    project = {"seed": build_story_seed(load_state())}
                json_response(self, {"project": project, "download": str(STORY_TXT_PATH) if STORY_TXT_PATH.exists() else ""})
            return
        if parsed.path == "/api/download_story":
            ensure_dirs()
            if not STORY_TXT_PATH.exists():
                project = load_story_project()
                if not project:
                    project = {"title": "Life Story Project", "outline": default_story_outline(build_story_seed(load_state()))}
                save_story_project(project)
            body = STORY_TXT_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="life_story_project.txt"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/media":
            qs = urllib.parse.parse_qs(parsed.query)
            item_id_value = (qs.get("id") or [""])[0]
            with LOCK:
                state = load_state()
                item = next((i for i in state["items"] if i["id"] == item_id_value), None)
                if not item:
                    item = load_records().get(item_id_value)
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
                if self.path == "/api/remove_directory":
                    index = payload.get("index")
                    directory = payload.get("directory")
                    dirs = list(state["config"].get("takeout_dirs") or [])
                    removed = ""
                    if isinstance(index, int) and 0 <= index < len(dirs):
                        removed = dirs.pop(index)
                    elif isinstance(directory, str) and directory in dirs:
                        dirs.remove(directory)
                        removed = directory
                    else:
                        raise ValueError("目录不存在")
                    state["config"]["takeout_dirs"] = dirs
                    state["items"] = [
                        item for item in state.get("items", [])
                        if item.get("source_dir") != removed
                    ]
                    save_state(state)
                    append_log(f"移除目录：{removed}", "config")
                    json_response(self, {"removed": removed, "state": state})
                    return
                if self.path == "/api/import_dataset":
                    result = import_dataset(payload)
                    result["timeline"] = build_life_timeline(state)
                    json_response(self, result)
                    return
                if self.path == "/api/provider_test":
                    json_response(self, test_provider(payload, state))
                    return
                if self.path == "/api/generate_story":
                    json_response(self, generate_story_project(payload, state))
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
                            for key in ("status", "ai_comment", "user_comment", "objective_facts"):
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
                    item["objective_facts"] = comment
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
    print(f"Memex Photo Review running: http://{host}:{port}")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
