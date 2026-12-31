#!/usr/bin/env python3
"""Scaffold a new isolated art project inside projects/<slug>/.

Example:
    python3 scripts/new_project.py my-series \
      --title "100 Days Around the World" \
      --handle "@myseries" \
      --days 100 \
      --start 2027-03-01 \
      --hashtags "#artproject,#illustration,#timelapse"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from project_ctx import create_project  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a new project inside projects/<slug>/.")
    parser.add_argument("slug", help="Folder name (lowercase letters, digits, '-' or '_')")
    parser.add_argument("--title", required=True, help="Display title of the project")
    parser.add_argument("--handle", default="", help="Social handle (e.g. @myseries)")
    parser.add_argument("--subtitle", default="Daily Art & Animation Series", help="Short subtitle")
    parser.add_argument("--watermark", default="", help="Corner watermark text (defaults to UPPERCASE title)")
    parser.add_argument("--start", default="2027-01-01", help="Launch date YYYY-MM-DD")
    parser.add_argument("--days", type=int, default=100, help="Total number of scheduled days")
    parser.add_argument("--publish-time-utc", default="16:00:00Z", help="Daily UTC time (HH:MM:SSZ)")
    parser.add_argument("--hashtags", default="#artproject,#2danimation,#digitalart", help="Comma-separated hashtags")
    parser.add_argument("--youtube-url", default="", help="Optional YouTube channel URL")
    parser.add_argument("--no-activate", action="store_true", help="Do not switch active project")
    args = parser.parse_args()

    tags = [t.strip() for t in args.hashtags.split(",") if t.strip()]
    try:
        ctx = create_project(
            slug=args.slug,
            title=args.title,
            handle=args.handle,
            subtitle=args.subtitle,
            watermark=args.watermark or None,
            launch_date=args.start,
            total_days=args.days,
            publish_time_utc=args.publish_time_utc,
            hashtags=tags,
            youtube_url=args.youtube_url,
            activate=not args.no_activate,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"\nCreated project: {ctx.title} ({ctx.slug})")
    print(f"  Folder     : {ctx.project_dir}")
    print(f"  Config     : {ctx.project_json_path}")
    print(f"  Sources    : {ctx.sources_dir}")
    print(f"  Media 1080 : {ctx.media_1080_dir}")
    print(f"  Outputs    : {ctx.output_dir}")
    print(f"  Data/Logs  : {ctx.data_dir} | {ctx.logs_dir}")
    print("\nNext steps:")
    print(f"  1. Put your raw artwork/videos into: projects/{ctx.slug}/sources/")
    print(f"  2. Launch Studio Hub:                python3 studio.py --project {ctx.slug}")
    print("  3. Follow the guides in:             docs/playbooks/\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
