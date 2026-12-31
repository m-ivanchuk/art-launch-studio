#!/usr/bin/env python3
"""
FFmpeg vertical (1080x1920, 9:16) rendering pipeline for Art Launch Studio.
Uses native macOS CoreGraphics overlay binary (`scripts/bin/make_overlay`) + FFmpeg.
Automatically prefers HQ source files linked in `data/hq_overrides.json` over IG dump files.

Supports 3 visual templates:
  - style_A_blur     : Dynamic blurred & darkened full-bleed animation background + 1080x1080 center
  - style_B_gallery  : Minimalist dark matte art-gallery frame (#0D0E12) + 1000x1000 framed canvas
  - style_C_adaptive : Ultra-soft ambient color wash from source video + auto-contrast typography

Usage examples:
  # Render 3-style comparison previews for 4 representative days:
  python3 scripts/render_vertical.py --mode previews

  # Render chosen style for all approved challenge days:
  python3 scripts/render_vertical.py --mode batch --style style_A_blur --bucket challenge

  # Re-render only specific days (e.g. after linking new HQ files):
  python3 scripts/render_vertical.py --mode batch --style style_A_blur --only-ids day_001,day_045
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
CATALOG_PATH = WORKSPACE / "data" / "catalog.json"
DECISIONS_PATH = WORKSPACE / "data" / "decisions.json"
OVERRIDES_PATH = WORKSPACE / "data" / "hq_overrides.json"
PREVIEWS_DIR = WORKSPACE / "previews"
OUTPUT_DIR = WORKSPACE / "output"
OVERLAY_BIN = WORKSPACE / "scripts" / "bin" / "make_overlay"


def load_overrides() -> dict:
    if not OVERRIDES_PATH.exists():
        return {}
    try:
        raw = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8"))
        return raw.get("overrides", raw) if isinstance(raw, dict) else {}
    except Exception:
        return {}


def compute_loop_plan(duration: float | None, is_challenge: bool = True) -> tuple[int, float | None]:
    """
    Retention-optimal loop plan for YouTube Shorts / TikTok / Reels:
      - Story / longer clips (> 5.02s): play 1x at exact native duration (never cut, never forced-looped).
      - Short loops (<= 5.02s): repeat cleanly to hit the 7.0s - 10.0s retention sweet spot (max 10.05s, min >= 6.0s).
    """
    if duration is None or duration <= 0:
        return 1, duration
    if not is_challenge or duration > 5.02:
        return 1, round(duration, 3)
    repeats = max(2, round(8.5 / duration))
    repeats = min(repeats, 16)
    while repeats > 2 and duration * repeats > 10.05:
        repeats -= 1
    while duration * repeats < 6.0 and duration * (repeats + 1) <= 10.05:
        repeats += 1
    return repeats, round(duration * repeats, 3)


def probe_exact_duration(src: Path, fallback: float = 3.0) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
        capture_output=True, text=True,
    )
    try:
        val = float(r.stdout.strip())
        if val > 0.05:
            return val
    except Exception:
        pass
    return float(fallback)


def resolve_source(item: dict, overrides: dict) -> dict:
    """Resolve effective source path & metadata, preferring HQ override if linked and present."""
    ov = overrides.get(item["id"])
    if ov and ov.get("path"):
        hq_path = Path(ov["path"])
        if not hq_path.is_absolute():
            hq_path = (WORKSPACE / hq_path).resolve()
        if hq_path.exists():
            dur = probe_exact_duration(hq_path, fallback=float(ov.get("duration") or item.get("duration") or 3.0))
            repeats, target_est = compute_loop_plan(dur, is_challenge=(item["bucket"] == "challenge"))
            return {
                "path": hq_path,
                "is_hq": True,
                "media_type": ov.get("media_type") or ("gif" if hq_path.suffix.lower() == ".gif" else "video"),
                "duration": dur,
                "recommended_repeats": repeats,
                "target_duration_est": target_est,
                "has_real_audio": bool(ov.get("has_real_audio", False)),
            }

    src_rel = item.get("primary_path")
    src = (WORKSPACE / src_rel) if src_rel else None
    dur = probe_exact_duration(src, fallback=float(item.get("duration") or 3.0)) if (src and src.exists()) else float(item.get("duration") or 3.0)
    repeats, target_est = compute_loop_plan(dur, is_challenge=(item["bucket"] == "challenge"))
    return {
        "path": src,
        "is_hq": False,
        "media_type": item.get("media_type", "video"),
        "duration": dur,
        "recommended_repeats": repeats,
        "target_duration_est": target_est,
        "has_real_audio": bool(item.get("has_real_audio", False)),
    }


def format_date_pretty(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return dt.strftime("%d %b %Y").upper()
    except Exception:
        return date_str


def measure_avg_luma(video_path: Path) -> float:
    """Measure approximate average brightness (0..255) of an early frame to pick text contrast."""
    cmd = [
        "ffmpeg", "-v", "error", "-ss", "0.2", "-i", str(video_path),
        "-frames:v", "1", "-vf", "scale=16:16,format=gray",
        "-f", "rawvideo", "-"
    ]
    r = subprocess.run(cmd, capture_output=True)
    if not r.stdout:
        return 60.0
    return sum(r.stdout) / len(r.stdout)


def make_overlay_png(out_png: Path, style: str, item: dict, is_light: bool):
    day_num = item.get("day_number")
    headline = f"DAY {day_num:03d} / 365" if day_num else item["id"].upper().replace("_", " ")
    subline = "MY ART PROJECT  •  12 FPS"
    date_line = format_date_pretty(item["date"])
    if style == "style_C_adaptive":
        footer = f"{date_line}  •  ARCHIVE"
    else:
        footer = f"{date_line}  •  @Art Project"

    cmd = [
        str(OVERLAY_BIN),
        str(out_png),
        style,
        headline,
        subline,
        footer,
        "1" if is_light else "0",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"make_overlay failed: {r.stderr.strip()}")


def build_filter_complex(style: str, is_light: bool) -> str:
    """
    Input 0: source video (normalized to yuv420p first to handle ProRes/10-bit/alpha HQ inputs)
    Input 1: transparent 1080x1920 PNG overlay
    """
    if style == "style_A_blur":
        return (
            "[0:v]format=yuv420p,split=2[bg_in][fg_in];"
            "[bg_in]scale=270:480:force_original_aspect_ratio=increase:flags=bilinear,"
            "crop=270:480,gblur=sigma=13:steps=2,"
            "scale=1080:1920:flags=bicubic,"
            "eq=brightness=-0.22:saturation=1.15,format=yuv420p[bg];"
            "[fg_in]scale=1080:1080:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=1080:1080:(ow-iw)/2:(oh-ih)/2:color=black[fg];"
            "[bg][fg]overlay=0:360[comp];"
            "[comp][1:v]overlay=0:0:format=auto[vout]"
        )

    if style == "style_B_gallery":
        return (
            "color=c=#0D0E12:s=1080x1920:r=30[bg];"
            "[0:v]format=yuv420p,scale=1000:1000:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=1000:1000:(ow-iw)/2:(oh-ih)/2:color=#0D0E12[fg];"
            "[bg][fg]overlay=40:375:shortest=1[comp];"
            "[comp][1:v]overlay=0:0:format=auto[vout]"
        )

    if style == "style_C_adaptive":
        bg_eq = "eq=brightness=0.06:saturation=0.72" if is_light else "eq=brightness=-0.12:saturation=0.95"
        return (
            "[0:v]format=yuv420p,split=2[bg_in][fg_in];"
            f"[bg_in]scale=8:8:flags=area,scale=270:480:flags=bicubic,gblur=sigma=10,scale=1080:1920:flags=bicubic,{bg_eq},format=yuv420p[bg];"
            "[fg_in]scale=1016:1016:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=1016:1016:(ow-iw)/2:(oh-ih)/2:color=black[fg];"
            "[bg][fg]overlay=32:370[comp];"
            "[comp][1:v]overlay=0:0:format=auto[vout]"
        )

    raise ValueError(f"Unknown style: {style}")


def render_one(
    item: dict,
    style: str,
    out_path: Path,
    overrides: dict | None = None,
    music_path: Path | None = None,
    skip_existing: bool = False,
    ffmpeg_threads: int = 2,
    force_repeats: int = 0,
) -> dict:
    resolved = resolve_source(item, overrides or {})
    src: Path | None = resolved["path"]
    if not src or not src.exists():
        return {"id": item["id"], "ok": False, "is_hq": False, "error": f"file not found: {src}"}

    out_path.parent.mkdir(parents=True, exist_ok=True)
    dur = resolved["duration"]
    repeats = resolved["recommended_repeats"]
    if force_repeats and force_repeats >= 1:
        repeats = int(force_repeats)
    stream_loop = max(0, repeats - 1)
    target_dur = round(dur * repeats, 3)

    if skip_existing and out_path.exists() and out_path.stat().st_size > 10000:
        actual_dur = probe_exact_duration(out_path, fallback=target_dur)
        out_display = str(out_path.relative_to(WORKSPACE)) if out_path.is_relative_to(WORKSPACE) else str(out_path)
        return {
            "id": item["id"],
            "ok": True,
            "skipped": True,
            "is_hq": resolved["is_hq"],
            "out": out_display,
            "src_duration": round(dur, 3),
            "repeats": repeats,
            "duration": round(actual_dur, 3),
            "size_bytes": out_path.stat().st_size,
        }

    luma = measure_avg_luma(src) if style == "style_C_adaptive" else 60.0
    is_light = (luma > 130.0) if style == "style_C_adaptive" else False
    tmp_out = out_path.with_name(f".__tmp_{out_path.name}")
    if tmp_out.exists():
        tmp_out.unlink()

    with tempfile.TemporaryDirectory() as tmpdir:
        overlay_png = Path(tmpdir) / "overlay.png"
        try:
            make_overlay_png(overlay_png, style, item, is_light)
        except Exception as e:
            return {"id": item["id"], "ok": False, "is_hq": resolved["is_hq"], "error": str(e)}

        vf = build_filter_complex(style, is_light)
        has_real_audio = resolved["has_real_audio"]

        cmd = ["ffmpeg", "-y", "-v", "error"]
        if stream_loop > 0:
            if resolved["media_type"] == "gif":
                cmd.extend(["-ignore_loop", "0"])
            else:
                cmd.extend(["-stream_loop", str(stream_loop)])
        cmd.extend(["-i", str(src)])
        cmd.extend(["-i", str(overlay_png)])  # Input 1: overlay PNG

        if has_real_audio:
            cmd.extend([
                "-filter_complex", vf,
                "-map", "[vout]", "-map", "0:a:0?",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-shortest",
            ])
        elif music_path and music_path.exists():
            fade_start = max(0.0, target_dur - 0.8)
            cmd.extend(["-stream_loop", "-1", "-i", str(music_path)])  # Input 2: music
            full_filter = (
                f"{vf};"
                f"[2:a]atrim=0:{target_dur},afade=t=in:st=0:d=0.3,afade=t=out:st={fade_start}:d=0.8,"
                "volume=0.75[aout]"
            )
            cmd.extend([
                "-filter_complex", full_filter,
                "-map", "[vout]", "-map", "[aout]",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-shortest",
            ])
        else:
            cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"])
            cmd.extend([
                "-filter_complex", vf,
                "-map", "[vout]", "-map", "2:a:0",
                "-c:a", "aac", "-b:a", "128k",
                "-shortest",
            ])

        safety_max = round(target_dur + 0.5, 3)
        cmd.extend([
            "-t", str(safety_max),
            "-r", "30",
            "-threads", str(ffmpeg_threads),
            "-c:v", "libx264", "-profile:v", "high", "-level", "4.1",
            "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(tmp_out),
        ])

        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except Exception:
                    pass
            return {"id": item["id"], "ok": False, "is_hq": resolved["is_hq"], "error": r.stderr.strip()[:400]}

    tmp_out.replace(out_path)
    actual_dur = probe_exact_duration(out_path, fallback=target_dur)
    out_display = str(out_path.relative_to(WORKSPACE)) if out_path.is_relative_to(WORKSPACE) else str(out_path)
    return {
        "id": item["id"],
        "ok": True,
        "skipped": False,
        "is_hq": resolved["is_hq"],
        "out": out_display,
        "src_duration": round(dur, 3),
        "repeats": repeats,
        "duration": round(actual_dur, 3),
        "size_bytes": out_path.stat().st_size,
    }


def render_previews(catalog: dict, overrides: dict):
    sample_ids = ["day_001", "day_015", "day_160", "day_200"]
    styles = ["style_A_blur", "style_B_gallery", "style_C_adaptive"]
    by_id = {x["id"]: x for x in catalog["items"]}

    jobs = []
    for st in styles:
        for sid in sample_ids:
            it = by_id[sid]
            out_file = PREVIEWS_DIR / st / f"{sid}_{it['date']}.mp4"
            jobs.append((it, st, out_file))

    print(f"Rendering {len(jobs)} preview videos across 3 styles...")
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(lambda j: render_one(j[0], j[1], j[2], overrides=overrides), jobs))

    for res in results:
        tag = "HQ" if res.get("is_hq") else "IG"
        status = f"OK [{tag}] ({res['duration']}s)" if res["ok"] else f"ERR: {res.get('error')}"
        print(f"  {res['id']} -> {res.get('out', '')} {status}")


def render_batch(
    catalog: dict,
    overrides: dict,
    style: str,
    bucket: str,
    limit: int | None,
    only_ids: set[str] | None,
    music_dir: Path | None,
    out_dir: Path | None = None,
    workers: int = 8,
    skip_existing: bool = False,
    force_repeats: int = 0,
) -> list[dict]:
    decisions = {}
    if DECISIONS_PATH.exists():
        raw = json.loads(DECISIONS_PATH.read_text(encoding="utf-8"))
        decisions = raw.get("decisions", raw)

    music_files = (
        sorted(music_dir.glob("*.mp3")) + sorted(music_dir.glob("*.wav"))
        if (music_dir and music_dir.exists()) else []
    )

    selected = []
    for it in catalog["items"]:
        if only_ids is not None:
            if it["id"] not in only_ids:
                continue
        else:
            if bucket != "all" and it["bucket"] != bucket:
                continue
            dec = decisions.get(it["id"], {"status": it["default_status"]})
            if dec.get("status") != "include":
                continue

        res_src = resolve_source(it, overrides)
        if not res_src["path"] or not res_src["path"].exists():
            continue
        if res_src["media_type"] not in ("video", "gif"):
            continue
        selected.append(it)

    selected.sort(key=lambda x: (x.get("day_number") or 9999, x["id"]))
    if limit:
        selected = selected[:limit]

    out_sub = out_dir if out_dir is not None else (OUTPUT_DIR / style / (bucket if not only_ids else "selected"))
    out_sub.mkdir(parents=True, exist_ok=True)
    print(f"Batch rendering {len(selected)} videos ({style}, workers={workers}) -> {out_sub} ...", flush=True)

    jobs = []
    for idx, it in enumerate(selected):
        fname = f"{it['id']}_{it['date']}.mp4"
        mfile = music_files[idx % len(music_files)] if music_files else None
        jobs.append((it, style, out_sub / fname, mfile))

    from concurrent.futures import as_completed
    results: list[dict] = []
    done = 0
    ok_n = 0
    err_n = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_map = {
            ex.submit(render_one, j[0], j[1], j[2], overrides=overrides, music_path=j[3], skip_existing=skip_existing, force_repeats=force_repeats): j[0]["id"]
            for j in jobs
        }
        for fut in as_completed(fut_map):
            res = fut.result()
            results.append(res)
            done += 1
            if res["ok"]:
                ok_n += 1
            else:
                err_n += 1
                print(f"  [FAIL] {res['id']}: {res.get('error')}", flush=True)
            if done % 25 == 0 or done == len(jobs):
                print(f"  Progress: {done}/{len(jobs)} (ok={ok_n}, err={err_n})", flush=True)

    results.sort(key=lambda r: r["id"])
    total_mb = round(sum(r.get("size_bytes", 0) for r in results if r["ok"]) / 1048576, 1)
    print(f"Finished batch: {ok_n}/{len(results)} OK, {err_n} errors, total size = {total_mb} MB", flush=True)
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["previews", "batch"], default="previews")
    parser.add_argument("--style", choices=["style_A_blur", "style_B_gallery", "style_C_adaptive"], default="style_A_blur")
    parser.add_argument("--bucket", default="challenge")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--only-ids", default="", help="Comma-separated item IDs, e.g. day_001,day_045")
    parser.add_argument("--music-dir", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=None, help="Explicit output directory for rendered videos")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--skip-existing", action="store_true")
    parser.add_argument("--force-repeats", type=int, default=0, help="Override loop repeat count for selected videos")
    args = parser.parse_args()

    if not OVERLAY_BIN.exists():
        raise SystemExit(f"Missing overlay binary {OVERLAY_BIN}. Compile scripts/make_overlay.swift first.")

    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    overrides = load_overrides()
    only_ids = {s.strip() for s in args.only_ids.split(",") if s.strip()} or None

    if args.mode == "previews":
        render_previews(catalog, overrides)
    else:
        render_batch(
            catalog, overrides, args.style, args.bucket, args.limit, only_ids, args.music_dir,
            out_dir=args.out_dir, workers=args.workers, skip_existing=args.skip_existing, force_repeats=args.force_repeats,
        )


if __name__ == "__main__":
    main()
