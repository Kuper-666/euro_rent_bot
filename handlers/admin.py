"""Админ-команды: stats, sources, ref_stats, metrics, subscribers, post_now, set_timezone."""
import os
import time
import json
import logging
import asyncio
from telegram import Update
from telegram.ext import ContextTypes

from storage import save_user, get_user
from utils import get_lang
from messages import get_msg
from services.keyboards import kb
from lifecycle import (
    STAGE_LABELS, STAGE_ORDER, format_timestamp,
    get_last_activity_ts, get_stage_counts, get_user_stage,
)

logger = logging.getLogger(__name__)


def _admin_id() -> int:
    return int(os.getenv("ADMIN_ID", "0"))


def _is_admin(update: Update) -> bool:
    return update.effective_user and update.effective_user.id == _admin_id()


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update): return
    from storage import load_data
    data = await asyncio.to_thread(load_data)

    total_users = len(data)
    total_free = sum(u.get("free_used", 0) for u in data.values())
    total_balance = sum(max(0, u.get("balance", 0)) for u in data.values())
    total_paid = sum(1 for u in data.values() if u.get("last_paid_at", 0) > 0)
    total_vip = sum(1 for u in data.values() if u.get("vip"))
    total_pdf = sum(1 for u in data.values() if u.get("pdf_paid"))
    total_checks = sum(u.get("total_checks", 0) for u in data.values())
    unlimited = sum(1 for u in data.values() if u.get("balance") == -1)

    top_users = sorted(
        [(uid, u.get("total_checks", 0), u.get("balance", 0))
         for uid, u in data.items()],
        key=lambda x: x[1], reverse=True
    )[:10]

    top_text = ""
    for uid, checks, bal in top_users:
        if checks > 0:
            status = "∞" if bal == -1 else str(bal)
            top_text += f"  {uid}: {checks} проверок (баланс: {status})\n"

    stage_counts = get_stage_counts(data)
    stages_text = "\n".join(
        f"  {STAGE_LABELS[stage]}: <b>{stage_counts.get(stage, 0)}</b>"
        for stage in STAGE_ORDER
    )

    text = (
        f"📊 <b>Статистика</b>\n\n"
        f"👥 Пользователей: <b>{total_users}</b>\n"
        f"🧭 <b>Этапы:</b>\n{stages_text}\n\n"
        f"🔍 Всего проверок: <b>{total_checks}</b>\n"
        f"🆓 Потрачено бесплатных: <b>{total_free}</b>\n"
        f"💰 Остаток балансов: <b>{total_balance}</b>\n"
        f"♾️ Безлимитных: <b>{unlimited}</b>\n\n"
        f"💳 Оплачивали: <b>{total_paid}</b>\n"
        f"💎 VIP: <b>{total_vip}</b>\n"
        f"📄 PDF: <b>{total_pdf}</b>\n\n"
        f"🏆 <b>Топ:</b>\n{top_text or '  Нет данных'}\n\n"
        f"👥 Пользователи: /users\n"
        f"🔗 Источники: /sources"
    )
    await update.message.reply_text(text, parse_mode="HTML")


_USERS_TABLE_MAX_ROWS = 30
_USER_ID_WIDTH = 12
_STAGE_WIDTH = 20
_DATE_WIDTH = 16


def _format_users_table(data: dict, now=None) -> str:
    """Таблица пользователей: этап, последняя активность (UTC), проверки, баланс."""
    rows = []
    for uid, user in (data or {}).items():
        if not isinstance(user, dict):
            continue
        checks = int(user.get("total_checks", 0) or 0)
        balance = user.get("balance", 0)
        if balance is None:
            balance = 0
        rows.append((
            str(uid),
            get_user_stage(user, now=now),
            get_last_activity_ts(user),
            checks,
            balance,
        ))
    if not rows:
        return "  нет пользователей"
    rows.sort(key=lambda r: (-r[2], -r[3], r[0]))
    lines = [
        f"{'user_id':<{_USER_ID_WIDTH}} {'этап':<{_STAGE_WIDTH}} "
        f"{'активность (UTC)':<{_DATE_WIDTH}} {'пров.':>5} {'баланс':>6}"
    ]
    for uid, stage, last_ts, checks, balance in rows[:_USERS_TABLE_MAX_ROWS]:
        bal = "∞" if balance == -1 else str(balance)
        lines.append(
            f"{uid[:_USER_ID_WIDTH]:<{_USER_ID_WIDTH}} "
            f"{STAGE_LABELS[stage]:<{_STAGE_WIDTH}} "
            f"{format_timestamp(last_ts):<{_DATE_WIDTH}} "
            f"{checks:>5} {bal:>6}"
        )
    if len(rows) > _USERS_TABLE_MAX_ROWS:
        lines.append(f"… ещё {len(rows) - _USERS_TABLE_MAX_ROWS} пользователей")
    return "<pre>" + "\n".join(lines) + "</pre>"


async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Админ-команда: этапы пользователей и дата последней активности."""
    if not _is_admin(update):
        return
    try:
        from storage import load_data
        data = await asyncio.to_thread(load_data)
        stage_counts = get_stage_counts(data)
        stages_line = ", ".join(
            f"{STAGE_LABELS[stage]}: {stage_counts.get(stage, 0)}"
            for stage in STAGE_ORDER
        )
        text = (
            "👥 <b>Пользователи</b>\n\n"
            f"🧭 <b>Этапы:</b> {stages_line}\n\n"
            f"{_format_users_table(data)}"
        )
        await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


_SOURCE_COL_WIDTH = 18
_SOURCE_TABLE_MAX_ROWS = 20


def _format_source_table(rows: list) -> str:
    """Форматирует агрегированные источники в моноширинную таблицу (<pre>)."""
    if not rows:
        return "  нет данных за период"
    lines = [
        f"{'источник':<{_SOURCE_COL_WIDTH}} {'запуски':>7} {'проверка':>8} {'конв.%':>7}"
    ]
    for r in rows[:_SOURCE_TABLE_MAX_ROWS]:
        name = r["source"][:_SOURCE_COL_WIDTH]
        lines.append(
            f"{name:<{_SOURCE_COL_WIDTH}} {r['launches']:>7} {r['checked']:>8} {r['conversion']:>6.1f}%"
        )
    if len(rows) > _SOURCE_TABLE_MAX_ROWS:
        lines.append(f"… ещё {len(rows) - _SOURCE_TABLE_MAX_ROWS} источников")
    total_launches = sum(r["launches"] for r in rows)
    total_checked = sum(r["checked"] for r in rows)
    total_conv = (total_checked / total_launches * 100) if total_launches else 0.0
    width = _SOURCE_COL_WIDTH + 1 + 7 + 1 + 8 + 1 + 7
    lines.append("-" * width)
    lines.append(
        f"{'ИТОГО':<{_SOURCE_COL_WIDTH}} {total_launches:>7} {total_checked:>8} {total_conv:>6.1f}%"
    )
    return "<pre>" + "\n".join(lines) + "</pre>"


async def sources_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Админ-статистика: источники переходов и конверсия за 7 и 30 дней."""
    if not _is_admin(update):
        return
    try:
        from source_tracking import get_source_stats
        stats_7 = await asyncio.to_thread(get_source_stats, 7)
        stats_30 = await asyncio.to_thread(get_source_stats, 30)
        text = (
            "📊 <b>Источники переходов</b>\n\n"
            "🗓 <b>За 7 дней</b>\n"
            f"{_format_source_table(stats_7)}\n\n"
            "🗓 <b>За 30 дней</b>\n"
            f"{_format_source_table(stats_30)}"
        )
        await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def ref_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update): return
    try:
        def _read_events():
            events = []
            with open("referral_events.jsonl", "r", encoding="utf-8") as f:
                for line in f:
                    events.append(json.loads(line.strip()))
            return events

        events = await asyncio.to_thread(_read_events)

        now = time.time()
        today = sum(1 for e in events if now - e.get("ts", 0) < 86400)
        week = sum(1 for e in events if now - e.get("ts", 0) < 604800)
        total = len(events)

        limit_shown = sum(1 for e in events if e.get("type") == "limit_ref_shown")
        aha_shown = sum(1 for e in events if e.get("type") == "aha_moment_shown")
        trigger5 = sum(1 for e in events if e.get("type") == "5check_trigger_shown")
        clicked = sum(1 for e in events if e.get("type") == "ref_link_clicked")
        confirmed = sum(1 for e in events if e.get("type") == "referral_confirmed")

        conv = f"{confirmed}/{clicked}" if clicked else "0/0"
        rate = f"{confirmed/clicked*100:.0f}%" if clicked else "0%"

        text = (
            f"📊 <b>Рефералы</b>\n\n"
            f"📅 Сегодня: {today}\n📈 7 дней: {week}\n📋 Всего: {total}\n\n"
            f"🔗 Ссылка показана: {limit_shown}\n"
            f"🎉 Aha-moment: {aha_shown}\n"
            f"📊 Триггер 5: {trigger5}\n"
            f"👆 Кликнуто: {clicked}\n"
            f"✅ Подтверждено: {confirmed}\n\n"
            f"💰 Конверсия: {conv} ({rate})"
        )
        await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def metrics_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update): return
    try:
        from rent_scanner.storage import Storage
        from rent_scanner.config import RuntimeConfig

        def _fetch_stats():
            config = RuntimeConfig.from_env()
            storage = Storage(config.database_path)
            return storage.full_stats()

        stats = await asyncio.to_thread(_fetch_stats)

        top = list(stats["by_source"].items())[:5]
        top_text = "\n".join(f"  {src}: {cnt}" for src, cnt in top) if top else "  нет данных"
        today = stats["today"]

        text = (
            f"📊 <b>Сканер</b>\n\n"
            f"👥 Подписчиков: {stats['subscribers']}\n"
            f"📋 Всего: {stats['total_leads']}\n"
            f"📤 Доставлено: {stats['total_notified']}\n\n"
            f"📅 <b>Сегодня:</b>\n"
            f"  Найдено: {today['found']}\n"
            f"  Доставлено: {today['delivered']}\n"
            f"  Ошибок: {today['errors']}\n\n"
            f"🏆 <b>Топ:</b>\n{top_text}"
        )
        await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def subscribers_count(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update): return
    try:
        from email_newsletter import get_active_subscribers
        subs = await asyncio.to_thread(get_active_subscribers)
        await update.message.reply_text(f"📧 Подписчиков: {len(subs)}")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def post_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update): return
    await update.message.reply_text("🔄 Отправляю дайджест...")
    try:
        from scheduler import send_group_digest
        await send_group_digest()
        await update.message.reply_text("✅ Дайджест отправлен!")
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def set_timezone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update): return
    user_id = str(update.effective_user.id)
    args = context.args

    if not args:
        await update.message.reply_text("🕐 /timezone Europe/Berlin", reply_markup=kb(update))
        return

    tz = args[0]
    user = await asyncio.to_thread(get_user, user_id)
    user["timezone"] = tz
    await asyncio.to_thread(save_user, user_id, user)
    await update.message.reply_text(f"✅ Часовой пояс: {tz}", reply_markup=kb(update))
