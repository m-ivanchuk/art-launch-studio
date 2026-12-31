#!/usr/bin/env python3
"""
Build 52 Monday Weekly Square (1:1, 1080x1080) Compilations for X (Twitter).

Schedule (matches user's 2027 Monday release rhythm):
  - Week 01 : publish Mon 2027-01-11 -> Days 001–010 (Jan 1–10, 10 clips)
  - Week 02..51 : publish every Mon 2027-01-18..2027-12-27 -> preceding 7 days (Mon–Sun)
  - Week 52 : publish Mon 2028-01-03 -> Days 361–365 (Dec 27–31, 5 clips)

Inputs:
  - `projects/<slug>/output/square/day_{DDD}_{YYYY-MM-DD}.mp4` (1080x1080, baked -14 LUFS audio, corner labels)
  - `projects/<slug>/output/shorts/youtube_shorts.csv` (durations & thematic tags)

Outputs:
  - `projects/<slug>/output/compilations/videos/week_{WW:02d}_{YYYY-MM-DD}_days_{S:03d}-{E:03d}.mp4`
  - `projects/<slug>/output/compilations/compilations.csv` & `.json`
  - `projects/<slug>/output/compilations/preview.html` (local cheat-sheet with 1-click Copy button)

Zero third-party Python dependencies (stdlib + ffmpeg + ffprobe).
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

from project_ctx import load_project  # noqa: E402

CTX = load_project()
WORKSPACE = CTX.project_dir
SQUARE_DIR = CTX.square_dir
SHORTS_CSV = CTX.yt_shorts_csv_path
OUT_DIR = CTX.compilations_dir
VIDEOS_DIR = CTX.compilations_videos_dir

GENERIC_TAGS = {
    "myartproject", "shorts", "2danimation", "animation2d", "framebyframe",
    "animation", "indieanimation", "loop", "art", "handdrawn", "cartoon",
    "characteranimation", "motiondesign", "daily", "challenge", "oldstuff",
    "aftereffects", "photoshop", "adobeflash",
}

WEEK_TEMPLATES = [
    "Week {w:02d}/52 — {n} daily hand-drawn 2D animations (Days {s:03d}–{e:03d}).\nWhich loop is your favorite? 👇\n\n{tags}",
    "Week {w:02d}/52 — Last week's {n} animated loops (Days {s:03d}–{e:03d}), all in one reel.\nPick your favorite day below 👇\n\n{tags}",
    "Week {w:02d}/52 — Fresh batch of {n} short 12fps loops (Days {s:03d}–{e:03d}).\nWhich one should I revisit in a longer piece? 👇\n\n{tags}",
    "Week {w:02d}/52 — Days {s:03d}–{e:03d} packed into one compilation ({n} loops).\nDrop your favorite day number! 👇\n\n{tags}",
]


def load_days_meta() -> dict[int, dict]:
    out: dict[int, dict] = {}
    with SHORTS_CSV.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            out[int(row["day_number"])] = row
    return out


def build_week_schedule() -> list[dict]:
    """Return 52 Monday compilation descriptors covering Days 1..365."""
    weeks: list[dict] = []
    # Week 01: Mon 2027-01-11 -> Days 1..10
    weeks.append({
        "week_number": 1,
        "publish_date": date(2027, 1, 11).isoformat(),
        "publish_datetime_utc": "2027-01-11T16:00:00Z",
        "days": list(range(1, 11)),
    })
    d_start = 11
    pub = date(2027, 1, 18)
    w = 2
    while d_start <= 365:
        d_end = min(365, d_start + 6)
        weeks.append({
            "week_number": w,
            "publish_date": pub.isoformat(),
            "publish_datetime_utc": f"{pub.isoformat()}T16:00:00Z",
            "days": list(range(d_start, d_end + 1)),
        })
        d_start = d_end + 1
        pub += timedelta(days=7)
        w += 1
    return weeks


def pick_week_tags(days: list[int], days_meta: dict[int, dict]) -> str:
    """Pick 3 clean discovery tags (NO #artproject, NO #shorts)."""
    tag_counts: Counter[str] = Counter()
    for d in days:
        raw_tags = (days_meta[d].get("yt_tags") or "").split(",")
        for rt in raw_tags:
            t = rt.strip().lower().lstrip("#").replace(" ", "")
            if not t or t in GENERIC_TAGS or len(t) < 3 or len(t) > 18:
                continue
            tag_counts[t] += 1

    # Always lead with the two strongest discovery tags + 1 rotating/thematic tag
    if tag_counts:
        top_theme, top_cnt = tag_counts.most_common(1)[0]
        if top_cnt >= 2:
            chosen = [f"#{top_theme}", "#2danimation", "#framebyframe"]
        else:
            chosen = ["#2danimation", "#framebyframe", "#indieanimation"]
    else:
        chosen = ["#2danimation", "#framebyframe", "#indieanimation"]
    return " ".join(chosen)


def format_week_caption(w: dict, days_meta: dict[int, dict]) -> str:
    wn = w["week_number"]
    days = w["days"]
    s, e = days[0], days[-1]
    n = len(days)
    tags = pick_week_tags(days, days_meta)
    if wn == 1:
        cap = (
            f"Week 01/52 — Kicking off 2027 with the first {n} daily 2D animations "
            f"(Days {s:03d}–{e:03d}).\nWhich loop is your favorite? 👇\n\n{tags}"
        )
    elif wn == 52:
        cap = (
            f"Week 52/52 — Finale! The last {n} animations of the 365-day project "
            f"(Days {s:03d}–{e:03d}). Thanks for watching all year! 🎆\n\n{tags}"
        )
    else:
        tmpl = WEEK_TEMPLATES[(wn - 2) % len(WEEK_TEMPLATES)]
        cap = tmpl.format(w=wn, n=n, s=s, e=e, tags=tags)

    if len(cap) > 280:
        raise ValueError(f"Week {wn} caption exceeds 280 chars ({len(cap)}): {cap}")
    return cap


def probe_clip(path: Path) -> tuple[float, bool]:
    r = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {r.stderr.strip()}")
    data = json.loads(r.stdout)
    dur = float((data.get("format") or {}).get("duration") or 0.0)
    has_audio = any(st.get("codec_type") == "audio" for st in (data.get("streams") or []))
    return dur, has_audio


def parse_week_range(spec: str) -> set[int]:
    s = (spec or "").strip().lower()
    if not s or s == "all":
        return set(range(1, 53))
    out: set[int] = set()
    for part in s.split(","):
        p = part.strip()
        if not p:
            continue
        if ".." in p:
            a, b = p.split("..", 1)
            out.update(range(int(a), int(b) + 1))
        elif "-" in p:
            a, b = p.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(p))
    return out


def render_week(w: dict, days_meta: dict[int, dict], force: bool = False) -> dict:
    wn = w["week_number"]
    days = w["days"]
    s, e = days[0], days[-1]
    pub_date = w["publish_date"]
    filename = f"week_{wn:02d}_{pub_date}_days_{s:03d}-{e:03d}.mp4"
    out_path = VIDEOS_DIR / filename
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)

    caption = format_week_caption(w, days_meta)
    clip_paths = [SQUARE_DIR / days_meta[d]["filename"] for d in days]
    for cp in clip_paths:
        if not cp.is_file():
            raise FileNotFoundError(f"Missing square clip: {cp}")

    if out_path.is_file() and out_path.stat().st_size > 0 and not force:
        dur, _ = probe_clip(out_path)
        return {
            "week_number": wn,
            "publish_date": pub_date,
            "publish_datetime_utc": w["publish_datetime_utc"],
            "day_start": s,
            "day_end": e,
            "clip_count": len(days),
            "duration_sec": round(dur, 2),
            "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
            "filename": filename,
            "rel_path": f"output/compilations/videos/{filename}",
            "x_caption": caption,
            "status": "skipped_existing",
        }

    tmp_out = VIDEOS_DIR / f".__tmp_{filename}"
    if tmp_out.exists():
        tmp_out.unlink()

    # Fast lossless concat demuxer first (all square clips share H.264 High 1080x1080 30fps + AAC 48kHz stereo)
    list_file = VIDEOS_DIR / f".__concat_{wn:02d}.txt"
    try:
        list_file.write_text(
            "".join("file '" + str(cp.resolve()).replace("'", "'\\''") + "'\n" for cp in clip_paths),
            encoding="utf-8",
        )
        fast_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-map", "0:v:0", "-map", "0:a:0",
            "-c", "copy",
            "-movflags", "+faststart",
            str(tmp_out),
        ]
        fast_res = subprocess.run(fast_cmd, capture_output=True, text=True)
        if fast_res.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
            dur, has_a = probe_clip(tmp_out)
            if has_a and dur > 1.0:
                tmp_out.replace(out_path)
                return {
                    "week_number": wn,
                    "publish_date": pub_date,
                    "publish_datetime_utc": w["publish_datetime_utc"],
                    "day_start": s,
                    "day_end": e,
                    "clip_count": len(days),
                    "duration_sec": round(dur, 2),
                    "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
                    "filename": filename,
                    "rel_path": f"output/compilations/videos/{filename}",
                    "x_caption": caption,
                    "status": "concat_copy",
                }
        tmp_out.unlink(missing_ok=True)
    finally:
        list_file.unlink(missing_ok=True)

    # Fallback: full re-encode with micro-fades if lossless concat failed
    cmd: list[str] = ["ffmpeg", "-y", "-v", "error"]
    filter_parts: list[str] = []
    concat_inputs: list[str] = []

    for i, cp in enumerate(clip_paths):
        d_i, has_a = probe_clip(cp)
        fade_out_st = max(0.0, d_i - 0.02)
        cmd.extend(["-i", str(cp)])
        filter_parts.append(
            f"[{i}:v]setsar=1,fps=30,format=yuv420p[v{i}]"
        )
        if has_a:
            filter_parts.append(
                f"[{i}:a]aresample=48000,"
                f"afade=t=in:st=0:d=0.02,"
                f"afade=t=out:st={fade_out_st:.3f}:d=0.02,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[a{i}]"
            )
        else:
            filter_parts.append(
                f"anullsrc=r=48000:cl=stereo:d={d_i:.3f}[a{i}]"
            )
        concat_inputs.append(f"[v{i}][a{i}]")

    filter_parts.append(
        "".join(concat_inputs) + f"concat=n={len(clip_paths)}:v=1:a=1[vout][aout]"
    )

    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[vout]",
        "-map", "[aout]",
        "-c:v", "libx264",
        "-profile:v", "high",
        "-level", "4.1",
        "-preset", "fast",
        "-crf", "19",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", "48000",
        "-ac", "2",
        "-movflags", "+faststart",
        str(tmp_out),
    ])

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not tmp_out.exists():
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg concat failed for Week {wn:02d}: {res.stderr.strip()}")

    tmp_out.replace(out_path)
    dur, has_a = probe_clip(out_path)
    if not has_a:
        raise RuntimeError(f"Output missing audio stream for Week {wn:02d}")

    return {
        "week_number": wn,
        "publish_date": pub_date,
        "publish_datetime_utc": w["publish_datetime_utc"],
        "day_start": s,
        "day_end": e,
        "clip_count": len(days),
        "duration_sec": round(dur, 2),
        "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
        "filename": filename,
        "rel_path": f"output/compilations/videos/{filename}",
        "x_caption": caption,
        "status": "rendered",
    }


def write_manifests_and_preview(records: list[dict]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    records = sorted(records, key=lambda r: r["week_number"])

    csv_path = OUT_DIR / "compilations.csv"
    fieldnames = [
        "week_number", "publish_date", "publish_datetime_utc",
        "day_start", "day_end", "clip_count", "duration_sec", "size_mb",
        "filename", "rel_path", "x_caption",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in records:
            writer.writerow(r)

    json_path = OUT_DIR / "compilations.json"
    json_path.write_text(
        json.dumps(
            {
                "total_weeks": len(records),
                "total_size_mb": round(sum(r["size_mb"] for r in records), 2),
                "max_duration_sec": max((r["duration_sec"] for r in records), default=0.0),
                "items": [{k: r[k] for k in fieldnames} for r in records],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    cards_html = []
    for r in records:
        cap_esc = html.escape(r["x_caption"])
        fn_esc = html.escape(r["filename"])
        dur_ok = r["duration_sec"] <= 140.0
        dur_cls = "ok" if dur_ok else "warn"
        dur_lbl = f"{r['duration_sec']:.1f}s" + (" ✓ <2:20" if dur_ok else " ⚠ >2:20")
        cards_html.append(f"""
        <article class="card">
          <div class="head">
            <strong>Week {r['week_number']:02d}/52</strong>
            <span class="chip">{r['publish_date']} (Пн)</span>
            <span class="chip">Days {r['day_start']:03d}–{r['day_end']:03d} ({r['clip_count']} шт)</span>
            <span class="chip {dur_cls}">{dur_lbl}</span>
            <span class="chip">{r['size_mb']:.1f} МБ</span>
          </div>
          <video controls preload="none" src="videos/{fn_esc}"></video>
          <div class="fn"><code>{fn_esc}</code></div>
          <textarea readonly rows="4">{cap_esc}</textarea>
          <div class="actions">
            <button type="button" class="copy-btn" data-copy="{cap_esc}">📋 Копировать текст ({len(r['x_caption'])} симв.)</button>
            <button type="button" class="copy-btn sec" data-copy="{fn_esc}">📁 Имя файла</button>
          </div>
        </article>""")

    total_mb = sum(r["size_mb"] for r in records)
    max_dur = max((r["duration_sec"] for r in records), default=0.0)
    page = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="color-scheme" content="dark">
<title>Art Launch Studio — X Weekly Compilations (52 понедельника)</title>
<style>
  :root {{ color-scheme: dark; --bg:#0b0c10; --card:#141721; --border:#252938; --text:#eef0f6; --muted:#8f96ad; --green:#22c55e; --amber:#f59e0b; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text",Inter,sans-serif; background:var(--bg); color:var(--text); line-height:1.4; }}
  header {{ position:sticky; top:0; z-index:20; background:rgba(11,12,16,.95); backdrop-filter:blur(10px); border-bottom:1px solid var(--border); padding:14px 20px; }}
  h1 {{ margin:0 0 4px; font-size:18px; }}
  .sub {{ font-size:12.5px; color:var(--muted); }}
  main {{ padding:18px 20px 40px; display:grid; grid-template-columns:repeat(auto-fill,minmax(360px,1fr)); gap:14px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:12px; display:flex; flex-direction:column; gap:8px; }}
  .head {{ display:flex; flex-wrap:wrap; gap:6px; align-items:center; font-size:12px; }}
  .chip {{ background:#1d2230; border:1px solid var(--border); border-radius:6px; padding:2px 7px; font-size:11px; color:var(--muted); }}
  .chip.ok {{ color:#86efac; border-color:rgba(34,197,94,.45); }}
  .chip.warn {{ color:#fde68a; border-color:rgba(245,158,11,.5); }}
  video {{ width:100%; aspect-ratio:1/1; background:#050608; border-radius:8px; display:block; }}
  .fn code {{ font-size:11px; color:#cbd5e1; word-break:break-all; }}
  textarea {{ width:100%; background:#0f1119; color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px; font-size:12px; font-family:inherit; resize:vertical; }}
  .actions {{ display:flex; gap:6px; flex-wrap:wrap; }}
  .copy-btn {{ background:var(--green); color:#051609; border:0; border-radius:7px; padding:6px 10px; font-size:12px; font-weight:700; cursor:pointer; }}
  .copy-btn.sec {{ background:#222636; color:var(--text); border:1px solid var(--border); font-weight:500; }}
</style>
<link rel="stylesheet" href="/studio/studio_nav.css">
<script src="/studio/studio_nav.js" defer></script>
</head>
<body>
<header>
  <h1>🎬 X (Twitter) — Еженедельные компиляции (по понедельникам)</h1>
  <div class="sub">Всего: <strong>{len(records)}</strong> недель · Макс. длина: <strong>{max_dur:.1f}s</strong> (бесплатный лимит X — 140s / 2:20) · Общий размер: <strong>{total_mb / 1024:.2f} ГБ</strong> · Ставим <strong>только руками в обычном Chrome</strong> (без браузерной автоматизации!)</div>
</header>
<main>
{"".join(cards_html)}
</main>
<script>
document.addEventListener("click", async (e) => {{
  const btn = e.target.closest(".copy-btn");
  if (!btn) return;
  try {{
    await navigator.clipboard.writeText(btn.dataset.copy);
    const old = btn.textContent;
    btn.textContent = "✅ Скопировано!";
    setTimeout(() => btn.textContent = old, 1400);
  }} catch {{}}
}});
</script>
</body>
</html>"""
    (OUT_DIR / "preview.html").write_text(page, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build 52 Monday square compilations for X.")
    parser.add_argument("--weeks", default="all", help="e.g. 'all', '1..4', '1,2,3'")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--manifests-only", action="store_true")
    args = parser.parse_args()

    days_meta = load_days_meta()
    all_weeks = build_week_schedule()
    wanted = parse_week_range(args.weeks)
    selected = [w for w in all_weeks if w["week_number"] in wanted]

    results: list[dict] = []
    if args.manifests_only:
        for w in selected:
            wn, days = w["week_number"], w["days"]
            s, e = days[0], days[-1]
            fn = f"week_{wn:02d}_{w['publish_date']}_days_{s:03d}-{e:03d}.mp4"
            p = VIDEOS_DIR / fn
            dur = sum(float(days_meta[d]["duration_sec"]) for d in days)
            sz = round(p.stat().st_size / (1024 * 1024), 2) if p.is_file() else 0.0
            results.append({
                "week_number": wn,
                "publish_date": w["publish_date"],
                "publish_datetime_utc": w["publish_datetime_utc"],
                "day_start": s,
                "day_end": e,
                "clip_count": len(days),
                "duration_sec": round(dur, 2),
                "size_mb": sz,
                "filename": fn,
                "rel_path": f"output/compilations/videos/{fn}",
                "x_caption": format_week_caption(w, days_meta),
            })
    else:
        print(f"Rendering {len(selected)} weekly compilation(s) with {args.workers} worker(s) ...")
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = [ex.submit(render_week, w, days_meta, args.force) for w in selected]
            for fut in as_completed(futs):
                rec = fut.result()
                results.append(rec)
                print(
                    f"  Week {rec['week_number']:02d}/52 ({rec['publish_date']}, "
                    f"Days {rec['day_start']:03d}-{rec['day_end']:03d}): "
                    f"{rec['duration_sec']:.1f}s, {rec['size_mb']:.1f} MB [{rec['status']}]"
                )

    write_manifests_and_preview(results)
    total_gb = sum(r["size_mb"] for r in results) / 1024
    max_d = max((r["duration_sec"] for r in results), default=0.0)
    print(f"DONE: {len(results)} week(s), total={total_gb:.2f} GB, max_dur={max_d:.1f}s")
    print(f"  Preview : {OUT_DIR / 'preview.html'}")
    print(f"  CSV     : {OUT_DIR / 'compilations.csv'}")


if __name__ == "__main__":
    main()
