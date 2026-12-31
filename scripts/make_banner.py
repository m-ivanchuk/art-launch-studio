#!/usr/bin/env python3
"""
Generates a 2560x1440 channel banner collage (for YouTube / X / Bluesky)
from 24 representative animations across the 365-day challenge.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
CATALOG_PATH = WORKSPACE / "data" / "catalog.json"
OUT_PATH = WORKSPACE / "assets" / "channel_banner_2560x1440.png"


def main():
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    challenge = [x for x in catalog["items"] if x["bucket"] == "challenge" and x.get("primary_path")]
    # Pick 24 evenly spaced days across the year
    step = max(1, len(challenge) // 24)
    picks = [challenge[i * step] for i in range(24)]

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        frames = []
        for idx, it in enumerate(picks):
            src = WORKSPACE / it["primary_path"]
            png = tmp_dir / f"f_{idx:02d}.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", "1.35", "-i", str(src),
                 "-frames:v", "1", "-vf", "scale=320:320:flags=lanczos", str(png)],
                check=True,
            )
            frames.append(png)

        # Build 8x3 grid = 2560x960, then pad vertically to 2560x1440 with dark matte #0D0E12
        inputs = []
        for f in frames:
            inputs.extend(["-i", str(f)])
        cols, rows = 8, 3
        layout_parts = []
        for r in range(rows):
            for c in range(cols):
                layout_parts.append(f"{c*320}_{r*320}")
        xstack_in = "".join(f"[{i}:v]" for i in range(24))
        filt = (
            f"{xstack_in}xstack=inputs=24:layout={'|'.join(layout_parts)}[grid];"
            "[grid]pad=2560:1440:0:240:color=#0D0E12[out]"
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", filt, "-map", "[out]", str(OUT_PATH)],
            check=True,
        )
    print(f"Saved banner: {OUT_PATH}")


if __name__ == "__main__":
    main()
