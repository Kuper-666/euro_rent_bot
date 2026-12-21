"""
Тесты жизненного цикла пользователя: этапы, last_activity, напоминания
(24 часа после первой проверки / 14 дней без активности), кнопка отказа,
хендлеры и админ-статистика.
"""
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, AsyncMock, patch

os.environ.setdefault("TELEGRAM_TOKEN", "123456789:test-token-for-unit-tests")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key-for-unit-tests")
os.environ.setdefault("MOBILE_API_KEY", "test_mobile_secret")
# Never hit the real Supabase from unit tests (config.load_dotenv() does not
# override already-set env vars, so empty strings keep storage in JSON mode).
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_KEY"] = ""

sys.path.insert(0, os.path.dirname(__file__))

import lifecycle
import scheduler
import storage
import metrics as _metrics_module

_metrics_module.METRICS_FILE = os.path.join(tempfile.gettempdir(), "test_lifecycle_metrics.jsonl")

import source_tracking as _source_tracking_module
_source_tracking_module.CHECKS_FALLBACK_FILE = os.path.join(
    tempfile.gettempdir(), "test_lifecycle_checks.jsonl"
)

NOW = 2_000_000_000.0


def _user(**overrides):
    base = {
        "created_at": datetime.fromtimestamp(NOW - 3600, tz=timezone.utc).isoformat(),
        "last_activity": NOW - 3600,
    }
    base.update(overrides)
    return base


def _keyboard_has_optout(markup):
    if markup is None:
        return False
    for row in markup.inline_keyboard:
        for btn in row:
            if btn.text == "Не присылать такие сообщения" and btn.callback_data == "mute_reminders":
                return True
    return False


def _make_update(user_id=123, chat_type="private"):
    update = MagicMock()
    update.message.text = "test"
    update.message.reply_text = AsyncMock()
    update.message.reply_photo = AsyncMock()
    update.effective_user.id = user_id
    update.effective_user.is_bot = False
    update.effective_chat.type = chat_type
    update.effective_chat.id = user_id
    update.callback_query = MagicMock()
    update.callback_query.from_user.id = user_id
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_reply_markup = AsyncMock()
    update.language_code = "ru"
    return update


# ── Этапы пользователя ──────────────────────────────────────────────

class TestUserStage(unittest.TestCase):
    def test_new_user(self):
        self.assertEqual(lifecycle.get_user_stage(_user(), now=NOW), "new")

    def test_new_user_without_timestamps(self):
        self.assertEqual(lifecycle.get_user_stage({}, now=NOW), "new")

    def test_tried_after_first_check(self):
        user = _user(total_checks=1, free_used=1, balance=0)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "tried")

    def test_legacy_tried_without_total_checks(self):
        user = _user(free_used=1, balance=0)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "tried")

    def test_active_after_second_check(self):
        user = _user(total_checks=2, free_used=2, balance=0)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "active")

    def test_exhausted_free(self):
        user = _user(total_checks=3, free_used=3, balance=0)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "exhausted_free")

    def test_balance_positive_not_exhausted(self):
        user = _user(total_checks=3, free_used=3, balance=2)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "active")

    def test_paying_by_last_paid_at(self):
        user = _user(total_checks=0, last_paid_at=NOW - 100)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "paying")

    def test_paying_by_vip(self):
        user = _user(vip=True)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "paying")

    def test_paying_overrides_exhausted(self):
        user = _user(total_checks=5, free_used=3, balance=0, last_paid_at=NOW - 100)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "paying")

    def test_sleeping_after_14_days(self):
        user = _user(last_activity=NOW - 14 * 86400)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "sleeping")

    def test_not_sleeping_one_second_before_14_days(self):
        user = _user(last_activity=NOW - 14 * 86400 + 1)
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "new")

    def test_sleeping_overrides_paying(self):
        user = _user(
            vip=True,
            last_paid_at=NOW - 20 * 86400,
            last_activity=NOW - 15 * 86400,
            total_checks=5,
        )
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "sleeping")

    def test_sleeping_falls_back_to_created_at(self):
        user = {
            "created_at": datetime.fromtimestamp(
                NOW - 15 * 86400, tz=timezone.utc
            ).isoformat(),
            "total_checks": 0,
        }
        self.assertEqual(lifecycle.get_user_stage(user, now=NOW), "sleeping")

    def test_stage_labels_cover_all_stages(self):
        for stage in lifecycle.STAGE_ORDER:
            self.assertIn(stage, lifecycle.STAGE_LABELS)

    def test_stage_counts(self):
        data = {
            "1": _user(),
            "2": _user(total_checks=1, free_used=1),
            "3": _user(total_checks=2, free_used=2),
            "4": _user(total_checks=3, free_used=3, balance=0),
            "5": _user(last_paid_at=NOW - 100),
            "6": _user(last_activity=NOW - 15 * 86400),
        }
        counts = lifecycle.get_stage_counts(data, now=NOW)
        self.assertEqual(counts, {
            "new": 1, "tried": 1, "active": 1,
            "exhausted_free": 1, "paying": 1, "sleeping": 1,
        })


# ── Последняя активность ────────────────────────────────────────────

class TestLastActivity(unittest.TestCase):
    def test_prefers_last_activity(self):
        user = {"last_activity": 500, "last_paid_at": 400, "created_at": "2020-01-01T00:00:00Z"}
        self.assertEqual(lifecycle.get_last_activity_ts(user), 500.0)

    def test_falls_back_to_last_paid_at(self):
        user = {"last_paid_at": 400, "created_at": "2020-01-01T00:00:00Z"}
        self.assertEqual(lifecycle.get_last_activity_ts(user), 400.0)

    def test_falls_back_to_first_check_at(self):
        user = {"first_check_at": 300, "created_at": "2020-01-01T00:00:00Z"}
        self.assertEqual(lifecycle.get_last_activity_ts(user), 300.0)

    def test_falls_back_to_created_at_iso(self):
        user = {"created_at": "2026-01-02T03:04:00+00:00"}
        expected = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc).timestamp()
        self.assertAlmostEqual(lifecycle.get_last_activity_ts(user), expected)

    def test_zero_when_no_data(self):
        self.assertEqual(lifecycle.get_last_activity_ts({}), 0.0)
        self.assertEqual(lifecycle.get_last_activity_ts(None), 0.0)

    def test_format_timestamp(self):
        ts = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc).timestamp()
        self.assertEqual(lifecycle.format_timestamp(ts), "02.01.2026 03:04")
        self.assertEqual(lifecycle.format_timestamp(0), "—")
        self.assertEqual(lifecycle.format_timestamp(None), "—")


# ── Storage: новые поля и fallback отсутствующих колонок ────────────

class TestLifecycleStorage(unittest.TestCase):
    def setUp(self):
        storage._missing_user_columns.clear()
        storage._missing_migration_alerted.clear()

    def tearDown(self):
        storage._missing_user_columns.clear()
        storage._missing_migration_alerted.clear()

    def test_new_fields_survive_round_trip(self):
        user = {
            "first_check_at": 111.5,
            "first_check_reminder_at": 222.5,
            "last_reactivation_at": 333.5,
            "reminders_opt_out": True,
        }
        restored = storage._row_to_user(storage._user_to_row("1", user))
        self.assertEqual(restored["first_check_at"], 111.5)
        self.assertEqual(restored["first_check_reminder_at"], 222.5)
        self.assertEqual(restored["last_reactivation_at"], 333.5)
        self.assertIs(restored["reminders_opt_out"], True)

    def test_new_fields_defaults(self):
        restored = storage._row_to_user(storage._user_to_row("1", {}))
        self.assertEqual(restored["first_check_at"], 0)
        self.assertEqual(restored["first_check_reminder_at"], 0)
        self.assertEqual(restored["last_reactivation_at"], 0)
        self.assertIs(restored["reminders_opt_out"], False)

    def test_row_to_user_none_coerced(self):
        restored = storage._row_to_user({
            "last_activity": None,
            "last_paid_at": None,
            "first_check_at": None,
            "reminders_opt_out": None,
        })
        self.assertEqual(restored["last_activity"], 0)
        self.assertEqual(restored["last_paid_at"], 0)
        self.assertEqual(restored["first_check_at"], 0)
        self.assertIs(restored["reminders_opt_out"], False)

    def test_missing_column_dropped_and_alerted_once(self):
        row = storage._prepare_row("1", {
            "balance": 5, "source": "instagram",
            "first_check_at": 123, "reminders_opt_out": True,
        })
        err = "PGRST204: Could not find the 'first_check_at' column of 'Users' in the schema cache"
        with patch("storage.alert_admin") as mock_alert:
            retry = storage._handle_missing_column(row, err)
            self.assertNotIn("first_check_at", retry)
            self.assertEqual(retry["source"], "instagram")
            self.assertEqual(retry["reminders_opt_out"], True)
            mock_alert.assert_called_once()
            # Повторная ошибка по той же колонке не алертит снова
            retry2 = storage._handle_missing_column(row, err)
            self.assertNotIn("first_check_at", retry2)
            mock_alert.assert_called_once()
        # Последующие _prepare_row уже не включают эту колонку
        prepared = storage._prepare_row("1", {"balance": 5, "first_check_at": 123})
        self.assertNotIn("first_check_at", prepared)

    def test_non_optional_pgrst204_returns_none(self):
        row = storage._prepare_row("1", {"balance": 5})
        err = "PGRST204: Could not find the 'unknown_col' column of 'Users' in the schema cache"
        self.assertIsNone(storage._handle_missing_column(row, err))

    def test_upsert_retries_multiple_missing_columns(self):
        class FakeSB:
            def __init__(self, missing):
                self.missing = set(missing)
                self.rows = []
                self._pending = None

            def table(self, name):
                return self

            def update(self, row):
                self._pending = row
                return self

            def insert(self, row):
                self._pending = row
                return self

            def eq(self, *args, **kwargs):
                return self

            def execute(self):
                for col in self._pending:
                    if col in self.missing:
                        raise Exception(
                            f"PGRST204: Could not find the '{col}' column of 'Users' in the schema cache"
                        )
                self.rows.append(dict(self._pending))
                return MagicMock()

        fake = FakeSB(["first_check_at", "reminders_opt_out"])
        row = storage._prepare_row("1", {
            "balance": 5, "first_check_at": 123, "reminders_opt_out": True,
        })
        with patch("storage.alert_admin"):
            storage._upsert_user_row(fake, "1", row, exists=True)
        self.assertEqual(len(fake.rows), 1)
        self.assertNotIn("first_check_at", fake.rows[0])
        self.assertNotIn("reminders_opt_out", fake.rows[0])
        self.assertEqual(fake.rows[0]["balance"], 5)
        self.assertIn("first_check_at", storage._missing_user_columns)
        self.assertIn("reminders_opt_out", storage._missing_user_columns)


# ── process_listing: first_check_at ─────────────────────────────────

class TestFirstCheckTimestamp(unittest.IsolatedAsyncioTestCase):
    async def _run_process_listing(self, user):
        from handlers import listing_analyzer as la
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Analysis result"))]
        update = _make_update(user_id=123)
        ctx = MagicMock()
        ctx.bot.username = "TestBot"
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        with patch.dict(os.environ, {"ADMIN_ID": "-1"}), \
             patch("services.keyboards.get_lang", return_value="ru"), \
             patch.object(la, "client") as mock_client, \
             patch.object(la, "get_user", return_value=user), \
             patch.object(la, "save_user") as mock_save, \
             patch.object(la, "record_user_check"), \
             patch.object(la, "track_last_url"), \
             patch.object(la, "record_price"), \
             patch.object(la, "record_listing"), \
             patch.object(la, "detect_city", return_value=None), \
             patch.object(la, "extract_price", return_value=None), \
             patch.object(la, "extract_score", return_value=7), \
             patch.object(la, "log_referral_event"):
            mock_client.chat.completions.create.return_value = mock_response
            await la.process_listing(update, ctx, "Wohnung Berlin 1200 EUR", "123", "ru")
        return mock_save

    async def test_first_check_sets_first_check_at_and_activity(self):
        user = {"free_used": 0, "balance": 0, "total_checks": 0, "source": "instagram"}
        mock_save = await self._run_process_listing(user)
        saved = mock_save.call_args[0][1]
        self.assertIn("first_check_at", saved)
        self.assertGreater(saved["first_check_at"], 0)
        self.assertGreater(saved["last_activity"], 0)

    async def test_second_check_does_not_overwrite_first_check_at(self):
        user = {"free_used": 1, "balance": 0, "total_checks": 1, "source": "instagram"}
        mock_save = await self._run_process_listing(user)
        saved = mock_save.call_args[0][1]
        self.assertFalse(saved.get("first_check_at"))
        self.assertGreater(saved["last_activity"], 0)


# ── Планировщик: напоминание через 24 часа ──────────────────────────

class TestFirstCheckReminderJob(unittest.IsolatedAsyncioTestCase):
    async def test_sends_once_after_24h_with_optout_button(self):
        now = time.time()
        data = {
            "1": {"first_check_at": now - 25 * 3600, "free_used": 1, "total_checks": 1, "balance": 0},
            "2": {"first_check_at": now - 23 * 3600, "free_used": 1, "total_checks": 1, "balance": 0},
            "3": {"first_check_at": now - 30 * 3600, "reminders_opt_out": True},
            "4": {"free_used": 1, "total_checks": 1},  # legacy, без first_check_at
            "5": {"first_check_at": now - 30 * 3600, "first_check_reminder_at": now - 100},
            "abc": {"first_check_at": now - 30 * 3600},
        }
        with patch("storage.load_data", return_value=data), \
             patch("storage.save_data") as mock_save, \
             patch("scheduler._safe_send", new_callable=AsyncMock) as mock_send:
            await scheduler.remind_first_check()

        self.assertEqual(mock_send.await_count, 1)
        args, kwargs = mock_send.call_args
        self.assertEqual(args[0], 1)
        self.assertIn("первую проверку", args[1])
        self.assertTrue(_keyboard_has_optout(kwargs["reply_markup"]))
        self.assertGreater(data["1"]["first_check_reminder_at"], 0)
        self.assertNotIn("first_check_reminder_at", data["2"])
        self.assertNotIn("first_check_reminder_at", data["3"])
        self.assertNotIn("first_check_reminder_at", data["4"])
        self.assertEqual(data["5"]["first_check_reminder_at"], now - 100)
        self.assertNotIn("first_check_reminder_at", data["abc"])
        mock_save.assert_called_once()

        # Повторный запуск не шлёт повторно
        with patch("storage.load_data", return_value=data), \
             patch("storage.save_data"), \
             patch("scheduler._safe_send", new_callable=AsyncMock) as mock_send2:
            await scheduler.remind_first_check()
        mock_send2.assert_not_awaited()


# ── Планировщик: реактивация через 14 дней ──────────────────────────

class TestReactivationJob(unittest.IsolatedAsyncioTestCase):
    async def test_sends_once_per_inactivity_period_with_optout_button(self):
        now = time.time()
        old_iso = datetime.fromtimestamp(now - 16 * 86400, tz=timezone.utc).isoformat()
        data = {
            "1": {"last_activity": now - 15 * 86400, "free_used": 3, "total_checks": 3, "balance": 0},
            "2": {"last_activity": now - 13 * 86400},
            "3": {"last_activity": now - 20 * 86400, "reminders_opt_out": True},
            "4": {"last_activity": now - 20 * 86400, "last_reactivation_at": now - 2 * 86400},
            "5": {"last_activity": now - 20 * 86400, "last_reactivation_at": now - 25 * 86400},
            "6": {"created_at": old_iso},
        }
        with patch("storage.load_data", return_value=data), \
             patch("storage.save_data") as mock_save, \
             patch("scheduler._safe_send", new_callable=AsyncMock) as mock_send:
            await scheduler.reactivate_inactive_users()

        sent_ids = {call.args[0] for call in mock_send.call_args_list}
        self.assertEqual(sent_ids, {1, 5, 6})
        for call in mock_send.call_args_list:
            self.assertIn("двух недель", call.args[1])
            self.assertTrue(_keyboard_has_optout(call.kwargs["reply_markup"]))
        self.assertGreater(data["1"]["last_reactivation_at"], 0)
        self.assertNotIn("last_reactivation_at", data["2"])
        self.assertNotIn("last_reactivation_at", data["3"])
        self.assertEqual(data["4"]["last_reactivation_at"], now - 2 * 86400)
        mock_save.assert_called_once()

        # Повторный запуск не спамит
        with patch("storage.load_data", return_value=data), \
             patch("storage.save_data"), \
             patch("scheduler._safe_send", new_callable=AsyncMock) as mock_send2:
            await scheduler.reactivate_inactive_users()
        mock_send2.assert_not_awaited()


# ── Существующие напоминания уважают opt-out и дают кнопку ──────────

class TestExistingRemindersRespectOptOut(unittest.IsolatedAsyncioTestCase):
    async def test_return_inactive_users_skips_opted_out_and_adds_button(self):
        now = time.time()
        data = {
            "1": {"balance": 5, "last_paid_at": now - 10 * 86400,
                  "last_activity": now - 10 * 86400},
            "2": {"balance": 5, "last_paid_at": now - 10 * 86400,
                  "last_activity": now - 10 * 86400, "reminders_opt_out": True},
        }
        with patch("storage.load_data", return_value=data), \
             patch("storage.save_data") as mock_save, \
             patch("scheduler._safe_send", new_callable=AsyncMock) as mock_send:
            await scheduler.return_inactive_users()
        self.assertEqual(mock_send.await_count, 1)
        self.assertEqual(mock_send.call_args.args[0], 1)
        self.assertTrue(_keyboard_has_optout(mock_send.call_args.kwargs["reply_markup"]))
        self.assertNotIn("last_reminder", data["2"])
        mock_save.assert_called_once()

    async def test_remind_last_free_check_skips_opted_out_and_adds_button(self):
        data = {
            "1": {"balance": 0, "free_used": 2, "last_limit_reminder": 0},
            "2": {"balance": 0, "free_used": 2, "last_limit_reminder": 0,
                  "reminders_opt_out": True},
        }
        with patch("storage.load_data", return_value=data), \
             patch("storage.save_data") as mock_save, \
             patch("scheduler._safe_send", new_callable=AsyncMock) as mock_send:
            await scheduler.remind_last_free_check()
        self.assertEqual(mock_send.await_count, 1)
        self.assertEqual(mock_send.call_args.args[0], 1)
        self.assertTrue(_keyboard_has_optout(mock_send.call_args.kwargs["reply_markup"]))
        self.assertGreater(data["1"]["last_limit_reminder"], 0)
        self.assertEqual(data["2"]["last_limit_reminder"], 0)
        mock_save.assert_called_once()


# ── Регистрация новых задач ─────────────────────────────────────────

class TestRegisterJobs(unittest.TestCase):
    def test_new_jobs_registered(self):
        application = MagicMock()
        jq = MagicMock()
        application.job_queue = jq
        scheduler.register_jobs(application)
        repeating = [c.args[0] for c in jq.run_repeating.call_args_list]
        self.assertIn(scheduler.remind_first_check, repeating)
        self.assertIn(scheduler.reactivate_inactive_users, repeating)


# ── Хендлеры: активность и кнопка отказа ────────────────────────────

class TestLifecycleHandlers(unittest.IsolatedAsyncioTestCase):
    async def test_touch_activity_updates_private_user(self):
        from handlers import lifecycle as lc
        update = _make_update(user_id=123, chat_type="private")
        with patch("handlers.lifecycle.update_last_activity") as mock_upd:
            await lc.touch_activity(update, None)
        mock_upd.assert_called_once_with("123")

    async def test_touch_activity_skips_groups_and_bots(self):
        from handlers import lifecycle as lc
        group_update = _make_update(user_id=123, chat_type="supergroup")
        bot_update = _make_update(user_id=123, chat_type="private")
        bot_update.effective_user.is_bot = True
        with patch("handlers.lifecycle.update_last_activity") as mock_upd:
            await lc.touch_activity(group_update, None)
            await lc.touch_activity(bot_update, None)
        mock_upd.assert_not_called()

    async def test_mute_reminders_sets_opt_out(self):
        from handlers import lifecycle as lc
        update = _make_update(user_id=123)
        ctx = MagicMock()
        ctx.bot.send_message = AsyncMock()
        stored = {"free_used": 1, "balance": 0}
        with patch("handlers.lifecycle.get_user", return_value=stored), \
             patch("handlers.lifecycle.save_user") as mock_save:
            await lc.handle_mute_reminders(update, ctx)
        self.assertIs(stored["reminders_opt_out"], True)
        mock_save.assert_called_once_with("123", stored)
        update.callback_query.answer.assert_awaited_once()
        update.callback_query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)
        ctx.bot.send_message.assert_awaited_once()
        self.assertIn("/reminders_on", ctx.bot.send_message.call_args.kwargs["text"])

    async def test_mute_reminders_save_error_alerts(self):
        from handlers import lifecycle as lc
        update = _make_update(user_id=123)
        ctx = MagicMock()
        ctx.bot.send_message = AsyncMock()
        with patch("handlers.lifecycle.get_user", return_value={}), \
             patch("handlers.lifecycle.save_user", side_effect=Exception("db down")):
            await lc.handle_mute_reminders(update, ctx)
        update.callback_query.answer.assert_awaited_once()
        self.assertTrue(update.callback_query.answer.call_args.kwargs.get("show_alert"))
        ctx.bot.send_message.assert_not_awaited()

    async def test_reminders_on_command_reenables(self):
        from handlers import lifecycle as lc
        update = _make_update(user_id=123)
        stored = {"reminders_opt_out": True}
        with patch("handlers.lifecycle.get_user", return_value=stored), \
             patch("handlers.lifecycle.save_user") as mock_save:
            await lc.reminders_on_command(update, MagicMock())
        self.assertIs(stored["reminders_opt_out"], False)
        mock_save.assert_called_once_with("123", stored)
        update.message.reply_text.assert_awaited_once()


# ── /start: last_activity новому пользователю ───────────────────────

class TestStartSetsLastActivity(unittest.IsolatedAsyncioTestCase):
    async def test_new_user_gets_last_activity(self):
        import bot as bot_module
        saved = {}

        def fake_save(data):
            saved.clear()
            saved.update(data)

        update = _make_update(user_id=456)
        ctx = MagicMock()
        ctx.args = []
        with patch("bot.load_data", return_value={}), \
             patch("bot.save_data", side_effect=fake_save), \
             patch("bot.get_lang", return_value="ru"):
            await bot_module.start(update, ctx)
        self.assertIn("456", saved)
        self.assertGreater(saved["456"]["last_activity"], 0)


# ── Админ-статистика ────────────────────────────────────────────────

class TestAdminLifecycleStats(unittest.IsolatedAsyncioTestCase):
    def _data(self):
        now = time.time()
        return {
            "1": {"last_activity": now - 3600, "total_checks": 0, "free_used": 0, "balance": 0},
            "2": {"last_activity": now - 3600, "total_checks": 3, "free_used": 3, "balance": 0},
            "3": {"last_activity": now - 15 * 86400, "total_checks": 1, "free_used": 1, "balance": 0},
        }

    async def test_stats_shows_stage_breakdown_and_users_hint(self):
        from handlers import admin
        update = _make_update(user_id=42)
        with patch.dict(os.environ, {"ADMIN_ID": "42"}), \
             patch("storage.load_data", return_value=self._data()):
            await admin.stats_command(update, MagicMock())
        text = update.message.reply_text.call_args.args[0]
        self.assertIn("Этапы", text)
        self.assertIn("исчерпал бесплатное", text)
        self.assertIn("спящий", text)
        self.assertIn("/users", text)
        self.assertEqual(update.message.reply_text.call_args.kwargs.get("parse_mode"), "HTML")

    async def test_users_command_shows_stage_and_last_activity(self):
        from handlers import admin
        update = _make_update(user_id=42)
        with patch.dict(os.environ, {"ADMIN_ID": "42"}), \
             patch("storage.load_data", return_value=self._data()):
            await admin.users_command(update, MagicMock())
        text = update.message.reply_text.call_args.args[0]
        self.assertIn("<pre>", text)
        self.assertIn("новый", text)
        self.assertIn("исчерпал бесплатное", text)
        self.assertIn("спящий", text)
        self.assertIn("активность (UTC)", text)
        self.assertEqual(update.message.reply_text.call_args.kwargs.get("parse_mode"), "HTML")

    async def test_users_command_ignored_for_non_admin(self):
        from handlers import admin
        update = _make_update(user_id=99)
        with patch.dict(os.environ, {"ADMIN_ID": "42"}), \
             patch("storage.load_data", return_value=self._data()):
            await admin.users_command(update, MagicMock())
        update.message.reply_text.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
