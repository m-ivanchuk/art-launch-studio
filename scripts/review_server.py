#!/usr/bin/env python3
"""
Local web server for Art Launch Studio (multi-project).

Run:
    python3 scripts/review_server.py

Opens http://127.0.0.1:8765/review/index.html and provides:
  - Auto-saving curation decisions -> data/decisions.json
  - Relinking any item to a local HQ source -> data/hq_overrides.json
  - Native macOS Finder file/folder picker & "Reveal in Finder"
  - Auto-scanning a local HQ archive folder and matching candidates by date/day number
  - HTTP Range video streaming + automatic H.264 browser preview proxy for ProRes/MOV/AVI HQ files
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import urllib.parse
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from project_ctx import (  # noqa: E402
    ProjectContext,
    create_project,
    list_projects,
    load_project,
    set_active_project,
)

CTX: ProjectContext = load_project()
DATA_DIR = CTX.data_dir
CATALOG_PATH = CTX.catalog_path
CATALOG_CSV_PATH = CTX.catalog_csv_path
DECISIONS_PATH = CTX.decisions_path
OVERRIDES_PATH = CTX.overrides_path
SUGGESTIONS_PATH = CTX.suggestions_path
REJECTED_PATH = CTX.rejected_path
SETTINGS_PATH = CTX.settings_path
RELEASE_PLAN_PATH = CTX.release_plan_path
MANIFEST_PATH = CTX.manifest_path
MAPPING_PATH = CTX.mapping_path
SCHEDULE_CSV_PATH = CTX.schedule_csv_path
SOUND_PLAN_PATH = CTX.sound_plan_path
WIDESCREEN_PLAN_PATH = CTX.widescreen_plan_path
WIDESCREEN_FX_PRESETS_PATH = CTX.widescreen_fx_presets_path
SOURCE_PROJECTS_INDEX_PATH = CTX.source_projects_index_path
WIDESCREEN_OUT_DIR = CTX.widescreen_dir
WIDESCREEN_THUMBS_DIR = CTX.cache_dir / "widescreen_thumbs"
WIDESCREEN_PREVIEWS_DIR = CTX.cache_dir / "widescreen_previews"
SFX_11LABS_DIR = CTX.assets_dir / "sfx_11labs"
SFX_CATALOG_PATH = CTX.sfx_catalog_path
SOUND_PLAN_CSV_PATH = CTX.sound_plan_csv_path
YT_SHORTS_CSV_PATH = CTX.yt_shorts_csv_path
RAW_BOUNCED_DIR = CTX.raw_sounds_dir / "Bounced Files"
RAW_AMBIENT_DIR = CTX.raw_sounds_dir / "Ambient"
RAW_STYLOPHONE_DIR = CTX.raw_sounds_dir / "stylophone"
RAW_MUSIC_DIR = CTX.raw_sounds_dir / "Music"
MUSIC_META_PATH = CTX.music_meta_path
_AUDIO_DUR_CACHE: dict[tuple[str, int, int], float] = {}
HQ_SOURCES_DIR = CTX.sources_dir
MEDIA_1080_DIR = CTX.media_1080_dir
REPLACEMENTS_DIR = CTX.replacements_dir
BACKUPS_DIR = CTX.backups_dir
PROXY_CACHE_DIR = CTX.cache_dir / "browser_proxies"


def apply_project_context(ctx: ProjectContext) -> None:
    """Rebind module path globals to the selected ProjectContext."""
    global CTX, DATA_DIR, CATALOG_PATH, CATALOG_CSV_PATH, DECISIONS_PATH
    global OVERRIDES_PATH, SUGGESTIONS_PATH, REJECTED_PATH, SETTINGS_PATH
    global RELEASE_PLAN_PATH, MANIFEST_PATH, MAPPING_PATH, SCHEDULE_CSV_PATH
    global SOUND_PLAN_PATH, WIDESCREEN_PLAN_PATH, WIDESCREEN_FX_PRESETS_PATH
    global SOURCE_PROJECTS_INDEX_PATH, WIDESCREEN_OUT_DIR, WIDESCREEN_THUMBS_DIR
    global WIDESCREEN_PREVIEWS_DIR, SFX_11LABS_DIR, SFX_CATALOG_PATH
    global SOUND_PLAN_CSV_PATH, YT_SHORTS_CSV_PATH, RAW_BOUNCED_DIR
    global RAW_AMBIENT_DIR, RAW_STYLOPHONE_DIR, RAW_MUSIC_DIR, MUSIC_META_PATH
    global HQ_SOURCES_DIR, MEDIA_1080_DIR, REPLACEMENTS_DIR, BACKUPS_DIR
    global PROXY_CACHE_DIR
    CTX = ctx
    DATA_DIR = ctx.data_dir
    CATALOG_PATH = ctx.catalog_path
    CATALOG_CSV_PATH = ctx.catalog_csv_path
    DECISIONS_PATH = ctx.decisions_path
    OVERRIDES_PATH = ctx.overrides_path
    SUGGESTIONS_PATH = ctx.suggestions_path
    REJECTED_PATH = ctx.rejected_path
    SETTINGS_PATH = ctx.settings_path
    RELEASE_PLAN_PATH = ctx.release_plan_path
    MANIFEST_PATH = ctx.manifest_path
    MAPPING_PATH = ctx.mapping_path
    SCHEDULE_CSV_PATH = ctx.schedule_csv_path
    SOUND_PLAN_PATH = ctx.sound_plan_path
    WIDESCREEN_PLAN_PATH = ctx.widescreen_plan_path
    WIDESCREEN_FX_PRESETS_PATH = ctx.widescreen_fx_presets_path
    SOURCE_PROJECTS_INDEX_PATH = ctx.source_projects_index_path
    WIDESCREEN_OUT_DIR = ctx.widescreen_dir
    WIDESCREEN_THUMBS_DIR = ctx.cache_dir / "widescreen_thumbs"
    WIDESCREEN_PREVIEWS_DIR = ctx.cache_dir / "widescreen_previews"
    SFX_11LABS_DIR = ctx.assets_dir / "sfx_11labs"
    SFX_CATALOG_PATH = ctx.sfx_catalog_path
    SOUND_PLAN_CSV_PATH = ctx.sound_plan_csv_path
    YT_SHORTS_CSV_PATH = ctx.yt_shorts_csv_path
    RAW_BOUNCED_DIR = ctx.raw_sounds_dir / "Bounced Files"
    RAW_AMBIENT_DIR = ctx.raw_sounds_dir / "Ambient"
    RAW_STYLOPHONE_DIR = ctx.raw_sounds_dir / "stylophone"
    RAW_MUSIC_DIR = ctx.raw_sounds_dir / "Music"
    MUSIC_META_PATH = ctx.music_meta_path
    HQ_SOURCES_DIR = ctx.sources_dir
    MEDIA_1080_DIR = ctx.media_1080_dir
    REPLACEMENTS_DIR = ctx.replacements_dir
    BACKUPS_DIR = ctx.backups_dir
    PROXY_CACHE_DIR = ctx.cache_dir / "browser_proxies"
    _AUDIO_DUR_CACHE.clear()

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac", ".aif", ".aiff"}
MEDIA_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".gif", ".jpg", ".jpeg", ".png", ".webp"} | AUDIO_EXTS
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".gif"}

PLAN_ITEM_KEYS = (
    "rework",
    "rework_reason",
    "pin_date",
    "pinned_mmdd",
    "note",
    "needs_caption",
    "replaced",
    "replaced_at",
    "replaced_from",
    "replaced_action",
    "backup_path",
    "backup_orig_filename",
    "prev_rework",
    "prev_rework_reason",
    "prev_orig_source_path",
    "prev_unified_action",
    "prev_orig_width",
    "prev_orig_height",
)

STATE_LOCK = threading.Lock()
REBUILD_LOCK = threading.Lock()
WIDESCREEN_BATCH_LOCK = threading.Lock()
WIDESCREEN_BATCH_STATE: dict = {
    "running": False,
    "total": 0,
    "done": 0,
    "failed": 0,
    "current_id": "",
    "errors": [],
    "started_at": None,
    "finished_at": None,
}
REBUILD_TIMER: threading.Timer | None = None
ALLOWED_SCAN_DIRS: set[Path] = set()


def compute_loop_plan(duration: float | None, is_challenge: bool = True) -> tuple[int, float | None]:
    if duration is None or duration <= 0:
        return 1, duration
    if not is_challenge or duration >= 5.5:
        return 1, round(duration, 2)
    # Target ~8-9 seconds for short loops (handles 1s HQ loops as well as 3s IG loops)
    target = 8.0
    repeats = max(2, round(target / duration))
    # Cap extreme repeats if a weird 0.1s clip appears
    repeats = min(repeats, 16)
    if duration * repeats < 5.2:
        repeats += 1
    return repeats, round(duration * repeats, 2)


def load_json_safe(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json_atomic(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_decisions() -> dict:
    raw = load_json_safe(DECISIONS_PATH, {})
    return raw.get("decisions", raw) if isinstance(raw, dict) else {}


def save_decisions(decisions: dict):
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "decisions": decisions,
    }
    save_json_atomic(DECISIONS_PATH, payload)


def load_overrides() -> dict:
    raw = load_json_safe(OVERRIDES_PATH, {})
    return raw.get("overrides", raw) if isinstance(raw, dict) else {}


def save_overrides(overrides: dict):
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "overrides": overrides,
    }
    save_json_atomic(OVERRIDES_PATH, payload)


def load_settings() -> dict:
    return load_json_safe(SETTINGS_PATH, {})


def save_settings(settings: dict):
    save_json_atomic(SETTINGS_PATH, settings)


def load_sound_plan() -> dict:
    raw = load_json_safe(SOUND_PLAN_PATH, {"schema_version": 1, "days": {}})
    if not isinstance(raw, dict):
        return {"schema_version": 1, "days": {}}
    raw.setdefault("days", {})
    return raw


def save_sound_plan(plan: dict) -> dict:
    plan["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    save_json_atomic(SOUND_PLAN_PATH, plan)
    return plan


WIDESCREEN_ENTRY_KEYS = (
    "mode",
    "crop_y",
    "extend_style",
    "edge_inset",
    "feather_px",
    "grain",
    "solid_color",
    "manual_path",
    "approved",
    "note",
    "fx_mask_shape",
    "fx_mask_w",
    "fx_mask_h",
    "fx_mask_round",
    "fx_mask_feather",
    "fx_mask_x",
    "fx_mask_y",
    "fx_edge_vdisp",
    "fx_edge_vdisp_anim",
    "fx_edge_blur",
    "fx_edge_vignette",
    "fx_edge_vignette_color",
    "fx_edge_grain",
    "fx_bloom",
    "fx_bloom_threshold",
    "fx_bloom_radius",
    "fx_bloom_stretch",
    "fx_lut",
    "fx_lut_strength",
    "fx_global_grain",
)

BUILTIN_WIDESCREEN_FX_PRESETS = [
    {
        "id": "none",
        "name": "Без эффектов",
        "builtin": True,
        "fx": {
            "fx_edge_vdisp": 0, "fx_edge_vdisp_anim": False,
            "fx_edge_blur": 0, "fx_edge_vignette": 0, "fx_edge_vignette_color": "#000000", "fx_edge_grain": 0,
            "fx_bloom": 0, "fx_lut": "", "fx_lut_strength": 100, "fx_global_grain": 0,
        },
    },
    {
        "id": "soft_circle",
        "name": "Мягкие края (круг)",
        "builtin": True,
        "fx": {
            "fx_mask_shape": "circle", "fx_mask_w": 58, "fx_mask_h": 88,
            "fx_mask_round": 18, "fx_mask_feather": 22, "fx_mask_x": 0, "fx_mask_y": 0,
            "fx_edge_vdisp": 12, "fx_edge_vdisp_anim": False,
            "fx_edge_blur": 14, "fx_edge_vignette": 42, "fx_edge_vignette_color": "#000000", "fx_edge_grain": 0,
            "fx_bloom": 0, "fx_lut": "", "fx_lut_strength": 100, "fx_global_grain": 0,
        },
    },
    {
        "id": "square_frame",
        "name": "Рамка под квадрат",
        "builtin": True,
        "fx": {
            "fx_mask_shape": "rect", "fx_mask_w": 56, "fx_mask_h": 94,
            "fx_mask_round": 18, "fx_mask_feather": 18, "fx_mask_x": 0, "fx_mask_y": 0,
            "fx_edge_vdisp": 16, "fx_edge_vdisp_anim": False,
            "fx_edge_blur": 16, "fx_edge_vignette": 48, "fx_edge_vignette_color": "#000000", "fx_edge_grain": 6,
            "fx_bloom": 0, "fx_lut": "", "fx_lut_strength": 100, "fx_global_grain": 0,
        },
    },
    {
        "id": "smear_breaker",
        "name": "Разбить полосы (V-Disp)",
        "builtin": True,
        "fx": {
            "fx_mask_shape": "rect", "fx_mask_w": 56, "fx_mask_h": 98,
            "fx_mask_round": 10, "fx_mask_feather": 14, "fx_mask_x": 0, "fx_mask_y": 0,
            "fx_edge_vdisp": 28, "fx_edge_vdisp_anim": False,
            "fx_edge_blur": 6, "fx_edge_vignette": 0, "fx_edge_vignette_color": "#000000", "fx_edge_grain": 8,
            "fx_bloom": 0, "fx_lut": "", "fx_lut_strength": 100, "fx_global_grain": 0,
        },
    },
    {
        "id": "anamorphic_cinema",
        "name": "Анаморфный кино-блюм",
        "builtin": True,
        "fx": {
            "fx_mask_shape": "rect", "fx_mask_w": 56, "fx_mask_h": 94,
            "fx_mask_round": 16, "fx_mask_feather": 20, "fx_mask_x": 0, "fx_mask_y": 0,
            "fx_edge_vdisp": 10, "fx_edge_vdisp_anim": False,
            "fx_edge_blur": 10, "fx_edge_vignette": 35, "fx_edge_vignette_color": "#000000", "fx_edge_grain": 0,
            "fx_bloom": 45, "fx_bloom_threshold": 65, "fx_bloom_radius": 14, "fx_bloom_stretch": 4.5,
            "fx_lut": "", "fx_lut_strength": 100, "fx_global_grain": 5,
        },
    },
    {
        "id": "retro_kodak",
        "name": "Ретро-плёнка + Kodak",
        "builtin": True,
        "fx": {
            "fx_mask_shape": "circle", "fx_mask_w": 62, "fx_mask_h": 90,
            "fx_mask_round": 18, "fx_mask_feather": 26, "fx_mask_x": 0, "fx_mask_y": 0,
            "fx_edge_vdisp": 0, "fx_edge_vdisp_anim": False,
            "fx_edge_blur": 8, "fx_edge_vignette": 50, "fx_edge_vignette_color": "#000000", "fx_edge_grain": 0,
            "fx_bloom": 28, "fx_bloom_threshold": 70, "fx_bloom_radius": 12, "fx_bloom_stretch": 1.6,
            "fx_lut": "Cinema/oppenheimer_kodak.cube", "fx_lut_strength": 65, "fx_global_grain": 9,
        },
    },
    {
        "id": "neon_streaks",
        "name": "Неон-блики (Blade Runner)",
        "builtin": True,
        "fx": {
            "fx_mask_shape": "rect", "fx_mask_w": 56, "fx_mask_h": 94,
            "fx_mask_round": 20, "fx_mask_feather": 20, "fx_mask_x": 0, "fx_mask_y": 0,
            "fx_edge_vdisp": 0, "fx_edge_vdisp_anim": False,
            "fx_edge_blur": 12, "fx_edge_vignette": 45, "fx_edge_vignette_color": "#000000", "fx_edge_grain": 0,
            "fx_bloom": 55, "fx_bloom_threshold": 60, "fx_bloom_radius": 16, "fx_bloom_stretch": 6.0,
            "fx_lut": "Cinema/blade_runner_2049_city.cube", "fx_lut_strength": 65, "fx_global_grain": 5,
        },
    },
]


def load_widescreen_fx_presets() -> list[dict]:
    import render_widescreen as rws
    raw = load_json_safe(WIDESCREEN_FX_PRESETS_PATH, {"schema_version": 1, "presets": []})
    user_presets: list[dict] = []
    if isinstance(raw, dict):
        for p in raw.get("presets") or []:
            if not isinstance(p, dict) or not p.get("id") or not p.get("name"):
                continue
            user_presets.append({
                "id": str(p["id"]),
                "name": str(p["name"]),
                "builtin": False,
                "fx": rws.extract_fx_params(p.get("fx") or {}),
            })
    builtins = []
    for p in BUILTIN_WIDESCREEN_FX_PRESETS:
        builtins.append({
            "id": p["id"],
            "name": p["name"],
            "builtin": True,
            "fx": rws.extract_fx_params(p.get("fx") or {}),
        })
    return builtins + user_presets


def save_user_widescreen_fx_presets(user_presets: list[dict]) -> None:
    payload = {
        "schema_version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "presets": user_presets,
    }
    save_json_atomic(WIDESCREEN_FX_PRESETS_PATH, payload)


def _extract_ws_query_params(qs: dict) -> tuple[dict, bool]:
    params = {
        "mode": (qs.get("mode") or ["extend"])[0],
        "crop_y": (qs.get("crop_y") or ["50"])[0],
        "extend_style": (qs.get("extend_style") or ["smear"])[0],
        "edge_inset": (qs.get("edge_inset") or ["6"])[0],
        "feather_px": (qs.get("feather_px") or ["24"])[0],
        "grain": (qs.get("grain") or ["4"])[0],
        "solid_color": (qs.get("solid_color") or [""])[0],
        "manual_path": (qs.get("manual_path") or [""])[0],
    }
    for k in (
        "fx_mask_shape", "fx_mask_w", "fx_mask_h", "fx_mask_round",
        "fx_mask_feather", "fx_mask_x", "fx_mask_y",
        "fx_edge_vdisp", "fx_edge_vdisp_anim", "fx_edge_blur",
        "fx_edge_vignette", "fx_edge_vignette_color", "fx_edge_grain",
        "fx_bloom", "fx_bloom_threshold", "fx_bloom_radius", "fx_bloom_stretch",
        "fx_lut", "fx_lut_strength", "fx_global_grain",
    ):
        if k in qs:
            params[k] = qs[k][0]
    bypass_raw = ((qs.get("fx_bypass") or [""])[0] or "").strip().lower()
    fx_bypass = bypass_raw in ("1", "true", "yes", "on")
    return params, fx_bypass


def load_widescreen_plan() -> dict:
    raw = load_json_safe(WIDESCREEN_PLAN_PATH, {"schema_version": 1, "items": {}})
    if not isinstance(raw, dict):
        raw = {"schema_version": 1, "items": {}}
    raw.setdefault("schema_version", 1)
    raw.setdefault("items", {})
    return raw


def save_widescreen_plan(plan: dict) -> dict:
    plan["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_json_atomic(WIDESCREEN_PLAN_PATH, plan)
    return plan


def load_source_projects_index() -> dict:
    raw = load_json_safe(SOURCE_PROJECTS_INDEX_PATH, {"stats": {}, "items": {}})
    return raw if isinstance(raw, dict) else {"stats": {}, "items": {}}


def ensure_widescreen_thumb(iid: str, raw_p: Path, dur: float = 3.0) -> Path:
    WIDESCREEN_THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    mtime_tag = int(raw_p.stat().st_mtime) if raw_p.exists() else 0
    out_jpg = WIDESCREEN_THUMBS_DIR / f"{iid}_{mtime_tag}.jpg"
    if out_jpg.exists() and out_jpg.stat().st_size > 0:
        return out_jpg
    seek_t = max(0.05, min(max(0.05, dur - 0.05), min(dur * 0.4, 1.5))) if dur > 0.2 else 0.0
    tmp_jpg = out_jpg.with_name(f".__tmp_{out_jpg.name}")
    r = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{seek_t:.3f}",
            "-i", str(raw_p),
            "-frames:v", "1",
            "-vf", "scale=480:480:force_original_aspect_ratio=increase:flags=lanczos,crop=480:480",
            "-q:v", "4",
            str(tmp_jpg),
        ],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0 or not tmp_jpg.exists():
        tmp_jpg.unlink(missing_ok=True)
        raise RuntimeError(f"Thumbnail failed for {iid}: {r.stderr.strip()}")
    tmp_jpg.replace(out_jpg)
    return out_jpg


def collect_widescreen_state() -> dict:
    import render_widescreen as rws

    unified = load_json_safe(MANIFEST_PATH, {}).get("items", [])
    shuffle_map = {
        r["new_id"]: r
        for r in load_json_safe(MAPPING_PATH, {}).get("items", [])
        if r.get("new_id")
    }
    catalog_map = {
        r["id"]: r
        for r in load_json_safe(CATALOG_PATH, {}).get("items", [])
        if r.get("id")
    }
    src_idx = load_source_projects_index()
    src_items = src_idx.get("items", {})
    ws_plan = load_widescreen_plan()
    ws_items = ws_plan.get("items", {})

    shorts_dir = CTX.shorts_videos_dir
    items_out: list[dict] = []
    counts = {
        "total": 0,
        "unset": 0,
        "crop": 0,
        "extend": 0,
        "manual": 0,
        "native_16x9_selected": 0,
        "has_native_16x9": 0,
        "approved": 0,
        "rendered": 0,
        "stale": 0,
        "has_projects": 0,
        "has_fx": 0,
    }

    for row in unified:
        iid = row.get("id") or ""
        if not iid:
            continue
        sh = shuffle_map.get(iid, {})
        cat = catalog_map.get(iid, {})
        extra = src_items.get(iid, {})
        entry = dict(ws_items.get(iid, {}))
        date_str = row.get("date") or sh.get("new_date") or ""
        raw_rel = row.get("dst_rel") or ""
        short_exact = shorts_dir / f"{iid}_{date_str}.mp4" if date_str else None
        short_rel = ""
        short_dur = None
        if short_exact and short_exact.is_file():
            short_rel = str(short_exact.relative_to(WORKSPACE))
        else:
            matches = sorted(shorts_dir.glob(f"{iid}_*.mp4"))
            if matches:
                short_rel = str(matches[0].relative_to(WORKSPACE))
        raw_dur = float((row.get("meta") or {}).get("duration") or sh.get("duration") or 3.0)
        short_dur = float(row.get("target_duration_est") or raw_dur)

        projects = extra.get("projects") or []
        native_16x9 = extra.get("native_16x9")
        edge_hint = extra.get("edge_hint") or {}
        color_band = extra.get("color_band") or ""

        day_info = {
            "id": iid,
            "date": date_str,
            "raw_rel": raw_rel,
            "native_16x9": native_16x9,
            "edge_hint": edge_hint,
        }

        rendered_rel = entry.get("rendered_rel") or ""
        rendered_exists = bool(rendered_rel and (WORKSPACE / rendered_rel).is_file())
        stale = False
        if rendered_exists and entry.get("rendered_sig"):
            cur_sig = rws.compute_render_signature(iid, day_info, entry)
            stale = cur_sig != entry.get("rendered_sig")

        mode = entry.get("mode") or ""
        approved = bool(entry.get("approved"))
        has_fx = rws.has_any_fx(rws.clamp_params(entry))

        counts["total"] += 1
        if not mode:
            counts["unset"] += 1
        elif mode == "crop":
            counts["crop"] += 1
        elif mode == "extend":
            counts["extend"] += 1
        elif mode == "manual":
            counts["manual"] += 1
        elif mode == "native_16x9":
            counts["native_16x9_selected"] += 1
        if native_16x9:
            counts["has_native_16x9"] += 1
        if approved:
            counts["approved"] += 1
        if rendered_exists:
            counts["rendered"] += 1
        if stale:
            counts["stale"] += 1
        if projects:
            counts["has_projects"] += 1
        if has_fx:
            counts["has_fx"] += 1

        items_out.append({
            "id": iid,
            "day_number": int(sh.get("new_day_number") or (int(iid.split("_")[1]) if "_" in iid and iid.split("_")[1].isdigit() else 0)),
            "date": date_str,
            "month": date_str[:7] if date_str else "",
            "caption_en": sh.get("caption_en") or cat.get("caption_en") or "",
            "hashtags": cat.get("hashtags") or [],
            "orig_date": row.get("orig_date") or sh.get("orig_date") or "",
            "orig_source_path": row.get("orig_source_path") or "",
            "raw_rel": raw_rel,
            "short_rel": short_rel,
            "duration": round(raw_dur, 2),
            "short_duration": round(short_dur, 2),
            "color_band": color_band,
            "projects": projects,
            "native_16x9": native_16x9,
            "edge_hint": edge_hint,
            "entry": entry,
            "rendered": rendered_exists,
            "rendered_rel": rendered_rel if rendered_exists else "",
            "stale": stale,
            "has_fx": has_fx,
        })

    items_out.sort(key=lambda x: (x["day_number"], x["id"]))
    with WIDESCREEN_BATCH_LOCK:
        batch_copy = dict(WIDESCREEN_BATCH_STATE)
        batch_copy["errors"] = list(WIDESCREEN_BATCH_STATE.get("errors", []))
    return {
        "ok": True,
        "workspace": str(WORKSPACE),
        "out_dir": str(WIDESCREEN_OUT_DIR),
        "source_index_stats": src_idx.get("stats") or {},
        "counts": counts,
        "batch_status": batch_copy,
        "items": items_out,
    }


def start_widescreen_batch_render(target_ids: list[str] | None = None):
    import render_widescreen as rws

    with WIDESCREEN_BATCH_LOCK:
        if WIDESCREEN_BATCH_STATE["running"]:
            return False, "Рендер-очередь уже запущена."
        state = collect_widescreen_state()
        by_id = {it["id"]: it for it in state["items"]}
        if target_ids:
            queue = [by_id[iid] for iid in target_ids if iid in by_id and by_id[iid]["entry"].get("mode")]
        else:
            queue = [
                it for it in state["items"]
                if it["entry"].get("approved")
                and it["entry"].get("mode")
                and ((not it["rendered"]) or it["stale"])
            ]
        if not queue:
            return False, "Нет утверждённых роликов, требующих рендера."
        WIDESCREEN_BATCH_STATE.update({
            "running": True,
            "total": len(queue),
            "done": 0,
            "failed": 0,
            "current_id": queue[0]["id"],
            "errors": [],
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
        })

    def worker():
        for it in queue:
            iid = it["id"]
            with WIDESCREEN_BATCH_LOCK:
                WIDESCREEN_BATCH_STATE["current_id"] = iid
            day_info = {
                "id": iid,
                "date": it["date"],
                "raw_rel": it["raw_rel"],
                "native_16x9": it["native_16x9"],
                "edge_hint": it["edge_hint"],
            }
            try:
                res = rws.render_day_widescreen(iid, it["entry"], day_info, out_dir=WIDESCREEN_OUT_DIR)
                with STATE_LOCK:
                    plan = load_widescreen_plan()
                    items = plan.setdefault("items", {})
                    cur = dict(items.get(iid, {}))
                    cur["rendered_rel"] = res["rel_path"]
                    cur["rendered_at"] = res["rendered_at"]
                    cur["rendered_sig"] = res["rendered_sig"]
                    cur["rendered_size_bytes"] = res["size_bytes"]
                    cur["rendered_duration"] = res["duration"]
                    cur["rendered_has_audio"] = res["has_audio"]
                    items[iid] = cur
                    save_widescreen_plan(plan)
                with WIDESCREEN_BATCH_LOCK:
                    WIDESCREEN_BATCH_STATE["done"] += 1
            except Exception as e:
                with WIDESCREEN_BATCH_LOCK:
                    WIDESCREEN_BATCH_STATE["failed"] += 1
                    WIDESCREEN_BATCH_STATE["errors"].append(f"{iid}: {e}")
        with WIDESCREEN_BATCH_LOCK:
            WIDESCREEN_BATCH_STATE["running"] = False
            WIDESCREEN_BATCH_STATE["current_id"] = ""
            WIDESCREEN_BATCH_STATE["finished_at"] = datetime.now(timezone.utc).isoformat()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return True, f"Запущен рендер {len(queue)} роликов."


def load_sfx_catalog() -> dict:
    raw = load_json_safe(SFX_CATALOG_PATH, {"categories": [], "bounced_files": [], "slices": [], "stats": {}})
    return raw if isinstance(raw, dict) else {"categories": [], "bounced_files": [], "slices": [], "stats": {}}


def save_sfx_catalog(cat: dict) -> dict:
    counts = {}
    for s in cat.get("slices", []):
        c = s.get("category", "vocal_funny")
        counts[c] = counts.get(c, 0) + 1
    cat.setdefault("stats", {})["by_category"] = counts
    cat["stats"]["total_slices"] = len(cat.get("slices", []))


_YT_SHORTS_CACHE: tuple[int, dict[str, dict]] = (-1, {})
_FOLEY_WAV_CACHE: dict[str, list[float]] = {}


def get_yt_shorts_row(iid: str) -> dict | None:
    global _YT_SHORTS_CACHE
    if not YT_SHORTS_CSV_PATH.is_file():
        return None
    mtime = int(YT_SHORTS_CSV_PATH.stat().st_mtime)
    if _YT_SHORTS_CACHE[0] != mtime:
        rows_by_id: dict[str, dict] = {}
        with YT_SHORTS_CSV_PATH.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("id"):
                    rows_by_id[row["id"]] = row
        _YT_SHORTS_CACHE = (mtime, rows_by_id)
    return _YT_SHORTS_CACHE[1].get(iid)
    save_json_atomic(SFX_CATALOG_PATH, cat)
    return cat


def scan_bounced_files() -> list[dict]:
    import wave
    out: list[dict] = []
    if not RAW_BOUNCED_DIR.is_dir():
        return out
    for wav_path in sorted(RAW_BOUNCED_DIR.glob("*.wav")):
        dur, sr, ch = 0.0, 44100, 1
        try:
            with wave.open(str(wav_path), "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                dur = round(wf.getnframes() / float(sr), 2)
        except Exception:
            pass
        out.append({
            "name": wav_path.name,
            "stem": wav_path.stem,
            "rel_path": str(wav_path.relative_to(WORKSPACE)),
            "duration_sec": dur,
            "sample_rate": sr,
            "channels": ch,
        })
    return out


def _probe_audio_duration_cached(p: Path, meta_entry: dict | None = None) -> float:
    import wave
    if meta_entry and meta_entry.get("duration_sec"):
        return round(float(meta_entry["duration_sec"]), 2)
    try:
        st = p.stat()
        key = (str(p), int(st.st_mtime), int(st.st_size))
    except Exception:
        return 0.0
    if key in _AUDIO_DUR_CACHE:
        return _AUDIO_DUR_CACHE[key]
    dur = 0.0
    if p.suffix.lower() == ".wav":
        try:
            with wave.open(str(p), "rb") as wf:
                dur = round(wf.getnframes() / float(wf.getframerate()), 2)
        except Exception:
            pass
    if dur <= 0.0:
        try:
            pr = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                capture_output=True, text=True, timeout=5,
            )
            dur = round(float(pr.stdout.strip()), 2)
        except Exception:
            dur = 0.0
    _AUDIO_DUR_CACHE[key] = dur
    return dur


def scan_ambient_files(sfx_cat: dict | None = None) -> list[dict]:
    title_map: dict[str, str] = {}
    try:
        import generate_ambients_lyria as gal
        title_map.update({s["id"]: s["title_ru"] for s in gal.AMBIENT_SPECS})
    except Exception:
        pass
    try:
        import generate_env_ambience as gea
        title_map.update(gea.ENV_TITLES_RU)
    except Exception:
        pass

    music_meta = load_json_safe(MUSIC_META_PATH, {}).get("items", {})

    out: list[dict] = []
    if RAW_AMBIENT_DIR.is_dir():
        for p in sorted(RAW_AMBIENT_DIR.iterdir()):
            if not p.is_file() or p.suffix.lower() not in AUDIO_EXTS:
                continue
            rel = str(p.relative_to(WORKSPACE))
            dur = _probe_audio_duration_cached(p, music_meta.get(rel))
            ru = title_map.get(p.stem, "")
            label = f"{p.stem} — {ru}" if ru else p.stem
            kind = "env" if p.stem.startswith("env_") else "music"
            out.append({
                "name": p.name,
                "label": label,
                "rel_path": rel,
                "duration_sec": dur,
                "source": "folder",
                "kind": kind,
            })

    if RAW_STYLOPHONE_DIR.is_dir():
        for p in sorted(RAW_STYLOPHONE_DIR.rglob("*")):
            if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in AUDIO_EXTS:
                continue
            rel = str(p.relative_to(WORKSPACE))
            dur = _probe_audio_duration_cached(p, music_meta.get(rel))
            pretty = p.stem.replace("_", " ")
            out.append({
                "name": p.name,
                "label": pretty,
                "sub_hint": "raw_sounds/stylophone",
                "rel_path": rel,
                "duration_sec": dur,
                "source": "stylophone",
                "kind": "stylophone",
            })

    if RAW_MUSIC_DIR.is_dir():
        for p in sorted(RAW_MUSIC_DIR.rglob("*")):
            if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in AUDIO_EXTS:
                continue
            rel = str(p.relative_to(WORKSPACE))
            rel_under_music = p.relative_to(RAW_MUSIC_DIR)
            top_sub = rel_under_music.parts[0] if len(rel_under_music.parts) > 1 else "music"
            if top_sub in ("kreamyme_ig", "kreamyme_jams", "openninja_8bit"):
                kind = top_sub
            else:
                kind = "kreamyme_jams"
            meta = music_meta.get(rel, {})
            dur = _probe_audio_duration_cached(p, meta)
            label = meta.get("label") or p.stem
            sub_hint = meta.get("sub_hint", "")
            out.append({
                "name": p.name,
                "label": label,
                "sub_hint": sub_hint,
                "rel_path": rel,
                "duration_sec": dur,
                "source": "music",
                "kind": kind,
            })

    lyria_gen_dir = WORKSPACE / "assets" / "music_lyria"
    if lyria_gen_dir.is_dir():
        for p in sorted(lyria_gen_dir.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in AUDIO_EXTS:
                continue
            rel = str(p.relative_to(WORKSPACE))
            is_alt = "alts" in p.relative_to(lyria_gen_dir).parts
            label = f"[ALT] {p.stem}" if is_alt else f"[Lyria] {p.stem}"
            out.append({
                "name": p.name,
                "label": label,
                "rel_path": rel,
                "duration_sec": 30.0,
                "source": "lyria_gen",
                "kind": "lyria_gen",
            })

    if sfx_cat:
        for s in sfx_cat.get("slices", []):
            if s.get("category") == "ambient_loop":
                out.append({
                    "name": s.get("filename", ""),
                    "label": f"[SFX] {s.get('label', s.get('filename', ''))}",
                    "rel_path": s.get("rel_path", ""),
                    "duration_sec": round((s.get("duration_ms") or 0) / 1000.0, 2),
                    "source": "sfx_catalog",
                    "kind": "sfx_catalog",
                })

    order = {
        "stylophone": 0,
        "env": 1,
        "kreamyme_jams": 2,
        "kreamyme_ig": 3,
        "openninja_8bit": 4,
        "music": 5,
        "lyria_gen": 6,
        "sfx_catalog": 7,
    }
    out.sort(key=lambda x: (order.get(x.get("kind", "music"), 4), x["label"].lower(), x["name"].lower()))
    return out


def with_bake_freshness(rec: dict) -> dict:
    out = dict(rec)
    try:
        import mux_sound_pack as msp
        cur_sig = msp.compute_bake_signature(out)
    except Exception:
        cur_sig = ""
    out["bake_is_fresh"] = bool(out.get("baked") and cur_sig and out.get("baked_sig") == cur_sig)
    return out


def scan_11labs_samples() -> list[dict]:
    """Scan assets/sfx_11labs/ recursively for ElevenLabs SFX V3 WAV/MP3 samples."""
    out: list[dict] = []
    if not SFX_11LABS_DIR.is_dir():
        return out
    for p in sorted(SFX_11LABS_DIR.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in AUDIO_EXTS:
            continue
        rel = str(p.relative_to(WORKSPACE))
        dur = _probe_audio_duration_cached(p, None)
        stem = p.stem
        pretty = re.sub(r"^day_\d+_", "", stem)
        pretty = re.sub(r"_v\d+$", "", pretty)
        pretty = pretty.replace("_", " ").strip() or stem
        out.append({
            "id": f"11l_{stem}",
            "filename": p.name,
            "rel_path": rel,
            "category": "elevenlabs",
            "auto_category": "elevenlabs",
            "auto_tag": "11labs",
            "label": pretty,
            "duration_sec": dur,
            "duration_ms": int(round(dur * 1000)) if dur > 0 else 0,
            "source": "elevenlabs",
        })
    return out


def _short_day_desc(cat_it: dict) -> str:
    txt = str(cat_it.get("caption_en") or cat_it.get("caption_clean") or "").replace("\n", " ")
    txt = re.sub(r"#\S+", "", txt)
    txt = re.sub(r"https?://\S+", "", txt)
    txt = re.sub(r"\b(Design|Character design|Animation|Illustration|Origami)\s+by\s+@?\S+", "", txt, flags=re.I)
    txt = re.sub(r"[^\x20-\x7E]+", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip(" .,:;!-—–")
    return (txt[:48] + "…") if len(txt) > 48 else txt


def scan_gen_audio_dir(rel_dir: str, prefer_full: bool = True, cat_by_id: dict | None = None) -> list[dict]:
    """Scan generated audio directory (e.g. assets/sfx_mirelo) including alts/ & subfolders with readable labels."""
    root = WORKSPACE / rel_dir
    out: list[dict] = []
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() not in AUDIO_EXTS:
            continue
        if prefer_full and p.stem.endswith(("_mirelo", "_mmaudio")):
            if (p.with_name(f"{p.stem}_full{p.suffix}")).is_file():
                continue
        rel = str(p.relative_to(WORKSPACE))
        rel_sub = p.relative_to(root)
        sub_prefix = f"[{rel_sub.parts[0]}] " if len(rel_sub.parts) > 1 else ""
        m = re.match(r"^(day_\d{3})(.*)$", p.stem)
        if m and cat_by_id and m.group(1) in cat_by_id:
            did = m.group(1)
            tail = re.sub(r"^_(mirelo|mmaudio)(_full)?", "", m.group(2))
            tail_str = f" [{tail.lstrip('_')}]" if tail.strip("_") else ""
            desc = _short_day_desc(cat_by_id[did])
            label = f"{sub_prefix}{did}{tail_str} — {desc}" if desc else f"{sub_prefix}{did}{tail_str}"
        else:
            label = f"{sub_prefix}{p.stem.replace('_', ' ')}"
        dur = _probe_audio_duration_cached(p, None)
        out.append({
            "name": p.name,
            "label": label,
            "rel_path": rel,
            "duration_sec": dur,
        })
    return out


def collect_sound_studio_payload() -> dict:
    sound_plan = load_sound_plan()
    sp_days = sound_plan.get("days", {})
    sfx_cat = load_sfx_catalog()
    live_bounced = scan_bounced_files()
    if live_bounced:
        sfx_cat["bounced_files"] = live_bounced
        sfx_cat.setdefault("stats", {})["bounced_files"] = len(live_bounced)
    live_11l = scan_11labs_samples()
    sfx_cat["elevenlabs_files"] = live_11l
    cats = list(sfx_cat.get("categories") or [])
    if not any(c.get("id") == "elevenlabs" for c in cats if isinstance(c, dict)):
        cats.insert(0, {"id": "elevenlabs", "title": "⚡ ElevenLabs (11Labs SFX)"})
    sfx_cat["categories"] = cats
    if live_11l:
        slices = list(sfx_cat.get("slices") or [])
        existing_rels = {s.get("rel_path") for s in slices if isinstance(s, dict)}
        for item in live_11l:
            if item["rel_path"] not in existing_rels:
                slices.append(item)
        sfx_cat["slices"] = slices
    ambient_files = scan_ambient_files(sfx_cat)
    catalog = load_json_safe(CATALOG_PATH, {"items": []})
    cat_by_id = {it["id"]: it for it in catalog.get("items", []) if it.get("id")}
    sfx_cat["mirelo_files"] = scan_gen_audio_dir("assets/sfx_mirelo", prefer_full=True, cat_by_id=cat_by_id)
    sfx_cat["mmaudio_files"] = scan_gen_audio_dir("assets/sfx_mmaudio", prefer_full=True, cat_by_id=cat_by_id)

    days: list[dict] = []
    try:
        import mux_sound_pack as msp
    except Exception:
        msp = None
    if YT_SHORTS_CSV_PATH.is_file():
        with YT_SHORTS_CSV_PATH.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                did = row["id"]
                cat_it = cat_by_id.get(did, {})
                cap_clean = (
                    cat_it.get("caption_en")
                    or cat_it.get("caption_clean")
                    or row.get("yt_title", "")
                )
                # Prefer rendered 9:16 H.264 MP4 (same duration as Layer 1 WAV for frame-locked sync)
                vid_rel = row["rel_path"] if (CTX.project_dir / row["rel_path"]).is_file() else f"output/shorts/videos/{row['filename']}"
                if not (WORKSPACE / vid_rel).is_file():
                    vid_rel = cat_it.get("primary_path", "")
                s_rec = dict(sp_days.get(did, {
                    "status": "pending",
                    "audio_rel": "",
                    "audio_mode": "auto_foley",
                    "audio_start_sec": 0.0,
                    "audio_pitch_st": 0.0,
                    "ambient_rel": "",
                    "ambient_gain_db": -14.0,
                    "ambient_start_sec": 0.0,
                    "ambient_pitch_st": 0.0,
                    "suggested_preset": "pop_hit",
                    "layers": "",
                    "notes": "",
                    "offset_ms": 0,
                    "gain_db": 0.0,
                }))
                cur_sig = msp.compute_bake_signature(s_rec) if msp else ""
                s_rec["bake_is_fresh"] = bool(s_rec.get("baked") and cur_sig and s_rec.get("baked_sig") == cur_sig)
                mm_full_rel = f"assets/sfx_mmaudio/{did}_mmaudio_full.wav"
                mm_raw_rel = f"assets/sfx_mmaudio/{did}_mmaudio.wav"
                has_mm = (WORKSPACE / mm_full_rel).is_file()
                mr_full_rel = f"assets/sfx_mirelo/{did}_mirelo_full.wav"
                mr_raw_rel = f"assets/sfx_mirelo/{did}_mirelo.wav"
                has_mr = (WORKSPACE / mr_full_rel).is_file()
                ly_mp3_rel = f"assets/music_lyria/{did}_lyria.mp3"
                ly_wav_rel = f"assets/music_lyria/{did}_lyria.wav"
                ly_rel = ly_mp3_rel if (WORKSPACE / ly_mp3_rel).is_file() else (ly_wav_rel if (WORKSPACE / ly_wav_rel).is_file() else "")
                days.append({
                    "id": did,
                    "day_number": int(row["day_number"]),
                    "publish_date": row["publish_date"],
                    "filename": row["filename"],
                    "video_rel": vid_rel,
                    "source_duration_sec": row.get("source_duration_sec", ""),
                    "duration_sec": row.get("duration_sec", ""),
                    "pinned_holiday": row.get("pinned_holiday", ""),
                    "yt_title": row.get("yt_title", ""),
                    "yt_description": row.get("yt_description", ""),
                    "yt_tags": row.get("yt_tags", ""),
                    "caption_clean": cap_clean,
                    "mmaudio_rel": mm_full_rel if has_mm else "",
                    "mmaudio_raw_rel": mm_raw_rel if (WORKSPACE / mm_raw_rel).is_file() else "",
                    "mirelo_rel": mr_full_rel if has_mr else "",
                    "mirelo_raw_rel": mr_raw_rel if (WORKSPACE / mr_raw_rel).is_file() else "",
                    "lyria_rel": ly_rel,
                    "sound": s_rec,
                })
    return {
        "ok": True,
        "workspace": str(WORKSPACE),
        "days": days,
        "sfx_catalog": sfx_cat,
        "ambient_files": ambient_files,
    }


def export_sound_plan_csv() -> Path:
    payload = collect_sound_studio_payload()
    cols = [
        "day_number", "id", "publish_date", "pinned_holiday",
        "source_duration_sec", "duration_sec",
        "status", "audio_rel", "audio_start_sec", "ambient_rel", "ambient_gain_db", "ambient_start_sec",
        "suggested_preset", "layers", "notes",
        "caption_clean", "yt_tags",
    ]
    SOUND_PLAN_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    with SOUND_PLAN_CSV_PATH.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for d in payload["days"]:
            s = d["sound"]
            w.writerow({
                "day_number": d["day_number"],
                "id": d["id"],
                "publish_date": d["publish_date"],
                "pinned_holiday": d["pinned_holiday"],
                "source_duration_sec": d["source_duration_sec"],
                "duration_sec": d["duration_sec"],
                "status": s.get("status", "pending"),
                "audio_rel": s.get("audio_rel", ""),
                "audio_start_sec": s.get("audio_start_sec", 0.0),
                "ambient_rel": s.get("ambient_rel", ""),
                "ambient_gain_db": s.get("ambient_gain_db", -14.0),
                "ambient_start_sec": s.get("ambient_start_sec", 0.0),
                "suggested_preset": s.get("suggested_preset", ""),
                "layers": s.get("layers", ""),
                "notes": s.get("notes", ""),
                "caption_clean": d["caption_clean"],
                "yt_tags": d["yt_tags"],
            })
    return SOUND_PLAN_CSV_PATH


def load_rejected() -> dict:
    raw = load_json_safe(REJECTED_PATH, {})
    return raw.get("rejected", raw) if isinstance(raw, dict) else {}


def save_rejected(rejected: dict):
    save_json_atomic(REJECTED_PATH, {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "rejected": rejected,
    })


def load_suggestions() -> dict:
    return load_json_safe(SUGGESTIONS_PATH, {"suggestions": {}, "hq_by_folder": {}})


def load_release_plan() -> dict:
    raw = load_json_safe(RELEASE_PLAN_PATH, {})
    if not isinstance(raw, dict):
        raw = {}
    items = raw.get("items", {})
    if not isinstance(items, dict):
        items = {}
    return {
        "updated_at": raw.get("updated_at"),
        "start_date": raw.get("start_date", "2027-01-01"),
        "items": items,
    }


def save_release_plan(plan: dict):
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "start_date": plan.get("start_date", "2027-01-01"),
        "items": dict(sorted((plan.get("items") or {}).items())),
    }
    save_json_atomic(RELEASE_PLAN_PATH, payload)
    return payload


def is_plan_entry_active(cur: dict) -> bool:
    return bool(
        cur.get("rework")
        or cur.get("pin_date")
        or cur.get("needs_caption")
        or cur.get("replaced")
        or (cur.get("note") or "").strip()
        or (cur.get("rework_reason") or "").strip()
    )


def rel_to_workspace(p: Path) -> str:
    rp = p.resolve()
    try:
        return str(rp.relative_to(WORKSPACE.resolve()))
    except ValueError:
        return str(rp)


def probe_video_quick(p: Path) -> dict:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,pix_fmt,width,height",
        "-of", "json", str(p),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError(f"ffprobe failed on {p.name}: {r.stderr.strip()}")
    d = json.loads(r.stdout)
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v or not v.get("width") or not v.get("height"):
        raise RuntimeError(f"В файле нет видеопотока: {p.name}")
    return {
        "width": int(v["width"]),
        "height": int(v["height"]),
        "v_codec": v.get("codec_name"),
        "pix_fmt": v.get("pix_fmt"),
        "has_audio": a is not None,
        "a_codec": a.get("codec_name") if a else None,
    }


def prepare_replacement_video(src: Path, iid: str, date_str: str) -> dict:
    """
    Prepares a unified 1080x1080 replacement file in a temp path inside `media_1080/`.
    - Exact 1080x1080 .mp4/.mov/.m4v -> lossless byte copy
    - Square >1080 -> Lanczos downscale to 1080x1080 (.mp4, CRF 15)
    - Square <1080 -> 2x Lanczos + mild sharpen -> 1080x1080 (.mp4, CRF 15)
    - Non-square -> aspect-preserving fit + black pad to 1080x1080 (.mp4, CRF 15)
    """
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"Файл не найден: {src}")
    ext = src.suffix.lower()
    if ext not in VIDEO_EXTS:
        raise ValueError(f"Неподдерживаемый формат видео: {ext or '(без расширения)'}")

    src_meta = probe_video_quick(src)
    w, h = src_meta["width"], src_meta["height"]
    warning = ""

    if w == 1080 and h == 1080 and ext in (".mp4", ".mov", ".m4v"):
        action = "copied_1080"
        dst_ext = ext
        vf = None
    elif w == h and w > 1080:
        action = "downscaled_to_1080"
        dst_ext = ".mp4"
        vf = "scale=1080:1080:flags=lanczos,setsar=1"
    elif w == h and w < 1080:
        action = "upscaled_2x_sharpen_1080"
        dst_ext = ".mp4"
        vf = "scale=iw*2:ih*2:flags=lanczos,unsharp=5:5:0.5:5:5:0.0,scale=1080:1080:flags=lanczos,setsar=1"
    elif w == h:
        action = "transcoded_1080"
        dst_ext = ".mp4"
        vf = "scale=1080:1080:flags=lanczos,setsar=1"
    else:
        action = "padded_to_1080"
        dst_ext = ".mp4"
        vf = "scale=1080:1080:force_original_aspect_ratio=decrease:flags=lanczos,pad=1080:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
        warning = f"Исходник не квадратный ({w}×{h}) — подогнан в 1080×1080 с чёрными полями"

    MEDIA_1080_DIR.mkdir(parents=True, exist_ok=True)
    dst = MEDIA_1080_DIR / f"{iid}_{date_str}{dst_ext}"
    tmp = MEDIA_1080_DIR / f".__replace_{iid}_{os.getpid()}_{threading.get_ident()}{dst_ext}"
    if tmp.exists():
        tmp.unlink()

    try:
        if action == "copied_1080":
            shutil.copy2(src, tmp)
        else:
            def run_encode(force_aac: bool = False):
                cmd = [
                    "ffmpeg", "-y", "-v", "error",
                    "-i", str(src),
                    "-vf", vf,
                    "-map", "0:v:0",
                    "-map", "0:a:0?",
                    "-map_metadata", "0",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "15",
                    "-pix_fmt", "yuv420p",
                ]
                if src_meta["has_audio"]:
                    if src_meta["a_codec"] == "aac" and not force_aac:
                        cmd.extend(["-c:a", "copy"])
                    else:
                        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
                cmd.extend(["-movflags", "+faststart", str(tmp)])
                return subprocess.run(cmd, capture_output=True, text=True)

            r = run_encode(force_aac=False)
            if (r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0) and src_meta["has_audio"]:
                if tmp.exists():
                    tmp.unlink()
                r = run_encode(force_aac=True)
            if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
                raise RuntimeError(f"Ошибка конвертации FFmpeg ({action}): {r.stderr.strip()[:300]}")

        post = probe_any_media(tmp)
        if post.get("width") != 1080 or post.get("height") != 1080:
            raise RuntimeError(f"Проверка 1080×1080 не прошла: получено {post.get('width')}×{post.get('height')}")
        if not post.get("duration") or post["duration"] < 0.1:
            raise RuntimeError(f"Некорректная длительность видео: {post.get('duration')}s")
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass
        raise

    return {
        "tmp_path": tmp,
        "dst_path": dst,
        "action": action,
        "orig_width": w,
        "orig_height": h,
        "meta": post,
        "warning": warning,
    }


def write_catalog_csv(catalog: dict):
    csv_fields = [
        "id", "bucket", "day_number", "date", "datetime_utc", "default_status",
        "media_type", "media_count", "width", "height", "duration",
        "recommended_repeats", "target_duration_est", "has_real_audio",
        "story_day_group", "story_day_total", "primary_path", "primary_abs_path",
        "unified_action", "orig_width", "orig_height", "orig_source_path",
        "orig_day_id", "orig_date", "release_slot_type", "release_rework", "release_note",
        "caption_en", "caption_clean", "caption", "orig_caption", "notes",
    ]
    tmp_csv = CATALOG_CSV_PATH.with_suffix(".csv.tmp")
    with tmp_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
        w.writeheader()
        for it in catalog.get("items", []):
            w.writerow(it)
    tmp_csv.replace(CATALOG_CSV_PATH)


def write_schedule_csv(mapping: dict):
    sched_fields = [
        "new_id", "new_day_number", "new_date", "new_month", "new_filename",
        "slot_type", "pin_date", "pin_reason", "rework", "rework_reason", "note",
        "caption_en", "caption_full", "orig_day_id", "orig_date", "duration",
        "has_real_audio", "orig_caption", "replaced", "needs_caption",
    ]
    tmp_sched = SCHEDULE_CSV_PATH.with_suffix(".csv.tmp")
    with tmp_sched.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=sched_fields, extrasaction="ignore")
        w.writeheader()
        for row in mapping.get("items", []):
            w.writerow(row)
    tmp_sched.replace(SCHEDULE_CSV_PATH)


def rebuild_review_pages_safe(catalog: dict | None = None, overrides: dict | None = None):
    try:
        import build_release_plan_page
        build_release_plan_page.main()
    except Exception as e:
        print(f"[review] warning: failed rebuilding review/plan.html: {e}")
    try:
        import build_catalog
        cat = catalog if catalog is not None else load_json_safe(CATALOG_PATH, {"items": []})
        ov = overrides if overrides is not None else load_overrides()
        sug = load_suggestions()
        build_catalog.generate_review_html(cat, sug, ov)
    except Exception as e:
        print(f"[review] warning: failed rebuilding review/index.html: {e}")


def schedule_rebuild_review_pages(delay_sec: float = 1.0):
    """Coalesce static HTML rebuilds after rapid inline caption edits so auto-save feels instant."""
    global REBUILD_TIMER

    def _run():
        with STATE_LOCK:
            rebuild_review_pages_safe()

    with REBUILD_LOCK:
        if REBUILD_TIMER is not None:
            REBUILD_TIMER.cancel()
        t = threading.Timer(delay_sec, _run)
        t.daemon = True
        REBUILD_TIMER = t
        t.start()


def collect_plan_media_items() -> list[dict]:
    import build_release_plan_page
    return build_release_plan_page.collect_media_1080_items()


def sync_item_metadata_everywhere(
    iid: str,
    dst: Path,
    meta: dict,
    action: str,
    orig_source_rel: str,
    orig_w: int,
    orig_h: int,
    plan_entry: dict,
):
    now_iso = datetime.now(timezone.utc).isoformat()
    dst_rel = f"media_1080/{dst.name}"
    dst_abs = str(dst.resolve())
    repeats, target_dur = compute_loop_plan(meta.get("duration"), is_challenge=True)

    # 1. Update catalog.json & catalog.csv
    catalog = load_json_safe(CATALOG_PATH, {"items": []})
    cat_item = None
    for it in catalog.get("items", []):
        if it.get("bucket") == "challenge" and it.get("id") == iid:
            cat_item = it
            it["primary_path"] = dst_rel
            it["primary_abs_path"] = dst_abs
            it["media_type"] = meta.get("media_type", "video")
            it["width"] = meta.get("width") or 1080
            it["height"] = meta.get("height") or 1080
            it["duration"] = meta.get("duration")
            it["has_real_audio"] = bool(meta.get("has_real_audio"))
            it["needs_looping"] = bool(meta.get("duration") is not None and meta["duration"] < 5.5)
            it["recommended_repeats"] = repeats
            it["target_duration_est"] = target_dur
            it["unified_action"] = action
            it["orig_width"] = orig_w
            it["orig_height"] = orig_h
            it["orig_source_path"] = orig_source_rel
            it["release_rework"] = bool(plan_entry.get("rework"))
            it["release_slot_type"] = (
                "pinned" if plan_entry.get("pin_date")
                else ("rework" if plan_entry.get("rework") else "shuffled")
            )
            it["release_note"] = plan_entry.get("note", "")
            if it.get("media"):
                it["media"][0].update({
                    "rel_path": dst_rel,
                    "abs_path": dst_abs,
                    "source_note": f"unified_1080:{action}",
                    "exists": True,
                    "media_type": meta.get("media_type", "video"),
                    "width": meta.get("width") or 1080,
                    "height": meta.get("height") or 1080,
                    "duration": meta.get("duration"),
                    "fps": meta.get("fps"),
                    "has_audio_stream": bool(meta.get("has_audio_stream")),
                    "has_real_audio": bool(meta.get("has_real_audio")),
                    "max_volume_db": meta.get("max_volume_db"),
                    "size_bytes": meta.get("size_bytes"),
                })
            break

    catalog["generated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    save_json_atomic(CATALOG_PATH, catalog)
    write_catalog_csv(catalog)

    # 2. Update hq_overrides.json
    overrides = load_overrides()
    prev_ov = overrides.get(iid, {})
    overrides[iid] = {
        "id": iid,
        "path": dst_abs,
        "rel_path": dst_rel,
        "filename": dst.name,
        "linked_at": now_iso,
        **meta,
        "recommended_repeats": repeats,
        "target_duration_est": target_dur,
        "unified_action": action,
        "orig_source_path": orig_source_rel,
        "orig_width": orig_w,
        "orig_height": orig_h,
        "orig_day_id": (cat_item or prev_ov).get("orig_day_id", ""),
        "orig_date": (cat_item or prev_ov).get("orig_date", ""),
    }
    save_overrides(overrides)

    # 3. Update unified_1080_manifest.json
    if MANIFEST_PATH.exists():
        manifest = load_json_safe(MANIFEST_PATH, {})
        for row in manifest.get("items", []):
            if row.get("id") == iid:
                row["action"] = action
                row["orig_source_path"] = orig_source_rel
                row["orig_width"] = orig_w
                row["orig_height"] = orig_h
                row["dst_path"] = dst_abs
                row["dst_rel"] = dst_rel
                row["filename"] = dst.name
                row["meta"] = dict(meta)
                row["recommended_repeats"] = repeats
                row["target_duration_est"] = target_dur
                break
        manifest["generated_at_utc"] = now_iso
        save_json_atomic(MANIFEST_PATH, manifest)

    # 4. Update shuffle_mapping.json & schedule.csv
    if MAPPING_PATH.exists():
        mapping = load_json_safe(MAPPING_PATH, {})
        for row in mapping.get("items", []):
            if row.get("new_id") == iid:
                row["new_filename"] = dst.name
                row["new_rel_path"] = dst_rel
                row["slot_type"] = (
                    "pinned" if plan_entry.get("pin_date")
                    else ("rework" if plan_entry.get("rework") else "shuffled")
                )
                row["rework"] = bool(plan_entry.get("rework"))
                row["rework_reason"] = plan_entry.get("rework_reason", "")
                row["note"] = plan_entry.get("note", "")
                row["replaced"] = bool(plan_entry.get("replaced"))
                row["needs_caption"] = bool(plan_entry.get("needs_caption"))
                row["duration"] = meta.get("duration")
                row["has_real_audio"] = bool(meta.get("has_real_audio"))
                if cat_item is not None:
                    row["caption_en"] = cat_item.get("caption_en", "")
                    row["caption_clean"] = cat_item.get("caption_clean", "")
                    row["caption_full"] = cat_item.get("caption", "")
                    row["orig_caption"] = cat_item.get("orig_caption", "")
                break
        mapping["generated_at_utc"] = now_iso
        save_json_atomic(MAPPING_PATH, mapping)
        write_schedule_csv(mapping)

    return catalog, overrides


def clean_pasted_path(raw_path: str) -> str:
    s = (raw_path or "").strip()
    if not s:
        return ""
    if s.startswith("file://"):
        s = urllib.parse.unquote(urllib.parse.urlparse(s).path)
    # Handle shell-escaped paths dragged from macOS Finder into terminal/input
    if (s.startswith("'") and s.endswith("'")) or (s.startswith('"') and s.endswith('"')):
        s = s[1:-1]
    elif "\\ " in s:
        try:
            parts = shlex.split(s)
            if len(parts) == 1:
                s = parts[0]
        except Exception:
            s = s.replace("\\ ", " ")
    return os.path.expanduser(s)


def probe_any_media(p: Path) -> dict:
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"File not found: {p}")

    ext = p.suffix.lower()
    size_bytes = p.stat().st_size

    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        cmd = [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,codec_name", "-of", "json", str(p),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        w = h = codec = None
        try:
            s = json.loads(r.stdout)["streams"][0]
            w, h, codec = s.get("width"), s.get("height"), s.get("codec_name")
        except Exception:
            pass
        return {
            "exists": True,
            "media_type": "image",
            "codec": codec or ext.lstrip("."),
            "width": w,
            "height": h,
            "duration": None,
            "fps": None,
            "has_audio_stream": False,
            "has_real_audio": False,
            "max_volume_db": None,
            "size_bytes": size_bytes,
            "needs_browser_proxy": False,
        }

    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,pix_fmt,width,height,r_frame_rate:format=duration",
        "-of", "json", str(p),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    w = h = dur = fps = codec = pix_fmt = None
    has_audio_stream = False
    try:
        d = json.loads(r.stdout)
        v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
        a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
        if v:
            w, h = v.get("width"), v.get("height")
            fps = v.get("r_frame_rate")
            codec = v.get("codec_name")
            pix_fmt = v.get("pix_fmt")
        dur_raw = d.get("format", {}).get("duration")
        dur = round(float(dur_raw), 2) if dur_raw else None
        has_audio_stream = a is not None
    except Exception:
        pass

    has_real_audio = False
    max_vol = None
    if has_audio_stream:
        vr = subprocess.run(
            ["ffmpeg", "-i", str(p), "-af", "volumedetect", "-vn", "-f", "null", "-"],
            capture_output=True, text=True,
        )
        for line in vr.stderr.splitlines():
            if "max_volume:" in line:
                try:
                    max_vol = float(line.split("max_volume:")[1].strip().split()[0])
                    has_real_audio = max_vol > -60.0
                except Exception:
                    pass

    # Browser <video> reliably plays H.264 yuv420p MP4/M4V or GIF (via <img>).
    # ProRes/Animation/DNxHD MOVs or 10-bit/444 files benefit from a fast preview proxy.
    needs_proxy = (
        ext not in (".mp4", ".m4v", ".webm", ".gif")
        or (codec and codec.lower() not in ("h264", "vp8", "vp9", "av1", "gif"))
        or (pix_fmt and pix_fmt not in ("yuv420p", "yuvj420p", "bgra", "rgb24", "pal8"))
    )

    return {
        "exists": True,
        "media_type": "gif" if ext == ".gif" else "video",
        "codec": codec,
        "pix_fmt": pix_fmt,
        "width": w,
        "height": h,
        "duration": dur,
        "fps": fps,
        "has_audio_stream": has_audio_stream,
        "has_real_audio": has_real_audio,
        "max_volume_db": max_vol,
        "size_bytes": size_bytes,
        "needs_browser_proxy": needs_proxy,
    }


def ensure_browser_proxy(src: Path) -> Path:
    """Create a fast H.264 mp4 proxy for browser preview of MOV/ProRes/AVI files."""
    PROXY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    st = src.stat()
    key = hashlib.sha1(f"{src.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
    proxy = PROXY_CACHE_DIR / f"{key}.mp4"
    if proxy.exists() and proxy.stat().st_size > 0:
        return proxy
    tmp = proxy.with_suffix(".tmp.mp4")
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-i", str(src),
        "-vf", "scale='min(720,iw)':-2",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(tmp),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not tmp.exists():
        # Retry without audio if audio codec failed
        cmd_no_a = [
            "ffmpeg", "-y", "-v", "error", "-i", str(src),
            "-vf", "scale='min(720,iw)':-2",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(tmp),
        ]
        subprocess.run(cmd_no_a, check=True, capture_output=True, text=True)
    tmp.replace(proxy)
    return proxy


def osascript_pick_file(prompt: str, initial_dir: str | None = None) -> str | None:
    prompt_esc = prompt.replace('"', '\\"')
    default_loc = ""
    if initial_dir and Path(initial_dir).is_dir():
        dir_esc = str(Path(initial_dir)).replace('"', '\\"')
        default_loc = f' default location POSIX file "{dir_esc}"'
    script = (
        f'try\n'
        f'  set f to choose file with prompt "{prompt_esc}"{default_loc}\n'
        f'  return POSIX path of f\n'
        f'on error number -128\n'
        f'  return ""\n'
        f'end try'
    )
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "osascript failed")
    res = r.stdout.strip()
    return res or None


def osascript_pick_folder(prompt: str, initial_dir: str | None = None) -> str | None:
    prompt_esc = prompt.replace('"', '\\"')
    default_loc = ""
    if initial_dir and Path(initial_dir).is_dir():
        dir_esc = str(Path(initial_dir)).replace('"', '\\"')
        default_loc = f' default location POSIX file "{dir_esc}"'
    script = (
        f'try\n'
        f'  set f to choose folder with prompt "{prompt_esc}"{default_loc}\n'
        f'  return POSIX path of f\n'
        f'on error number -128\n'
        f'  return ""\n'
        f'end try'
    )
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "osascript failed")
    res = r.stdout.strip()
    return res or None


def extract_hints_from_filename(name: str, mtime_ts: float) -> dict:
    """Extract possible YYYY-MM-DD date or day number (1..365) from filename / mtime."""
    stem = Path(name).stem
    found_date = None
    # Patterns: 2017-03-28, 2017_03_28, 2017.03.28, 20170328, 28_03_2017, 28.03.17
    m = re.search(r"(201[789]|202[0-6])[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])", stem)
    if m:
        found_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    else:
        m2 = re.search(r"(0[1-9]|[12]\d|3[01])[-_.](0[1-9]|1[0-2])[-_.](201[789]|1[789])", stem)
        if m2:
            yr = m2.group(3)
            if len(yr) == 2:
                yr = "20" + yr
            found_date = f"{yr}-{m2.group(2)}-{m2.group(1)}"

    found_day = None
    md = re.search(r"(?:^|[^a-zA-Z0-9])(?:day|d|#)[-_.\s]*0*(\d{1,3})(?!\d)", stem, re.IGNORECASE)
    if md:
        v = int(md.group(1))
        if 1 <= v <= 365:
            found_day = v
    else:
        # Leading number like "042_walkcycle.mp4" or "42.mov"
        mlead = re.match(r"^0*(\d{1,3})(?!\d)", stem)
        if mlead:
            v = int(mlead.group(1))
            if 1 <= v <= 365:
                found_day = v

    mtime_date = datetime.fromtimestamp(mtime_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    return {"name_date": found_date, "name_day": found_day, "mtime_date": mtime_date}


def scan_hq_folder(folder: Path) -> dict:
    if not folder.exists() or not folder.is_dir():
        raise FileNotFoundError(f"Folder not found: {folder}")
    resolved_root = folder.resolve()
    ALLOWED_SCAN_DIRS.add(resolved_root)

    catalog = load_json_safe(CATALOG_PATH, {"items": []})
    by_date = {}
    by_day = {}
    for it in catalog.get("items", []):
        if it["bucket"] == "challenge":
            by_date[it["date"]] = it["id"]
            if it.get("day_number"):
                by_day[it["day_number"]] = it["id"]

    files = []
    for p in sorted(resolved_root.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        if p.suffix.lower() not in VIDEO_EXTS:
            continue
        st = p.stat()
        hints = extract_hints_from_filename(p.name, st.st_mtime)
        suggested_id = None
        match_reason = None
        if hints["name_day"] and hints["name_day"] in by_day:
            suggested_id = by_day[hints["name_day"]]
            match_reason = f"day #{hints['name_day']} in filename"
        elif hints["name_date"] and hints["name_date"] in by_date:
            suggested_id = by_date[hints["name_date"]]
            match_reason = f"date {hints['name_date']} in filename"
        elif hints["mtime_date"] in by_date:
            suggested_id = by_date[hints["mtime_date"]]
            match_reason = f"file date {hints['mtime_date']}"

        files.append({
            "path": str(p),
            "rel_to_scan": str(p.relative_to(resolved_root)),
            "name": p.name,
            "ext": p.suffix.lower(),
            "size_bytes": st.st_size,
            "mtime_date": hints["mtime_date"],
            "suggested_id": suggested_id,
            "match_reason": match_reason,
        })

    return {
        "folder": str(resolved_root),
        "count": len(files),
        "matched_count": sum(1 for f in files if f["suggested_id"]),
        "files": files,
    }


def is_path_allowed_for_streaming(p: Path) -> bool:
    try:
        rp = p.resolve()
    except Exception:
        return False
    if rp.suffix.lower() not in MEDIA_EXTS:
        return False
    # Allow anything inside workspace
    try:
        rp.relative_to(WORKSPACE.resolve())
        return True
    except ValueError:
        pass
    # Allow anything linked in hq_overrides.json
    overrides = load_overrides()
    for ov in overrides.values():
        ov_p = ov.get("path")
        if ov_p:
            try:
                if Path(ov_p).resolve() == rp:
                    return True
            except Exception:
                pass
    # Allow anything inside scanned folders
    for root in ALLOWED_SCAN_DIRS:
        try:
            rp.relative_to(root)
            return True
        except ValueError:
            pass
    # Also allow inside last_hq_dir / last_replacement_dir / last_audio_dir from settings
    settings = load_settings()
    for k in ("last_hq_dir", "last_scan_dir", "last_replacement_dir", "last_audio_dir"):
        d = settings.get(k)
        if d:
            try:
                rp.relative_to(Path(d).resolve())
                return True
            except Exception:
                pass
    # Also allow files explicitly referenced in widescreen_plan.json
    wsp = load_widescreen_plan().get("items", {})
    for rec in wsp.values():
        mp = rec.get("manual_path")
        if mp:
            try:
                cand = Path(mp) if Path(mp).is_absolute() else (WORKSPACE / mp)
                if cand.resolve() == rp:
                    return True
            except Exception:
                pass
    # Also allow files explicitly referenced in sound_plan.json
    sp = load_sound_plan().get("days", {})
    for rec in sp.values():
        for field in ("audio_rel", "ambient_rel"):
            ap = rec.get(field)
            if ap:
                try:
                    cand = Path(ap) if Path(ap).is_absolute() else (WORKSPACE / ap)
                    if cand.resolve() == rp:
                        return True
                except Exception:
                    pass
    return False


class ReviewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Quiet normal static requests, show errors/API calls cleanly
        msg = fmt % args
        if "/api/" in msg or not msg.startswith('"GET'):
            print(f"[review] {msg}")

    def send_json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def stream_file(self, file_path: Path):
        if not file_path.exists() or not file_path.is_file():
            self.send_error(404, "File not found")
            return
        file_size = file_path.stat().st_size
        ctype, _ = mimetypes.guess_type(str(file_path))
        if not ctype:
            ctype = "application/octet-stream"

        range_header = self.headers.get("Range")
        start = 0
        end = file_size - 1
        status = 200

        if range_header and range_header.startswith("bytes="):
            try:
                byte_range = range_header.split("=")[1].split(",")[0].strip()
                r_start, r_end = byte_range.split("-")
                if r_start:
                    start = int(r_start)
                if r_end:
                    end = min(int(r_end), file_size - 1)
                if start >= file_size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            except Exception:
                start = 0
                end = file_size - 1
                status = 200

        content_length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(content_length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        chunk_size = 64 * 1024
        with file_path.open("rb") as f:
            f.seek(start)
            remaining = content_length
            while remaining > 0:
                buf = f.read(min(chunk_size, remaining))
                if not buf:
                    break
                try:
                    self.wfile.write(buf)
                except (BrokenPipeError, ConnectionResetError):
                    break
                remaining -= len(buf)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/hub", "/hub/"):
            self.send_response(302)
            self.send_header("Location", "/studio/hub.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path in ("/review", "/review/", "/review/index.html"):
            page = CTX.pages_dir / "review.html"
            if page.is_file():
                self.stream_file(page)
            else:
                self._send_missing_page(
                    "Review & HQ Studio",
                    f"Каталог для проекта <code>{CTX.slug}</code> ещё не собран.",
                    f"python3 scripts/build_catalog.py --project {CTX.slug}",
                )
            return

        if path in ("/plan", "/plan/", "/review/plan.html"):
            page = CTX.pages_dir / "plan.html"
            if page.is_file():
                self.stream_file(page)
            else:
                self._send_missing_page(
                    "План релиза",
                    f"Страница плана для проекта <code>{CTX.slug}</code> ещё не собрана.",
                    f"python3 scripts/build_release_plan_page.py --project {CTX.slug}",
                )
            return

        if path in ("/sound", "/sound/", "/review/sound.html"):
            self.send_response(302)
            self.send_header("Location", "/studio/sound.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path in ("/widescreen", "/widescreen/", "/review/widescreen.html"):
            self.send_response(302)
            self.send_header("Location", "/studio/widescreen.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path in ("/shorts", "/shorts/"):
            page = CTX.shorts_dir / "preview.html"
            if page.is_file():
                self.send_response(302)
                self.send_header("Location", "/project/output/shorts/preview.html")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._send_missing_page(
                    "Shorts Pack (9:16)",
                    f"Манифесты Shorts для проекта <code>{CTX.slug}</code> ещё не собраны.",
                    f"python3 scripts/build_shorts_pack_manifests.py --project {CTX.slug}",
                )
            return

        if path in ("/compilations", "/compilations/"):
            page = CTX.compilations_dir / "preview.html"
            if page.is_file():
                self.send_response(302)
                self.send_header("Location", "/project/output/compilations/preview.html")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._send_missing_page(
                    "Компиляции (1:1)",
                    f"Еженедельные компиляции для проекта <code>{CTX.slug}</code> ещё не собраны.",
                    f"python3 scripts/build_weekly_compilations.py --project {CTX.slug}",
                )
            return

        if path == "/api/projects":
            self.send_json({
                "ok": True,
                "active": CTX.slug,
                "projects": list_projects(include_template=True),
            })
            return

        if path == "/api/hub/summary":
            self.send_json(collect_hub_summary())
            return

        if path == "/api/docs/read":
            rel = (qs.get("path") or [""])[0].strip()
            if not rel:
                self.send_json({"ok": False, "error": "Missing path"}, 400)
                return
            docs_root = (WORKSPACE / "docs").resolve()
            target = (WORKSPACE / rel).resolve()
            try:
                is_inside = target.is_relative_to(docs_root)
            except ValueError:
                is_inside = False
            if not is_inside or target.suffix.lower() != ".md":
                self.send_json({"ok": False, "error": "Access denied"}, 403)
                return
            if not target.is_file():
                self.send_json({"ok": False, "error": f"Not found: {rel}"}, 404)
                return
            text = target.read_text(encoding="utf-8", errors="replace")
            title = target.stem
            for line in text.splitlines():
                s = line.strip()
                if s.startswith("# "):
                    title = s[2:].strip()
                    break
            self.send_json({"ok": True, "path": rel, "title": title, "content": text})
            return

        if path == "/api/widescreen/state":
            with STATE_LOCK:
                self.send_json(collect_widescreen_state())
            return

        if path == "/api/widescreen/batch-status":
            with WIDESCREEN_BATCH_LOCK:
                snap = dict(WIDESCREEN_BATCH_STATE)
                snap["errors"] = list(WIDESCREEN_BATCH_STATE.get("errors", []))
            self.send_json({"ok": True, "batch_status": snap})
            return

        if path == "/api/widescreen/thumb":
            iid = (qs.get("id") or [""])[0]
            if not iid:
                self.send_error(400, "Missing id")
                return
            import render_widescreen as rws
            day_map = rws.load_day_info_map()
            day_info = day_map.get(iid)
            if not day_info:
                self.send_error(404, "Day not found")
                return
            raw_p = rws.resolve_raw_video(iid, day_info)
            if not raw_p:
                self.send_error(404, "Video not found")
                return
            try:
                dur = rws.probe_media(raw_p)["duration"] or 3.0
                jpg = ensure_widescreen_thumb(iid, raw_p, dur=dur)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            self.stream_file(jpg)
            return

        if path == "/api/widescreen/luts":
            import render_widescreen as rws
            self.send_json({"ok": True, "luts": rws.list_available_luts()})
            return

        if path == "/api/widescreen/fx-presets":
            with STATE_LOCK:
                self.send_json({"ok": True, "presets": load_widescreen_fx_presets()})
            return

        if path == "/api/widescreen/preview-frame":
            iid = (qs.get("id") or [""])[0]
            if not iid:
                self.send_error(400, "Missing id")
                return
            import render_widescreen as rws
            day_map = rws.load_day_info_map()
            day_info = day_map.get(iid)
            if not day_info:
                self.send_error(404, "Day not found")
                return
            params, fx_bypass = _extract_ws_query_params(qs)
            try:
                jpg = rws.render_preview_frame(iid, params, day_info, fx_bypass=fx_bypass)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            self.stream_file(jpg)
            return

        if path == "/api/widescreen/preview-video":
            iid = (qs.get("id") or [""])[0]
            if not iid:
                self.send_error(400, "Missing id")
                return
            import render_widescreen as rws
            day_map = rws.load_day_info_map()
            day_info = day_map.get(iid)
            if not day_info:
                self.send_error(404, "Day not found")
                return
            params, fx_bypass = _extract_ws_query_params(qs)
            try:
                mp4 = rws.render_preview_video(iid, params, day_info, fx_bypass=fx_bypass)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            self.stream_file(mp4)
            return

        if path == "/api/sound-studio":
            with STATE_LOCK:
                self.send_json(collect_sound_studio_payload())
            return

        if path == "/api/foley-timeline":
            iid = (qs.get("id") or [""])[0]
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            try:
                import generate_auto_foley as gaf
            except Exception as e:
                self.send_json({"ok": False, "error": f"Failed to import generate_auto_foley: {e}"}, 500)
                return
            with STATE_LOCK:
                day_row = get_yt_shorts_row(iid)
                if not day_row:
                    self.send_json({"ok": False, "error": f"Day not found: {iid}"}, 404)
                    return
                sp = load_sound_plan()
                cur = dict(sp.get("days", {}).get(iid, {}))
                preset = (qs.get("preset") or [""])[0] or cur.get("suggested_preset") or "pop_hit"
                seed_raw = (qs.get("seed") or [""])[0]
                seed = int(seed_raw) if seed_raw.lstrip("-").isdigit() else int(cur.get("foley_seed", 1))
                explicit_sfx_ids = cur.get("foley_sfx_ids") if isinstance(cur.get("foley_sfx_ids"), dict) else None
                sfx_cat = load_sfx_catalog()
                pool = gaf.build_sfx_pool(sfx_cat)
                sfx_by_id = gaf.build_sfx_index(sfx_cat)
                try:
                    plan = gaf.compute_day_foley_plan(
                        day_row,
                        preset,
                        seed,
                        pool,
                        explicit_sfx_ids=explicit_sfx_ids,
                        sfx_by_id=sfx_by_id,
                    )
                except Exception as e:
                    self.send_json({"ok": False, "error": str(e)}, 500)
                    return
            self.send_json({
                "ok": True,
                "id": iid,
                "preset": plan["preset"],
                "seed": plan["seed"],
                "duration_sec": plan["duration_sec"],
                "source_duration_sec": plan["source_duration_sec"],
                "loop_mode": plan["loop_mode"],
                "sfx_ids": plan["sfx_ids"],
                "sfx_rels": plan["sfx_rels"],
                "slot_counts": plan["slot_counts"],
                "events": plan["events"],
            })
            return

        if path == "/api/ping":
            self.send_json({
                "ok": True,
                "mode": "server",
                "workspace": str(WORKSPACE),
            })
            return

        if path == "/api/projects/select":
            slug = str(body.get("slug") or "").strip()
            if not slug:
                self.send_json({"ok": False, "error": "Missing slug"}, 400)
                return
            try:
                with STATE_LOCK:
                    new_ctx = load_project(slug)
                    apply_project_context(new_ctx)
                    if not new_ctx.is_template:
                        set_active_project(new_ctx.slug)
                    summary = collect_hub_summary()
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 404)
                return
            self.send_json({"ok": True, "active": CTX.slug, "summary": summary})
            return

        if path == "/api/projects/create":
            slug = str(body.get("slug") or "").strip()
            title = str(body.get("title") or "").strip()
            if not slug or not title:
                self.send_json({"ok": False, "error": "Slug and title are required"}, 400)
                return
            tags_raw = body.get("hashtags") or []
            if isinstance(tags_raw, str):
                tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
            else:
                tags = [str(t).strip() for t in tags_raw if str(t).strip()]
            try:
                with STATE_LOCK:
                    new_ctx = create_project(
                        slug=slug,
                        title=title,
                        handle=str(body.get("handle") or ""),
                        launch_date=str(body.get("launch_date") or "2027-01-01"),
                        total_days=int(body.get("total_days") or 100),
                        watermark=str(body.get("watermark") or "") or None,
                        hashtags=tags or None,
                        activate=True,
                    )
                    apply_project_context(new_ctx)
                    summary = collect_hub_summary()
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
                return
            self.send_json({"ok": True, "active": CTX.slug, "summary": summary})
            return

        if path == "/api/plan":
            with STATE_LOCK:
                plan = load_release_plan()
                media_items = collect_plan_media_items()
                self.send_json({
                    "ok": True,
                    "api_version": 2,
                    "capabilities": ["replace_media", "revert_media", "update_caption", "needs_caption"],
                    "workspace": str(WORKSPACE),
                    "plan": plan,
                    "media_items": media_items,
                })
            return

        if path == "/api/state":
            with STATE_LOCK:
                cat = load_json_safe(CATALOG_PATH, {"items": []})
                captions_map = {
                    it["id"]: {
                        "caption_en": it.get("caption_en", ""),
                        "caption_clean": it.get("caption_clean", ""),
                        "hashtags": it.get("hashtags", []),
                        "caption": it.get("caption", ""),
                    }
                    for it in cat.get("items", [])
                    if it.get("id")
                }
                self.send_json({
                    "workspace": str(WORKSPACE),
                    "decisions": load_decisions(),
                    "overrides": load_overrides(),
                    "rejected": load_rejected(),
                    "suggestions_meta": load_suggestions(),
                    "settings": load_settings(),
                    "captions": captions_map,
                })
            return

        if path == "/api/media":
            raw_p = (qs.get("path") or [""])[0]
            want_proxy = (qs.get("proxy") or ["1"])[0] != "0"
            if not raw_p:
                self.send_error(400, "Missing path")
                return
            p = Path(raw_p)
            if not p.is_absolute():
                p = (WORKSPACE / p).resolve()
            if not is_path_allowed_for_streaming(p):
                self.send_error(403, "Path not allowed")
                return
            if not p.exists():
                self.send_error(404, "File not found")
                return
            serve_path = p
            if want_proxy and p.suffix.lower() in VIDEO_EXTS and p.suffix.lower() != ".gif":
                # Check if override metadata already says needs_browser_proxy, or check extension
                overrides = load_overrides()
                needs_proxy = p.suffix.lower() not in (".mp4", ".m4v", ".webm")
                rp_str = str(p.resolve())
                for ov in overrides.values():
                    if ov.get("path") == rp_str:
                        needs_proxy = bool(ov.get("needs_browser_proxy", needs_proxy))
                        break
                if not needs_proxy:
                    sug_all = load_suggestions().get("suggestions", {})
                    for s_obj in sug_all.values():
                        for cand in s_obj.get("candidates", []):
                            if cand.get("path") == str(p):
                                needs_proxy = bool(cand.get("needs_browser_proxy", False))
                                break
                        if needs_proxy:
                            break
                if needs_proxy:
                    try:
                        serve_path = ensure_browser_proxy(p)
                    except Exception as e:
                        print(f"[review] proxy transcode failed for {p}: {e}")
            self.stream_file(serve_path)
            return

        # Serve active project static files under /project/*
        if path.startswith("/project/"):
            rel_p = urllib.parse.unquote(path[len("/project/"):].lstrip("/"))
            target = (CTX.project_dir / rel_p).resolve()
            try:
                target.relative_to(CTX.project_dir.resolve())
            except ValueError:
                self.send_error(403, "Forbidden")
                return
            if target.is_dir():
                target = target / "index.html"
            self.stream_file(target)
            return

        # Serve workspace static files
        rel = urllib.parse.unquote(path.lstrip("/"))
        target = (WORKSPACE / rel).resolve()
        try:
            target.relative_to(WORKSPACE.resolve())
        except ValueError:
            self.send_error(403, "Forbidden")
            return
        if target.is_dir():
            target = target / "index.html"
        self.stream_file(target)

    def _send_missing_page(self, title: str, message_html: str, command: str) -> None:
        html_doc = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="color-scheme" content="dark">
<title>{title} — Art Launch Studio</title>
<link rel="stylesheet" href="/studio/studio_nav.css">
<script src="/studio/studio_nav.js" defer></script>
<style>
  body {{ margin:0; background:#0b0c10; color:#eef0f6; font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text",Inter,sans-serif; }}
  main {{ max-width:680px; margin:72px auto; padding:28px; background:#131620; border:1px solid #262b3d; border-radius:16px; }}
  h1 {{ margin:0 0 10px; font-size:22px; }}
  p {{ color:#939bb4; line-height:1.55; }}
  pre {{ background:#090b10; border:1px solid #262b3d; border-radius:10px; padding:12px 14px; overflow-x:auto; color:#86efac; font-size:13px; }}
  code {{ color:#e2e8f0; }}
  a.btn {{ display:inline-block; margin-top:12px; padding:9px 14px; border-radius:9px; background:rgba(124,92,255,.22); border:1px solid rgba(124,92,255,.6); color:#f3efff; text-decoration:none; font-weight:600; font-size:13px; }}
</style>
</head>
<body>
<main>
  <h1>{title}</h1>
  <p>{message_html}</p>
  <p>Положи исходники в <code>projects/{CTX.slug}/sources/</code> и запусти:</p>
  <pre>{command}</pre>
  <a class="btn" href="/studio/hub.html">← Вернуться в Studio Hub</a>
</main>
</body>
</html>"""
        raw = html_doc.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            body = self.read_json_body()
        except Exception as e:
            self.send_json({"ok": False, "error": f"Invalid JSON: {e}"}, 400)
            return

        if path == "/api/projects/select":
            slug = str(body.get("slug") or "").strip()
            if not slug:
                self.send_json({"ok": False, "error": "Missing slug"}, 400)
                return
            try:
                with STATE_LOCK:
                    new_ctx = load_project(slug)
                    apply_project_context(new_ctx)
                    if not new_ctx.is_template:
                        set_active_project(new_ctx.slug)
                    summary = collect_hub_summary()
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 404)
                return
            self.send_json({"ok": True, "active": CTX.slug, "summary": summary})
            return

        if path == "/api/projects/create":
            slug = str(body.get("slug") or "").strip()
            title = str(body.get("title") or "").strip()
            if not slug or not title:
                self.send_json({"ok": False, "error": "Slug and title are required"}, 400)
                return
            tags_raw = body.get("hashtags") or []
            if isinstance(tags_raw, str):
                tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
            else:
                tags = [str(t).strip() for t in tags_raw if str(t).strip()]
            try:
                with STATE_LOCK:
                    new_ctx = create_project(
                        slug=slug,
                        title=title,
                        handle=str(body.get("handle") or ""),
                        launch_date=str(body.get("launch_date") or "2027-01-01"),
                        total_days=int(body.get("total_days") or 100),
                        watermark=str(body.get("watermark") or "") or None,
                        hashtags=tags or None,
                        activate=True,
                    )
                    apply_project_context(new_ctx)
                    summary = collect_hub_summary()
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
                return
            self.send_json({"ok": True, "active": CTX.slug, "summary": summary})
            return

        if path == "/api/plan":
            with STATE_LOCK:
                plan = load_release_plan()
                items = dict(plan.get("items") or {})
                if "start_date" in body and isinstance(body["start_date"], str):
                    plan["start_date"] = body["start_date"]
                if body.get("replace") and isinstance(body.get("items"), dict):
                    items = body["items"]
                elif isinstance(body.get("batch"), list):
                    for entry in body["batch"]:
                        iid = entry.get("id")
                        if not iid:
                            continue
                        cur = dict(items.get(iid, {}))
                        for k in PLAN_ITEM_KEYS:
                            if k in entry:
                                cur[k] = entry[k]
                        if is_plan_entry_active(cur):
                            items[iid] = cur
                        else:
                            items.pop(iid, None)
                elif body.get("id"):
                    iid = body["id"]
                    cur = dict(items.get(iid, {}))
                    for k in PLAN_ITEM_KEYS:
                        if k in body:
                            cur[k] = body[k]
                    if is_plan_entry_active(cur):
                        items[iid] = cur
                    else:
                        items.pop(iid, None)
                else:
                    self.send_json({"ok": False, "error": "Missing id, batch, or items"}, 400)
                    return
                plan["items"] = items
                saved = save_release_plan(plan)
            self.send_json({"ok": True, "plan": saved})
            return

        if path == "/api/pick-replacement":
            iid = body.get("id", "")
            label = body.get("label", iid)
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            settings = load_settings()
            init_candidates = [
                body.get("initial_dir"),
                settings.get("last_replacement_dir"),
                str(REPLACEMENTS_DIR) if REPLACEMENTS_DIR.is_dir() else None,
                settings.get("last_hq_dir"),
                str(WORKSPACE),
            ]
            init_dir = next((d for d in init_candidates if d and Path(d).is_dir()), str(WORKSPACE))
            try:
                chosen = osascript_pick_file(f"Выбери новое видео на замену для {label}", init_dir)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            if not chosen:
                self.send_json({"ok": True, "cancelled": True})
                return
            return self._replace_media_1080(iid, chosen)

        if path == "/api/replace-media":
            iid = body.get("id", "")
            raw_p = clean_pasted_path(body.get("path", ""))
            if not iid or not raw_p:
                self.send_json({"ok": False, "error": "Missing id or path"}, 400)
                return
            return self._replace_media_1080(iid, raw_p)

        if path == "/api/revert-media":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            return self._revert_media_1080(iid)

        if path == "/api/update-caption":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            return self._update_item_caption(iid, body)

        if path == "/api/sound-plan":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            allowed_keys = (
                "status", "audio_rel", "audio_mode", "audio_start_sec", "audio_pitch_st",
                "prev_auto_audio_rel", "manual_sfx_events", "manual_sfx_fx", "manual_sfx_gain_db", "mix_fx",
                "ambient_rel", "ambient_gain_db", "ambient_start_sec", "ambient_pitch_st",
                "suggested_preset", "layers", "notes", "offset_ms", "gain_db", "regen_flags",
                "ambient_bpm", "ambient_bpm_rel",
            )
            with STATE_LOCK:
                sp = load_sound_plan()
                days = sp.setdefault("days", {})
                cur = dict(days.get(iid, {}))
                for k in allowed_keys:
                    if k in body:
                        cur[k] = body[k]
                cur["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                days[iid] = cur
                save_sound_plan(sp)
            self.send_json({"ok": True, "id": iid, "entry": with_bake_freshness(cur)})
            return

        if path == "/api/sfx-item":
            sid = body.get("id", "")
            if not sid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            with STATE_LOCK:
                cat = load_sfx_catalog()
                target = next((s for s in cat.get("slices", []) if s.get("id") == sid), None)
                if not target:
                    self.send_json({"ok": False, "error": f"SFX not found: {sid}"}, 404)
                    return
                for k in ("label", "category", "notes", "favorite"):
                    if k in body:
                        target[k] = body[k]
                target["user_edited"] = True
                save_sfx_catalog(cat)
            self.send_json({"ok": True, "slice": target})
            return

        if path == "/api/pick-audio":
            iid = body.get("id", "")
            label = body.get("label", iid)
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            settings = load_settings()
            init_candidates = [
                settings.get("last_audio_dir"),
                str(RAW_BOUNCED_DIR) if RAW_BOUNCED_DIR.is_dir() else None,
                str(WORKSPACE / "raw_sounds") if (WORKSPACE / "raw_sounds").is_dir() else None,
                str(WORKSPACE),
            ]
            init_dir = next((d for d in init_candidates if d and Path(d).is_dir()), str(WORKSPACE))
            try:
                chosen = osascript_pick_file(f"Выбери аудиофайл (.wav/.mp3) для {label}", init_dir)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            if not chosen:
                self.send_json({"ok": True, "cancelled": True})
                return
            cp = Path(chosen).resolve()
            try:
                rel_or_abs = str(cp.relative_to(WORKSPACE.resolve()))
            except ValueError:
                rel_or_abs = str(cp)
            with STATE_LOCK:
                settings["last_audio_dir"] = str(cp.parent)
                save_settings(settings)
                ALLOWED_SCAN_DIRS.add(cp.parent)
                sp = load_sound_plan()
                days = sp.setdefault("days", {})
                cur = dict(days.get(iid, {}))
                cur["audio_rel"] = rel_or_abs
                if cur.get("status") in (None, "", "pending"):
                    cur["status"] = "manual_sfx"
                cur["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                days[iid] = cur
                save_sound_plan(sp)
            self.send_json({"ok": True, "id": iid, "entry": with_bake_freshness(cur)})
            return

        if path == "/api/pick-ambient":
            iid = body.get("id", "")
            label = body.get("label", iid)
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            settings = load_settings()
            init_candidates = [
                str(RAW_AMBIENT_DIR) if RAW_AMBIENT_DIR.is_dir() else None,
                settings.get("last_audio_dir"),
                str(WORKSPACE / "raw_sounds") if (WORKSPACE / "raw_sounds").is_dir() else None,
                str(WORKSPACE),
            ]
            init_dir = next((d for d in init_candidates if d and Path(d).is_dir()), str(WORKSPACE))
            try:
                chosen = osascript_pick_file(f"Выбери эмбиент-подложку (.wav/.mp3) для {label}", init_dir)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            if not chosen:
                self.send_json({"ok": True, "cancelled": True})
                return
            cp = Path(chosen).resolve()
            try:
                rel_or_abs = str(cp.relative_to(WORKSPACE.resolve()))
            except ValueError:
                rel_or_abs = str(cp)
            with STATE_LOCK:
                settings["last_audio_dir"] = str(cp.parent)
                save_settings(settings)
                ALLOWED_SCAN_DIRS.add(cp.parent)
                sp = load_sound_plan()
                days = sp.setdefault("days", {})
                cur = dict(days.get(iid, {}))
                cur["ambient_rel"] = rel_or_abs
                cur["ambient_start_sec"] = 0.0
                cur["ambient_pitch_st"] = 0.0
                cur.setdefault("ambient_gain_db", -14.0)
                cur["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                days[iid] = cur
                save_sound_plan(sp)
            self.send_json({"ok": True, "id": iid, "entry": with_bake_freshness(cur)})
            return

        if path == "/api/export-sound-csv":
            with STATE_LOCK:
                out_csv = export_sound_plan_csv()
            self.send_json({"ok": True, "csv_rel": str(out_csv.relative_to(WORKSPACE))})
            return

        if path == "/api/reroll-foley":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            try:
                import generate_auto_foley as gaf
            except Exception as e:
                self.send_json({"ok": False, "error": f"Failed to import generate_auto_foley: {e}"}, 500)
                return
            with STATE_LOCK:
                sp = load_sound_plan()
                days = sp.setdefault("days", {})
                cur = dict(days.get(iid, {}))
                preset = body.get("preset") or cur.get("suggested_preset") or "pop_hit"
                explicit_sfx_ids = body.get("sfx_ids") if isinstance(body.get("sfx_ids"), dict) else None
                explicit_pitches = body.get("sfx_pitches") if isinstance(body.get("sfx_pitches"), dict) else None
                explicit_gains = body.get("sfx_gains_db") if isinstance(body.get("sfx_gains_db"), dict) else None
                if explicit_sfx_ids or explicit_pitches or explicit_gains:
                    # Keep the exact same seed & accent timing when user tweaks sounds, pitches, or slot gains!
                    next_seed = int(cur.get("foley_seed", 1))
                    if not explicit_sfx_ids and isinstance(cur.get("foley_sfx_ids"), dict):
                        explicit_sfx_ids = cur["foley_sfx_ids"]
                    if explicit_pitches is None and isinstance(cur.get("foley_sfx_pitches"), dict):
                        explicit_pitches = cur["foley_sfx_pitches"]
                    if explicit_gains is None and isinstance(cur.get("foley_sfx_gains_db"), dict):
                        explicit_gains = cur["foley_sfx_gains_db"]
                elif body.get("seed") is not None:
                    next_seed = int(body.get("seed"))
                else:
                    next_seed = int(cur.get("foley_seed", 0)) + 1

                sfx_cat = load_sfx_catalog()
                pool = gaf.build_sfx_pool(sfx_cat)
                sfx_by_id = gaf.build_sfx_index(sfx_cat)
                day_row = get_yt_shorts_row(iid)
                if not day_row:
                    self.send_json({"ok": False, "error": f"Day not found in CSV: {iid}"}, 404)
                    return
                try:
                    res = gaf.render_day_foley(
                        day_row,
                        preset,
                        next_seed,
                        pool,
                        _FOLEY_WAV_CACHE,
                        explicit_sfx_ids=explicit_sfx_ids,
                        sfx_by_id=sfx_by_id,
                        slot_pitches=explicit_pitches,
                        slot_gains_db=explicit_gains,
                    )
                except Exception as e:
                    self.send_json({"ok": False, "error": str(e)}, 500)
                    return
                cur["status"] = "auto_sfx"
                cur["audio_rel"] = res["audio_rel"]
                cur["audio_mode"] = "auto_foley"
                cur["audio_start_sec"] = 0.0
                cur["audio_pitch_st"] = 0.0
                cur["suggested_preset"] = preset
                cur["foley_seed"] = next_seed
                cur["foley_sfx_ids"] = res["sfx_ids"]
                cur["foley_sfx_pitches"] = res["sfx_pitches"]
                cur["foley_sfx_gains_db"] = res["sfx_gains_db"]
                cur["foley_slot_counts"] = res["slot_counts"]
                cur["layers"] = res["layers_summary"]
                cur["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                days[iid] = cur
                save_sound_plan(sp)
            self.send_json({"ok": True, "id": iid, "entry": with_bake_freshness(cur), "foley": res})
            return

        if path == "/api/bake-day":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            try:
                import mux_sound_pack as msp
            except Exception as e:
                self.send_json({"ok": False, "error": f"Failed to import mux_sound_pack: {e}"}, 500)
                return
            with STATE_LOCK:
                sp = load_sound_plan()
                days = sp.setdefault("days", {})
                cur = dict(days.get(iid, {}))
                day_row = None
                if YT_SHORTS_CSV_PATH.is_file():
                    with YT_SHORTS_CSV_PATH.open("r", encoding="utf-8", newline="") as fh:
                        for row in csv.DictReader(fh):
                            if row["id"] == iid:
                                day_row = row
                                break
                if not day_row:
                    self.send_json({"ok": False, "error": f"Day not found: {iid}"}, 404)
                    return
                res = msp.mux_one(day_row, cur, dry_run=False)
                if not res.get("ok"):
                    self.send_json({"ok": False, "error": res.get("error", "Bake failed")}, 500)
                    return
                if res.get("skipped"):
                    self.send_json({"ok": False, "error": "Нет выбранного звука (ни Слоя 1, ни Слоя 2)"}, 400)
                    return
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                cur["baked"] = True
                cur["baked_at"] = now
                cur["baked_sig"] = res.get("baked_sig", "")
                if body.get("approve", True):
                    cur["status"] = "approved"
                cur["updated_at"] = now
                days[iid] = cur
                save_sound_plan(sp)
                out_entry = dict(cur)
                out_entry["bake_is_fresh"] = True
            self.send_json({"ok": True, "id": iid, "entry": out_entry})
            return

        if path == "/api/decision":
            with STATE_LOCK:
                decisions = load_decisions()
                if "items" in body and isinstance(body["items"], list):
                    for entry in body["items"]:
                        iid = entry.get("id")
                        if not iid:
                            continue
                        cur = decisions.get(iid, {})
                        if "status" in entry:
                            cur["status"] = entry["status"]
                        if "note" in entry:
                            cur["note"] = entry["note"]
                        decisions[iid] = cur
                else:
                    iid = body.get("id")
                    if not iid:
                        self.send_json({"ok": False, "error": "Missing id"}, 400)
                        return
                    cur = decisions.get(iid, {})
                    if "status" in body:
                        cur["status"] = body["status"]
                    if "note" in body:
                        cur["note"] = body["note"]
                    decisions[iid] = cur
                save_decisions(decisions)
            self.send_json({"ok": True})
            return

        if path == "/api/open-file":
            raw_p = clean_pasted_path(body.get("path", ""))
            if not raw_p:
                self.send_json({"ok": False, "error": "Missing path"}, 400)
                return
            p = Path(raw_p)
            if not p.is_absolute():
                p = (WORKSPACE / p).resolve()
            else:
                p = p.resolve()
            if not is_path_allowed_for_streaming(p):
                self.send_json({"ok": False, "error": "Path not allowed"}, 403)
                return
            if not p.exists():
                self.send_json({"ok": False, "error": f"Not found: {p}"}, 404)
                return
            subprocess.Popen(["open", str(p)])
            self.send_json({"ok": True, "path": str(p)})
            return

        if path == "/api/widescreen/decision":
            import render_widescreen as rws
            with STATE_LOCK:
                plan = load_widescreen_plan()
                items = dict(plan.get("items") or {})
                updated_ids: list[str] = []
                batch = body.get("batch")
                if isinstance(batch, list):
                    entries = batch
                elif body.get("id"):
                    entries = [body]
                else:
                    self.send_json({"ok": False, "error": "Missing id or batch"}, 400)
                    return
                for e in entries:
                    iid = e.get("id")
                    if not iid:
                        continue
                    cur = dict(items.get(iid, {}))
                    for k in WIDESCREEN_ENTRY_KEYS:
                        if k in e:
                            cur[k] = e[k]
                    if cur.get("mode"):
                        clamped = rws.clamp_params(cur)
                        cur.update(clamped)
                    cur["updated_at"] = datetime.now(timezone.utc).isoformat()
                    items[iid] = cur
                    updated_ids.append(iid)
                plan["items"] = items
                save_widescreen_plan(plan)
                state = collect_widescreen_state()
                by_id = {x["id"]: x for x in state["items"]}
            self.send_json({
                "ok": True,
                "updated": [by_id[i] for i in updated_ids if i in by_id],
                "counts": state["counts"],
            })
            return

        if path == "/api/widescreen/render":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            import render_widescreen as rws
            with STATE_LOCK:
                state = collect_widescreen_state()
                item = next((x for x in state["items"] if x["id"] == iid), None)
                if not item:
                    self.send_json({"ok": False, "error": f"Unknown id: {iid}"}, 404)
                    return
                entry = dict(item["entry"])
                # Allow unsaved parameter overrides in render call
                for k in WIDESCREEN_ENTRY_KEYS:
                    if k in body:
                        entry[k] = body[k]
                if not entry.get("mode"):
                    self.send_json({"ok": False, "error": "Сначала выбери режим (Кроп / Нарастить / Вручную / 16:9 бэкап)."}, 400)
                    return
            day_info = {
                "id": iid,
                "date": item["date"],
                "raw_rel": item["raw_rel"],
                "native_16x9": item["native_16x9"],
                "edge_hint": item["edge_hint"],
            }
            try:
                res = rws.render_day_widescreen(iid, entry, day_info, out_dir=WIDESCREEN_OUT_DIR)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            with STATE_LOCK:
                plan = load_widescreen_plan()
                items = plan.setdefault("items", {})
                cur = dict(items.get(iid, {}))
                cur.update(rws.clamp_params(entry))
                cur["rendered_rel"] = res["rel_path"]
                cur["rendered_at"] = res["rendered_at"]
                cur["rendered_sig"] = res["rendered_sig"]
                cur["rendered_size_bytes"] = res["size_bytes"]
                cur["rendered_duration"] = res["duration"]
                cur["rendered_has_audio"] = res["has_audio"]
                cur["updated_at"] = datetime.now(timezone.utc).isoformat()
                items[iid] = cur
                save_widescreen_plan(plan)
                new_state = collect_widescreen_state()
                updated_item = next((x for x in new_state["items"] if x["id"] == iid), None)
            self.send_json({
                "ok": True,
                "render": res,
                "item": updated_item,
                "counts": new_state["counts"],
            })
            return

        if path == "/api/widescreen/render-batch":
            ids = body.get("ids") if isinstance(body.get("ids"), list) else None
            started, msg = start_widescreen_batch_render(ids)
            with WIDESCREEN_BATCH_LOCK:
                snap = dict(WIDESCREEN_BATCH_STATE)
                snap["errors"] = list(WIDESCREEN_BATCH_STATE.get("errors", []))
            self.send_json({"ok": started, "message": msg, "batch_status": snap}, 200 if started else 409)
            return

        if path == "/api/widescreen/pick-manual":
            iid = body.get("id", "")
            label = body.get("label", iid)
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            settings = load_settings()
            init_candidates = [
                settings.get("last_widescreen_manual_dir"),
                str(WIDESCREEN_OUT_DIR) if WIDESCREEN_OUT_DIR.is_dir() else None,
                str(HQ_SOURCES_DIR) if HQ_SOURCES_DIR.is_dir() else None,
                str(WORKSPACE),
            ]
            init_dir = next((d for d in init_candidates if d and Path(d).is_dir()), str(WORKSPACE))
            try:
                chosen = osascript_pick_file(f"Выбери готовый 16:9 ролик для {label}", init_dir)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            if not chosen:
                self.send_json({"ok": True, "cancelled": True})
                return
            p = Path(chosen).resolve()
            if not p.is_file():
                self.send_json({"ok": False, "error": f"Файл не найден: {p}"}, 404)
                return
            import render_widescreen as rws
            meta = rws.probe_media(p)
            ALLOWED_SCAN_DIRS.add(p.parent)
            settings["last_widescreen_manual_dir"] = str(p.parent)
            save_json_atomic(SETTINGS_PATH, settings)
            try:
                rel_p = str(p.relative_to(WORKSPACE.resolve()))
            except ValueError:
                rel_p = str(p)
            with STATE_LOCK:
                plan = load_widescreen_plan()
                items = plan.setdefault("items", {})
                cur = dict(items.get(iid, {}))
                cur["mode"] = "manual"
                cur["manual_path"] = rel_p
                cur["manual_meta"] = meta
                cur["updated_at"] = datetime.now(timezone.utc).isoformat()
                items[iid] = cur
                save_widescreen_plan(plan)
                new_state = collect_widescreen_state()
                updated_item = next((x for x in new_state["items"] if x["id"] == iid), None)
            self.send_json({"ok": True, "item": updated_item, "counts": new_state["counts"]})
            return

        if path == "/api/widescreen/fx-presets":
            import render_widescreen as rws
            action = str(body.get("action") or "save").strip().lower()
            with STATE_LOCK:
                raw = load_json_safe(WIDESCREEN_FX_PRESETS_PATH, {"schema_version": 1, "presets": []})
                user_presets = list((raw.get("presets") or []) if isinstance(raw, dict) else [])
                if action == "save":
                    name = str(body.get("name") or "").strip()[:48]
                    if not name:
                        self.send_json({"ok": False, "error": "Укажи название пресета."}, 400)
                        return
                    fx_clean = rws.extract_fx_params(body.get("fx") or {})
                    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_").lower()[:24] or "preset"
                    pid = f"user_{slug}_{int(datetime.now(timezone.utc).timestamp())}"
                    user_presets.append({
                        "id": pid,
                        "name": name,
                        "fx": fx_clean,
                    })
                    save_user_widescreen_fx_presets(user_presets)
                    self.send_json({"ok": True, "id": pid, "presets": load_widescreen_fx_presets()})
                    return
                if action == "delete":
                    pid = str(body.get("id") or "").strip()
                    if not pid:
                        self.send_json({"ok": False, "error": "Missing preset id"}, 400)
                        return
                    new_list = [p for p in user_presets if str(p.get("id")) != pid]
                    if len(new_list) == len(user_presets):
                        self.send_json({"ok": False, "error": "Пресет не найден или встроенный."}, 404)
                        return
                    save_user_widescreen_fx_presets(new_list)
                    self.send_json({"ok": True, "presets": load_widescreen_fx_presets()})
                    return
                self.send_json({"ok": False, "error": f"Unknown action: {action}"}, 400)
                return

        if path == "/api/widescreen/rescan-sources":
            try:
                import match_source_projects as msp
                payload = msp.build_source_projects_index(write_file=True)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            with STATE_LOCK:
                new_state = collect_widescreen_state()
            self.send_json({
                "ok": True,
                "source_index_stats": payload.get("stats") or {},
                "counts": new_state["counts"],
                "items": new_state["items"],
            })
            return

        if path == "/api/reveal":
            raw_p = clean_pasted_path(body.get("path", ""))
            if not raw_p:
                self.send_json({"ok": False, "error": "Missing path"}, 400)
                return
            p = Path(raw_p)
            if not p.is_absolute():
                p = (WORKSPACE / p).resolve()
            if not p.exists():
                self.send_json({"ok": False, "error": f"Not found: {p}"}, 404)
                return
            subprocess.Popen(["open", "-R", str(p)])
            self.send_json({"ok": True, "path": str(p)})
            return

        if path == "/api/pick-hq":
            iid = body.get("id", "")
            label = body.get("label", iid)
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            settings = load_settings()
            init_dir = body.get("initial_dir") or settings.get("last_hq_dir") or str(WORKSPACE)
            try:
                chosen = osascript_pick_file(f"Выбери HQ исходник для {label}", init_dir)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            if not chosen:
                self.send_json({"ok": True, "cancelled": True})
                return
            return self._link_hq_path(iid, chosen, body.get("is_challenge", True))

        if path == "/api/link-hq":
            iid = body.get("id", "")
            raw_p = clean_pasted_path(body.get("path", ""))
            if not iid or not raw_p:
                self.send_json({"ok": False, "error": "Missing id or path"}, 400)
                return
            return self._link_hq_path(iid, raw_p, body.get("is_challenge", True))

        if path == "/api/unlink-hq":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            with STATE_LOCK:
                overrides = load_overrides()
                overrides.pop(iid, None)
                save_overrides(overrides)
            self.send_json({"ok": True, "id": iid})
            return

        if path == "/api/reject-suggestion":
            iid = body.get("id", "")
            if not iid:
                self.send_json({"ok": False, "error": "Missing id"}, 400)
                return
            with STATE_LOCK:
                rejected = load_rejected()
                if body.get("reset"):
                    rejected.pop(iid, None)
                else:
                    rejected[iid] = {
                        "rejected_at": datetime.now(timezone.utc).isoformat(),
                        "path": body.get("path", ""),
                    }
                save_rejected(rejected)
            self.send_json({"ok": True, "id": iid, "rejected": rejected.get(iid)})
            return

        if path == "/api/pick-folder":
            settings = load_settings()
            init_dir = settings.get("last_scan_dir") or settings.get("last_hq_dir") or str(Path.home())
            try:
                chosen = osascript_pick_folder(f"Выбери папку с HQ исходниками {CTX.title}", init_dir)
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            if not chosen:
                self.send_json({"ok": True, "cancelled": True})
                return
            with STATE_LOCK:
                settings["last_scan_dir"] = chosen
                save_settings(settings)
            try:
                result = scan_hq_folder(Path(chosen))
                self.send_json({"ok": True, **result})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/scan-hq-folder":
            raw_f = clean_pasted_path(body.get("folder", ""))
            if not raw_f:
                self.send_json({"ok": False, "error": "Missing folder"}, 400)
                return
            try:
                result = scan_hq_folder(Path(raw_f))
                with STATE_LOCK:
                    settings = load_settings()
                    settings["last_scan_dir"] = result["folder"]
                    save_settings(settings)
                self.send_json({"ok": True, **result})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
            return

        self.send_json({"ok": False, "error": f"Unknown endpoint: {path}"}, 404)

    def _link_hq_path(self, iid: str, path_str: str, is_challenge: bool):
        p = Path(path_str)
        if not p.is_absolute():
            p = (WORKSPACE / p).resolve()
        else:
            p = p.resolve()

        try:
            meta = probe_any_media(p)
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
            return

        rel_from_hq = None
        try:
            rel_from_hq = str(p.relative_to(HQ_SOURCES_DIR.resolve()))
        except Exception:
            pass

        repeats, target_dur = compute_loop_plan(meta.get("duration"), is_challenge=is_challenge)
        record = {
            "id": iid,
            "path": str(p),
            "rel_path": rel_from_hq,
            "filename": p.name,
            "linked_at": datetime.now(timezone.utc).isoformat(),
            **meta,
            "recommended_repeats": repeats,
            "target_duration_est": target_dur,
        }

        with STATE_LOCK:
            overrides = load_overrides()
            overrides[iid] = record
            save_overrides(overrides)
            settings = load_settings()
            settings["last_hq_dir"] = str(p.parent)
            save_settings(settings)

        self.send_json({"ok": True, "override": record})

    def _replace_media_1080(self, iid: str, path_str: str):
        src = Path(path_str)
        if not src.is_absolute():
            src = (WORKSPACE / src).resolve()
        else:
            src = src.resolve()

        if not src.exists() or not src.is_file():
            self.send_json({"ok": False, "error": f"Файл не найден: {src}"}, 400)
            return

        # Guard against picking the already active media_1080 file for the same day
        try:
            if src.parent == MEDIA_1080_DIR.resolve() and src.name.startswith(f"{iid}_"):
                self.send_json({"ok": False, "error": "Выбран уже текущий файл этого дня в media_1080/"}, 400)
                return
        except Exception:
            pass

        # Resolve target date string from catalog or existing media_1080 file
        catalog_peek = load_json_safe(CATALOG_PATH, {"items": []})
        cat_peek = next(
            (it for it in catalog_peek.get("items", []) if it.get("bucket") == "challenge" and it.get("id") == iid),
            None,
        )
        existing_peek = sorted(
            p for p in MEDIA_1080_DIR.glob(f"{iid}_*")
            if p.is_file() and not p.name.startswith(".")
        )
        date_str = (cat_peek or {}).get("date") or (existing_peek[0].stem[8:18] if existing_peek else "")
        if not date_str:
            self.send_json({"ok": False, "error": f"Не найдена запись в каталоге для {iid}"}, 404)
            return

        try:
            prep = prepare_replacement_video(src, iid, date_str)
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
            return

        tmp_path: Path = prep["tmp_path"]
        dst_path: Path = prep["dst_path"]

        try:
            with STATE_LOCK:
                existing_files = sorted(
                    p for p in MEDIA_1080_DIR.glob(f"{iid}_*")
                    if p.is_file() and not p.name.startswith(".")
                )
                plan = load_release_plan()
                plan_items = dict(plan.get("items") or {})
                cur_entry = dict(plan_items.get(iid, {}))

                catalog_now = load_json_safe(CATALOG_PATH, {"items": []})
                cat_now = next(
                    (it for it in catalog_now.get("items", []) if it.get("bucket") == "challenge" and it.get("id") == iid),
                    None,
                )

                # Back up the original media_1080 file once (first replacement for this day)
                if not cur_entry.get("backup_path") and existing_files:
                    orig_file = existing_files[0]
                    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
                    bak_dst = BACKUPS_DIR / orig_file.name
                    if bak_dst.exists():
                        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                        bak_dst = BACKUPS_DIR / f"{orig_file.stem}_{ts_tag}{orig_file.suffix}"
                    bak_tmp = bak_dst.with_name(f".__bak_{bak_dst.name}")
                    shutil.copy2(orig_file, bak_tmp)
                    bak_tmp.replace(bak_dst)

                    cur_entry["backup_path"] = rel_to_workspace(bak_dst)
                    cur_entry["backup_orig_filename"] = orig_file.name
                    cur_entry["prev_rework"] = bool(cur_entry.get("rework", True))
                    cur_entry["prev_rework_reason"] = cur_entry.get("rework_reason", "")
                    cur_entry["prev_orig_source_path"] = (cat_now or {}).get("orig_source_path", "")
                    cur_entry["prev_unified_action"] = (cat_now or {}).get("unified_action", "")
                    cur_entry["prev_orig_width"] = (cat_now or {}).get("orig_width")
                    cur_entry["prev_orig_height"] = (cat_now or {}).get("orig_height")

                # Atomically move new file into media_1080 and touch mtime to bust caches
                tmp_path.replace(dst_path)
                os.utime(dst_path, None)

                # Remove old file if extension changed (e.g. .mov -> .mp4)
                dst_resolved = dst_path.resolve()
                for old_f in existing_files:
                    try:
                        if old_f.resolve() != dst_resolved and old_f.exists():
                            old_f.unlink()
                    except Exception:
                        pass

                now_iso = datetime.now(timezone.utc).isoformat()
                src_rel = rel_to_workspace(src)
                cur_entry["rework"] = False
                cur_entry["rework_reason"] = ""
                cur_entry["replaced"] = True
                cur_entry["replaced_at"] = now_iso
                cur_entry["replaced_from"] = src_rel
                cur_entry["replaced_action"] = prep["action"]
                cur_entry["needs_caption"] = True

                plan_items[iid] = cur_entry
                plan["items"] = plan_items
                save_release_plan(plan)

                settings = load_settings()
                settings["last_replacement_dir"] = str(src.parent)
                save_settings(settings)
                ALLOWED_SCAN_DIRS.add(src.parent.resolve())

                # Re-probe final dst to ensure exact size/mtime metadata
                final_meta = probe_any_media(dst_path)
                catalog_updated, overrides_updated = sync_item_metadata_everywhere(
                    iid=iid,
                    dst=dst_path,
                    meta=final_meta,
                    action=prep["action"],
                    orig_source_rel=src_rel,
                    orig_w=prep["orig_width"],
                    orig_h=prep["orig_height"],
                    plan_entry=cur_entry,
                )
                rebuild_review_pages_safe(catalog_updated, overrides_updated)
                updated_item = next(
                    (x for x in collect_plan_media_items() if x["id"] == iid),
                    None,
                )
        except Exception as e:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            self.send_json({"ok": False, "error": f"Не удалось заменить файл: {e}"}, 500)
            return

        self.send_json({
            "ok": True,
            "id": iid,
            "item": updated_item,
            "plan_entry": cur_entry,
            "action": prep["action"],
            "warning": prep["warning"],
        })

    def _revert_media_1080(self, iid: str):
        with STATE_LOCK:
            plan = load_release_plan()
            plan_items = dict(plan.get("items") or {})
            cur_entry = dict(plan_items.get(iid, {}))
            bak_rel = cur_entry.get("backup_path")
            if not bak_rel:
                self.send_json({"ok": False, "error": "Для этого дня нет сохранённого бэкапа"}, 400)
                return

            bak_path = Path(bak_rel)
            if not bak_path.is_absolute():
                bak_path = (WORKSPACE / bak_path).resolve()
            if not bak_path.exists() or not bak_path.is_file():
                self.send_json({"ok": False, "error": f"Файл бэкапа не найден: {bak_rel}"}, 404)
                return

            restore_name = cur_entry.get("backup_orig_filename") or bak_path.name
            dst_path = MEDIA_1080_DIR / restore_name
            tmp_path = MEDIA_1080_DIR / f".__revert_{iid}_{os.getpid()}_{threading.get_ident()}{dst_path.suffix}"
            try:
                shutil.copy2(bak_path, tmp_path)
                restored_meta = probe_any_media(tmp_path)
                existing_files = sorted(
                    p for p in MEDIA_1080_DIR.glob(f"{iid}_*")
                    if p.is_file() and not p.name.startswith(".")
                )
                tmp_path.replace(dst_path)
                os.utime(dst_path, None)
                dst_resolved = dst_path.resolve()
                for old_f in existing_files:
                    try:
                        if old_f.resolve() != dst_resolved and old_f.exists():
                            old_f.unlink()
                    except Exception:
                        pass
            except Exception as e:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except Exception:
                        pass
                self.send_json({"ok": False, "error": f"Ошибка отката: {e}"}, 500)
                return

            prev_rework = bool(cur_entry.get("prev_rework", True))
            prev_reason = cur_entry.get("prev_rework_reason", "") if prev_rework else ""
            prev_src = cur_entry.get("prev_orig_source_path", "")
            prev_action = cur_entry.get("prev_unified_action") or "copied_1080"
            prev_w = cur_entry.get("prev_orig_width") or restored_meta.get("width") or 1080
            prev_h = cur_entry.get("prev_orig_height") or restored_meta.get("height") or 1080

            new_entry = {
                "rework": prev_rework,
                "rework_reason": prev_reason,
                "pin_date": bool(cur_entry.get("pin_date")),
                "pinned_mmdd": cur_entry.get("pinned_mmdd", ""),
                "note": cur_entry.get("note", ""),
                "needs_caption": False,
                "replaced": False,
            }
            if is_plan_entry_active(new_entry):
                plan_items[iid] = new_entry
            else:
                plan_items.pop(iid, None)
            plan["items"] = plan_items
            save_release_plan(plan)

            catalog_updated, overrides_updated = sync_item_metadata_everywhere(
                iid=iid,
                dst=dst_path,
                meta=restored_meta,
                action=prev_action,
                orig_source_rel=prev_src,
                orig_w=prev_w,
                orig_h=prev_h,
                plan_entry=new_entry,
            )
            rebuild_review_pages_safe(catalog_updated, overrides_updated)
            updated_item = next(
                (x for x in collect_plan_media_items() if x["id"] == iid),
                None,
            )

        self.send_json({
            "ok": True,
            "id": iid,
            "item": updated_item,
            "plan_entry": new_entry,
        })

    def _update_item_caption(self, iid: str, body: dict):
        has_full_only = "full_caption" in body and "caption_en" not in body
        if has_full_only:
            raw_full = str(body.get("full_caption") or "").strip()
            tags_found = re.findall(r"#[^\s#,]+", raw_full)
            clean_text = re.sub(r"(?:\s*#[^\s#,]+)+", "", raw_full).strip()
            caption_en = clean_text
            raw_tags = tags_found
        else:
            caption_en = (body.get("caption_en") or "").strip()
            raw_tags = body.get("hashtags", "")

        if isinstance(raw_tags, list):
            tokens = [str(t).strip() for t in raw_tags if str(t).strip()]
        else:
            tokens = [t.strip() for t in re.split(r"[\s,]+", str(raw_tags or "")) if t.strip()]

        clean_tags: list[str] = []
        seen_tags: set[str] = set()
        for t in tokens:
            if not t.startswith("#"):
                t = "#" + t
            tl = t.lower()
            if tl not in seen_tags:
                seen_tags.add(tl)
                clean_tags.append(t)

        tags_line = " ".join(clean_tags)
        if caption_en and tags_line:
            full_caption = f"{caption_en}\n\n{tags_line}"
        else:
            full_caption = caption_en or tags_line

        mark_done = bool(body.get("mark_done", False))
        explicit_needs_caption = body.get("needs_caption") if "needs_caption" in body else None
        sync_rebuild = bool(body.get("sync_rebuild", False))

        with STATE_LOCK:
            catalog = load_json_safe(CATALOG_PATH, {"items": []})
            cat_item = None
            for it in catalog.get("items", []):
                if it.get("id") == iid:
                    cat_item = it
                    if "orig_caption" not in it:
                        it["orig_caption"] = it.get("caption", "")
                    it["caption_en"] = caption_en
                    it["caption_clean"] = caption_en
                    it["hashtags"] = clean_tags
                    it["caption"] = full_caption
                    break
            if cat_item is None:
                self.send_json({"ok": False, "error": f"Не найден элемент каталога: {iid}"}, 404)
                return

            catalog["generated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            save_json_atomic(CATALOG_PATH, catalog)
            write_catalog_csv(catalog)

            cur_entry = {}
            if cat_item.get("bucket") == "challenge":
                plan = load_release_plan()
                plan_items = dict(plan.get("items") or {})
                cur_entry = dict(plan_items.get(iid, {}))
                if mark_done:
                    cur_entry["needs_caption"] = False
                elif explicit_needs_caption is not None:
                    cur_entry["needs_caption"] = bool(explicit_needs_caption)
                if is_plan_entry_active(cur_entry):
                    plan_items[iid] = cur_entry
                else:
                    plan_items.pop(iid, None)
                plan["items"] = plan_items
                save_release_plan(plan)

                if MAPPING_PATH.exists():
                    mapping = load_json_safe(MAPPING_PATH, {})
                    for row in mapping.get("items", []):
                        if row.get("new_id") == iid:
                            row["caption_en"] = caption_en
                            row["caption_clean"] = caption_en
                            row["caption_full"] = full_caption
                            row["orig_caption"] = cat_item.get("orig_caption", "")
                            row["needs_caption"] = bool(cur_entry.get("needs_caption"))
                            break
                    mapping["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
                    save_json_atomic(MAPPING_PATH, mapping)
                    write_schedule_csv(mapping)

            if sync_rebuild:
                rebuild_review_pages_safe(catalog, load_overrides())
            else:
                schedule_rebuild_review_pages(1.0)

            updated_item = None
            if cat_item.get("bucket") == "challenge":
                updated_item = next(
                    (x for x in collect_plan_media_items() if x["id"] == iid),
                    None,
                )

        self.send_json({
            "ok": True,
            "id": iid,
            "item": updated_item,
            "caption_en": caption_en,
            "hashtags": clean_tags,
            "caption": full_caption,
            "plan_entry": cur_entry,
        })


def _count_files(directory: Path, exts: set[str], recursive: bool = False) -> int:
    if not directory.is_dir():
        return 0
    it = directory.rglob("*") if recursive else directory.iterdir()
    return sum(1 for p in it if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in exts)


def _first_md_heading(md_path: Path) -> str:
    try:
        with md_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if s.startswith("# "):
                    return s[2:].strip()
    except OSError:
        pass
    return md_path.stem


def collect_hub_summary() -> dict:
    catalog = load_json_safe(CATALOG_PATH, {})
    catalog_items = catalog.get("items") or []
    overrides = load_json_safe(OVERRIDES_PATH, {})
    if isinstance(overrides, dict):
        hq_map = overrides.get("overrides") or overrides.get("items") or overrides
        hq_linked = len(hq_map) if isinstance(hq_map, dict) else 0
    else:
        hq_linked = 0

    sound_plan = load_json_safe(SOUND_PLAN_PATH, {})
    sound_days = sound_plan.get("days") or sound_plan.get("items") or {}
    sound_configured = 0
    if isinstance(sound_days, dict):
        for v in sound_days.values():
            if isinstance(v, dict) and (v.get("status") in ("approved", "done") or v.get("audio_rel")):
                sound_configured += 1

    ws_plan = load_json_safe(WIDESCREEN_PLAN_PATH, {})
    ws_items = ws_plan.get("items") or {}
    ws_triaged = 0
    ws_approved = 0
    if isinstance(ws_items, dict):
        for v in ws_items.values():
            if not isinstance(v, dict):
                continue
            if v.get("mode"):
                ws_triaged += 1
            if v.get("approved") is True or v.get("status") == "approved":
                ws_approved += 1

    shorts_dir = CTX.shorts_videos_dir
    square_dir = CTX.square_dir
    comp_dir = CTX.compilations_videos_dir
    luts_dir = CTX.luts_dir

    publish_log = load_json_safe(CTX.publish_log_path, {})
    log_days = publish_log.get("days") or {}
    pf_stats: dict[str, dict] = {}
    if isinstance(log_days, dict):
        for dv in log_days.values():
            if not isinstance(dv, dict):
                continue
            pdate = dv.get("publish_date")
            platforms = dv.get("platforms") or {}
            if not isinstance(platforms, dict):
                continue
            for pf, pv in platforms.items():
                if not isinstance(pv, dict):
                    continue
                s = pf_stats.setdefault(pf, {"count": 0, "last_date": None})
                s["count"] += 1
                if pdate and (s["last_date"] is None or pdate > s["last_date"]):
                    s["last_date"] = pdate

    pf_labels = {
        "youtube": "YouTube Shorts",
        "instagram": "Instagram Reels",
        "threads": "Threads",
        "bluesky": "Bluesky",
        "pinterest": "Pinterest",
        "tiktok": "TikTok",
    }
    autopilot = []
    for pid, name in pf_labels.items():
        pcfg = CTX.platforms.get(pid, {})
        if pcfg.get("enabled") is False:
            continue
        mode = str(pcfg.get("mode") or ("manual" if pid in ("pinterest", "tiktok") else "autopilot"))
        fmt = str(pcfg.get("format") or ("1:1" if pid in ("threads", "bluesky") else "9:16"))
        st = pf_stats.get(pid, {"count": 0, "last_date": None})
        autopilot.append({
            "id": pid,
            "name": name,
            "mode": mode,
            "format": fmt,
            "count": st["count"],
            "last_date": st["last_date"],
        })

    playbooks_dir = WORKSPACE / "docs" / "playbooks"
    playbooks = []
    if playbooks_dir.is_dir():
        for p in sorted(playbooks_dir.glob("*.md")):
            playbooks.append({
                "file": p.name,
                "path": f"docs/playbooks/{p.name}",
                "title": _first_md_heading(p),
            })

    proj_rel = f"projects/{CTX.slug}"
    folder_defs = [
        ("Исходники (sources)", f"{proj_rel}/sources"),
        ("media_1080", f"{proj_rel}/media_1080"),
        ("Shorts 9:16", f"{proj_rel}/output/shorts/videos"),
        ("Square 1:1", f"{proj_rel}/output/square"),
        ("Widescreen 16:9", f"{proj_rel}/output/widescreen_16x9"),
        ("Компиляции", f"{proj_rel}/output/compilations/videos"),
        ("Данные и логи", f"{proj_rel}/data"),
        ("Плейбуки", "docs/playbooks"),
    ]
    folders = [
        {"label": label, "path": rel, "exists": (WORKSPACE / rel).exists()}
        for label, rel in folder_defs
    ]

    return {
        "ok": True,
        "project": {
            "slug": CTX.slug,
            "name": CTX.title,
            "handle": CTX.handle,
            "launch_date": CTX.launch_date,
            "total_days": CTX.total_days,
            "is_template": CTX.is_template,
        },
        "counts": {
            "catalog_total": len(catalog_items),
            "hq_linked": hq_linked,
            "media_1080": _count_files(MEDIA_1080_DIR, VIDEO_EXTS),
            "shorts_9x16": _count_files(shorts_dir, {".mp4"}),
            "square_1x1": _count_files(square_dir, {".mp4"}),
            "widescreen_triaged": ws_triaged,
            "widescreen_approved": ws_approved,
            "widescreen_rendered": _count_files(WIDESCREEN_OUT_DIR, {".mp4"}),
            "compilations": _count_files(comp_dir, {".mp4"}),
            "sound_configured": sound_configured,
            "luts_count": _count_files(luts_dir, {".cube"}, recursive=True),
        },
        "autopilot": autopilot,
        "playbooks": playbooks,
        "folders": folders,
    }


def main():
    parser = argparse.ArgumentParser(description="Art Launch Studio Server")
    parser.add_argument("--project", default="", help="Project slug inside projects/<slug>/")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--page",
        choices=["hub", "review", "plan", "sound", "widescreen", "shorts", "compilations"],
        default="hub",
        help="Page to open in browser (default: hub)",
    )
    parser.add_argument("--no-open", action="store_true", help="Do not auto-open browser")
    args = parser.parse_args()

    if args.project:
        apply_project_context(load_project(args.project))

    # Pre-register last scan folder if any
    settings = load_settings()
    for k in ("last_scan_dir", "last_hq_dir", "last_replacement_dir", "last_audio_dir", "last_widescreen_manual_dir"):
        if settings.get(k) and Path(settings[k]).is_dir():
            ALLOWED_SCAN_DIRS.add(Path(settings[k]).resolve())

    server = ThreadingHTTPServer(("127.0.0.1", args.port), ReviewHandler)
    hub_url = f"http://127.0.0.1:{args.port}/"
    review_url = f"http://127.0.0.1:{args.port}/review"
    plan_url = f"http://127.0.0.1:{args.port}/plan"
    sound_url = f"http://127.0.0.1:{args.port}/studio/sound.html"
    widescreen_url = f"http://127.0.0.1:{args.port}/studio/widescreen.html"
    shorts_url = f"http://127.0.0.1:{args.port}/shorts"
    comp_url = f"http://127.0.0.1:{args.port}/compilations"
    url_map = {
        "hub": hub_url,
        "review": review_url,
        "plan": plan_url,
        "sound": sound_url,
        "widescreen": widescreen_url,
        "shorts": shorts_url,
        "compilations": comp_url,
    }
    open_url = url_map.get(args.page, hub_url)
    print(f"🎬 Art Launch Studio running [project={CTX.slug}]:")
    print(f"   Studio Hub       : {hub_url}")
    print(f"   Review Studio    : {review_url}")
    print(f"   Release Plan     : {plan_url}")
    print(f"   Sound Studio     : {sound_url}")
    print(f"   Widescreen 16:9  : {widescreen_url}")
    print(f"   Shorts Pack      : {shorts_url}")
    print(f"   Compilations     : {comp_url}")
    print(f"   Project folder   -> {CTX.project_dir}")
    print("   Press Ctrl+C to stop.")
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(open_url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
