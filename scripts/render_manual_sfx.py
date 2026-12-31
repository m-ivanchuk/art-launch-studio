#!/usr/bin/env python3
"""
Render Layer 3 (manual timeline SFX events) from `data/sound_plan.json` into
`assets/sfx_manual/day_XXX_manual.wav` (44.1 kHz mono PCM16, exact `duration_sec`).

Matches the Web Audio manual timeline 1-to-1:
  - unity 0 dB reference (never auto-boosts quiet clips)
  - varispeed pitch shift within ±12 semitones
  - transparent soft-limiter only above 0.85 (-1.4 dBFS) -> ceiling 0.96 (-0.35 dBFS)
"""

from __future__ import annotations

import array
import json
import math
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import generate_auto_foley as gaf  # noqa: E402

SAMPLE_RATE = gaf.SAMPLE_RATE
OUT_DIR = REPO_ROOT / "assets" / "sfx_manual"

# Deterministic reverb preset definitions (shared 1-to-1 with review/sound.html Web Audio IR generator)
REVERB_PRESETS: dict[str, dict[str, float]] = {
    "hall":      {"pre_delay": 0.022, "decay_mult": 1.00, "damp_hz": 6500.0,  "early_amp": 0.22, "density": 1.0, "seed": 101},
    "stage":     {"pre_delay": 0.010, "decay_mult": 0.65, "damp_hz": 8500.0,  "early_amp": 0.35, "density": 0.85, "seed": 202},
    "plate":     {"pre_delay": 0.004, "decay_mult": 0.85, "damp_hz": 10500.0, "early_amp": 0.14, "density": 1.25, "seed": 303},
    "cathedral": {"pre_delay": 0.038, "decay_mult": 1.55, "damp_hz": 4800.0,  "early_amp": 0.18, "density": 1.1, "seed": 404},
}


def normalize_fx(fx: dict[str, Any] | None) -> dict[str, Any]:
    raw = fx if isinstance(fx, dict) else {}
    preset = str(raw.get("reverb_preset", "off") or "off").lower()
    if preset not in REVERB_PRESETS:
        preset = "off"
    return {
        "eq_enabled": bool(raw.get("eq_enabled", True)),
        "eq_low_cut": max(20.0, min(800.0, float(raw.get("eq_low_cut", 20.0) or 20.0))),
        "eq_high_cut": max(1500.0, min(20000.0, float(raw.get("eq_high_cut", 20000.0) or 20000.0))),
        "eq_lm_freq": max(100.0, min(1200.0, float(raw.get("eq_lm_freq", 320.0) or 320.0))),
        "eq_lm_gain": max(-12.0, min(12.0, float(raw.get("eq_lm_gain", 0.0) or 0.0))),
        "eq_lm_q": max(0.5, min(6.0, float(raw.get("eq_lm_q", 1.4) or 1.4))),
        "eq_hm_freq": max(1000.0, min(8000.0, float(raw.get("eq_hm_freq", 2800.0) or 2800.0))),
        "eq_hm_gain": max(-12.0, min(12.0, float(raw.get("eq_hm_gain", 0.0) or 0.0))),
        "eq_hm_q": max(0.5, min(6.0, float(raw.get("eq_hm_q", 1.4) or 1.4))),
        "reverb_preset": preset,
        "reverb_decay": max(0.3, min(6.0, float(raw.get("reverb_decay", 1.8) or 1.8))),
        "reverb_mix": max(0.0, min(100.0, float(raw.get("reverb_mix", 0.0) or 0.0))),
    }


def _fx_is_active(cfg: dict[str, Any]) -> bool:
    eq_active = cfg["eq_enabled"] and (
        cfg["eq_low_cut"] > 22.0
        or cfg["eq_high_cut"] < 19800.0
        or abs(cfg["eq_lm_gain"]) >= 0.05
        or abs(cfg["eq_hm_gain"]) >= 0.05
    )
    rev_active = cfg["reverb_preset"] != "off" and cfg["reverb_mix"] >= 0.5
    return eq_active or rev_active


def _write_reverb_ir_wav(out_path: Path, preset: str, decay_sec: float, sr: int = SAMPLE_RATE) -> None:
    p = REVERB_PRESETS[preset]
    eff_decay = max(0.25, min(7.5, decay_sec * p["decay_mult"]))
    total = int(round((p["pre_delay"] + eff_decay) * sr))
    pre_n = int(round(p["pre_delay"] * sr))
    rng_l = random.Random(int(p["seed"]))
    rng_r = random.Random(int(p["seed"]) + 17)

    # Simple one-pole lowpass damping coeff for realistic tail darkening
    alpha = math.exp(-2.0 * math.pi * p["damp_hz"] / float(sr))
    lp_l = 0.0
    lp_r = 0.0

    # Sparse early reflections
    early_taps = [(0.008, 0.8), (0.017, -0.55), (0.029, 0.42), (0.041, -0.30)] if p["early_amp"] > 0 else []
    pcm = array.array("h", [0]) * (total * 2)

    for i in range(total):
        if i < pre_n:
            continue
        t = (i - pre_n) / float(max(1, sr))
        env = math.exp(-4.6 * t / eff_decay) * min(1.0, (i - pre_n) / max(1.0, sr * 0.006))
        nl = (rng_l.random() * 2.0 - 1.0) * env
        nr = (rng_r.random() * 2.0 - 1.0) * env
        lp_l = (1.0 - alpha) * nl + alpha * lp_l
        lp_r = (1.0 - alpha) * nr + alpha * lp_r
        pcm[i * 2] = max(-32768, min(32767, int(round(lp_l * 0.55 * 32767.0))))
        pcm[i * 2 + 1] = max(-32768, min(32767, int(round(lp_r * 0.55 * 32767.0))))

    for off_s, amp in early_taps:
        idx = pre_n + int(round(off_s * sr))
        if 0 <= idx < total:
            lval = pcm[idx * 2] / 32767.0 + amp * p["early_amp"]
            rval = pcm[idx * 2 + 1] / 32767.0 - amp * p["early_amp"] * 0.85
            pcm[idx * 2] = max(-32768, min(32767, int(round(lval * 32767.0))))
            pcm[idx * 2 + 1] = max(-32768, min(32767, int(round(rval * 32767.0))))

    # Normalize IR energy gently so switching presets keeps consistent loudness
    peak = max((abs(v) for v in pcm), default=1) / 32767.0
    if peak > 0.01:
        norm = min(1.0, 0.42 / peak) * math.sqrt(max(0.4, p["density"]))
        for i in range(len(pcm)):
            pcm[i] = max(-32768, min(32767, int(round(pcm[i] * norm))))

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _apply_fx_ffmpeg(src_wav: Path, dst_wav: Path, cfg: dict[str, Any], full_dur: float) -> None:
    eq_chain: list[str] = ["aformat=sample_rates=44100:channel_layouts=stereo"]
    if cfg["eq_enabled"]:
        if cfg["eq_low_cut"] > 22.0:
            eq_chain.append(f"highpass=f={cfg['eq_low_cut']:.1f}:poles=2")
        if abs(cfg["eq_lm_gain"]) >= 0.05:
            eq_chain.append(f"equalizer=f={cfg['eq_lm_freq']:.1f}:t=q:w={cfg['eq_lm_q']:.2f}:g={cfg['eq_lm_gain']:.1f}")
        if abs(cfg["eq_hm_gain"]) >= 0.05:
            eq_chain.append(f"equalizer=f={cfg['eq_hm_freq']:.1f}:t=q:w={cfg['eq_hm_q']:.2f}:g={cfg['eq_hm_gain']:.1f}")
        if cfg["eq_high_cut"] < 19800.0:
            eq_chain.append(f"lowpass=f={cfg['eq_high_cut']:.1f}:poles=2")

    rev_active = cfg["reverb_preset"] != "off" and cfg["reverb_mix"] >= 0.5
    if not rev_active:
        fo_st = max(0.0, round(full_dur - 0.025, 3))
        eq_chain.append(f"afade=t=out:st={fo_st:.3f}:d=0.025")
        eq_chain.append("alimiter=limit=0.96:level=disabled")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src_wav), "-af", ",".join(eq_chain), "-ar", str(SAMPLE_RATE), "-ac", "2", "-c:a", "pcm_s16le", str(dst_wav)],
            check=True,
        )
        return

    wet_frac = cfg["reverb_mix"] / 100.0
    dry_g = math.cos(wet_frac * math.pi * 0.5)
    wet_g = math.sin(wet_frac * math.pi * 0.5) * 0.72
    fo_st = max(0.0, round(full_dur - 0.025, 3))

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        ir_path = Path(tf.name)
    try:
        _write_reverb_ir_wav(ir_path, cfg["reverb_preset"], cfg["reverb_decay"], SAMPLE_RATE)
        fc = (
            f"[0:a]{','.join(eq_chain)},asplit=2[dry_in][wet_in];"
            f"[dry_in]volume={dry_g:.4f}[dry];"
            f"[wet_in][1:a]afir=dry=10:wet=10:irnorm=1,volume={wet_g:.4f}[wet];"
            f"[dry][wet]amix=inputs=2:normalize=0:duration=first,"
            f"atrim=0:{full_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=out:st={fo_st:.3f}:d=0.025,"
            f"alimiter=limit=0.96:level=disabled[out]"
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src_wav), "-i", str(ir_path), "-filter_complex", fc, "-map", "[out]", "-ar", str(SAMPLE_RATE), "-ac", "2", "-c:a", "pcm_s16le", str(dst_wav)],
            check=True,
        )
    finally:
        ir_path.unlink(missing_ok=True)


def _resolve_slice_path(ev: dict[str, Any], sfx_by_id: dict[str, dict[str, Any]] | None = None) -> Path | None:
    rp = (ev.get("rel_path") or "").strip()
    if rp:
        p = Path(rp)
        if not p.is_absolute():
            p = REPO_ROOT / p
        if p.is_file():
            return p
    sid = (ev.get("sfx_id") or "").strip()
    if sid and sfx_by_id and sid in sfx_by_id:
        p = REPO_ROOT / sfx_by_id[sid]["rel_path"]
        if p.is_file():
            return p
    return None


def render_manual_sfx_track(
    day_id: str,
    events: list[dict[str, Any]],
    dur_sec: float,
    sfx_by_id: dict[str, dict[str, Any]] | None = None,
    fx: dict[str, Any] | None = None,
    master_gain_db: float = 0.0,
) -> Path | None:
    """Render manual timeline SFX events (+ optional master gain, EQ & Reverb FX) to WAV; returns None if silent."""
    if not events:
        return None
    mg_db = max(-30.0, min(6.0, float(master_gain_db or 0.0)))
    if mg_db <= -29.5:
        return None
    master_lin = 10.0 ** (mg_db / 20.0)

    full_dur = max(0.5, float(dur_sec))
    total_samples = max(SAMPLE_RATE // 2, int(round(full_dur * SAMPLE_RATE)))
    mix = [0.0] * total_samples
    placed = 0

    for ev in events:
        if not isinstance(ev, dict):
            continue
        gain_db = max(-30.0, min(6.0, float(ev.get("gain_db", 0.0) or 0.0)))
        if gain_db <= -29.5:
            continue
        p = _resolve_slice_path(ev, sfx_by_id)
        if not p:
            continue
        t_sec = max(0.0, float(ev.get("t", 0.0) or 0.0))
        if t_sec >= full_dur - 0.01:
            continue

        pitch_st = max(-12.0, min(12.0, float(ev.get("pitch_st", 0.0) or 0.0)))
        raw_sig = gaf.load_wav_floats_cached(p)
        ratio = 2.0 ** (pitch_st / 12.0) if abs(pitch_st) >= 0.05 else 1.0
        sig = gaf.resample_pitch(raw_sig, ratio)

        start_idx = int(round(t_sec * SAMPLE_RATE))
        max_len = total_samples - start_idx
        if max_len <= 200:
            continue
        if len(sig) > max_len:
            sig = sig[:max_len]
            fo = min(len(sig), int(SAMPLE_RATE * 0.02))
            for k in range(fo):
                sig[len(sig) - 1 - k] *= k / float(fo)

        gain_lin = (10.0 ** (gain_db / 20.0)) * master_lin
        for k, val in enumerate(sig):
            mix[start_idx + k] += val * gain_lin
        placed += 1

    if placed == 0:
        return None

    peak = max((abs(x) for x in mix), default=0.0)
    if peak > 0.85:
        thresh = 0.85
        headroom = 0.96 - thresh
        mix = [
            x if abs(x) <= thresh else (thresh + headroom * math.tanh((abs(x) - thresh) / headroom)) * (1.0 if x >= 0.0 else -1.0)
            for x in mix
        ]

    fi = min(total_samples, int(SAMPLE_RATE * 0.004))
    fo = min(total_samples, int(SAMPLE_RATE * 0.025))
    for i in range(fi):
        mix[i] *= i / float(fi)
    for i in range(fo):
        mix[total_samples - 1 - i] *= i / float(fo)

    pcm = array.array("h", (max(-32768, min(32767, int(round(x * 32767.0)))) for x in mix))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_wav = OUT_DIR / f"{day_id}_manual.wav"

    fx_cfg = normalize_fx(fx)
    if not _fx_is_active(fx_cfg):
        with wave.open(str(out_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm.tobytes())
        return out_wav

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        dry_tmp = Path(tf.name)
    try:
        with wave.open(str(dry_tmp), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm.tobytes())
        _apply_fx_ffmpeg(dry_tmp, out_wav, fx_cfg, full_dur)
    finally:
        dry_tmp.unlink(missing_ok=True)
    return out_wav


if __name__ == "__main__":
    # Quick CLI smoke test
    sp = json.loads((REPO_ROOT / "data" / "sound_plan.json").read_text(encoding="utf-8"))
    print(f"Loaded {len(sp.get('days', {}))} days from sound_plan.json")
