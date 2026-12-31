#!/usr/bin/env python3
"""
Motion-Accent Auto-Foley Engine (Layer 1) for Art Launch Studio.

Analyzes each animation's real frame-by-frame motion (energy, onset jerk, vertical centroid,
and internal loop periodicity), picks a coherent 2-3 sound vocal-SFX palette from
`data/sfx_catalog.json` matching the clip's semantic preset, and renders a frame-locked
Layer 1 WAV matching the exact duration of `projects/<slug>/output/shorts/videos/day_XXX_2027-MM-DD.mp4`.

Never overwrites days with status in {"approved", "manual_sfx", "bounced_matched", "silent_ok"}
unless --force or --day is explicitly specified.

Usage:
    # Pilot on specific days:
    python3 scripts/generate_auto_foley.py --days 1,4,6,8,9,15,21,36

    # Generate for all pending days:
    python3 scripts/generate_auto_foley.py

    # Re-roll a single day with a specific preset & seed:
    python3 scripts/generate_auto_foley.py --day day_004 --preset pop_hit --seed 7 --force
"""

from __future__ import annotations

import argparse
import array
import csv
import hashlib
import json
import math
import random
import subprocess
import sys
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
YT_CSV = REPO_ROOT / "output" / "shorts" / "youtube_shorts.csv"
SOUND_PLAN_PATH = REPO_ROOT / "data" / "sound_plan.json"
SFX_CATALOG_PATH = REPO_ROOT / "data" / "sfx_catalog.json"
OUT_DIR = REPO_ROOT / "assets" / "sfx_generated"

SAMPLE_RATE = 44100
ANALYSIS_FPS = 24
ANALYSIS_W = 48
ANALYSIS_H = 48

_MOTION_CACHE: dict[tuple[str, int, float], dict[str, Any]] = {}
_WAV_CACHE: dict[tuple[str, int], list[float]] = {}

PROTECTED_STATUSES = {"approved", "manual_sfx", "bounced_matched", "silent_ok"}

# Semantic preset -> (primary categories, secondary/accent categories, density/spacing tuning)
PRESET_PROFILES: dict[str, dict[str, Any]] = {
    "pop_hit": {
        "primary": ["pop_hit", "squish_mouth"],
        "secondary": ["vocal_funny", "vocal_fall", "vocal_rise", "bell_chime"],
        "min_gap_sec": 0.28,
        "max_hits_per_sec": 2.4,
        "max_sample_ms": 520,
        "alternate_steps": False,
    },
    "bell_chime": {
        "primary": ["bell_chime", "vocal_rise", "pop_hit"],
        "secondary": ["bell_chime", "vocal_funny", "whoosh_airy"],
        "min_gap_sec": 0.30,
        "max_hits_per_sec": 2.2,
        "max_sample_ms": 680,
        "alternate_steps": False,
    },
    "rhythm_steps": {
        "primary": ["pop_hit", "rhythm_steps", "squish_mouth"],
        "secondary": ["whoosh_airy", "vocal_funny"],
        "min_gap_sec": 0.22,
        "max_hits_per_sec": 3.2,
        "max_sample_ms": 420,
        "alternate_steps": True,
    },
    "whoosh_airy": {
        "primary": ["whoosh_airy", "vocal_rise"],
        "secondary": ["pop_hit", "vocal_funny", "vocal_fall"],
        "min_gap_sec": 0.34,
        "max_hits_per_sec": 1.9,
        "max_sample_ms": 820,
        "alternate_steps": False,
    },
    "squish_mouth": {
        "primary": ["squish_mouth", "pop_hit"],
        "secondary": ["vocal_funny", "vocal_rise", "vocal_fall"],
        "min_gap_sec": 0.28,
        "max_hits_per_sec": 2.4,
        "max_sample_ms": 620,
        "alternate_steps": False,
    },
    "vocal_funny": {
        "primary": ["vocal_funny", "pop_hit"],
        "secondary": ["vocal_rise", "vocal_fall", "squish_mouth"],
        "min_gap_sec": 0.34,
        "max_hits_per_sec": 2.0,
        "max_sample_ms": 760,
        "alternate_steps": False,
    },
    "vocal_rise": {
        "primary": ["vocal_rise", "whoosh_airy", "vocal_funny"],
        "secondary": ["pop_hit"],
        "min_gap_sec": 0.32,
        "max_hits_per_sec": 2.0,
        "max_sample_ms": 680,
        "alternate_steps": False,
    },
    "vocal_fall": {
        "primary": ["vocal_fall", "pop_hit"],
        "secondary": ["squish_mouth", "vocal_funny"],
        "min_gap_sec": 0.32,
        "max_hits_per_sec": 2.0,
        "max_sample_ms": 680,
        "alternate_steps": False,
    },
    "ambient_loop": {
        "primary": ["whoosh_airy", "squish_mouth", "pop_hit"],
        "secondary": ["vocal_funny"],
        "min_gap_sec": 0.48,
        "max_hits_per_sec": 1.3,
        "max_sample_ms": 900,
        "alternate_steps": False,
    },
}


def load_wav_floats(path: Path) -> list[float]:
    """Load mono 44.1kHz PCM16 WAV into [-1.0, 1.0] floats."""
    with wave.open(str(path), "rb") as wf:
        nch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        raw = wf.readframes(wf.getnframes())

    if sr == SAMPLE_RATE and sw == 2 and nch == 1:
        arr = array.array("h")
        arr.frombytes(raw)
        return [x / 32768.0 for x in arr]

    # Fallback via ffmpeg for non-standard WAVs
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
        capture_output=True,
    )
    arr = array.array("h")
    arr.frombytes(res.stdout)
    return [x / 32768.0 for x in arr]


def resample_pitch(samples: list[float], pitch_ratio: float) -> list[float]:
    """Fast linear-interpolation pitch/speed shift (e.g. 0.94..1.08 for organic human variation)."""
    if abs(pitch_ratio - 1.0) < 0.004 or len(samples) < 16:
        return samples
    out_len = max(16, int(round(len(samples) / pitch_ratio)))
    n_in = len(samples)
    out = [0.0] * out_len
    for i in range(out_len):
        pos = i * pitch_ratio
        idx = int(pos)
        frac = pos - idx
        if idx + 1 < n_in:
            out[i] = samples[idx] * (1.0 - frac) + samples[idx + 1] * frac
        elif idx < n_in:
            out[i] = samples[idx]
    return out


def extract_motion_features(video_path: Path, max_sec: float) -> dict[str, Any]:
    """
    Decode grayscale 48x48 frames at 24fps for `max_sec` seconds and compute:
      - energy[t]: mean pixel change
      - jerk[t]: positive onset derivative
      - dy[t]: vertical shift of motion centroid (negative = up, positive = down)
      - repeat3: True if a ~3s clip is internally 3 repeats of a 1s fundamental loop
    """
    cmd = [
        "ffmpeg", "-v", "error",
        "-i", str(video_path),
        "-t", f"{max_sec:.3f}",
        "-vf", f"fps={ANALYSIS_FPS},scale={ANALYSIS_W}:{ANALYSIS_H}:flags=area,format=gray",
        "-f", "rawvideo", "-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    raw = res.stdout
    frame_size = ANALYSIS_W * ANALYSIS_H
    n_frames = len(raw) // frame_size
    if n_frames < 4:
        return {"n_frames": 0, "fps": ANALYSIS_FPS, "energy": [], "jerk": [], "dy": [], "repeat3": False}

    frames = [raw[i * frame_size : (i + 1) * frame_size] for i in range(n_frames)]

    energy = [0.0] * n_frames
    cy = [ANALYSIS_H / 2.0] * n_frames
    dy = [0.0] * n_frames

    for t in range(1, n_frames):
        f_cur = frames[t]
        f_prev = frames[t - 1]
        total_d = 0
        wy = 0.0
        for idx in range(frame_size):
            d = abs(f_cur[idx] - f_prev[idx])
            if d > 10:
                total_d += d
                wy += d * (idx // ANALYSIS_W)
        energy[t] = total_d / (frame_size * 255.0)
        if total_d > 0:
            cy[t] = wy / total_d
            dy[t] = cy[t] - cy[t - 1]

    # Smooth energy slightly (3-frame triangle kernel) to suppress 12fps duplicate-frame stair-steps
    smooth = [0.0] * n_frames
    for t in range(n_frames):
        a = energy[t - 1] if t > 0 else energy[t]
        b = energy[t]
        c = energy[t + 1] if t + 1 < n_frames else energy[t]
        smooth[t] = 0.25 * a + 0.50 * b + 0.25 * c

    jerk = [0.0] * n_frames
    for t in range(1, n_frames):
        jerk[t] = max(0.0, smooth[t] - smooth[t - 1])

    # Detect if ~3s clip is actually 3 repeats of a 1-second loop
    repeat3 = False
    if 2.6 <= max_sec <= 3.35 and n_frames >= 36:
        step = n_frames // 3
        comp_n = min(step, n_frames - 2 * step)
        if comp_n >= 10:
            diff_loop = 0.0
            diff_self = 0.0
            for k in range(comp_n):
                fa = frames[k]
                fb = frames[k + step]
                fc = frames[(k + step // 2) % comp_n]
                dl = sum(abs(fa[p] - fb[p]) for p in range(0, frame_size, 4))
                ds = sum(abs(fa[p] - fc[p]) for p in range(0, frame_size, 4))
                diff_loop += dl
                diff_self += ds
            if diff_self > 0 and (diff_loop / diff_self) < 0.28:
                repeat3 = True

    return {
        "n_frames": n_frames,
        "fps": ANALYSIS_FPS,
        "energy": smooth,
        "jerk": jerk,
        "dy": dy,
        "repeat3": repeat3,
    }


def detect_accents(
    feats: dict[str, Any],
    span_sec: float,
    min_gap_sec: float,
    max_hits_per_sec: float,
    is_rhythm: bool = False,
) -> list[dict[str, Any]]:
    """
    Pick crisp motion accent timestamps inside [0 .. span_sec].
    Returns list of {time_sec, strength (0.35..1.0), dy, kind ('peak'|'pulse')}.
    """
    n_frames = feats["n_frames"]
    fps = feats["fps"]
    if n_frames < 4:
        return [{"time_sec": 0.05, "strength": 0.8, "dy": 0.0, "kind": "peak"}]

    limit_frames = min(n_frames, max(4, int(round(span_sec * fps))))
    energy = feats["energy"][:limit_frames]
    jerk = feats["jerk"][:limit_frames]
    dy = feats["dy"][:limit_frames]

    max_e = max(energy) or 1e-6
    max_j = max(jerk) or 1e-6
    # Use 92nd-percentile scaling so one bright scene cut never crushes other motions in long clips
    s_e = sorted(energy)
    s_j = sorted(jerk)
    p92_e = s_e[int(len(s_e) * 0.92)] or max_e
    p92_j = s_j[int(len(s_j) * 0.92)] or max_j

    # Combined onset salience score (blends sudden acceleration + raw motion energy)
    scores = [
        min(1.0, 0.55 * min(1.0, jerk[t] / p92_j) + 0.45 * min(1.0, energy[t] / p92_e))
        for t in range(limit_frames)
    ]

    mean_s = sum(scores) / len(scores)
    thr = max(0.32, min(0.68, mean_s * 1.15))

    # Local maxima above threshold
    cands: list[tuple[float, int]] = []
    for t in range(1, limit_frames - 1):
        if scores[t] >= thr and scores[t] >= scores[t - 1] and scores[t] >= scores[t + 1]:
            cands.append((scores[t], t))

    # Also allow frame 0/1 if animation starts with an immediate slam
    if scores[1] >= max(0.55, thr * 1.2) and (not cands or cands[0][1] > 4):
        cands.append((scores[1], 1))

    # Greedy non-maximum suppression by strongest score first
    cands.sort(reverse=True)
    min_gap_frames = max(4, int(round(min_gap_sec * fps)))
    max_hits = max(2, int(round(span_sec * max_hits_per_sec)))

    picked_frames: list[int] = []
    for sc, t in cands:
        if len(picked_frames) >= max_hits:
            break
        if all(abs(t - pt) >= min_gap_frames for pt in picked_frames):
            picked_frames.append(t)

    # Guarantee sensible minimum coverage for continuous/long clips
    min_expected = max(2 if span_sec >= 0.9 else 1, int(span_sec * 0.65))
    if len(picked_frames) < min_expected:
        # Fill from remaining strongest local/energy frames respecting min_gap_frames
        fallback_frames = sorted(range(1, limit_frames - 1), key=lambda t: scores[t], reverse=True)
        for t in fallback_frames:
            if len(picked_frames) >= min_expected:
                break
            if all(abs(t - pt) >= min_gap_frames for pt in picked_frames):
                picked_frames.append(t)

    picked_frames.sort()
    accents: list[dict[str, Any]] = []
    for t in picked_frames:
        # Slight 25ms anticipation makes vocal SFX feel snappier to the human ear
        t_sec = max(0.0, (t / float(fps)) - 0.025)
        strength = 0.45 + 0.55 * min(1.0, scores[t])
        accents.append(
            {
                "time_sec": round(t_sec, 3),
                "strength": round(strength, 3),
                "dy": round(dy[t], 2),
                "kind": "peak",
            }
        )
    return accents


def build_sfx_pool(sfx_catalog: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Group clean, usable vocal SFX slices by category (excluding trash)."""
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for s in sfx_catalog.get("slices", []):
        cat = s.get("category", "")
        if cat == "trash" or not cat:
            continue
        p = REPO_ROOT / s["rel_path"]
        if not p.is_file():
            continue
        by_cat.setdefault(cat, []).append(s)
    return by_cat


def _weighted_pick(rng: random.Random, items: list[dict[str, Any]], max_ms: int, avoid_ids: set[str]) -> dict[str, Any] | None:
    filtered = [x for x in items if x["id"] not in avoid_ids and x.get("duration_ms", 0) <= max_ms]
    if not filtered:
        filtered = [x for x in items if x["id"] not in avoid_ids]
    if not filtered:
        filtered = items
    if not filtered:
        return None
    weights = [3.0 if x.get("favorite") else 1.0 for x in filtered]
    return rng.choices(filtered, weights=weights, k=1)[0]


def build_sfx_index(sfx_catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map sfx_id -> slice metadata for direct explicit sound selection."""
    idx: dict[str, dict[str, Any]] = {}
    for s in sfx_catalog.get("slices", []):
        sid = s.get("id")
        if sid and (REPO_ROOT / s["rel_path"]).is_file():
            idx[sid] = s
    return idx


def pick_character_palette(
    rng: random.Random,
    preset: str,
    pool: dict[str, list[dict[str, Any]]],
    explicit_sfx_ids: dict[str, str] | None = None,
    sfx_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Select a tight, coherent 2-3 sample palette (or honor explicit user-picked SFX IDs)."""
    prof = PRESET_PROFILES.get(preset, PRESET_PROFILES["pop_hit"])
    max_ms = prof["max_sample_ms"]

    prim_cands: list[dict[str, Any]] = []
    for c in prof["primary"]:
        prim_cands.extend(pool.get(c, []))
    sec_cands: list[dict[str, Any]] = []
    for c in prof["secondary"]:
        sec_cands.extend(pool.get(c, []))

    used: set[str] = set()
    primary = _weighted_pick(rng, prim_cands, max_ms, used)
    if primary:
        used.add(primary["id"])
    secondary = _weighted_pick(rng, sec_cands or prim_cands, int(max_ms * 1.25), used)
    if secondary:
        used.add(secondary["id"])
    accent = _weighted_pick(rng, pool.get("bell_chime", []) + pool.get("vocal_rise", []) + pool.get("vocal_fall", []) + sec_cands, max_ms, used)

    # Apply explicit user slot overrides if provided
    if explicit_sfx_ids and sfx_by_id:
        p_id = explicit_sfx_ids.get("primary", "")
        s_id = explicit_sfx_ids.get("secondary", "")
        a_id = explicit_sfx_ids.get("accent", "")
        if p_id and p_id in sfx_by_id:
            primary = sfx_by_id[p_id]
        if s_id == "__same__":
            secondary = primary
        elif s_id and s_id in sfx_by_id:
            secondary = sfx_by_id[s_id]
        if a_id == "__same__":
            accent = primary
        elif a_id and a_id in sfx_by_id:
            accent = sfx_by_id[a_id]

    return {
        "profile": prof,
        "primary": primary,
        "secondary": secondary or primary,
        "accent": accent or secondary or primary,
    }


def load_wav_floats_cached(path: Path) -> list[float]:
    key = (str(path), int(path.stat().st_mtime))
    cached = _WAV_CACHE.get(key)
    if cached is not None:
        return cached
    samples = load_wav_floats(path)
    if len(_WAV_CACHE) > 600:
        _WAV_CACHE.clear()
    _WAV_CACHE[key] = samples
    return samples


def extract_motion_features_cached(video_path: Path, max_sec: float) -> dict[str, Any]:
    key = (str(video_path), int(video_path.stat().st_mtime), round(float(max_sec), 3))
    cached = _MOTION_CACHE.get(key)
    if cached is not None:
        return cached
    feats = extract_motion_features(video_path, max_sec=max_sec)
    if len(_MOTION_CACHE) > 400:
        _MOTION_CACHE.clear()
    _MOTION_CACHE[key] = feats
    return feats


def compute_day_foley_plan(
    day_row: dict[str, str],
    preset: str,
    seed: int,
    pool: dict[str, list[dict[str, Any]]],
    explicit_sfx_ids: dict[str, str] | None = None,
    sfx_by_id: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Compute the deterministic motion-accent event timeline for a single day.
    Event timestamps, roles, base gains, and base pitches depend ONLY on (day_id, preset, seed),
    so live slot mixing, slot pitching, and sample swapping in Web Audio match render_day_foley 1-to-1.
    """
    day_id = day_row["id"]
    src_dur = float(day_row["source_duration_sec"])
    full_dur = float(day_row["duration_sec"])
    repeats = max(1, int(day_row.get("loop_repeats", "1")))

    # Locate video: prefer projects/<slug>/output/shorts/videos/<filename> (always clean H.264 30fps)
    rel_p = day_row["rel_path"]
    video_path = (REPO_ROOT / rel_p) if (REPO_ROOT / rel_p).is_file() else (REPO_ROOT / "output" / "shorts" / "videos" / day_row["filename"])
    if not video_path.is_file():
        raise FileNotFoundError(f"Rendered video missing: {video_path}")

    # Deterministic RNG per (day_id, preset, seed)
    seed_hash = int(hashlib.sha256(f"{day_id}:{preset}:{seed}".encode()).hexdigest()[:12], 16)
    rng = random.Random(seed_hash)

    palette = pick_character_palette(rng, preset, pool, explicit_sfx_ids=explicit_sfx_ids, sfx_by_id=sfx_by_id)
    prof = palette["profile"]

    # Analyze 1 base source cycle (full clip if non-looped > 5s), cached by video mtime
    feats = extract_motion_features_cached(video_path, max_sec=src_dur)

    # Build accent timeline across one base cycle (`src_dur`)
    if feats["repeat3"]:
        # 3-second IG clip that is actually 3 repeats of a 1-second loop!
        sub_dur = src_dur / 3.0
        sub_accents = detect_accents(
            feats,
            span_sec=sub_dur,
            min_gap_sec=prof["min_gap_sec"],
            max_hits_per_sec=prof["max_hits_per_sec"],
            is_rhythm=prof["alternate_steps"],
        )
        base_accents: list[dict[str, Any]] = []
        for k in range(3):
            for idx, a in enumerate(sub_accents):
                base_accents.append(
                    {
                        "time_sec": round(k * sub_dur + a["time_sec"], 3),
                        "strength": a["strength"],
                        "dy": a["dy"],
                        "slot_idx": idx,
                    }
                )
    else:
        raw_accents = detect_accents(
            feats,
            span_sec=src_dur,
            min_gap_sec=prof["min_gap_sec"],
            max_hits_per_sec=prof["max_hits_per_sec"],
            is_rhythm=prof["alternate_steps"],
        )
        base_accents = [{**a, "slot_idx": idx} for idx, a in enumerate(raw_accents)]

    # Map each accent slot in the base cycle to a contrasting, consistent 2-3 sample palette
    slot_samples: dict[int, dict[str, Any]] = {}
    slot_roles: dict[int, str] = {}
    unique_slots = sorted({a["slot_idx"] for a in base_accents})
    slot_max_str = {
        si: max(a["strength"] for a in base_accents if a["slot_idx"] == si)
        for si in unique_slots
    }
    hero_slot = max(unique_slots, key=lambda si: slot_max_str[si]) if len(unique_slots) >= 2 else -1

    for a in base_accents:
        si = a["slot_idx"]
        if si in slot_samples:
            continue
        if prof["alternate_steps"]:
            role = "primary" if (si % 2 == 0) else "secondary"
        elif abs(a["dy"]) >= 5.5:
            role = "accent"
        elif si == hero_slot:
            role = "secondary"
        elif si % 3 == 2:
            role = "accent"
        else:
            role = "primary"
        slot_roles[si] = role
        slot_samples[si] = palette[role]

    events: list[dict[str, Any]] = []
    slot_counts = {"primary": 0, "secondary": 0, "accent": 0}
    for rep in range(repeats):
        rep_offset = rep * src_dur
        for a in base_accents:
            t_sec = rep_offset + a["time_sec"]
            if rep > 0:
                t_sec += rng.uniform(-0.008, 0.008)  # subtle human micro-timing
            if t_sec < 0.0 or t_sec >= full_dur - 0.04:
                continue

            role = slot_roles[a["slot_idx"]]

            # Always advance RNG identically regardless of slot mute/gain so muting never shifts other slots
            pitch = 1.0 + rng.uniform(-0.045, 0.045)
            if prof["alternate_steps"] and (a["slot_idx"] % 2 == 1):
                pitch *= 0.93
            elif a["dy"] <= -2.0:
                pitch *= 1.05
            elif a["dy"] >= 2.0:
                pitch *= 0.95

            base_gain = a["strength"] * rng.uniform(0.86, 1.0)
            events.append({
                "t": round(t_sec, 4),
                "role": role,
                "base_gain": base_gain,
                "base_pitch": round(pitch, 5),
            })
            slot_counts[role] += 1

    # Normalize the 0 dB reference timeline so the loudest hit has unity base_gain = 1.0
    # (every sliced SFX is already -1.5 dBFS, so at 0 dB all slots peak cleanly near -1.5 dBFS,
    # while user slot attenuations like -12 dB or -22 dB remain TRUE dB reductions instead of getting boosted back up!)
    max_bg = max((ev["base_gain"] for ev in events), default=1.0)
    unity_norm = min(2.0, 1.0 / max(max_bg, 0.45))
    for ev in events:
        ev["base_gain"] = round(ev["base_gain"] * unity_norm, 4)

    events.sort(key=lambda e: e["t"])

    used_labels = sorted({m["label"] for m in slot_samples.values() if m})
    loop_note = "3x-loop" if feats["repeat3"] else f"{repeats}x"
    sfx_ids_out = {
        "primary": palette["primary"]["id"] if palette["primary"] else "",
        "secondary": palette["secondary"]["id"] if palette["secondary"] else "",
        "accent": palette["accent"]["id"] if palette["accent"] else "",
    }
    sfx_rels_out = {
        "primary": palette["primary"]["rel_path"] if palette["primary"] else "",
        "secondary": palette["secondary"]["rel_path"] if palette["secondary"] else "",
        "accent": palette["accent"]["rel_path"] if palette["accent"] else "",
    }

    return {
        "day_id": day_id,
        "preset": preset,
        "seed": seed,
        "duration_sec": full_dur,
        "source_duration_sec": src_dur,
        "loop_mode": loop_note,
        "accents_per_cycle": len(base_accents),
        "palette": palette,
        "sfx_ids": sfx_ids_out,
        "sfx_rels": sfx_rels_out,
        "slot_counts": slot_counts,
        "events": events,
        "palette_labels": used_labels,
        "layers_summary": f"auto:{preset} ({', '.join(used_labels[:3])}) • {len(base_accents)} acc/{loop_note}",
    }


def render_day_foley(
    day_row: dict[str, str],
    preset: str,
    seed: int,
    pool: dict[str, list[dict[str, Any]]],
    wav_cache: dict[str, list[float]],
    explicit_sfx_ids: dict[str, str] | None = None,
    sfx_by_id: dict[str, dict[str, Any]] | None = None,
    slot_pitches: dict[str, float] | None = None,
    slot_gains_db: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Analyze motion and synthesize a frame-locked Layer 1 WAV for a single day."""
    plan = compute_day_foley_plan(
        day_row,
        preset,
        seed,
        pool,
        explicit_sfx_ids=explicit_sfx_ids,
        sfx_by_id=sfx_by_id,
    )
    day_id = plan["day_id"]
    full_dur = plan["duration_sec"]
    palette = plan["palette"]
    events = plan["events"]

    # Allocate exact output buffer matching `full_dur` (zero drift!)
    total_samples = max(SAMPLE_RATE, int(round(full_dur * SAMPLE_RATE)))
    mix = [0.0] * total_samples

    def get_samples(sfx_meta: dict[str, Any]) -> list[float]:
        rp = sfx_meta["rel_path"]
        if rp in wav_cache:
            return wav_cache[rp]
        samples = load_wav_floats_cached(REPO_ROOT / rp)
        wav_cache[rp] = samples
        return samples

    clean_pitches = {
        k: round(max(-12.0, min(12.0, float((slot_pitches or {}).get(k, 0.0) or 0.0))), 1)
        for k in ("primary", "secondary", "accent")
    }
    clean_gains_db = {
        k: round(max(-30.0, min(6.0, float((slot_gains_db or {}).get(k, 0.0) or 0.0))), 1)
        for k in ("primary", "secondary", "accent")
    }

    placed_count = 0
    for ev in events:
        role = ev["role"]
        user_gain_db = clean_gains_db.get(role, 0.0)
        if user_gain_db <= -29.5:
            continue  # Slot muted by user (-30 dB)
        slot_gain_lin = 10.0 ** (user_gain_db / 20.0)

        sfx_meta = palette.get(role)
        if not sfx_meta:
            continue
        raw_sig = get_samples(sfx_meta)

        pitch = ev["base_pitch"]
        user_st = clean_pitches.get(role, 0.0)
        if abs(user_st) >= 0.05:
            pitch *= 2.0 ** (user_st / 12.0)

        sig = resample_pitch(raw_sig, pitch)

        # Trim sample cleanly if it exceeds remaining clip length
        start_idx = int(round(ev["t"] * SAMPLE_RATE))
        max_len = total_samples - start_idx
        if max_len <= 400:
            continue
        if len(sig) > max_len:
            sig = sig[:max_len]
            # Soft 25ms fade-out at clip boundary
            fo = min(len(sig), int(SAMPLE_RATE * 0.025))
            for k in range(fo):
                sig[len(sig) - 1 - k] *= k / float(fo)

        gain = ev["base_gain"] * slot_gain_lin
        for k, val in enumerate(sig):
            mix[start_idx + k] += val * gain
        placed_count += 1

    # Transparent soft-limiter ONLY above 0.85 (-1.4 dBFS) -> ceiling 0.96 (-0.35 dBFS).
    # NEVER auto-boosts quiet mixes, so every dB of slot attenuation is heard 1-to-1!
    peak = max((abs(x) for x in mix), default=0.0)
    if peak > 0.85:
        thresh = 0.85
        headroom = 0.96 - thresh
        mix = [
            x if abs(x) <= thresh else (thresh + headroom * math.tanh((abs(x) - thresh) / headroom)) * (1.0 if x >= 0.0 else -1.0)
            for x in mix
        ]

    # Final safety fade-in 5ms / fade-out 30ms
    fi = min(total_samples, int(SAMPLE_RATE * 0.005))
    fo = min(total_samples, int(SAMPLE_RATE * 0.030))
    for i in range(fi):
        mix[i] *= i / float(fi)
    for i in range(fo):
        mix[total_samples - 1 - i] *= i / float(fo)

    pcm = array.array("h", (max(-32768, min(32767, int(round(x * 32767.0)))) for x in mix))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_wav = OUT_DIR / f"{day_id}_layer1.wav"
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())

    return {
        "day_id": day_id,
        "audio_rel": str(out_wav.relative_to(REPO_ROOT)),
        "preset": preset,
        "seed": seed,
        "duration_sec": full_dur,
        "sfx_ids": plan["sfx_ids"],
        "sfx_rels": plan["sfx_rels"],
        "sfx_pitches": clean_pitches,
        "sfx_gains_db": clean_gains_db,
        "slot_counts": plan["slot_counts"],
        "events": events,
        "accents_per_cycle": plan["accents_per_cycle"],
        "total_hits": placed_count,
        "loop_mode": plan["loop_mode"],
        "palette_labels": plan["palette_labels"],
        "layers_summary": plan["layers_summary"],
    }


def _parse_days_arg(spec: str) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if ".." in part:
            a, b = part.split("..", 1)
            out.update(range(int(a), int(b) + 1))
        elif "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate motion-accent Layer 1 vocal foley WAVs.")
    parser.add_argument("--day", default="", help="Single day ID (e.g. day_004)")
    parser.add_argument("--days", default="", help="Day number list/ranges (e.g. 1,4,6..10)")
    parser.add_argument("--preset", default="", help="Override SFX preset for target day(s)")
    parser.add_argument("--seed", type=int, default=-1, help="Explicit random seed (default: existing or 1)")
    parser.add_argument("--force", action="store_true", help="Overwrite even non-pending statuses (never overwrites approved unless --day)")
    parser.add_argument("--workers", type=int, default=6, help="Parallel worker threads")
    args = parser.parse_args()

    sfx_cat = json.loads(SFX_CATALOG_PATH.read_text(encoding="utf-8"))
    pool = build_sfx_pool(sfx_cat)
    sp = json.loads(SOUND_PLAN_PATH.read_text(encoding="utf-8"))
    sp_days = sp.setdefault("days", {})

    with YT_CSV.open("r", encoding="utf-8", newline="") as fh:
        all_rows = list(csv.DictReader(fh))

    day_filter = _parse_days_arg(args.days) if args.days else None
    targets: list[tuple[dict[str, str], str, int]] = []

    for row in all_rows:
        did = row["id"]
        dnum = int(row["day_number"])
        if args.day and did != args.day:
            continue
        if day_filter is not None and dnum not in day_filter:
            continue

        rec = sp_days.get(did, {})
        st = rec.get("status", "pending")

        if not args.day:
            if st in PROTECTED_STATUSES:
                continue
            if not args.force and st != "pending":
                continue

        preset = args.preset or rec.get("suggested_preset") or "pop_hit"
        seed = args.seed if args.seed >= 0 else int(rec.get("foley_seed", 1))
        targets.append((row, preset, seed))

    if not targets:
        print("No eligible days to generate.")
        return 0

    print(f"Generating motion-accent Layer 1 foley for {len(targets)} day(s)...")
    wav_cache: dict[str, list[float]] = {}

    def _job(t: tuple[dict[str, str], str, int]) -> dict[str, Any]:
        row, preset, seed = t
        return render_day_foley(row, preset, seed, pool, wav_cache)

    results: list[dict[str, Any]] = []
    if len(targets) == 1 or args.workers <= 1:
        for t in targets:
            results.append(_job(t))
    else:
        # Preload wav cache cleanly in main thread so workers only read
        for cat_list in pool.values():
            for s in cat_list:
                rp = s["rel_path"]
                if rp not in wav_cache:
                    wav_cache[rp] = load_wav_floats(REPO_ROOT / rp)
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            for idx, res in enumerate(ex.map(_job, targets), start=1):
                results.append(res)
                if idx % 50 == 0 or idx == len(targets):
                    print(f"  [{idx:03d}/{len(targets):03d}] {res['day_id']} -> {res['layers_summary']}")

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for res in results:
        did = res["day_id"]
        cur = dict(sp_days.get(did, {}))
        cur["status"] = "auto_sfx"
        cur["audio_rel"] = res["audio_rel"]
        cur["audio_mode"] = "auto_foley"
        cur["suggested_preset"] = res["preset"]
        cur["foley_seed"] = res["seed"]
        cur["foley_sfx_ids"] = res["sfx_ids"]
        cur["layers"] = res["layers_summary"]
        cur["updated_at"] = now
        sp_days[did] = cur

    sp["updated_at"] = now
    tmp = SOUND_PLAN_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(sp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(SOUND_PLAN_PATH)

    print(f"Done! Generated {len(results)} Layer 1 auto-foley tracks -> {OUT_DIR}")
    if len(results) <= 12:
        for r in results:
            print(f"  {r['day_id']}: {r['layers_summary']} -> {r['audio_rel']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
