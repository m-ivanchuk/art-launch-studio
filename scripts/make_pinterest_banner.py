#!/usr/bin/env python3
"""
Generate a full-bleed 16:9 Pinterest profile cover collage PNG (no black bars).

Modes:
  - rainbow (default): scans all animations in `media_1080/`, measures dominant
    perceptual HSV hue/saturation/coherence/brightness, and builds a 2D rainbow
    gradient (left->right hue across columns, top->bottom light->dark in each column).
  - even: picks evenly spaced clips across the year.

Default layout: 7x4 grid of 28 tiles at 320x315 px each = 2240x1260 (exact 16:9).
Zero third-party Python dependencies (uses ffprobe + ffmpeg + stdlib).
"""

from __future__ import annotations

import argparse
import colorsys
import math
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
MEDIA_DIR = WORKSPACE / "media_1080"
DEFAULT_OUT = WORKSPACE / "assets" / "pinterest_banner_2240x1260.png"
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
DAY_RE = re.compile(r"^day_(\d+)", re.IGNORECASE)
DEFAULT_EXCLUDE_DAYS = "126,275"
DEFAULT_RAINBOW_HUES = [0.0, 28.0, 54.0, 118.0, 178.0, 222.0, 292.0]


@dataclass
class ClipStats:
    day_num: int
    path: Path
    duration: float
    seek_t: float
    hue_deg: float
    coherence: float
    mean_s: float
    mean_v: float
    colorful_ratio: float
    rgb_std: float
    is_letterboxed: bool


def parse_exclude_days(raw: str) -> set[int]:
    out: set[int] = set()
    for part in raw.split(","):
        s = part.strip()
        if not s:
            continue
        out.add(int(s))
    return out


def collect_clips(media_dir: Path, exclude_days: set[int]) -> list[tuple[int, Path]]:
    clips: list[tuple[int, Path]] = []
    for p in media_dir.iterdir():
        if not p.is_file() or p.suffix.lower() not in VIDEO_EXTS:
            continue
        m = DAY_RE.match(p.name)
        if not m:
            continue
        day_num = int(m.group(1))
        if day_num in exclude_days:
            continue
        clips.append((day_num, p))
    clips.sort(key=lambda item: (item[0], item[1].name))
    return clips


def probe_duration(path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    try:
        dur = float(res.stdout.strip())
        if dur > 0:
            return dur
    except ValueError:
        pass
    return 1.0


def safe_midpoint(duration: float) -> float:
    if duration <= 0.2:
        return max(0.0, duration * 0.5)
    return max(0.1, min(duration - 0.1, duration * 0.5))


def circular_hue_diff_deg(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


def analyze_clip(entry: tuple[int, Path]) -> ClipStats | None:
    day_num, path = entry
    dur = probe_duration(path)
    seek_t = safe_midpoint(dur)
    size = 32
    expected_bytes = size * size * 3

    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{seek_t:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={size}:{size}:flags=area",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
    )
    data = res.stdout
    if res.returncode != 0 or len(data) != expected_bytes:
        return None

    n_px = size * size
    sum_cos = 0.0
    sum_sin = 0.0
    sum_w = 0.0
    sum_s = 0.0
    sum_v = 0.0
    colorful_cnt = 0

    rgb_sum = 0.0
    rgb_sq_sum = 0.0
    row_luma: list[float] = [0.0] * size

    for y in range(size):
        r_luma_acc = 0.0
        row_off = y * size * 3
        for x in range(size):
            i = row_off + x * 3
            r = data[i] / 255.0
            g = data[i + 1] / 255.0
            b = data[i + 2] / 255.0

            rgb_sum += r + g + b
            rgb_sq_sum += r * r + g * g + b * b
            r_luma_acc += 0.2126 * r + 0.7152 * g + 0.0722 * b

            h, s, v = colorsys.rgb_to_hsv(r, g, b)
            sum_s += s
            sum_v += v
            if s >= 0.25 and v >= 0.18:
                colorful_cnt += 1

            w = (s ** 1.6) * (0.25 + 0.75 * v)
            if w > 0.0:
                ang = 2.0 * math.pi * h
                sum_cos += w * math.cos(ang)
                sum_sin += w * math.sin(ang)
                sum_w += w

        row_luma[y] = r_luma_acc / size

    rgb_mean = rgb_sum / (n_px * 3)
    rgb_var = max(0.0, rgb_sq_sum / (n_px * 3) - rgb_mean * rgb_mean)
    rgb_std = math.sqrt(rgb_var)

    top_luma = sum(row_luma[:3]) / 3.0
    bot_luma = sum(row_luma[-3:]) / 3.0
    mid_luma = sum(row_luma[8:24]) / 16.0
    is_letterboxed = (top_luma < 0.05 and bot_luma < 0.05 and mid_luma > 0.18)

    if sum_w > 1e-9:
        mean_ang = math.atan2(sum_sin, sum_cos)
        hue_deg = (math.degrees(mean_ang) + 360.0) % 360.0
        coherence = math.hypot(sum_cos, sum_sin) / sum_w
    else:
        hue_deg = 0.0
        coherence = 0.0

    return ClipStats(
        day_num=day_num,
        path=path,
        duration=dur,
        seek_t=seek_t,
        hue_deg=hue_deg,
        coherence=coherence,
        mean_s=sum_s / n_px,
        mean_v=sum_v / n_px,
        colorful_ratio=colorful_cnt / n_px,
        rgb_std=rgb_std,
        is_letterboxed=is_letterboxed,
    )


def target_hues_for_cols(cols: int) -> list[float]:
    if cols == 7:
        return list(DEFAULT_RAINBOW_HUES)
    if cols <= 1:
        return [0.0]
    return [i * (300.0 / (cols - 1)) for i in range(cols)]


def pick_rainbow_grid(
    clips: list[tuple[int, Path]], cols: int, rows: int
) -> list[list[ClipStats]]:
    count = cols * rows
    print(f"Scanning dominant colors across {len(clips)} clips in {MEDIA_DIR} ...")
    with ThreadPoolExecutor(max_workers=8) as ex:
        raw_results = list(ex.map(analyze_clip, clips))
    all_stats = [st for st in raw_results if st is not None]

    base_pool = [
        st
        for st in all_stats
        if (not st.is_letterboxed) and st.rgb_std >= 0.065 and st.mean_v >= 0.18
    ]

    strict_pool = [
        st
        for st in base_pool
        if st.mean_s >= 0.25
        and st.colorful_ratio >= 0.40
        and st.coherence >= 0.40
        and 0.22 <= st.mean_v <= 0.96
    ]
    pool = strict_pool
    tier_label = "strict"

    if len(pool) < count:
        relaxed_pool = [
            st
            for st in base_pool
            if st.mean_s >= 0.18
            and st.colorful_ratio >= 0.28
            and st.coherence >= 0.30
            and 0.20 <= st.mean_v <= 0.98
        ]
        pool = relaxed_pool
        tier_label = "relaxed"

    if len(pool) < count:
        pool = base_pool
        tier_label = "fallback"

    if len(pool) < count:
        raise SystemExit(
            f"Not enough valid clips to fill {cols}x{rows} grid (found {len(pool)}/{count})"
        )

    targets = target_hues_for_cols(cols)
    print(
        f"Analyzed {len(all_stats)} clips; using {len(pool)} colorful candidates "
        f"(filter={tier_label}, excluded {len(all_stats) - len(base_pool)} blank/dark/letterbox)."
    )

    # Report rough hue availability for debugging/re-tuning
    hue_counts = [
        sum(1 for st in pool if circular_hue_diff_deg(st.hue_deg, th) <= 25.0)
        for th in targets
    ]
    print(
        "Close candidates (<=25 deg) per column: "
        + ", ".join(f"{th:.0f}deg:{cnt}" for th, cnt in zip(targets, hue_counts))
    )

    # Assign rarest columns first so scarce bands get first pick of true matches
    col_order = sorted(range(cols), key=lambda c: hue_counts[c])
    used_days: set[int] = set()
    col_picks: list[list[ClipStats]] = [[] for _ in range(cols)]

    for c in col_order:
        th = targets[c]
        available = [st for st in pool if st.day_num not in used_days]
        scored: list[tuple[float, ClipStats]] = []
        for st in available:
            d_deg = circular_hue_diff_deg(st.hue_deg, th)
            score = (
                -d_deg
                + 20.0 * st.coherence
                + 18.0 * st.mean_s
                + 10.0 * st.colorful_ratio
            )
            scored.append((score, st))
        scored.sort(key=lambda item: item[0], reverse=True)
        chosen = [st for _, st in scored[:rows]]
        # Lightest at top -> richest/deepest at bottom
        chosen.sort(key=lambda st: st.mean_v, reverse=True)
        col_picks[c] = chosen
        for st in chosen:
            used_days.add(st.day_num)

    # Convert columns -> row-major grid [row][col]
    grid: list[list[ClipStats]] = [
        [col_picks[c][r] for c in range(cols)] for r in range(rows)
    ]
    print("Selected rainbow 7x4 grid (H deg, S, V):")
    hdr = "        " + "  ".join(f"Col{c + 1}({targets[c]:3.0f}°)".ljust(21) for c in range(cols))
    print(hdr)
    for r in range(rows):
        cells = [
            f"d{grid[r][c].day_num:03d}({grid[r][c].hue_deg:3.0f}°,{grid[r][c].mean_s:.2f},{grid[r][c].mean_v:.2f})".ljust(21)
            for c in range(cols)
        ]
        print(f"  Row{r + 1}: " + "  ".join(cells))
    return grid


def pick_even_grid(
    clips: list[tuple[int, Path]], cols: int, rows: int, offset: int
) -> list[list[tuple[int, Path, float]]]:
    count = cols * rows
    n = len(clips)
    if n < count:
        raise SystemExit(f"Need at least {count} clips in {MEDIA_DIR}, found {n}")
    start = offset % n
    rotated = clips[start:] + clips[:start]
    picks: list[tuple[int, Path, float]] = []
    for i in range(count):
        idx = round(i * (n - 1) / max(1, count - 1)) if count > 1 else 0
        day_num, path = rotated[idx]
        dur = probe_duration(path)
        picks.append((day_num, path, safe_midpoint(dur)))

    grid: list[list[tuple[int, Path, float]]] = [
        [picks[r * cols + c] for c in range(cols)] for r in range(rows)
    ]
    print(
        f"Selected {count} evenly spaced clips ({cols}x{rows}):"
    )
    for r in range(rows):
        row_days = [f"day_{grid[r][c][0]:03d}" for c in range(cols)]
        print(f"  Row {r + 1}: " + "  ".join(row_days))
    return grid


def build_banner(
    out_path: Path,
    mode: str,
    cols: int,
    rows: int,
    tile_w: int,
    tile_h: int,
    offset: int,
    exclude_days: set[int],
) -> None:
    count = cols * rows
    clips = collect_clips(MEDIA_DIR, exclude_days)

    flat_picks: list[tuple[int, Path, float]] = []
    if mode == "rainbow":
        grid = pick_rainbow_grid(clips, cols, rows)
        for r in range(rows):
            for c in range(cols):
                st = grid[r][c]
                flat_picks.append((st.day_num, st.path, st.seek_t))
    else:
        grid_even = pick_even_grid(clips, cols, rows, offset)
        for r in range(rows):
            for c in range(cols):
                flat_picks.append(grid_even[r][c])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_name(f".__tmp_{out_path.name}")
    if tmp_out.exists():
        tmp_out.unlink()

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        frame_paths: list[Path] = []
        for idx, (day_num, src, seek_t) in enumerate(flat_picks):
            frame_png = tmp_dir / f"tile_{idx:02d}_day_{day_num:03d}.png"
            vf = (
                f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={tile_w}:{tile_h}"
            )
            res = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{seek_t:.3f}",
                    "-i",
                    str(src),
                    "-frames:v",
                    "1",
                    "-vf",
                    vf,
                    str(frame_png),
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0 or not frame_png.exists() or frame_png.stat().st_size == 0:
                raise RuntimeError(
                    f"Failed extracting frame from day_{day_num:03d} ({src.name}): "
                    f"{res.stderr.strip()}"
                )
            frame_paths.append(frame_png)

        inputs: list[str] = []
        for fp in frame_paths:
            inputs.extend(["-i", str(fp)])

        layout_parts: list[str] = []
        for r in range(rows):
            for c in range(cols):
                layout_parts.append(f"{c * tile_w}_{r * tile_h}")

        xstack_in = "".join(f"[{i}:v]" for i in range(count))
        filt = f"{xstack_in}xstack=inputs={count}:layout={'|'.join(layout_parts)}[out]"

        res = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                *inputs,
                "-filter_complex",
                filt,
                "-map",
                "[out]",
                "-frames:v",
                "1",
                str(tmp_out),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
            tmp_out.unlink(missing_ok=True)
            raise RuntimeError(f"Failed assembling grid PNG: {res.stderr.strip()}")

    tmp_out.replace(out_path)
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"Saved banner: {out_path} ({cols * tile_w}x{rows * tile_h}, {size_mb:.2f} MB)")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build a full-bleed 16:9 Pinterest profile banner collage."
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--mode", choices=["rainbow", "even"], default="rainbow")
    parser.add_argument("--cols", type=int, default=7)
    parser.add_argument("--rows", type=int, default=4)
    parser.add_argument("--tile-w", type=int, default=320)
    parser.add_argument("--tile-h", type=int, default=315)
    parser.add_argument("--offset", type=int, default=5)
    parser.add_argument(
        "--exclude-days",
        default=DEFAULT_EXCLUDE_DAYS,
        help=(
            "Comma-separated day numbers to skip (e.g. '12,45,103'). "
            f"Default: '{DEFAULT_EXCLUDE_DAYS}'."
        ),
    )
    args = parser.parse_args()

    build_banner(
        out_path=args.out,
        mode=args.mode,
        cols=args.cols,
        rows=args.rows,
        tile_w=args.tile_w,
        tile_h=args.tile_h,
        offset=args.offset,
        exclude_days=parse_exclude_days(args.exclude_days),
    )


if __name__ == "__main__":
    main()
