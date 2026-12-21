"""
Учёт источников переходов (first-touch attribution) и конверсии каналов.

Как работает:
- При первом /start пользователя в Users.source пишется нормализованная
  метка из deep-link'а (?start=instagram). Повторные /start источник не
  перезаписывают (first-touch).
- Каждая успешная проверка (анализ объявления) пишется в таблицу UserChecks
  с user_id и временем — по ней считается, сделал ли пользователь хотя бы
  одну проверку.
- get_source_stats(days) агрегирует пользователей, созданных за период, по
  source: запуски (кол-во пользователей) / сделали проверку / конверсия %.
"""
import os
import re
import json
import time
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

SOURCE_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
CHECKS_TABLE = "UserChecks"
CHECKS_FALLBACK_FILE = "user_checks.jsonl"

# Служебные payload'ы бота, которые не являются рекламными метками.
_INTERNAL_PAYLOADS = {
    "help",
    "subscribe_email",
    "unsubscribe_email",
}

_checks_table_warned = False


def normalize_source(raw) -> str:
    """
    Приводит payload из /start к метке источника.

    - пусто / None -> 'direct'
    - _tgr_... (FindMini) -> 'findmini'
    - ref_... (реферальная ссылка) -> 'referral'
    - an_... / analyze_... (ссылка на разбор объявления) -> 'share'
    - служебные (help, unsubscribe_email, ...) -> 'direct'
    - [a-z0-9_-]{1,64} -> как есть (в нижнем регистре)
    - всё остальное -> 'other'
    """
    if raw is None:
        return "direct"
    s = str(raw).strip().lower()
    if not s:
        return "direct"
    if s.startswith("_tgr_"):
        return "findmini"
    if s.startswith("ref_"):
        return "referral"
    if s.startswith("an_") or s.startswith("analyze_"):
        return "share"
    if s in _INTERNAL_PAYLOADS:
        return "direct"
    if SOURCE_RE.fullmatch(s):
        return s
    return "other"


def record_user_check(user_id: str, source: str = "") -> None:
    """Фиксирует успешную проверку пользователя (Supabase UserChecks / JSONL)."""
    global _checks_table_warned
    uid = str(user_id)
    if not uid:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        from storage import _get_mode, _get_supabase
        if _get_mode() == "supabase":
            try:
                sb = _get_supabase()
                sb.table(CHECKS_TABLE).insert({
                    "user_id": uid,
                    "source": source or "",
                    "created_at": now_iso,
                }).execute()
                return
            except Exception as e:
                err = str(e)
                if ("PGRST204" in err or "PGRST205" in err) and not _checks_table_warned:
                    _checks_table_warned = True
                    logger.error("UserChecks table missing (%s) — falling back to JSONL", e)
                    try:
                        from alerting import alert_admin
                        alert_admin(
                            "userchecks_missing",
                            "Supabase: таблица UserChecks не найдена. "
                            "Примени migrate_source_tracking.sql — иначе проверки "
                            "пишутся только в локальный JSONL и теряются при рестарте.",
                        )
                    except Exception:
                        pass
                else:
                    logger.warning("UserChecks insert failed: %s", e)
    except Exception as e:
        logger.warning("record_user_check storage error: %s", e)

    try:
        with open(CHECKS_FALLBACK_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "user_id": uid,
                "source": source or "",
                "ts": time.time(),
            }, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning("record_user_check JSONL fallback failed: %s", e)


def _load_check_user_ids() -> set:
    """Возвращает set user_id, у которых есть хотя бы одна запись в UserChecks."""
    ids = set()

    # JSONL fallback (локальный режим / если таблица ещё не создана)
    try:
        if os.path.exists(CHECKS_FALLBACK_FILE):
            with open(CHECKS_FALLBACK_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    uid = str(row.get("user_id", ""))
                    if uid:
                        ids.add(uid)
    except Exception as e:
        logger.warning("reading %s failed: %s", CHECKS_FALLBACK_FILE, e)

    try:
        from storage import _get_mode, _get_supabase
        if _get_mode() == "supabase":
            sb = _get_supabase()
            page = 1000
            start = 0
            while True:
                res = (
                    sb.table(CHECKS_TABLE)
                    .select("user_id")
                    .range(start, start + page - 1)
                    .execute()
                )
                rows = res.data or []
                for r in rows:
                    uid = str(r.get("user_id", ""))
                    if uid:
                        ids.add(uid)
                if len(rows) < page:
                    break
                start += page
    except Exception as e:
        logger.warning("reading UserChecks from Supabase failed: %s", e)
    return ids


def _parse_created_at(value):
    """Парсит created_at (ISO-строка / datetime / unix time) в unix time."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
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
        # created_at в JSON-режиме пишется через datetime.now().isoformat()
        # (naive, локальное время сервера); на Render это UTC.
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def get_source_stats(days: int = 7) -> list:
    """
    Агрегирует пользователей, впервые запустивших бота за последние `days` дней,
    по источнику. Возвращает список словарей:
      {"source", "launches", "checked", "conversion"}
    отсортированный по launches desc.
    """
    from storage import load_data
    data = load_data() or {}
    cutoff = time.time() - days * 86400
    check_ids = _load_check_user_ids()

    stats = {}
    for uid, user in data.items():
        if not isinstance(user, dict):
            continue
        created = _parse_created_at(user.get("created_at"))
        if created is None or created < cutoff:
            continue
        src = normalize_source(user.get("source") or "direct")
        row = stats.setdefault(src, {"source": src, "launches": 0, "checked": 0})
        row["launches"] += 1
        if user.get("total_checks", 0) >= 1 or str(uid) in check_ids:
            row["checked"] += 1

    result = []
    for row in stats.values():
        launches = row["launches"]
        checked = row["checked"]
        row["conversion"] = round(checked / launches * 100, 1) if launches else 0.0
        result.append(row)
    result.sort(key=lambda r: (-r["launches"], -r["checked"], r["source"]))
    return result
