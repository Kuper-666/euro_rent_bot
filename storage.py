import os
import json
import time
import logging

from alerting import alert_admin

logger = logging.getLogger(__name__)

DATA_FILE = "users_data.json"
SUPABASE_TABLE = "Users"

_storage_mode = None


def _get_mode():
    global _storage_mode
    if _storage_mode is None:
        if os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY"):
            _storage_mode = "supabase"
        else:
            _storage_mode = "json"
            logger.warning("Supabase not configured, using JSON file")
    return _storage_mode


def _get_supabase():
    from services.supabase_client import get_supabase
    return get_supabase()


# Алиас для обратной совместимости
_get_sb = _get_supabase


def _load_json():
    try:
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        logger.error(f"JSON load error: {e}, returning empty data")
    return {}


def _save_json(data):
    import tempfile
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(dir=".", suffix=".tmp")
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp_path, DATA_FILE)
    except Exception as e:
        logger.error(f"JSON save error: {e}")
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _user_to_row(uid: str, info: dict) -> dict:
    """Конвертирует пользовательский dict в строку Supabase."""
    # Приводим timestamp-поля к None если пустые (Supabase TIMESTAMPTZ не принимает "")
    created_at = info.get("created_at", "") or None
    last_paid_at = info.get("last_paid_at", 0) or None
    last_activity = info.get("last_activity", 0) or None

    return {
        "user_id": uid,
        "paid": info.get("pdf_paid", False),
        "count": info.get("free_used", 0),
        "lang": info.get("lang", ""),
        "created_at": created_at,
        "total_checks": info.get("total_checks", 0),
        "email": info.get("email", ""),
        "balance": info.get("balance", 0),
        "vip": info.get("vip", False),
        "ref_code": info.get("ref_code", ""),
        "referrals": json.dumps(info.get("referrals", [])),
        "last_paid_at": last_paid_at,
        "last_activity": last_activity,
        "filter_furnished": info.get("filter_furnished", False),
        "filter_pets": info.get("filter_pets", False),
        "filter_parking": info.get("filter_parking", False),
        "work_address": info.get("work_address", ""),
        "vip_criteria": info.get("vip_criteria", ""),
        "pdf_state": info.get("pdf_state", ""),
        "pdf_started_at": info.get("pdf_started_at", 0),
        "vip_state": info.get("vip_state", ""),
        "profile_state": info.get("profile_state", ""),
        "timezone": info.get("timezone", ""),
        "last_letter": info.get("last_letter", ""),
        "last_listing_url": info.get("last_listing_url", ""),
        "last_listing_text": info.get("last_listing_text", ""),
        "last_reminder": info.get("last_reminder", 0),
        "last_limit_reminder": info.get("last_limit_reminder", 0),
        "source": info.get("source", "") or "",
        "first_check_at": info.get("first_check_at", 0) or 0,
        "first_check_reminder_at": info.get("first_check_reminder_at", 0) or 0,
        "last_reactivation_at": info.get("last_reactivation_at", 0) or 0,
        "reminders_opt_out": bool(info.get("reminders_opt_out", False)),
    }


def _row_to_user(row: dict) -> dict:
    """Конвертирует строку Supabase в пользовательский dict."""
    referrals_raw = row.get("referrals", "[]")
    if isinstance(referrals_raw, str):
        try:
            referrals_raw = json.loads(referrals_raw)
        except (json.JSONDecodeError, TypeError):
            referrals_raw = []
    return {
        "pdf_paid": row.get("paid", False),
        "free_used": row.get("count", 0),
        "lang": row.get("lang", ""),
        "created_at": row.get("created_at", ""),
        "total_checks": row.get("total_checks", 0),
        "email": row.get("email", ""),
        "balance": row.get("balance", 0),
        "vip": row.get("vip", False),
        "ref_code": row.get("ref_code", ""),
        "referrals": referrals_raw if isinstance(referrals_raw, list) else [],
        "last_paid_at": row.get("last_paid_at", 0) or 0,
        "last_activity": row.get("last_activity", 0) or 0,
        "filter_furnished": row.get("filter_furnished", False),
        "filter_pets": row.get("filter_pets", False),
        "filter_parking": row.get("filter_parking", False),
        "work_address": row.get("work_address", ""),
        "vip_criteria": row.get("vip_criteria", ""),
        "pdf_state": row.get("pdf_state", ""),
        "pdf_started_at": row.get("pdf_started_at", 0),
        "vip_state": row.get("vip_state", ""),
        "profile_state": row.get("profile_state", ""),
        "timezone": row.get("timezone", ""),
        "last_letter": row.get("last_letter", ""),
        "last_listing_url": row.get("last_listing_url", ""),
        "last_listing_text": row.get("last_listing_text", ""),
        "last_reminder": row.get("last_reminder", 0),
        "last_limit_reminder": row.get("last_limit_reminder", 0),
        "source": row.get("source", "") or "",
        "first_check_at": row.get("first_check_at", 0) or 0,
        "first_check_reminder_at": row.get("first_check_reminder_at", 0) or 0,
        "last_reactivation_at": row.get("last_reactivation_at", 0) or 0,
        "reminders_opt_out": bool(row.get("reminders_opt_out", False)),
    }


# Колонки, которые появляются только после миграций (source —
# migrate_source_tracking.sql, остальные — migrate_lifecycle.sql). Если
# миграция ещё не применена, Supabase отвечает PGRST204 на INSERT/UPDATE с
# такой колонкой. Не роняем сохранение и не уходим в JSON-fallback: убираем
# отсутствующую колонку из строки и один раз предупреждаем админа.
_OPTIONAL_USER_COLUMNS = (
    "source",
    "first_check_at",
    "first_check_reminder_at",
    "last_reactivation_at",
    "reminders_opt_out",
)
_missing_user_columns = set()
_missing_migration_alerted = set()


def _prepare_row(uid: str, info: dict) -> dict:
    row = _user_to_row(uid, info)
    for col in _missing_user_columns:
        row.pop(col, None)
    return row


def _handle_missing_column(row_data: dict, err_str: str):
    """
    Если миграция ещё не применена, Supabase отвечает PGRST204 с именем
    отсутствующей колонки. Возвращаем копию строки без этой колонки и один
    раз алертим админа. None — если ошибка не про опциональную колонку.
    """
    if "PGRST204" not in err_str:
        return None
    missing = None
    for col in _OPTIONAL_USER_COLUMNS:
        if col in row_data and col in err_str:
            missing = col
            break
    if not missing:
        return None
    _missing_user_columns.add(missing)
    migration = (
        "migrate_source_tracking.sql"
        if missing == "source"
        else "migrate_lifecycle.sql"
    )
    if migration not in _missing_migration_alerted:
        _missing_migration_alerted.add(migration)
        logger.error(
            "Supabase: колонка Users.%s отсутствует — сохраняю без неё. Примени %s",
            missing, migration,
        )
        alert_admin(
            "pgrst204_source" if missing == "source" else "pgrst204_lifecycle",
            f"Supabase: колонка Users.{missing} ещё не создана (миграция "
            f"{migration} не применена). Бот продолжает работать, но поля "
            f"жизненного цикла/источника не сохраняются до применения миграции.",
        )
    return {k: v for k, v in row_data.items() if k != missing}


def _upsert_user_row(sb, uid: str, row_data: dict, exists: bool) -> None:
    """INSERT/UPDATE строки Users с отбрасыванием отсутствующих колонок."""
    for _ in range(len(_OPTIONAL_USER_COLUMNS) + 1):
        try:
            if exists:
                sb.table(SUPABASE_TABLE).update(row_data).eq("user_id", uid).execute()
            else:
                sb.table(SUPABASE_TABLE).insert(row_data).execute()
            return
        except Exception as inner_e:
            retry_row = _handle_missing_column(row_data, str(inner_e))
            if retry_row is None:
                raise
            row_data = retry_row


def load_data():
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                result = sb.table(SUPABASE_TABLE).select("*").execute()
                data = {}
                for row in result.data:
                    uid = str(row.get("user_id", ""))
                    if not uid:
                        continue
                    data[uid] = _row_to_user(row)
                return data
            except Exception as e:
                err_str = str(e)
                if "PGRST204" in err_str:
                    logger.error("Supabase schema mismatch, falling back to JSON: %s", e)
                    alert_admin(
                        "pgrst204",
                        "Supabase: колонка отсутствует в схеме (PGRST204). "
                        "Бот переключился на локальный JSON — данные не персистентны "
                        "между рестартами. Нужно применить миграцию в Supabase Dashboard.\n\n"
                        f"Детали: {err_str[:200]}",
                    )
                    return _load_json()
                logger.warning(f"Supabase load attempt {attempt+1} failed: {e}")
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
        logger.error("Supabase load failed after 3 attempts, falling back to JSON")
        alert_admin(
            "supabase_load_down",
            "Supabase недоступен (3 попытки исчерпаны) — load_data() упал на "
            "локальный JSON. Проверь статус Supabase и сетевую доступность.",
        )
        return _load_json()
    return _load_json()


def save_data(data):
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                # Получаем существующие user_id
                existing = set()
                result = sb.table(SUPABASE_TABLE).select("user_id").execute()
                for row in result.data:
                    uid = str(row.get("user_id", ""))
                    if uid:
                        existing.add(uid)

                # Обновляем или вставляем каждого пользователя
                for uid, info in data.items():
                    row_data = _prepare_row(uid, info)
                    _upsert_user_row(sb, uid, row_data, uid in existing)
                return
            except Exception as e:
                err_str = str(e)
                if "PGRST204" in err_str:
                    logger.error("Supabase schema mismatch, falling back to JSON: %s", e)
                    alert_admin(
                        "pgrst204",
                        "Supabase: колонка отсутствует в схеме (PGRST204). "
                        "Бот переключился на локальный JSON — данные не персистентны "
                        "между рестартами. Нужно применить миграцию в Supabase Dashboard.\n\n"
                        f"Детали: {err_str[:200]}",
                    )
                    break
                logger.warning(f"Supabase save attempt {attempt+1} failed: {e}")
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
    _save_json(data)


def save_user(user_id: str, user_data: dict):
    """Сохраняет одного пользователя (атомарная операция для платежей)."""
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                result = sb.table(SUPABASE_TABLE).select("user_id").eq("user_id", user_id).execute()
                row_data = _prepare_row(user_id, user_data)
                _upsert_user_row(sb, user_id, row_data, bool(result.data))
                return
            except Exception as e:
                err_str = str(e)
                # PGRST204 = column не существует в схеме — повторные попытки
                # бессмысленны, сразу fallback в JSON. Иначе 3 ретрая с sleep
                # блокируют вызывающий поток на несколько секунд зря.
                if "PGRST204" in err_str:
                    logger.error("Supabase schema mismatch (missing column), falling back to JSON: %s", e)
                    alert_admin(
                        "pgrst204",
                        "Supabase: колонка отсутствует в схеме (PGRST204). "
                        "Бот переключился на локальный JSON — данные не персистентны "
                        "между рестартами. Нужно применить миграцию в Supabase Dashboard.\n\n"
                        f"Детали: {err_str[:200]}",
                    )
                    break
                logger.warning(f"Supabase save_user attempt {attempt+1} for {user_id}: {e}")
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
    # Fallback
    data = _load_json()
    data[user_id] = user_data
    _save_json(data)


def add_balance_atomic(user_id: str, amount: int) -> int:
    """
    Атомарно увеличивает баланс пользователя на amount.
    Возвращает новый баланс.
    Использует Supabase RPC или UPDATE balance = balance + amount.
    """
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                # Используем PostgreSQL-подход: UPDATE ... SET balance = balance + amount
                # Supabase не поддерживает RETURNING напрямую через py-client,
                # поэтому делаем UPDATE, затем SELECT.
                result = sb.table(SUPABASE_TABLE).select("balance").eq("user_id", user_id).execute()
                if result.data:
                    current_balance = result.data[0].get("balance", 0)
                    new_balance = current_balance + amount
                    sb.table(SUPABASE_TABLE).update({"balance": new_balance}).eq("user_id", user_id).execute()
                    return new_balance
                else:
                    # Пользователя нет — создаём с балансом
                    sb.table(SUPABASE_TABLE).insert({
                        "user_id": user_id,
                        "balance": amount,
                        "free_used": 0,
                        "lang": "",
                        "created_at": datetime.now().isoformat(),
                        "total_checks": 0,
                        "email": "",
                        "vip": False,
                        "ref_code": f"ref_{hashlib.sha256(f'{user_id}eurorent2024'.encode()).hexdigest()[:8]}",
                    }).execute()
                    return amount
            except Exception as e:
                err_str = str(e)
                if "PGRST204" in err_str:
                    logger.error("Supabase schema mismatch in add_balance_atomic, falling back to JSON: %s", e)
                    alert_admin(
                        "pgrst204",
                        "Supabase: колонка отсутствует в схеме (PGRST204) в add_balance_atomic.\n\n"
                        f"Детали: {err_str[:200]}",
                    )
                    break
                logger.warning(f"Supabase add_balance_atomic attempt {attempt+1} for {user_id}: {e}")
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
    # Fallback to JSON
    data = _load_json()
    user = data.get(user_id, {"balance": 0})
    user["balance"] = user.get("balance", 0) + amount
    data[user_id] = user
    _save_json(data)
    return user["balance"]


def set_vip_atomic(user_id: str, vip: bool, criteria: str = "") -> bool:
    """
    Атомарно устанавливает VIP-статус и критерии.
    """
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                updates = {"vip": vip}
                if criteria:
                    updates["vip_criteria"] = criteria
                updates["vip_state"] = "awaiting_criteria" if vip and criteria == "" else ""
                sb.table(SUPABASE_TABLE).update(updates).eq("user_id", user_id).execute()
                return True
            except Exception as e:
                err_str = str(e)
                if "PGRST204" in err_str:
                    logger.error("Supabase schema mismatch in set_vip_atomic, falling back to JSON: %s", e)
                    alert_admin(
                        "pgrst204",
                        "Supabase: колонка отсутствует в схеме (PGRST204) в set_vip_atomic.\n\n"
                        f"Детали: {err_str[:200]}",
                    )
                    break
                logger.warning(f"Supabase set_vip_atomic attempt {attempt+1} for {user_id}: {e}")
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
    # Fallback
    data = _load_json()
    user = data.get(user_id, {})
    user["vip"] = vip
    if criteria:
        user["vip_criteria"] = criteria
    if vip and not criteria:
        user["vip_state"] = "awaiting_criteria"
    else:
        user["vip_state"] = ""
    data[user_id] = user
    _save_json(data)
    return True


import hashlib
from datetime import datetime


def get_user(user_id: str) -> dict:
    """Получает одного пользователя."""
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                result = sb.table(SUPABASE_TABLE).select("*").eq("user_id", user_id).execute()
                if result.data:
                    return _row_to_user(result.data[0])
                return {}
            except Exception as e:
                err_str = str(e)
                if "PGRST204" in err_str:
                    logger.error("Supabase schema mismatch, falling back to JSON: %s", e)
                    alert_admin(
                        "pgrst204",
                        "Supabase: колонка отсутствует в схеме (PGRST204). "
                        "Бот переключился на локальный JSON — данные не персистентны "
                        "между рестартами. Нужно применить миграцию в Supabase Dashboard.\n\n"
                        f"Детали: {err_str[:200]}",
                    )
                    break
                logger.warning(f"Supabase get_user attempt {attempt+1} for {user_id}: {e}")
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
    data = _load_json()
    return data.get(user_id, {})


# ── Mobile app account linking (EuroRent Lens) ──────────────────────
#
# Связывает Google-аккаунт мобильного приложения с Telegram user_id, чтобы
# баланс/лимиты проверок были общими между ботом и приложением (решение:
# один и тот же лимит бесплатных проверок, а не отдельный для мобильных).
# Таблица создаётся migrate_mobile_links.sql. JSON-фоллбек — отдельный
# файл, а не users_data.json, чтобы не путать структуру данных.

MOBILE_LINKS_TABLE = "MobileLinks"
MOBILE_LINKS_JSON_FILE = "mobile_links.json"


def _load_mobile_links_json() -> dict:
    try:
        if os.path.exists(MOBILE_LINKS_JSON_FILE):
            with open(MOBILE_LINKS_JSON_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        logger.warning("Failed to load mobile_links.json: %s", e)
    return {}


def _save_mobile_links_json(data: dict) -> None:
    try:
        import tempfile
        tmp_fd, tmp_path = tempfile.mkstemp(dir=".", suffix=".tmp")
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp_path, MOBILE_LINKS_JSON_FILE)
    except Exception as e:
        logger.warning("Failed to save mobile_links.json: %s", e)


def link_mobile_account(google_user_id: str, telegram_user_id: str, email: str = "") -> bool:
    """Привязывает google_user_id мобильного приложения к telegram_user_id."""
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                row = {
                    "google_user_id": google_user_id,
                    "telegram_user_id": telegram_user_id,
                    "email": email,
                }
                existing = sb.table(MOBILE_LINKS_TABLE).select("google_user_id").eq(
                    "google_user_id", google_user_id
                ).execute()
                if existing.data:
                    sb.table(MOBILE_LINKS_TABLE).update(row).eq(
                        "google_user_id", google_user_id
                    ).execute()
                else:
                    sb.table(MOBILE_LINKS_TABLE).insert(row).execute()
                return True
            except Exception as e:
                err_str = str(e)
                if "PGRST204" in err_str or "PGRST205" in err_str:
                    logger.error("MobileLinks table/schema issue, falling back to JSON: %s", e)
                    alert_admin(
                        "mobile_links_schema",
                        "Таблица MobileLinks недоступна в Supabase (не создана или "
                        "устарела схема). Нужно применить migrate_mobile_links.sql.\n\n"
                        f"Детали: {err_str[:200]}",
                    )
                    break
                logger.warning("Supabase link_mobile_account attempt %d: %s", attempt + 1, e)
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
    data = _load_mobile_links_json()
    data[google_user_id] = {"telegram_user_id": telegram_user_id, "email": email}
    _save_mobile_links_json(data)
    return True


def resolve_mobile_account(google_user_id: str):
    """Возвращает telegram_user_id, привязанный к google_user_id, либо None."""
    if _get_mode() == "supabase":
        for attempt in range(3):
            try:
                sb = _get_supabase()
                result = sb.table(MOBILE_LINKS_TABLE).select("telegram_user_id").eq(
                    "google_user_id", google_user_id
                ).execute()
                if result.data:
                    return result.data[0]["telegram_user_id"]
                return None
            except Exception as e:
                err_str = str(e)
                if "PGRST204" in err_str or "PGRST205" in err_str:
                    logger.error("MobileLinks table/schema issue, falling back to JSON: %s", e)
                    break
                logger.warning("Supabase resolve_mobile_account attempt %d: %s", attempt + 1, e)
                if attempt < 2:
                    time.sleep(1 * (attempt + 1))
    data = _load_mobile_links_json()
    entry = data.get(google_user_id)
    return entry["telegram_user_id"] if entry else None


def save_mobile_analysis(telegram_user_id: str, listing_text: str, analysis: str,
                          city: str = "", price: float = None, score: int = None) -> None:
    """Сохраняет запись в персональную историю анализов мобильного приложения."""
    if _get_mode() == "supabase":
        try:
            sb = _get_supabase()
            sb.table("MobileAnalysisHistory").insert({
                "telegram_user_id": telegram_user_id,
                "listing_text": listing_text[:5000],
                "analysis": analysis,
                "city": city,
                "price": price,
                "score": score,
            }).execute()
            return
        except Exception as e:
            logger.warning("save_mobile_analysis failed: %s", e)
    # JSON fallback — append-only, локальный, не персистентен между рестартами
    try:
        import tempfile
        path = "mobile_analysis_history.json"
        data = []
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        data.append({
            "telegram_user_id": telegram_user_id,
            "listing_text": listing_text[:5000],
            "analysis": analysis,
            "city": city, "price": price, "score": score,
            "created_at": time.time(),
        })
        data = data[-500:]  # не даём файлу расти бесконечно
        tmp_fd, tmp_path = tempfile.mkstemp(dir=".", suffix=".tmp")
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception as e:
        logger.warning("save_mobile_analysis JSON fallback failed: %s", e)


def get_mobile_analysis_history(telegram_user_id: str, limit: int = 20) -> list:
    """Возвращает последние `limit` записей истории для этого пользователя,
    отсортированные от новых к старым."""
    if _get_mode() == "supabase":
        try:
            sb = _get_supabase()
            result = (
                sb.table("MobileAnalysisHistory")
                .select("*")
                .eq("telegram_user_id", telegram_user_id)
                .order("created_at", desc=True)
                .limit(limit)
                .execute()
            )
            return result.data or []
        except Exception as e:
            logger.warning("get_mobile_analysis_history failed: %s", e)
            return []
    path = "mobile_analysis_history.json"
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        filtered = [d for d in data if d.get("telegram_user_id") == telegram_user_id]
        filtered.sort(key=lambda d: d.get("created_at", 0), reverse=True)
        return filtered[:limit]
    except Exception as e:
        logger.warning("get_mobile_analysis_history JSON fallback failed: %s", e)
        return []
