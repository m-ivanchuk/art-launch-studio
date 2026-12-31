"""Idempotent publish state ledger (projects/<slug>/data/publish_log.json) and manifest loader."""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DONE_STATUSES = {"published", "scheduled", "manual_scheduled", "manual_done", "skipped"}
SCHEDULED_LIKE_STATUSES = {"scheduled", "published", "manual_scheduled", "manual_done"}


@dataclass
class DayItem:
    day_number: int
    day_id: str  # e.g. "day_001"
    publish_date: str  # YYYY-MM-DD
    publish_datetime_utc: str  # YYYY-MM-DDT16:00:00Z
    filename: str
    rel_path: str
    width: int
    height: int
    duration_sec: float
    size_mb: float
    pinned_holiday: str
    yt_title: str
    yt_description: str
    yt_tags: list[str]
    category_id: str
    made_for_kids: bool
    tiktok_caption: str
    reels_caption: str
    project_title: str = "Art Project"
    total_days: int = 365
    default_hashtags: tuple[str, ...] = ("#artproject", "#2danimation")

    @property
    def clean_title(self) -> str:
        """Title without #shorts (suitable for Pinterest title and Snapchat caption)."""
        cleaned = self.yt_title.replace("#shorts", "").replace("#Shorts", "").strip(" -|")
        return " ".join(cleaned.split())

    @property
    def snapchat_caption(self) -> str:
        """Short <=160 char caption for Snapchat Spotlight."""
        base = self.clean_title
        tags = " ".join(self.default_hashtags[:2]) or "#artproject"
        candidate = f"{base} {tags}".strip()
        if len(candidate) <= 160:
            return candidate
        max_base = 160 - len(tags) - 2
        return f"{base[:max_base].rstrip()}… {tags}"

    @property
    def bluesky_alt(self) -> str:
        """Concise alt text for accessibility on Bluesky."""
        title = self.clean_title
        if title.startswith("Day "):
            return f"{self.project_title} — {title}"
        return f"{self.project_title} (Day {self.day_number:03d}/{self.total_days}): {title}"


def load_manifests(
    ctx_or_root: Any,
    *,
    project_title: str | None = None,
    total_days: int | None = None,
    default_hashtags: list[str] | tuple[str, ...] | None = None,
) -> list[DayItem]:
    """Load and merge youtube_shorts.csv and tiktok.csv from a ProjectContext or directory."""
    if hasattr(ctx_or_root, "yt_shorts_csv_path"):
        yt_csv = ctx_or_root.yt_shorts_csv_path
        tt_csv = ctx_or_root.tiktok_csv_path
        project_title = project_title or ctx_or_root.title
        total_days = total_days or ctx_or_root.total_days
        default_hashtags = tuple(default_hashtags or ctx_or_root.default_hashtags)
    else:
        base = Path(ctx_or_root)
        yt_csv = base / "output" / "shorts" / "youtube_shorts.csv"
        tt_csv = base / "output" / "shorts" / "tiktok.csv"
        project_title = project_title or "Art Project"
        total_days = total_days or 365
        default_hashtags = tuple(default_hashtags or ("#artproject", "#2danimation"))

    if not yt_csv.is_file() or not tt_csv.is_file():
        raise FileNotFoundError(
            f"Manifests not found: expected {yt_csv} and {tt_csv}"
        )

    tt_by_day: dict[int, dict[str, str]] = {}
    with tt_csv.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            tt_by_day[int(row["day_number"])] = row

    items: list[DayItem] = []
    with yt_csv.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            day_num = int(row["day_number"])
            tt_row = tt_by_day.get(day_num, {})
            tags = [t.strip() for t in row.get("yt_tags", "").split(",") if t.strip()]
            items.append(
                DayItem(
                    day_number=day_num,
                    day_id=row["id"],
                    publish_date=row["publish_date"],
                    publish_datetime_utc=row["publish_datetime_utc"],
                    filename=row["filename"],
                    rel_path=row["rel_path"],
                    width=int(row.get("width", 1080)),
                    height=int(row.get("height", 1920)),
                    duration_sec=float(row.get("duration_sec", 0)),
                    size_mb=float(row.get("size_mb", 0)),
                    pinned_holiday=row.get("pinned_holiday", ""),
                    yt_title=row["yt_title"],
                    yt_description=row["yt_description"],
                    yt_tags=tags,
                    category_id=str(row.get("category_id", "1") or "1"),
                    made_for_kids=str(row.get("made_for_kids", "false")).lower() == "true",
                    tiktok_caption=tt_row.get("tiktok_caption", ""),
                    reels_caption=tt_row.get("reels_caption", ""),
                    project_title=project_title,
                    total_days=total_days,
                    default_hashtags=default_hashtags,
                )
            )

    items.sort(key=lambda x: x.day_number)
    return items


class StateStore:
    """Atomic JSON state ledger stored in data/publish_log.json."""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, Any] = {"schema_version": 1, "updated_at": None, "days": {}}
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            self.data = {
                "schema_version": raw.get("schema_version", 1),
                "updated_at": raw.get("updated_at"),
                "days": raw.get("days", {}),
            }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data["updated_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp.replace(self.path)

    def get_entry(self, day_id: str, platform: str) -> dict[str, Any]:
        return self.data["days"].get(day_id, {}).get("platforms", {}).get(platform, {})

    def get_status(self, day_id: str, platform: str) -> str:
        return self.get_entry(day_id, platform).get("status", "")

    def is_done(self, day_id: str, platform: str) -> bool:
        return self.get_status(day_id, platform) in DONE_STATUSES

    def set_entry(
        self,
        day: DayItem,
        platform: str,
        *,
        status: str,
        remote_id: str | None = None,
        url: str | None = None,
        scheduled_for: str | None = None,
        error: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        day_rec = self.data["days"].setdefault(
            day.day_id,
            {
                "day_number": day.day_number,
                "publish_date": day.publish_date,
                "platforms": {},
            },
        )
        prev = day_rec["platforms"].get(platform, {})
        attempts = int(prev.get("attempts", 0)) + (1 if status == "failed" else 0)
        entry: dict[str, Any] = {
            "status": status,
            "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "attempts": attempts,
        }
        if remote_id or prev.get("remote_id"):
            entry["remote_id"] = remote_id or prev.get("remote_id")
        if url or prev.get("url"):
            entry["url"] = url or prev.get("url")
        if scheduled_for or prev.get("scheduled_for"):
            entry["scheduled_for"] = scheduled_for or prev.get("scheduled_for")
        if error:
            entry["last_error"] = error[:500]
        if note:
            entry["note"] = note
        day_rec["platforms"][platform] = entry
        return entry

    def get_youtube_url(self, day_id: str) -> str:
        return self.get_entry(day_id, "youtube").get("url", "")

    def queue_coverage(
        self,
        items: list[DayItem],
        platform: str,
        today: dt.date,
    ) -> tuple[int, str | None, list[DayItem]]:
        """
        Compute how many consecutive days starting from `today` (inclusive) are
        covered (scheduled/published/manual_scheduled/manual_done) for `platform`.

        Returns (consecutive_days_ahead_including_today, last_covered_date, uncovered_upcoming_items).
        """
        future = [it for it in items if dt.date.fromisoformat(it.publish_date) >= today]
        if not future:
            return 0, None, []

        consecutive = 0
        last_date: str | None = None
        for it in future:
            if self.get_status(it.day_id, platform) in SCHEDULED_LIKE_STATUSES:
                consecutive += 1
                last_date = it.publish_date
            else:
                break

        uncovered = [
            it for it in future
            if self.get_status(it.day_id, platform) not in SCHEDULED_LIKE_STATUSES
        ]
        return consecutive, last_date, uncovered


def parse_day_spec(spec: str) -> list[int]:
    """Parse specs like '1..14', '1-14', '1,2,5', '4..10,12' into sorted day numbers."""
    result: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if ".." in part:
            a, b = part.split("..", 1)
            lo, hi = int(a.strip()), int(b.strip())
            result.update(range(min(lo, hi), max(lo, hi) + 1))
        elif "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a.strip()), int(b.strip())
            result.update(range(min(lo, hi), max(lo, hi) + 1))
        else:
            result.add(int(part))
    return sorted(n for n in result if 1 <= n <= 365)
