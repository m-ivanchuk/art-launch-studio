#!/usr/bin/env python3
"""
Art Launch Studio — Unified $0 Daily Publisher, Buffer Manager & Telegram Notifier.
Designed for GitHub Actions + Cloudflare R2 (and works seamlessly locally on Mac).

Subcommands:
  run             Execute the daily cron cycle (YouTube 14d buffer + daily auto platforms + alerts)
  mark-scheduled  Mark a range of days as manually scheduled (TikTok Studio / Pinterest / Snapchat)
  mark-done       Mark a range of days as manually published
  status          Print a summary dashboard of all platforms and queue coverage

Examples:
  python3 scripts/publish_daily.py run --dry-run --date 2027-01-01
  python3 scripts/publish_daily.py run --only youtube,bluesky
  python3 scripts/publish_daily.py mark-scheduled --platform tiktok --days 1..10
  python3 scripts/publish_daily.py status --date 2027-01-01
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import logging
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from project_ctx import ProjectContext, load_project  # noqa: E402
from publish_lib.http_utils import download_file, env_int, env_str, load_dotenv  # noqa: E402
from publish_lib.platforms import (  # noqa: E402
    PublishResult,
    bluesky_configured,
    instagram_configured,
    pinterest_api_enabled,
    publish_bluesky,
    publish_instagram,
    publish_pinterest,
    publish_threads,
    publish_tiktok_inbox,
    publish_youtube,
    threads_configured,
    tiktok_inbox_enabled,
    youtube_configured,
)
from publish_lib.state import (  # noqa: E402
    DayItem,
    StateStore,
    load_manifests,
    parse_day_spec,
)
from publish_lib.telegram_notify import (  # noqa: E402
    RunReport,
    format_telegram_messages,
    send_telegram_messages,
)

ALL_PLATFORMS = ("youtube", "bluesky", "instagram", "threads", "pinterest", "tiktok", "snapchat")
PLATFORM_LABELS = {
    "youtube": "YouTube Shorts",
    "bluesky": "Bluesky",
    "instagram": "Instagram Reels",
    "threads": "Threads",
    "pinterest": "Pinterest",
    "tiktok": "TikTok",
    "snapchat": "Snapchat Spotlight",
}
MAX_ATTEMPTS = 3


def snapchat_enabled() -> bool:
    return env_str("SNAPCHAT_ENABLED", "false").lower() in ("1", "true", "yes", "on")


class MediaResolver:
    """Resolve local MP4 (fast on Mac) or download from Cloudflare R2 (in GitHub Actions)."""

    def __init__(self, ctx: ProjectContext):
        self.local_dir = ctx.shorts_videos_dir
        self.square_local_dir = ctx.square_dir
        self.public_base = env_str("R2_PUBLIC_BASE_URL").rstrip("/")
        self.key_prefix = env_str("R2_KEY_PREFIX", "videos").strip("/")
        self.square_key_prefix = env_str("R2_SQUARE_KEY_PREFIX", "square").strip("/")
        self._tmp_dir = Path(tempfile.mkdtemp(prefix="art_launch_vid_"))
        self._cache: dict[tuple[str, str], Path] = {}

    def public_url(self, item: DayItem, variant: str = "vertical") -> str:
        if not self.public_base:
            raise RuntimeError("R2_PUBLIC_BASE_URL is not configured")
        prefix = self.square_key_prefix if variant == "square" else self.key_prefix
        key = f"{prefix}/{item.filename}" if prefix else item.filename
        return f"{self.public_base}/{key}"

    def local_path(self, item: DayItem, logger: logging.Logger, variant: str = "vertical") -> Path:
        base_dir = self.square_local_dir if variant == "square" else self.local_dir
        local_candidate = base_dir / item.filename
        if local_candidate.is_file():
            return local_candidate
        cache_key = (variant, item.filename)
        if cache_key in self._cache and self._cache[cache_key].is_file():
            return self._cache[cache_key]
        url = self.public_url(item, variant=variant)
        dest = self._tmp_dir / f"{variant}_{item.filename}"
        logger.info("Downloading %s (%s) from R2 (%s)...", item.filename, variant, url)
        download_file(url, dest)
        self._cache[cache_key] = dest
        return dest

    def cleanup(self) -> None:
        shutil.rmtree(self._tmp_dir, ignore_errors=True)


def _setup_logger(log_path: Path | None) -> logging.Logger:
    logger = logging.getLogger("publish_daily")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%SZ")
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _fmt_link(label: str, url: str) -> str:
    if url:
        return f'<a href="{html.escape(url, quote=True)}">{_esc(label)}</a>'
    return _esc(label)


def _check_token_health(today: dt.date) -> list[str]:
    alerts: list[str] = []
    for label, env_key, is_active in (
        ("Instagram Reels", "IG_TOKEN_ISSUED_AT", instagram_configured()),
        ("Threads", "THREADS_TOKEN_ISSUED_AT", threads_configured()),
    ):
        if not is_active:
            continue
        issued_raw = env_str(env_key)
        if not issued_raw:
            alerts.append(f"• {label}: не указан <code>{env_key}</code> — добавь дату выдачи токена для контроля 60 дней")
            continue
        try:
            issued = dt.date.fromisoformat(issued_raw)
        except ValueError:
            alerts.append(f"• {label}: некорректный формат <code>{env_key}={_esc(issued_raw)}</code>")
            continue
        left = (issued + dt.timedelta(days=60) - today).days
        if left <= 0:
            alerts.append(f"• 🚨 <b>{label}: токен ИСТЁК ({left} дн.)</b> — обнови через <code>refresh_meta_tokens.py</code>!")
        elif left <= 10:
            alerts.append(f"• ⚠️ <b>{label}: токен истекает через {left} дн.</b> — пора обновить!")
        else:
            alerts.append(f"• {label}: осталось ~{left} дн. ✅")
    return alerts


def _can_retry(state: StateStore, day_id: str, platform: str) -> bool:
    entry = state.get_entry(day_id, platform)
    if entry.get("status") == "failed" and int(entry.get("attempts", 0)) >= MAX_ATTEMPTS:
        return False
    return True


def _run_daily(args: argparse.Namespace, ctx: ProjectContext) -> int:
    target_date = (
        dt.date.fromisoformat(args.date)
        if args.date
        else dt.datetime.now(dt.timezone.utc).date()
    )
    only_set: set[str] | None = None
    if args.only:
        only_set = {p.strip().lower() for p in args.only.split(",") if p.strip()}

    def allowed(platform: str) -> bool:
        return only_set is None or platform in only_set

    log_rel = f"projects/{ctx.slug}/logs/publish_{target_date.isoformat()}.log"
    log_path = None if args.dry_run else (ctx.logs_dir / f"publish_{target_date.isoformat()}.log")
    logger = _setup_logger(log_path)
    logger.info("=== %s (%s) Publisher | target_date=%s | dry_run=%s ===", ctx.title, ctx.slug, target_date.isoformat(), args.dry_run)

    items = load_manifests(ctx)
    by_date = {it.publish_date: it for it in items}
    today_item = by_date.get(target_date.isoformat())

    state = StateStore(ctx.publish_log_path)
    resolver = MediaResolver(ctx)
    report = RunReport(
        target_date=target_date,
        project_title=ctx.title,
        total_days=ctx.total_days,
        dry_run=args.dry_run,
        today_item=today_item,
        log_rel_path=log_rel,
    )

    try:
        # ------------------------------------------------------------------
        # CONTOUR 1: YouTube Shorts rolling native-scheduled buffer (14 days)
        # ------------------------------------------------------------------
        yt_buffer_days = env_int("YT_BUFFER_DAYS", 14)
        yt_max_per_run = env_int("YT_MAX_UPLOADS_PER_RUN", 4)
        if allowed("youtube"):
            if youtube_configured() or args.dry_run:
                # Report if today's Short was already scheduled and goes live today
                if today_item and state.get_status(today_item.day_id, "youtube") in ("scheduled", "published"):
                    yt_url = state.get_youtube_url(today_item.day_id)
                    report.published_today.append(
                        f"• <b>YouTube Shorts</b> — вышел по расписанию ({_fmt_link('смотреть', yt_url)})"
                    )

                window_end = target_date + dt.timedelta(days=yt_buffer_days)
                yt_candidates = [
                    it
                    for it in items
                    if target_date <= dt.date.fromisoformat(it.publish_date) <= window_end
                    and not state.is_done(it.day_id, "youtube")
                    and _can_retry(state, it.day_id, "youtube")
                ]
                uploaded_yt = 0
                for item in yt_candidates[:yt_max_per_run]:
                    logger.info("[youtube] Scheduling %s (%s)...", item.day_id, item.publish_date)
                    if args.dry_run:
                        uploaded_yt += 1
                        report.scheduled_this_run.append(
                            f"• <b>YouTube Shorts</b> — [DRY-RUN] Day {item.day_number:03d} → {item.publish_datetime_utc}"
                        )
                        continue
                    try:
                        vpath = resolver.local_path(item, logger)
                        res = publish_youtube(item, vpath)
                        state.set_entry(
                            item,
                            "youtube",
                            status=res.status,
                            remote_id=res.remote_id,
                            url=res.url,
                            scheduled_for=res.scheduled_for,
                            note=res.note,
                        )
                        state.save()
                        uploaded_yt += 1
                        if res.status == "scheduled":
                            report.scheduled_this_run.append(
                                f"• <b>YouTube Shorts</b> — Day {item.day_number:03d} ({item.publish_date}) "
                                f"→ {_fmt_link(res.remote_id, res.url)}"
                            )
                        else:
                            report.published_today.append(
                                f"• <b>YouTube Shorts</b> — OK ({_fmt_link('смотреть', res.url)})"
                            )
                        logger.info("[youtube] OK %s -> %s (%s)", item.day_id, res.status, res.url)
                    except Exception as exc:  # noqa: BLE001
                        logger.error("[youtube] FAILED %s: %s\n%s", item.day_id, exc, traceback.format_exc())
                        state.set_entry(item, "youtube", status="failed", error=str(exc))
                        state.save()
                        report.errors.append(f"• <b>YouTube Shorts</b> (Day {item.day_number:03d}): {_esc(str(exc)[:180])}")
                        break  # Stop further YT uploads this run if quota/auth broke
                if not youtube_configured() and args.dry_run:
                    report.skipped_platforms.append("YouTube Shorts (секреты не заданы — показан dry-run)")
            else:
                report.skipped_platforms.append("YouTube Shorts (нет YT_* секретов)")

        # ------------------------------------------------------------------
        # CONTOUR 2: Today's direct auto-publish platforms
        # ------------------------------------------------------------------
        if today_item is not None:
            daily_specs = [
                ("bluesky", bluesky_configured(), "local", "square", lambda it, p: publish_bluesky(it, p, aspect_ratio=(1080, 1080))),
                ("instagram", instagram_configured(), "r2_url", "vertical", lambda it, u: publish_instagram(it, u)),
                ("threads", threads_configured(), "r2_url", "square", lambda it, u: publish_threads(it, u)),
                (
                    "pinterest",
                    pinterest_api_enabled(),
                    "local",
                    "vertical",
                    lambda it, p: publish_pinterest(it, p, link_url=state.get_youtube_url(it.day_id)),
                ),
            ]
            if env_str("TIKTOK_MODE", "manual_studio").lower() == "inbox":
                daily_specs.append(("tiktok", tiktok_inbox_enabled(), "local", "vertical", lambda it, p: publish_tiktok_inbox(it, p)))

            for platform, is_cfg, media_kind, variant, fn in daily_specs:
                if not allowed(platform):
                    continue
                label = PLATFORM_LABELS[platform]
                if not is_cfg:
                    if args.dry_run:
                        report.published_today.append(
                            f"• <b>{label}</b> — [DRY-RUN] Day {today_item.day_number:03d} [{variant}] (пока нет секретов)"
                        )
                    else:
                        report.skipped_platforms.append(label)
                    continue

                if state.is_done(today_item.day_id, platform):
                    prev_url = state.get_entry(today_item.day_id, platform).get("url", "")
                    logger.info("[%s] %s already done — skipping.", platform, today_item.day_id)
                    report.published_today.append(
                        f"• <b>{label}</b> — уже опубликован ({_fmt_link('ссылка', prev_url) if prev_url else 'OK'})"
                    )
                    continue

                if not _can_retry(state, today_item.day_id, platform):
                    logger.warning("[%s] %s reached max attempts (%d) — skipping.", platform, today_item.day_id, MAX_ATTEMPTS)
                    report.errors.append(
                        f"• <b>{label}</b> (Day {today_item.day_number:03d}): достигнут лимит {MAX_ATTEMPTS} попыток"
                    )
                    continue

                logger.info("[%s] Publishing %s (%s, %s)...", platform, today_item.day_id, today_item.publish_date, variant)
                if args.dry_run:
                    report.published_today.append(f"• <b>{label}</b> — [DRY-RUN] Day {today_item.day_number:03d} [{variant}]")
                    continue

                try:
                    media_arg = (
                        resolver.public_url(today_item, variant=variant)
                        if media_kind == "r2_url"
                        else resolver.local_path(today_item, logger, variant=variant)
                    )
                    res: PublishResult = fn(today_item, media_arg)
                    state.set_entry(
                        today_item,
                        platform,
                        status=res.status,
                        remote_id=res.remote_id,
                        url=res.url,
                        scheduled_for=res.scheduled_for,
                        note=res.note,
                    )
                    state.save()
                    if res.status == "draft_uploaded":
                        report.drafts_uploaded.append((label, today_item, today_item.tiktok_caption))
                    else:
                        link_part = f" ({_fmt_link('смотреть', res.url)})" if res.url else ""
                        report.published_today.append(f"• <b>{label}</b> — OK{link_part}")
                    logger.info("[%s] OK %s -> %s (%s)", platform, today_item.day_id, res.status, res.url)
                except Exception as exc:  # noqa: BLE001
                    logger.error("[%s] FAILED %s: %s\n%s", platform, today_item.day_id, exc, traceback.format_exc())
                    state.set_entry(today_item, platform, status="failed", error=str(exc))
                    state.save()
                    report.errors.append(f"• <b>{label}</b> (Day {today_item.day_number:03d}): {_esc(str(exc)[:180])}")
        else:
            logger.info("Target date %s is outside 2027-01-01..2027-12-31 — only buffer & reminders ran.", target_date)

        # ------------------------------------------------------------------
        # CONTOUR 3: Queue coverage, manual batch reminders & token health
        # ------------------------------------------------------------------
        warn_days = env_int("MANUAL_WARN_DAYS", 3)
        weekly_weekday = env_int("WEEKLY_DIGEST_WEEKDAY", 6)  # Sunday = 6
        is_weekly_day = args.weekly_digest or (target_date.weekday() == weekly_weekday)

        # YouTube buffer status
        yt_cov, yt_last, _ = state.queue_coverage(items, "youtube", target_date)
        yt_icon = "✅" if yt_cov >= 7 else ("⚠️" if yt_cov > 0 else "🔴")
        report.buffer_lines.append(
            f"• <b>YouTube Shorts (API):</b> {yt_cov} дн. вперёд"
            + (f" (до {yt_last}) " if yt_last else " ")
            + yt_icon
        )

        # Manual-scheduled platforms
        manual_specs: list[tuple[str, str, int, str, Any]] = []
        if env_str("TIKTOK_MODE", "manual_studio").lower() != "inbox":
            manual_specs.append(("tiktok", "TikTok Studio (до 10д)", 10, "vertical", lambda it: it.tiktok_caption))
        if snapchat_enabled():
            manual_specs.append(("snapchat", "Snapchat Spotlight", 7, "vertical", lambda it: it.snapchat_caption))
        if env_str("PINTEREST_MODE", "manual").lower() != "api":
            manual_specs.append(("pinterest", "Pinterest Web (до 30д)", 14, "vertical", lambda it: it.reels_caption))

        for plat, plat_label, batch_size, variant, caption_fn in manual_specs:
            if not allowed(plat):
                continue
            cov, last_dt, uncovered = state.queue_coverage(items, plat, target_date)
            icon = "✅" if cov > warn_days else ("⚠️" if cov > 0 else "🔴")
            report.buffer_lines.append(
                f"• <b>{_esc(plat_label)}:</b> {cov} дн. вперёд"
                + (f" (до {last_dt}) " if last_dt else " (очередь пуста) ")
                + icon
            )

            next_slice = uncovered[:batch_size]
            if next_slice and (cov <= warn_days or is_weekly_day):
                d_start = next_slice[0].day_number
                d_end = next_slice[-1].day_number
                report.manual_todos.append(
                    f"• <b>{_esc(plat_label)}:</b> запланируй Day {d_start:03d}–{d_end:03d} "
                    f"({next_slice[0].publish_date} → {next_slice[-1].publish_date}), "
                    f"затем запусти <code>mark-scheduled --platform {plat} --days {d_start}..{d_end}</code>"
                )
                if is_weekly_day or cov == 0:
                    report.weekly_batches.append(
                        (
                            f"{plat_label} — пакет Day {d_start:03d}..{d_end:03d}",
                            [(it, caption_fn(it)) for it in next_slice],
                            variant,
                        )
                    )

        report.token_alerts = _check_token_health(target_date)

        # Format & deliver Telegram digest
        messages = format_telegram_messages(report)
        if args.dry_run or args.no_telegram:
            logger.info("--- TELEGRAM DIGEST PREVIEW (%d message(s)) ---", len(messages))
            for idx, msg in enumerate(messages, start=1):
                print(f"\n[Telegram chunk {idx}/{len(messages)}]\n{msg}\n")
        else:
            ok, detail = send_telegram_messages(messages)
            if ok:
                logger.info("[telegram] %s", detail)
            else:
                logger.warning("[telegram] %s", detail)

        return 0
    finally:
        resolver.cleanup()


def _run_mark(args: argparse.Namespace, ctx: ProjectContext, status_value: str) -> int:
    items = load_manifests(ctx)
    by_num = {it.day_number: it for it in items}
    day_nums = parse_day_spec(args.days)
    if not day_nums:
        print(f"ERROR: No valid days parsed from '{args.days}'", file=sys.stderr)
        return 1

    state = StateStore(ctx.publish_log_path)
    for num in day_nums:
        item = by_num[num]
        state.set_entry(
            item,
            args.platform,
            status=status_value,
            scheduled_for=item.publish_datetime_utc if status_value == "manual_scheduled" else None,
            note=args.note or None,
        )
    state.save()

    ref_date = dt.date.fromisoformat(args.date) if args.date else dt.date.fromisoformat(ctx.launch_date)
    cov, last_dt, _ = state.queue_coverage(items, args.platform, ref_date)
    print(
        f"Marked {len(day_nums)} day(s) ({day_nums[0]}..{day_nums[-1]}) as '{status_value}' "
        f"for {args.platform}. Coverage from {ref_date.isoformat()}: {cov} days (up to {last_dt})."
    )
    return 0


def _run_status(args: argparse.Namespace, ctx: ProjectContext) -> int:
    ref_date = (
        dt.date.fromisoformat(args.date)
        if args.date
        else dt.datetime.now(dt.timezone.utc).date()
    )
    items = load_manifests(ctx)
    state = StateStore(ctx.publish_log_path)

    print(f"\n{ctx.title} ({ctx.slug}) — Publishing Status (as of {ref_date.isoformat()})")
    print("-" * 92)
    print(f"{'Platform':<20} {'Published':>9} {'Scheduled':>10} {'Draft':>6} {'Failed':>7} {'Queue Cov.':>12} {'Covered Until':>15}")
    print("-" * 92)
    for plat in ALL_PLATFORMS:
        if plat == "snapchat" and not snapchat_enabled():
            continue
        pub = sch = drf = fail = 0
        for it in items:
            st = state.get_status(it.day_id, plat)
            if st in ("published", "manual_done"):
                pub += 1
            elif st in ("scheduled", "manual_scheduled"):
                sch += 1
            elif st == "draft_uploaded":
                drf += 1
            elif st == "failed":
                fail += 1
        cov, last_dt, _ = state.queue_coverage(items, plat, ref_date)
        print(
            f"{PLATFORM_LABELS[plat]:<20} {pub:>9} {sch:>10} {drf:>6} {fail:>7} "
            f"{(str(cov) + 'd'):>12} {(last_dt or '—'):>15}"
        )
    print("-" * 92 + "\n")
    return 0


def main() -> int:
    load_dotenv(REPO_ROOT / ".env")

    parser = argparse.ArgumentParser(description="Art Launch Studio — $0 Publisher & Cron Orchestrator")
    parser.add_argument("--project", default="", help="Project slug inside projects/<slug>/ (or PROJECT_SLUG env)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run daily publishing & buffer cycle")
    p_run.add_argument("--date", default="", help="Override UTC target date (YYYY-MM-DD)")
    p_run.add_argument("--only", default="", help="Comma-separated platform subset (e.g. youtube,bluesky)")
    p_run.add_argument("--dry-run", action="store_true", help="Simulate without calling external APIs or saving state")
    p_run.add_argument("--no-telegram", action="store_true", help="Print Telegram digest to stdout instead of sending")
    p_run.add_argument("--weekly-digest", action="store_true", help="Force-include copy-ready manual batch lists")

    for name in ("mark-scheduled", "mark-done"):
        p_m = sub.add_parser(name, help=f"Mark manual days as {name.replace('-', '_')}")
        p_m.add_argument("--platform", required=True, choices=ALL_PLATFORMS)
        p_m.add_argument("--days", required=True, help="Day numbers/ranges, e.g. 1..10 or 1,2,3")
        p_m.add_argument("--note", default="", help="Optional note")
        p_m.add_argument("--date", default="", help="Reference date for coverage printout")

    p_st = sub.add_parser("status", help="Show platform queue coverage & counts")
    p_st.add_argument("--date", default="", help="Reference date (YYYY-MM-DD, default: today UTC)")

    args = parser.parse_args()
    ctx = load_project(args.project or None)
    if args.cmd == "run":
        return _run_daily(args, ctx)
    if args.cmd == "mark-scheduled":
        return _run_mark(args, ctx, "manual_scheduled")
    if args.cmd == "mark-done":
        return _run_mark(args, ctx, "manual_done")
    if args.cmd == "status":
        return _run_status(args, ctx)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
