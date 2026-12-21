"""
Тесты учёта источников переходов (source_tracking.py + /sources + process_listing).
"""
import os
import sys
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, AsyncMock, patch

os.environ.setdefault("TELEGRAM_TOKEN", "123456789:test-token-for-unit-tests")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key-for-unit-tests")
os.environ.setdefault("MOBILE_API_KEY", "test_mobile_secret")
# Never hit the real Supabase from unit tests: config.load_dotenv() does not
# override already-set env vars, so empty strings keep storage in JSON mode.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_KEY"] = ""

sys.path.insert(0, os.path.dirname(__file__))

import source_tracking
import metrics as _metrics_module
_metrics_module.METRICS_FILE = os.path.join(tempfile.gettempdir(), "test_suite_metrics_events.jsonl")


def _make_update(user_id=123, chat_type="private"):
    update = MagicMock()
    update.message.text = "test"
    update.message.reply_text = AsyncMock()
    update.message.reply_photo = AsyncMock()
    update.message.reply_document = AsyncMock()
    update.effective_user.id = user_id
    update.effective_user.full_name = "Test User"
    update.effective_chat.type = chat_type
    update.effective_chat.id = user_id
    update.effective_chat.send_message = AsyncMock()
    update.callback_query = MagicMock()
    update.callback_query.data = ""
    update.callback_query.answer = AsyncMock()
    update.callback_query.from_user = MagicMock()
    update.callback_query.from_user.id = user_id
    update.callback_query.message = MagicMock()
    update.callback_query.message.reply_text = AsyncMock()
    update.language_code = "ru"
    return update


def _make_context():
    ctx = MagicMock()
    ctx.bot.username = "TestBot"
    ctx.bot.id = 999
    ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
    ctx.bot.send_message = AsyncMock()
    ctx.args = []
    return ctx


class TestNormalizeSource(unittest.TestCase):
    def test_empty_and_none_are_direct(self):
        self.assertEqual(source_tracking.normalize_source(None), "direct")
        self.assertEqual(source_tracking.normalize_source(""), "direct")
        self.assertEqual(source_tracking.normalize_source("   "), "direct")

    def test_known_labels_preserved(self):
        for label in [
            "instagram", "facebook_reel", "fb_profile",
            "fb_tallinn_expats", "catalog", "reddit_berlin",
            "roundup_munich", "test_source",
        ]:
            self.assertEqual(source_tracking.normalize_source(label), label)

    def test_uppercase_is_lowercased(self):
        self.assertEqual(source_tracking.normalize_source("Instagram"), "instagram")

    def test_findmini_prefix(self):
        self.assertEqual(source_tracking.normalize_source("_tgr_abc123"), "findmini")
        self.assertEqual(source_tracking.normalize_source("_TGR_ABC"), "findmini")
        self.assertEqual(source_tracking.normalize_source("_tgr_"), "findmini")

    def test_referral_prefix(self):
        self.assertEqual(source_tracking.normalize_source("ref_abc12345"), "referral")

    def test_share_prefixes(self):
        self.assertEqual(source_tracking.normalize_source("an_abc123"), "share")
        self.assertEqual(source_tracking.normalize_source("analyze_https%3A%2F%2Fx"), "share")

    def test_internal_payloads_are_direct(self):
        self.assertEqual(source_tracking.normalize_source("help"), "direct")
        self.assertEqual(source_tracking.normalize_source("unsubscribe_email"), "direct")

    def test_invalid_values_become_other(self):
        self.assertEqual(source_tracking.normalize_source("bad source!"), "other")
        self.assertEqual(source_tracking.normalize_source("кириллица"), "other")
        self.assertEqual(source_tracking.normalize_source("a.b"), "other")
        self.assertEqual(source_tracking.normalize_source("a/b"), "other")
        self.assertEqual(source_tracking.normalize_source("a" * 65), "other")

    def test_max_length_accepted(self):
        label = "a" * 64
        self.assertEqual(source_tracking.normalize_source(label), label)


class TestParseCreatedAt(unittest.TestCase):
    def test_none_and_empty(self):
        self.assertIsNone(source_tracking._parse_created_at(None))
        self.assertIsNone(source_tracking._parse_created_at(""))
        self.assertIsNone(source_tracking._parse_created_at("not-a-date"))

    def test_numeric(self):
        self.assertEqual(source_tracking._parse_created_at(1234.5), 1234.5)

    def test_iso_with_tz_and_z(self):
        self.assertAlmostEqual(
            source_tracking._parse_created_at("2026-01-01T00:00:00+00:00"),
            datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp(),
        )
        self.assertAlmostEqual(
            source_tracking._parse_created_at("2026-01-01T00:00:00Z"),
            datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp(),
        )

    def test_naive_treated_as_utc(self):
        self.assertAlmostEqual(
            source_tracking._parse_created_at("2026-01-01T00:00:00"),
            datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp(),
        )


class TestGetSourceStats(unittest.TestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(days=1)).isoformat()
        recent_naive = (now - timedelta(days=2)).replace(tzinfo=None).isoformat()
        old_10 = (now - timedelta(days=10)).isoformat()
        old_40 = (now - timedelta(days=40)).isoformat()
        self.users = {
            # instagram: 3 launches, 2 checked (1 via total_checks, 3 via UserChecks)
            "1": {"source": "instagram", "created_at": recent, "total_checks": 2},
            "2": {"source": "instagram", "created_at": recent, "total_checks": 0},
            "3": {"source": "instagram", "created_at": recent_naive, "total_checks": 0},
            # legacy without source -> direct, 1 checked
            "4": {"source": "", "created_at": recent, "total_checks": 1},
            # tiktok: old user (10 days) + recent user checked only via UserChecks
            "5": {"source": "tiktok", "created_at": old_10, "total_checks": 1},
            "6": {"source": "tiktok", "created_at": old_40, "total_checks": 1},
            "7": {"source": "tiktok", "created_at": recent, "total_checks": 0},
        }
        self.check_ids = {"3", "7"}

    def _stats(self, days):
        with patch("storage.load_data", return_value=self.users), \
             patch.object(source_tracking, "_load_check_user_ids", return_value=self.check_ids):
            return source_tracking.get_source_stats(days)

    def test_7_days(self):
        rows = self._stats(7)
        by_src = {r["source"]: r for r in rows}
        self.assertEqual(set(by_src), {"instagram", "direct", "tiktok"})
        self.assertEqual(by_src["instagram"]["launches"], 3)
        self.assertEqual(by_src["instagram"]["checked"], 2)
        self.assertEqual(by_src["instagram"]["conversion"], 66.7)
        self.assertEqual(by_src["direct"]["launches"], 1)
        self.assertEqual(by_src["direct"]["checked"], 1)
        self.assertEqual(by_src["direct"]["conversion"], 100.0)
        self.assertEqual(by_src["tiktok"]["launches"], 1)
        self.assertEqual(by_src["tiktok"]["checked"], 1)
        # sorted by launches desc
        self.assertEqual([r["source"] for r in rows], ["instagram", "direct", "tiktok"])

    def test_30_days(self):
        rows = self._stats(30)
        by_src = {r["source"]: r for r in rows}
        self.assertEqual(by_src["instagram"]["launches"], 3)
        self.assertEqual(by_src["tiktok"]["launches"], 2)
        self.assertEqual(by_src["tiktok"]["checked"], 2)
        self.assertEqual(by_src["tiktok"]["conversion"], 100.0)
        self.assertEqual(by_src["direct"]["launches"], 1)
        self.assertEqual([r["source"] for r in rows], ["instagram", "tiktok", "direct"])

    def test_empty_data(self):
        with patch("storage.load_data", return_value={}), \
             patch.object(source_tracking, "_load_check_user_ids", return_value=set()):
            self.assertEqual(source_tracking.get_source_stats(7), [])

    def test_total_checks_counts_even_without_userchecks_row(self):
        users = {
            "10": {
                "source": "catalog",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "total_checks": 1,
            }
        }
        with patch("storage.load_data", return_value=users), \
             patch.object(source_tracking, "_load_check_user_ids", return_value=set()):
            rows = source_tracking.get_source_stats(7)
        self.assertEqual(rows[0]["source"], "catalog")
        self.assertEqual(rows[0]["checked"], 1)


class TestRecordUserCheck(unittest.TestCase):
    def test_json_mode_appends_jsonl(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "user_checks.jsonl")
            with patch.object(source_tracking, "CHECKS_FALLBACK_FILE", path), \
                 patch("storage._get_mode", return_value="json"):
                source_tracking.record_user_check("123", "instagram")
                source_tracking.record_user_check("456")
            with open(path, "r", encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["user_id"], "123")
            self.assertEqual(rows[0]["source"], "instagram")
            self.assertIn("ts", rows[0])
            self.assertEqual(rows[1]["user_id"], "456")
            self.assertEqual(rows[1]["source"], "")

    def test_supabase_mode_inserts_row(self):
        sb = MagicMock()
        with patch("storage._get_mode", return_value="supabase"), \
             patch("storage._get_supabase", return_value=sb):
            source_tracking.record_user_check("789", "catalog")
        sb.table.assert_called_once_with("UserChecks")
        inserted = sb.table.return_value.insert.call_args[0][0]
        self.assertEqual(inserted["user_id"], "789")
        self.assertEqual(inserted["source"], "catalog")
        self.assertIn("created_at", inserted)
        sb.table.return_value.insert.return_value.execute.assert_called_once()

    def test_supabase_failure_falls_back_to_jsonl_and_alerts(self):
        sb = MagicMock()
        sb.table.return_value.insert.return_value.execute.side_effect = Exception(
            "PGRST205 Could not find the table 'public.UserChecks'"
        )
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "user_checks.jsonl")
            with patch.object(source_tracking, "CHECKS_FALLBACK_FILE", path), \
                 patch.object(source_tracking, "_checks_table_warned", False), \
                 patch("storage._get_mode", return_value="supabase"), \
                 patch("storage._get_supabase", return_value=sb), \
                 patch("alerting.alert_admin") as mock_alert:
                source_tracking.record_user_check("111", "instagram")
                mock_alert.assert_called_once()
            with open(path, "r", encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
            self.assertEqual(rows[0]["user_id"], "111")

    def test_empty_user_id_ignored(self):
        sb = MagicMock()
        with patch("storage._get_mode", return_value="supabase"), \
             patch("storage._get_supabase", return_value=sb):
            source_tracking.record_user_check("")
        sb.table.assert_not_called()


class TestProcessListingRecordsCheck(unittest.IsolatedAsyncioTestCase):
    async def test_non_admin_check_recorded_with_user_id_and_source(self):
        from handlers import listing_analyzer as la

        user = {
            "free_used": 0, "balance": 0, "total_checks": 0,
            "source": "instagram", "ref_code": "ref_x",
        }
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Analysis result"))]

        update = _make_update(user_id=123)
        ctx = _make_context()

        with patch.dict(os.environ, {"ADMIN_ID": "-1"}), \
             patch("services.keyboards.get_lang", return_value="ru"), \
             patch.object(la, "client") as mock_client, \
             patch.object(la, "get_user", return_value=user), \
             patch.object(la, "save_user") as mock_save, \
             patch.object(la, "record_user_check") as mock_record, \
             patch.object(la, "track_last_url"), \
             patch.object(la, "record_price"), \
             patch.object(la, "record_listing"), \
             patch.object(la, "detect_city", return_value=None), \
             patch.object(la, "extract_price", return_value=None), \
             patch.object(la, "extract_score", return_value=7), \
             patch.object(la, "log_referral_event"):
            mock_client.chat.completions.create.return_value = mock_response
            await la.process_listing(update, ctx, "Wohnung Berlin 1200 EUR", "123", "ru")

        mock_save.assert_called_once()
        saved_user = mock_save.call_args[0][1]
        self.assertEqual(saved_user["total_checks"], 1)
        mock_record.assert_called_once_with("123", "instagram")

    async def test_admin_check_not_recorded(self):
        from handlers import listing_analyzer as la

        user = {"balance": -1, "free_used": 10, "ref_code": "ref_admin", "source": "direct"}
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Analysis result"))]

        update = _make_update(user_id=999)
        ctx = _make_context()

        with patch.dict(os.environ, {"ADMIN_ID": "999"}), \
             patch("services.keyboards.get_lang", return_value="ru"), \
             patch.object(la, "client") as mock_client, \
             patch.object(la, "get_user", return_value=user), \
             patch.object(la, "save_user") as mock_save, \
             patch.object(la, "record_user_check") as mock_record, \
             patch.object(la, "track_last_url"), \
             patch.object(la, "record_price"), \
             patch.object(la, "record_listing"), \
             patch.object(la, "detect_city", return_value=None), \
             patch.object(la, "extract_price", return_value=None), \
             patch.object(la, "extract_score", return_value=7):
            mock_client.chat.completions.create.return_value = mock_response
            await la.process_listing(update, ctx, "Wohnung Berlin 1200 EUR", "999", "ru")

        mock_save.assert_not_called()
        mock_record.assert_not_called()


class TestStorageSourceRoundTrip(unittest.TestCase):
    def test_source_survives_round_trip(self):
        from storage import _user_to_row, _row_to_user
        row = _user_to_row("1", {"source": "instagram"})
        self.assertEqual(row["source"], "instagram")
        self.assertEqual(_row_to_user(row)["source"], "instagram")

    def test_missing_source_defaults_to_empty(self):
        from storage import _row_to_user
        self.assertEqual(_row_to_user({})["source"], "")


class TestSourcesCommand(unittest.IsolatedAsyncioTestCase):
    async def test_outputs_two_tables(self):
        from handlers import admin

        update = _make_update(user_id=999)
        ctx = _make_context()
        rows7 = [{"source": "instagram", "launches": 10, "checked": 4, "conversion": 40.0}]
        rows30 = [{"source": "instagram", "launches": 20, "checked": 10, "conversion": 50.0}]

        with patch.dict(os.environ, {"ADMIN_ID": "999"}), \
             patch("source_tracking.get_source_stats", side_effect=[rows7, rows30]):
            await admin.sources_command(update, ctx)

        update.message.reply_text.assert_called_once()
        text = update.message.reply_text.call_args[0][0]
        self.assertIn("За 7 дней", text)
        self.assertIn("За 30 дней", text)
        self.assertIn("instagram", text)
        self.assertIn("40.0%", text)
        self.assertIn("50.0%", text)
        self.assertIn("ИТОГО", text)
        self.assertEqual(update.message.reply_text.call_args[1].get("parse_mode"), "HTML")

    async def test_non_admin_ignored(self):
        from handlers import admin

        update = _make_update(user_id=123)
        ctx = _make_context()
        with patch.dict(os.environ, {"ADMIN_ID": "999"}), \
             patch("source_tracking.get_source_stats") as mock_stats:
            await admin.sources_command(update, ctx)
        mock_stats.assert_not_called()
        update.message.reply_text.assert_not_called()

    def test_empty_table_message(self):
        from handlers.admin import _format_source_table
        self.assertIn("нет данных", _format_source_table([]))

    def test_table_limits_rows_and_keeps_totals(self):
        from handlers.admin import _format_source_table, _SOURCE_TABLE_MAX_ROWS
        rows = [
            {"source": f"src_{i}", "launches": 1, "checked": 1, "conversion": 100.0}
            for i in range(_SOURCE_TABLE_MAX_ROWS + 5)
        ]
        table = _format_source_table(rows)
        self.assertIn("ещё 5 источников", table)
        self.assertIn("ИТОГО", table)
        # totals include all rows, even the hidden ones
        self.assertIn(f"{_SOURCE_TABLE_MAX_ROWS + 5:>7}", table)


if __name__ == "__main__":
    unittest.main(verbosity=2)
