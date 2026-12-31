#!/usr/bin/env python3
"""Central multi-project context resolver for Art Launch Studio.

Every project's data, media, configs, generated pages, outputs, and logs live
inside a single isolated directory: ``projects/<slug>/``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PROJECTS_DIR = REPO_ROOT / "projects"
TEMPLATE_DIR = PROJECTS_DIR / "_template"
ACTIVE_PROJECT_FILE = PROJECTS_DIR / ".active_project"

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,40}$")

DEFAULT_PLATFORMS: dict[str, dict[str, Any]] = {
    "youtube": {"enabled": True, "mode": "autopilot", "format": "9:16"},
    "instagram": {"enabled": True, "mode": "autopilot", "format": "9:16"},
    "threads": {"enabled": True, "mode": "autopilot", "format": "1:1"},
    "bluesky": {"enabled": True, "mode": "autopilot", "format": "1:1"},
    "pinterest": {"enabled": True, "mode": "manual", "format": "9:16"},
    "tiktok": {"enabled": True, "mode": "manual", "format": "9:16"},
}


def validate_slug(slug: str) -> str:
    clean = slug.strip().lower()
    if clean == "_template":
        raise ValueError("Slug '_template' is reserved for the starter template.")
    if not SLUG_RE.match(clean):
        raise ValueError(
            "Invalid project slug. Use 2-41 lowercase letters, digits, '-' or '_' (starting with a letter/digit)."
        )
    return clean


def list_projects(include_template: bool = False) -> list[dict[str, Any]]:
    """List available projects under ``projects/`` that contain ``project.json``."""
    out: list[dict[str, Any]] = []
    if not PROJECTS_DIR.is_dir():
        return out
    for p in sorted(PROJECTS_DIR.iterdir()):
        if not p.is_dir():
            continue
        if p.name.startswith("."):
            continue
        if p.name == "_template" and not include_template:
            continue
        cfg_path = p / "project.json"
        if not cfg_path.is_file():
            continue
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
        out.append({
            "slug": p.name,
            "title": cfg.get("title") or p.name,
            "subtitle": cfg.get("subtitle") or "",
            "handle": cfg.get("handle") or "",
            "launch_date": cfg.get("launch_date") or "",
            "total_days": int(cfg.get("total_days") or 365),
            "path": f"projects/{p.name}",
            "is_template": p.name == "_template",
        })
    return out


def set_active_project(slug: str) -> None:
    """Persist the active project slug locally (gitignored)."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    ACTIVE_PROJECT_FILE.write_text(slug.strip() + "\n", encoding="utf-8")


def resolve_project_slug(cli_slug: str | None = None) -> str:
    """Resolve active project slug: CLI > env > .active_project > first project > _template."""
    if cli_slug and cli_slug.strip():
        return cli_slug.strip()
    for env_key in ("PROJECT_SLUG", "ART_PROJECT"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return val
    if ACTIVE_PROJECT_FILE.is_file():
        saved = ACTIVE_PROJECT_FILE.read_text(encoding="utf-8").strip()
        if saved and (PROJECTS_DIR / saved / "project.json").is_file():
            return saved
    real_projects = list_projects(include_template=False)
    if real_projects:
        return real_projects[0]["slug"]
    return "_template"


@dataclass
class ProjectContext:
    repo_root: Path
    slug: str
    project_dir: Path
    config: dict[str, Any] = field(default_factory=dict)

    @property
    def is_template(self) -> bool:
        return self.slug == "_template"

    @property
    def title(self) -> str:
        return str(self.config.get("title") or self.slug)

    @property
    def subtitle(self) -> str:
        return str(self.config.get("subtitle") or "Daily Art & Animation Series")

    @property
    def handle(self) -> str:
        return str(self.config.get("handle") or "")

    @property
    def watermark(self) -> str:
        return str(self.config.get("watermark") or self.title.upper())

    @property
    def launch_date(self) -> str:
        return str(self.config.get("launch_date") or "2027-01-01")

    @property
    def total_days(self) -> int:
        try:
            return max(1, int(self.config.get("total_days") or 365))
        except (TypeError, ValueError):
            return 365

    @property
    def publish_time_utc(self) -> str:
        return str(self.config.get("publish_time_utc") or "16:00:00Z")

    @property
    def default_hashtags(self) -> list[str]:
        tags = self.config.get("default_hashtags") or []
        if isinstance(tags, str):
            return [t.strip() for t in tags.split(",") if t.strip()]
        return [str(t).strip() for t in tags if str(t).strip()]

    @property
    def youtube_url(self) -> str:
        return str(self.config.get("youtube_url") or "")

    @property
    def platforms(self) -> dict[str, dict[str, Any]]:
        cfg = self.config.get("platforms")
        return cfg if isinstance(cfg, dict) and cfg else DEFAULT_PLATFORMS

    # --- Canonical directories inside projects/<slug>/ ---
    @property
    def sources_dir(self) -> Path:
        return self.project_dir / "sources"

    @property
    def media_1080_dir(self) -> Path:
        return self.project_dir / "media_1080"

    @property
    def raw_sounds_dir(self) -> Path:
        return self.project_dir / "raw_sounds"

    @property
    def assets_dir(self) -> Path:
        return self.project_dir / "assets"

    @property
    def luts_dir(self) -> Path:
        proj_luts = self.project_dir / "luts"
        if proj_luts.is_dir() and any(proj_luts.rglob("*.cube")):
            return proj_luts
        shared = self.repo_root / "luts"
        return shared if shared.is_dir() else proj_luts

    @property
    def data_dir(self) -> Path:
        return self.project_dir / "data"

    @property
    def pages_dir(self) -> Path:
        return self.project_dir / "pages"

    @property
    def output_dir(self) -> Path:
        return self.project_dir / "output"

    @property
    def shorts_dir(self) -> Path:
        return self.output_dir / "shorts"

    @property
    def shorts_videos_dir(self) -> Path:
        return self.shorts_dir / "videos"

    @property
    def square_dir(self) -> Path:
        return self.output_dir / "square"

    @property
    def widescreen_dir(self) -> Path:
        return self.output_dir / "widescreen_16x9"

    @property
    def compilations_dir(self) -> Path:
        return self.output_dir / "compilations"

    @property
    def compilations_videos_dir(self) -> Path:
        return self.compilations_dir / "videos"

    @property
    def logs_dir(self) -> Path:
        return self.project_dir / "logs"

    @property
    def cache_dir(self) -> Path:
        return self.project_dir / ".cache"

    @property
    def backups_dir(self) -> Path:
        return self.project_dir / "_archive" / "media_1080_backups"

    @property
    def replacements_dir(self) -> Path:
        return self.project_dir / "_archive" / "replacements"

    # --- Canonical data & manifest files ---
    @property
    def project_json_path(self) -> Path:
        return self.project_dir / "project.json"

    @property
    def catalog_path(self) -> Path:
        return self.data_dir / "catalog.json"

    @property
    def catalog_csv_path(self) -> Path:
        return self.data_dir / "catalog.csv"

    @property
    def decisions_path(self) -> Path:
        return self.data_dir / "decisions.json"

    @property
    def overrides_path(self) -> Path:
        return self.data_dir / "hq_overrides.json"

    @property
    def suggestions_path(self) -> Path:
        return self.data_dir / "hq_suggestions.json"

    @property
    def rejected_path(self) -> Path:
        return self.data_dir / "hq_rejected.json"

    @property
    def settings_path(self) -> Path:
        return self.data_dir / "review_settings.json"

    @property
    def release_plan_path(self) -> Path:
        return self.data_dir / "release_plan.json"

    @property
    def manifest_path(self) -> Path:
        return self.data_dir / "unified_1080_manifest.json"

    @property
    def mapping_path(self) -> Path:
        return self.data_dir / "shuffle_mapping.json"

    @property
    def schedule_csv_path(self) -> Path:
        return self.data_dir / "schedule.csv"

    @property
    def sound_plan_path(self) -> Path:
        return self.data_dir / "sound_plan.json"

    @property
    def sound_plan_csv_path(self) -> Path:
        return self.data_dir / "sound_plan.csv"

    @property
    def sfx_catalog_path(self) -> Path:
        return self.data_dir / "sfx_catalog.json"

    @property
    def music_meta_path(self) -> Path:
        return self.data_dir / "music_library_meta.json"

    @property
    def widescreen_plan_path(self) -> Path:
        return self.data_dir / "widescreen_plan.json"

    @property
    def widescreen_fx_presets_path(self) -> Path:
        return self.data_dir / "widescreen_fx_presets.json"

    @property
    def source_projects_index_path(self) -> Path:
        return self.data_dir / "source_projects_index.json"

    @property
    def publish_log_path(self) -> Path:
        return self.data_dir / "publish_log.json"

    @property
    def yt_shorts_csv_path(self) -> Path:
        return self.shorts_dir / "youtube_shorts.csv"

    @property
    def tiktok_csv_path(self) -> Path:
        return self.shorts_dir / "tiktok.csv"

    def ensure_dirs(self) -> None:
        for d in (
            self.sources_dir,
            self.media_1080_dir,
            self.raw_sounds_dir,
            self.assets_dir,
            self.project_dir / "luts",
            self.data_dir,
            self.pages_dir,
            self.shorts_videos_dir,
            self.square_dir,
            self.widescreen_dir,
            self.compilations_videos_dir,
            self.logs_dir,
            self.cache_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def load_project(slug: str | None = None) -> ProjectContext:
    resolved = resolve_project_slug(slug)
    project_dir = PROJECTS_DIR / resolved
    cfg_path = project_dir / "project.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(
            f"Project '{resolved}' not found (missing {cfg_path}). "
            f"Create one with: python3 scripts/new_project.py {resolved} --title 'My Project'"
        )
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    return ProjectContext(repo_root=REPO_ROOT, slug=resolved, project_dir=project_dir, config=cfg)


def create_project(
    slug: str,
    title: str,
    handle: str = "",
    launch_date: str = "2027-01-01",
    total_days: int = 100,
    watermark: str | None = None,
    hashtags: list[str] | None = None,
    youtube_url: str = "",
    subtitle: str = "Daily Art & Animation Series",
    publish_time_utc: str = "16:00:00Z",
    activate: bool = True,
) -> ProjectContext:
    clean_slug = validate_slug(slug)
    target = PROJECTS_DIR / clean_slug
    if target.exists():
        raise FileExistsError(f"Project folder already exists: {target}")

    if TEMPLATE_DIR.is_dir():
        shutil.copytree(TEMPLATE_DIR, target)
    else:
        target.mkdir(parents=True, exist_ok=True)

    clean_tags = [
        t if t.startswith("#") else f"#{t}"
        for t in (hashtags or ["#artproject", "#2danimation", "#digitalart"])
        if t.strip()
    ]

    cfg: dict[str, Any] = {
        "schema_version": 1,
        "slug": clean_slug,
        "title": title.strip() or clean_slug,
        "subtitle": subtitle.strip(),
        "handle": handle.strip(),
        "watermark": (watermark or title or clean_slug).strip().upper(),
        "launch_date": launch_date.strip() or "2027-01-01",
        "total_days": max(1, int(total_days)),
        "publish_time_utc": publish_time_utc.strip() or "16:00:00Z",
        "default_hashtags": clean_tags,
        "youtube_url": youtube_url.strip(),
        "platforms": DEFAULT_PLATFORMS,
    }
    (target / "project.json").write_text(
        json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    ctx = ProjectContext(repo_root=REPO_ROOT, slug=clean_slug, project_dir=target, config=cfg)
    ctx.ensure_dirs()

    now_iso = datetime.now(timezone.utc).isoformat()
    if not ctx.publish_log_path.exists():
        ctx.publish_log_path.write_text(
            json.dumps({"schema_version": 1, "updated_at": now_iso, "days": {}}, indent=2) + "\n",
            encoding="utf-8",
        )
    if not ctx.widescreen_plan_path.exists():
        ctx.widescreen_plan_path.write_text(
            json.dumps({"schema_version": 1, "updated_at": now_iso, "items": {}}, indent=2) + "\n",
            encoding="utf-8",
        )
    if not ctx.sound_plan_path.exists():
        ctx.sound_plan_path.write_text(
            json.dumps({"schema_version": 1, "updated_at": now_iso, "days": {}}, indent=2) + "\n",
            encoding="utf-8",
        )

    if activate:
        set_active_project(clean_slug)
    return ctx
