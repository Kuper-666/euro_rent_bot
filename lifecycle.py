"""
Жизненный цикл пользователя: этапы, последняя активность, напоминания.

Этапы (get_user_stage):
- new            — новый: зарегистрировался, но ещё не сделал ни одной проверки
- tried          — попробовал: сделал первую проверку (1 проверка)
- active         — активный: сделал 2+ проверки и ещё не исчерпал бесплатные
- exhausted_free — исчерпал бесплатное: все бесплатные проверки использованы,
                   баланса нет, платных покупок не было
- paying         — платящий: была оплата, VIP или безлимит
- sleeping       — спящий: не было активности 14+ дней (перекрывает остальные)

Напоминания:
- через 24 часа после первой проверки (first_check_at);
- реактивация через 14 дней без активности (get_last_activity_ts).
У обоих сообщений есть кнопка «Не присылать такие сообщения» (callback
mute_reminders), которая выставляет reminders_opt_out=True и отключает все
проактивные напоминания (включая старые return_inactive_users и
remind_last_free_check).
"""
import time
from datetime import datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from config import FREE_LIMIT

# ── Этапы ───────────────────────────────────────────────────────────

STAGE_NEW = "new"
STAGE_TRIED = "tried"
STAGE_ACTIVE = "active"
STAGE_EXHAUSTED_FREE = "exhausted_free"
STAGE_PAYING = "paying"
STAGE_SLEEPING = "sleeping"

STAGE_ORDER = (
    STAGE_NEW,
    STAGE_TRIED,
    STAGE_ACTIVE,
    STAGE_EXHAUSTED_FREE,
    STAGE_PAYING,
    STAGE_SLEEPING,
)

STAGE_LABELS = {
    STAGE_NEW: "новый",
    STAGE_TRIED: "попробовал",
    STAGE_ACTIVE: "активный",
    STAGE_EXHAUSTED_FREE: "исчерпал бесплатное",
    STAGE_PAYING: "платящий",
    STAGE_SLEEPING: "спящий",
}

# ── Интервалы и кнопка отказа ───────────────────────────────────────

SLEEPING_AFTER_SECONDS = 14 * 86400
FIRST_CHECK_REMINDER_DELAY = 24 * 3600
REACTIVATION_DELAY = 14 * 86400

REMINDER_OPTOUT_CALLBACK = "mute_reminders"
REMINDER_OPTOUT_LABEL = "Не присылать такие сообщения"


# ── Время ───────────────────────────────────────────────────────────

def parse_timestamp(value):
    """Парсит timestamp (unix-число, ISO-строка, datetime) в unix time.

    Пустые/нулевые значения возвращают None. Naive ISO-строки считаются UTC
    (как created_at, который пишется через datetime.now().isoformat() на
    сервере Render, работающем в UTC).
    """
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        return ts if ts > 0 else None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = dt.timestamp()
    return ts if ts > 0 else None


def get_last_activity_ts(user: dict) -> float:
    """Возвращает unix time последней активности пользователя (0.0 если нет).

    Основной источник — last_activity. Для старых записей, где его ещё не
    было, берём более ранние отметки: last_paid_at, first_check_at, created_at.
    """
    if not isinstance(user, dict):
        return 0.0
    for key in ("last_activity", "last_paid_at", "first_check_at", "created_at"):
        ts = parse_timestamp(user.get(key))
        if ts:
            return ts
    return 0.0


def format_timestamp(ts) -> str:
    """Форматирует unix time в дату/время UTC для админ-статистики."""
    parsed = parse_timestamp(ts)
    if not parsed:
        return "—"
    return datetime.fromtimestamp(parsed, tz=timezone.utc).strftime("%d.%m.%Y %H:%M")


def format_last_activity(user: dict) -> str:
    """Дата последней активности пользователя (UTC) или «—»."""
    return format_timestamp(get_last_activity_ts(user))


# ── Классификация этапов ────────────────────────────────────────────

def get_user_stage(user: dict, now=None) -> str:
    """Определяет этап пользователя.

    Приоритет: sleeping > paying > exhausted_free > active > tried > new.
    """
    if not isinstance(user, dict):
        return STAGE_NEW
    now = time.time() if now is None else now

    last_seen = get_last_activity_ts(user)
    if last_seen and (now - last_seen) >= SLEEPING_AFTER_SECONDS:
        return STAGE_SLEEPING

    if user.get("vip") or parse_timestamp(user.get("last_paid_at")):
        return STAGE_PAYING

    balance = user.get("balance", 0)
    if balance is None:
        balance = 0
    free_used = int(user.get("free_used", 0) or 0)
    total_checks = int(user.get("total_checks", 0) or 0)
    checks = max(total_checks, free_used)

    if checks <= 0:
        return STAGE_NEW
    if balance == 0 and free_used >= FREE_LIMIT:
        return STAGE_EXHAUSTED_FREE
    if checks >= 2:
        return STAGE_ACTIVE
    return STAGE_TRIED


def get_stage_counts(data: dict, now=None) -> dict:
    """Возвращает количество пользователей на каждом этапе."""
    counts = {stage: 0 for stage in STAGE_ORDER}
    for user in (data or {}).values():
        if not isinstance(user, dict):
            continue
        counts[get_user_stage(user, now=now)] += 1
    return counts


# ── Сообщения и кнопка отказа ───────────────────────────────────────

def build_reminder_keyboard() -> InlineKeyboardMarkup:
    """Inline-кнопка «Не присылать такие сообщения» для напоминаний."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            REMINDER_OPTOUT_LABEL,
            callback_data=REMINDER_OPTOUT_CALLBACK,
        )
    ]])


def _remaining_tail(user: dict) -> str:
    """Короткая подсказка, сколько проверок осталось и что делать дальше."""
    balance = user.get("balance", 0)
    if balance is None:
        balance = 0
    if balance == -1:
        return "У вас безлимит — можно проверить любое количество объявлений."
    free_used = int(user.get("free_used", 0) or 0)
    free_left = max(0, FREE_LIMIT - free_used)
    total_left = free_left + max(0, int(balance or 0))
    if total_left > 0:
        if total_left == 1:
            word = "проверка"
        elif total_left < 5:
            word = "проверки"
        else:
            word = "проверок"
        return (
            f"У вас осталось {total_left} {word} — отправьте ссылку или текст "
            f"следующего объявления."
        )
    return (
        "Бесплатные проверки закончились. Пакеты: /pay_3, /pay_9, /pay_19 "
        "или /pay."
    )


def build_first_check_reminder_text(user: dict) -> str:
    """Текст напоминания через 24 часа после первой проверки."""
    return (
        "👋 Вчера вы сделали первую проверку объявления.\n\n"
        "Как всё прошло? Если остались вопросы по цене, документам или "
        "договору — просто напишите, я помогу.\n\n"
        f"{_remaining_tail(user)}"
    )


def build_reactivation_text(user: dict) -> str:
    """Текст реактивации после 14 дней без активности."""
    return (
        "👋 Давно не виделись! Вы не заходили в бот больше двух недель.\n\n"
        "Сейчас хороший момент проверить новые объявления: отправьте ссылку "
        "или текст — я разберу за 5 секунд.\n\n"
        f"{_remaining_tail(user)}"
    )
