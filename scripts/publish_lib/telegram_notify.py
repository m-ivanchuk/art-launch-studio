"""Telegram Bot notification formatter and sender (pure stdlib)."""

from __future__ import annotations

import datetime as dt
import html
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .http_utils import env_str, http_json
from .state import DayItem


@dataclass
class RunReport:
    target_date: dt.date
    project_title: str = "Art Project"
    total_days: int = 365
    dry_run: bool = False
    today_item: DayItem | None = None
    published_today: list[str] = field(default_factory=list)
    scheduled_this_run: list[str] = field(default_factory=list)
    drafts_uploaded: list[tuple[str, DayItem, str]] = field(default_factory=list)
    skipped_platforms: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    buffer_lines: list[str] = field(default_factory=list)
    manual_todos: list[str] = field(default_factory=list)
    weekly_batches: list[tuple[Any, ...]] = field(default_factory=list)
    token_alerts: list[str] = field(default_factory=list)
    log_rel_path: str = ""


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _r2_video_url(filename: str, variant: str = "vertical") -> str:
    base = env_str("R2_PUBLIC_BASE_URL").strip().rstrip("/")
    if not base or not filename:
        return ""
    if variant == "square":
        prefix = env_str("R2_SQUARE_KEY_PREFIX", "square").strip().strip("/")
    else:
        prefix = env_str("R2_KEY_PREFIX", "videos").strip().strip("/")
    name = Path(filename).name
    key = f"{prefix}/{name}" if prefix else name
    encoded = urllib.parse.quote(key, safe="/")
    return f"{base}/{encoded}"


def format_telegram_messages(report: RunReport) -> list[str]:
    """Format daily digest (and optional weekly batch messages) as Telegram HTML chunks."""
    dry_tag = " [DRY-RUN]" if report.dry_run else ""
    if report.today_item:
        title_clean = report.today_item.clean_title
        day_title = (
            _esc(title_clean)
            if title_clean.startswith("Day ")
            else f"Day {report.today_item.day_number:03d}/{report.total_days} — {_esc(title_clean)}"
        )
    else:
        day_title = "Вне диапазона расписания (только буфер/проверка)"

    lines: list[str] = [
        f"🎬 <b>{_esc(report.project_title)} — Отчёт за {report.target_date.isoformat()}{dry_tag}</b>",
        f"🎞️ {day_title}",
    ]
    if report.today_item:
        v_url = _r2_video_url(report.today_item.filename, "vertical")
        s_url = _r2_video_url(report.today_item.filename, "square")
        if v_url and s_url:
            lines.append(
                f'📥 Видео дня: <a href="{html.escape(v_url, quote=True)}">9:16 (MP4)</a>'
                f' · <a href="{html.escape(s_url, quote=True)}">1:1 квадрат (MP4)</a>'
            )
        elif v_url:
            lines.append(f'📥 <a href="{html.escape(v_url, quote=True)}">Скачать видео дня (MP4)</a>')
    lines.append("")

    if report.published_today:
        lines.append("✅ <b>ОПУБЛИКОВАНО СЕГОДНЯ:</b>")
        lines.extend(report.published_today)
        lines.append("")

    if report.scheduled_this_run:
        lines.append("📅 <b>ДОГРУЖЕНО В БУФЕР (нативная отложка):</b>")
        lines.extend(report.scheduled_this_run)
        lines.append("")

    if report.drafts_uploaded:
        lines.append("📥 <b>ЧЕРНОВИКИ (нужно нажать Post на телефоне):</b>")
        for platform, item, caption in report.drafts_uploaded:
            draft_url = _r2_video_url(item.filename)
            dl_suffix = (
                f' · <a href="{html.escape(draft_url, quote=True)}">📥 MP4</a>'
                if draft_url
                else ""
            )
            lines.append(f"• <b>{_esc(platform)}</b> — Day {item.day_number:03d} загружен в Inbox/Drafts{dl_suffix}")
            lines.append(f"  Подпись (тапни для копирования):\n<code>{_esc(caption)}</code>")
        lines.append("")

    if report.buffer_lines:
        lines.append("📊 <b>ЗАПАС ОЧЕРЕДЕЙ:</b>")
        lines.extend(report.buffer_lines)
        lines.append("")

    if report.manual_todos:
        lines.append("✋ <b>НУЖНО СДЕЛАТЬ РУКАМИ:</b>")
        lines.extend(report.manual_todos)
        lines.append("")

    if report.errors:
        lines.append("🚨 <b>ОШИБКИ (будет авто-повтор):</b>")
        lines.extend(report.errors)
        lines.append("")

    if report.token_alerts:
        lines.append("🔐 <b>ТОКЕНЫ:</b>")
        lines.extend(report.token_alerts)
        lines.append("")

    if report.skipped_platforms:
        lines.append(f"⏭️ <i>Не подключены / пропущены:</i> {_esc(', '.join(report.skipped_platforms))}")

    if report.log_rel_path:
        lines.append(f"📄 Лог: <code>{_esc(report.log_rel_path)}</code>")

    messages: list[str] = _split_html_lines(lines, max_len=3900)

    # Send copy-ready weekly batch packs as separate messages so main digest stays crisp
    for batch_tuple in report.weekly_batches:
        if len(batch_tuple) == 3:
            batch_title, entries, variant = batch_tuple
        else:
            batch_title, entries = batch_tuple
            variant = "vertical"
        dl_label = "📥 Скачать 1:1 MP4" if variant == "square" else "📥 Скачать 9:16 MP4"
        batch_lines: list[str] = [f"📋 <b>{_esc(batch_title)}</b>", ""]
        for item, caption in entries:
            hol = f" [{_esc(item.pinned_holiday)}]" if item.pinned_holiday else ""
            item_url = _r2_video_url(item.filename, variant)
            file_line = (
                f'Файл: <code>{_esc(item.filename)}</code> · <a href="{html.escape(item_url, quote=True)}">{dl_label}</a>'
                if item_url
                else f"Файл: <code>{_esc(item.filename)}</code>"
            )
            batch_lines.append(
                f"<b>Day {item.day_number:03d}</b> • {item.publish_date} 16:00 UTC{hol}\n"
                f"{file_line}\n"
                f"<code>{_esc(caption)}</code>\n"
            )
        messages.extend(_split_html_lines(batch_lines, max_len=3900))

    return messages


def _split_html_lines(lines: list[str], max_len: int = 3900) -> list[str]:
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in lines:
        add_len = len(line) + 1
        if cur and cur_len + add_len > max_len:
            chunks.append("\n".join(cur).strip())
            cur = [line]
            cur_len = add_len
        else:
            cur.append(line)
            cur_len += add_len
    if cur:
        text = "\n".join(cur).strip()
        if text:
            chunks.append(text)
    return chunks


def send_telegram_messages(messages: list[str]) -> tuple[bool, str]:
    """Send preformatted HTML messages via Telegram Bot API."""
    token = env_str("TELEGRAM_BOT_TOKEN")
    chat_id = env_str("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False, "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID не заданы"

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for idx, text in enumerate(messages, start=1):
        resp: dict[str, Any] = http_json(
            "POST",
            url,
            json_body={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=30,
        )
        if not resp.get("ok"):
            return False, f"Telegram error on chunk {idx}: {resp}"
    return True, f"Sent {len(messages)} Telegram message(s)"
