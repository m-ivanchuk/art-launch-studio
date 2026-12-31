#!/usr/bin/env python3
"""
Resumable zero-dependency uploader for syncing project MP4 renders
to Cloudflare R2 Free Tier (10 GB storage, $0 egress).

Usage:
    python3 scripts/sync_r2.py --dry-run
    python3 scripts/sync_r2.py
    python3 scripts/sync_r2.py --limit 5 --verify-public
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from project_ctx import load_project  # noqa: E402
from publish_lib.http_utils import HttpError, http_request, load_dotenv  # noqa: E402
from publish_lib.r2_client import R2Client  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync project MP4 videos to Cloudflare R2.")
    parser.add_argument("--project", default="", help="Project slug inside projects/<slug>/")
    parser.add_argument(
        "--variant",
        choices=["vertical", "square"],
        default="vertical",
        help="Default media folder when --source-dir is omitted (vertical=shorts/videos, square=square)",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help="Optional override local folder containing rendered .mp4 files",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show what would be uploaded without network writes")
    parser.add_argument("--key-prefix", default="", help="Override R2_KEY_PREFIX (e.g. 'square')")
    parser.add_argument("--limit", type=int, default=0, help="Upload at most N files (0 = all)")
    parser.add_argument("--force", action="store_true", help="Re-upload even if remote size matches")
    parser.add_argument("--verify-public", action="store_true", help="HEAD-check public R2_PUBLIC_BASE_URL after upload")
    args = parser.parse_args()

    load_dotenv(REPO_ROOT / ".env")
    ctx = load_project(args.project or None)
    source_dir = args.source_dir or (ctx.square_dir if args.variant == "square" else ctx.shorts_videos_dir)

    if not source_dir.is_dir():
        print(f"ERROR: Source directory not found: {source_dir}", file=sys.stderr)
        return 1

    local_files = sorted(source_dir.glob("*.mp4"))
    total_bytes = sum(p.stat().st_size for p in local_files)
    print(f"Local pack [{ctx.slug}]: {len(local_files)} MP4 files ({total_bytes / (1024 ** 3):.2f} GB) in {source_dir}")

    r2 = R2Client.from_env()
    if r2 is not None and args.key_prefix.strip():
        r2.key_prefix = args.key_prefix.strip().strip("/")
    if r2 is None:
        if args.dry_run:
            pref = args.key_prefix.strip().strip("/") or "videos"
            print("[DRY-RUN] R2 credentials not set in .env yet — would upload all "
                  f"{len(local_files)} files ({total_bytes / (1024 ** 3):.2f} GB) to prefix '{pref}/'.")
            return 0
        print(
            "ERROR: Missing R2 env vars. Fill R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, "
            "R2_SECRET_ACCESS_KEY, R2_BUCKET (and R2_PUBLIC_BASE_URL) in .env",
            file=sys.stderr,
        )
        return 1

    print(f"Listing existing objects in r2://{r2.bucket}/{r2.key_prefix}/ ...")
    remote_objects = r2.list_objects()
    print(f"Found {len(remote_objects)} existing objects in R2.")

    to_upload: list[tuple[Path, str, int]] = []
    skipped = 0
    for path in local_files:
        key = r2.object_key(path.name)
        size = path.stat().st_size
        if not args.force and remote_objects.get(key) == size:
            skipped += 1
            continue
        to_upload.append((path, key, size))

    if args.limit > 0:
        to_upload = to_upload[: args.limit]

    upload_bytes = sum(sz for _, _, sz in to_upload)
    print(
        f"Plan: skip {skipped} unchanged, upload {len(to_upload)} files "
        f"({upload_bytes / (1024 ** 2):.1f} MB)."
    )

    if args.dry_run:
        for path, key, size in to_upload[:10]:
            print(f"  [DRY-RUN] PUT {key} ({size / (1024 ** 2):.2f} MB)")
        if len(to_upload) > 10:
            print(f"  ... and {len(to_upload) - 10} more files")
        return 0

    started = time.time()
    uploaded = 0
    uploaded_bytes = 0
    for idx, (path, key, size) in enumerate(to_upload, start=1):
        t0 = time.time()
        r2.put_file(path, key=key, content_type="video/mp4")
        elapsed = time.time() - t0
        uploaded += 1
        uploaded_bytes += size
        speed_mb = (size / (1024 ** 2)) / max(elapsed, 0.01)
        print(
            f"[{idx:03d}/{len(to_upload):03d}] Uploaded {key} "
            f"({size / (1024 ** 2):.2f} MB in {elapsed:.1f}s, {speed_mb:.1f} MB/s)"
        )

    total_time = time.time() - started
    print(
        f"Done: uploaded {uploaded} files ({uploaded_bytes / (1024 ** 2):.1f} MB) "
        f"in {total_time:.1f}s. Total synced: {skipped + uploaded}/{len(local_files)}."
    )

    if args.verify_public and local_files:
        sample = to_upload[0][0] if to_upload else local_files[0]
        pub_url = r2.public_url(sample.name)
        print(f"Verifying public URL via HEAD: {pub_url}")
        try:
            status, headers, _ = http_request("HEAD", pub_url, timeout=30)
            clen = int(headers.get("content-length", "0"))
            print(f"OK! HTTP {status}, Content-Length={clen} (expected {sample.stat().st_size})")
        except HttpError as exc:
            print(f"WARNING: Public URL check failed: {exc}", file=sys.stderr)
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
