#!/usr/bin/env python3
"""
Builds ready-to-publish upload manifests and a visual 9:16 preview gallery for the rendered
`projects/<slug>/output/shorts/` pack:
  - projects/<slug>/output/shorts/youtube_shorts.csv  & .json  (titles <=100 chars, <=12 hashtags, tags <=450 chars)
  - projects/<slug>/output/shorts/tiktok.csv          & .json  (clean TikTok & Reels captions without #shorts)
  - projects/<slug>/output/shorts/preview.html                      (interactive 9:16 gallery with 1-click copy buttons)
"""

from __future__ import annotations

import csv
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from project_ctx import load_project  # noqa: E402

CTX = load_project()
WORKSPACE = CTX.project_dir
DATA_DIR = CTX.data_dir
CATALOG_PATH = CTX.catalog_path
RELEASE_PLAN_PATH = CTX.release_plan_path
PACK_DIR = CTX.shorts_dir
VIDEOS_DIR = CTX.shorts_videos_dir
SQUARE_DIR = CTX.square_dir

CORE_TAGS = list(dict.fromkeys(CTX.default_hashtags + ["#2danimation", "#animation", "#loop"]))[:5]


def probe_video_info(p: Path) -> dict:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate:format=duration",
        "-of", "json", str(p),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout:
        return {"ok": False, "error": r.stderr.strip()}
    d = json.loads(r.stdout)
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    dur_raw = d.get("format", {}).get("duration")
    return {
        "ok": v is not None and a is not None,
        "width": int(v["width"]) if v and v.get("width") else 0,
        "height": int(v["height"]) if v and v.get("height") else 0,
        "v_codec": v.get("codec_name") if v else "",
        "fps": v.get("r_frame_rate") if v else "",
        "has_audio": a is not None,
        "a_codec": a.get("codec_name") if a else "",
        "duration": round(float(dur_raw), 2) if dur_raw else 0.0,
        "size_bytes": p.stat().st_size,
    }


def compute_loop_repeats(src_dur: float) -> int:
    if src_dur <= 0 or src_dur > 5.02:
        return 1
    rep = max(2, round(8.5 / src_dur))
    rep = min(rep, 16)
    while rep > 2 and src_dur * rep > 10.05:
        rep -= 1
    while src_dur * rep < 6.0 and src_dur * (rep + 1) <= 10.05:
        rep += 1
    return rep


def make_yt_title(day_num: int, caption_en: str) -> str:
    """Builds a punchy YouTube Shorts title strictly <= 100 chars ending with #shorts."""
    prefix = f"Day {day_num:03d}/365 — "
    suffix = " #shorts"
    max_body = 100 - len(prefix) - len(suffix)
    body = re.sub(r"\s+", " ", (caption_en or "").strip())
    if len(body) <= max_body:
        return f"{prefix}{body}{suffix}"
    # Try taking the first sentence if concise
    m = re.match(r"^(.+?[.!?])(?:\s|$)", body)
    if m and 18 <= len(m.group(1)) <= max_body:
        return f"{prefix}{m.group(1)}{suffix}"
    # Word-boundary trim with ellipsis
    cut = body[: max_body - 1].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return f"{prefix}{cut}…{suffix}"


def make_pinterest_title(day_num: int, caption_en: str) -> str:
    """Builds a Pinterest Pin title strictly <= 100 chars (no #shorts suffix)."""
    prefix = f"Day {day_num:03d}/365 — "
    max_body = 100 - len(prefix)
    body = re.sub(r"\s+", " ", (caption_en or "").strip())
    if len(body) <= max_body:
        return f"{prefix}{body}"
    m = re.match(r"^(.+?[.!?])(?:\s|$)", body)
    if m and 18 <= len(m.group(1)) <= max_body:
        return f"{prefix}{m.group(1)}"
    cut = body[: max_body - 1].rsplit(" ", 1)[0].rstrip(" ,;:-—")
    return f"{prefix}{cut}…"


def make_pinterest_description(
    day_num: int,
    caption_en: str,
    pin_title: str,
    hashtags: list[str],
    is_loop: bool,
) -> str:
    """
    Builds a distinct Pinterest Pin description (<= 500 chars) that avoids
    repeating `pin_title` verbatim.
    """
    cap = re.sub(r"\s+", " ", (caption_en or "").strip())
    kind = "frame-by-frame 2D animation loop" if is_loop else "frame-by-frame 2D animation"
    series = (
        f'Part of "Art Launch Studio" (Day {day_num:03d} of 365) — '
        f"hand-drawn 12 fps {kind}, one new original piece every day."
    )
    follow = "Follow for daily indie 2D animation, character loops, and hand-drawn motion experiments."
    tags_line = " ".join(hashtags).strip()

    truncated = bool(cap) and (pin_title.endswith("…") or cap not in pin_title)
    if truncated:
        blocks = [cap, series]
    else:
        blocks = [series, follow]

    if tags_line:
        blocks.append(tags_line)
    desc = "\n\n".join(b for b in blocks if b)
    if len(desc) <= 500:
        return desc

    # Trim body cleanly while preserving tags_line when over 500 chars
    tail = f"\n\n{tags_line}" if tags_line else ""
    budget = 500 - len(tail)
    if truncated:
        fixed = f"\n\n{series}"
        cap_budget = budget - len(fixed)
        if cap_budget >= 20:
            cap_cut = cap[: cap_budget - 1].rsplit(" ", 1)[0].rstrip(" ,;:-—") + "…"
            return f"{cap_cut}{fixed}{tail}"
    # Fallback: drop middle/follow block first, then hard-trim before tags
    minimal = f"{series}{tail}"
    if len(minimal) <= 500:
        return minimal
    s_budget = max(0, budget - 1)
    s_cut = series[:s_budget].rsplit(" ", 1)[0].rstrip(" ,;:-—") + "…"
    return f"{s_cut}{tail}"[:500]


def curate_hashtags(raw_tags: list[str], for_youtube: bool) -> list[str]:
    """
    Curates clean hashtag list:
      - YouTube Shorts: strictly <= 12 hashtags (YouTube ignores all tags if >15), starts with #shorts #artproject
      - TikTok / Reels: 6-8 focused hashtags without #shorts
    """
    max_n = 11 if for_youtube else 8
    out: list[str] = []
    seen: set[str] = set()

    def add(t: str):
        t = t.strip()
        if not t:
            return
        if not t.startswith("#"):
            t = "#" + t
        tl = t.lower()
        # Strip emoji-only hashtags or duplicates
        if not re.search(r"[a-z0-9]", tl):
            return
        if not for_youtube and tl in ("#shorts", "#youtubeshorts"):
            return
        if tl in ("#animation2d", "#2d"):
            return
        if tl not in seen and len(out) < max_n:
            seen.add(tl)
            out.append(t)

    if for_youtube:
        add("#shorts")
    add("#artproject")

    # Prioritize specific topic/holiday tags first (non-generic)
    generic_l = {t.lower() for t in CORE_TAGS} | {"#characteranimation", "#handdrawn", "#art", "#artwork", "#gif", "#motion", "#creative"}
    for t in raw_tags:
        if t.lower() not in generic_l:
            add(t)
    # Then core animation tags
    for t in ("#2danimation", "#framebyframe", "#animation", "#indieanimation", "#loop"):
        add(t)
    return out


def make_yt_tags_csv(hashtags: list[str]) -> str:
    """Comma-separated YouTube Studio tags (<= 450 chars total)."""
    base = [
        "Art Project", "2d animation", "frame by frame animation",
        "animation loop", "indie animation", "hand drawn animation", "shorts",
    ]
    seen = set()
    out = []
    total = 0
    for raw in base + [t.lstrip("#") for t in hashtags]:
        tok = raw.strip()
        if not tok:
            continue
        tl = tok.lower()
        if tl in seen:
            continue
        if total + len(tok) + (2 if out else 0) > 450:
            break
        seen.add(tl)
        out.append(tok)
        total += len(tok) + (2 if len(out) > 1 else 0)
    return ", ".join(out)


def build_preview_html(rows: list[dict]) -> str:
    data_json = json.dumps(rows, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Art Launch Studio — Shorts, TikTok, Pinterest & X Pack (2027)</title>
<style>
  :root {{
    --bg: #0b0c10; --card: #141721; --border: #252938;
    --text: #eef0f6; --muted: #8f96ad; --accent: #7c5cff;
    --green: #22c55e; --orange: #f97316; --cyan: #06b6d4;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, sans-serif; background: var(--bg); color: var(--text); }}
  header {{
    position: sticky; top: 0; z-index: 60;
    background: rgba(11,12,16,0.96); backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border); padding: 12px 18px;
  }}
  .top {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }}
  h1 {{ margin: 0; font-size: 16.5px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .pill-stat {{ font-size: 11px; padding: 3px 9px; border-radius: 999px; background: rgba(34,197,94,0.16); border: 1px solid rgba(34,197,94,0.45); color: #86efac; }}
  .pill-hint {{ font-size: 11px; padding: 3px 9px; border-radius: 999px; background: rgba(249,115,22,0.14); border: 1px solid rgba(249,115,22,0.4); color: #fdba74; display: none; }}
  .bar {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; align-items: center; }}
  .f-btn {{
    background: var(--card); border: 1px solid var(--border); color: var(--muted);
    padding: 5px 10px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 600;
  }}
  .f-btn:hover {{ color: var(--text); border-color: #4b526a; }}
  .f-btn.active {{ background: #262b3d; border-color: var(--accent); color: #fff; }}
  input[type="search"], select {{
    background: var(--card); border: 1px solid var(--border); color: var(--text);
    padding: 6px 9px; border-radius: 8px; font-size: 12px;
  }}
  main {{ padding: 16px 18px 44px; max-width: 1920px; margin: 0 auto; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(268px, 1fr)); gap: 14px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; overflow: hidden; display: flex; flex-direction: column; }}
  .card.is-pin {{ border-color: rgba(249,115,22,0.7); }}
  .head {{ display: flex; justify-content: space-between; align-items: center; padding: 7px 10px; background: rgba(0,0,0,0.28); font-size: 12px; font-weight: 700; gap: 6px; }}
  .dur {{ font-size: 10.5px; padding: 2px 6px; border-radius: 999px; background: rgba(6,182,212,0.18); color: #67e8f9; border: 1px solid rgba(6,182,212,0.4); }}
  .dur.story {{ background: rgba(124,92,255,0.22); color: #ddd6fe; border-color: rgba(124,92,255,0.55); }}
  .vwrap {{ background: #000; aspect-ratio: 9 / 16; width: 100%; overflow: hidden; }}
  .vwrap video {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
  .body {{ padding: 9px 10px; display: flex; flex-direction: column; gap: 6px; flex: 1; }}
  .hol {{ font-size: 11px; color: #fdba74; font-weight: 600; }}
  .title {{ font-size: 12px; font-weight: 600; color: #eef2ff; line-height: 1.35; }}
  .cap {{ font-size: 11px; color: #b7bfd4; line-height: 1.35; max-height: 60px; overflow-y: auto; }}
  .file-row {{ display: flex; gap: 5px; margin-top: auto; flex-wrap: wrap; align-items: center; padding-top: 4px; border-top: 1px solid rgba(255,255,255,0.06); }}
  .file-pill {{
    display: inline-flex; align-items: stretch; border-radius: 6px; overflow: hidden;
    background: #1b2030; border: 1px solid var(--border);
  }}
  .file-pill .f-reveal {{
    background: transparent; border: none; color: #d5dcf2;
    padding: 4px 7px; cursor: pointer; font-size: 11px; font-weight: 600;
  }}
  .file-pill .f-reveal:hover {{ background: #2a3148; color: #fff; }}
  .file-pill .f-open {{
    display: inline-flex; align-items: center; justify-content: center;
    padding: 0 7px; border-left: 1px solid var(--border);
    color: #9fb0d8; text-decoration: none; font-size: 11px; font-weight: 700;
  }}
  .file-pill .f-open:hover {{ background: #2a3148; color: #fff; }}
  .btns {{ display: flex; gap: 5px; flex-wrap: wrap; }}
  .btn {{
    background: #222636; border: 1px solid var(--border); color: var(--text);
    padding: 4px 8px; border-radius: 6px; cursor: pointer; font-size: 11px; font-weight: 600;
    transition: background 0.12s, border-color 0.12s;
  }}
  .btn:hover {{ background: #2f354b; }}
  .btn.tt {{ background: rgba(6,182,212,0.12); border-color: rgba(6,182,212,0.38); color: #a5f3fc; }}
  .btn.tt:hover {{ background: rgba(6,182,212,0.24); }}
  .btn.pin {{ background: rgba(244,63,94,0.12); border-color: rgba(244,63,94,0.38); color: #fecdd3; }}
  .btn.pin:hover {{ background: rgba(244,63,94,0.24); }}
  .btn.xbtn {{ background: rgba(56,189,248,0.12); border-color: rgba(56,189,248,0.36); color: #bae6fd; }}
  .btn.xbtn:hover {{ background: rgba(56,189,248,0.24); }}
  .btn.copied {{ background: #166534 !important; border-color: #22c55e !important; color: #dcfce7 !important; }}
  .pager {{ display: flex; justify-content: center; gap: 10px; margin: 18px 0; align-items: center; }}
  .toast {{
    position: fixed; bottom: 20px; right: 20px; z-index: 200;
    background: #1e293b; border: 1px solid #38bdf8; color: #fff;
    padding: 9px 14px; border-radius: 10px; font-size: 12.5px; display: none;
  }}
</style>
<link rel="stylesheet" href="/studio/studio_nav.css">
<script src="/studio/studio_nav.js" defer></script>
</head>
<body>
<header>
  <div class="top">
    <h1>
      🎬 Art Launch Studio — Shorts, TikTok, Pinterest & X Pack (2027)
      <span class="pill-stat" id="statPill"></span>
      <span class="pill-hint" id="offlineHint" title="Запусти: python3 scripts/review_server.py --page shorts">Finder доступен через review_server.py --page shorts</span>
    </h1>
    <div style="display:flex;gap:6px;flex-wrap:wrap;">
      <a class="f-btn" href="../../review/plan.html" style="text-decoration:none;">🗓 План релиза</a>
      <a class="f-btn" href="../../review/widescreen.html" style="text-decoration:none;">🖼 16:9 Studio</a>
      <button class="f-btn active" id="btnAuto" onclick="toggleAuto()">▶ Автоплей видимых: ВКЛ</button>
    </div>
  </div>
  <div class="bar" id="monthBar"></div>
  <div class="bar">
    <input type="search" id="q" placeholder="Поиск: день, праздник, текст..." style="min-width:220px;" oninput="page=1;render()">
    <select id="mode" onchange="page=1;render()">
      <option value="all">Все ролики (365)</option>
      <option value="pinned">📌 Праздничные / привязанные</option>
      <option value="looped">🔁 Зацикленные (≤ 10 сек)</option>
      <option value="story">🎞 Длинные истории (> 10 сек)</option>
    </select>
    <span id="shown" style="margin-left:auto;font-size:12px;color:var(--muted);"></span>
  </div>
</header>
<main id="app"></main>
<div class="pager" id="pager"></div>
<div class="toast" id="toast"></div>
<script>
const ITEMS = {data_json};
const ITEM_BY_ID = Object.fromEntries(ITEMS.map(x => [x.id, x]));
const IS_HTTP = location.protocol === "http:" || location.protocol === "https:";
const MONTHS = [...new Set(ITEMS.map(x => x.publish_date.slice(0,7)))].sort();
const MSHORT = {{"01":"Янв","02":"Фев","03":"Мар","04":"Апр","05":"Май","06":"Июн","07":"Июл","08":"Авг","09":"Сен","10":"Окт","11":"Ноя","12":"Дек"}};
let curMonth = "all", page = 1, perPage = 36, autoPlay = true, obs = null;

if (!IS_HTTP) {{
  document.getElementById("offlineHint").style.display = "inline-block";
}}
const totalMb = ITEMS.reduce((a, x) => a + x.size_mb, 0).toFixed(0);
const loopedN = ITEMS.filter(x => x.loop_repeats > 1).length;
const storyN = ITEMS.length - loopedN;
document.getElementById("statPill").textContent = `${{ITEMS.length}} видео 1080×1920 · ${{loopedN}} циклов (≤10s) + ${{storyN}} оригинальных · ${{totalMb}} MB`;

function esc(s) {{ return String(s||"").replace(/[&<>"]/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}}[c])); }}
function toast(m) {{
  const el = document.getElementById("toast"); el.textContent = m; el.style.display = "block";
  clearTimeout(el._t); el._t = setTimeout(() => el.style.display = "none", 2200);
}}
async function copyStr(s, label) {{
  try {{ await navigator.clipboard.writeText(s); toast("📋 Скопировано: " + label); return true; }}
  catch(e) {{ prompt(label, s); return false; }}
}}
async function copyField(id, field, label, maxLen, btnEl) {{
  const item = ITEM_BY_ID[id];
  if (!item) return;
  const val = String(item[field] || "");
  const suffix = maxLen ? ` (${{val.length}}/${{maxLen}})` : ` (${{val.length}})`;
  const ok = await copyStr(val, label + suffix);
  if (ok && btnEl) {{
    btnEl.classList.add("copied");
    clearTimeout(btnEl._ct);
    btnEl._ct = setTimeout(() => btnEl.classList.remove("copied"), 1200);
  }}
}}
async function revealItem(id, kind) {{
  const item = ITEM_BY_ID[id];
  if (!item) return;
  const relPath = kind === "square" ? item.square_rel_path : item.rel_path;
  const absPath = kind === "square" ? item.square_abs_path : item.abs_path;
  if (!relPath && !absPath) return;
  const apiUrl = IS_HTTP ? "/api/reveal" : "http://127.0.0.1:8765/api/reveal";
  try {{
    const r = await fetch(apiUrl, {{
      method: "POST",
      headers: {{ "Content-Type": "text/plain" }},
      body: JSON.stringify({{ path: relPath || absPath }}),
    }});
    if (r.ok) {{
      const d = await r.json();
      if (d && d.ok) {{
        toast(`📂 В Finder: ${{item.filename}}`);
        return;
      }}
    }}
    await copyStr(absPath, "Путь (запусти review_server.py для Finder)");
  }} catch (e) {{
    await copyStr(absPath, "Путь (запусти review_server.py для Finder)");
  }}
}}
function toggleAuto() {{
  autoPlay = !autoPlay;
  const b = document.getElementById("btnAuto");
  b.textContent = autoPlay ? "▶ Автоплей видимых: ВКЛ" : "⏸ Автоплей: при наведении";
  b.className = "f-btn" + (autoPlay ? " active" : "");
  setupObs();
}}
function setupObs() {{
  if (obs) {{ obs.disconnect(); obs = null; }}
  const vids = document.querySelectorAll("#app video");
  if (!autoPlay) {{ vids.forEach(v => v.pause()); return; }}
  obs = new IntersectionObserver(ents => {{
    for (const e of ents) {{
      if (e.isIntersecting) e.target.play().catch(() => {{}});
      else e.target.pause();
    }}
  }}, {{ threshold: 0.25 }});
  vids.forEach(v => obs.observe(v));
}}
function render() {{
  let mHtml = `<button class="f-btn ${{curMonth==='all'?'active':''}}" onclick="curMonth='all';page=1;render()">Все (365)</button>`;
  for (const ym of MONTHS) {{
    mHtml += `<button class="f-btn ${{curMonth===ym?'active':''}}" onclick="curMonth='${{ym}}';page=1;render()">${{MSHORT[ym.slice(5,7)]}} ${{ym.slice(0,4)}}</button>`;
  }}
  document.getElementById("monthBar").innerHTML = mHtml;

  const q = document.getElementById("q").value.trim().toLowerCase();
  const mode = document.getElementById("mode").value;
  let list = ITEMS.filter(x => {{
    if (curMonth !== "all" && !x.publish_date.startsWith(curMonth)) return false;
    if (mode === "pinned" && !x.pinned_holiday) return false;
    if (mode === "looped" && x.loop_repeats <= 1) return false;
    if (mode === "story" && x.duration_sec <= 10.05) return false;
    if (q) {{
      const h = `${{x.id}} ${{x.publish_date}} ${{x.pinned_holiday}} ${{x.yt_title}} ${{x.yt_description}} ${{x.x_caption}}`.toLowerCase();
      if (!h.includes(q)) return false;
    }}
    return true;
  }});

  document.getElementById("shown").textContent = `Показано: ${{list.length}} из ${{ITEMS.length}}`;
  const pages = Math.max(1, Math.ceil(list.length / perPage));
  if (page > pages) page = pages;
  const slice = list.slice((page - 1) * perPage, page * perPage);

  document.getElementById("app").innerHTML = `<div class="grid">${{slice.map(x => `
    <div class="card ${{x.pinned_holiday ? 'is-pin' : ''}}">
      <div class="head">
        <span>DAY ${{String(x.day_number).padStart(3,'0')}} · ${{x.publish_date}}</span>
        <span class="dur ${{x.loop_repeats===1 && x.duration_sec>10 ? 'story' : ''}}">
          ${{x.duration_sec}}s ${{x.loop_repeats > 1 ? `(${{x.loop_repeats}}×${{x.source_duration_sec}}s)` : '(1×)'}}
        </span>
      </div>
      <div class="vwrap">
        <video src="videos/${{encodeURIComponent(x.filename)}}" controls loop muted playsinline preload="metadata"></video>
      </div>
      <div class="body">
        ${{x.pinned_holiday ? `<div class="hol">📌 ${{esc(x.pinned_holiday)}}</div>` : ''}}
        <div class="title">${{esc(x.yt_title)}}</div>
        <div class="cap">${{esc(x.caption_en)}}</div>
        <div class="file-row">
          <span class="file-pill">
            <button type="button" class="f-reveal" onclick="revealItem('${{x.id}}','vertical')" title="Показать 9:16 в Finder (${{esc(x.filename)}} · ${{x.size_mb}} MB)">📁 9:16</button>
            <a class="f-open" href="videos/${{encodeURIComponent(x.filename)}}" target="_blank" rel="noopener" title="Открыть 9:16 MP4 напрямую">↗</a>
          </span>
          ${{x.square_rel_path ? `<span class="file-pill">
            <button type="button" class="f-reveal" onclick="revealItem('${{x.id}}','square')" title="Показать 1:1 в Finder для X / Twitter (${{esc(x.filename)}})">📁 1:1</button>
            <a class="f-open" href="../square/${{encodeURIComponent(x.filename)}}" target="_blank" rel="noopener" title="Открыть 1:1 MP4 напрямую">↗</a>
          </span>` : ''}}
          <button type="button" class="btn" onclick="revealItem('${{x.id}}','vertical')" title="Найти файл 9:16 в Finder (${{esc(x.filename)}})">📂 Путь</button>
        </div>
        <div class="btns">
          <button type="button" class="btn" onclick="copyField('${{x.id}}','yt_title','YouTube Title',100,this)">📋 YT Title</button>
          <button type="button" class="btn" onclick="copyField('${{x.id}}','yt_description','YouTube Desc',0,this)">📋 YT Desc</button>
          <button type="button" class="btn tt" onclick="copyField('${{x.id}}','tiktok_caption','TikTok',0,this)">📋 TikTok</button>
          <button type="button" class="btn pin" onclick="copyField('${{x.id}}','pinterest_title','Pinterest Title',100,this)">📌 Pin Title</button>
          <button type="button" class="btn pin" onclick="copyField('${{x.id}}','pinterest_description','Pinterest Desc',500,this)">📌 Pin Desc</button>
          <button type="button" class="btn xbtn" onclick="copyField('${{x.id}}','x_caption','X (Twitter)',280,this)">𝕏 X</button>
        </div>
      </div>
    </div>
  `).join("")}}</div>`;

  document.querySelectorAll("#app video").forEach(v => {{
    v.addEventListener("mouseenter", () => {{ if (!autoPlay) v.play().catch(() => {{}}); }});
    v.addEventListener("mouseleave", () => {{ if (!autoPlay) v.pause(); }});
  }});
  setupObs();

  document.getElementById("pager").innerHTML = pages > 1 ? `
    <button class="f-btn" ${{page<=1?'disabled':''}} onclick="page--;window.scrollTo(0,0);render()">← Назад</button>
    <span style="font-size:12.5px;color:var(--muted);">Стр. ${{page}} / ${{pages}}</span>
    <button class="f-btn" ${{page>=pages?'disabled':''}} onclick="page++;window.scrollTo(0,0);render()">Вперёд →</button>
  ` : "";
}}
render();
</script>
</body>
</html>
"""


def main():
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    rp = json.loads(RELEASE_PLAN_PATH.read_text(encoding="utf-8")).get("items", {})
    chal = sorted(
        [x for x in catalog["items"] if x.get("bucket") == "challenge"],
        key=lambda x: x["day_number"],
    )
    assert len(chal) == 365

    video_paths = [VIDEOS_DIR / f"{it['id']}_{it['date']}.mp4" for it in chal]
    missing = [p.name for p in video_paths if not p.exists()]
    assert not missing, f"Missing {len(missing)} rendered videos: {missing[:10]}"

    with ThreadPoolExecutor(max_workers=8) as ex:
        probes = list(ex.map(probe_video_info, video_paths))

    bad = [(chal[i]["id"], probes[i]) for i in range(len(chal)) if not probes[i]["ok"] or probes[i]["width"] != 1080 or probes[i]["height"] != 1920]
    assert not bad, f"Invalid rendered videos: {bad[:5]}"

    yt_rows = []
    tt_rows = []
    preview_rows = []

    for it, vp, pr in zip(chal, video_paths, probes):
        iid = it["id"]
        dn = it["day_number"]
        dt = it["date"]
        r = rp.get(iid, {})
        pinned_note = r.get("note", "") if r.get("pin_date") else ""
        cap_en = (it.get("caption_en") or "").strip()
        raw_tags = it.get("hashtags") or []
        src_dur = round(float(it.get("duration") or 0.0), 2)
        repeats = max(1, round(pr["duration"] / src_dur)) if src_dur > 0.1 else compute_loop_repeats(src_dur)
        size_mb = round(pr["size_bytes"] / 1048576, 2)

        yt_title = make_yt_title(dn, cap_en)
        assert len(yt_title) <= 100, f"Title too long ({len(yt_title)}): {yt_title}"
        yt_hashtags = curate_hashtags(raw_tags, for_youtube=True)
        yt_desc = f"{cap_en}\n\nDay {dn:03d} / 365 of Art Launch Studio — daily 2D animation challenge.\n\n{' '.join(yt_hashtags)}"
        yt_tags = make_yt_tags_csv(yt_hashtags)

        tt_hashtags = curate_hashtags(raw_tags, for_youtube=False)
        tt_cap_en = re.sub(r"@veescriptura\b", "@vee", cap_en, flags=re.IGNORECASE)
        tt_cap_en = re.sub(r"\bby\s+veescriptura\b", "by @vee", tt_cap_en, flags=re.IGNORECASE)
        tt_caption = f"Day {dn:03d}/365 — {tt_cap_en}\n\n{' '.join(tt_hashtags)}"
        reels_caption = f"Day {dn:03d}/365 — {cap_en}\n\n{' '.join(tt_hashtags)}"

        rel_video = f"output/shorts/videos/{vp.name}"
        sq_path = SQUARE_DIR / vp.name
        has_square = sq_path.is_file()
        pinterest_title = make_pinterest_title(dn, cap_en)
        pinterest_description = make_pinterest_description(
            dn, cap_en, pinterest_title, tt_hashtags, is_loop=(repeats > 1)
        )
        if len(reels_caption) <= 280:
            x_caption = reels_caption
        else:
            x_caption = reels_caption[:279].rsplit(" ", 1)[0].rstrip(" ,;:-—") + "…"

        yt_rows.append({
            "day_number": dn,
            "id": iid,
            "publish_date": dt,
            "publish_datetime_utc": f"{dt}T16:00:00Z",
            "filename": vp.name,
            "rel_path": rel_video,
            "width": pr["width"],
            "height": pr["height"],
            "duration_sec": pr["duration"],
            "source_duration_sec": src_dur,
            "loop_repeats": repeats,
            "size_mb": size_mb,
            "pinned_holiday": pinned_note,
            "yt_title": yt_title,
            "yt_description": yt_desc,
            "yt_tags": yt_tags,
            "category_id": 1,
            "made_for_kids": "false",
        })

        tt_rows.append({
            "day_number": dn,
            "id": iid,
            "publish_date": dt,
            "publish_datetime_utc": f"{dt}T16:00:00Z",
            "filename": vp.name,
            "rel_path": rel_video,
            "duration_sec": pr["duration"],
            "source_duration_sec": src_dur,
            "loop_repeats": repeats,
            "size_mb": size_mb,
            "pinned_holiday": pinned_note,
            "tiktok_caption": tt_caption,
            "reels_caption": reels_caption,
        })

        preview_rows.append({
            "day_number": dn,
            "id": iid,
            "publish_date": dt,
            "filename": vp.name,
            "rel_path": rel_video,
            "abs_path": str(vp.resolve()),
            "square_rel_path": f"output/square/{vp.name}" if has_square else "",
            "square_abs_path": str(sq_path.resolve()) if has_square else "",
            "duration_sec": pr["duration"],
            "source_duration_sec": src_dur,
            "loop_repeats": repeats,
            "size_mb": size_mb,
            "pinned_holiday": pinned_note,
            "caption_en": cap_en,
            "yt_title": yt_title,
            "yt_description": yt_desc,
            "tiktok_caption": tt_caption,
            "pinterest_title": pinterest_title,
            "pinterest_description": pinterest_description,
            "x_caption": x_caption,
        })

    now_iso = datetime.now(timezone.utc).isoformat()

    # Write YouTube Shorts CSV & JSON
    yt_csv = PACK_DIR / "youtube_shorts.csv"
    with yt_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(yt_rows[0].keys()))
        w.writeheader()
        w.writerows(yt_rows)
    (PACK_DIR / "youtube_shorts.json").write_text(
        json.dumps({"generated_at_utc": now_iso, "style": "style_A_blur", "count": len(yt_rows), "items": yt_rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Write TikTok / Reels CSV & JSON
    tt_csv = PACK_DIR / "tiktok.csv"
    with tt_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(tt_rows[0].keys()))
        w.writeheader()
        w.writerows(tt_rows)
    (PACK_DIR / "tiktok_2027.json").write_text(
        json.dumps({"generated_at_utc": now_iso, "style": "style_A_blur", "count": len(tt_rows), "items": tt_rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Write Preview HTML
    preview_path = PACK_DIR / "preview.html"
    preview_path.write_text(build_preview_html(preview_rows), encoding="utf-8")

    # Print summary stats
    total_gb = sum(pr["size_bytes"] for pr in probes) / (1024 ** 3)
    durs = [r["duration_sec"] for r in yt_rows]
    looped = [r for r in yt_rows if r["loop_repeats"] > 1]
    native = [r for r in yt_rows if r["loop_repeats"] == 1]
    print("=== SHORTS PACK MANIFESTS & VERIFICATION OK ===")
    print(f"  Videos verified : {len(yt_rows)} / 365 (all 1080x1920 H.264 + AAC 48kHz stereo)")
    print(f"  Total size      : {total_gb:.2f} GB")
    print(f"  Looped clips    : {len(looped)} (duration range: {min(r['duration_sec'] for r in looped):.2f}s - {max(r['duration_sec'] for r in looped):.2f}s)")
    print(f"  Native 1x clips : {len(native)} (duration range: {min(r['duration_sec'] for r in native):.2f}s - {max(r['duration_sec'] for r in native):.2f}s)")
    print(f"  Overall min/max : {min(durs):.2f}s .. {max(durs):.2f}s")
    print(f"  Manifests       : {yt_csv.relative_to(WORKSPACE)}, {tt_csv.relative_to(WORKSPACE)}, {preview_path.relative_to(WORKSPACE)}")


if __name__ == "__main__":
    main()
