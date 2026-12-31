#!/usr/bin/env python3
"""
Generate 20 pure beatless atmospheric ambient beds into `raw_sounds/Ambient/`
using Google Gemini API (`lyria-3-clip-preview`, 30s 44.1kHz stereo, $0.04/clip).

Zero external Python dependencies (uses stdlib urllib + Interactions REST API v1beta).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from publish_lib.http_utils import load_dotenv  # noqa: E402

AMBIENT_DIR = REPO_ROOT / "raw_sounds" / "Ambient"
MANIFEST_PATH = AMBIENT_DIR / "_ambient_manifest.json"
API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION = "2026-05-20"

# Positive beatless anchor (avoids mentioning drums/beats which can trigger leakage in diffusion audio models)
BEATLESS_TAIL = (
    "Pure beatless ambient drone and environmental field texture, free-time stillness, "
    "completely arrhythmic, sustained slow-moving wash, purely instrumental only, no vocals."
)

AMBIENT_SPECS: list[dict[str, str]] = [
    {
        "id": "01_city_street",
        "title_ru": "Городской эмбиент",
        "prompt": f"Calm distant twilight city street atmosphere, soft muffled traffic hum, gentle breeze between tall buildings, warm quiet urban air. {BEATLESS_TAIL}",
    },
    {
        "id": "02_creepy_forest",
        "title_ru": "Жутковатый лес",
        "prompt": f"Eerie dark nocturnal forest atmosphere, chilly wind rustling through tall pine trees, low bowed cello drone, mysterious misty woodland stillness. {BEATLESS_TAIL}",
    },
    {
        "id": "03_swamp_marsh",
        "title_ru": "Загадочное болото",
        "prompt": f"Mysterious foggy swamp and nocturnal marshland soundscape, humid night air, distant soft frogs and crickets, deep murky cello and wind drone. {BEATLESS_TAIL}",
    },
    {
        "id": "04_underwater_ocean",
        "title_ru": "Подводный мир",
        "prompt": f"Deep underwater ocean soundscape, warm muffled aquatic sub-bass resonance, slow drifting underwater currents, dreamy liquid glass shimmer. {BEATLESS_TAIL}",
    },
    {
        "id": "05_deep_space",
        "title_ru": "Открытый космос",
        "prompt": f"Weightless deep outer space soundscape, expansive cosmic synthesizer drone, soft stardust shimmer, vast serene zero-gravity nebula hum. {BEATLESS_TAIL}",
    },
    {
        "id": "06_winter_blizzard",
        "title_ru": "Зимняя метель",
        "prompt": f"Cold howling winter blizzard and snowstorm soundscape, sweeping icy wind gusts over snowdrifts, crisp frozen crystalline harmonic wash. {BEATLESS_TAIL}",
    },
    {
        "id": "07_cozy_campfire",
        "title_ru": "Уютная ночь у костра",
        "prompt": f"Cozy quiet midnight campfire soundscape, gentle warm crackling hearth embers, soft intimate acoustic night air, tranquil glowing warmth. {BEATLESS_TAIL}",
    },
    {
        "id": "08_rainy_window",
        "title_ru": "Дождь за окном",
        "prompt": f"Soft steady rain falling outside a quiet cozy room window, gentle continuous rainfall wash, muted indoor room warmth, wistful distant harmonic pad. {BEATLESS_TAIL}",
    },
    {
        "id": "09_horror_spooky",
        "title_ru": "Жуткий / Хэллоуин",
        "prompt": f"Spooky haunted attic Halloween soundscape, eerie ghostly bowed-string swells, hollow chilling breeze, dark gothic cinema suspense drone. {BEATLESS_TAIL}",
    },
    {
        "id": "10_robot_scifi_lab",
        "title_ru": "Кибер-лаборатория / Ретро-техника",
        "prompt": f"Retro sci-fi robotics laboratory soundscape, soft steady analog synthesizer hum, warm vintage mainframe room resonance, subtle electronic static glow. {BEATLESS_TAIL}",
    },
    {
        "id": "11_sunny_meadow",
        "title_ru": "Солнечный луг / Утро",
        "prompt": f"Bright peaceful sunny spring meadow morning soundscape, warm gentle outdoor breeze through grass, distant soft birdsong, serene sunlit harmonic air. {BEATLESS_TAIL}",
    },
    {
        "id": "12_volcano_rumble",
        "title_ru": "Вулкан / Рокот / Экшн",
        "prompt": f"Deep subterranean volcano rumble and dramatic cinematic tension soundscape, low seismic tectonic drone, glowing magma heat shimmer, heavy cavernous air. {BEATLESS_TAIL}",
    },
    {
        "id": "13_cartoon_whimsy",
        "title_ru": "Игривый мультяшный фон",
        "prompt": f"Light whimsical storybook animation atmosphere, ultra-soft airy celesta harmonics, warm gentle breathy flute-like pad, spacious floating fairy-tale air. {BEATLESS_TAIL}",
    },
    {
        "id": "14_psychedelic_morph",
        "title_ru": "Психоделический сюрреализм",
        "prompt": f"Surreal psychedelic drifting soundscape, slowly evolving warm tape-warbled analog synthesizer pad, hypnotic dreamy phaser wash, vintage art-film haze. {BEATLESS_TAIL}",
    },
    {
        "id": "15_cozy_cafe_kitchen",
        "title_ru": "Уютное кафе / Кухня",
        "prompt": f"Warm cozy quiet cafe and sunlit morning kitchen atmosphere, soft muted indoor room murmur, gentle comforting warm acoustic air. {BEATLESS_TAIL}",
    },
    {
        "id": "16_animator_studio",
        "title_ru": "Студия аниматора (аналоговый уют)",
        "prompt": f"Intimate quiet vintage film studio and artist room tone, ultra-soft warm analog tape hiss, gentle nostalgic cozy stillness, handmade indie film aura. {BEATLESS_TAIL}",
    },
    {
        "id": "17_desert_wind",
        "title_ru": "Пустынный ветер",
        "prompt": f"Vast open desert canyon dry wind soundscape, smooth airy warm sand gusts across wide horizon, solitary sun-baked dusty atmospheric hum. {BEATLESS_TAIL}",
    },
    {
        "id": "18_magical_dream",
        "title_ru": "Сказка / Магия / Сон",
        "prompt": f"Enchanted dreamy lullaby ambient soundscape, ethereal shimmering glass harmonica wash, warm floating cloud pad, luminous bedtime wonder. {BEATLESS_TAIL}",
    },
    {
        "id": "19_summer_night_crickets",
        "title_ru": "Тёплая летняя ночь",
        "prompt": f"Warm tranquil summer evening countryside soundscape, soft balmy twilight breeze, gentle distant crickets in tall grass, peaceful warm night air. {BEATLESS_TAIL}",
    },
    {
        "id": "20_festive_winter_sparkle",
        "title_ru": "Праздничная искра / Новый год",
        "prompt": f"Warm magical winter holiday night soundscape, soft twinkling crystalline wind-chime shimmer, cozy golden snow-glow drone, serene festive sparkle. {BEATLESS_TAIL}",
    },
]


def _extract_audio_from_response(resp: dict[str, Any]) -> tuple[bytes, str]:
    containers: list[list[dict[str, Any]]] = []
    for step in resp.get("steps") or []:
        if isinstance(step, dict) and isinstance(step.get("content"), list):
            containers.append(step["content"])
    if isinstance(resp.get("outputs"), list):
        containers.append(resp["outputs"])

    last_audio: tuple[str, str] | None = None
    for items in containers:
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "audio" and item.get("data"):
                last_audio = (item["data"], item.get("mime_type", "audio/mp3"))
            elif "audio" in str(item.get("mime_type", "")) and item.get("data"):
                last_audio = (item["data"], item.get("mime_type", "audio/mp3"))

    if not last_audio:
        raise RuntimeError(f"No audio payload found in response keys={list(resp.keys())}: {str(resp)[:500]}")

    b64_data, mime = last_audio
    return base64.b64decode(b64_data), mime


def generate_one(api_key: str, model: str, spec: dict[str, str], out_dir: Path, force: bool = False) -> dict[str, Any]:
    existing = next(
        (p for p in (out_dir / f"{spec['id']}.mp3", out_dir / f"{spec['id']}.wav") if p.is_file() and p.stat().st_size > 10000),
        None,
    )
    if existing and not force:
        return {"id": spec["id"], "title_ru": spec["title_ru"], "status": "skipped", "path": str(existing.relative_to(REPO_ROOT))}

    payload: dict[str, Any] = {"model": model, "input": spec["prompt"]}
    if model == "lyria-4":
        payload["response_format"] = {"type": "audio", "mime_type": "audio/wav"}

    req = urllib.request.Request(
        url=API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Api-Revision": API_REVISION,
            "x-goog-api-key": api_key,
        },
        method="POST",
    )

    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise RuntimeError(f"HTTP {exc.code} for {spec['id']}: {err_body[:600]}") from exc

    data = json.loads(raw)
    audio_bytes, mime = _extract_audio_from_response(data)
    ext = "wav" if "wav" in mime.lower() else "mp3"
    out_path = out_dir / f"{spec['id']}.{ext}"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(audio_bytes)
    elapsed = round(time.time() - t0, 1)
    return {
        "id": spec["id"],
        "title_ru": spec["title_ru"],
        "status": "generated",
        "model": model,
        "mime_type": mime,
        "size_kb": round(len(audio_bytes) / 1024.0, 1),
        "elapsed_sec": elapsed,
        "path": str(out_path.relative_to(REPO_ROOT)),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate 20 beatless ambient beds with Google Gemini Lyria.")
    parser.add_argument("--model", default="lyria-3-clip-preview", choices=["lyria-3-clip-preview", "lyria-3.5", "lyria-4"])
    parser.add_argument("--only", default="", help="Comma-separated IDs (e.g. 03_swamp_marsh)")
    parser.add_argument("--force", action="store_true", help="Overwrite existing ambient files")
    parser.add_argument("--workers", type=int, default=4, help="Parallel API requests (default: 4)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    load_dotenv(REPO_ROOT / ".env")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    only_set = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None
    targets = [s for s in AMBIENT_SPECS if (only_set is None or s["id"] in only_set)]
    if not targets:
        print(f"ERROR: No ambient IDs matched --only={args.only}", file=sys.stderr)
        return 1

    if args.dry_run:
        for s in targets:
            print(f"  [DRY-RUN] {s['id']:<26} ({s['title_ru']})")
        return 0

    if not api_key:
        print("ERROR: GEMINI_API_KEY not found in .env or environment", file=sys.stderr)
        return 1

    AMBIENT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Generating up to {len(targets)} beatless ambient clips with {args.model} (workers={args.workers})...", flush=True)

    def _run(spec: dict[str, str]) -> dict[str, Any]:
        try:
            res = generate_one(api_key, args.model, spec, AMBIENT_DIR, force=args.force)
            print(f"  [OK] {res['id']:<26} {res['status']:<9} -> {res['path']} ({res.get('size_kb', '-')} KB, {res.get('elapsed_sec', 0)}s)", flush=True)
            return res
        except Exception as exc:  # noqa: BLE001
            print(f"  [ERR] {spec['id']}: {exc}", file=sys.stderr, flush=True)
            return {"id": spec["id"], "title_ru": spec["title_ru"], "status": "error", "error": str(exc)}

    results: list[dict[str, Any]] = []
    if args.workers <= 1 or len(targets) == 1:
        results = [_run(s) for s in targets]
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            results = list(ex.map(_run, targets))

    MANIFEST_PATH.write_text(json.dumps({"model": args.model, "results": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    gen = sum(1 for r in results if r["status"] == "generated")
    skp = sum(1 for r in results if r["status"] == "skipped")
    err = sum(1 for r in results if r["status"] == "error")
    print(f"\nDone: {gen} generated, {skp} skipped, {err} errors.")
    return 0 if err == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
