#!/usr/bin/env python3
"""
FFmpeg 16:9 Full HD (1920x1080) Widescreen Renderer for Art Launch Studio.

Converts square (1080x1080) `media_1080/` loops — or native 1920x1080 backup /
manually edited 16:9 sources — into clean 1920x1080 H.264 MP4 clips and muxes the
final baked -14 LUFS audio track from `projects/<slug>/output/shorts/videos/`.

Modes:
  - crop        : upscale & center-crop 1080x1080 -> 1920x1080 (with crop_y 0..100%)
  - extend      : keep full square frame in center (x=420..1500) and extend left/right
                  wings using one of 4 styles:
                    * smear  : stretch 6px inset edge strips + directional blur
                    * solid  : smooth 2-tone edge-sampled (or custom hex) background
                    * mirror : horizontally mirrored wings + gentle blur
                    * blur   : blurred full-bleed animation background (fallback)
  - native_16x9 : use matched native 1920x1080 render from HQ_SOURCES/_backup_renders_1920x1080
  - manual      : use a user-provided custom 16:9 replacement video

Optional polish on `extend` (smear / solid / mirror):
  - edge_inset  : shave N px from left/right edges before extending (removes scan/vignette borders)
  - feather_px  : linear feathered alpha mask across left/right seams via fast PNG alphamerge
  - grain       : subtle animated film grain so extended wings blend seamlessly with drawn art

Zero third-party Python dependencies (stdlib + ffmpeg + ffprobe).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path

from project_ctx import load_project  # noqa: E402

CTX = load_project()
WORKSPACE = CTX.project_dir
DATA_DIR = CTX.data_dir
MEDIA_1080_DIR = CTX.media_1080_dir
SHORTS_VIDEOS_DIR = CTX.shorts_videos_dir
WIDESCREEN_DIR = CTX.widescreen_dir
WIDESCREEN_PLAN_PATH = CTX.widescreen_plan_path
SOURCE_INDEX_PATH = CTX.source_projects_index_path
UNIFIED_MANIFEST_PATH = CTX.manifest_path
SHUFFLE_MAPPING_PATH = CTX.mapping_path

MASK_CACHE_DIR = CTX.cache_dir / "widescreen_masks"
BG_CACHE_DIR = CTX.cache_dir / "widescreen_bgs"
PREVIEWS_CACHE_DIR = CTX.cache_dir / "widescreen_previews"
PREVIEW_VIDEOS_CACHE_DIR = CTX.cache_dir / "widescreen_preview_videos"
FX_MASK_CACHE_DIR = CTX.cache_dir / "widescreen_fx_masks"
LUTS_DIR = CTX.luts_dir

OUT_W = 1920
OUT_H = 1080
SQ = 1080

HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")

BASE_ENTRY_KEYS = (
    "mode",
    "crop_y",
    "extend_style",
    "edge_inset",
    "feather_px",
    "grain",
    "solid_color",
    "manual_path",
)

FX_DEFAULTS: dict = {
    # Mask (protects center animation; Tier 1 FX apply OUTSIDE the mask)
    "fx_mask_shape": "rect",       # "rect" | "circle"
    "fx_mask_w": 56,               # 20..100 (% of frame width)
    "fx_mask_h": 94,               # 20..100 (% of frame height)
    "fx_mask_round": 18,           # 0..100 (% corner roundness for rect)
    "fx_mask_feather": 18,         # 2..50 (% of frame height)
    "fx_mask_x": 0,                # -30..30 (% offset)
    "fx_mask_y": 0,                # -30..30 (% offset)
    # Tier 1: edge-masked FX
    "fx_edge_vdisp": 0,            # 0..60 (px vertical noisy displacement)
    "fx_edge_vdisp_anim": False,   # bool: temporal animated vs static grain
    "fx_edge_blur": 0,             # 0..40 (px gaussian blur)
    "fx_edge_vignette": 0,         # 0..100 (% opacity)
    "fx_edge_vignette_color": "#000000",
    "fx_edge_grain": 0,            # 0..30
    # Tier 2: global final FX
    "fx_bloom": 0,                 # 0..100 (% opacity)
    "fx_bloom_threshold": 68,      # 30..95 (% luma threshold)
    "fx_bloom_radius": 16,         # 4..60 (px)
    "fx_bloom_stretch": 1.0,       # 1.0..8.0 (horizontal anamorphic multiplier)
    "fx_lut": "",                  # relative path inside luts/, e.g. Cinema/foo.cube
    "fx_lut_strength": 100,        # 0..100 (%)
    "fx_global_grain": 0,          # 0..25
}

FX_ENTRY_KEYS = tuple(FX_DEFAULTS.keys())


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def make_feather_mask_png(width: int, height: int, feather_px: int, out_path: Path) -> Path:
    """
    Pure-Python 8-bit grayscale PNG mask (color_type=0) that is 255 in the middle
    and ramps linearly 0 -> 255 across `feather_px` on the left & right edges.
    Cached on disk so FFmpeg uses fast `alphamerge`.
    """
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    f = max(0, min(int(feather_px), width // 2))
    row_vals = bytearray(width)
    for x in range(width):
        if f > 0 and x < f:
            val = int(round(255.0 * (x + 0.5) / f))
        elif f > 0 and x >= width - f:
            val = int(round(255.0 * (width - x - 0.5) / f))
        else:
            val = 255
        row_vals[x] = max(0, min(255, val))

    # Build raw image scanlines (filter byte 0 + grayscale bytes), repeated height times
    single_row = b"\x00" + bytes(row_vals)
    raw_data = single_row * height
    compressed = zlib.compress(raw_data, level=6)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n"
    png += _png_chunk(b"IHDR", ihdr)
    png += _png_chunk(b"IDAT", compressed)
    png += _png_chunk(b"IEND", b"")

    tmp = out_path.with_suffix(".png.tmp")
    tmp.write_bytes(png)
    tmp.replace(out_path)
    return out_path


def parse_hex_rgb(raw: str, fallback: tuple[int, int, int] = (20, 22, 28)) -> tuple[int, int, int]:
    m = HEX_RE.match((raw or "").strip())
    if not m:
        return fallback
    hx = m.group(1)
    return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)


def make_gradient_bg_png(left_hex: str, right_hex: str, out_path: Path) -> Path:
    """Tiny 2x1 RGB PNG (left_hex, right_hex) for instant FFmpeg bicubic scaling to 1920x1080."""
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lr, lg, lb = parse_hex_rgb(left_hex)
    rr, rg, rb = parse_hex_rgb(right_hex)
    raw_data = bytes([0, lr, lg, lb, rr, rg, rb])
    ihdr = struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n"
    png += _png_chunk(b"IHDR", ihdr)
    png += _png_chunk(b"IDAT", zlib.compress(raw_data, level=9))
    png += _png_chunk(b"IEND", b"")
    tmp = out_path.with_suffix(".png.tmp")
    tmp.write_bytes(png)
    tmp.replace(out_path)
    return out_path


def probe_media(path: Path) -> dict:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels",
        "-of", "json", str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    info = {
        "duration": 0.0,
        "width": None,
        "height": None,
        "video_codec": None,
        "has_audio": False,
        "audio_codec": None,
        "fps": None,
    }
    if r.returncode != 0:
        return info
    try:
        data = json.loads(r.stdout)
        dur = (data.get("format") or {}).get("duration")
        if dur:
            info["duration"] = float(dur)
        for st in data.get("streams") or []:
            ctype = st.get("codec_type")
            if ctype == "video" and info["video_codec"] is None:
                info["video_codec"] = st.get("codec_name")
                info["width"] = int(st["width"]) if st.get("width") else None
                info["height"] = int(st["height"]) if st.get("height") else None
                info["fps"] = st.get("r_frame_rate")
            elif ctype == "audio" and not info["has_audio"]:
                info["has_audio"] = True
                info["audio_codec"] = st.get("codec_name")
    except Exception:
        pass
    return info


def sample_edge_colors(src: Path, edge_inset: int = 6, seek_t: float | None = None) -> tuple[str, str]:
    """Sample mean hex color of left and right inset vertical strips on a mid-frame."""
    if not src.exists():
        return "#14161C", "#14161C"
    if seek_t is None:
        dur = probe_media(src)["duration"] or 3.0
        seek_t = max(0.05, min(max(0.05, dur - 0.05), dur * 0.4)) if dur > 0.2 else 0.0

    size = 128
    expected = size * size * 3
    r = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{seek_t:.3f}",
            "-i", str(src),
            "-frames:v", "1",
            "-vf", f"scale={size}:{size}:force_original_aspect_ratio=increase:flags=area,crop={size}:{size}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True,
    )
    buf = r.stdout
    if r.returncode != 0 or len(buf) != expected:
        return "#14161C", "#14161C"

    inset_px = max(1, min(16, int(round(edge_inset * size / SQ))))
    strip_w = 4
    l_xs = list(range(inset_px, min(size // 4, inset_px + strip_w)))
    r_xs = list(range(max(size * 3 // 4, size - inset_px - strip_w), size - inset_px))
    if not l_xs:
        l_xs = [0, 1]
    if not r_xs:
        r_xs = [size - 2, size - 1]

    def median_hex(xs: list[int]) -> str:
        rs: list[int] = []
        gs: list[int] = []
        bs: list[int] = []
        for y in range(size):
            row_off = y * size * 3
            for x in xs:
                i = row_off + x * 3
                rs.append(buf[i])
                gs.append(buf[i + 1])
                bs.append(buf[i + 2])
        rs.sort()
        gs.sort()
        bs.sort()
        mid = len(rs) // 2
        return f"#{rs[mid]:02X}{gs[mid]:02X}{bs[mid]:02X}"

    return median_hex(l_xs), median_hex(r_xs)


def _clamp_int(val, lo: int, hi: int, default: int) -> int:
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _clamp_float(val, lo: float, hi: float, default: float, ndigits: int = 1) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    if math.isnan(f) or math.isinf(f):
        return default
    return round(max(lo, min(hi, f)), ndigits)


def _clamp_bool(val, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def resolve_lut_path(rel_lut: str) -> Path | None:
    """Safely resolve a relative .cube path strictly inside `luts/`."""
    raw = (rel_lut or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ".." in raw.split("/"):
        return None
    if not raw.lower().endswith(".cube"):
        return None
    try:
        root = LUTS_DIR.resolve()
        candidate = (root / raw).resolve()
        candidate.relative_to(root)
    except Exception:
        return None
    return candidate if candidate.is_file() else None


def list_available_luts() -> list[dict]:
    """Scan `luts/**/*.cube` and return sorted metadata list for the browser UI."""
    if not LUTS_DIR.is_dir():
        return []
    root = LUTS_DIR.resolve()
    items: list[dict] = []
    for p in sorted(root.rglob("*.cube")):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = p.relative_to(root).as_posix()
        cat = p.parent.name if p.parent != root else "Other"
        title = p.stem.replace("_", " ")
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fp:
                for _ in range(10):
                    ln = fp.readline()
                    if not ln:
                        break
                    s = ln.strip()
                    if s.upper().startswith("TITLE "):
                        raw_t = s[6:].strip().strip('"').strip()
                        if raw_t:
                            title = raw_t
                        break
        except Exception:
            pass
        items.append({
            "id": rel,
            "category": cat,
            "name": p.stem,
            "title": title,
        })
    items.sort(key=lambda x: (x["category"].lower(), x["title"].lower(), x["name"].lower()))
    return items


def extract_fx_params(entry: dict) -> dict:
    shape = str(entry.get("fx_mask_shape") or FX_DEFAULTS["fx_mask_shape"]).strip().lower()
    if shape not in ("rect", "circle"):
        shape = "rect"

    vcol = str(entry.get("fx_edge_vignette_color") or FX_DEFAULTS["fx_edge_vignette_color"]).strip()
    if HEX_RE.match(vcol):
        vcol = "#" + vcol.lstrip("#").upper()
    else:
        vcol = "#000000"

    lut_raw = str(entry.get("fx_lut") or "").strip().replace("\\", "/")
    fx_lut = lut_raw if (lut_raw and resolve_lut_path(lut_raw) is not None) else ""

    return {
        "fx_mask_shape": shape,
        "fx_mask_w": _clamp_int(entry.get("fx_mask_w", FX_DEFAULTS["fx_mask_w"]), 20, 100, FX_DEFAULTS["fx_mask_w"]),
        "fx_mask_h": _clamp_int(entry.get("fx_mask_h", FX_DEFAULTS["fx_mask_h"]), 20, 100, FX_DEFAULTS["fx_mask_h"]),
        "fx_mask_round": _clamp_int(entry.get("fx_mask_round", FX_DEFAULTS["fx_mask_round"]), 0, 100, FX_DEFAULTS["fx_mask_round"]),
        "fx_mask_feather": _clamp_int(entry.get("fx_mask_feather", FX_DEFAULTS["fx_mask_feather"]), 2, 50, FX_DEFAULTS["fx_mask_feather"]),
        "fx_mask_x": _clamp_int(entry.get("fx_mask_x", FX_DEFAULTS["fx_mask_x"]), -30, 30, FX_DEFAULTS["fx_mask_x"]),
        "fx_mask_y": _clamp_int(entry.get("fx_mask_y", FX_DEFAULTS["fx_mask_y"]), -30, 30, FX_DEFAULTS["fx_mask_y"]),
        "fx_edge_vdisp": _clamp_int(entry.get("fx_edge_vdisp", 0), 0, 60, 0),
        "fx_edge_vdisp_anim": _clamp_bool(entry.get("fx_edge_vdisp_anim", False), False),
        "fx_edge_blur": _clamp_int(entry.get("fx_edge_blur", 0), 0, 40, 0),
        "fx_edge_vignette": _clamp_int(entry.get("fx_edge_vignette", 0), 0, 100, 0),
        "fx_edge_vignette_color": vcol,
        "fx_edge_grain": _clamp_int(entry.get("fx_edge_grain", 0), 0, 30, 0),
        "fx_bloom": _clamp_int(entry.get("fx_bloom", 0), 0, 100, 0),
        "fx_bloom_threshold": _clamp_int(entry.get("fx_bloom_threshold", FX_DEFAULTS["fx_bloom_threshold"]), 30, 95, FX_DEFAULTS["fx_bloom_threshold"]),
        "fx_bloom_radius": _clamp_int(entry.get("fx_bloom_radius", FX_DEFAULTS["fx_bloom_radius"]), 4, 60, FX_DEFAULTS["fx_bloom_radius"]),
        "fx_bloom_stretch": _clamp_float(entry.get("fx_bloom_stretch", 1.0), 1.0, 8.0, 1.0, 1),
        "fx_lut": fx_lut,
        "fx_lut_strength": _clamp_int(entry.get("fx_lut_strength", FX_DEFAULTS["fx_lut_strength"]), 0, 100, FX_DEFAULTS["fx_lut_strength"]),
        "fx_global_grain": _clamp_int(entry.get("fx_global_grain", 0), 0, 25, 0),
    }


def has_any_fx(params: dict) -> bool:
    p = extract_fx_params(params) if "fx_edge_vdisp" not in params else params
    return bool(
        p.get("fx_edge_vdisp", 0) > 0
        or p.get("fx_edge_blur", 0) > 0
        or p.get("fx_edge_vignette", 0) > 0
        or p.get("fx_edge_grain", 0) > 0
        or p.get("fx_bloom", 0) > 0
        or (p.get("fx_lut") and p.get("fx_lut_strength", 0) > 0)
        or p.get("fx_global_grain", 0) > 0
    )


def make_fx_mask_png(params: dict, mw: int = 480, mh: int = 270) -> Path:
    """
    Pure-Python 8-bit grayscale SDF edge mask PNG (`0` = protected center, `255` = full edge FX).
    Cached in FX_MASK_CACHE_DIR and smoothly upscaled by FFmpeg bicubic.
    """
    fx = extract_fx_params(params)
    shape = fx["fx_mask_shape"]
    w_pct = fx["fx_mask_w"]
    h_pct = fx["fx_mask_h"]
    rnd_pct = fx["fx_mask_round"]
    f_pct = fx["fx_mask_feather"]
    ox_pct = fx["fx_mask_x"]
    oy_pct = fx["fx_mask_y"]

    key_str = f"{mw}x{mh}_{shape}_{w_pct}_{h_pct}_{rnd_pct}_{f_pct}_{ox_pct}_{oy_pct}"
    hkey = hashlib.sha1(key_str.encode("utf-8")).hexdigest()[:12]
    out_path = FX_MASK_CACHE_DIR / f"fxmask_{hkey}.png"
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cx = mw * (0.5 + ox_pct / 100.0)
    cy = mh * (0.5 + oy_pct / 100.0)
    rx = max(4.0, mw * (w_pct / 100.0) * 0.5)
    ry = max(4.0, mh * (h_pct / 100.0) * 0.5)
    f_px = max(2.0, mh * (f_pct / 100.0))
    half_f = f_px * 0.5
    inv_f = 1.0 / f_px

    raw = bytearray((mw + 1) * mh)
    pos = 0

    if shape == "rect":
        cr = min(rx, ry) * (rnd_pct / 100.0)
        bx = rx - cr
        by = ry - cr
        for y in range(mh):
            raw[pos] = 0
            pos += 1
            qy = abs((y + 0.5) - cy) - by
            qy_pos = qy if qy > 0.0 else 0.0
            for x in range(mw):
                qx = abs((x + 0.5) - cx) - bx
                if qx > 0.0:
                    if qy > 0.0:
                        dist = math.hypot(qx, qy_pos) - cr
                    else:
                        dist = qx - cr
                else:
                    dist = (qy if qy > qx else qx) - cr
                t = (dist + half_f) * inv_f
                if t <= 0.0:
                    raw[pos] = 0
                elif t >= 1.0:
                    raw[pos] = 255
                else:
                    raw[pos] = int(round((t * t * (3.0 - 2.0 * t)) * 255.0))
                pos += 1
    else:
        inv_rx = 1.0 / rx
        inv_ry = 1.0 / ry
        inv_rx2 = inv_rx * inv_rx
        inv_ry2 = inv_ry * inv_ry
        min_r = min(rx, ry)
        for y in range(mh):
            raw[pos] = 0
            pos += 1
            dy = (y + 0.5) - cy
            ny = dy * inv_ry
            ny2 = ny * ny
            gy2 = ny2 * inv_ry2
            for x in range(mw):
                dx = (x + 0.5) - cx
                nx = dx * inv_rx
                r = math.sqrt(nx * nx + ny2)
                denom = math.sqrt(nx * nx * inv_rx2 + gy2)
                dist = (r - 1.0) / denom if denom > 1e-6 else -min_r
                t = (dist + half_f) * inv_f
                if t <= 0.0:
                    raw[pos] = 0
                elif t >= 1.0:
                    raw[pos] = 255
                else:
                    raw[pos] = int(round((t * t * (3.0 - 2.0 * t)) * 255.0))
                pos += 1

    ihdr = struct.pack(">IIBBBBB", mw, mh, 8, 0, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n"
    png += _png_chunk(b"IHDR", ihdr)
    png += _png_chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
    png += _png_chunk(b"IEND", b"")

    tmp = out_path.with_suffix(".png.tmp")
    tmp.write_bytes(png)
    tmp.replace(out_path)
    return out_path


def _escape_ffmpeg_filter_path(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def append_post_fx_filters(
    in_label: str,
    params: dict,
    out_w: int,
    out_h: int,
    fps: int,
    is_still: bool,
    add_static_png_fn,
) -> tuple[str, str]:
    """
    Append Tier 1 (edge-masked: vertical noisy displacement, blur, vignette, grain)
    and Tier 2 (global: horizontal anamorphic bloom, 3D LUT, grain) filters after
    base label `in_label` (which is already scaled to `out_w x out_h`).
    Returns `(filter_suffix, output_label)`.
    """
    fx = extract_fx_params(params)
    if not has_any_fx(fx):
        return "", in_label

    parts: list[str] = []
    cur = in_label
    scale_f = out_w / float(OUT_W)

    has_t1_comp = fx["fx_edge_vdisp"] > 0 or fx["fx_edge_blur"] > 0 or fx["fx_edge_grain"] > 0
    has_t1_vig = fx["fx_edge_vignette"] > 0

    if has_t1_comp or has_t1_vig:
        mask_png = make_fx_mask_png(fx)
        mask_idx = add_static_png_fn(mask_png)
        if has_t1_comp and has_t1_vig:
            parts.append(
                f"[{mask_idx}:v]scale={out_w}:{out_h}:flags=bicubic,format=gray,split=2[fx_msk_a][fx_msk_v]"
            )
            msk_a_lbl = "fx_msk_a"
            msk_v_lbl = "fx_msk_v"
        elif has_t1_comp:
            parts.append(f"[{mask_idx}:v]scale={out_w}:{out_h}:flags=bicubic,format=gray[fx_msk_a]")
            msk_a_lbl = "fx_msk_a"
            msk_v_lbl = ""
        else:
            parts.append(f"[{mask_idx}:v]scale={out_w}:{out_h}:flags=bicubic,format=gray[fx_msk_v]")
            msk_a_lbl = ""
            msk_v_lbl = "fx_msk_v"

        if has_t1_comp:
            parts.append(f"[{cur}]split=2[fx_t1_keep][fx_t1_fx]")
            fx_lbl = "fx_t1_fx"

            if fx["fx_edge_vdisp"] > 0:
                amp = max(1, min(100, int(round(fx["fx_edge_vdisp"] * scale_f))))
                d_flags = "t+u" if (fx["fx_edge_vdisp_anim"] and not is_still) else "u"
                parts.append(
                    f"color=c=black:s={out_w}x{out_h}:r={fps},format=gray,lut=y=128,format=gbrp[fx_xm]"
                )
                parts.append(
                    f"color=c=black:s={out_w}x{out_h}:r={fps},format=gray,lut=y=128,"
                    f"noise=c0s={amp}:c0f={d_flags}:c0_seed=42,format=gbrp[fx_ym]"
                )
                parts.append(f"[{fx_lbl}]format=gbrp[fx_dsrc]")
                parts.append(f"[fx_dsrc][fx_xm][fx_ym]displace=edge=mirror,format=rgba[fx_t1_d]")
                fx_lbl = "fx_t1_d"

            chain: list[str] = []
            if fx["fx_edge_blur"] > 0:
                sigma = max(0.3, fx["fx_edge_blur"] * scale_f)
                chain.append("format=gbrp")
                chain.append(f"gblur=sigma={sigma:.2f}")
            if fx["fx_edge_grain"] > 0:
                eg_flags = "u" if is_still else "t+u"
                chain.append(f"noise=alls={fx['fx_edge_grain']}:allf={eg_flags}")
            chain.append("format=rgba")
            parts.append(f"[{fx_lbl}]{','.join(chain)}[fx_t1_fxa]")
            parts.append(f"[fx_t1_fxa][{msk_a_lbl}]alphamerge[fx_t1_masked]")
            parts.append(f"[fx_t1_keep]format=rgba[fx_t1_base]")
            parts.append(f"[fx_t1_base][fx_t1_masked]overlay=0:0:format=auto:shortest=1[fx_t1_done]")
            cur = "fx_t1_done"

        if has_t1_vig:
            v_op = fx["fx_edge_vignette"] / 100.0
            v_hex = fx["fx_edge_vignette_color"]
            parts.append(f"color=c={v_hex}:s={out_w}x{out_h}:r={fps},format=rgba[fx_vig_col]")
            parts.append(f"[{msk_v_lbl}]lut=y='clip(round(val*{v_op:.4f}),0,255)'[fx_vig_a]")
            parts.append(f"[fx_vig_col][fx_vig_a]alphamerge[fx_vig_rgba]")
            parts.append(f"[{cur}]format=rgba[fx_vig_base]")
            parts.append(f"[fx_vig_base][fx_vig_rgba]overlay=0:0:format=auto:shortest=1[fx_vig_done]")
            cur = "fx_vig_done"

    if fx["fx_bloom"] > 0:
        thr = max(1, min(250, int(round(fx["fx_bloom_threshold"] * 255 / 100.0))))
        denom = max(1, 255 - thr)
        bw = max(64, (out_w // 2) & ~1)
        bh = max(36, (out_h // 2) & ~1)
        sigma_v = max(0.5, fx["fx_bloom_radius"] * scale_f * 0.5)
        sigma_h = max(0.5, fx["fx_bloom_radius"] * fx["fx_bloom_stretch"] * scale_f * 0.5)
        b_op = fx["fx_bloom"] / 100.0
        parts.append(f"[{cur}]format=gbrp,split=2[fx_bl_base][fx_bl_src]")
        parts.append(
            f"[fx_bl_src]lutrgb=r='clip((val-{thr})*255/{denom},0,255)'"
            f":g='clip((val-{thr})*255/{denom},0,255)'"
            f":b='clip((val-{thr})*255/{denom},0,255)',"
            f"scale={bw}:{bh}:flags=bilinear,"
            f"gblur=sigma={sigma_h:.2f}:sigmaV={sigma_v:.2f},"
            f"scale={out_w}:{out_h}:flags=bicubic,format=gbrp[fx_bl_glow]"
        )
        parts.append(
            f"[fx_bl_base][fx_bl_glow]blend=all_mode=screen:all_opacity={b_op:.3f}[fx_bl_done]"
        )
        cur = "fx_bl_done"

    if fx["fx_lut"] and fx["fx_lut_strength"] > 0:
        lut_path = resolve_lut_path(fx["fx_lut"])
        if lut_path is not None:
            esc_lut = _escape_ffmpeg_filter_path(lut_path)
            if fx["fx_lut_strength"] >= 100:
                parts.append(
                    f"[{cur}]format=gbrp,lut3d=file='{esc_lut}':interp=tetrahedral[fx_lut_done]"
                )
            else:
                l_op = fx["fx_lut_strength"] / 100.0
                parts.append(f"[{cur}]format=gbrp,split=2[fx_lut_orig][fx_lut_in]")
                parts.append(
                    f"[fx_lut_in]lut3d=file='{esc_lut}':interp=tetrahedral,format=gbrp[fx_lut_out]"
                )
                parts.append(
                    f"[fx_lut_out][fx_lut_orig]blend=all_mode=normal:all_opacity={l_op:.3f}[fx_lut_done]"
                )
            cur = "fx_lut_done"

    if fx["fx_global_grain"] > 0:
        gg_flags = "u" if is_still else "t+u"
        parts.append(f"[{cur}]noise=alls={fx['fx_global_grain']}:allf={gg_flags}[fx_gg_done]")
        cur = "fx_gg_done"

    parts.append(f"[{cur}]setsar=1,format=yuv420p[vout]")
    return ";" + ";".join(parts), "vout"


def clamp_params(entry: dict) -> dict:
    mode = str(entry.get("mode") or "extend").strip().lower()
    if mode not in ("crop", "extend", "native_16x9", "manual"):
        mode = "extend"
    extend_style = str(entry.get("extend_style") or "smear").strip().lower()
    if extend_style not in ("smear", "solid", "mirror", "blur"):
        extend_style = "smear"

    try:
        crop_y = int(round(float(entry.get("crop_y", 50))))
    except (TypeError, ValueError):
        crop_y = 50
    crop_y = max(0, min(100, crop_y))

    try:
        edge_inset = int(round(float(entry.get("edge_inset", 6))))
    except (TypeError, ValueError):
        edge_inset = 6
    edge_inset = max(0, min(60, edge_inset))
    edge_inset = (edge_inset // 2) * 2  # keep even for clean yuv420p dimensions

    try:
        feather_px = int(round(float(entry.get("feather_px", 24))))
    except (TypeError, ValueError):
        feather_px = 24
    feather_px = max(0, min(120, feather_px))

    try:
        grain = int(round(float(entry.get("grain", 4))))
    except (TypeError, ValueError):
        grain = 4
    grain = max(0, min(15, grain))

    solid_color = str(entry.get("solid_color") or "").strip()
    if solid_color and not HEX_RE.match(solid_color):
        solid_color = ""
    elif solid_color and not solid_color.startswith("#"):
        solid_color = "#" + solid_color.upper()
    elif solid_color:
        solid_color = solid_color.upper()

    manual_path = str(entry.get("manual_path") or "").strip()
    out = {
        "mode": mode,
        "crop_y": crop_y,
        "extend_style": extend_style,
        "edge_inset": edge_inset,
        "feather_px": feather_px,
        "grain": grain,
        "solid_color": solid_color,
        "manual_path": manual_path,
    }
    out.update(extract_fx_params(entry))
    return out


def resolve_shorts_video(iid: str, date_str: str = "") -> Path | None:
    if date_str:
        exact = SHORTS_VIDEOS_DIR / f"{iid}_{date_str}.mp4"
        if exact.is_file():
            return exact
    matches = sorted(SHORTS_VIDEOS_DIR.glob(f"{iid}_*.mp4"))
    return matches[0] if matches else None


def resolve_raw_video(iid: str, day_info: dict | None = None) -> Path | None:
    if day_info and day_info.get("raw_rel"):
        p = WORKSPACE / day_info["raw_rel"]
        if p.is_file():
            return p
    if day_info and day_info.get("dst_rel"):
        p = WORKSPACE / day_info["dst_rel"]
        if p.is_file():
            return p
    matches = sorted(
        p for p in MEDIA_1080_DIR.glob(f"{iid}_*")
        if p.is_file() and not p.name.startswith(".")
    )
    return matches[0] if matches else None


def resolve_effective_video_src(iid: str, params: dict, day_info: dict) -> Path:
    mode = params["mode"]
    if mode == "manual":
        mp_raw = params.get("manual_path") or ""
        if not mp_raw:
            raise FileNotFoundError(f"Manual 16:9 file is not selected for {iid}")
        mp = Path(mp_raw)
        if not mp.is_absolute():
            mp = (WORKSPACE / mp).resolve()
        if not mp.is_file():
            raise FileNotFoundError(f"Manual 16:9 file not found: {mp}")
        return mp

    if mode == "native_16x9":
        nk = day_info.get("native_16x9") or {}
        rel = nk.get("rel_path") or ""
        if rel:
            p = (WORKSPACE / rel).resolve()
            if p.is_file():
                return p
        raise FileNotFoundError(f"No native 1920x1080 backup render linked for {iid}")

    raw_p = resolve_raw_video(iid, day_info)
    if not raw_p:
        raise FileNotFoundError(f"Raw media_1080 video not found for {iid}")
    return raw_p


def _safe_mtime(path: Path | None) -> float:
    if not path or not path.exists():
        return 0.0
    try:
        return round(path.stat().st_mtime, 2)
    except Exception:
        return 0.0


def compute_render_signature(iid: str, day_info: dict, entry: dict) -> str:
    params = clamp_params(entry)
    raw_p = resolve_raw_video(iid, day_info)
    short_p = resolve_shorts_video(iid, day_info.get("date", ""))
    manual_p: Path | None = None
    if params["mode"] == "manual" and params["manual_path"]:
        mp = Path(params["manual_path"])
        manual_p = mp if mp.is_absolute() else (WORKSPACE / mp)
    nk_p: Path | None = None
    nk_rel = (day_info.get("native_16x9") or {}).get("rel_path") or ""
    if params["mode"] == "native_16x9" and nk_rel:
        nk_p = WORKSPACE / nk_rel

    base_params = {k: params[k] for k in BASE_ENTRY_KEYS}
    sig_payload: dict = {
        "v": 1,
        "params": base_params,
        "raw_mtime": _safe_mtime(raw_p),
        "short_mtime": _safe_mtime(short_p),
        "manual_mtime": _safe_mtime(manual_p),
        "nk_mtime": _safe_mtime(nk_p),
    }
    if has_any_fx(params):
        fx_p = extract_fx_params(params)
        sig_payload["fx_v"] = 2
        sig_payload["fx"] = fx_p
        if fx_p["fx_lut"] and fx_p["fx_lut_strength"] > 0:
            lut_p = resolve_lut_path(fx_p["fx_lut"])
            sig_payload["lut_mtime"] = _safe_mtime(lut_p)
    blob = json.dumps(sig_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:16]


def build_widescreen_filter(
    params: dict,
    video_src: Path,
    audio_input_count: int = 0,
    preview: bool = False,
    seek_t: float | None = None,
    edge_hint: dict | None = None,
) -> tuple[list[str], str]:
    """
    Build extra FFmpeg `-i` args (for cached PNG mask / gradient bg) and the
    `-filter_complex` graph producing `[vout]` at exact 1920x1080 (or 960x540 if preview=True).

    Input index 0 is always the video source.
    Input indices 1..audio_input_count are reserved for optional audio input(s).
    Extra static PNG inputs start at index `1 + audio_input_count`.
    """
    p = clamp_params(params)
    mode = p["mode"]
    crop_y = p["crop_y"]
    style = p["extend_style"]
    edge_inset = p["edge_inset"]
    feather_px = p["feather_px"]
    grain = p["grain"]
    solid_color = p["solid_color"]

    extra_inputs: list[str] = []
    next_idx = 1 + audio_input_count

    def add_static_png(png_path: Path) -> int:
        nonlocal next_idx
        if preview:
            extra_inputs.extend(["-i", str(png_path)])
        else:
            extra_inputs.extend(["-loop", "1", "-i", str(png_path)])
        idx = next_idx
        next_idx += 1
        return idx

    def finalize_fg(fg_str: str) -> tuple[list[str], str]:
        if not has_any_fx(p):
            return extra_inputs, fg_str
        fx_w, fx_h = (960, 540) if preview else (OUT_W, OUT_H)
        fx_fps = 1 if preview else 30
        base_fg = fg_str[:-6] + "[fx_in]" if fg_str.endswith("[vout]") else fg_str
        fx_suffix, _ = append_post_fx_filters(
            "fx_in", p, fx_w, fx_h, fx_fps, is_still=preview, add_static_png_fn=add_static_png
        )
        return extra_inputs, base_fg + fx_suffix

    post_scale = ",scale=960:540:flags=lanczos" if preview else ""

    if mode == "crop":
        y_px = int(round((1920 - 1080) * crop_y / 100.0))
        y_px = max(0, min(840, y_px))
        fg = (
            f"[0:v]scale=1920:1920:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1920:1080:0:{y_px},setsar=1,format=yuv420p{post_scale}[vout]"
        )
        return finalize_fg(fg)

    if mode in ("native_16x9", "manual"):
        fg = (
            f"[0:v]scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p{post_scale}[vout]"
        )
        return finalize_fg(fg)

    # mode == "extend"
    core_w = SQ - 2 * edge_inset
    wing_w = (OUT_W - core_w) // 2  # = 420 + edge_inset (always integer since edge_inset is even)
    half_w = OUT_W // 2  # 960

    norm_sq = (
        f"[0:v]scale={SQ}:{SQ}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={SQ}:{SQ},setsar=1,format=rgba"
    )

    if style == "blur":
        fg = (
            f"{norm_sq},split=2[bg_src][fg_src];"
            f"[bg_src]scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1920:1080,gblur=sigma=32,eq=brightness=-0.08:saturation=0.92,format=rgba[bg];"
            f"[bg][fg_src]overlay=420:0:format=auto:shortest=1,setsar=1,format=yuv420p{post_scale}[vout]"
        )
        return finalize_fg(fg)

    noise_f = f",noise=alls={grain}:allf=t" if grain > 0 and not preview else ""

    if style == "solid":
        if solid_color:
            l_hex = r_hex = solid_color
        elif seek_t is None and edge_hint and edge_hint.get("left_hex") and edge_hint.get("right_hex"):
            l_hex, r_hex = edge_hint["left_hex"], edge_hint["right_hex"]
        else:
            l_hex, r_hex = sample_edge_colors(video_src, edge_inset=edge_inset, seek_t=seek_t)
        bg_key = f"{l_hex.lstrip('#')}_{r_hex.lstrip('#')}"
        bg_png = make_gradient_bg_png(l_hex, r_hex, BG_CACHE_DIR / f"grad_{bg_key}.png")
        bg_idx = add_static_png(bg_png)

        if feather_px > 0:
            mask_png = make_feather_mask_png(
                core_w, SQ, feather_px, MASK_CACHE_DIR / f"mask_{core_w}x{SQ}_f{feather_px}.png"
            )
            mask_idx = add_static_png(mask_png)
            fg = (
                f"{norm_sq},crop={core_w}:{SQ}:{edge_inset}:0[core_rgb];"
                f"[{mask_idx}:v]format=gray[msk];"
                f"[core_rgb][msk]alphamerge[core_a];"
                f"[{bg_idx}:v]scale={OUT_W}:{OUT_H}:flags=bicubic{noise_f},format=rgba[bg];"
                f"[bg][core_a]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p{post_scale}[vout]"
            )
        else:
            fg = (
                f"{norm_sq},crop={core_w}:{SQ}:{edge_inset}:0[core];"
                f"[{bg_idx}:v]scale={OUT_W}:{OUT_H}:flags=bicubic{noise_f},format=rgba[bg];"
                f"[bg][core]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p{post_scale}[vout]"
            )
        return finalize_fg(fg)

    if style == "smear":
        strip_w = 6
        r_x = SQ - edge_inset - strip_w
        if feather_px > 0:
            # Build full 1920x1080 stretched wing base so feathered center edges blend directly into stretched colors
            mask_png = make_feather_mask_png(
                core_w, SQ, feather_px, MASK_CACHE_DIR / f"mask_{core_w}x{SQ}_f{feather_px}.png"
            )
            mask_idx = add_static_png(mask_png)
            fg = (
                f"{norm_sq},split=3[s_l][s_c][s_r];"
                f"[s_l]crop={strip_w}:{SQ}:{edge_inset}:0,scale={half_w}:{OUT_H}:flags=bicubic,"
                f"gblur=sigma=8:sigmaV=0.5[lw];"
                f"[s_r]crop={strip_w}:{SQ}:{r_x}:0,scale={half_w}:{OUT_H}:flags=bicubic,"
                f"gblur=sigma=8:sigmaV=0.5[rw];"
                f"[lw][rw]hstack=inputs=2{noise_f},format=rgba[bg];"
                f"[s_c]crop={core_w}:{SQ}:{edge_inset}:0[core_rgb];"
                f"[{mask_idx}:v]format=gray[msk];"
                f"[core_rgb][msk]alphamerge[core_a];"
                f"[bg][core_a]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p{post_scale}[vout]"
            )
        else:
            fg = (
                f"{norm_sq},split=3[s_l][s_c][s_r];"
                f"[s_l]crop={strip_w}:{SQ}:{edge_inset}:0,scale={wing_w}:{OUT_H}:flags=bicubic,"
                f"gblur=sigma=8:sigmaV=0.5{noise_f}[lw];"
                f"[s_r]crop={strip_w}:{SQ}:{r_x}:0,scale={wing_w}:{OUT_H}:flags=bicubic,"
                f"gblur=sigma=8:sigmaV=0.5{noise_f}[rw];"
                f"[s_c]crop={core_w}:{SQ}:{edge_inset}:0[core];"
                f"[lw][core][rw]hstack=inputs=3,setsar=1,format=yuv420p{post_scale}[vout]"
            )
        return finalize_fg(fg)

    # style == "mirror" (exact 1:1 un-stretched horizontal flip aligned at both seams)
    mir_src_w = min(wing_w, core_w)
    r_mir_x = SQ - edge_inset - mir_src_w
    lw_scale = f",scale={wing_w}:{OUT_H}:flags=bicubic" if mir_src_w != wing_w else ""
    rw_scale = f",scale={wing_w}:{OUT_H}:flags=bicubic" if mir_src_w != wing_w else ""
    if feather_px > 0:
        # Build exact 1:1 un-stretched [lw][core_bg][rw] base (1920x1080) with subtle seam blur
        # on the mirrored wings, then overlay sharp feathered core so edges melt cleanly without distortion.
        mask_png = make_feather_mask_png(
            core_w, SQ, feather_px, MASK_CACHE_DIR / f"mask_{core_w}x{SQ}_f{feather_px}.png"
        )
        mask_idx = add_static_png(mask_png)
        fg = (
            f"{norm_sq},split=4[s_l][s_cb][s_cf][s_r];"
            f"[s_l]crop={mir_src_w}:{SQ}:{edge_inset}:0,hflip{lw_scale},gblur=sigma=2.0{noise_f}[lw];"
            f"[s_r]crop={mir_src_w}:{SQ}:{r_mir_x}:0,hflip{rw_scale},gblur=sigma=2.0{noise_f}[rw];"
            f"[s_cb]crop={core_w}:{SQ}:{edge_inset}:0,gblur=sigma=2.0[cb];"
            f"[lw][cb][rw]hstack=inputs=3,format=rgba[bg];"
            f"[s_cf]crop={core_w}:{SQ}:{edge_inset}:0[core_rgb];"
            f"[{mask_idx}:v]format=gray[msk];"
            f"[core_rgb][msk]alphamerge[core_a];"
            f"[bg][core_a]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p{post_scale}[vout]"
        )
    else:
        fg = (
            f"{norm_sq},split=3[s_l][s_c][s_r];"
            f"[s_l]crop={mir_src_w}:{SQ}:{edge_inset}:0,hflip{lw_scale},gblur=sigma=2.0{noise_f}[lw];"
            f"[s_r]crop={mir_src_w}:{SQ}:{r_mir_x}:0,hflip{rw_scale},gblur=sigma=2.0{noise_f}[rw];"
            f"[s_c]crop={core_w}:{SQ}:{edge_inset}:0[core];"
            f"[lw][core][rw]hstack=inputs=3,setsar=1,format=yuv420p{post_scale}[vout]"
        )
    return finalize_fg(fg)


def build_quarter_preview_filter(
    params: dict,
    video_src: Path,
    edge_hint: dict | None = None,
) -> tuple[list[str], str]:
    """
    Quarter-resolution (480x270) filtergraph mirroring `build_widescreen_filter`
    for ultra-fast animated looping previews (~0.2-0.6s per clip).
    Skips film grain and uses bilinear scaling for speed.
    """
    p = clamp_params(params)
    mode = p["mode"]
    crop_y = p["crop_y"]
    style = p["extend_style"]
    edge_inset = p["edge_inset"]
    feather_px = p["feather_px"]
    solid_color = p["solid_color"]

    qw, qh, qsq, qhalf = 480, 270, 270, 240
    extra_inputs: list[str] = []
    next_idx = 1

    def add_static_png(png_path: Path) -> int:
        nonlocal next_idx
        extra_inputs.extend(["-loop", "1", "-i", str(png_path)])
        idx = next_idx
        next_idx += 1
        return idx

    def finalize_q(fg_str: str) -> tuple[list[str], str]:
        if not has_any_fx(p):
            return extra_inputs, fg_str
        base_fg = fg_str[:-6] + "[fx_in]" if fg_str.endswith("[vout]") else fg_str
        fx_suffix, _ = append_post_fx_filters(
            "fx_in", p, qw, qh, 15, is_still=False, add_static_png_fn=add_static_png
        )
        return extra_inputs, base_fg + fx_suffix

    if mode == "crop":
        y_q = int(round((qw - qh) * crop_y / 100.0))
        y_q = max(0, min(qw - qh, y_q))
        fg = (
            f"[0:v]scale={qw}:{qw}:force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={qw}:{qh}:0:{y_q},setsar=1,format=yuv420p[vout]"
        )
        return finalize_q(fg)

    if mode in ("native_16x9", "manual"):
        fg = (
            f"[0:v]scale={qw}:{qh}:force_original_aspect_ratio=decrease:flags=bilinear,"
            f"pad={qw}:{qh}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,format=yuv420p[vout]"
        )
        return finalize_q(fg)

    inset_q = max(0, min(16, int(round(edge_inset / 4.0))))
    core_w = qsq - 2 * inset_q  # always even
    wing_w = (qw - core_w) // 2  # = 105 + inset_q
    feather_q = 0 if feather_px <= 0 else max(2, min(32, int(round(feather_px / 4.0))))

    norm_sq = (
        f"[0:v]scale={qsq}:{qsq}:force_original_aspect_ratio=increase:flags=bilinear,"
        f"crop={qsq}:{qsq},setsar=1,format=rgba"
    )

    if style == "blur":
        fg = (
            f"{norm_sq},split=2[bg_src][fg_src];"
            f"[bg_src]scale={qw}:{qh}:force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={qw}:{qh},gblur=sigma=8,eq=brightness=-0.08:saturation=0.92,format=rgba[bg];"
            f"[bg][fg_src]overlay=105:0:format=auto:shortest=1,setsar=1,format=yuv420p[vout]"
        )
        return finalize_q(fg)

    if style == "solid":
        if solid_color:
            l_hex = r_hex = solid_color
        elif edge_hint and edge_hint.get("left_hex") and edge_hint.get("right_hex"):
            l_hex, r_hex = edge_hint["left_hex"], edge_hint["right_hex"]
        else:
            l_hex, r_hex = sample_edge_colors(video_src, edge_inset=edge_inset)
        bg_key = f"{l_hex.lstrip('#')}_{r_hex.lstrip('#')}"
        bg_png = make_gradient_bg_png(l_hex, r_hex, BG_CACHE_DIR / f"grad_{bg_key}.png")
        bg_idx = add_static_png(bg_png)
        if feather_q > 0:
            mask_png = make_feather_mask_png(
                core_w, qh, feather_q, MASK_CACHE_DIR / f"mask_{core_w}x{qh}_f{feather_q}.png"
            )
            mask_idx = add_static_png(mask_png)
            fg = (
                f"{norm_sq},crop={core_w}:{qh}:{inset_q}:0[core_rgb];"
                f"[{mask_idx}:v]format=gray[msk];"
                f"[core_rgb][msk]alphamerge[core_a];"
                f"[{bg_idx}:v]scale={qw}:{qh}:flags=bilinear,format=rgba[bg];"
                f"[bg][core_a]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p[vout]"
            )
        else:
            fg = (
                f"{norm_sq},crop={core_w}:{qh}:{inset_q}:0[core];"
                f"[{bg_idx}:v]scale={qw}:{qh}:flags=bilinear,format=rgba[bg];"
                f"[bg][core]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p[vout]"
            )
        return finalize_q(fg)

    if style == "smear":
        strip_w = 2
        r_x = qsq - inset_q - strip_w
        if feather_q > 0:
            mask_png = make_feather_mask_png(
                core_w, qh, feather_q, MASK_CACHE_DIR / f"mask_{core_w}x{qh}_f{feather_q}.png"
            )
            mask_idx = add_static_png(mask_png)
            fg = (
                f"{norm_sq},split=3[s_l][s_c][s_r];"
                f"[s_l]crop={strip_w}:{qh}:{inset_q}:0,scale={qhalf}:{qh}:flags=bilinear,"
                f"gblur=sigma=2.0:sigmaV=0.25[lw];"
                f"[s_r]crop={strip_w}:{qh}:{r_x}:0,scale={qhalf}:{qh}:flags=bilinear,"
                f"gblur=sigma=2.0:sigmaV=0.25[rw];"
                f"[lw][rw]hstack=inputs=2,format=rgba[bg];"
                f"[s_c]crop={core_w}:{qh}:{inset_q}:0[core_rgb];"
                f"[{mask_idx}:v]format=gray[msk];"
                f"[core_rgb][msk]alphamerge[core_a];"
                f"[bg][core_a]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p[vout]"
            )
        else:
            fg = (
                f"{norm_sq},split=3[s_l][s_c][s_r];"
                f"[s_l]crop={strip_w}:{qh}:{inset_q}:0,scale={wing_w}:{qh}:flags=bilinear,"
                f"gblur=sigma=2.0:sigmaV=0.25[lw];"
                f"[s_r]crop={strip_w}:{qh}:{r_x}:0,scale={wing_w}:{qh}:flags=bilinear,"
                f"gblur=sigma=2.0:sigmaV=0.25[rw];"
                f"[s_c]crop={core_w}:{qh}:{inset_q}:0[core];"
                f"[lw][core][rw]hstack=inputs=3,setsar=1,format=yuv420p[vout]"
            )
        return finalize_q(fg)

    # style == "mirror" (un-stretched 1:1 flip)
    mir_src_w = min(wing_w, core_w)
    r_mir_x = qsq - inset_q - mir_src_w
    lw_scale = f",scale={wing_w}:{qh}:flags=bilinear" if mir_src_w != wing_w else ""
    rw_scale = f",scale={wing_w}:{qh}:flags=bilinear" if mir_src_w != wing_w else ""
    if feather_q > 0:
        mask_png = make_feather_mask_png(
            core_w, qh, feather_q, MASK_CACHE_DIR / f"mask_{core_w}x{qh}_f{feather_q}.png"
        )
        mask_idx = add_static_png(mask_png)
        fg = (
            f"{norm_sq},split=4[s_l][s_cb][s_cf][s_r];"
            f"[s_l]crop={mir_src_w}:{qh}:{inset_q}:0,hflip{lw_scale},gblur=sigma=0.6[lw];"
            f"[s_r]crop={mir_src_w}:{qh}:{r_mir_x}:0,hflip{rw_scale},gblur=sigma=0.6[rw];"
            f"[s_cb]crop={core_w}:{qh}:{inset_q}:0,gblur=sigma=0.6[cb];"
            f"[lw][cb][rw]hstack=inputs=3,format=rgba[bg];"
            f"[s_cf]crop={core_w}:{qh}:{inset_q}:0[core_rgb];"
            f"[{mask_idx}:v]format=gray[msk];"
            f"[core_rgb][msk]alphamerge[core_a];"
            f"[bg][core_a]overlay={wing_w}:0:format=auto:shortest=1,setsar=1,format=yuv420p[vout]"
        )
    else:
        fg = (
            f"{norm_sq},split=3[s_l][s_c][s_r];"
            f"[s_l]crop={mir_src_w}:{qh}:{inset_q}:0,hflip{lw_scale},gblur=sigma=0.6[lw];"
            f"[s_r]crop={mir_src_w}:{qh}:{r_mir_x}:0,hflip{rw_scale},gblur=sigma=0.6[rw];"
            f"[s_c]crop={core_w}:{qh}:{inset_q}:0[core];"
            f"[lw][core][rw]hstack=inputs=3,setsar=1,format=yuv420p[vout]"
        )
    return finalize_q(fg)


def render_preview_video(iid: str, params: dict, day_info: dict, fx_bypass: bool = False) -> Path:
    """
    Render & cache a fast quarter-resolution (480x270, 15 fps, silent) animated
    MP4 preview of a single native loop so the artist can inspect motion/framing/FX.
    """
    p = clamp_params(params)
    if fx_bypass:
        p.update(FX_DEFAULTS)
    video_src = resolve_effective_video_src(iid, p, day_info)
    v_meta = probe_media(video_src)
    dur = v_meta["duration"] or 3.0

    key_params = {k: v for k, v in p.items() if k != "grain"}
    if not has_any_fx(p):
        for fk in FX_ENTRY_KEYS:
            key_params.pop(fk, None)
    lut_mtime = _safe_mtime(resolve_lut_path(p["fx_lut"])) if (has_any_fx(p) and p["fx_lut"]) else 0.0

    key_data = {
        "v": "q480_15_fx3",
        "iid": iid,
        "params": key_params,
        "src": str(video_src),
        "mtime": _safe_mtime(video_src),
        "lut_mtime": lut_mtime,
    }
    key = hashlib.sha1(json.dumps(key_data, sort_keys=True).encode("utf-8")).hexdigest()[:14]
    PREVIEW_VIDEOS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_mp4 = PREVIEW_VIDEOS_CACHE_DIR / f"{iid}_{key}.mp4"
    if out_mp4.exists() and out_mp4.stat().st_size > 0:
        return out_mp4

    extra_inputs, fg = build_quarter_preview_filter(
        p, video_src, edge_hint=day_info.get("edge_hint")
    )
    tmp_mp4 = PREVIEW_VIDEOS_CACHE_DIR / f".__tmp_{iid}_{key}_{os.getpid()}_{threading.get_ident()}.mp4"
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(video_src),
        *extra_inputs,
        "-filter_complex", fg,
        "-map", "[vout]",
        "-t", f"{dur:.6f}",
        "-r", "15",
        "-an",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "28",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(tmp_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not tmp_mp4.exists():
        tmp_mp4.unlink(missing_ok=True)
        raise RuntimeError(f"Preview video render failed for {iid}: {res.stderr.strip()}")
    tmp_mp4.replace(out_mp4)
    return out_mp4


def render_preview_frame(iid: str, params: dict, day_info: dict, fx_bypass: bool = False) -> Path:
    """Render & cache a fast 960x540 JPEG preview frame using the exact filtergraph."""
    p = clamp_params(params)
    if fx_bypass:
        p.update(FX_DEFAULTS)
    video_src = resolve_effective_video_src(iid, p, day_info)
    v_meta = probe_media(video_src)
    dur = v_meta["duration"] or 3.0
    seek_t = max(0.05, min(max(0.05, dur - 0.05), min(dur * 0.4, 1.5))) if dur > 0.2 else 0.0

    key_params = dict(p)
    if not has_any_fx(p):
        for fk in FX_ENTRY_KEYS:
            key_params.pop(fk, None)
    lut_mtime = _safe_mtime(resolve_lut_path(p["fx_lut"])) if (has_any_fx(p) and p["fx_lut"]) else 0.0

    key_data = {
        "v": "f960_fx3",
        "iid": iid,
        "params": key_params,
        "src": str(video_src),
        "mtime": _safe_mtime(video_src),
        "lut_mtime": lut_mtime,
    }
    key = hashlib.sha1(json.dumps(key_data, sort_keys=True).encode("utf-8")).hexdigest()[:14]
    PREVIEWS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_jpg = PREVIEWS_CACHE_DIR / f"{iid}_{key}.jpg"
    if out_jpg.exists() and out_jpg.stat().st_size > 0:
        return out_jpg

    extra_inputs, fg = build_widescreen_filter(
        p, video_src, audio_input_count=0, preview=True, seek_t=seek_t, edge_hint=day_info.get("edge_hint")
    )
    tmp_jpg = out_jpg.with_name(f".__tmp_{out_jpg.name}")
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-ss", f"{seek_t:.3f}",
        "-i", str(video_src),
        *extra_inputs,
        "-filter_complex", fg,
        "-map", "[vout]",
        "-frames:v", "1",
        "-q:v", "3",
        str(tmp_jpg),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not tmp_jpg.exists():
        tmp_jpg.unlink(missing_ok=True)
        raise RuntimeError(f"Preview render failed for {iid}: {res.stderr.strip()}")
    tmp_jpg.replace(out_jpg)
    return out_jpg


def render_day_widescreen(
    iid: str,
    entry: dict,
    day_info: dict,
    out_dir: Path | None = None,
) -> dict:
    """
    Render a full 1920x1080 30fps H.264 MP4 for `iid` into `output/widescreen_16x9/`
    and stitch the exact baked audio track from `projects/<slug>/output/shorts/videos/`.
    """
    p = clamp_params(entry)
    video_src = resolve_effective_video_src(iid, p, day_info)
    date_str = str(day_info.get("date") or "")
    short_p = resolve_shorts_video(iid, date_str)

    v_meta = probe_media(video_src)
    s_meta = probe_media(short_p) if short_p else {"duration": 0.0, "has_audio": False, "audio_codec": None}

    target_dur = s_meta["duration"] if s_meta["duration"] > 0.1 else (v_meta["duration"] or 3.0)
    use_audio = bool(short_p and s_meta["has_audio"])

    target_dir = out_dir or WIDESCREEN_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{iid}_{date_str}.mp4" if date_str else f"{iid}.mp4"
    out_path = target_dir / filename
    tmp_out = target_dir / f".__tmp_{filename}"
    if tmp_out.exists():
        tmp_out.unlink()

    extra_inputs, fg = build_widescreen_filter(
        p, video_src, audio_input_count=1 if use_audio else 0, preview=False, edge_hint=day_info.get("edge_hint")
    )

    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-stream_loop", "-1",
        "-i", str(video_src),
    ]
    if use_audio and short_p:
        cmd.extend(["-i", str(short_p)])
    cmd.extend(extra_inputs)
    cmd.extend(["-filter_complex", fg, "-map", "[vout]"])

    if use_audio:
        cmd.extend(["-map", "1:a:0"])
        if (s_meta.get("audio_codec") or "").lower() == "aac":
            cmd.extend(["-c:a", "copy"])
        else:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"])
    else:
        cmd.append("-an")

    cmd.extend([
        "-t", f"{target_dur:.6f}",
        "-r", "30",
        "-c:v", "libx264",
        "-profile:v", "high",
        "-level", "4.1",
        "-preset", "medium",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(tmp_out),
    ])

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not tmp_out.exists():
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg render failed for {iid} (exit {res.returncode}): {res.stderr.strip()}")

    tmp_out.replace(out_path)
    out_meta = probe_media(out_path)
    size_bytes = out_path.stat().st_size
    sig = compute_render_signature(iid, day_info, entry)
    rendered_rel = ""
    try:
        rendered_rel = str(out_path.resolve().relative_to(WORKSPACE.resolve()))
    except ValueError:
        rendered_rel = str(out_path)

    return {
        "ok": True,
        "id": iid,
        "path": str(out_path),
        "rel_path": rendered_rel,
        "filename": filename,
        "size_bytes": size_bytes,
        "duration": round(out_meta["duration"], 3),
        "width": out_meta["width"],
        "height": out_meta["height"],
        "has_audio": bool(out_meta["has_audio"]),
        "rendered_sig": sig,
        "rendered_at": datetime.now(timezone.utc).isoformat(),
    }


def load_day_info_map() -> dict[str, dict]:
    unified = json.loads(UNIFIED_MANIFEST_PATH.read_text(encoding="utf-8")).get("items", []) if UNIFIED_MANIFEST_PATH.exists() else []
    idx = json.loads(SOURCE_INDEX_PATH.read_text(encoding="utf-8")).get("items", {}) if SOURCE_INDEX_PATH.exists() else {}
    out: dict[str, dict] = {}
    for row in unified:
        iid = row["id"]
        extra = idx.get(iid, {})
        out[iid] = {
            "id": iid,
            "date": row.get("date", ""),
            "raw_rel": row.get("dst_rel", ""),
            "native_16x9": extra.get("native_16x9"),
            "edge_hint": extra.get("edge_hint") or {},
        }
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Render 16:9 Full HD widescreen clip(s) with Shorts audio.")
    parser.add_argument("--id", required=True, help="Day id, e.g. day_001")
    parser.add_argument("--mode", choices=["crop", "extend", "native_16x9", "manual"], default="extend")
    parser.add_argument("--crop-y", type=int, default=50)
    parser.add_argument("--extend-style", choices=["smear", "solid", "mirror", "blur"], default="smear")
    parser.add_argument("--edge-inset", type=int, default=6)
    parser.add_argument("--feather-px", type=int, default=24)
    parser.add_argument("--grain", type=int, default=4)
    parser.add_argument("--solid-color", default="")
    parser.add_argument("--manual-path", default="")
    parser.add_argument("--out-dir", type=Path, default=WIDESCREEN_DIR)
    parser.add_argument("--output-name", default="", help="Optional custom output filename inside --out-dir")
    args = parser.parse_args()

    day_map = load_day_info_map()
    day_info = day_map.get(args.id)
    if not day_info:
        raise SystemExit(f"Unknown day id: {args.id}")

    entry = {
        "mode": args.mode,
        "crop_y": args.crop_y,
        "extend_style": args.extend_style,
        "edge_inset": args.edge_inset,
        "feather_px": args.feather_px,
        "grain": args.grain,
        "solid_color": args.solid_color,
        "manual_path": args.manual_path,
    }
    res = render_day_widescreen(args.id, entry, day_info, out_dir=args.out_dir)
    if args.output_name:
        src_out = Path(res["path"])
        dst_out = args.out_dir / args.output_name
        src_out.replace(dst_out)
        res["path"] = str(dst_out)
        res["filename"] = args.output_name
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
