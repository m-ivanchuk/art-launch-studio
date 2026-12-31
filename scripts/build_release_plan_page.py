#!/usr/bin/env python3
"""
Builds the Release Plan & Curation page (`review/plan.html`) strictly from the 365 files
currently inside `media_1080/`, enriched with catalog metadata (`data/catalog.json`) and
existing release marks (`data/release_plan.json`).

Features on `review/plan.html`:
  - All 365 `media_1080/` videos with instant playback (auto-proxy for .mov in server mode)
  - 1-click toggles per video:
      * "Переделать / заменить" (with quick reason tags: Чувствительное, Мед. серия, Доделать, Новая анимация)
      * "Оставить на дате" (pins to original MM-DD with optional MM-DD tweak + duplicate-date collision warnings)
      * Free-text note (auto-saved without reloading videos)
  - Everything unmarked stays in the "В перемешку" shuffle pool for the Jan 1 - Dec 31 schedule
  - Live counters, month tabs, category filters, Grid / List views, viewport autoplay, JSON & CSV export
"""

from __future__ import annotations

import json
from pathlib import Path

from project_ctx import load_project  # noqa: E402

CTX = load_project()
WORKSPACE = CTX.project_dir
MEDIA_1080_DIR = CTX.media_1080_dir
DATA_DIR = CTX.data_dir
REVIEW_DIR = CTX.pages_dir
CATALOG_PATH = CTX.catalog_path
OVERRIDES_PATH = CTX.overrides_path
RELEASE_PLAN_PATH = CTX.release_plan_path


def load_json_safe(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def collect_media_1080_items() -> list[dict]:
    catalog = load_json_safe(CATALOG_PATH, {"items": []})
    by_id = {it["id"]: it for it in catalog.get("items", []) if it.get("bucket") == "challenge"}
    ov_raw = load_json_safe(OVERRIDES_PATH, {})
    overrides = ov_raw.get("overrides", ov_raw) if isinstance(ov_raw, dict) else {}

    disk_files = sorted(
        p for p in MEDIA_1080_DIR.iterdir()
        if p.is_file() and not p.name.startswith(".")
    )

    items = []
    for p in disk_files:
        iid = p.name[:7]  # day_XXX
        cat = by_id.get(iid, {})
        ov = overrides.get(iid, {})
        date_str = cat.get("date") or p.stem[8:18]
        mmdd = date_str[5:10] if len(date_str) >= 10 else ""
        day_num = cat.get("day_number")
        if day_num is None and iid.startswith("day_"):
            try:
                day_num = int(iid.split("_")[1])
            except Exception:
                day_num = 0
        st = p.stat()

        items.append({
            "id": iid,
            "day_number": day_num,
            "date": date_str,
            "month": date_str[:7],
            "mmdd": mmdd,
            "filename": p.name,
            "rel_path": f"media_1080/{p.name}",
            "abs_path": str(p.resolve()),
            "ext": p.suffix.lower(),
            "width": cat.get("width") or ov.get("width") or 1080,
            "height": cat.get("height") or ov.get("height") or 1080,
            "duration": cat.get("duration") if cat.get("duration") is not None else ov.get("duration"),
            "has_real_audio": bool(cat.get("has_real_audio") or ov.get("has_real_audio")),
            "size_bytes": st.st_size,
            "cache_bust": f"{st.st_mtime_ns}_{st.st_size}",
            "codec": ov.get("codec") or "",
            "unified_action": cat.get("unified_action") or ov.get("unified_action") or "",
            "orig_day_id": cat.get("orig_day_id") or "",
            "orig_date": cat.get("orig_date") or "",
            "caption_en": cat.get("caption_en") or "",
            "hashtags": cat.get("hashtags") or [],
            "caption": cat.get("caption") or "",
            "caption_clean": cat.get("caption_clean") or "",
        })

    items.sort(key=lambda x: (x["day_number"] or 9999, x["id"]))
    return items


def generate_plan_html(items: list[dict], initial_plan: dict) -> str:
    items_json = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    plan_json = json.dumps(initial_plan, ensure_ascii=False).replace("</", "<\\/")
    workspace_json = json.dumps(str(WORKSPACE), ensure_ascii=False).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Art Launch Studio — План релиза (media_1080)</title>
<style>
  :root {{
    --bg: #0b0c10;
    --card: #141721;
    --card-2: #0f1119;
    --border: #252938;
    --text: #eef0f6;
    --muted: #8f96ad;
    --accent: #7c5cff;
    --cyan: #06b6d4;
    --violet: #a855f7;
    --green: #22c55e;
    --orange: #f97316;
    --amber: #f59e0b;
    --red: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.4;
  }}
  header {{
    position: sticky; top: 0; z-index: 80;
    background: rgba(11,12,16,0.96); backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border); padding: 11px 18px 10px;
  }}
  .top-row {{
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  }}
  h1 {{
    margin: 0; font-size: 16.5px; font-weight: 700;
    display: flex; align-items: center; gap: 9px; flex-wrap: wrap;
  }}
  .mode-pill {{
    font-size: 11px; font-weight: 600; padding: 3px 9px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--card); color: var(--muted);
  }}
  .mode-pill.live {{ border-color: rgba(34,197,94,0.5); background: rgba(34,197,94,0.14); color: #86efac; }}
  .mode-pill.offline {{ border-color: rgba(245,158,11,0.5); background: rgba(245,158,11,0.12); color: #fcd34d; }}
  .offline-banner {{
    margin-top: 8px; padding: 7px 11px; border-radius: 9px;
    background: rgba(245,158,11,0.1); border: 1px solid rgba(245,158,11,0.35);
    font-size: 12px; color: #fde68a; display: none; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
  }}
  .offline-banner code {{
    background: rgba(0,0,0,0.45); padding: 2px 7px; border-radius: 5px; color: #fff;
    font-family: ui-monospace, Menlo, monospace;
  }}

  /* Summary filter bar */
  .summary-bar {{
    display: flex; flex-wrap: wrap; gap: 7px; margin-top: 9px; align-items: center;
  }}
  .sum-pill {{
    background: var(--card); border: 1px solid var(--border); color: var(--muted);
    padding: 5px 11px; border-radius: 9px; cursor: pointer; font-size: 12px; font-weight: 600;
    display: inline-flex; align-items: center; gap: 6px; transition: all 0.12s;
  }}
  .sum-pill:hover {{ border-color: #4b526a; color: var(--text); }}
  .sum-pill strong {{ color: var(--text); }}
  .sum-pill.active {{ background: #262b3d; border-color: #64748b; color: #fff; }}
  .sum-pill.p-shuffle.active {{ background: rgba(34,197,94,0.18); border-color: var(--green); color: #bbf7d0; }}
  .sum-pill.p-pin {{ border-color: rgba(249,115,22,0.45); color: #fdba74; background: rgba(249,115,22,0.09); }}
  .sum-pill.p-pin strong {{ color: #fed7aa; }}
  .sum-pill.p-pin.active {{ background: rgba(249,115,22,0.26); border-color: var(--orange); color: #fff; }}
  .sum-pill.p-rework.active {{ background: rgba(239,68,68,0.2); border-color: var(--red); color: #fecaca; }}
  .sum-pill.p-caption {{ border-color: rgba(168,85,247,0.48); color: #d8b4fe; background: rgba(168,85,247,0.09); }}
  .sum-pill.p-caption strong {{ color: #f3e8ff; }}
  .sum-pill.p-caption.active {{ background: rgba(168,85,247,0.28); border-color: var(--violet); color: #fff; }}
  .sum-pill.p-replaced {{ border-color: rgba(6,182,212,0.48); color: #67e8f9; background: rgba(6,182,212,0.09); }}
  .sum-pill.p-replaced strong {{ color: #cffafe; }}
  .sum-pill.p-replaced.active {{ background: rgba(6,182,212,0.26); border-color: var(--cyan); color: #fff; }}
  .sum-pill.p-both.active {{ background: rgba(249,115,22,0.24); border-color: var(--orange); color: #fed7aa; }}
  .sum-pill.p-conflict {{ border-color: rgba(245,158,11,0.6); color: #fcd34d; background: rgba(245,158,11,0.12); }}
  .sum-pill.p-conflict.active {{ background: rgba(245,158,11,0.28); border-color: var(--amber); color: #fff; }}

  /* Month strip */
  .month-bar {{
    display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; padding-top: 8px;
    border-top: 1px solid rgba(255,255,255,0.06);
  }}
  .m-pill {{
    background: var(--card-2); border: 1px solid var(--border); color: var(--muted);
    padding: 4px 8px; border-radius: 7px; cursor: pointer; font-size: 11.5px;
    display: inline-flex; align-items: center; gap: 5px; transition: all 0.12s;
  }}
  .m-pill:hover {{ border-color: #4b526a; color: var(--text); }}
  .m-pill.active {{ background: #262b3d; border-color: var(--orange); color: #fff; font-weight: 600; }}
  .m-badges {{ font-size: 10px; opacity: 0.95; display: inline-flex; gap: 4px; }}
  .mb-r {{ color: #fca5a5; }}
  .mb-c {{ color: #d8b4fe; font-weight: 700; }}
  .mb-n {{ color: #67e8f9; font-weight: 700; }}
  .mb-p {{ color: #fb923c; font-weight: 700; }}

  /* Controls row */
  .controls {{
    display: flex; flex-wrap: wrap; gap: 7px; margin-top: 8px; align-items: center;
  }}
  input[type="search"], input[type="text"], select {{
    background: var(--card); border: 1px solid var(--border); color: var(--text);
    padding: 6px 9px; border-radius: 8px; font-size: 12px;
  }}
  button.btn, a.btn {{
    background: #222636; border: 1px solid var(--border); color: var(--text);
    padding: 6px 10px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 500;
    text-decoration: none; display: inline-flex; align-items: center; gap: 5px;
  }}
  button.btn:hover, a.btn:hover {{ background: #2e3449; }}
  button.btn.primary {{ background: var(--green); border-color: var(--green); color: #051609; font-weight: 700; }}
  button.btn.primary:hover {{ background: #34d369; }}
  button.btn.active-toggle {{ background: rgba(124,92,255,0.24); border-color: var(--accent); color: #ddd6fe; }}
  button.btn.sm {{ padding: 3px 7px; font-size: 11px; border-radius: 6px; }}

  .view-switch {{
    display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden;
  }}
  .view-switch button {{
    background: var(--card); border: none; color: var(--muted); padding: 6px 10px;
    font-size: 12px; cursor: pointer; font-weight: 500;
  }}
  .view-switch button.active {{ background: var(--accent); color: #fff; font-weight: 600; }}

  main {{ padding: 14px 18px 40px; max-width: 1920px; margin: 0 auto; }}

  /* Grid view */
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(295px, 1fr));
    gap: 13px;
  }}
  /* List view */
  .list-view {{
    display: flex; flex-direction: column; gap: 9px; max-width: 1280px; margin: 0 auto;
  }}

  .card {{
    background: var(--card); border: 1px solid var(--border); border-radius: 12px;
    overflow: hidden; display: flex; flex-direction: column; transition: border-color 0.15s, box-shadow 0.15s;
  }}
  .card.is-replaced {{
    border-color: rgba(6,182,212,0.75);
    box-shadow: 0 0 0 1px rgba(6,182,212,0.28);
    background: #0f1a22;
  }}
  .list-view .card.is-replaced {{
    border-left: 4px solid var(--cyan);
  }}
  .card.is-needs-caption {{
    border-color: rgba(168,85,247,0.85);
    box-shadow: 0 0 0 1px rgba(168,85,247,0.34);
    background: #171326;
  }}
  .list-view .card.is-needs-caption {{
    border-left: 4px solid var(--violet);
  }}
  .card.is-pin {{
    border-color: rgba(249,115,22,0.85);
    box-shadow: 0 0 0 1px rgba(249,115,22,0.34);
    background: #1d150f;
  }}
  .list-view .card.is-pin {{
    border-left: 4px solid var(--orange);
  }}
  .card.is-rework {{
    border-color: rgba(239,68,68,0.8);
    box-shadow: 0 0 0 1px rgba(239,68,68,0.3);
    background: #1a141a;
  }}
  .card.is-rework.is-pin {{
    border-color: rgba(249,115,22,0.9);
    box-shadow: 0 0 0 1px rgba(239,68,68,0.38);
    background: #201512;
  }}

  .list-view .card {{
    flex-direction: row; align-items: stretch;
  }}
  .list-view .media-wrap {{
    width: 170px; min-width: 170px; aspect-ratio: 1 / 1; flex-shrink: 0;
  }}
  .list-view .card-main {{
    flex: 1; display: flex; flex-direction: column; min-width: 0;
  }}

  .card-top {{
    display: flex; justify-content: space-between; align-items: center; gap: 6px;
    padding: 7px 10px; background: rgba(0,0,0,0.25); border-bottom: 1px solid rgba(255,255,255,0.06);
  }}
  .card-title {{
    font-size: 13px; font-weight: 700; display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  }}
  .date-txt {{ color: var(--muted); font-weight: 500; font-size: 11.5px; }}
  .meta-right {{
    display: flex; align-items: center; gap: 5px; font-size: 11px; color: var(--muted); flex-shrink: 0;
  }}

  .pill {{
    font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 999px; white-space: nowrap;
  }}
  .pill.shuffle {{ background: rgba(34,197,94,0.14); color: #86efac; border: 1px solid rgba(34,197,94,0.35); }}
  .pill.pin {{ background: rgba(249,115,22,0.24); color: #fdba74; border: 1px solid rgba(249,115,22,0.65); }}
  .pill.rework {{ background: rgba(239,68,68,0.22); color: #fca5a5; border: 1px solid rgba(239,68,68,0.55); }}
  .pill.replaced {{ background: rgba(6,182,212,0.22); color: #67e8f9; border: 1px solid rgba(6,182,212,0.62); }}
  .pill.needs-caption {{ background: rgba(168,85,247,0.26); color: #e9d5ff; border: 1px solid rgba(168,85,247,0.7); }}
  .pill.conflict {{ background: rgba(245,158,11,0.25); color: #fde047; border: 1px solid rgba(245,158,11,0.7); }}
  .pill.audio {{ background: rgba(245,158,11,0.9); color: #000; }}

  .media-wrap {{
    position: relative; background: #000; aspect-ratio: 1 / 1; width: 100%;
    display: flex; align-items: center; justify-content: center; overflow: hidden;
  }}
  .media-wrap video {{
    width: 100%; height: 100%; object-fit: contain; display: block;
  }}

  .card-body {{
    padding: 9px 10px 10px; display: flex; flex-direction: column; gap: 7px; flex: 1;
  }}

  /* Big primary toggle buttons */
  .toggle-row {{
    display: grid; grid-template-columns: 1fr 1fr; gap: 6px;
  }}
  .flag-btn {{
    padding: 7px 6px; border-radius: 8px; border: 1px solid var(--border);
    background: #1c2030; color: #b7bfd4; cursor: pointer;
    font-size: 11.5px; font-weight: 600; transition: all 0.12s;
    display: flex; align-items: center; justify-content: center; gap: 4px;
    text-align: center;
  }}
  .flag-btn:hover {{ background: #262b40; color: #fff; }}
  .flag-btn.on-rework {{
    background: rgba(239,68,68,0.24); border-color: var(--red); color: #fecaca;
    box-shadow: inset 0 0 0 1px rgba(239,68,68,0.35);
  }}
  .flag-btn.on-pin {{
    background: rgba(249,115,22,0.24); border-color: var(--orange); color: #fed7aa;
    box-shadow: inset 0 0 0 1px rgba(249,115,22,0.38);
  }}

  /* Contextual sub-panels */
  .sub-panel {{
    border-radius: 8px; padding: 6px 8px; font-size: 11px;
    display: flex; flex-direction: column; gap: 5px;
  }}
  .sub-panel.rework-sub {{
    background: rgba(239,68,68,0.09); border: 1px solid rgba(239,68,68,0.32);
  }}
  .sub-panel.replaced-sub {{
    background: rgba(6,182,212,0.1); border: 1px solid rgba(6,182,212,0.42);
  }}
  .sub-panel.pin-sub {{
    background: rgba(249,115,22,0.1); border: 1px solid rgba(249,115,22,0.38);
  }}
  .replace-row {{
    display: flex; align-items: center; gap: 5px; margin-top: 2px;
  }}
  .replace-btn {{
    flex: 1; padding: 6px 8px; border-radius: 7px;
    background: rgba(6,182,212,0.2); border: 1px solid rgba(6,182,212,0.68);
    color: #cffafe; cursor: pointer; font-size: 11.5px; font-weight: 700;
    display: inline-flex; align-items: center; justify-content: center; gap: 5px;
    transition: all 0.12s;
  }}
  .replace-btn:hover:not(:disabled) {{
    background: rgba(6,182,212,0.34); border-color: #22d3ee; color: #fff;
  }}
  .replace-btn:disabled {{ opacity: 0.6; cursor: wait; }}
  .replaced-meta {{
    font-size: 11px; color: #a5f3fc; display: flex; align-items: center; justify-content: space-between; gap: 6px;
    flex-wrap: wrap;
  }}
  .replaced-src {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 10.5px;
    color: #67e8f9; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 100%;
  }}
  .replaced-actions {{
    display: flex; align-items: center; gap: 5px; flex-wrap: wrap;
  }}
  .btn.revert {{
    background: rgba(239,68,68,0.14); border-color: rgba(239,68,68,0.45); color: #fca5a5;
  }}
  .btn.revert:hover {{ background: rgba(239,68,68,0.28); color: #fff; }}
  .chip-row {{
    display: flex; flex-wrap: wrap; gap: 4px;
  }}
  .chip {{
    background: rgba(0,0,0,0.35); border: 1px solid rgba(255,255,255,0.14);
    color: #cbd5e1; padding: 3px 7px; border-radius: 6px; cursor: pointer; font-size: 10.5px;
  }}
  .chip:hover {{ border-color: rgba(239,68,68,0.6); color: #fff; }}
  .chip.active {{
    background: rgba(239,68,68,0.32); border-color: #f87171; color: #fff; font-weight: 600;
  }}

  .pin-row {{
    display: flex; align-items: center; gap: 5px; flex-wrap: wrap;
  }}
  .pin-row select {{
    padding: 3px 6px; font-size: 11px; border-radius: 6px; background: #0c0e15;
  }}
  .pin-reset {{
    background: none; border: none; color: #fdba74; cursor: pointer;
    font-size: 10.5px; text-decoration: underline; padding: 0 3px;
  }}

  .note-input {{
    width: 100%; background: #0d0f17; border: 1px solid var(--border); color: var(--text);
    padding: 5px 8px; border-radius: 7px; font-size: 11.5px;
  }}
  .note-input:focus {{ outline: none; border-color: var(--orange); }}

  .caption-box {{
    background: rgba(0,0,0,0.26); border: 1px solid rgba(255,255,255,0.06);
    border-radius: 7px; padding: 6px 8px; display: flex; flex-direction: column; gap: 5px;
    margin-top: auto;
  }}
  .caption-box.needs-caption {{
    background: rgba(168,85,247,0.11); border-color: rgba(168,85,247,0.52);
  }}
  .caption-head {{
    display: flex; align-items: center; justify-content: space-between; gap: 5px; flex-wrap: wrap;
  }}
  .cap-flag-btn {{
    padding: 3px 7px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.12);
    background: rgba(255,255,255,0.04); color: var(--muted); cursor: pointer;
    font-size: 10.5px; font-weight: 600; display: inline-flex; align-items: center; gap: 4px;
    transition: all 0.12s;
  }}
  .cap-flag-btn:hover {{ border-color: rgba(168,85,247,0.65); color: #e9d5ff; }}
  .cap-flag-btn.on {{
    background: rgba(168,85,247,0.28); border-color: var(--violet); color: #f3e8ff;
  }}
  .cap-done-btn {{
    padding: 3px 7px; border-radius: 6px; border: 1px solid rgba(34,197,94,0.55);
    background: rgba(34,197,94,0.18); color: #86efac; cursor: pointer;
    font-size: 10.5px; font-weight: 700; transition: all 0.12s;
  }}
  .cap-done-btn:hover {{ background: rgba(34,197,94,0.32); color: #fff; }}
  .cap-save-status {{
    font-size: 10px; color: #86efac; opacity: 0.9; white-space: nowrap;
  }}
  .cap-save-status.saving {{ color: #fde68a; }}
  .cap-save-status.err {{ color: #fca5a5; }}
  .caption-en-edit {{
    width: 100%; min-height: 40px; resize: none; overflow: hidden;
    background: rgba(0,0,0,0.18); border: 1px solid rgba(255,255,255,0.05); color: #e5e9f5;
    padding: 5px 7px; border-radius: 6px; font-size: 12px; font-family: inherit; line-height: 1.4;
    transition: border-color 0.12s, background 0.12s;
  }}
  .caption-en-edit:hover {{
    border-color: rgba(255,255,255,0.18); background: rgba(0,0,0,0.32);
  }}
  .caption-en-edit:focus {{
    outline: none; border-color: #a855f7; background: #0a0c12; color: #fff;
  }}
  .caption-tags-edit {{
    width: 100%; background: transparent; border: 1px solid transparent; color: #8590ab;
    padding: 3px 6px; border-radius: 5px; font-size: 10.5px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    transition: border-color 0.12s, background 0.12s, color 0.12s;
  }}
  .caption-tags-edit:hover {{
    border-color: rgba(255,255,255,0.14); background: rgba(0,0,0,0.28); color: #cbd5e1;
  }}
  .caption-tags-edit:focus {{
    outline: none; border-color: #7c5cff; background: #0a0c12; color: #e2e8f0;
  }}
  .filename-line {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 10px; color: #6f7791; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }}

  .pager {{
    display: flex; justify-content: center; align-items: center; gap: 10px;
    margin: 22px 0 10px; flex-wrap: wrap;
  }}
  .toast {{
    position: fixed; bottom: 20px; right: 20px; z-index: 300;
    background: #1e293b; border: 1px solid #38bdf8; color: #f8fafc;
    padding: 9px 14px; border-radius: 10px; font-size: 12.5px; font-weight: 500;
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
      Art Launch Studio — План релиза (media_1080)
      <span id="modePill" class="mode-pill">Проверка сервера...</span>
    </h1>
    <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
      <a class="btn" href="index.html">💎 Review Studio</a>
      <button class="btn" onclick="exportCsv()">📊 Экспорт CSV</button>
      <button class="btn" onclick="triggerImport()">📂 Импорт JSON</button>
      <button class="btn primary" onclick="exportJson()">💾 Экспорт release_plan.json</button>
      <input type="file" id="fileImport" accept=".json" style="display:none" onchange="handleImport(event)">
    </div>
  </div>

  <div id="offlineBanner" class="offline-banner">
    <div>
      ⚠️ Открыто как <code>file://</code>. Для мгновенного автосохранения в <code>data/release_plan.json</code> и плавного превью <code>.mov</code> запусти:
      <code>python3 scripts/review_server.py --page plan</code>
    </div>
    <button class="btn sm" onclick="copyText('python3 scripts/review_server.py --page plan')">📋 Скопировать команду</button>
  </div>

  <div class="summary-bar" id="summaryBar"></div>
  <div class="month-bar" id="monthBar"></div>

  <div class="controls">
    <input type="search" id="search" placeholder="Поиск: день, дата, подпись, заметка..." style="min-width:225px;" oninput="onFilterChange()">
    <select id="reasonFilter" onchange="onFilterChange()">
      <option value="all">Все детали / теги</option>
      <option value="needs_caption">✍️ Нужен новый текст</option>
      <option value="replaced">🆕 Заменённые видео</option>
      <option value="no_caption_en">⏳ Без английского текста</option>
      <option value="sensitive">⚠️ Чувствительный контент</option>
      <option value="medical">🏥 Мед. приложение (NL)</option>
      <option value="polish">✏️ Доделать / подправить</option>
      <option value="replace">🆕 Заменить на новую (тег)</option>
      <option value="has_note">💬 Есть заметка</option>
      <option value="audio">🔊 Есть звук</option>
    </select>
    <select id="sortOrder" onchange="onFilterChange()">
      <option value="day">Порядок: День 001 → 365</option>
      <option value="calendar">Календарь: 1 янв → 31 дек</option>
      <option value="marked_first">Сначала отмеченные</option>
      <option value="replaced_newest">Сначала недавно заменённые</option>
    </select>
    <div class="view-switch">
      <button id="btnGrid" class="active" onclick="setViewMode('grid')">⊞ Сетка</button>
      <button id="btnList" onclick="setViewMode('list')">☰ Список</button>
    </div>
    <button id="btnAutoplay" class="btn active-toggle" onclick="toggleAutoplay()" title="Воспроизводить только видимые на экране видео (без тормозов)">▶ Автоплей видимых: ВКЛ</button>
    <span id="shownCount" style="margin-left:auto; font-size:12px; color:var(--muted);"></span>
  </div>
</header>

<main id="app"></main>
<div class="pager" id="pager"></div>
<div class="toast" id="toast"></div>

<script>
let MEDIA_ITEMS = {items_json};
const EMBEDDED_PLAN = {plan_json};
const WORKSPACE_ROOT = {workspace_json};

const STORAGE_PLAN = "art_launch_release_plan_v2";
const STORAGE_MONTH = "art_launch_plan_month_v2";
const STORAGE_VIEW = "art_launch_plan_view_v1";
const STORAGE_AUTOPLAY = "art_launch_plan_autoplay_v1";

const MONTH_SHORT = {{
  "01": "Янв", "02": "Фев", "03": "Мар", "04": "Апр", "05": "Май", "06": "Июн",
  "07": "Июл", "08": "Авг", "09": "Сен", "10": "Окт", "11": "Ноя", "12": "Дек"
}};
const MONTH_GEN = {{
  "01": "янв", "02": "фев", "03": "мар", "04": "апр", "05": "мая", "06": "июн",
  "07": "июл", "08": "авг", "09": "сен", "10": "окт", "11": "ноя", "12": "дек"
}};
const DAYS_IN_MONTH = {{
  "01": 31, "02": 28, "03": 31, "04": 30, "05": 31, "06": 30,
  "07": 31, "08": 31, "09": 30, "10": 31, "11": 30, "12": 31
}};
const REWORK_CHIPS = [
  {{ key: "sensitive", label: "⚠️ Чувствительное" }},
  {{ key: "medical",   label: "🏥 Мед. серия" }},
  {{ key: "polish",    label: "✏️ Доделать" }},
  {{ key: "replace",   label: "🆕 Новая анимация" }},
];
const ACTION_LABELS = {{
  "copied_1080": "1080×1080",
  "downscaled_to_1080": "↓ 1080×1080",
  "upscaled_2x_sharpen_1080": "↑ 2×→1080",
  "transcoded_1080": "MP4 1080",
  "padded_to_1080": "⬛ 1080 (поля)",
}};

let ITEM_BY_ID = Object.fromEntries(MEDIA_ITEMS.map(x => [x.id, x]));
let ALL_MONTHS = [...new Set(MEDIA_ITEMS.map(x => x.month))].sort();

let state = {{
  serverMode: false,
  serverCapabilities: new Set(),
  workspace: WORKSPACE_ROOT,
  planItems: {{ ...(EMBEDDED_PLAN.items || {{}}) }},
  category: "all",   // all | shuffle | rework | pin | needs_caption | replaced | both | conflict
  month: localStorage.getItem(STORAGE_MONTH) || "all",
  viewMode: localStorage.getItem(STORAGE_VIEW) || "grid",
  autoplayVisible: localStorage.getItem(STORAGE_AUTOPLAY) !== "0",
  page: 1,
  perPage: 60,
  recentlyReplaced: new Set(),
  busyReplace: new Set(),
  editingCaption: new Set(),
}};

function rebuildItemIndex() {{
  ITEM_BY_ID = Object.fromEntries(MEDIA_ITEMS.map(x => [x.id, x]));
  ALL_MONTHS = [...new Set(MEDIA_ITEMS.map(x => x.month))].sort();
}}

try {{
  const saved = localStorage.getItem(STORAGE_PLAN);
  if (saved) {{
    const parsed = JSON.parse(saved);
    const savedAt = parsed.updated_at || "";
    const embAt = (EMBEDDED_PLAN && EMBEDDED_PLAN.updated_at) || "";
    if (!embAt || savedAt >= embAt) {{
      state.planItems = {{ ...state.planItems, ...(parsed.items || parsed) }};
    }}
  }}
}} catch(e) {{}}

let noteTimers = {{}};
let captionTimers = {{}};
let videoObserver = null;

function autoResizeTextarea(ta) {{
  if (!ta) return;
  ta.style.height = "auto";
  ta.style.height = Math.max(40, ta.scrollHeight + 2) + "px";
}}

function toast(msg) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(el._t);
  el._t = setTimeout(() => {{ el.style.display = "none"; }}, 2400);
}}

async function copyText(txt) {{
  try {{
    await navigator.clipboard.writeText(txt);
    toast("📋 Скопировано: " + (txt.length > 58 ? "..." + txt.slice(-53) : txt));
  }} catch(e) {{
    prompt("Скопируй:", txt);
  }}
}}

function esc(s) {{
  return String(s || "").replace(/[&<>"]/g, c => ({{ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;" }}[c]));
}}
function escJs(s) {{
  return String(s || "").replace(/\\\\/g, "\\\\\\\\").replace(/'/g, "\\\\'");
}}
function formatMmDd(mmdd) {{
  if (!mmdd || mmdd.length < 5) return "—";
  const [mm, dd] = mmdd.split("-");
  return `${{parseInt(dd, 10)}} ${{MONTH_GEN[mm] || mm}}`;
}}
function formatFullDate(dateStr) {{
  if (!dateStr || dateStr.length < 10) return dateStr || "";
  const [y, m, d] = dateStr.split("-");
  return `${{parseInt(d, 10)}} ${{MONTH_GEN[m] || m}} ${{y}}`;
}}
function formatMonthLabel(ym) {{
  const [y, m] = ym.split("-");
  return `${{MONTH_SHORT[m] || m}} ${{y}}`;
}}

function baseName(p) {{
  return String(p || "").split(/[\\\\/]/).pop() || "";
}}

function isEntryActive(entry) {{
  return !!(
    entry.rework ||
    entry.pin_date ||
    entry.needs_caption ||
    entry.replaced ||
    (entry.note || "").trim() ||
    (entry.rework_reason || "").trim()
  );
}}

function getEntry(id) {{
  const raw = state.planItems[id] || {{}};
  const item = ITEM_BY_ID[id];
  return {{
    rework: !!raw.rework,
    rework_reason: raw.rework_reason || "",
    pin_date: !!raw.pin_date,
    pinned_mmdd: raw.pinned_mmdd || (item ? item.mmdd : ""),
    note: raw.note || "",
    needs_caption: !!raw.needs_caption,
    replaced: !!raw.replaced,
    replaced_at: raw.replaced_at || "",
    replaced_from: raw.replaced_from || "",
    replaced_action: raw.replaced_action || "",
    backup_path: raw.backup_path || "",
    backup_orig_filename: raw.backup_orig_filename || "",
    prev_rework: raw.prev_rework,
    prev_rework_reason: raw.prev_rework_reason || "",
    prev_orig_source_path: raw.prev_orig_source_path || "",
    prev_unified_action: raw.prev_unified_action || "",
    prev_orig_width: raw.prev_orig_width,
    prev_orig_height: raw.prev_orig_height,
  }};
}}

function getPinnedCollisions() {{
  // mmdd -> [id, id, ...]
  const map = {{}};
  for (const it of MEDIA_ITEMS) {{
    const e = getEntry(it.id);
    if (e.pin_date && e.pinned_mmdd) {{
      if (!map[e.pinned_mmdd]) map[e.pinned_mmdd] = [];
      map[e.pinned_mmdd].push(it.id);
    }}
  }}
  const conflicts = {{}};
  for (const [mmdd, ids] of Object.entries(map)) {{
    if (ids.length > 1) conflicts[mmdd] = ids;
  }}
  return conflicts;
}}

function mediaUrl(item) {{
  const v = item.cache_bust ? encodeURIComponent(item.cache_bust) : "";
  if (state.serverMode) {{
    return "/api/media?path=" + encodeURIComponent(item.abs_path) + (v ? "&v=" + v : "");
  }}
  return "../" + item.rel_path + (v ? "?v=" + v : "");
}}

async function initServer() {{
  try {{
    const pr = await fetch("/api/plan", {{ cache: "no-store" }});
    if (pr.ok) {{
      const pdata = await pr.json();
      if (pdata.ok) {{
        state.serverMode = true;
        state.workspace = pdata.workspace || state.workspace;
        state.serverCapabilities = new Set(Array.isArray(pdata.capabilities) ? pdata.capabilities : []);
        if (Array.isArray(pdata.media_items) && pdata.media_items.length) {{
          MEDIA_ITEMS = pdata.media_items;
          rebuildItemIndex();
        }}
        if (pdata.plan && pdata.plan.items) {{
          state.planItems = pdata.plan.items;
          localStorage.setItem(STORAGE_PLAN, JSON.stringify({{ updated_at: new Date().toISOString(), items: state.planItems }}));
        }}
        const pill = document.getElementById("modePill");
        const banner = document.getElementById("offlineBanner");
        if (!state.serverCapabilities.has("replace_media")) {{
          pill.textContent = "🟠 Перезапусти review_server.py для замены видео";
          pill.className = "mode-pill offline";
          banner.querySelector("div").innerHTML =
            "⚠️ Запущена прежняя версия <code>review_server.py</code> (без кнопок замены видео и редактирования текстов). Перезапусти в терминале (<code>Ctrl+C</code>), затем: <code>python3 scripts/review_server.py --page plan</code>";
          banner.style.display = "flex";
        }} else {{
          pill.textContent = "🟢 Сервер активен · автосохранение + замена видео";
          pill.className = "mode-pill live";
          banner.style.display = "none";
        }}
        updateUiButtons();
        render();
        return;
      }}
    }}
    // Check if an older review_server.py without /api/plan is running
    const r = await fetch("/api/ping", {{ cache: "no-store" }});
    if (r.ok) {{
      const pill = document.getElementById("modePill");
      pill.textContent = "🟠 Нужен перезапуск review_server.py";
      pill.className = "mode-pill offline";
      const banner = document.getElementById("offlineBanner");
      banner.querySelector("div").innerHTML =
        "⚠️ Запущена старая версия сервера без <code>/api/plan</code>. Перезапусти в терминале (<code>Ctrl+C</code>), затем: <code>python3 scripts/review_server.py --page plan</code>";
      banner.style.display = "flex";
      updateUiButtons();
      render();
      return;
    }}
  }} catch(e) {{}}

  const pill = document.getElementById("modePill");
  pill.textContent = "🟡 Автономный режим (file://)";
  pill.className = "mode-pill offline";
  document.getElementById("offlineBanner").style.display = "flex";
  updateUiButtons();
  render();
}}

async function saveItemToServer(id, entry) {{
  // Clean empty entries locally
  if (isEntryActive(entry)) {{
    state.planItems[id] = entry;
  }} else {{
    delete state.planItems[id];
  }}
  localStorage.setItem(STORAGE_PLAN, JSON.stringify({{ updated_at: new Date().toISOString(), items: state.planItems }}));

  if (!state.serverMode) return;
  try {{
    const r = await fetch("/api/plan", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id, ...entry }}),
    }});
    if (!r.ok) throw new Error("HTTP " + r.status);
  }} catch(e) {{
    toast("⚠️ Ошибка сохранения в data/release_plan.json");
  }}
}}

function refreshSingleCardInPlace(id, resetVideo=false) {{
  const conflicts = getPinnedCollisions();
  const el = document.getElementById("card_" + id);
  if (!el || !ITEM_BY_ID[id]) return false;
  const oldV = el.querySelector("video");
  const videoWasPlaying = oldV && !oldV.paused;
  const curTime = oldV ? oldV.currentTime : 0;
  const tmp = document.createElement("div");
  tmp.innerHTML = renderCardHtml(ITEM_BY_ID[id], conflicts);
  const newCard = tmp.firstElementChild;
  el.replaceWith(newCard);
  const v = newCard.querySelector("video");
  if (v) {{
    attachVideoBehavior(v);
    if (resetVideo) {{
      v.play().catch(() => {{}});
    }} else if (videoWasPlaying) {{
      v.addEventListener("loadedmetadata", () => {{ try {{ v.currentTime = curTime; }} catch(e){{}} v.play().catch(() => {{}}); }}, {{ once: true }});
    }}
  }}
  newCard.querySelectorAll("textarea.caption-en-edit").forEach(autoResizeTextarea);
  return true;
}}

function mutateItem(id, patch, silentNote=false) {{
  const cur = getEntry(id);
  const next = {{ ...cur, ...patch }};
  if (!next.rework) next.rework_reason = "";
  if (next.pin_date && !next.pinned_mmdd) {{
    next.pinned_mmdd = ITEM_BY_ID[id].mmdd;
  }}
  saveItemToServer(id, next);

  if (silentNote) {{
    renderSummaryAndMonths();
    return;
  }}

  // Update card in place so other videos don't reset/flicker!
  const conflicts = getPinnedCollisions();
  const cardEl = document.getElementById("card_" + id);
  const needsFullRefresh = (
    state.category !== "all" ||
    document.getElementById("reasonFilter").value !== "all" ||
    ["marked_first", "replaced_newest"].includes(document.getElementById("sortOrder").value)
  );
  if (needsFullRefresh || !cardEl) {{
    render();
    return;
  }}
  // Refresh affected card + any cards sharing old/new pinned date
  const refreshIds = new Set([id]);
  if (cur.pinned_mmdd && conflicts[cur.pinned_mmdd]) conflicts[cur.pinned_mmdd].forEach(x => refreshIds.add(x));
  if (next.pinned_mmdd && conflicts[next.pinned_mmdd]) conflicts[next.pinned_mmdd].forEach(x => refreshIds.add(x));
  // Also refresh any card that previously had a conflict badge
  document.querySelectorAll(".pill.conflict").forEach(el => {{
    const c = el.closest(".card");
    if (c && c.id.startsWith("card_")) refreshIds.add(c.id.slice(5));
  }});

  refreshIds.forEach(rid => refreshSingleCardInPlace(rid, false));
  renderSummaryAndMonths();
}}

function toggleRework(id) {{
  const cur = getEntry(id);
  mutateItem(id, {{ rework: !cur.rework }});
}}
function togglePin(id) {{
  const cur = getEntry(id);
  mutateItem(id, {{ pin_date: !cur.pin_date, pinned_mmdd: cur.pinned_mmdd || ITEM_BY_ID[id].mmdd }});
}}
function toggleNeedsCaption(id) {{
  const cur = getEntry(id);
  const nextVal = !cur.needs_caption;
  mutateItem(id, {{ needs_caption: nextVal }});
  toast(nextVal ? "✍️ Отмечено: переписать текст" : "✅ Отметка «Переписать текст» снята");
}}
function setReason(id, reasonKey) {{
  const cur = getEntry(id);
  mutateItem(id, {{ rework: true, rework_reason: cur.rework_reason === reasonKey ? "" : reasonKey }});
}}
function setPinnedPart(id, part, val) {{
  const cur = getEntry(id);
  const [oldM, oldD] = (cur.pinned_mmdd || ITEM_BY_ID[id].mmdd || "01-01").split("-");
  let m = part === "m" ? val : oldM;
  let d = part === "d" ? val : oldD;
  const maxD = DAYS_IN_MONTH[m] || 31;
  if (parseInt(d, 10) > maxD) d = String(maxD).padStart(2, "0");
  mutateItem(id, {{ pin_date: true, pinned_mmdd: `${{m}}-${{d}}` }});
}}
function resetPinDate(id) {{
  mutateItem(id, {{ pin_date: true, pinned_mmdd: ITEM_BY_ID[id].mmdd }});
}}
function onNoteInput(id, val) {{
  clearTimeout(noteTimers[id]);
  noteTimers[id] = setTimeout(() => {{
    mutateItem(id, {{ note: val }}, true);
  }}, 280);
}}

function requireServerCapability(cap, featureName) {{
  if (!state.serverMode) {{
    alert(`Для «${{featureName}}» запусти локальный сервер:\\n\\npython3 scripts/review_server.py --page plan`);
    return false;
  }}
  if (!state.serverCapabilities.has(cap)) {{
    alert(`Запущена прежняя версия review_server.py без «${{featureName}}».\\n\\nПерезапусти в терминале (Ctrl+C), затем:\\npython3 scripts/review_server.py --page plan`);
    return false;
  }}
  return true;
}}

function applyServerItemUpdate(id, updatedItem, planEntry, markRecentlyReplaced=false, resetVideo=false) {{
  if (updatedItem) {{
    const idx = MEDIA_ITEMS.findIndex(x => x.id === id);
    if (idx >= 0) MEDIA_ITEMS[idx] = updatedItem;
    ITEM_BY_ID[id] = updatedItem;
  }}
  if (planEntry && isEntryActive(planEntry)) {{
    state.planItems[id] = planEntry;
  }} else {{
    delete state.planItems[id];
  }}
  localStorage.setItem(STORAGE_PLAN, JSON.stringify({{ updated_at: new Date().toISOString(), items: state.planItems }}));
  if (markRecentlyReplaced) state.recentlyReplaced.add(id);

  if (!refreshSingleCardInPlace(id, resetVideo)) {{
    render();
  }} else {{
    renderSummaryAndMonths();
  }}
}}

async function pickReplacement(id) {{
  if (!requireServerCapability("replace_media", "Выбор нового видео на замену")) return;
  if (state.busyReplace.has(id)) return;
  const item = ITEM_BY_ID[id];
  const label = item ? `DAY ${{String(item.day_number).padStart(3, '0')}} (${{item.date}})` : id;

  state.busyReplace.add(id);
  refreshSingleCardInPlace(id, false);
  toast(`📂 Выбери новое видео в Finder для ${{label}}...`);

  try {{
    const r = await fetch("/api/pick-replacement", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id, label }}),
    }});
    const d = await r.json();
    state.busyReplace.delete(id);
    if (!d.ok) {{
      refreshSingleCardInPlace(id, false);
      toast("❌ " + (d.error || "Ошибка замены видео"));
      return;
    }}
    if (d.cancelled) {{
      refreshSingleCardInPlace(id, false);
      return;
    }}
    applyServerItemUpdate(id, d.item, d.plan_entry, true, true);
    const srcName = baseName((d.plan_entry || {{}}).replaced_from || "");
    const actLbl = ACTION_LABELS[d.action] || d.action || "1080×1080";
    toast(`🆕 ${{label}} заменён на ${{srcName}} (${{actLbl}}) · отмечен ✍️ Переписать текст`);
    if (d.warning) {{
      setTimeout(() => toast("⚠️ " + d.warning), 2600);
    }}
  }} catch(err) {{
    state.busyReplace.delete(id);
    refreshSingleCardInPlace(id, false);
    toast("❌ Ошибка связи с сервером: " + err);
  }}
}}

async function replaceByPrompt(id) {{
  if (!requireServerCapability("replace_media", "Замена видео по пути")) return;
  if (state.busyReplace.has(id)) return;
  const item = ITEM_BY_ID[id];
  const label = item ? `DAY ${{String(item.day_number).padStart(3, '0')}} (${{item.date}})` : id;
  const raw = prompt(`Вставь путь к новому видео для ${{label}} (можно перетащить файл в терминал и скопировать путь):`);
  if (!raw || !raw.trim()) return;

  state.busyReplace.add(id);
  refreshSingleCardInPlace(id, false);
  toast(`⏳ Заменяю видео для ${{label}}...`);

  try {{
    const r = await fetch("/api/replace-media", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id, path: raw.trim() }}),
    }});
    const d = await r.json();
    state.busyReplace.delete(id);
    if (!d.ok) {{
      refreshSingleCardInPlace(id, false);
      toast("❌ " + (d.error || "Ошибка замены видео"));
      return;
    }}
    applyServerItemUpdate(id, d.item, d.plan_entry, true, true);
    const srcName = baseName((d.plan_entry || {{}}).replaced_from || "");
    toast(`🆕 ${{label}} заменён на ${{srcName}} · отмечен ✍️ Переписать текст`);
    if (d.warning) {{
      setTimeout(() => toast("⚠️ " + d.warning), 2600);
    }}
  }} catch(err) {{
    state.busyReplace.delete(id);
    refreshSingleCardInPlace(id, false);
    toast("❌ Ошибка связи с сервером: " + err);
  }}
}}

async function revertReplacement(id) {{
  if (!requireServerCapability("revert_media", "Откат замены видео")) return;
  if (state.busyReplace.has(id)) return;
  const item = ITEM_BY_ID[id];
  const label = item ? `DAY ${{String(item.day_number).padStart(3, '0')}}` : id;
  if (!confirm(`Откатить замену для ${{label}} и вернуть оригинальный файл в media_1080/?`)) return;

  state.busyReplace.add(id);
  refreshSingleCardInPlace(id, false);
  try {{
    const r = await fetch("/api/revert-media", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id }}),
    }});
    const d = await r.json();
    state.busyReplace.delete(id);
    if (!d.ok) {{
      refreshSingleCardInPlace(id, false);
      toast("❌ " + (d.error || "Ошибка отката"));
      return;
    }}
    state.recentlyReplaced.delete(id);
    applyServerItemUpdate(id, d.item, d.plan_entry, false, true);
    if (state.category === "replaced" || state.category === "needs_caption") render();
    toast(`↩️ Оригинальное видео для ${{label}} восстановлено`);
  }} catch(err) {{
    state.busyReplace.delete(id);
    refreshSingleCardInPlace(id, false);
    toast("❌ Ошибка связи с сервером: " + err);
  }}
}}

function setCapStatus(id, text, cls="") {{
  const el = document.getElementById("cap_st_" + id);
  if (!el) return;
  el.textContent = text;
  el.className = "cap-save-status" + (cls ? " " + cls : "");
  clearTimeout(el._t);
  if (text && !cls) {{
    el._t = setTimeout(() => {{ if (el.textContent === text) el.textContent = ""; }}, 2200);
  }}
}}

function readCaptionFields(id) {{
  const ta = document.getElementById("cap_en_" + id);
  const tagsEl = document.getElementById("cap_tags_" + id);
  const captionEn = ta ? ta.value.trim() : (ITEM_BY_ID[id]?.caption_en || "");
  const hashtagsStr = tagsEl ? tagsEl.value.trim() : ((ITEM_BY_ID[id]?.hashtags || []).join(" "));
  return {{ captionEn, hashtagsStr }};
}}

function applyLocalCaptionState(id, captionEn, hashtagsStr) {{
  const item = ITEM_BY_ID[id];
  if (!item) return;
  const tags = hashtagsStr.split(/[\\s,]+/).filter(Boolean).map(t => t.startsWith("#") ? t : ("#" + t));
  item.caption_en = captionEn;
  item.caption_clean = captionEn;
  item.hashtags = tags;
  item.caption = (captionEn && tags.length) ? `${{captionEn}}\\n\\n${{tags.join(" ")}}` : (captionEn || tags.join(" "));
}}

function onCaptionFieldInput(id, taEl) {{
  if (taEl) autoResizeTextarea(taEl);
  const {{ captionEn, hashtagsStr }} = readCaptionFields(id);
  applyLocalCaptionState(id, captionEn, hashtagsStr);
  setCapStatus(id, "• сохранение...", "saving");
  clearTimeout(captionTimers[id]);
  captionTimers[id] = setTimeout(() => {{
    saveCaptionEdit(id, false, true);
  }}, 550);
}}

function flushCaptionSave(id) {{
  if (captionTimers[id]) {{
    clearTimeout(captionTimers[id]);
    delete captionTimers[id];
    saveCaptionEdit(id, false, true);
  }}
}}

function onCaptionKeydown(ev, id) {{
  if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter") {{
    ev.preventDefault();
    const cur = getEntry(id);
    clearTimeout(captionTimers[id]);
    delete captionTimers[id];
    saveCaptionEdit(id, cur.needs_caption, false);
  }}
}}

async function approveCaption(id) {{
  clearTimeout(captionTimers[id]);
  delete captionTimers[id];
  await saveCaptionEdit(id, true, false);
}}

async function saveCaptionEdit(id, markDone, silent=false) {{
  const {{ captionEn, hashtagsStr }} = readCaptionFields(id);
  applyLocalCaptionState(id, captionEn, hashtagsStr);

  if (!state.serverMode || !state.serverCapabilities.has("update_caption")) {{
    if (!silent) {{
      requireServerCapability("update_caption", "Сохранение текста в каталог");
    }} else {{
      setCapStatus(id, "локально (перезапусти сервер)", "err");
    }}
    return;
  }}

  setCapStatus(id, "• сохранение...", "saving");
  try {{
    const r = await fetch("/api/update-caption", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ id, caption_en: captionEn, hashtags: hashtagsStr, mark_done: !!markDone }}),
    }});
    const d = await r.json();
    if (!d.ok) {{
      setCapStatus(id, "ошибка", "err");
      if (!silent) toast("❌ " + (d.error || "Ошибка сохранения текста"));
      return;
    }}
    if (d.item) {{
      const idx = MEDIA_ITEMS.findIndex(x => x.id === id);
      if (idx >= 0) MEDIA_ITEMS[idx] = d.item;
      ITEM_BY_ID[id] = d.item;
    }}
    if (markDone) {{
      if (d.plan_entry && isEntryActive(d.plan_entry)) {{
        state.planItems[id] = d.plan_entry;
      }} else {{
        delete state.planItems[id];
      }}
      localStorage.setItem(STORAGE_PLAN, JSON.stringify({{ updated_at: new Date().toISOString(), items: state.planItems }}));
      if (state.category === "needs_caption") {{
        render();
      }} else {{
        refreshSingleCardInPlace(id, false);
        renderSummaryAndMonths();
      }}
      toast("✅ Текст сохранён · отметка ✍️ снята");
    }} else {{
      setCapStatus(id, "✓ сохранено");
      if (!silent) toast("💾 Текст сохранён");
    }}
  }} catch(err) {{
    setCapStatus(id, "ошибка сети", "err");
    if (!silent) toast("❌ Ошибка связи с сервером: " + err);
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

function setCategory(cat) {{
  state.category = cat;
  state.recentlyReplaced.clear();
  state.page = 1;
  render();
}}
function switchMonth(m) {{
  state.month = m;
  state.recentlyReplaced.clear();
  state.page = 1;
  localStorage.setItem(STORAGE_MONTH, m);
  window.scrollTo({{ top: 0, behavior: "smooth" }});
  render();
}}
function setViewMode(mode) {{
  state.viewMode = mode;
  localStorage.setItem(STORAGE_VIEW, mode);
  updateUiButtons();
  render();
}}
function toggleAutoplay() {{
  state.autoplayVisible = !state.autoplayVisible;
  localStorage.setItem(STORAGE_AUTOPLAY, state.autoplayVisible ? "1" : "0");
  updateUiButtons();
  setupVideoObserver();
}}
function updateUiButtons() {{
  document.getElementById("btnGrid").className = state.viewMode === "grid" ? "active" : "";
  document.getElementById("btnList").className = state.viewMode === "list" ? "active" : "";
  const apBtn = document.getElementById("btnAutoplay");
  apBtn.textContent = state.autoplayVisible ? "▶ Автоплей видимых: ВКЛ" : "⏸ Автоплей: при наведении";
  apBtn.className = "btn" + (state.autoplayVisible ? " active-toggle" : "");
}}
function onFilterChange() {{
  state.page = 1;
  render();
}}
function goPage(p) {{
  state.page = p;
  window.scrollTo({{ top: 0, behavior: "smooth" }});
  render();
}}

function renderSummaryAndMonths() {{
  const conflicts = getPinnedCollisions();
  const conflictIds = new Set(Object.values(conflicts).flat());

  let cShuffle = 0, cRework = 0, cPin = 0, cCaption = 0, cReplaced = 0, cBoth = 0;
  for (const it of MEDIA_ITEMS) {{
    const e = getEntry(it.id);
    if (e.rework) cRework++;
    if (e.pin_date) cPin++;
    if (e.needs_caption) cCaption++;
    if (e.replaced) cReplaced++;
    if (e.rework && e.pin_date) cBoth++;
    if (!e.rework && !e.pin_date && !e.needs_caption) cShuffle++;
  }}

  const sumHtml = `
    <button class="sum-pill ${{state.category==='all' ? 'active' : ''}}" onclick="setCategory('all')">
      Все <strong>${{MEDIA_ITEMS.length}}</strong>
    </button>
    <button class="sum-pill p-shuffle ${{state.category==='shuffle' ? 'active' : ''}}" onclick="setCategory('shuffle')">
      ✅ Готово к постингу <strong>${{cShuffle}}</strong>
    </button>
    <button class="sum-pill p-pin ${{state.category==='pin' ? 'active' : ''}}" onclick="setCategory('pin')">
      📌 Закреплены на дате <strong>${{cPin}}</strong>
    </button>
    <button class="sum-pill p-rework ${{state.category==='rework' ? 'active' : ''}}" onclick="setCategory('rework')">
      🛠 Переделать / заменить <strong>${{cRework}}</strong>
    </button>
    <button class="sum-pill p-caption ${{state.category==='needs_caption' ? 'active' : ''}}" onclick="setCategory('needs_caption')">
      ✍️ Переписать текст <strong>${{cCaption}}</strong>
    </button>
    ${{cReplaced > 0 ? `<button class="sum-pill p-replaced ${{state.category==='replaced' ? 'active' : ''}}" onclick="setCategory('replaced')">🆕 Заменённые <strong>${{cReplaced}}</strong></button>` : ''}}
    ${{cBoth > 0 ? `<button class="sum-pill p-both ${{state.category==='both' ? 'active' : ''}}" onclick="setCategory('both')">🛠+📌 Оба флага <strong>${{cBoth}}</strong></button>` : ''}}
    ${{conflictIds.size > 0 ? `<button class="sum-pill p-conflict ${{state.category==='conflict' ? 'active' : ''}}" onclick="setCategory('conflict')">⚠️ Конфликты дат <strong>${{Object.keys(conflicts).length}}</strong></button>` : ''}}
  `;
  document.getElementById("summaryBar").innerHTML = sumHtml;

  let mHtml = `<button class="m-pill ${{state.month==='all' ? 'active' : ''}}" onclick="switchMonth('all')">Все (${{MEDIA_ITEMS.length}})</button>`;
  for (const ym of ALL_MONTHS) {{
    const mList = MEDIA_ITEMS.filter(x => x.month === ym);
    let mR = 0, mC = 0, mP = 0;
    for (const x of mList) {{
      const e = getEntry(x.id);
      if (e.rework) mR++;
      if (e.needs_caption) mC++;
      if (e.pin_date) mP++;
    }}
    const badges = (mR || mC || mP)
      ? `<span class="m-badges">${{mR ? `<span class="mb-r">🛠${{mR}}</span>` : ''}}${{mC ? `<span class="mb-c">✍️${{mC}}</span>` : ''}}${{mP ? `<span class="mb-p">📌${{mP}}</span>` : ''}}</span>`
      : `<span class="m-badges" style="opacity:0.55">${{mList.length}}</span>`;
    mHtml += `<button class="m-pill ${{state.month===ym ? 'active' : ''}}" onclick="switchMonth('${{ym}}')"><span>${{formatMonthLabel(ym)}}</span>${{badges}}</button>`;
  }}
  document.getElementById("monthBar").innerHTML = mHtml;
}}

function buildPinDatePicker(item, entry) {{
  const [curM, curD] = (entry.pinned_mmdd || item.mmdd || "01-01").split("-");
  const maxD = DAYS_IN_MONTH[curM] || 31;
  const mOpts = Object.keys(MONTH_SHORT).sort().map(m =>
    `<option value="${{m}}" ${{m === curM ? 'selected' : ''}}>${{MONTH_SHORT[m]}}</option>`
  ).join("");
  let dOpts = "";
  for (let d = 1; d <= maxD; d++) {{
    const ds = String(d).padStart(2, "0");
    dOpts += `<option value="${{ds}}" ${{ds === curD ? 'selected' : ''}}>${{d}}</option>`;
  }}
  const isCustom = entry.pinned_mmdd && entry.pinned_mmdd !== item.mmdd;
  return `
    <div class="sub-panel pin-sub">
      <div class="pin-row">
        <span style="color:#fdba74;font-weight:600;">📌 Дата в календаре:</span>
        <select onchange="setPinnedPart('${{item.id}}', 'd', this.value)">${{dOpts}}</select>
        <select onchange="setPinnedPart('${{item.id}}', 'm', this.value)">${{mOpts}}</select>
        ${{isCustom ? `<button class="pin-reset" onclick="resetPinDate('${{item.id}}')">↩ ${{formatMmDd(item.mmdd)}}</button>` : ''}}
      </div>
    </div>`;
}}

function buildReworkPanel(item, entry) {{
  const chips = REWORK_CHIPS.map(c =>
    `<button class="chip ${{entry.rework_reason === c.key ? 'active' : ''}}" onclick="setReason('${{item.id}}', '${{c.key}}')">${{c.label}}</button>`
  ).join("");
  const isBusy = state.busyReplace.has(item.id);
  return `
    <div class="sub-panel rework-sub">
      <div class="chip-row">${{chips}}</div>
      <div class="replace-row">
        <button class="replace-btn" ${{isBusy ? 'disabled' : ''}} onclick="pickReplacement('${{item.id}}')">
          ${{isBusy ? '⏳ Заменяю видео...' : '🎬 Выбрать новое видео на замену'}}
        </button>
        <button class="btn sm" ${{isBusy ? 'disabled' : ''}} onclick="replaceByPrompt('${{item.id}}')" title="Вставить путь к файлу вручную">📋 Путь</button>
      </div>
    </div>`;
}}

function buildReplacedPanel(item, entry) {{
  const isBusy = state.busyReplace.has(item.id);
  const srcName = baseName(entry.replaced_from) || item.filename;
  const actTag = ACTION_LABELS[entry.replaced_action] || "";
  return `
    <div class="sub-panel replaced-sub">
      <div class="replaced-meta">
        <span class="replaced-src" title="${{esc(entry.replaced_from || item.rel_path)}}">🆕 ${{esc(srcName)}}</span>
        ${{actTag ? `<span style="font-size:10px;color:#67e8f9;opacity:0.9;">${{esc(actTag)}}</span>` : ''}}
      </div>
      <div class="replaced-actions">
        <button class="btn sm" ${{isBusy ? 'disabled' : ''}} onclick="pickReplacement('${{item.id}}')" style="border-color:rgba(6,182,212,0.55);color:#a5f3fc;">
          ${{isBusy ? '⏳ Заменяю...' : '🔄 Другое видео'}}
        </button>
        <button class="btn sm" ${{isBusy ? 'disabled' : ''}} onclick="replaceByPrompt('${{item.id}}')" title="Вставить путь вручную">📋 Путь</button>
        ${{entry.backup_path ? `<button class="btn sm revert" ${{isBusy ? 'disabled' : ''}} onclick="revertReplacement('${{item.id}}')" title="Вернуть оригинальный файл из бэкапа">↩️ Откатить</button>` : ''}}
      </div>
    </div>`;
}}

function buildCaptionBox(item, entry) {{
  const tagsLine = (item.hashtags && item.hashtags.length) ? item.hashtags.join(" ") : "";
  const defaultTags = tagsLine || "#artproject #animation #2danimation #framebyframe #loop";
  const textVal = item.caption_en || "";

  const headHtml = `
    <div class="caption-head">
      <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;">
        <button class="cap-flag-btn ${{entry.needs_caption ? 'on' : ''}}" onclick="toggleNeedsCaption('${{item.id}}')"
                title="${{entry.needs_caption ? 'Отметка: проверить/переписать текст' : 'Отметить: переписать текст под это видео'}}">
          ${{entry.needs_caption ? '✍️ Проверить текст ✓' : '✍️ Переписать'}}
        </button>
        ${{entry.needs_caption ? `<button class="cap-done-btn" onclick="approveCaption('${{item.id}}')" title="Сохранить текст и снять отметку ✍️ (Cmd+Enter)">✅ Готово</button>` : ''}}
      </div>
      <div style="display:flex;gap:5px;align-items:center;">
        <span class="cap-save-status" id="cap_st_${{item.id}}"></span>
        <button class="btn sm" onclick="copyText(ITEM_BY_ID['${{item.id}}'].caption || ITEM_BY_ID['${{item.id}}'].caption_en || '')" title="Скопировать текст + теги">📋</button>
      </div>
    </div>`;

  return `
    <div class="caption-box ${{entry.needs_caption ? 'needs-caption' : ''}}">
      ${{headHtml}}
      <textarea class="caption-en-edit" id="cap_en_${{item.id}}" rows="2"
                placeholder="Английский текст поста (автосохранение)..."
                oninput="onCaptionFieldInput('${{item.id}}', this)"
                onblur="flushCaptionSave('${{item.id}}')"
                onkeydown="onCaptionKeydown(event, '${{item.id}}')">${{esc(textVal)}}</textarea>
      <input type="text" class="caption-tags-edit" id="cap_tags_${{item.id}}"
             placeholder="#artproject #animation #2danimation #framebyframe #loop"
             value="${{esc(defaultTags)}}"
             oninput="onCaptionFieldInput('${{item.id}}')"
             onblur="flushCaptionSave('${{item.id}}')"
             onkeydown="onCaptionKeydown(event, '${{item.id}}')">
    </div>`;
}}

function renderCardHtml(item, conflicts) {{
  const e = getEntry(item.id);
  const cls = [
    "card",
    e.replaced ? "is-replaced" : "",
    e.needs_caption ? "is-needs-caption" : "",
    e.rework ? "is-rework" : "",
    e.pin_date ? "is-pin" : "",
  ].filter(Boolean).join(" ");

  const hasConflict = e.pin_date && conflicts[e.pinned_mmdd] && conflicts[e.pinned_mmdd].length > 1;
  const otherConflictIds = hasConflict ? conflicts[e.pinned_mmdd].filter(x => x !== item.id).join(", ") : "";

  let statusPills = "";
  const isReady = !e.rework && !e.pin_date && !e.needs_caption;
  if (isReady) {{
    statusPills += `<span class="pill shuffle">✅ Готово</span>`;
  }}
  if (e.replaced) statusPills += `<span class="pill replaced">🆕 Заменено</span>`;
  if (e.needs_caption) statusPills += `<span class="pill needs-caption">✍️ Новый текст</span>`;
  if (e.rework) statusPills += `<span class="pill rework">🛠 Переделать</span>`;
  if (e.pin_date) statusPills += `<span class="pill pin">📌 ${{formatMmDd(e.pinned_mmdd)}}</span>`;
  if (hasConflict) {{
    statusPills += `<span class="pill conflict" title="Конфликт с ${{esc(otherConflictIds)}}">⚠️ Конфликт ${{formatMmDd(e.pinned_mmdd)}}</span>`;
  }}

  const durStr = item.duration != null ? `${{item.duration}}s` : "—";
  const soundPill = item.has_real_audio ? `<span class="pill audio">🔊</span>` : "";

  const headerHtml = `
    <div class="card-top">
      <div class="card-title">
        <span>DAY ${{String(item.day_number).padStart(3, '0')}}</span>
        <span class="date-txt">${{formatFullDate(item.date)}}</span>
        ${{statusPills}}
      </div>
      <div class="meta-right">
        ${{soundPill}}
        <span>${{durStr}}</span>
        <button class="btn sm" onclick="revealInFinder('${{escJs(item.abs_path)}}')" title="Показать в Finder">📂</button>
      </div>
    </div>`;

  const videoHtml = `
    <div class="media-wrap">
      <video src="${{mediaUrl(item)}}" controls loop muted playsinline preload="metadata"></video>
    </div>`;

  const captionHtml = buildCaptionBox(item, e);

  const bodyHtml = `
    <div class="card-body">
      <div class="toggle-row">
        <button class="flag-btn ${{e.rework ? 'on-rework' : ''}}" onclick="toggleRework('${{item.id}}')">
          ${{e.rework ? '🛠 Переделать ✓' : '🛠 Переделать'}}
        </button>
        <button class="flag-btn ${{e.pin_date ? 'on-pin' : ''}}" onclick="togglePin('${{item.id}}')">
          ${{e.pin_date ? `📌 ${{formatMmDd(e.pinned_mmdd)}} ✓` : `📌 На дате (${{formatMmDd(item.mmdd)}})`}}
        </button>
      </div>
      ${{e.rework ? buildReworkPanel(item, e) : ''}}
      ${{e.replaced ? buildReplacedPanel(item, e) : ''}}
      ${{e.pin_date ? buildPinDatePicker(item, e) : ''}}
      <input class="note-input" type="text" placeholder="Заметка (что заменить / к какому празднику)..."
             value="${{esc(e.note)}}" oninput="onNoteInput('${{item.id}}', this.value)">
      ${{captionHtml}}
      <div class="filename-line">${{esc(item.filename)}}${{item.orig_day_id ? ` · архив: ${{esc(item.orig_day_id)}} (${{formatFullDate(item.orig_date)}})` : ''}}</div>
    </div>`;

  if (state.viewMode === "list") {{
    return `<div class="${{cls}}" id="card_${{item.id}}">${{videoHtml}}<div class="card-main">${{headerHtml}}${{bodyHtml}}</div></div>`;
  }}
  return `<div class="${{cls}}" id="card_${{item.id}}">${{headerHtml}}${{videoHtml}}${{bodyHtml}}</div>`;
}}

function attachVideoBehavior(v) {{
  v.addEventListener("mouseenter", () => {{
    if (!state.autoplayVisible) v.play().catch(() => {{}});
  }});
  v.addEventListener("mouseleave", () => {{
    if (!state.autoplayVisible) v.pause();
  }});
  if (videoObserver && state.autoplayVisible) {{
    videoObserver.observe(v);
  }}
}}

function setupVideoObserver() {{
  if (videoObserver) {{
    videoObserver.disconnect();
    videoObserver = null;
  }}
  const vids = document.querySelectorAll("#app video");
  if (!state.autoplayVisible) {{
    vids.forEach(v => v.pause());
    return;
  }}
  videoObserver = new IntersectionObserver((entries) => {{
    for (const ent of entries) {{
      const v = ent.target;
      if (ent.isIntersecting) {{
        v.play().catch(() => {{}});
      }} else {{
        v.pause();
      }}
    }}
  }}, {{ threshold: 0.25 }});
  vids.forEach(v => videoObserver.observe(v));
}}

function render() {{
  renderSummaryAndMonths();
  const conflicts = getPinnedCollisions();
  const conflictIds = new Set(Object.values(conflicts).flat());
  const q = document.getElementById("search").value.trim().toLowerCase();
  const rf = document.getElementById("reasonFilter").value;
  const sortMode = document.getElementById("sortOrder").value;

  let list = MEDIA_ITEMS.filter(it => {{
    if (state.month !== "all" && it.month !== state.month) return false;
    const e = getEntry(it.id);

    if (state.category === "shuffle" && (e.rework || e.pin_date || e.needs_caption)) return false;
    if (state.category === "rework" && !e.rework && !state.recentlyReplaced.has(it.id)) return false;
    if (state.category === "pin" && !e.pin_date) return false;
    if (state.category === "needs_caption" && !e.needs_caption) return false;
    if (state.category === "replaced" && !e.replaced) return false;
    if (state.category === "both" && !(e.rework && e.pin_date)) return false;
    if (state.category === "conflict" && !conflictIds.has(it.id)) return false;

    if (rf === "needs_caption" && !e.needs_caption) return false;
    else if (rf === "replaced" && !e.replaced) return false;
    else if (rf === "no_caption_en" && (it.caption_en || "").trim()) return false;
    else if (rf === "has_note" && !e.note.trim()) return false;
    else if (rf === "audio" && !it.has_real_audio) return false;
    else if (["sensitive", "medical", "polish", "replace"].includes(rf) && e.rework_reason !== rf) return false;

    if (q) {{
      const hay = `${{it.id}} day ${{it.day_number}} ${{it.date}} ${{it.mmdd}} ${{it.filename}} ${{it.orig_day_id}} ${{it.orig_date}} ${{it.caption}} ${{e.note}} ${{e.rework_reason}} ${{e.pinned_mmdd}} ${{e.replaced_from}}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});

  if (sortMode === "calendar") {{
    list = [...list].sort((a, b) => {{
      const ea = getEntry(a.id), eb = getEntry(b.id);
      const ka = ea.pin_date ? ea.pinned_mmdd : a.mmdd;
      const kb = eb.pin_date ? eb.pinned_mmdd : b.mmdd;
      return ka.localeCompare(kb) || (a.day_number - b.day_number);
    }});
  }} else if (sortMode === "marked_first") {{
    list = [...list].sort((a, b) => {{
      const ea = getEntry(a.id), eb = getEntry(b.id);
      const sa = (ea.needs_caption ? 8 : 0) + (ea.rework ? 4 : 0) + (ea.replaced ? 2 : 0) + (ea.pin_date ? 1 : 0);
      const sb = (eb.needs_caption ? 8 : 0) + (eb.rework ? 4 : 0) + (eb.replaced ? 2 : 0) + (eb.pin_date ? 1 : 0);
      return (sb - sa) || (a.day_number - b.day_number);
    }});
  }} else if (sortMode === "replaced_newest") {{
    list = [...list].sort((a, b) => {{
      const ea = getEntry(a.id), eb = getEntry(b.id);
      const ta = ea.replaced_at || "";
      const tb = eb.replaced_at || "";
      return tb.localeCompare(ta) || (a.day_number - b.day_number);
    }});
  }}

  document.getElementById("shownCount").textContent = `Показано: ${{list.length}} из ${{MEDIA_ITEMS.length}}`;

  const totalPages = Math.max(1, Math.ceil(list.length / state.perPage));
  if (state.page > totalPages) state.page = totalPages;
  const start = (state.page - 1) * state.perPage;
  const slice = list.slice(start, start + state.perPage);

  const app = document.getElementById("app");
  if (!slice.length) {{
    app.innerHTML = `<p style="color:var(--muted);text-align:center;margin-top:40px;">По выбранным фильтрам ничего не найдено.</p>`;
  }} else {{
    const wrapCls = state.viewMode === "list" ? "list-view" : "grid";
    app.innerHTML = `<div class="${{wrapCls}}">${{slice.map(it => renderCardHtml(it, conflicts)).join("")}}</div>`;
    app.querySelectorAll("textarea.caption-en-edit").forEach(autoResizeTextarea);
    app.querySelectorAll("video").forEach(attachVideoBehavior);
    setupVideoObserver();
  }}

  const pager = document.getElementById("pager");
  let pHtml = "";
  if (totalPages > 1) {{
    pHtml += `
      <button class="btn" ${{state.page <= 1 ? 'disabled' : ''}} onclick="goPage(${{state.page - 1}})">← Страница</button>
      <span style="font-size:13px;color:var(--muted);">Стр. ${{state.page}} / ${{totalPages}} (${{list.length}} шт.)</span>
      <button class="btn" ${{state.page >= totalPages ? 'disabled' : ''}} onclick="goPage(${{state.page + 1}})">Страница →</button>
    `;
  }}
  if (state.month !== "all") {{
    const idx = ALL_MONTHS.indexOf(state.month);
    const prevM = idx > 0 ? ALL_MONTHS[idx - 1] : null;
    const nextM = idx >= 0 && idx < ALL_MONTHS.length - 1 ? ALL_MONTHS[idx + 1] : null;
    pHtml += `
      <div style="display:flex;gap:8px;align-items:center;">
        ${{prevM ? `<button class="btn" onclick="switchMonth('${{prevM}}')">← ${{formatMonthLabel(prevM)}}</button>` : ''}}
        <span style="font-size:12.5px;color:var(--muted);"><strong>${{formatMonthLabel(state.month)}}</strong></span>
        ${{nextM ? `<button class="btn" onclick="switchMonth('${{nextM}}')">${{formatMonthLabel(nextM)}} →</button>` : ''}}
      </div>`;
  }}
  pager.innerHTML = pHtml;
}}

function downloadFile(content, filename, mime) {{
  const blob = new Blob([content], {{ type: mime }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
}}

function exportJson() {{
  const payload = {{
    updated_at: new Date().toISOString(),
    start_date: "2027-01-01",
    items: state.planItems,
  }};
  downloadFile(JSON.stringify(payload, null, 2), "release_plan.json", "application/json");
  toast("💾 Скачан release_plan.json");
}}

function exportCsv() {{
  const cols = [
    "id", "day_number", "release_date", "filename", "pool_status",
    "rework", "rework_reason", "replaced", "replaced_from", "needs_caption",
    "pin_date", "pinned_mmdd", "note", "caption_en", "caption_full", "orig_day_id", "orig_date"
  ];
  const escCsv = v => `"${{String(v ?? "").replace(/"/g, '""')}}"`;
  const lines = [cols.join(",")];
  for (const it of MEDIA_ITEMS) {{
    const e = getEntry(it.id);
    const pool = e.rework && e.pin_date
      ? "rework+pinned"
      : (e.rework ? "rework" : (e.needs_caption ? "needs_caption" : (e.pin_date ? "pinned" : "ready")));
    lines.push([
      it.id, it.day_number, it.date, it.filename, pool,
      e.rework ? "yes" : "", e.rework_reason,
      e.replaced ? "yes" : "", e.replaced_from,
      e.needs_caption ? "yes" : "",
      e.pin_date ? "yes" : "", e.pin_date ? e.pinned_mmdd : "",
      e.note, it.caption_en || "", it.caption || "", it.orig_day_id || "", it.orig_date || ""
    ].map(escCsv).join(","));
  }}
  downloadFile("\\uFEFF" + lines.join("\\n"), "release_plan_2027.csv", "text/csv;charset=utf-8");
  toast("📊 Скачан release_plan_2027.csv");
}}

function triggerImport() {{ document.getElementById("fileImport").click(); }}
function handleImport(ev) {{
  const file = ev.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async () => {{
    try {{
      const parsed = JSON.parse(reader.result);
      const items = parsed.items || parsed;
      if (typeof items !== "object") throw new Error("Неверный формат JSON");
      state.planItems = items;
      localStorage.setItem(STORAGE_PLAN, JSON.stringify({{ items }}));
      if (state.serverMode) {{
        await fetch("/api/plan", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ replace: true, items }}),
        }});
      }}
      toast("✅ Импортирован release_plan.json!");
      render();
    }} catch(err) {{
      alert("Ошибка импорта JSON: " + err);
    }}
  }};
  reader.readAsText(file);
  ev.target.value = "";
}}

initServer();
</script>
</body>
</html>
"""


def main():
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    items = collect_media_1080_items()
    initial_plan = load_json_safe(RELEASE_PLAN_PATH, {"start_date": "2027-01-01", "items": {}})
    html = generate_plan_html(items, initial_plan)
    out_path = REVIEW_DIR / "plan.html"
    out_path.write_text(html, encoding="utf-8")
    print(f"Generated {out_path.relative_to(WORKSPACE)} ({len(items)} videos from media_1080/)")


if __name__ == "__main__":
    main()
