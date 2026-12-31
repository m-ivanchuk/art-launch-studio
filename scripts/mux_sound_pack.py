#!/usr/bin/env python3
"""
Fast lossless-video audio muxer (`-c:v copy`) for Art Launch Studio.

Reads `data/sound_plan.json` (Layer 1: `audio_rel` + optional Layer 2: `ambient_rel` at `ambient_gain_db`),
loops short audio smoothly to match the exact video duration, mixes both layers,
normalizes to social-media loudness (-14 LUFS / -1.0 dBTP), and muxes into
`projects/<slug>/output/shorts/videos/day_XXX_2027-MM-DD.mp4` WITHOUT re-encoding video!

Usage:
    # Preview what would be muxed:
    python3 scripts/mux_sound_pack.py --dry-run

    # Mux only approved days (safe partial test):
    python3 scripts/mux_sound_pack.py --only-approved

    # Mux all 365 days that have an audio track (approved + auto_sfx + manual_sfx + bounced_matched):
    python3 scripts/mux_sound_pack.py
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
YT_CSV = REPO_ROOT / "output" / "shorts" / "youtube_shorts.csv"
SOUND_PLAN_PATH = REPO_ROOT / "data" / "sound_plan.json"


def _resolve(rel_or_abs: str) -> Path | None:
    if not rel_or_abs:
        return None
    p = Path(rel_or_abs)
    if not p.is_absolute():
        p = REPO_ROOT / p
    return p if p.is_file() else None


def _probe_audio_dur(path: Path) -> float:
    try:
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=5,
        )
        return float(pr.stdout.strip())
    except Exception:
        return 0.0


def _layer_input_and_trim(path: Path, start_sec: float, dur: float, pitch_st: float = 0.0) -> tuple[list[str], str]:
    s = max(0.0, float(start_sec or 0.0))
    st = max(-12.0, min(12.0, float(pitch_st or 0.0)))
    if abs(st) < 0.005:
        if s <= 0.01:
            return ["-stream_loop", "-1", "-i", str(path)], f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS"
        adur = _probe_audio_dur(path)
        if adur > 0.0 and (s + dur + 0.2) <= adur:
            return ["-ss", f"{s:.3f}", "-i", str(path)], f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS"
        eff_s = (s % adur) if adur > 0.0 else s
        return ["-stream_loop", "-1", "-i", str(path)], f"atrim=start={eff_s:.3f}:duration={dur:.3f},asetpts=PTS-STARTPTS"

    # Varispeed pitch shift within ±1 octave (matches HTMLAudioElement preservesPitch=false 1-to-1)
    ratio = 2.0 ** (st / 12.0)
    src_need = dur * ratio + 0.2
    adur = _probe_audio_dur(path)
    pitch_chain = f"aformat=sample_rates=48000:channel_layouts=stereo,asetrate={48000.0 * ratio:.3f},aresample=48000,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS"
    if s > 0.01 and adur > 0.0 and (s + src_need + 0.2) <= adur:
        return ["-ss", f"{s:.3f}", "-i", str(path)], f"atrim=0:{src_need:.3f},asetpts=PTS-STARTPTS,{pitch_chain}"
    eff_s = (s % adur) if (s > 0.01 and adur > 0.0) else 0.0
    return ["-stream_loop", "-1", "-i", str(path)], f"atrim=start={eff_s:.3f}:duration={src_need:.3f},asetpts=PTS-STARTPTS,{pitch_chain}"


def _manual_events_sig(rec: dict[str, Any]) -> str:
    evs = rec.get("manual_sfx_events") or []
    if not isinstance(evs, list) or not evs:
        return ""
    norm = [
        (
            str(e.get("sfx_id", "")),
            str(e.get("rel_path", "")),
            round(float(e.get("t", 0.0) or 0.0), 3),
            round(float(e.get("gain_db", 0.0) or 0.0), 1),
            round(float(e.get("pitch_st", 0.0) or 0.0), 1),
        )
        for e in evs
        if isinstance(e, dict)
    ]
    norm.sort()
    return hashlib.sha256(json.dumps(norm).encode("utf-8")).hexdigest()[:10]


def _manual_fx_sig(rec: dict[str, Any]) -> str:
    fx = rec.get("manual_sfx_fx")
    if not isinstance(fx, dict) or not fx:
        return ""
    norm = {
        "eq_enabled": bool(fx.get("eq_enabled", True)),
        "eq_low_cut": round(float(fx.get("eq_low_cut", 20) or 20), 0),
        "eq_high_cut": round(float(fx.get("eq_high_cut", 20000) or 20000), 0),
        "eq_lm_freq": round(float(fx.get("eq_lm_freq", 320) or 320), 0),
        "eq_lm_gain": round(float(fx.get("eq_lm_gain", 0) or 0), 1),
        "eq_lm_q": round(float(fx.get("eq_lm_q", 1.4) or 1.4), 2),
        "eq_hm_freq": round(float(fx.get("eq_hm_freq", 2800) or 2800), 0),
        "eq_hm_gain": round(float(fx.get("eq_hm_gain", 0) or 0), 1),
        "eq_hm_q": round(float(fx.get("eq_hm_q", 1.4) or 1.4), 2),
        "reverb_preset": str(fx.get("reverb_preset", "off") or "off"),
        "reverb_decay": round(float(fx.get("reverb_decay", 1.8) or 1.8), 2),
        "reverb_mix": round(float(fx.get("reverb_mix", 0) or 0), 0),
    }
    return hashlib.sha256(json.dumps(norm, sort_keys=True).encode("utf-8")).hexdigest()[:8]


def _normalize_eq(raw: Any) -> dict[str, Any]:
    r = raw if isinstance(raw, dict) else {}
    return {
        "eq_enabled": bool(r.get("eq_enabled", True)),
        "eq_low_cut": max(20.0, min(800.0, float(r.get("eq_low_cut", 20.0) or 20.0))),
        "eq_high_cut": max(1500.0, min(20000.0, float(r.get("eq_high_cut", 20000.0) or 20000.0))),
        "eq_lm_freq": max(100.0, min(1200.0, float(r.get("eq_lm_freq", 320.0) or 320.0))),
        "eq_lm_gain": max(-12.0, min(12.0, float(r.get("eq_lm_gain", 0.0) or 0.0))),
        "eq_lm_q": max(0.5, min(6.0, float(r.get("eq_lm_q", 1.4) or 1.4))),
        "eq_hm_freq": max(1000.0, min(8000.0, float(r.get("eq_hm_freq", 2800.0) or 2800.0))),
        "eq_hm_gain": max(-12.0, min(12.0, float(r.get("eq_hm_gain", 0.0) or 0.0))),
        "eq_hm_q": max(0.5, min(6.0, float(r.get("eq_hm_q", 1.4) or 1.4))),
    }


def _eq_is_active(eq: dict[str, Any]) -> bool:
    return bool(eq.get("eq_enabled", True)) and (
        eq["eq_low_cut"] > 22.0
        or eq["eq_high_cut"] < 19800.0
        or abs(eq["eq_lm_gain"]) >= 0.05
        or abs(eq["eq_hm_gain"]) >= 0.05
    )


def _eq_filter_chain(eq: dict[str, Any]) -> list[str]:
    if not _eq_is_active(eq):
        return []
    parts: list[str] = []
    if eq["eq_low_cut"] > 22.0:
        parts.append(f"highpass=f={eq['eq_low_cut']:.1f}:poles=2")
    if abs(eq["eq_lm_gain"]) >= 0.05:
        parts.append(f"equalizer=f={eq['eq_lm_freq']:.1f}:t=q:w={eq['eq_lm_q']:.2f}:g={eq['eq_lm_gain']:.1f}")
    if abs(eq["eq_hm_gain"]) >= 0.05:
        parts.append(f"equalizer=f={eq['eq_hm_freq']:.1f}:t=q:w={eq['eq_hm_q']:.2f}:g={eq['eq_hm_gain']:.1f}")
    if eq["eq_high_cut"] < 19800.0:
        parts.append(f"lowpass=f={eq['eq_high_cut']:.1f}:poles=2")
    return parts


def _normalize_mix_fx(rec: dict[str, Any]) -> dict[str, Any]:
    mf = rec.get("mix_fx") if isinstance(rec.get("mix_fx"), dict) else {}
    legacy = rec.get("manual_sfx_fx") if isinstance(rec.get("manual_sfx_fx"), dict) else {}
    preset = str(mf.get("reverb_preset", legacy.get("reverb_preset", "off")) or "off").lower()
    if preset not in ("hall", "stage", "plate", "cathedral"):
        preset = "off"
    def_send_l3 = float(legacy.get("reverb_mix", 0.0) or 0.0) if not mf else 0.0
    return {
        "eq_l1": _normalize_eq(mf.get("eq_l1")),
        "eq_l2": _normalize_eq(mf.get("eq_l2")),
        "eq_l3": _normalize_eq(mf.get("eq_l3") or legacy),
        "reverb_preset": preset,
        "reverb_decay": max(0.3, min(6.0, float(mf.get("reverb_decay", legacy.get("reverb_decay", 1.8)) or 1.8))),
        "reverb_return": max(0.0, min(100.0, float(mf.get("reverb_return", 70.0 if preset != "off" else 70.0) or 0.0))),
        "send_l1": max(0.0, min(100.0, float(mf.get("send_l1", 0.0) or 0.0))),
        "send_l2": max(0.0, min(100.0, float(mf.get("send_l2", 0.0) or 0.0))),
        "send_l3": max(0.0, min(100.0, float(mf.get("send_l3", def_send_l3) or 0.0))),
    }


def _mix_fx_sig(rec: dict[str, Any]) -> str:
    mf = _normalize_mix_fx(rec)
    return hashlib.sha256(json.dumps(mf, sort_keys=True).encode("utf-8")).hexdigest()[:10]


def compute_bake_signature(rec: dict[str, Any]) -> str:
    """Deterministic fingerprint of Layer 1 + Layer 2 + Layer 3 (manual timeline) + mix_fx to detect stale MP4 bakes."""
    p1 = _resolve(rec.get("audio_rel", ""))
    p2 = _resolve(rec.get("ambient_rel", ""))
    man_sig = _manual_events_sig(rec)
    fx_sig = _manual_fx_sig(rec) if man_sig else ""
    mfx_sig = _mix_fx_sig(rec) if (rec.get("mix_fx") or rec.get("manual_sfx_fx")) else ""
    if not p1 and not p2 and not man_sig:
        return ""
    m1 = int(p1.stat().st_mtime) if p1 else 0
    s1 = int(p1.stat().st_size) if p1 else 0
    m2 = int(p2.stat().st_mtime) if p2 else 0
    s2 = int(p2.stat().st_size) if p2 else 0
    g1 = round(float(rec.get("gain_db", 0.0) or 0.0), 1)
    g2 = round(float(rec.get("ambient_gain_db", -14.0) if rec.get("ambient_gain_db") is not None else -14.0), 1)
    st1 = round(max(0.0, float(rec.get("audio_start_sec", 0.0) or 0.0)), 2)
    st2 = round(max(0.0, float(rec.get("ambient_start_sec", 0.0) or 0.0)), 2)
    # 0.01 st = 1 cent resolution (fine tempo-matching via varispeed)
    pt1 = round(max(-12.0, min(12.0, float(rec.get("audio_pitch_st", 0.0) or 0.0))), 2)
    pt2 = round(max(-12.0, min(12.0, float(rec.get("ambient_pitch_st", 0.0) or 0.0))), 2)
    raw = f"{rec.get('audio_mode','')}|{rec.get('audio_rel','')}|{m1}:{s1}|{g1}|{st1}|{pt1}|{rec.get('ambient_rel','')}|{m2}:{s2}|{g2}|{st2}|{pt2}|man:{man_sig}|mg:{round(float(rec.get('manual_sfx_gain_db', 0.0) or 0.0), 1)}|fx:{fx_sig}|mfx:{mfx_sig}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def mux_one(row: dict[str, str], rec: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
    did = row["id"]
    dur = float(row["duration_sec"])
    video_path = (REPO_ROOT / row["rel_path"]) if (REPO_ROOT / row["rel_path"]).is_file() else (REPO_ROOT / "output" / "shorts" / "videos" / row["filename"])
    if not video_path.is_file():
        return {"id": did, "ok": False, "error": f"video missing: {video_path}"}

    layer1 = _resolve(rec.get("audio_rel", ""))
    layer2 = _resolve(rec.get("ambient_rel", ""))
    manual_events = rec.get("manual_sfx_events") or []
    mfx = _normalize_mix_fx(rec)
    layer3: Path | None = None
    if manual_events and not dry_run:
        try:
            sys.path.insert(0, str(REPO_ROOT / "scripts"))
            import render_manual_sfx as rms
            # Render dry Layer 3 (per-layer EQ + shared post-fader reverb applied below in unified mix graph!)
            layer3 = rms.render_manual_sfx_track(
                did,
                manual_events,
                dur,
                fx=None if rec.get("mix_fx") else rec.get("manual_sfx_fx"),
                master_gain_db=float(rec.get("manual_sfx_gain_db", 0.0) or 0.0),
            )
        except Exception as e:
            return {"id": did, "ok": False, "error": f"manual sfx render failed: {e}"}

    # When Layer 1 is `auto_foley` and the user has customized `manual_sfx_events`,
    # the manual timeline REPLACES Auto-Foley (never double-plays Layer 1 + Layer 3!).
    # When Layer 1 is `mirelo` / `mmaudio` / `bounced`, Layer 3 is additive on top.
    audio_mode = rec.get("audio_mode", "auto_foley")
    if (layer3 or (dry_run and manual_events)) and audio_mode == "auto_foley":
        layer1 = None

    if not layer1 and not layer2 and not layer3 and not (dry_run and manual_events):
        return {"id": did, "ok": True, "skipped": True, "reason": "no audio assigned"}

    if dry_run:
        return {
            "id": did,
            "ok": True,
            "dry_run": True,
            "layer1": str(layer1.name) if layer1 else "",
            "layer2": str(layer2.name) if layer2 else "",
            "layer3_events": len(manual_events),
        }

    gain1_db = float(rec.get("gain_db", 0.0) or 0.0)
    gain2_db = float(rec.get("ambient_gain_db", -14.0) if rec.get("ambient_gain_db") is not None else -14.0)
    start1_sec = max(0.0, float(rec.get("audio_start_sec", 0.0) or 0.0))
    start2_sec = max(0.0, float(rec.get("ambient_start_sec", 0.0) or 0.0))
    pitch1_st = max(-12.0, min(12.0, float(rec.get("audio_pitch_st", 0.0) or 0.0)))
    pitch2_st = max(-12.0, min(12.0, float(rec.get("ambient_pitch_st", 0.0) or 0.0)))
    fade_out_start = max(0.0, round(dur - 0.12, 3))

    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(video_path)]
    f_parts: list[str] = []
    stream_labels: list[str] = []
    next_idx = 1

    vol1 = "volume=0" if gain1_db <= -29.5 else f"volume={gain1_db:+.1f}dB"
    vol2 = "volume=0" if gain2_db <= -29.5 else f"volume={gain2_db:+.1f}dB"

    dry_labels: list[str] = []
    send_labels: list[str] = []
    use_mfx = isinstance(rec.get("mix_fx"), dict) and bool(rec.get("mix_fx"))
    rev_on = use_mfx and mfx["reverb_preset"] != "off" and mfx["reverb_return"] >= 0.5

    def _add_layer(idx: int, trim_part: str, vol_part: str, eq_cfg: dict[str, Any], send_pct: float) -> None:
        eq_parts = _eq_filter_chain(eq_cfg) if use_mfx else []
        chain = ",".join([trim_part] + eq_parts + [vol_part, "aformat=sample_rates=48000:channel_layouts=stereo"])
        if rev_on and send_pct >= 0.5:
            sg = send_pct / 100.0
            f_parts.append(f"[{idx}:a]{chain},asplit=2[d{idx}][s{idx}pre]")
            f_parts.append(f"[s{idx}pre]volume={sg:.4f}[s{idx}]")
            dry_labels.append(f"[d{idx}]")
            send_labels.append(f"[s{idx}]")
        else:
            f_parts.append(f"[{idx}:a]{chain}[a{idx}]")
            dry_labels.append(f"[a{idx}]")

    if layer1:
        in1, trim1 = _layer_input_and_trim(layer1, start1_sec, dur, pitch1_st)
        cmd.extend(in1)
        _add_layer(next_idx, trim1, vol1, mfx["eq_l1"], mfx["send_l1"])
        next_idx += 1
    if layer2:
        in2, trim2 = _layer_input_and_trim(layer2, start2_sec, dur, pitch2_st)
        cmd.extend(in2)
        _add_layer(next_idx, trim2, vol2, mfx["eq_l2"], mfx["send_l2"])
        next_idx += 1
    if layer3:
        cmd.extend(["-i", str(layer3)])
        _add_layer(next_idx, f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS", "volume=0.0dB", mfx["eq_l3"], mfx["send_l3"])
        next_idx += 1

    stream_labels = list(dry_labels)
    ir_tmp: Path | None = None
    if rev_on and send_labels:
        import tempfile
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import render_manual_sfx as rms
        tf = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tf.close()
        ir_tmp = Path(tf.name)
        rms._write_reverb_ir_wav(ir_tmp, mfx["reverb_preset"], mfx["reverb_decay"], 48000)
        cmd.extend(["-i", str(ir_tmp)])
        ir_idx = next_idx
        next_idx += 1
        ret_g = (mfx["reverb_return"] / 100.0) * 0.72
        if len(send_labels) == 1:
            f_parts.append(f"{send_labels[0]}[{ir_idx}:a]afir=dry=10:wet=10:irnorm=1,volume={ret_g:.4f}[rev_out]")
        else:
            f_parts.append(f"{''.join(send_labels)}amix=inputs={len(send_labels)}:normalize=0:duration=longest,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[rev_sum]")
            f_parts.append(f"[rev_sum][{ir_idx}:a]afir=dry=10:wet=10:irnorm=1,volume={ret_g:.4f}[rev_out]")
        stream_labels.append("[rev_out]")

    if len(stream_labels) == 1:
        f_parts.append(
            f"{stream_labels[0]}afade=t=in:st=0:d=0.02,afade=t=out:st={fade_out_start:.3f}:d=0.12,"
            f"loudnorm=I=-14:TP=-1.0:LRA=11[aout]"
        )
    else:
        f_parts.append(
            f"{''.join(stream_labels)}amix=inputs={len(stream_labels)}:duration=first:normalize=0,"
            f"afade=t=in:st=0:d=0.02,afade=t=out:st={fade_out_start:.3f}:d=0.12,"
            f"loudnorm=I=-14:TP=-1.0:LRA=11[aout]"
        )

    tmp_out = video_path.with_name(f".__mux_{video_path.name}")
    if tmp_out.exists():
        tmp_out.unlink()

    cmd.extend([
        "-filter_complex", ";".join(f_parts),
        "-map", "0:v:0",
        "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        "-shortest",
        str(tmp_out),
    ])

    res = subprocess.run(cmd, capture_output=True, text=True)
    if ir_tmp and ir_tmp.exists():
        ir_tmp.unlink(missing_ok=True)
    if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size < 10000:
        if tmp_out.exists():
            tmp_out.unlink()
        return {"id": did, "ok": False, "error": res.stderr.strip()[:300]}

    tmp_out.replace(video_path)
    return {"id": did, "ok": True, "skipped": False, "baked_sig": compute_bake_signature(rec)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Mux Layer 1 + Layer 2 audio into 9:16 MP4 pack (-c:v copy).")
    parser.add_argument("--only-approved", action="store_true", help="Only mux days with status == approved")
    parser.add_argument("--only-unbaked", action="store_true", help="Skip days already baked with current audio/gains")
    parser.add_argument("--dry-run", action="store_true", help="Show mux plan without modifying MP4 files")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    sp_doc = json.loads(SOUND_PLAN_PATH.read_text(encoding="utf-8"))
    sp = sp_doc.get("days", {})
    with YT_CSV.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))

    jobs: list[tuple[dict[str, str], dict[str, Any]]] = []
    already_fresh = 0
    for row in rows:
        rec = sp.get(row["id"], {})
        st = rec.get("status", "pending")
        if st == "silent_ok":
            continue
        if args.only_approved and st != "approved":
            continue
        if not (rec.get("audio_rel") or rec.get("ambient_rel")):
            continue
        if args.only_unbaked and rec.get("baked") and rec.get("baked_sig") == compute_bake_signature(rec):
            already_fresh += 1
            continue
        jobs.append((row, rec))

    print(
        f"Muxing audio (-c:v copy, -14 LUFS) for {len(jobs)} video(s) "
        f"(already_fresh={already_fresh}, dry_run={args.dry_run})..."
    )
    ok = err = skip = 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for idx, res in enumerate(ex.map(lambda j: mux_one(j[0], j[1], args.dry_run), jobs), start=1):
            if not res["ok"]:
                err += 1
                print(f"  ERROR {res['id']}: {res.get('error')}", file=sys.stderr)
            elif res.get("skipped"):
                skip += 1
            else:
                ok += 1
                if not args.dry_run:
                    rec = sp.setdefault(res["id"], {})
                    rec["baked"] = True
                    rec["baked_at"] = now
                    rec["baked_sig"] = res.get("baked_sig", "")
            if idx % 50 == 0 or idx == len(jobs):
                print(f"  [{idx:03d}/{len(jobs):03d}] ok={ok} skip={skip} err={err}")

    if not args.dry_run and ok > 0:
        sp_doc["updated_at"] = now
        tmp = SOUND_PLAN_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(sp_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(SOUND_PLAN_PATH)

    print(f"Done! muxed={ok}, already_fresh={already_fresh}, skipped={skip}, errors={err}")
    return 0 if err == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
