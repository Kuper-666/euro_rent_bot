"""
Реальная проверка состояния бота — Supabase, webhook, планировщик.

Отдельный модуль (не внутри bot.py), потому что и bot.py (для /health
HTTP-эндпоинта), и scheduler.py (для периодической проактивной проверки
с алертом) должны иметь возможность его импортировать. Если бы функция
жила в bot.py, а scheduler.py импортировал её оттуда — это создало бы
циклический импорт, так как bot.py уже импортирует scheduler.py на
верхнем уровне (from scheduler import update_last_activity, register_jobs).
"""

import os
import secrets
import time
import asyncio

_WEBHOOK_SECRET = None


def get_webhook_secret() -> str:
    """Secret token for webhook header check.

    From WEBHOOK_SECRET_TOKEN env if set, otherwise generated once per
    process. The same value is passed to setWebhook(secret_token=...)
    and compared against X-Telegram-Bot-Api-Secret-Token header.
    Never logged.
    """
    global _WEBHOOK_SECRET
    if _WEBHOOK_SECRET is None:
        _WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET_TOKEN") or secrets.token_urlsafe(32)
    return _WEBHOOK_SECRET


def webhook_path() -> str:
    return "/webhook"


async def run_health_checks(application, webhook_url: str, telegram_token: str = "") -> tuple[bool, dict]:
    """
    Реальная проверка состояния бота — Supabase, webhook, планировщик.

    Возвращает (overall_ok, checks_dict).
    """
    checks = {}

    try:
        from storage import get_user, _get_mode
        t0 = time.time()
        await asyncio.to_thread(get_user, "__healthcheck__")
        checks["storage"] = {
            "ok": True,
            "mode": _get_mode(),
            "latency_ms": round((time.time() - t0) * 1000, 1),
        }
    except Exception as e:
        checks["storage"] = {"ok": False, "error": str(e)[:200]}

    try:
        info = await application.bot.get_webhook_info()
        # SECURITY: never expose webhook URL — legacy URLs contained the
        # bot token in the path, and /health is unauthenticated.
        expected_url = webhook_url.rstrip("/") + webhook_path()
        url_matches = info.url == expected_url
        checks["webhook"] = {
            "ok": not info.last_error_message and url_matches,
            "url_matches_expected": url_matches,
            "pending_update_count": info.pending_update_count,
            "last_error_message": info.last_error_message,
            "last_error_date": info.last_error_date.isoformat() if info.last_error_date else None,
        }
        if not url_matches:
            import logging
            logging.warning("Webhook URL mismatch (URLs redacted)")
    except Exception as e:
        checks["webhook"] = {"ok": False, "error": str(e)[:200]}

    try:
        jobs = application.job_queue.jobs() if application.job_queue else []
        checks["scheduler"] = {"ok": len(jobs) > 0, "job_count": len(jobs)}
    except Exception as e:
        checks["scheduler"] = {"ok": False, "error": str(e)[:200]}

    overall_ok = all(c.get("ok") for c in checks.values())
    return overall_ok, checks
