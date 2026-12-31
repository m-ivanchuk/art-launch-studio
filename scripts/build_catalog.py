#!/usr/bin/env python3
"""
Builds a complete structured catalog of the Instagram dump (`data/catalog.json`, `data/catalog.csv`)
and generates the interactive Review & HQ Relinking Studio (`review/index.html`) with:
  - Month-by-month tab navigation (2017-03 .. 2018-03) with per-month HQ progress badges
  - Side-by-side comparison (IG dump vs suggested HQ from `data/hq_suggestions.json`)
  - Manual confirmation / rejection per card (never auto-applies HQ without user click)
  - Alternative HQ candidates (#1..#5) + month-folder quick picker + Finder picker + manual path input
"""

from __future__ import annotations

import csv
import json
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import sys
from project_ctx import load_project  # noqa: E402

CTX = load_project()
WORKSPACE = CTX.project_dir
DUMP_DIR = CTX.sources_dir / "instagram_export"
META_DIR = DUMP_DIR / "your_instagram_activity" / "media"
RECOVERED_DAY45 = CTX.sources_dir / "recovered"
DATA_DIR = CTX.data_dir
REVIEW_DIR = CTX.pages_dir
SUGGESTIONS_PATH = CTX.suggestions_path
OVERRIDES_PATH = CTX.overrides_path

CHALLENGE_CUTOFF_DATE = "2018-03-27"  # inclusive


def fix_ig_str(s: str) -> str:
    if not isinstance(s, str):
        return s
    try:
        return s.encode("latin-1").decode("utf-8")
    except Exception:
        return s


def fix_obj(o):
    if isinstance(o, str):
        return fix_ig_str(o)
    if isinstance(o, list):
        return [fix_obj(x) for x in o]
    if isinstance(o, dict):
        return {k: fix_obj(v) for k, v in o.items()}
    return o


def load_json(name: str):
    return fix_obj(json.loads((META_DIR / name).read_text(encoding="utf-8")))


def compute_loop_plan(duration: float | None, is_challenge: bool = True) -> tuple[int, float | None]:
    if duration is None or duration <= 0:
        return 1, duration
    if not is_challenge or duration >= 5.5:
        return 1, round(duration, 2)
    repeats = max(2, round(8.0 / duration))
    repeats = min(repeats, 16)
    if duration * repeats < 5.2:
        repeats += 1
    return repeats, round(duration * repeats, 2)


def probe_media(rel_path: str) -> dict:
    p = WORKSPACE / rel_path
    if not p.exists():
        return {
            "exists": False,
            "media_type": "missing",
            "width": None,
            "height": None,
            "duration": None,
            "fps": None,
            "has_audio_stream": False,
            "has_real_audio": False,
            "max_volume_db": None,
            "size_bytes": 0,
        }

    size_bytes = p.stat().st_size
    ext = p.suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        cmd = [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "json", str(p)
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        w = h = None
        try:
            s = json.loads(r.stdout)["streams"][0]
            w, h = s.get("width"), s.get("height")
        except Exception:
            pass
        return {
            "exists": True,
            "media_type": "image",
            "width": w,
            "height": h,
            "duration": None,
            "fps": None,
            "has_audio_stream": False,
            "has_real_audio": False,
            "max_volume_db": None,
            "size_bytes": size_bytes,
        }

    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate:format=duration",
        "-of", "json", str(p),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    w = h = dur = fps = None
    has_audio_stream = False
    try:
        d = json.loads(r.stdout)
        v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
        a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
        if v:
            w, h = v.get("width"), v.get("height")
            fps = v.get("r_frame_rate")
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

    return {
        "exists": True,
        "media_type": "video",
        "width": w,
        "height": h,
        "duration": dur,
        "fps": fps,
        "has_audio_stream": has_audio_stream,
        "has_real_audio": has_real_audio,
        "max_volume_db": max_vol,
        "size_bytes": size_bytes,
    }


def extract_hashtags(text: str) -> list[str]:
    return [tok for tok in text.replace("\n", " ").split() if tok.startswith("#")]


def clean_caption_without_tags(text: str) -> str:
    lines = []
    for line in text.splitlines():
        tokens = [t for t in line.split() if not t.startswith("#")]
        joined = " ".join(tokens).strip()
        if joined:
            lines.append(joined)
    return " ".join(lines).strip()


def build_items() -> list[dict]:
    dump_rel_prefix = DUMP_DIR.name
    items: list[dict] = []

    posts_1 = load_json("posts_1.json")
    parsed_posts = []
    for p in posts_1:
        ml = p.get("media", [])
        pts = p.get("creation_timestamp") or (ml[0].get("creation_timestamp") if ml else 0)
        ptitle = p.get("title") or (ml[0].get("title", "") if ml else "")
        parsed_posts.append((pts, ptitle, ml))
    parsed_posts.sort(key=lambda x: x[0])

    day_num = 0
    extra_num = 0
    for pts, ptitle, ml in parsed_posts:
        dt_utc = datetime.fromtimestamp(pts, tz=timezone.utc)
        date_str = dt_utc.strftime("%Y-%m-%d")
        is_challenge = date_str <= CHALLENGE_CUTOFF_DATE

        if is_challenge:
            day_num += 1
            item_id = f"day_{day_num:03d}"
            bucket = "challenge"
            default_status = "include"
        else:
            extra_num += 1
            item_id = f"extra_{extra_num:02d}"
            bucket = "extra_post"
            default_status = "review"

        media_entries = []
        for idx, m in enumerate(ml):
            uri = m.get("uri", "")
            if str(uri).startswith("http"):
                if is_challenge and day_num == 45 and RECOVERED_DAY45.exists():
                    rel_path = str(RECOVERED_DAY45.relative_to(WORKSPACE))
                    source_note = "recovered_from_cdn"
                else:
                    rel_path = ""
                    source_note = "remote_url_not_downloaded"
            else:
                rel_path = f"{dump_rel_prefix}/{uri}"
                source_note = "local_dump"
            media_entries.append({
                "index": idx,
                "rel_path": rel_path,
                "abs_path": str((WORKSPACE / rel_path).resolve()) if rel_path else "",
                "orig_uri": uri,
                "source_note": source_note,
            })

        items.append({
            "id": item_id,
            "bucket": bucket,
            "day_number": day_num if is_challenge else None,
            "timestamp": pts,
            "datetime_utc": dt_utc.strftime("%Y-%m-%d %H:%M:%S"),
            "date": date_str,
            "month": date_str[:7],
            "caption": ptitle,
            "caption_clean": clean_caption_without_tags(ptitle),
            "hashtags": extract_hashtags(ptitle),
            "media_count": len(media_entries),
            "media": media_entries,
            "default_status": default_status,
            "notes": "",
        })

    # Other archived
    other = load_json("other_content.json")
    other_idx = 0
    for entry in other:
        ts = entry.get("timestamp", 0)
        for lv in entry.get("label_values", []):
            for m in lv.get("media", []):
                uri = m.get("uri", "")
                if not uri:
                    continue
                other_idx += 1
                mts = m.get("creation_timestamp") or ts
                dt_utc = datetime.fromtimestamp(mts, tz=timezone.utc)
                date_str = dt_utc.strftime("%Y-%m-%d")
                title = m.get("title", "")
                rel_path = f"{dump_rel_prefix}/{uri}"
                items.append({
                    "id": f"other_{other_idx:02d}",
                    "bucket": "other_archived",
                    "day_number": None,
                    "timestamp": mts,
                    "datetime_utc": dt_utc.strftime("%Y-%m-%d %H:%M:%S"),
                    "date": date_str,
                    "month": date_str[:7],
                    "caption": title,
                    "caption_clean": clean_caption_without_tags(title),
                    "hashtags": extract_hashtags(title),
                    "media_count": 1,
                    "media": [{
                        "index": 0,
                        "rel_path": rel_path,
                        "abs_path": str((WORKSPACE / rel_path).resolve()),
                        "orig_uri": uri,
                        "source_note": "other_content_json",
                    }],
                    "default_status": "review",
                    "notes": "From other_content.json (archived / alternate upload)",
                })

    # Reels
    reels = load_json("reels.json").get("ig_reels_media", [])
    reel_rows = []
    for r in reels:
        for m in r.get("media", []):
            reel_rows.append((m.get("creation_timestamp", 0), m))
    reel_rows.sort(key=lambda x: x[0])
    for idx, (ts, m) in enumerate(reel_rows, 1):
        dt_utc = datetime.fromtimestamp(ts, tz=timezone.utc)
        date_str = dt_utc.strftime("%Y-%m-%d")
        title = m.get("title", "")
        uri = m.get("uri", "")
        rel_path = f"{dump_rel_prefix}/{uri}"
        items.append({
            "id": f"reel_{idx:02d}",
            "bucket": "reel",
            "day_number": None,
            "timestamp": ts,
            "datetime_utc": dt_utc.strftime("%Y-%m-%d %H:%M:%S"),
            "date": date_str,
            "month": date_str[:7],
            "caption": title,
            "caption_clean": clean_caption_without_tags(title),
            "hashtags": extract_hashtags(title),
            "media_count": 1,
            "media": [{
                "index": 0,
                "rel_path": rel_path,
                "abs_path": str((WORKSPACE / rel_path).resolve()),
                "orig_uri": uri,
                "source_note": "local_dump",
            }],
            "default_status": "review",
            "notes": "",
        })

    # IGTV
    igtv = load_json("igtv_videos.json").get("ig_igtv_media", [])
    for idx, r in enumerate(igtv, 1):
        for m in r.get("media", []):
            ts = m.get("creation_timestamp", 0)
            dt_utc = datetime.fromtimestamp(ts, tz=timezone.utc)
            date_str = dt_utc.strftime("%Y-%m-%d")
            title = m.get("title", "")
            uri = m.get("uri", "")
            rel_path = f"{dump_rel_prefix}/{uri}"
            items.append({
                "id": f"igtv_{idx:02d}",
                "bucket": "igtv",
                "day_number": None,
                "timestamp": ts,
                "datetime_utc": dt_utc.strftime("%Y-%m-%d %H:%M:%S"),
                "date": date_str,
                "month": date_str[:7],
                "caption": title,
                "caption_clean": clean_caption_without_tags(title),
                "hashtags": extract_hashtags(title),
                "media_count": 1,
                "media": [{
                    "index": 0,
                    "rel_path": rel_path,
                    "abs_path": str((WORKSPACE / rel_path).resolve()),
                    "orig_uri": uri,
                    "source_note": "local_dump",
                }],
                "default_status": "review",
                "notes": "",
            })

    # Stories
    stories = load_json("stories.json").get("ig_stories", [])
    stories.sort(key=lambda s: s.get("creation_timestamp", 0))
    by_story_day = defaultdict(list)
    for s in stories:
        ts = s.get("creation_timestamp", 0)
        d = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        by_story_day[d].append(s)

    story_idx = 0
    for d in sorted(by_story_day.keys()):
        day_stories = by_story_day[d]
        for seq, s in enumerate(day_stories, 1):
            story_idx += 1
            ts = s.get("creation_timestamp", 0)
            dt_utc = datetime.fromtimestamp(ts, tz=timezone.utc)
            title = s.get("title", "")
            uri = s.get("uri", "")
            rel_path = f"{dump_rel_prefix}/{uri}"
            era = "challenge_era" if d <= CHALLENGE_CUTOFF_DATE else "post_challenge"
            items.append({
                "id": f"story_{story_idx:03d}",
                "bucket": "story",
                "story_day_group": d,
                "story_seq_in_day": seq,
                "story_day_total": len(day_stories),
                "story_era": era,
                "day_number": None,
                "timestamp": ts,
                "datetime_utc": dt_utc.strftime("%Y-%m-%d %H:%M:%S"),
                "date": d,
                "month": d[:7],
                "caption": title,
                "caption_clean": clean_caption_without_tags(title),
                "hashtags": extract_hashtags(title),
                "media_count": 1,
                "media": [{
                    "index": 0,
                    "rel_path": rel_path,
                    "abs_path": str((WORKSPACE / rel_path).resolve()),
                    "orig_uri": uri,
                    "source_note": "local_dump",
                }],
                "default_status": "review",
                "notes": "",
            })

    all_media_refs = [m for item in items for m in item["media"]]

    def _probe(m):
        if not m["rel_path"]:
            return {
                "exists": False, "media_type": "remote_missing",
                "width": None, "height": None, "duration": None, "fps": None,
                "has_audio_stream": False, "has_real_audio": False,
                "max_volume_db": None, "size_bytes": 0,
            }
        return probe_media(m["rel_path"])

    with ThreadPoolExecutor(max_workers=12) as ex:
        probes = list(ex.map(_probe, all_media_refs))

    for m, pr in zip(all_media_refs, probes):
        m.update(pr)

    for item in items:
        m0 = item["media"][0] if item["media"] else {}
        item["primary_path"] = m0.get("rel_path", "")
        item["primary_abs_path"] = m0.get("abs_path", "")
        item["media_type"] = m0.get("media_type", "")
        item["width"] = m0.get("width")
        item["height"] = m0.get("height")
        item["duration"] = m0.get("duration")
        item["has_real_audio"] = any(m.get("has_real_audio") for m in item["media"])
        item["needs_looping"] = bool(
            item["bucket"] == "challenge"
            and item["duration"] is not None
            and item["duration"] < 5.5
        )
        repeats, target_est = compute_loop_plan(item["duration"], is_challenge=(item["bucket"] == "challenge"))
        item["recommended_repeats"] = repeats
        item["target_duration_est"] = target_est

    return items


def save_outputs(items: list[dict]):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)

    catalog = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "workspace_root": str(WORKSPACE),
        "challenge_cutoff_date": CHALLENGE_CUTOFF_DATE,
        "counts": {
            "total": len(items),
            "challenge": sum(1 for x in items if x["bucket"] == "challenge"),
            "extra_post": sum(1 for x in items if x["bucket"] == "extra_post"),
            "other_archived": sum(1 for x in items if x["bucket"] == "other_archived"),
            "reel": sum(1 for x in items if x["bucket"] == "reel"),
            "igtv": sum(1 for x in items if x["bucket"] == "igtv"),
            "story": sum(1 for x in items if x["bucket"] == "story"),
        },
        "items": items,
    }
    (DATA_DIR / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    csv_fields = [
        "id", "bucket", "day_number", "date", "datetime_utc", "default_status",
        "media_type", "media_count", "width", "height", "duration",
        "recommended_repeats", "target_duration_est", "has_real_audio",
        "story_day_group", "story_day_total", "primary_path", "primary_abs_path",
        "unified_action", "orig_width", "orig_height", "orig_source_path",
        "caption_clean", "caption", "notes"
    ]
    with (DATA_DIR / "catalog.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields, extrasaction="ignore")
        w.writeheader()
        for it in items:
            w.writerow(it)

    suggestions_meta = {"suggestions": {}, "hq_by_folder": {}}
    if SUGGESTIONS_PATH.exists():
        try:
            suggestions_meta = json.loads(SUGGESTIONS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass

    overrides_map = {}
    if OVERRIDES_PATH.exists():
        try:
            raw_ov = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8"))
            overrides_map = raw_ov.get("overrides", raw_ov) if isinstance(raw_ov, dict) else {}
        except Exception:
            pass

    generate_review_html(catalog, suggestions_meta, overrides_map)


def generate_review_html(catalog: dict, suggestions_meta: dict, overrides_map: dict | None = None):
    data_json = json.dumps(catalog, ensure_ascii=False).replace("</", "<\\/")
    sug_json = json.dumps(suggestions_meta, ensure_ascii=False).replace("</", "<\\/")
    ov_json = json.dumps(overrides_map or {}, ensure_ascii=False).replace("</", "<\\/")

    html_doc = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Art Launch Studio — Review & HQ Relinking Studio</title>
<style>
  :root {{
    --bg: #0c0d11;
    --card: #151720;
    --card-2: #10121a;
    --border: #262a37;
    --text: #eceef5;
    --muted: #9399ad;
    --accent: #7c5cff;
    --green: #22c55e;
    --hq: #06b6d4;
    --amber: #f59e0b;
    --orange: #fb923c;
    --red: #ef4444;
    --blue: #38bdf8;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.45;
  }}
  header {{
    position: sticky; top: 0; z-index: 60;
    background: rgba(12,13,17,0.96); backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border); padding: 11px 18px;
  }}
  .top-row {{
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  }}
  h1 {{ margin: 0; font-size: 17px; font-weight: 700; display: flex; align-items: center; gap: 9px; flex-wrap: wrap; }}
  .mode-pill {{
    font-size: 11px; font-weight: 600; padding: 3px 9px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--card); color: var(--muted);
  }}
  .mode-pill.live {{ border-color: rgba(34,197,94,0.5); background: rgba(34,197,94,0.14); color: #86efac; }}
  .mode-pill.offline {{ border-color: rgba(245,158,11,0.5); background: rgba(245,158,11,0.12); color: #fcd34d; }}
  .offline-banner {{
    margin-top: 8px; padding: 8px 12px; border-radius: 9px;
    background: rgba(245,158,11,0.1); border: 1px solid rgba(245,158,11,0.35);
    font-size: 12px; color: #fde68a; display: none; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }}
  .offline-banner code {{
    background: rgba(0,0,0,0.4); padding: 2px 7px; border-radius: 5px; color: #fff; font-family: ui-monospace, Menlo, monospace;
  }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 7px; margin-top: 9px; }}
  .tab {{
    background: var(--card); border: 1px solid var(--border); color: var(--muted);
    padding: 6px 11px; border-radius: 8px; cursor: pointer; font-size: 12.5px; font-weight: 500;
  }}
  .tab.active {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
  .month-bar {{
    display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; padding-top: 8px;
    border-top: 1px solid rgba(255,255,255,0.06);
  }}
  .m-pill {{
    background: var(--card-2); border: 1px solid var(--border); color: var(--muted);
    padding: 5px 9px; border-radius: 8px; cursor: pointer; font-size: 11.5px;
    display: flex; align-items: center; gap: 5px; transition: all 0.12s;
  }}
  .m-pill:hover {{ border-color: #4b526a; color: var(--text); }}
  .m-pill.active {{ background: #262b3d; border-color: var(--hq); color: #fff; font-weight: 600; }}
  .m-pill.complete {{ border-color: rgba(34,197,94,0.5); }}
  .m-sub {{ font-size: 10px; opacity: 0.85; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 9px; align-items: center; }}
  input[type="search"], input[type="text"], select {{
    background: var(--card); border: 1px solid var(--border); color: var(--text);
    padding: 6px 9px; border-radius: 8px; font-size: 12px;
  }}
  button.btn, a.btn {{
    background: #232634; border: 1px solid var(--border); color: var(--text);
    padding: 6px 10px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 500;
    text-decoration: none; display: inline-flex; align-items: center; gap: 5px;
  }}
  button.btn:hover, a.btn:hover {{ background: #2f3447; }}
  button.btn.primary {{ background: var(--green); border-color: var(--green); color: #051609; font-weight: 700; }}
  button.btn.primary:hover {{ background: #34d369; }}
  button.btn.hq {{ background: rgba(6,182,212,0.18); border-color: rgba(6,182,212,0.6); color: #67e8f9; font-weight: 600; }}
  button.btn.hq:hover {{ background: rgba(6,182,212,0.3); }}
  button.btn.danger {{ background: rgba(239,68,68,0.15); border-color: rgba(239,68,68,0.45); color: #fca5a5; }}
  button.btn.danger:hover {{ background: rgba(239,68,68,0.28); }}
  button.btn.sm {{ padding: 4px 8px; font-size: 11px; border-radius: 6px; }}
  .stats {{ display: flex; gap: 11px; font-size: 12px; color: var(--muted); flex-wrap: wrap; margin-left: auto; }}
  .stats span strong {{ color: var(--text); }}
  .stats .hq-stat strong {{ color: #67e8f9; }}
  .stats .prop-stat strong {{ color: #fde047; }}
  main {{ padding: 16px 18px; max-width: 1840px; margin: 0 auto; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(470px, 1fr)); gap: 16px; }}
  .grid.compact {{ grid-template-columns: repeat(auto-fill, minmax(330px, 1fr)); }}
  .story-day-section {{
    margin-bottom: 24px; border: 1px solid var(--border); border-radius: 14px;
    padding: 15px; background: #12141b;
  }}
  .story-day-header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    margin-bottom: 12px; gap: 10px; padding-bottom: 10px; border-bottom: 1px solid var(--border);
  }}
  .card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 13px;
    overflow: hidden; display: flex; flex-direction: column;
  }}
  .card.has-proposal {{ border-color: rgba(245,158,11,0.5); }}
  .card.has-proposal.conf-high {{ border-color: rgba(34,197,94,0.6); }}
  .card.has-hq {{ border-color: rgba(6,182,212,0.8); box-shadow: 0 0 0 1px rgba(6,182,212,0.35); }}
  .card.is-holiday {{ border-color: rgba(249,115,22,0.88); box-shadow: 0 0 0 1px rgba(249,115,22,0.38); background: #1d150f; }}
  .pill.holiday {{ background: rgba(249,115,22,0.24); color: #fdba74; border: 1px solid rgba(249,115,22,0.65); }}
  .card.status-skip {{ opacity: 0.45; }}

  /* Header strip inside each card */
  .card-top {{
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 9px 12px; background: #11131b; border-bottom: 1px solid var(--border);
  }}
  .card-title {{ font-size: 13.5px; font-weight: 700; display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }}
  .pill {{
    font-size: 10.5px; font-weight: 700; padding: 2px 7px; border-radius: 999px;
  }}
  .pill.hq {{ background: rgba(6,182,212,0.2); color: #67e8f9; border: 1px solid rgba(6,182,212,0.55); }}
  .pill.high {{ background: rgba(34,197,94,0.2); color: #86efac; border: 1px solid rgba(34,197,94,0.5); }}
  .pill.medium {{ background: rgba(245,158,11,0.2); color: #fcd34d; border: 1px solid rgba(245,158,11,0.5); }}
  .pill.low {{ background: rgba(251,146,60,0.2); color: #fdba74; border: 1px solid rgba(251,146,60,0.5); }}
  .pill.audio {{ background: rgba(245,158,11,0.9); color: #000; }}

  /* Side-by-side comparison viewport */
  .compare-split {{
    display: grid; grid-template-columns: 1fr 1fr; gap: 2px; background: #07080b;
  }}
  .pane {{
    position: relative; background: #000; display: flex; flex-direction: column;
  }}
  .pane-label {{
    position: absolute; top: 6px; left: 6px; right: 6px; z-index: 4;
    display: flex; justify-content: space-between; gap: 4px; pointer-events: none;
  }}
  .pane-tag {{
    background: rgba(0,0,0,0.78); color: #fff; font-size: 10.5px; font-weight: 600;
    padding: 2px 6px; border-radius: 5px; backdrop-filter: blur(4px);
  }}
  .pane-tag.prop {{ background: rgba(34,197,94,0.9); color: #051609; }}
  .pane-tag.prop-med {{ background: rgba(245,158,11,0.92); color: #1a1000; }}
  .pane-tag.prop-low {{ background: rgba(251,146,60,0.92); color: #1a0b00; }}
  .pane-media {{
    aspect-ratio: 1 / 1; width: 100%; display: flex; align-items: center; justify-content: center; overflow: hidden;
  }}
  .pane-media video, .pane-media img {{ width: 100%; height: 100%; object-fit: contain; }}

  .media-box {{
    position: relative; background: #000; aspect-ratio: 1 / 1;
    display: flex; align-items: center; justify-content: center; overflow: hidden;
  }}
  .media-box.vertical {{ aspect-ratio: 9 / 14; }}
  .media-box video, .media-box img {{ width: 100%; height: 100%; object-fit: contain; }}
  .source-toggle {{
    position: absolute; bottom: 44px; right: 8px; z-index: 5;
    display: flex; background: rgba(0,0,0,0.8); border: 1px solid rgba(255,255,255,0.22);
    border-radius: 7px; overflow: hidden;
  }}
  .source-toggle button {{
    border: none; background: transparent; color: #cbd5e1; padding: 4px 9px;
    font-size: 11px; font-weight: 600; cursor: pointer;
  }}
  .source-toggle button.active {{ background: var(--hq); color: #041b22; }}

  .card-body {{ padding: 11px 12px; display: flex; flex-direction: column; gap: 8px; flex: 1; }}
  .proposal-panel {{
    background: rgba(34,197,94,0.07); border: 1px solid rgba(34,197,94,0.35);
    border-radius: 9px; padding: 9px 10px; display: flex; flex-direction: column; gap: 7px;
  }}
  .proposal-panel.conf-medium {{
    background: rgba(245,158,11,0.07); border-color: rgba(245,158,11,0.35);
  }}
  .proposal-panel.conf-low {{
    background: rgba(251,146,60,0.07); border-color: rgba(251,146,60,0.35);
  }}
  .cand-tabs {{ display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }}
  .cand-tab {{
    background: #1b1f2c; border: 1px solid var(--border); color: var(--muted);
    padding: 3px 8px; border-radius: 6px; font-size: 11px; cursor: pointer;
  }}
  .cand-tab.active {{ background: #2d354c; border-color: #67e8f9; color: #fff; font-weight: 600; }}
  .reason-tags {{ display: flex; flex-wrap: wrap; gap: 4px; }}
  .r-tag {{
    font-size: 10.5px; padding: 2px 6px; border-radius: 5px;
    background: rgba(255,255,255,0.07); color: #d6dcf0;
  }}
  .confirm-row {{
    display: flex; gap: 6px; flex-wrap: wrap; align-items: center;
  }}

  .path-box {{
    background: var(--card-2); border: 1px solid var(--border); border-radius: 8px;
    padding: 6px 8px; display: flex; flex-direction: column; gap: 4px;
  }}
  .path-box.hq-box {{ background: rgba(6,182,212,0.09); border-color: rgba(6,182,212,0.42); }}
  .path-header {{
    display: flex; align-items: center; justify-content: space-between; gap: 6px; font-size: 11px; color: var(--muted);
  }}
  .path-text {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 10.5px; color: #b7bfd4; word-break: break-all; line-height: 1.3;
    max-height: 40px; overflow-y: auto; user-select: all;
  }}
  .path-box.hq-box .path-text {{ color: #a5f3fc; }}
  .hq-input-row {{ display: flex; gap: 5px; align-items: center; }}
  .hq-input-row input, .hq-input-row select {{
    flex: 1; min-width: 0; padding: 5px 7px; font-size: 11px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    background: #0b0d12;
  }}
  details.manual-box {{
    background: var(--card-2); border: 1px solid var(--border); border-radius: 8px; padding: 6px 8px;
  }}
  details.manual-box summary {{
    cursor: pointer; font-size: 11.5px; color: var(--muted); font-weight: 500; user-select: none;
  }}
  details.manual-box[open] summary {{ margin-bottom: 7px; color: var(--text); }}

  .caption-edit-wrap {{
    position: relative; display: flex; flex-direction: column; gap: 3px;
  }}
  .caption-edit {{
    width: 100%; min-height: 54px; max-height: 110px; resize: vertical;
    font-size: 11.5px; color: #dbe1f0; font-family: inherit; line-height: 1.38;
    background: rgba(0,0,0,0.26); border: 1px solid rgba(255,255,255,0.06);
    padding: 5px 8px; border-radius: 6px; transition: border-color 0.12s, background 0.12s;
  }}
  .caption-edit:hover {{ border-color: rgba(255,255,255,0.18); background: rgba(0,0,0,0.36); }}
  .caption-edit:focus {{ outline: none; border-color: var(--accent); background: #0a0c12; color: #fff; }}
  .cap-st {{
    font-size: 10px; color: #86efac; align-self: flex-end; min-height: 13px;
  }}
  .actions {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-top: auto; }}
  .act-btn {{
    padding: 5px 4px; border-radius: 7px; border: 1px solid var(--border);
    background: #1d202b; color: var(--muted); cursor: pointer; font-size: 11px; font-weight: 600;
  }}
  .act-btn.on-include {{ background: rgba(34,197,94,0.2); border-color: var(--green); color: #86efac; }}
  .act-btn.on-montage {{ background: rgba(56,189,248,0.2); border-color: var(--blue); color: #7dd3fc; }}
  .act-btn.on-skip {{ background: rgba(239,68,68,0.2); border-color: var(--red); color: #fca5a5; }}
  .note-input {{
    width: 100%; background: #0e1017; border: 1px solid var(--border); color: var(--text);
    padding: 5px 8px; border-radius: 6px; font-size: 11px;
  }}
  .pager {{ display: flex; justify-content: center; align-items: center; gap: 10px; margin: 22px 0; flex-wrap: wrap; }}
  .carousel-strip {{ display: flex; gap: 4px; padding: 4px; background: #0a0b0e; overflow-x: auto; }}
  .carousel-strip button {{
    font-size: 11px; padding: 3px 8px; border-radius: 5px; border: 1px solid var(--border);
    background: #1b1e29; color: var(--text); cursor: pointer;
  }}
  .toast {{
    position: fixed; bottom: 20px; right: 20px; z-index: 300;
    background: #1e293b; border: 1px solid #38bdf8; color: #f8fafc;
    padding: 10px 14px; border-radius: 10px; font-size: 13px; font-weight: 500;
    box-shadow: 0 10px 30px rgba(0,0,0,0.5); display: none;
  }}
</style>
<link rel="stylesheet" href="/studio/studio_nav.css">
<script src="/studio/studio_nav.js" defer></script>
</head>
<body>
<header>
  <div class="top-row">
    <h1>
      Art Launch Studio — Review & HQ Studio
      <span id="modePill" class="mode-pill">Проверка сервера...</span>
    </h1>
    <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
      <a class="btn hq" href="plan.html" style="background:rgba(6,182,212,0.18);border-color:rgba(6,182,212,0.6);color:#67e8f9;font-weight:600;">🗓 План релиза (media_1080)</a>
      <button class="btn" onclick="exportOverridesJson()" title="Скачать подтверждённые HQ">💎 Экспорт hq_overrides.json</button>
      <button class="btn" onclick="importDecisions()" title="Импорт JSON">📂 Импорт JSON</button>
      <button class="btn primary" onclick="exportDecisions()">💾 Экспорт decisions.json</button>
      <input type="file" id="fileImport" accept=".json" style="display:none" onchange="handleImport(event)">
    </div>
  </div>
  <div id="offlineBanner" class="offline-banner">
    <div>
      ⚠️ Открыто как <code>file://</code>. Для мгновенного автосохранения подтверждений в <code>data/hq_overrides.json</code>, кнопок Finder и превью <code>.mov</code> запусти:
      <code>python3 scripts/review_server.py</code>
    </div>
    <button class="btn sm" onclick="copyText('python3 scripts/review_server.py')">📋 Скопировать команду</button>
  </div>
  <div class="tabs" id="tabs"></div>
  <div class="month-bar" id="monthBar"></div>
  <div class="controls">
    <input type="search" id="search" placeholder="Поиск: день, дата, имя файла, тег..." style="min-width:220px;" oninput="onFilterChange()">
    <select id="hqFilter" onchange="onFilterChange()">
      <option value="all">Все по HQ / 1080</option>
      <option value="unified_upscaled">⬆ 2× + Sharpen → 1080</option>
      <option value="unified_downscaled">⬇ Уменьшены → 1080</option>
      <option value="unified_copied">✅ 1080×1080 как есть</option>
      <option value="confirmed_hq">💎 Подтверждённые HQ / 1080</option>
      <option value="pending_prop">💡 Ждут подтверждения HQ</option>
      <option value="prop_high">🟢 Высокая уверенность (ждут)</option>
      <option value="prop_medlow">🟡/🟠 Средняя / низкая (ждут)</option>
      <option value="no_hq_no_prop">⚠️ Без HQ и без предложения</option>
      <option value="rejected_prop">❌ Отклонённые предложения</option>
    </select>
    <select id="statusFilter" onchange="onFilterChange()">
      <option value="all">Все статусы</option>
      <option value="include">✅ В план</option>
      <option value="review">⏳ На разбор</option>
      <option value="montage">🎬 В монтаж</option>
      <option value="skip">❌ Скип</option>
    </select>
    <select id="specFilter" onchange="onFilterChange()">
      <option value="all">Любые параметры</option>
      <option value="audio">🔊 Есть реальный звук</option>
      <option value="long">⏱ Длинные (≥ 6 сек)</option>
      <option value="short">🔁 Короткие (&lt; 6 сек)</option>
      <option value="multi_story">📚 Дни с 2+ сториз</option>
    </select>
    <div class="stats" id="stats"></div>
  </div>
</header>

<main id="app"></main>
<div class="pager" id="pager"></div>
<div class="toast" id="toast"></div>

<script>
const CATALOG = {data_json};
const EMBEDDED_SUGGESTIONS = {sug_json};
const EMBEDDED_OVERRIDES = {ov_json};
const STORAGE_DEC = "art_launch_decisions_v1";
const STORAGE_OV = "art_launch_hq_overrides_v3";
const STORAGE_REJ = "art_launch_hq_rejected_v1";
const STORAGE_TAB = "art_launch_active_tab_v1";
const STORAGE_MONTH = "art_launch_active_month_v2";

const MONTH_TO_HQ_FOLDER = {{
  "03": "01_march", "04": "02_april", "05": "03_may", "06": "04_june",
  "07": "05_july", "08": "06_august", "09": "07_september", "10": "08_october",
  "11": "09_november", "12": "10_december", "01": "11_january", "02": "12_february"
}};

const MONTH_NAMES = {{
  "01": "Янв", "02": "Фев", "03": "Мар", "04": "Апр", "05": "Май", "06": "Июн",
  "07": "Июл", "08": "Авг", "09": "Сен", "10": "Окт", "11": "Ноя", "12": "Дек"
}};

let state = {{
  serverMode: false,
  workspace: CATALOG.workspace_root || "",
  tab: localStorage.getItem(STORAGE_TAB) || "challenge",
  month: localStorage.getItem(STORAGE_MONTH) || "2027-01",
  page: 1,
  perPage: 60,
  decisions: {{}},
  overrides: {{ ...EMBEDDED_OVERRIDES }},
  rejected: {{}},
  suggestionsMeta: EMBEDDED_SUGGESTIONS || {{ suggestions: {{}}, hq_by_folder: {{}} }},
  selectedCandIdx: {{}}, // itemId -> 0..4
  previewSource: {{}},   // confirmed itemId -> "hq" | "ig"
}};

try {{
  const sDec = localStorage.getItem(STORAGE_DEC);
  if (sDec) state.decisions = JSON.parse(sDec);
  const sOv = localStorage.getItem(STORAGE_OV);
  if (sOv) state.overrides = {{ ...EMBEDDED_OVERRIDES, ...JSON.parse(sOv) }};
  const sRej = localStorage.getItem(STORAGE_REJ);
  if (sRej) state.rejected = JSON.parse(sRej);
}} catch(e) {{}}

function toast(msg) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(el._t);
  el._t = setTimeout(() => {{ el.style.display = "none"; }}, 2600);
}}

async function copyText(txt) {{
  try {{
    await navigator.clipboard.writeText(txt);
    toast("📋 Скопировано: " + (txt.length > 58 ? "..." + txt.slice(-53) : txt));
  }} catch(e) {{
    prompt("Скопируй путь:", txt);
  }}
}}

async function initServer() {{
  try {{
    const r = await fetch("/api/ping", {{ cache: "no-store" }});
    if (!r.ok) throw new Error("not ok");
    const info = await r.json();
    if (info.ok) {{
      state.serverMode = true;
      state.workspace = info.workspace || state.workspace;
      const stRes = await fetch("/api/state", {{ cache: "no-store" }});
      const stData = await stRes.json();
      if (stData.decisions) state.decisions = {{ ...state.decisions, ...stData.decisions }};
      if (stData.overrides) {{
        state.overrides = stData.overrides;
        localStorage.setItem(STORAGE_OV, JSON.stringify(state.overrides));
      }}
      if (stData.rejected) state.rejected = stData.rejected;
      if (stData.suggestions_meta && stData.suggestions_meta.suggestions) {{
        state.suggestionsMeta = stData.suggestions_meta;
      }}
      if (stData.captions) {{
        for (const it of CATALOG.items) {{
          const c = stData.captions[it.id];
          if (c) {{
            it.caption_en = c.caption_en;
            it.caption_clean = c.caption_clean;
            it.hashtags = c.hashtags;
            it.caption = c.caption;
          }}
        }}
      }}
      const pill = document.getElementById("modePill");
      pill.textContent = "🟢 Сервер активен · автосохранение в data/";
      pill.className = "mode-pill live";
      document.getElementById("offlineBanner").style.display = "none";
      render();
      return;
    }}
  }} catch(e) {{}}
  const pill = document.getElementById("modePill");
  pill.textContent = "🟡 Автономный режим (file://)";
  pill.className = "mode-pill offline";
  document.getElementById("offlineBanner").style.display = "flex";
  render();
}}

function getDecision(item) {{
  return state.decisions[item.id] || {{ status: item.default_status, note: item.notes || "" }};
}}
function getOverride(id) {{ return state.overrides[id] || null; }}
function getSuggestion(id) {{
  const all = (state.suggestionsMeta && state.suggestionsMeta.suggestions) || {{}};
  return all[id] || null;
}}
function hasPendingProposal(id) {{
  const sug = getSuggestion(id);
  return !!(sug && sug.candidates && sug.candidates.length && !state.overrides[id] && !state.rejected[id]);
}}

async function syncDecision(payload) {{
  localStorage.setItem(STORAGE_DEC, JSON.stringify(state.decisions));
  if (!state.serverMode) return;
  try {{
    await fetch("/api/decision", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(payload),
    }});
  }} catch(e) {{ toast("⚠️ Ошибка сохранения на сервер"); }}
}}

function setStatus(id, status) {{
  const cur = state.decisions[id] || {{}};
  state.decisions[id] = {{ ...cur, status }};
  syncDecision({{ id, status, note: cur.note || "" }});
  render();
}}
function setGroupStatus(ids, status) {{
  const batch = [];
  ids.forEach(id => {{
    const cur = state.decisions[id] || {{}};
    state.decisions[id] = {{ ...cur, status }};
    batch.push({{ id, status, note: cur.note || "" }});
  }});
  syncDecision({{ items: batch }});
  render();
}}
function setNote(id, note) {{
  const item = CATALOG.items.find(x => x.id === id);
  const cur = state.decisions[id] || {{ status: item ? item.default_status : "review" }};
  state.decisions[id] = {{ ...cur, note }};
  syncDecision({{ id, status: cur.status, note }});
}}

let capSaveTimers = {{}};
function onCatalogCaptionInput(id, val) {{
  const item = CATALOG.items.find(x => x.id === id);
  if (item) item.caption = val;
  const st = document.getElementById("capst_" + id);
  if (st) st.textContent = "• сохранение...";
  clearTimeout(capSaveTimers[id]);
  capSaveTimers[id] = setTimeout(() => saveCatalogCaption(id, val), 600);
}}
function flushCatalogCaption(id, val) {{
  if (capSaveTimers[id]) {{
    clearTimeout(capSaveTimers[id]);
    delete capSaveTimers[id];
    saveCatalogCaption(id, val);
  }}
}}
async function saveCatalogCaption(id, fullCaption) {{
  const st = document.getElementById("capst_" + id);
  if (!state.serverMode) {{
    if (st) st.textContent = "локально";
    return;
  }}
  try {{
    const r = await fetch("/api/update-caption", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id, full_caption: fullCaption }}),
    }});
    const d = await r.json();
    if (!d.ok) throw new Error(d.error || "error");
    const item = CATALOG.items.find(x => x.id === id);
    if (item) {{
      item.caption_en = d.caption_en;
      item.caption_clean = d.caption_en;
      item.hashtags = d.hashtags;
      item.caption = d.caption;
    }}
    if (st) {{
      st.textContent = "✓ сохранено";
      setTimeout(() => {{ if (st.textContent === "✓ сохранено") st.textContent = ""; }}, 2000);
    }}
  }} catch(e) {{
    if (st) st.textContent = "ошибка (перезапусти сервер)";
  }}
}}

async function revealInFinder(absPath) {{
  if (!state.serverMode) {{
    copyText(absPath);
    toast("Запусти review_server.py для Finder — пока путь скопирован");
    return;
  }}
  const r = await fetch("/api/reveal", {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify({{ path: absPath }}),
  }});
  const d = await r.json();
  if (!d.ok) toast("❌ " + (d.error || "Не найдено"));
}}

async function confirmCandidate(id) {{
  const sug = getSuggestion(id);
  if (!sug || !sug.candidates.length) return;
  const idx = state.selectedCandIdx[id] || 0;
  const cand = sug.candidates[idx] || sug.candidates[0];
  await linkHqPath(id, cand.path, cand);
}}

async function rejectProposal(id) {{
  const sug = getSuggestion(id);
  const path = (sug && sug.candidates && sug.candidates[0]) ? sug.candidates[0].path : "";
  state.rejected[id] = {{ rejected_at: new Date().toISOString(), path }};
  localStorage.setItem(STORAGE_REJ, JSON.stringify(state.rejected));
  if (state.serverMode) {{
    await fetch("/api/reject-suggestion", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id, path }}),
    }});
  }}
  toast("❌ Предложение отклонено — можешь привязать вручную или оставить IG");
  render();
}}

async function unrejectProposal(id) {{
  delete state.rejected[id];
  localStorage.setItem(STORAGE_REJ, JSON.stringify(state.rejected));
  if (state.serverMode) {{
    await fetch("/api/reject-suggestion", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id, reset: true }}),
    }});
  }}
  render();
}}

function selectCandidate(id, idx) {{
  state.selectedCandIdx[id] = idx;
  render();
}}

async function pickHqFile(id) {{
  if (!state.serverMode) {{
    alert("Для нативного выбора файла в Finder запусти локальный сервер:\\n\\npython3 scripts/review_server.py");
    return;
  }}
  const item = CATALOG.items.find(x => x.id === id);
  const label = item && item.day_number
    ? `DAY ${{String(item.day_number).padStart(3,'0')}} (${{item.date}})`
    : `${{id}} (${{item ? item.date : ''}})`;
  const mm = item ? item.date.slice(5, 7) : "";
  const monthDir = MONTH_TO_HQ_FOLDER[mm] ? `${{state.workspace}}/HQ_SOURCES/${{MONTH_TO_HQ_FOLDER[mm]}}` : null;
  toast("📂 Открыт выбор файла в Finder...");
  const r = await fetch("/api/pick-hq", {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify({{ id, label, initial_dir: monthDir, is_challenge: item ? item.bucket === "challenge" : false }}),
  }});
  const d = await r.json();
  if (!d.ok) {{ toast("❌ " + (d.error || "Ошибка")); return; }}
  if (d.cancelled) return;
  state.overrides[id] = d.override;
  delete state.rejected[id];
  state.previewSource[id] = "hq";
  localStorage.setItem(STORAGE_OV, JSON.stringify(state.overrides));
  toast(`💎 HQ подтверждён для ${{label}}: ${{d.override.filename}}`);
  render();
}}

async function linkHqPath(id, rawPath, preProbed=null) {{
  const p = (rawPath || "").trim();
  if (!p) return;
  const item = CATALOG.items.find(x => x.id === id);
  if (!state.serverMode) {{
    state.overrides[id] = preProbed ? {{ ...preProbed, id, linked_at: new Date().toISOString() }} : {{
      id, path: p, filename: p.split(/[\\\\/]/).pop(), linked_at: new Date().toISOString(), media_type: "video",
    }};
    delete state.rejected[id];
    state.previewSource[id] = "hq";
    localStorage.setItem(STORAGE_OV, JSON.stringify(state.overrides));
    toast("💎 HQ подтверждён локально (не забудь экспортировать hq_overrides.json)");
    render();
    return;
  }}
  const r = await fetch("/api/link-hq", {{
    method: "POST",
    headers: {{ "Content-Type": "application/json" }},
    body: JSON.stringify({{ id, path: p, is_challenge: item ? item.bucket === "challenge" : false }}),
  }});
  const d = await r.json();
  if (!d.ok) {{ toast("❌ " + (d.error || "Файл не найден")); return; }}
  state.overrides[id] = d.override;
  delete state.rejected[id];
  state.previewSource[id] = "hq";
  localStorage.setItem(STORAGE_OV, JSON.stringify(state.overrides));
  toast(`💎 Подтверждён HQ: ${{d.override.filename}} (${{d.override.width || '?'}}×${{d.override.height || '?'}})`);
  render();
}}

async function unlinkHq(id) {{
  delete state.overrides[id];
  delete state.previewSource[id];
  localStorage.setItem(STORAGE_OV, JSON.stringify(state.overrides));
  if (state.serverMode) {{
    await fetch("/api/unlink-hq", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id }}),
    }});
  }}
  toast("↩️ Привязка HQ снята");
  render();
}}

function togglePreviewSource(id, mode) {{
  state.previewSource[id] = mode;
  render();
}}

function playBothSync(id) {{
  const v1 = document.getElementById("igv_" + id);
  const v2 = document.getElementById("hqv_" + id);
  if (v1) {{ v1.currentTime = 0; v1.play().catch(() => {{}}); }}
  if (v2) {{ v2.currentTime = 0; v2.play().catch(() => {{}}); }}
}}

function downloadJson(obj, filename) {{
  const blob = new Blob([JSON.stringify(obj, null, 2)], {{ type: "application/json" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
}}
function exportDecisions() {{
  const out = {{ exported_at: new Date().toISOString(), decisions: {{}} }};
  for (const item of CATALOG.items) out.decisions[item.id] = getDecision(item);
  downloadJson(out, "decisions.json");
}}
function exportOverridesJson() {{
  downloadJson({{ exported_at: new Date().toISOString(), overrides: state.overrides }}, "hq_overrides.json");
}}
function importDecisions() {{ document.getElementById("fileImport").click(); }}
function handleImport(e) {{
  const file = e.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {{
    try {{
      const parsed = JSON.parse(reader.result);
      if (parsed.overrides) {{
        state.overrides = {{ ...state.overrides, ...parsed.overrides }};
        localStorage.setItem(STORAGE_OV, JSON.stringify(state.overrides));
        toast("💎 HQ overrides загружены!");
      }} else {{
        state.decisions = parsed.decisions || parsed;
        localStorage.setItem(STORAGE_DEC, JSON.stringify(state.decisions));
        toast("✅ Решения загружены!");
      }}
      render();
    }} catch (err) {{ alert("Ошибка JSON: " + err); }}
  }};
  reader.readAsText(file);
}}

// --- Tabs & Months ---
const TABS = [
  {{ id: "challenge", label: "🔥 Челлендж 365 дней", filter: x => x.bucket === "challenge" }},
  {{ id: "extra", label: "✨ Extra посты (> 27.03.2018)", filter: x => x.bucket === "extra_post" }},
  {{ id: "reels_other", label: "🎞 Reels / IGTV / Архив", filter: x => ["reel", "igtv", "other_archived"].includes(x.bucket) }},
  {{ id: "stories", label: "📱 Stories по дням", filter: x => x.bucket === "story" }},
];

function getTabMonths(tabId) {{
  const tabDef = TABS.find(t => t.id === tabId) || TABS[0];
  return [...new Set(CATALOG.items.filter(tabDef.filter).map(x => x.month).filter(Boolean))].sort();
}}

function formatMonthLabel(ym) {{
  const [y, m] = ym.split("-");
  return `${{MONTH_NAMES[m] || m}} ${{y}}`;
}}

function renderTabsAndMonths() {{
  const tabsEl = document.getElementById("tabs");
  tabsEl.innerHTML = TABS.map(t => {{
    const items = CATALOG.items.filter(t.filter);
    const hqCnt = items.filter(x => !!state.overrides[x.id]).length;
    const propCnt = items.filter(x => hasPendingProposal(x.id)).length;
    const extra = hqCnt || propCnt ? ` · 💎${{hqCnt}} 💡${{propCnt}}` : "";
    return `<button class="tab ${{state.tab === t.id ? "active" : ""}}" onclick="switchTab('${{t.id}}')">${{t.label}} (${{items.length}}${{extra}})</button>`;
  }}).join("");

  const monthBar = document.getElementById("monthBar");
  const months = getTabMonths(state.tab);
  if (state.tab !== "challenge" && months.length <= 2) {{
    monthBar.style.display = "none";
    state.month = "all";
    return;
  }}
  monthBar.style.display = "flex";
  if (state.month !== "all" && !months.includes(state.month)) {{
    state.month = state.tab === "challenge" ? months[0] : "all";
  }}

  const tabDef = TABS.find(t => t.id === state.tab) || TABS[0];
  const tabItems = CATALOG.items.filter(tabDef.filter);

  let html = `<button class="m-pill ${{state.month === 'all' ? 'active' : ''}}" onclick="switchMonth('all')">Все (${{tabItems.length}})</button>`;
  for (const m of months) {{
    const mItems = tabItems.filter(x => x.month === m);
    const hqC = mItems.filter(x => !!state.overrides[x.id]).length;
    const propC = mItems.filter(x => hasPendingProposal(x.id)).length;
    const doneCls = (hqC === mItems.length && mItems.length > 0) ? "complete" : "";
    html += `
      <button class="m-pill ${{state.month === m ? 'active' : ''}} ${{doneCls}}" onclick="switchMonth('${{m}}')">
        <span>${{formatMonthLabel(m)}}</span>
        <span class="m-sub">💎${{hqC}}/${{mItems.length}}${{propC ? ' · 💡'+propC : ''}}</span>
      </button>`;
  }}
  monthBar.innerHTML = html;
}}

function switchTab(id) {{
  state.tab = id;
  state.page = 1;
  localStorage.setItem(STORAGE_TAB, id);
  const months = getTabMonths(id);
  state.month = (id === "challenge" && months.length) ? months[0] : "all";
  localStorage.setItem(STORAGE_MONTH, state.month);
  render();
}}

function switchMonth(m) {{
  state.month = m;
  state.page = 1;
  localStorage.setItem(STORAGE_MONTH, m);
  window.scrollTo({{ top: 0, behavior: "smooth" }});
  render();
}}

function onFilterChange() {{
  state.page = 1;
  render();
}}

function esc(s) {{
  return String(s || "").replace(/[&<>"]/g, c => ({{ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;" }}[c]));
}}
function escJs(s) {{
  return String(s || "").replace(/\\\\/g, "\\\\\\\\").replace(/'/g, "\\\\'");
}}
function formatBytes(b) {{
  if (!b) return "";
  return b >= 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.round(b / 1024) + " KB";
}}

function mediaUrlForIg(relPath) {{
  return state.serverMode ? "/" + relPath : "../" + relPath;
}}
function mediaUrlForHq(absPath, relPath=null) {{
  if (state.serverMode) return "/api/media?path=" + encodeURIComponent(absPath);
  if (relPath) {{
    if (relPath.startsWith("media_1080/") || relPath.startsWith("HQ_SOURCES/") || relPath.startsWith("instagram-")) {{
      return "../" + relPath;
    }}
    return "../HQ_SOURCES/" + relPath;
  }}
  return "";
}}

function buildMonthHqDropdown(item) {{
  const mm = (item.date || "").slice(5, 7);
  const folder = MONTH_TO_HQ_FOLDER[mm];
  const byFolder = (state.suggestionsMeta && state.suggestionsMeta.hq_by_folder) || {{}};
  const list = folder && byFolder[folder] ? byFolder[folder] : [];
  if (!list.length) return "";
  const opts = list.map(f =>
    `<option value="${{esc(f.path)}}">${{esc(f.rel_path.replace(folder + '/', ''))}} (${{f.width || '?'}}×${{f.height || '?'}}, ${{f.duration || '?'}}s, ${{f.date_hint || ''}})</option>`
  ).join("");
  return `
    <div class="hq-input-row" style="margin-bottom:5px;">
      <select id="hqDrop_${{item.id}}">
        <option value="">Из HQ_SOURCES/${{folder}}/ (${{list.length}} файлов)...</option>
        ${{opts}}
      </select>
      <button class="btn hq sm" onclick="linkHqPath('${{item.id}}', document.getElementById('hqDrop_${{item.id}}').value)">Привязать</button>
    </div>`;
}}

function renderCard(item, isStory=false) {{
  const dec = getDecision(item);
  const ov = getOverride(item.id);
  const sug = getSuggestion(item.id);
  const isRejected = !!state.rejected[item.id];
  const hasProp = hasPendingProposal(item.id);
  const m0 = item.media[0] || {{}};
  const igRel = item.ig_dump_path !== undefined ? (item.ig_dump_path || "") : (m0.rel_path || "");
  const igAbs = igRel ? (state.workspace ? state.workspace + "/" + igRel : igRel) : "";
  const igW = item.ig_dump_width !== undefined ? item.ig_dump_width : item.width;
  const igH = item.ig_dump_height !== undefined ? item.ig_dump_height : item.height;
  const igDur = item.ig_dump_duration !== undefined ? item.ig_dump_duration : item.duration;
  const igSize = item.ig_dump_size_bytes !== undefined ? item.ig_dump_size_bytes : m0.size_bytes;
  const igMediaType = item.ig_dump_media_type || item.media_type;

  const titleLabel = item.day_number ? `DAY ${{String(item.day_number).padStart(3,'0')}}` : item.id.toUpperCase();

  // --- CASE 1: Has unconfirmed HQ proposal -> SIDE-BY-SIDE COMPARISON ---
  if (hasProp) {{
    const cands = sug.candidates;
    const cIdx = Math.min(state.selectedCandIdx[item.id] || 0, cands.length - 1);
    const cand = cands[cIdx];
    const conf = cand.confidence || "medium";
    const confLabel = conf === "high" ? "🟢 Высокая уверенность" : (conf === "medium" ? "🟡 Проверить" : "🟠 Низкая уверенность");
    const propTagCls = conf === "high" ? "prop" : (conf === "medium" ? "prop-med" : "prop-low");
    const visPct = cand.visual_sim != null ? `${{Math.round(cand.visual_sim * 100)}}%` : "";

    const igMediaHtml = !igRel
      ? `<div style="color:#f87171;padding:14px;text-align:center;font-size:11.5px;">❌ Нет в IG-дампе<br>(День 45)</div>`
      : (item.media_type === "image"
          ? `<img src="${{mediaUrlForIg(igRel)}}" loading="lazy">`
          : `<video id="igv_${{item.id}}" src="${{mediaUrlForIg(igRel)}}" controls loop muted playsinline preload="metadata"></video>`);

    const hqSrcUrl = mediaUrlForHq(cand.path, cand.rel_path);
    const hqMediaHtml = (cand.media_type === "gif")
      ? `<img src="${{hqSrcUrl}}" loading="lazy">`
      : `<video id="hqv_${{item.id}}" src="${{hqSrcUrl}}" controls loop muted playsinline preload="metadata"></video>`;

    const candTabsHtml = cands.length > 1
      ? `<div class="cand-tabs"><span style="font-size:11px;color:var(--muted);">Варианты (${{cands.length}}):</span>` +
        cands.map((c, i) =>
          `<button class="cand-tab ${{i === cIdx ? 'active' : ''}}" onclick="selectCandidate('${{item.id}}', ${{i}})" title="${{esc(c.rel_path)}}">#${{i+1}} · ${{c.width || '?'}}×${{c.height || '?'}} · ${{c.duration || '?'}}s${{c.ext === '.mov' ? ' MOV' : ''}}</button>`
        ).join("") + `</div>`
      : "";

    const reasonsHtml = (cand.reasons || []).map(r => `<span class="r-tag">${{esc(r)}}</span>`).join("");

    return `
    <div class="card has-proposal conf-${{conf}} status-${{dec.status}}">
      <div class="card-top">
        <div class="card-title">
          <span>${{titleLabel}}</span>
          <span style="color:var(--muted);font-weight:500;font-size:12px;">${{item.date}}</span>
          <span class="pill ${{conf}}">${{confLabel}}${{visPct ? ' · ' + visPct : ''}}</span>
          ${{cand.has_real_audio ? '<span class="pill audio">🔊 HQ SOUND</span>' : ''}}
        </div>
        <button class="btn sm" onclick="playBothSync('${{item.id}}')" title="Запустить оба видео синхронно">▶ Оба</button>
      </div>
      <div class="compare-split">
        <div class="pane">
          <div class="pane-label">
            <span class="pane-tag">📱 IG · ${{item.width || '?'}}×${{item.height || '?'}} · ${{item.duration != null ? item.duration+'s' : '—'}}</span>
          </div>
          <div class="pane-media">${{igMediaHtml}}</div>
        </div>
        <div class="pane">
          <div class="pane-label">
            <span class="pane-tag ${{propTagCls}}">💡 HQ #${{cIdx+1}} · ${{cand.width || '?'}}×${{cand.height || '?'}} · ${{cand.duration != null ? cand.duration+'s' : '—'}}</span>
          </div>
          <div class="pane-media">${{hqMediaHtml}}</div>
        </div>
      </div>
      <div class="card-body">
        <div class="proposal-panel conf-${{conf}}">
          ${{candTabsHtml}}
          <div class="reason-tags">${{reasonsHtml}}</div>
          <div class="path-header">
            <span style="color:#d6dcf0;font-family:ui-monospace,monospace;font-size:11px;word-break:break-all;">HQ_SOURCES/${{esc(cand.rel_path)}} (${{cand.codec || '?'}} · ${{formatBytes(cand.size_bytes)}})</span>
            <div style="display:flex;gap:4px;flex-shrink:0;">
              <button class="btn sm" onclick="copyText('${{escJs(cand.path)}}')" title="Копировать путь">📋</button>
              <button class="btn sm" onclick="revealInFinder('${{escJs(cand.path)}}')" title="Показать в Finder">📂</button>
            </div>
          </div>
          <div class="confirm-row">
            <button class="btn primary" style="flex:1;" onclick="confirmCandidate('${{item.id}}')">✅ Подтвердить этот HQ</button>
            <button class="btn danger" onclick="rejectProposal('${{item.id}}')">❌ Отклонить</button>
          </div>
        </div>

        <details class="manual-box">
          <summary>🔧 Привязать другой файл вручную / путь IG</summary>
          ${{buildMonthHqDropdown(item)}}
          <div class="hq-input-row" style="margin-bottom:6px;">
            <input type="text" id="hqIn_${{item.id}}" placeholder="Вставь путь HQ + Enter" onkeydown="if(event.key==='Enter') linkHqPath('${{item.id}}', this.value)">
            <button class="btn sm" onclick="linkHqPath('${{item.id}}', document.getElementById('hqIn_${{item.id}}').value)">↵</button>
            <button class="btn hq sm" onclick="pickHqFile('${{item.id}}')">📂 Finder</button>
          </div>
          ${{igRel ? `<div class="path-header"><span>📱 IG: ${{esc(igRel)}}</span><button class="btn sm" onclick="revealInFinder('${{escJs(igAbs)}}')">📂</button></div>` : ''}}
        </details>

        <div class="caption-edit-wrap">
        <textarea class="caption-edit" placeholder="Подпись поста + #хэштеги..." oninput="onCatalogCaptionInput('${{item.id}}', this.value)" onblur="flushCatalogCaption('${{item.id}}', this.value)">${{esc(item.caption || "")}}</textarea>
        <span class="cap-st" id="capst_${{item.id}}"></span>
      </div>
        <div class="actions">
          <button class="act-btn ${{dec.status==='include'?'on-include':''}}" onclick="setStatus('${{item.id}}','include')">✅ В план</button>
          <button class="act-btn ${{dec.status==='montage'?'on-montage':''}}" onclick="setStatus('${{item.id}}','montage')">🎬 Монтаж</button>
          <button class="act-btn ${{dec.status==='skip'?'on-skip':''}}" onclick="setStatus('${{item.id}}','skip')">❌ Скип</button>
        </div>
        <input class="note-input" placeholder="Заметка..." value="${{esc(dec.note)}}" onchange="setNote('${{item.id}}', this.value)">
      </div>
    </div>`;
  }}

  // --- CASE 2: Confirmed HQ OR No pending proposal ---
  const viewMode = ov ? (state.previewSource[item.id] || "hq") : "ig";
  const showingHq = (viewMode === "hq" && ov);
  const activeW = showingHq ? ov.width : igW;
  const activeH = showingHq ? ov.height : igH;
  const activeDur = showingHq ? ov.duration : igDur;
  const activeAudio = showingHq ? ov.has_real_audio : item.has_real_audio;
  const activeRepeats = showingHq ? (ov.recommended_repeats || 1) : item.recommended_repeats;
  const activeTarget = showingHq ? ov.target_duration_est : item.target_duration_est;
  const activeType = showingHq ? (ov.media_type || "video") : igMediaType;

  const durStr = activeDur != null ? `${{activeDur}}s` : (activeType === "image" ? "IMG" : "—");
  const resStr = activeW && activeH ? `${{activeW}}×${{activeH}}` : "—";
  const targetStr = item.bucket === "challenge" && activeRepeats > 1 && activeTarget
    ? ` → ×${{activeRepeats}} (~${{activeTarget}}s)` : "";

  let mediaHtml = "";
  if (showingHq) {{
    const hqUrl = mediaUrlForHq(ov.path, ov.rel_path || null);
    if (!hqUrl) {{
      mediaHtml = `<div style="color:#67e8f9;padding:18px;text-align:center;font-size:12px;">💎 HQ подтверждён:<br><code>${{esc(ov.filename)}}</code></div>`;
    }} else if (activeType === "image" || activeType === "gif") {{
      mediaHtml = `<img src="${{hqUrl}}" loading="lazy">`;
    }} else {{
      mediaHtml = `<video src="${{hqUrl}}" controls loop muted playsinline preload="metadata"></video>`;
    }}
  }} else {{
    if (!igRel) {{
      mediaHtml = `<div style="color:#f87171;padding:20px;text-align:center;font-size:12px;">❌ Нет локального файла в IG-дампе</div>`;
    }} else if (igMediaType === "image") {{
      mediaHtml = `<img src="${{mediaUrlForIg(igRel)}}" loading="lazy">`;
    }} else {{
      mediaHtml = `<video src="${{mediaUrlForIg(igRel)}}" controls loop muted playsinline preload="metadata"></video>`;
    }}
  }}

  const toggleHtml = (ov && igRel) ? `
    <div class="source-toggle">
      <button class="${{showingHq ? 'active' : ''}}" onclick="togglePreviewSource('${{item.id}}','hq')">💎 1080</button>
      <button class="${{!showingHq ? 'active' : ''}}" onclick="togglePreviewSource('${{item.id}}','ig')">📱 IG</button>
    </div>` : "";

  const actionMeta = (() => {{
    if (!ov || !ov.unified_action) return null;
    if (ov.unified_action === "copied_1080") return {{ cls: "hq", pill: "✅ 1080 оригинал", hdr: "💎 UNIFIED 1080 (копия 1:1)" }};
    if (ov.unified_action === "downscaled_to_1080") return {{ cls: "high", pill: `⬇ ${{ov.orig_width || '?'}}→1080`, hdr: `💎 UNIFIED 1080 (уменьшен из ${{ov.orig_width || '?'}}×${{ov.orig_height || '?'}})` }};
    if (ov.unified_action === "upscaled_2x_sharpen_1080") return {{ cls: "medium", pill: `⬆ ${{ov.orig_width || '?'}}→2×+Sharpen→1080`, hdr: `💎 UNIFIED 1080 (2× + sharpen 10% из ${{ov.orig_width || '?'}}×${{ov.orig_height || '?'}})` }};
    return null;
  }})();

  const hqHeaderText = actionMeta
    ? `${{actionMeta.hdr}} (${{ov.codec || '?'}} · ${{formatBytes(ov.size_bytes)}})`
    : `💎 ПОДТВЕРЖДЁН HQ (${{ov ? (ov.codec || '?') : '?'}} · ${{ov ? formatBytes(ov.size_bytes) : ''}})`;

  const hqBoxHtml = ov ? `
    <div class="path-box hq-box">
      <div class="path-header">
        <span style="color:#67e8f9;font-weight:700;">${{hqHeaderText}}</span>
        <div style="display:flex;gap:4px;">
          <button class="btn sm" onclick="copyText('${{escJs(ov.path)}}')" title="Копировать путь">📋</button>
          <button class="btn sm" onclick="revealInFinder('${{escJs(ov.path)}}')" title="Показать в Finder">📂</button>
          <button class="btn sm" onclick="pickHqFile('${{item.id}}')" title="Заменить файл">🔄</button>
          <button class="btn sm" onclick="unlinkHq('${{item.id}}')" title="Сбросить к IG">✖</button>
        </div>
      </div>
      <div class="path-text">${{esc(ov.rel_path || ov.path)}}</div>
      ${{ov.orig_source_path ? `<div style="font-size:10px;color:var(--muted);word-break:break-all;">Исходник: ${{esc(ov.orig_source_path)}}</div>` : ''}}
    </div>` : `
    <div class="path-box">
      <div class="path-header">
        <span>${{isRejected ? '❌ Авто-предложение отклонено · выбери вручную' : '⚠️ Авто-кандидат не найден · привяжи вручную'}}</span>
        <div style="display:flex;gap:4px;">
          ${{isRejected && sug ? `<button class="btn sm" onclick="unrejectProposal('${{item.id}}')">↩ Вернуть предл.</button>` : ''}}
          <button class="btn hq sm" onclick="pickHqFile('${{item.id}}')">📂 Finder</button>
        </div>
      </div>
      ${{buildMonthHqDropdown(item)}}
      <div class="hq-input-row">
        <input type="text" id="hqIn_${{item.id}}" placeholder="Вставь путь HQ (⌥⌘C из Finder) + Enter"
               onkeydown="if(event.key==='Enter') linkHqPath('${{item.id}}', this.value)">
        <button class="btn sm" onclick="linkHqPath('${{item.id}}', document.getElementById('hqIn_${{item.id}}').value)">↵</button>
      </div>
    </div>`;

  const igBoxHtml = igRel ? `
    <div class="path-box">
      <div class="path-header">
        <span>📱 IG (${{igW || '?'}}×${{igH || '?'}} · ${{igDur != null ? igDur+'s' : 'IMG'}} · ${{formatBytes(igSize)}})</span>
        <div style="display:flex;gap:4px;">
          <button class="btn sm" onclick="copyText('${{escJs(igAbs)}}')" title="Копировать путь IG">📋</button>
          <button class="btn sm" onclick="revealInFinder('${{escJs(igAbs)}}')" title="Показать IG в Finder">📂</button>
        </div>
      </div>
      <div class="path-text">${{esc(igRel)}}</div>
    </div>` : "";

  let carouselHtml = "";
  if (!showingHq && item.media.length > 1) {{
    carouselHtml = `<div class="carousel-strip">` + item.media.map((m, i) =>
      `<button onclick="swapMedia('${{item.id}}', '${{mediaUrlForIg(m.rel_path)}}', '${{m.media_type}}')">Слайд ${{i+1}}</button>`
    ).join("") + `</div>`;
  }}

  const topHqPill = actionMeta
    ? `<span class="pill ${{actionMeta.cls}}">${{actionMeta.pill}}</span>`
    : (ov ? '<span class="pill hq">💎 HQ ПОДТВЕРЖДЁН</span>' : '');

  const isHoliday = item.release_slot_type === "pinned" || item.release_slot_type === "rework+pinned";
  const holidayPill = isHoliday ? `<span class="pill holiday">📌 Праздник / дата</span>` : "";

  return `
  <div class="card status-${{dec.status}} ${{ov ? 'has-hq' : ''}} ${{isHoliday ? 'is-holiday' : ''}}">
    <div class="card-top">
      <div class="card-title">
        <span>${{titleLabel}}</span>
        <span style="color:var(--muted);font-weight:500;font-size:12px;">${{item.date}}</span>
        ${{holidayPill}}
        ${{topHqPill}}
        ${{activeAudio ? '<span class="pill audio">🔊 SOUND</span>' : ''}}
      </div>
      <span style="font-size:11.5px;color:var(--muted);"><strong>${{resStr}}</strong> · ${{durStr}}${{targetStr}}</span>
    </div>
    <div class="media-box ${{isStory ? 'vertical' : ''}}" id="box_${{item.id}}">
      ${{mediaHtml}}
      ${{toggleHtml}}
    </div>
    ${{carouselHtml}}
    <div class="card-body">
      ${{hqBoxHtml}}
      ${{igBoxHtml}}
      <div class="caption-edit-wrap">
        <textarea class="caption-edit" placeholder="Подпись поста + #хэштеги..." oninput="onCatalogCaptionInput('${{item.id}}', this.value)" onblur="flushCatalogCaption('${{item.id}}', this.value)">${{esc(item.caption || "")}}</textarea>
        <span class="cap-st" id="capst_${{item.id}}"></span>
      </div>
      <div class="actions">
        <button class="act-btn ${{dec.status==='include'?'on-include':''}}" onclick="setStatus('${{item.id}}','include')">✅ В план</button>
        <button class="act-btn ${{dec.status==='montage'?'on-montage':''}}" onclick="setStatus('${{item.id}}','montage')">🎬 Монтаж</button>
        <button class="act-btn ${{dec.status==='skip'?'on-skip':''}}" onclick="setStatus('${{item.id}}','skip')">❌ Скип</button>
      </div>
      <input class="note-input" placeholder="Заметка..." value="${{esc(dec.note)}}" onchange="setNote('${{item.id}}', this.value)">
    </div>
  </div>`;
}}

function swapMedia(id, src, type) {{
  const box = document.getElementById("box_" + id);
  const existing = box.querySelector("video, img");
  if (!existing) return;
  const el = document.createElement(type === "image" ? "img" : "video");
  el.src = src;
  if (type !== "image") {{ el.controls = true; el.loop = true; el.muted = true; el.playsInline = true; }}
  existing.replaceWith(el);
}}

function render() {{
  renderTabsAndMonths();
  const tabDef = TABS.find(t => t.id === state.tab) || TABS[0];
  const q = document.getElementById("search").value.trim().toLowerCase();
  const hqFilter = document.getElementById("hqFilter").value;
  const stFilter = document.getElementById("statusFilter").value;
  const spFilter = document.getElementById("specFilter").value;

  let scopeList = CATALOG.items.filter(tabDef.filter);
  if (state.month !== "all") {{
    scopeList = scopeList.filter(x => x.month === state.month);
  }}

  let cHq=0, cProp=0, cNoHq=0;
  scopeList.forEach(x => {{
    if (state.overrides[x.id]) cHq++;
    else if (hasPendingProposal(x.id)) cProp++;
    else cNoHq++;
  }});
  document.getElementById("stats").innerHTML = `
    <span class="hq-stat">💎 Подтверждено: <strong>${{cHq}} / ${{scopeList.length}}</strong></span>
    <span class="prop-stat">💡 Предложений: <strong>${{cProp}}</strong></span>
    <span>⚠️ Без HQ: <strong>${{cNoHq}}</strong></span>
  `;

  let list = scopeList.filter(x => {{
    const dec = getDecision(x);
    const ov = getOverride(x.id);
    const sug = getSuggestion(x.id);
    const pending = hasPendingProposal(x.id);
    const rej = !!state.rejected[x.id];

    if (hqFilter === "unified_upscaled" && !(ov && ov.unified_action === "upscaled_2x_sharpen_1080")) return false;
    if (hqFilter === "unified_downscaled" && !(ov && ov.unified_action === "downscaled_to_1080")) return false;
    if (hqFilter === "unified_copied" && !(ov && ov.unified_action === "copied_1080")) return false;
    if (hqFilter === "pending_prop" && !pending) return false;
    if (hqFilter === "prop_high" && !(pending && sug.best_confidence === "high")) return false;
    if (hqFilter === "prop_medlow" && !(pending && sug.best_confidence !== "high")) return false;
    if (hqFilter === "confirmed_hq" && !ov) return false;
    if (hqFilter === "no_hq_no_prop" && (ov || pending)) return false;
    if (hqFilter === "rejected_prop" && !rej) return false;

    if (stFilter !== "all" && dec.status !== stFilter) return false;
    if (spFilter === "audio" && !(ov ? ov.has_real_audio : x.has_real_audio)) return false;
    const dur = ov && ov.duration != null ? ov.duration : x.duration;
    if (spFilter === "long" && !(dur >= 6)) return false;
    if (spFilter === "short" && !(dur != null && dur < 6)) return false;
    if (spFilter === "multi_story" && !(x.story_day_total >= 2)) return false;

    if (q) {{
      const candPaths = sug ? sug.candidates.map(c => c.rel_path).join(" ") : "";
      const hay = `${{x.id}} ${{x.date}} ${{x.orig_day_id || ''}} ${{x.orig_date || ''}} ${{x.caption}} ${{x.primary_path}} ${{ov ? ov.path : ''}} ${{candPaths}} ${{dec.note}}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});

  const app = document.getElementById("app");
  const pager = document.getElementById("pager");

  if (state.tab === "stories") {{
    const groups = new Map();
    for (const item of list) {{
      const g = item.story_day_group || item.date;
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(item);
    }}
    let htmlOut = "";
    for (const [day, items] of groups.entries()) {{
      const idsJson = JSON.stringify(items.map(i => i.id)).replace(/"/g, "'");
      const eraBadge = items[0].story_era === "challenge_era" ? "🔥 Период челленджа" : "✨ После челленджа";
      htmlOut += `
        <section class="story-day-section">
          <div class="story-day-header">
            <div>
              <strong style="font-size:15px;">📅 ${{day}}</strong>
              <span style="color:var(--muted);font-size:13px;margin-left:8px;">${{items.length}} сториз · ${{eraBadge}}</span>
            </div>
            <div style="display:flex;gap:6px;">
              <button class="btn" onclick="setGroupStatus(${{idsJson}}, 'montage')">🎬 Весь день в монтаж</button>
              <button class="btn" onclick="setGroupStatus(${{idsJson}}, 'include')">✅ Весь день в план</button>
              <button class="btn" onclick="setGroupStatus(${{idsJson}}, 'skip')">❌ Скип день</button>
            </div>
          </div>
          <div class="grid compact">${{items.map(it => renderCard(it, true)).join("")}}</div>
        </section>`;
    }}
    app.innerHTML = htmlOut || `<p style="color:var(--muted)">Ничего не найдено по фильтрам.</p>`;
    pager.innerHTML = "";
    return;
  }}

  const useCompactGrid = list.every(x => !hasPendingProposal(x.id));
  const totalPages = Math.max(1, Math.ceil(list.length / state.perPage));
  if (state.page > totalPages) state.page = totalPages;
  const start = (state.page - 1) * state.perPage;
  const slice = list.slice(start, start + state.perPage);

  app.innerHTML = slice.length
    ? `<div class="grid ${{useCompactGrid ? 'compact' : ''}}">${{slice.map(it => renderCard(it, false)).join("")}}</div>`
    : `<p style="color:var(--muted)">В этом месяце по выбранным фильтрам ничего нет.</p>`;

  // Bottom navigation: month prev/next OR pagination
  const months = getTabMonths(state.tab);
  let pagerHtml = "";
  if (totalPages > 1) {{
    pagerHtml += `
      <button class="btn" ${{state.page <= 1 ? 'disabled' : ''}} onclick="goPage(${{state.page - 1}})">← Страница</button>
      <span style="font-size:13px;color:var(--muted);">Стр. ${{state.page}} / ${{totalPages}} (${{list.length}} шт.)</span>
      <button class="btn" ${{state.page >= totalPages ? 'disabled' : ''}} onclick="goPage(${{state.page + 1}})">Страница →</button>
    `;
  }}
  if (state.month !== "all" && months.length > 1) {{
    const mIdx = months.indexOf(state.month);
    const prevM = mIdx > 0 ? months[mIdx - 1] : null;
    const nextM = mIdx >= 0 && mIdx < months.length - 1 ? months[mIdx + 1] : null;
    pagerHtml += `
      <div style="display:flex;gap:10px;align-items:center;">
        ${{prevM ? `<button class="btn hq" onclick="switchMonth('${{prevM}}')">← ${{formatMonthLabel(prevM)}}</button>` : ''}}
        <span style="font-size:13px;color:var(--muted);">Месяц: <strong>${{formatMonthLabel(state.month)}}</strong></span>
        ${{nextM ? `<button class="btn hq" onclick="switchMonth('${{nextM}}')">${{formatMonthLabel(nextM)}} →</button>` : ''}}
      </div>`;
  }}
  pager.innerHTML = pagerHtml;
}}

function goPage(p) {{
  state.page = p;
  window.scrollTo({{ top: 0, behavior: "smooth" }});
  render();
}}

initServer();
</script>
</body>
</html>
"""
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    (REVIEW_DIR / "review.html").write_text(html_doc, encoding="utf-8")


def main():
    print("Scanning dump and probing media...")
    items = build_items()
    save_outputs(items)
    print(f"Done! Indexed {len(items)} items.")
    print(f"  -> {DATA_DIR / 'catalog.json'}")
    print(f"  -> {DATA_DIR / 'catalog.csv'}")
    print(f"  -> {REVIEW_DIR / 'index.html'}")
    missing = [x["id"] for x in items if not x["primary_path"]]
    if missing:
        print(f"WARNING: items without local media: {missing}")


if __name__ == "__main__":
    main()
