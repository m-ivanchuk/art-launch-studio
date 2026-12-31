#!/usr/bin/env python3
"""
Render full-bleed 1:1 square (1080x1080) feed videos for X (Twitter) & Bluesky.

Extracts the native 1080x1080 artwork from `projects/<slug>/output/shorts/videos/`
(`crop=1080:1080:0:360`), copies the baked -14 LUFS audio losslessly (-c:a copy),
and overlays two minimal, unobtrusive corner marks:
  - Top-left: subtle `MY ART PROJECT` watermark (soft dark shadow + delicate outline
    so it reads cleanly on both dark and pure white backgrounds).
  - Bottom-right: compact dark frosted pill `DAY XXX / 365`.

Zero third-party Python dependencies (stdlib + ffmpeg + /usr/bin/swift).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from project_ctx import load_project  # noqa: E402

CTX = load_project()
WORKSPACE = CTX.project_dir
DEFAULT_INPUT_DIR = CTX.shorts_videos_dir
DEFAULT_OUTPUT_DIR = CTX.square_dir
DAY_RE = re.compile(r"^day_(\d+)", re.IGNORECASE)

SWIFT_OVERLAY_TEMPLATE = r"""
import Foundation
import AppKit
import CoreGraphics

// Usage: swift <script> <out.png> <day_label> <watermark>
guard CommandLine.arguments.count >= 4 else {
    fputs("Usage: sq_overlay <out.png> <day_label> <watermark>\n", stderr)
    exit(1)
}

let outPath = CommandLine.arguments[1]
let dayLabel = CommandLine.arguments[2]
let watermark = CommandLine.arguments[3]

let W: CGFloat = 1080
let H: CGFloat = 1080

guard let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: Int(W),
    pixelsHigh: Int(H),
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .calibratedRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
) else {
    fputs("Failed to create bitmap rep\n", stderr)
    exit(1)
}

NSGraphicsContext.saveGraphicsState()
guard let nsCtx = NSGraphicsContext(bitmapImageRep: rep) else {
    fputs("Failed to create graphics context\n", stderr)
    exit(1)
}
NSGraphicsContext.current = nsCtx
let cg = nsCtx.cgContext
cg.setAllowsAntialiasing(true)
cg.setShouldAntialias(true)
cg.setAllowsFontSmoothing(true)
cg.setShouldSmoothFonts(true)
cg.clear(CGRect(x: 0, y: 0, width: W, height: H))

/// Convert top-down rectangle (x, yTop, w, h) into AppKit bottom-left coordinates.
func topRect(_ x: CGFloat, _ yTop: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect {
    return CGRect(x: x, y: H - yTop - h, width: w, height: h)
}

func loadFont(names: [String], size: CGFloat, fallbackWeight: NSFont.Weight) -> NSFont {
    for n in names {
        if let f = NSFont(name: n, size: size) {
            return f
        }
    }
    return NSFont.systemFont(ofSize: size, weight: fallbackWeight)
}

// 1) Top-left subtle watermark: `MY ART PROJECT`
//    Draws a soft dark shadow + very delicate dark outer edge so it stays quiet on dark
//    frames while remaining readable on pure white paper.
if !watermark.isEmpty {
    let fontWM = loadFont(names: ["DINAlternate-Bold", "AvenirNext-Heavy", "HelveticaNeue-Bold"], size: 22, fallbackWeight: .bold)
    let para = NSMutableParagraphStyle()
    para.alignment = .left

    // First pass: soft dark halo shadow + delicate dark outline so white text pops gently
    // even on pure white paper without looking loud on dark scenes.
    let sh1 = NSShadow()
    sh1.shadowColor = NSColor(calibratedWhite: 0, alpha: 0.72)
    sh1.shadowBlurRadius = 10
    sh1.shadowOffset = NSSize(width: 0, height: -1)

    let sh2 = NSShadow()
    sh2.shadowColor = NSColor(calibratedWhite: 0, alpha: 0.55)
    sh2.shadowBlurRadius = 4
    sh2.shadowOffset = NSSize(width: 0, height: -1)

    let strokeAttrs: [NSAttributedString.Key: Any] = [
        .font: fontWM,
        .strokeColor: NSColor(calibratedWhite: 0, alpha: 0.46),
        .strokeWidth: 3.4, // positive = stroke only, drawn underneath fill
        .kern: 2.4,
        .paragraphStyle: para,
        .shadow: sh1
    ]
    let haloAttrs: [NSAttributedString.Key: Any] = [
        .font: fontWM,
        .foregroundColor: NSColor(calibratedWhite: 0, alpha: 0.35),
        .kern: 2.4,
        .paragraphStyle: para,
        .shadow: sh2
    ]
    let fillAttrs: [NSAttributedString.Key: Any] = [
        .font: fontWM,
        .foregroundColor: NSColor(calibratedWhite: 1.0, alpha: 0.90),
        .kern: 2.4,
        .paragraphStyle: para
    ]

    let strokeStr = NSAttributedString(string: watermark, attributes: strokeAttrs)
    let haloStr = NSAttributedString(string: watermark, attributes: haloAttrs)
    let fillStr = NSAttributedString(string: watermark, attributes: fillAttrs)
    let sz = fillStr.size()
    let rect = topRect(28, 26, sz.width + 24, sz.height + 6)
    haloStr.draw(in: rect)
    strokeStr.draw(in: rect)
    fillStr.draw(in: rect)
}

// 2) Bottom-right compact frosted day pill: `DAY XXX / 365`
if !dayLabel.isEmpty {
    let fontDay = loadFont(names: ["DINAlternate-Bold", "AvenirNext-Heavy", "HelveticaNeue-Bold"], size: 21, fallbackWeight: .bold)
    let para = NSMutableParagraphStyle()
    para.alignment = .center
    let attrs: [NSAttributedString.Key: Any] = [
        .font: fontDay,
        .foregroundColor: NSColor(calibratedWhite: 1.0, alpha: 0.96),
        .kern: 1.8,
        .paragraphStyle: para
    ]
    let attrStr = NSAttributedString(string: dayLabel, attributes: attrs)
    let sz = attrStr.size()

    let pillH: CGFloat = 38
    let pillW = sz.width + 30
    let pillX = W - 28 - pillW
    let pillYTop = H - 32 - pillH
    let pillRect = topRect(pillX, pillYTop, pillW, pillH)
    let path = CGPath(roundedRect: pillRect, cornerWidth: pillH / 2, cornerHeight: pillH / 2, transform: nil)

    cg.saveGState()
    cg.setShadow(offset: CGSize(width: 0, height: -2), blur: 10, color: NSColor(calibratedWhite: 0, alpha: 0.35).cgColor)
    cg.addPath(path)
    cg.setFillColor(NSColor(calibratedWhite: 0.0, alpha: 0.44).cgColor)
    cg.fillPath()
    cg.restoreGState()

    cg.saveGState()
    cg.addPath(path)
    cg.setStrokeColor(NSColor(calibratedWhite: 1.0, alpha: 0.25).cgColor)
    cg.setLineWidth(1.2)
    cg.strokePath()
    cg.restoreGState()

    let txtRect = topRect(pillX, pillYTop + (pillH - sz.height) / 2 + 1, pillW, sz.height + 2)
    attrStr.draw(in: txtRect)
}

NSGraphicsContext.restoreGraphicsState()

guard let pngData = rep.representation(using: .png, properties: [:]) else {
    fputs("Failed to encode PNG\n", stderr)
    exit(1)
}

do {
    try pngData.write(to: URL(fileURLWithPath: outPath))
} catch {
    fputs("Failed to write PNG: \(error)\n", stderr)
    exit(1)
}
"""


def parse_day_list(raw: str) -> set[int]:
    days: set[int] = set()
    for part in raw.split(","):
        s = part.strip()
        if not s:
            continue
        if ".." in s:
            a_s, b_s = s.split("..", 1)
            a, b = int(a_s), int(b_s)
            for d in range(min(a, b), max(a, b) + 1):
                days.add(d)
        elif "-" in s:
            a_s, b_s = s.split("-", 1)
            a, b = int(a_s), int(b_s)
            for d in range(min(a, b), max(a, b) + 1):
                days.add(d)
        else:
            days.add(int(s))
    return days


def compile_overlay_binary(swift_script: Path, cache_dir: Path, bin_path: Path) -> Path | None:
    """Compile Swift overlay generator once for ultra-fast 365-video batch runs."""
    res = subprocess.run(
        [
            "/usr/bin/swiftc",
            "-O",
            "-module-cache-path",
            str(cache_dir),
            str(swift_script),
            "-o",
            str(bin_path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0 and bin_path.exists():
        return bin_path
    return None


def build_overlay_png(
    swift_script: Path,
    swift_bin: Path | None,
    cache_dir: Path,
    out_png: Path,
    day_label: str,
    watermark: str,
) -> None:
    if swift_bin is not None:
        cmd = [str(swift_bin), str(out_png), day_label, watermark]
    else:
        cmd = [
            "/usr/bin/swift",
            "-module-cache-path",
            str(cache_dir),
            str(swift_script),
            str(out_png),
            day_label,
            watermark,
        ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_png.exists():
        raise RuntimeError(
            f"Swift overlay failed (exit {res.returncode}):\n{res.stderr.strip()}"
        )


def render_one(
    src: Path,
    out_path: Path,
    day_num: int,
    watermark: str,
    swift_script: Path,
    swift_bin: Path | None,
    cache_dir: Path,
    skip_existing: bool,
) -> dict:
    if skip_existing and out_path.exists() and out_path.stat().st_size > 10000:
        return {"day": day_num, "ok": True, "skipped": True, "out": str(out_path)}

    day_label = f"DAY {day_num:03d} / 365"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_name(f".__tmp_{out_path.name}")
    tmp_out.unlink(missing_ok=True)

    filter_complex = (
        "[0:v]crop=1080:1080:0:360,format=yuv420p[sq];"
        "[sq][1:v]overlay=0:0:format=auto[vout]"
    )

    with tempfile.TemporaryDirectory() as tmp:
        overlay_png = Path(tmp) / "overlay.png"
        build_overlay_png(swift_script, swift_bin, cache_dir, overlay_png, day_label, watermark)

        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-i",
            str(overlay_png),
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "0:a:0?",
            "-c:a",
            "copy",
            "-r",
            "30",
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-level",
            "4.1",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(tmp_out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
            tmp_out.unlink(missing_ok=True)
            return {
                "day": day_num,
                "ok": False,
                "error": res.stderr.strip()[:400],
            }

    tmp_out.replace(out_path)
    return {
        "day": day_num,
        "ok": True,
        "skipped": False,
        "out": str(out_path),
        "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render full-bleed 1:1 (1080x1080) feed videos for X & Bluesky."
    )
    parser.add_argument("--input-dir", type=Path, default=DEFAULT_INPUT_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--only-days", default="", help="e.g. '1,6' or '1..14'.")
    parser.add_argument("--all", action="store_true", help="Render all videos in --input-dir.")
    parser.add_argument("--watermark", default="MY ART PROJECT")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--skip-existing", action="store_true")
    args = parser.parse_args()

    if not args.all and not args.only_days.strip():
        raise SystemExit("Specify --only-days (e.g. --only-days 1,6) or --all")

    selected_days = None if args.all else parse_day_list(args.only_days)
    jobs: list[tuple[int, Path, Path]] = []
    for p in sorted(args.input_dir.glob("day_*.mp4")):
        m = DAY_RE.match(p.name)
        if not m:
            continue
        day_num = int(m.group(1))
        if selected_days is not None and day_num not in selected_days:
            continue
        jobs.append((day_num, p, args.output_dir / p.name))

    if not jobs:
        raise SystemExit(f"No matching day_*.mp4 files found in {args.input_dir}")

    cache_dir = Path(tempfile.gettempdir()) / "swift_module_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as swift_tmp:
        swift_script = Path(swift_tmp) / "sq_overlay.swift"
        swift_script.write_text(SWIFT_OVERLAY_TEMPLATE, encoding="utf-8")
        bin_path = Path(swift_tmp) / "sq_overlay_bin"
        swift_bin = compile_overlay_binary(swift_script, cache_dir, bin_path)
        if swift_bin is not None:
            print("Compiled Swift overlay helper binary (fast mode).", flush=True)
        else:
            print("Using interpreted Swift overlay helper.", flush=True)

        print(f"Rendering {len(jobs)} square 1:1 video(s) -> {args.output_dir} ...", flush=True)
        results: list[dict] = []
        if len(jobs) == 1:
            d, src, dst = jobs[0]
            results.append(
                render_one(src, dst, d, args.watermark, swift_script, swift_bin, cache_dir, args.skip_existing)
            )
        else:
            done = 0
            ok_live = 0
            err_live = 0
            with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
                futs = [
                    ex.submit(
                        render_one,
                        src,
                        dst,
                        d,
                        args.watermark,
                        swift_script,
                        swift_bin,
                        cache_dir,
                        args.skip_existing,
                    )
                    for d, src, dst in jobs
                ]
                for fut in as_completed(futs):
                    r = fut.result()
                    results.append(r)
                    done += 1
                    if r["ok"]:
                        ok_live += 1
                    else:
                        err_live += 1
                        print(f"  [FAIL] day_{r['day']:03d}: {r.get('error')}", flush=True)
                    if done % 25 == 0 or done == len(jobs):
                        print(f"  Progress: {done}/{len(jobs)} (ok={ok_live}, err={err_live})", flush=True)

        ok_n = sum(1 for r in results if r["ok"])
        err_n = len(results) - ok_n
        if len(jobs) <= 20:
            for r in sorted(results, key=lambda x: x["day"]):
                if r["ok"]:
                    if r.get("skipped"):
                        print(f"  [SKIP] day_{r['day']:03d}")
                    else:
                        print(f"  [OK] day_{r['day']:03d} -> {r['out']} ({r['size_mb']:.2f} MB)")
                else:
                    print(f"  [FAIL] day_{r['day']:03d}: {r.get('error')}")
        print(f"Done: {ok_n}/{len(results)} OK, {err_n} failed.", flush=True)
        if err_n:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
