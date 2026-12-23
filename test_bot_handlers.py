import os
import sys

# Must be set before any project module is imported: config.py now raises
# SystemExit if TELEGRAM_TOKEN is missing (a recent fix requiring it at
# startup, previously only a warning). Without this, running the test
# suite depends on the external shell already having these set, which is
# fragile -- confirmed this broke a full test run when the env wasn't
# pre-set.
os.environ.setdefault("TELEGRAM_TOKEN", "123456789:test-token-for-unit-tests")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key-for-unit-tests")
# config.MOBILE_API_KEY is read once at import time too, same as the two
# above -- setting it only in TestMobileApiEndpoints.setUp() was too late,
# since config.py (and web.py's `from config import MOBILE_API_KEY`) had
# already imported and cached the empty default by then.
os.environ.setdefault("MOBILE_API_KEY", "test_mobile_secret")
# Never hit the real Supabase from unit tests: config.load_dotenv() does not
# override already-set env vars, so empty strings keep storage in JSON mode.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_KEY"] = ""

import time
import json
import asyncio
import tempfile
import unittest
from unittest.mock import MagicMock, AsyncMock, patch, PropertyMock, ANY

sys.path.insert(0, os.path.dirname(__file__))

from utils import can_use, use_check, get_user_data, calc_remaining, validate_pdf_data, is_pdf_state_expired

# Redirect metrics logging to a temp file for the whole test run. Several
# tests exercise real bot code paths (start(), process_listing(),
# successful_payment()) that now call metrics.log_event() internally --
# without this redirect, every test run would append to the project's
# actual metrics_events.jsonl as an unintended side effect.
import metrics as _metrics_module
_metrics_module.METRICS_FILE = "/tmp/test_suite_metrics_events.jsonl"

# Same redirect for source_tracking's JSONL fallback so process_listing tests
# never append to the project's real user_checks.jsonl.
import source_tracking as _source_tracking_module
_source_tracking_module.CHECKS_FALLBACK_FILE = os.path.join(
    tempfile.gettempdir(), "test_suite_user_checks.jsonl"
)


# ── Helpers ───────────────────────────────────────────────────────

def make_user(**overrides):
    base = {"free_used": 0, "balance": 0}
    base.update(overrides)
    return base


def make_update(text="test", user_id=123, chat_type="private", lang="ru"):
    update = MagicMock()
    update.message.text = text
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
    update.language_code = lang
    return update


def make_context(bot_username="TestBot"):
    ctx = MagicMock()
    ctx.bot.username = bot_username
    ctx.bot.id = 999
    ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
    ctx.bot.send_message = AsyncMock()
    ctx.bot.send_document = AsyncMock()
    ctx.args = []
    return ctx


# ── can_use / use_check ───────────────────────────────────────────

class TestCanUse(unittest.TestCase):
    def test_free_user_has_checks(self):
        user = make_user(free_used=0, balance=0)
        self.assertTrue(can_use(user))

    def test_free_user_exhausted(self):
        user = make_user(free_used=3, balance=0)
        self.assertFalse(can_use(user))

    def test_paid_balance_positive(self):
        user = make_user(balance=5, free_used=3)
        self.assertTrue(can_use(user))

    def test_unlimited_active(self):
        user = make_user(balance=-1, last_paid_at=time.time())
        self.assertTrue(can_use(user))

    def test_unlimited_expired(self):
        user = make_user(balance=-1, last_paid_at=time.time() - 40 * 86400)
        self.assertFalse(can_use(user))


class TestUseCheck(unittest.TestCase):
    def test_decrements_balance(self):
        user = make_user(balance=5)
        use_check(user)
        self.assertEqual(user["balance"], 4)

    def test_increments_free_used(self):
        user = make_user(balance=0, free_used=0)
        use_check(user)
        self.assertEqual(user["free_used"], 1)

    def test_unlimited_no_change(self):
        user = make_user(balance=-1)
        use_check(user)
        self.assertEqual(user["balance"], -1)

    def test_empty_user_dict_does_not_crash(self):
        """
        Regression: use_check used to read user["balance"]/user["free_used"]
        directly (no .get), which raised KeyError for a brand-new user with
        no DB record yet -- e.g. someone messaging the bot directly without
        ever pressing /start, or get_user() returning {} because Supabase
        has no row for them yet. process_listing surfaced this as
        "Ошибка: 'balance'" in the chat.
        """
        user = {}
        use_check(user)
        self.assertEqual(user["free_used"], 1)
        self.assertEqual(user["total_checks"], 1)


class TestCalcRemaining(unittest.TestCase):
    def test_unlimited(self):
        user = make_user(balance=-1)
        self.assertEqual(calc_remaining(user), "∞")

    def test_paid(self):
        user = make_user(balance=5, free_used=3)
        self.assertEqual(calc_remaining(user), "5")

    def test_free(self):
        user = make_user(balance=0, free_used=1)
        self.assertEqual(calc_remaining(user), "2")


# ── PDF validation ────────────────────────────────────────────────

class TestValidatePdfData(unittest.TestCase):
    def test_valid_data(self):
        data = {
            "name": "Max Mustermann",
            "dob": "01.01.1990",
            "phone": "+49123456789",
            "email": "max@example.com",
            "address": "Berliner Str. 1",
            "employer": "Tech GmbH",
            "income": "3500",
            "occupants": "1",
        }
        ok, err = validate_pdf_data(data)
        self.assertTrue(ok)
        self.assertEqual(err, "")

    def test_missing_fields(self):
        data = {"name": "Max"}
        ok, err = validate_pdf_data(data)
        self.assertFalse(ok)
        self.assertIn("Отсутствуют", err)

    def test_short_name(self):
        data = {
            "name": "Al",
            "dob": "01.01.1990",
            "phone": "+49123456789",
            "email": "max@example.com",
            "address": "Berliner Str. 1",
            "employer": "Tech GmbH",
            "income": "3500",
            "occupants": "1",
        }
        ok, err = validate_pdf_data(data)
        self.assertFalse(ok)
        self.assertIn("Имя", err)

    def test_invalid_email(self):
        data = {
            "name": "Max Mustermann",
            "dob": "01.01.1990",
            "phone": "+49123456789",
            "email": "invalid",
            "address": "Berliner Str. 1",
            "employer": "Tech GmbH",
            "income": "3500",
            "occupants": "1",
        }
        ok, err = validate_pdf_data(data)
        self.assertFalse(ok)
        self.assertIn("email", err)


class TestPdfStateExpired(unittest.TestCase):
    def test_not_expired(self):
        user = make_user(pdf_state="awaiting_data", pdf_started_at=time.time())
        self.assertFalse(is_pdf_state_expired(user))

    def test_expired(self):
        user = make_user(pdf_state="awaiting_data", pdf_started_at=time.time() - 3600)
        self.assertTrue(is_pdf_state_expired(user))

    def test_no_started_at(self):
        user = make_user(pdf_state="awaiting_data")
        self.assertTrue(is_pdf_state_expired(user))

    def test_different_state(self):
        user = make_user(pdf_state="other")
        self.assertFalse(is_pdf_state_expired(user))


# ── handle_message ────────────────────────────────────────────────

class TestHandleMessage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module
        self.bot_module._flood_tracker.clear()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_button_start_routes(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="старт")
        ctx = make_context()
        with patch("bot.start", new_callable=AsyncMock) as mock_start:
            await self.bot_module.handle_message(update, ctx)
            mock_start.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_button_help_routes(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="помощь")
        ctx = make_context()
        with patch("bot.help_command", new_callable=AsyncMock) as mock_help:
            await self.bot_module.handle_message(update, ctx)
            mock_help.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_flood_control(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="hello")
        ctx = make_context()
        uid = str(update.effective_user.id)
        now = time.time()
        self.bot_module._flood_tracker[uid] = (11, now)
        await self.bot_module.handle_message(update, ctx)
        update.message.reply_text.assert_called_once()
        call_text = update.message.reply_text.call_args[0][0]
        self.assertIn("Слишком много", call_text)

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.get_user", return_value={"free_used": 3, "balance": 0, "lang": "ru"})
    @patch("bot.update_last_activity")
    async def test_limit_reached(self, mock_activity, mock_get_user, mock_load, mock_save):
        user = make_user(free_used=3, balance=0)
        mock_load.return_value = {"123": user}
        update = make_update(text="some listing text here")
        ctx = make_context()
        uid = str(update.effective_user.id)
        self.bot_module._flood_tracker[uid] = (0, time.time())
        with patch("bot.get_lang", return_value="ru"):
            await self.bot_module.handle_message(update, ctx)
        self.assertTrue(update.message.reply_text.called)
        call_text = update.message.reply_text.call_args[0][0]
        self.assertTrue(
            "лимит" in call_text.lower() or "закончились" in call_text.lower() or "limit" in call_text.lower(),
            f"Expected limit message, got: {call_text[:100]}"
        )


# ── process_listing ───────────────────────────────────────────────

class TestProcessListing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    @unittest.skip("Mocking load_data inside _payment_lock requires integration test")
    async def test_successful_analysis(self):
        user = {"free_used": 0, "balance": 5}
        data = {"123": user}
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Analysis result"))]

        update = make_update(text="Wohnung 3 Zimmer Berlin 1200€")
        ctx = make_context()
        with patch.object(self.bot_module, "load_data", return_value=data):
            with patch.object(self.bot_module, "save_data"):
                with patch.object(self.bot_module, "client") as mc:
                    mc.chat.completions.create.return_value = mock_response
                    with patch.object(self.bot_module, "extract_score", return_value=7):
                        await self.bot_module.process_listing(update, ctx, "Wohnung 3 Zimmer Berlin 1200€", "123", "ru")

        self.assertEqual(data["123"]["balance"], 4)
        update.message.reply_text.assert_called()

    @patch("handlers.listing_analyzer.save_data")
    @patch("handlers.listing_analyzer.load_data")
    @patch("handlers.listing_analyzer.client")
    async def test_admin_bypass(self, mock_client, mock_load, mock_save):
        """
        Regression: this test previously used the default chat_type="private",
        so `if not is_admin and update.effective_chat.type in ["group",
        "supergroup"]:` was never true, get_chat_member was never actually
        consulted, and the test silently exercised the non-admin path the
        whole time despite its name and the mocked "administrator" status.
        Using chat_type="group" here makes it genuinely test the group-
        moderator admin bypass.
        """
        user = make_user(free_used=3, balance=0)
        mock_load.return_value = {"123": user}
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Analysis"))]
        mock_client.chat.completions.create.return_value = mock_response

        update = make_update(text="Wohnung Berlin", chat_type="group")
        ctx = make_context()
        ctx.bot.get_chat_member.return_value = MagicMock(status="administrator")

        with patch("bot.extract_score", return_value=5):
            await self.bot_module.process_listing(update, ctx, "Wohnung Berlin", "123", "ru")

        self.assertEqual(user["free_used"], 3)
        update.message.reply_text.assert_called()
        # reply_text is ALSO called from the except-block on failure (with
        # get_msg(lang, "error").format(...)) -- assert_called() alone
        # would stay green even if process_listing crashed internally, as
        # it did for the ADMIN_ID path below. Check the actual text.
        sent_text = update.message.reply_text.call_args_list[-1][0][0]
        self.assertNotIn("Ошибка:", sent_text)

    @patch("handlers.listing_analyzer.save_data")
    @patch("handlers.listing_analyzer.load_data")
    @patch("handlers.listing_analyzer.get_user")
    @patch("handlers.listing_analyzer.client")
    async def test_admin_id_own_analysis_does_not_crash(self, mock_client, mock_get_user, mock_load, mock_save):
        """
        Регрессия: process_listing присваивал переменную `user` ТОЛЬКО в
        ветке else (не-админ), но использовал её дальше по коду (в т.ч.
        remaining = calc_remaining(user), user.get("ref_code") и т.д.)
        независимо от того, админ это или нет. Когда сообщение прислал сам
        ADMIN_ID (не просто модератор группы, как в test_admin_bypass выше,
        а владелец бота лично), process_listing падал с:
        UnboundLocalError: cannot access local variable 'user' where it is
        not associated with a value -- и пользователь видел это в чате как
        "Ошибка: cannot access local variable 'user'...".
        """
        os.environ["ADMIN_ID"] = "999"
        mock_load.return_value = {}
        mock_get_user.return_value = {"balance": -1, "free_used": 10, "ref_code": "ref_admin"}
        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Analysis for the admin"))]
        mock_client.chat.completions.create.return_value = mock_response

        update = make_update(user_id=999, text="Wohnung Berlin")
        ctx = make_context()

        with patch("handlers.listing_analyzer.extract_score", return_value=5):
            await self.bot_module.process_listing(update, ctx, "Wohnung Berlin", "999", "ru")

        sent_text = update.message.reply_text.call_args_list[-1][0][0]
        self.assertNotIn("Ошибка:", sent_text)
        self.assertIn("Analysis for the admin", sent_text)


# ── handle_photo ────────────────────────────────────────────────

class TestHandlePhoto(unittest.IsolatedAsyncioTestCase):
    """
    Regression: handle_photo called process_listing(..., source_url=source_url),
    but `source_url` was NEVER assigned anywhere in handle_photo (it only
    makes sense for the URL-fetch path in handle_message, which handle_photo
    doesn't have -- this is an OCR path). This was a guaranteed NameError on
    every single photo sent to the bot: "name 'source_url' is not defined".
    No test previously covered handle_photo's success path end-to-end, so
    this went unnoticed.
    """

    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    async def test_photo_analysis_does_not_raise_nameerror(self):
        update = make_update(user_id=456)
        update.message.photo = [MagicMock(file_id="abc123")]
        ctx = make_context()
        ctx.bot.get_file = AsyncMock(return_value=MagicMock())
        ctx.bot.get_file.return_value.download_as_bytearray = AsyncMock(return_value=bytearray(b"fake"))

        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="Photo analysis result"))]

        with patch("bot.get_user", return_value={"balance": 5}):
            with patch("bot.check_rate_limit", return_value=(True, 0)):
                with patch("bot.ocr_from_photo", return_value="Wohnung Berlin 3 Zimmer 1200 EUR"):
                    with patch("bot.get_user_city", return_value=None):
                        with patch("handlers.listing_analyzer.get_user", return_value={"balance": 5}):
                            with patch("handlers.listing_analyzer.client") as mock_client:
                                mock_client.chat.completions.create.return_value = mock_response
                                with patch("handlers.listing_analyzer.extract_score", return_value=5):
                                    await self.bot_module.handle_photo(update, ctx)

        sent_text = update.message.reply_text.call_args_list[-1][0][0]
        self.assertNotIn("source_url", sent_text)
        self.assertNotIn("Ошибка:", sent_text)
        self.assertIn("Photo analysis result", sent_text)


# ── successful_payment ────────────────────────────────────────────

class TestSuccessfulPayment(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    @patch("handlers.payments.add_balance_atomic", return_value=3)
    @patch("handlers.payments.save_user")
    @patch("handlers.payments.get_user")
    async def test_pay_3(self, mock_get, mock_save, mock_add):
        user = make_user()
        mock_get.return_value = user
        update = make_update()
        update.message.successful_payment = MagicMock(invoice_payload="pay_stars_3")
        ctx = make_context()
        from handlers.payments import successful_payment
        await successful_payment(update, ctx)
        mock_add.assert_called_once_with("123", 3)
        saved_user = mock_save.call_args[0][1]
        self.assertEqual(saved_user["balance"], 3)
        self.assertIn("last_paid_at", saved_user)

    @patch("handlers.payments.add_balance_atomic", return_value=10)
    @patch("handlers.payments.save_user")
    @patch("handlers.payments.get_user")
    async def test_pay_9(self, mock_get, mock_save, mock_add):
        user = make_user()
        mock_get.return_value = user
        update = make_update()
        update.message.successful_payment = MagicMock(invoice_payload="pay_stars_9")
        ctx = make_context()
        from handlers.payments import successful_payment
        await successful_payment(update, ctx)
        mock_add.assert_called_once_with("123", 10)
        saved_user = mock_save.call_args[0][1]
        self.assertEqual(saved_user["balance"], 10)

    @patch("handlers.payments.add_balance_atomic", return_value=-1)
    @patch("handlers.payments.save_user")
    @patch("handlers.payments.get_user")
    async def test_pay_19_unlimited(self, mock_get, mock_save, mock_add):
        user = make_user()
        mock_get.return_value = user
        update = make_update()
        update.message.successful_payment = MagicMock(invoice_payload="pay_stars_19")
        ctx = make_context()
        from handlers.payments import successful_payment
        await successful_payment(update, ctx)
        mock_add.assert_called_once_with("123", -1)
        saved_user = mock_save.call_args[0][1]
        self.assertEqual(saved_user["balance"], -1)

    @patch("handlers.payments.save_user")
    @patch("handlers.payments.get_user")
    async def test_pay_pdf(self, mock_get, mock_save):
        user = make_user()
        mock_get.return_value = user
        update = make_update()
        update.message.successful_payment = MagicMock(invoice_payload="pay_stars_pdf")
        ctx = make_context()
        from handlers.payments import successful_payment
        await successful_payment(update, ctx)
        self.assertTrue(user["pdf_paid"])
        self.assertEqual(user["pdf_state"], "awaiting_data")
        self.assertIn("pdf_started_at", user)


# ── pay_done_* admin check ────────────────────────────────────────

class TestPayDoneAdminOnly(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    @patch("bot.save_data")
    @patch("bot.load_data")
    async def test_pay_done_3_non_admin_silently_ignored(self, mock_load, mock_save):
        user = make_user()
        mock_load.return_value = {"123": user}
        update = make_update(user_id=999)
        ctx = make_context()
        with patch.dict(os.environ, {"ADMIN_ID": "111"}):
            await self.bot_module.pay_done_3(update, ctx)
        update.message.reply_text.assert_not_called()
        self.assertEqual(user["balance"], 0)

    @patch("handlers.payments.add_balance_atomic", return_value=3)
    @patch("handlers.payments.save_user")
    @patch("handlers.payments.get_user")
    async def test_pay_done_3_admin_works(self, mock_get, mock_save, mock_add):
        user = make_user()
        mock_get.return_value = user
        update = make_update(user_id=111)
        ctx = make_context()
        with patch.dict(os.environ, {"ADMIN_ID": "111"}):
            from handlers.payments import pay_done_3
            await pay_done_3(update, ctx)
        mock_add.assert_called_once_with("111", 3)
        self.assertEqual(user["balance"], 3)

    @patch("handlers.payments.save_user")
    @patch("handlers.payments.get_user")
    async def test_pay_done_vip_non_admin_silently_ignored(self, mock_get, mock_save):
        user = make_user()
        mock_get.return_value = user
        update = make_update(user_id=999)
        ctx = make_context()
        with patch.dict(os.environ, {"ADMIN_ID": "111"}):
            await self.bot_module.pay_done_vip(update, ctx)
        update.message.reply_text.assert_not_called()
        self.assertNotIn("vip", user)

    @patch("bot.save_data")
    @patch("bot.load_data")
    async def test_pay_done_pdf_non_admin_silently_ignored(self, mock_load, mock_save):
        user = make_user()
        mock_load.return_value = {"123": user}
        update = make_update(user_id=999)
        ctx = make_context()
        with patch.dict(os.environ, {"ADMIN_ID": "111"}):
            await self.bot_module.pay_done_pdf(update, ctx)
        update.message.reply_text.assert_not_called()
        self.assertNotIn("pdf_paid", user)


# ── welcome_new_member ────────────────────────────────────────────

class TestWelcomeNewMember(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    async def test_welcome_new_user(self):
        update = MagicMock()
        update.chat_member.new_chat_member = MagicMock(
            user=MagicMock(id=456, full_name="New User"),
            status="member",
        )
        update.chat_member.old_chat_member = MagicMock(status="left")
        update.effective_chat.send_message = AsyncMock()
        ctx = make_context()
        await self.bot_module.welcome_new_member(update, ctx)
        update.effective_chat.send_message.assert_called_once()
        call_text = update.effective_chat.send_message.call_args[0][0]
        self.assertIn("Добро пожаловать", call_text)

    async def test_bot_self_join_no_crash(self):
        update = MagicMock()
        update.chat_member.new_chat_member = MagicMock(
            user=MagicMock(id=999, full_name="Bot"),
            status="member",
        )
        update.chat_member.old_chat_member = MagicMock(status="left")
        update.effective_chat.send_message = AsyncMock()
        ctx = make_context()
        await self.bot_module.welcome_new_member(update, ctx)
        update.effective_chat.send_message.assert_not_called()

    async def test_old_member_no_welcome(self):
        update = MagicMock()
        update.chat_member.new_chat_member = MagicMock(
            user=MagicMock(id=456, full_name="User"),
            status="member",
        )
        update.chat_member.old_chat_member = MagicMock(status="member")
        update.effective_chat.send_message = AsyncMock()
        ctx = make_context()
        await self.bot_module.welcome_new_member(update, ctx)
        update.effective_chat.send_message.assert_not_called()


# ── get_user_data ─────────────────────────────────────────────────

class TestGetUserData(unittest.TestCase):
    def test_existing_user(self):
        data = {"123": {"balance": 5}}
        user = get_user_data(data, "123")
        self.assertEqual(user["balance"], 5)

    def test_new_user(self):
        data = {}
        user = get_user_data(data, "456")
        self.assertEqual(user["free_used"], 0)
        self.assertEqual(user["balance"], 0)
        self.assertIn("456", data)


# ── get_msg ────────────────────────────────────────────────────────

class TestGetMsg(unittest.TestCase):
    def test_all_langs_have_required_keys(self):
        from messages import get_msg, MESSAGES
        required = [
            "start", "help", "analyzing", "fetching_url", "ocr_processing",
            "limit_reached", "error", "send_listing", "share_text",
            "analysis_done", "pay_done_3", "pay_done_9", "pay_done_19",
            "pdf_generating", "pdf_done", "pdf_error", "system_prompt",
            "group_redirect", "city_selected", "city_filter_skip",
        ]
        for lang in MESSAGES:
            for key in required:
                msg = get_msg(lang, key)
                self.assertTrue(msg, f"Missing {key} for lang={lang}")

    def test_unknown_lang_falls_back_to_english(self):
        from messages import get_msg
        result = get_msg("xx", "start")
        en_result = get_msg("en", "start")
        self.assertEqual(result, en_result)

    def test_unknown_key_falls_back_to_english(self):
        from messages import get_msg
        result = get_msg("ru", "nonexistent_key_xyz")
        en_result = get_msg("en", "nonexistent_key_xyz")
        self.assertEqual(result, en_result)


# ── get_lang ───────────────────────────────────────────────────────

class TestGetLang(unittest.TestCase):
    def test_returns_saved_lang(self):
        from utils import get_lang
        update = make_update(user_id=123)
        update.effective_user.language_code = "en"
        with patch("utils.get_user", return_value={"lang": "de"}):
            result = get_lang(update)
        self.assertEqual(result, "de")

    def test_falls_back_to_tg_language(self):
        from utils import get_lang
        update = make_update(user_id=123)
        update.effective_user.language_code = "de"
        with patch("utils.get_user", return_value={}):
            result = get_lang(update)
        self.assertEqual(result, "de")

    def test_falls_back_to_default(self):
        from utils import get_lang
        update = make_update(user_id=123)
        update.effective_user.language_code = "fr"
        with patch("utils.get_user", return_value={}):
            result = get_lang(update)
        self.assertEqual(result, "en")


# ── Keyboard localization ──────────────────────────────────────────

class TestKeyboardLocalization(unittest.TestCase):
    def test_ru_keyboard_labels(self):
        from services.keyboards import get_keyboard
        kb = get_keyboard("ru")
        buttons = [btn.text for row in kb.keyboard for btn in row]
        self.assertIn("Старт", buttons)
        self.assertIn("Помощь", buttons)
        self.assertIn("Баланс", buttons)
        self.assertIn("Мой язык", buttons)

    def test_en_keyboard_labels(self):
        from services.keyboards import get_keyboard
        kb = get_keyboard("en")
        buttons = [btn.text for row in kb.keyboard for btn in row]
        self.assertIn("Start", buttons)
        self.assertIn("Help", buttons)
        self.assertIn("Balance", buttons)
        self.assertIn("My language", buttons)

    def test_de_keyboard_labels(self):
        from services.keyboards import get_keyboard
        kb = get_keyboard("de")
        buttons = [btn.text for row in kb.keyboard for btn in row]
        self.assertIn("Start", buttons)
        self.assertIn("Hilfe", buttons)
        self.assertIn("Guthaben", buttons)
        self.assertIn("Sprache", buttons)

    def test_uk_keyboard_labels(self):
        from services.keyboards import get_keyboard
        kb = get_keyboard("uk")
        buttons = [btn.text for row in kb.keyboard for btn in row]
        self.assertIn("Старт", buttons)
        self.assertIn("Допомога", buttons)
        self.assertIn("Мова", buttons)

    def test_pl_keyboard_labels(self):
        from services.keyboards import get_keyboard
        kb = get_keyboard("pl")
        buttons = [btn.text for row in kb.keyboard for btn in row]
        self.assertIn("Start", buttons)
        self.assertIn("Pomoc", buttons)
        self.assertIn("Język", buttons)

    def test_pdf_vip_always_same(self):
        from services.keyboards import get_keyboard
        for lang in ["ru", "uk", "en", "de", "pl"]:
            kb = get_keyboard(lang)
            buttons = [btn.text for row in kb.keyboard for btn in row]
            self.assertIn("PDF", buttons)
            self.assertIn("VIP", buttons)

    def test_kb_none_for_group(self):
        from services.keyboards import kb
        update = make_update(chat_type="group")
        self.assertIsNone(kb(update))

    def test_kb_none_for_supergroup(self):
        from services.keyboards import kb
        update = make_update(chat_type="supergroup")
        self.assertIsNone(kb(update))

    def test_kb_returns_keyboard_for_private(self):
        from services.keyboards import kb
        update = make_update(chat_type="private")
        result = kb(update)
        self.assertIsNotNone(result)


# ── Language callback ──────────────────────────────────────────────

class TestLanguageCallback(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    async def _run_lang_callback(self, callback_data, user_data=None):
        if user_data is None:
            user_data = {"free_used": 0, "balance": 0}
        update = make_update(user_id=123)
        update.callback_query.data = callback_data
        ctx = make_context()
        saved = {}
        def capture_save(uid, data):
            saved.update({uid: dict(data)})
        with patch("handlers.callbacks_lang.get_user", return_value=dict(user_data)):
            with patch("handlers.callbacks_lang.save_user", side_effect=capture_save):
                from handlers.callbacks_lang import handle_lang_switch
                await handle_lang_switch(update, ctx)
        return saved

    async def test_lang_ru_saves(self):
        saved = await self._run_lang_callback("lang_ru")
        self.assertEqual(saved["123"]["lang"], "ru")

    async def test_lang_en_saves(self):
        saved = await self._run_lang_callback("lang_en", {"lang": "ru", "free_used": 0, "balance": 0})
        self.assertEqual(saved["123"]["lang"], "en")

    async def test_lang_de_saves(self):
        saved = await self._run_lang_callback("lang_de", {"lang": "en", "free_used": 0, "balance": 0})
        self.assertEqual(saved["123"]["lang"], "de")

    async def test_lang_uk_saves(self):
        saved = await self._run_lang_callback("lang_uk")
        self.assertEqual(saved["123"]["lang"], "uk")

    async def test_lang_pl_saves(self):
        saved = await self._run_lang_callback("lang_pl")
        self.assertEqual(saved["123"]["lang"], "pl")

    async def test_lang_callback_shows_alert(self):
        update = make_update(user_id=123)
        update.callback_query.data = "lang_en"
        ctx = make_context()
        with patch("handlers.callbacks_lang.get_user", return_value={"free_used": 0, "balance": 0}):
            with patch("handlers.callbacks_lang.save_user"):
                from handlers.callbacks_lang import handle_lang_switch
                await handle_lang_switch(update, ctx)
        update.callback_query.answer.assert_called_once()
        call_args = update.callback_query.answer.call_args
        self.assertIn("English", call_args[0][0])
        self.assertTrue(call_args[1]["show_alert"])

    async def test_lang_callback_sends_confirmation_message(self):
        """After language switch, bot clears keyboard and sends welcome in new language."""
        update = make_update(user_id=123)
        update.callback_query.data = "lang_ru"
        update.callback_query.edit_message_reply_markup = AsyncMock()
        ctx = make_context()
        with patch("handlers.callbacks_lang.get_user", return_value={"free_used": 0, "balance": 0}):
            with patch("handlers.callbacks_lang.save_user"):
                from handlers.callbacks_lang import handle_lang_switch
                await handle_lang_switch(update, ctx)
        update.callback_query.edit_message_reply_markup.assert_called_once_with(reply_markup=None)
        ctx.bot.send_message.assert_called_once()
        call_kwargs = ctx.bot.send_message.call_args[1]
        self.assertEqual(call_kwargs["chat_id"], 123)

    async def test_lang_callback_answers_before_db_access(self):
        """answer() must fire BEFORE database read/write (10s Telegram timeout)."""
        call_order = []
        update = make_update(user_id=123)
        update.callback_query.data = "lang_de"

        async def record_answer(*a, **k):
            call_order.append("answer")
        update.callback_query.answer = AsyncMock(side_effect=record_answer)

        def record_get_user(uid):
            call_order.append("get_user")
            return {"free_used": 0, "balance": 0}

        def record_save_user(uid, data):
            call_order.append("save_user")

        ctx = make_context()
        with patch("handlers.callbacks_lang.get_user", side_effect=record_get_user):
            with patch("handlers.callbacks_lang.save_user", side_effect=record_save_user):
                from handlers.callbacks_lang import handle_lang_switch
                await handle_lang_switch(update, ctx)

        self.assertEqual(call_order[0], "answer", f"answer() must be first, got order: {call_order}")

    async def test_lang_callback_db_failure_notifies_user(self):
        """If DB save fails, user gets explicit error message."""
        update = make_update(user_id=123)
        update.callback_query.data = "lang_en"
        ctx = make_context()
        with patch("handlers.callbacks_lang.get_user", side_effect=Exception("Supabase unavailable")):
            from handlers.callbacks_lang import handle_lang_switch
            await handle_lang_switch(update, ctx)
        ctx.bot.send_message.assert_called_once()
        call_kwargs = ctx.bot.send_message.call_args[1]
        self.assertEqual(call_kwargs["chat_id"], 123)


# ── Callback handler branches ──────────────────────────────────────

class TestCallbackHandler(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    @patch("bot.load_data")
    async def test_skip_ad_answers_ok(self, mock_load):
        update = make_update(user_id=123)
        update.callback_query.data = "skip_ad"
        update.callback_query.edit_message_reply_markup = AsyncMock()
        ctx = make_context()
        from handlers.callbacks_listing import handle_skip_ad
        await handle_skip_ad(update, ctx)
        update.callback_query.answer.assert_called_once()

    @patch("bot.load_data")
    async def test_copy_answers_copied(self, mock_load):
        update = make_update(user_id=123)
        update.callback_query.data = "copy"
        ctx = make_context()
        from handlers.callbacks_listing import handle_copy
        await handle_copy(update, ctx)
        self.assertTrue(update.callback_query.answer.called)

    @patch("handlers.callbacks_listing.get_user", return_value={"free_used": 0, "balance": 5})
    async def test_new_callback_sends_message(self, mock_get_user):
        update = make_update(user_id=123)
        update.callback_query.data = "new"
        update.callback_query.edit_message_reply_markup = AsyncMock()
        ctx = make_context()
        from handlers.callbacks_listing import handle_new_listing
        await handle_new_listing(update, ctx)
        ctx.bot.send_message.assert_called_once()
        call_kwargs = ctx.bot.send_message.call_args[1]
        self.assertEqual(call_kwargs["chat_id"], 123)

    @patch("handlers.callbacks_features.get_profile", return_value={"full_name": "Test"})
    @patch("handlers.callbacks_features.get_user", return_value={"last_letter": "Some cover letter text"})
    async def test_pdf_letter_does_not_block_event_loop(self, mock_get_user, mock_get_profile):
        """
        Regression: generate_mieterprofil_pdf (synchronous, CPU-bound PDF
        generation) used to be called directly inside the async pdf_letter
        branch, blocking the bot's entire event loop -- and therefore every
        other user's request -- for the duration of PDF generation.
        Confirmed via a concurrent-ticker test: a parallel task fully
        stalled during the blocking call and resumed immediately once
        wrapped in asyncio.to_thread.
        """
        update = make_update(user_id=123)
        update.callback_query.data = "pdf_letter"
        ctx = make_context()

        tick_count = {"n": 0}

        def slow_pdf_gen(data, cover_letter=""):
            time.sleep(0.3)
            return b"fake pdf bytes"

        async def ticker():
            for _ in range(5):
                tick_count["n"] += 1
                await asyncio.sleep(0.05)

        with patch("handlers.callbacks_features.generate_mieterprofil_pdf", side_effect=slow_pdf_gen):
            from handlers.callbacks_features import handle_pdf_letter
            await asyncio.gather(
                handle_pdf_letter(update, ctx),
                ticker(),
            )

        self.assertEqual(tick_count["n"], 5)
        ctx.bot.send_document.assert_called_once()


# ── Last analyzed listing tracking (favorites / letters) ───────────

class TestLastListingTracking(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        import handlers.user_features as huf_module
        self.bot_module = bot_module
        self.huf_module = huf_module
        self.huf_module._last_analyzed_cache.clear()

    async def test_fav_save_uses_real_url_not_listing_text(self):
        from handlers.user_features import track_last_url
        user_id = "123"
        with patch("handlers.user_features.get_user", return_value={"free_used": 0, "balance": 0}):
            with patch("handlers.user_features.save_user"):
                track_last_url(user_id, "https://example.com/listing/42", "Some scraped ad text here")
        update = make_update(user_id=123)
        update.callback_query.data = "fav_save"
        ctx = make_context()
        with patch("handlers.callbacks_features.add_favorite") as mock_add_fav:
            mock_add_fav.return_value = True
            from handlers.callbacks_features import handle_fav_save
            await handle_fav_save(update, ctx)
        mock_add_fav.assert_called_once()
        saved_url = mock_add_fav.call_args[0][1]
        self.assertEqual(saved_url, "https://example.com/listing/42")

    async def test_gen_letter_uses_listing_text_not_url(self):
        from handlers.user_features import track_last_url
        user_id = "123"
        with patch("handlers.user_features.get_user", return_value={"free_used": 0, "balance": 0}):
            with patch("handlers.user_features.save_user"):
                track_last_url(user_id, "https://example.com/listing/42", "Some scraped ad text here")
        update = make_update(user_id=123)
        update.callback_query.data = "gen_letter"
        ctx = make_context()
        with patch("handlers.callbacks_features.get_profile", return_value={"full_name": "A", "profession": "B", "income": "C", "employer": "D"}):
            with patch("handlers.callbacks_features.generate_letter", return_value="Dear Sir/Madam...") as mock_gen:
                with patch("handlers.callbacks_features.get_user", return_value={"free_used": 0, "balance": 0}):
                    with patch("handlers.callbacks_features.save_user"):
                        from handlers.callbacks_features import handle_gen_letter
                        await handle_gen_letter(update, ctx)
        mock_gen.assert_called_once()
        listing_text_arg = mock_gen.call_args[0][1]
        self.assertEqual(listing_text_arg, "Some scraped ad text here")

    async def test_fav_save_with_no_url_falls_back_to_text(self):
        from handlers.user_features import track_last_url
        user_id = "123"
        with patch("handlers.user_features.get_user", return_value={"free_used": 0, "balance": 0}):
            with patch("handlers.user_features.save_user"):
                track_last_url(user_id, "", "Raw pasted ad text without any link")
        update = make_update(user_id=123)
        update.callback_query.data = "fav_save"
        ctx = make_context()
        with patch("handlers.callbacks_features.add_favorite") as mock_add_fav:
            mock_add_fav.return_value = True
            from handlers.callbacks_features import handle_fav_save
            await handle_fav_save(update, ctx)
        mock_add_fav.assert_called_once()
        saved_value = mock_add_fav.call_args[0][1]
        self.assertIn("Raw pasted ad text", saved_value)

    async def test_last_listing_survives_in_memory_cache_clear(self):
        from handlers.user_features import track_last_url, get_last_url, get_last_listing_text
        user_id = "123"
        stored = {}
        def fake_save_user(uid, data):
            stored[uid] = dict(data)
        def fake_get_user(uid):
            return dict(stored.get(uid, {"free_used": 0, "balance": 0}))
        with patch("handlers.user_features.get_user", side_effect=fake_get_user):
            with patch("handlers.user_features.save_user", side_effect=fake_save_user):
                track_last_url(user_id, "https://example.com/x", "listing text")
        self.huf_module._last_analyzed_cache.clear()
        with patch("handlers.user_features.get_user", side_effect=fake_get_user):
            self.assertEqual(get_last_url(user_id), "https://example.com/x")
            self.assertEqual(get_last_listing_text(user_id), "listing text")


# ── Button routing ─────────────────────────────────────────────────

class TestButtonRouting(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module
        self.bot_module._flood_tracker.clear()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_ru_start_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Старт")
        ctx = make_context()
        with patch("bot.start", new_callable=AsyncMock) as mock_start:
            await self.bot_module.handle_message(update, ctx)
            mock_start.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_en_start_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Start")
        ctx = make_context()
        with patch("bot.start", new_callable=AsyncMock) as mock_start:
            await self.bot_module.handle_message(update, ctx)
            mock_start.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_ru_help_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Помощь")
        ctx = make_context()
        with patch("bot.help_command", new_callable=AsyncMock) as mock_help:
            await self.bot_module.handle_message(update, ctx)
            mock_help.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_en_help_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Help")
        ctx = make_context()
        with patch("bot.help_command", new_callable=AsyncMock) as mock_help:
            await self.bot_module.handle_message(update, ctx)
            mock_help.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_de_help_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Hilfe")
        ctx = make_context()
        with patch("bot.help_command", new_callable=AsyncMock) as mock_help:
            await self.bot_module.handle_message(update, ctx)
            mock_help.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_uk_help_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Допомога")
        ctx = make_context()
        with patch("bot.help_command", new_callable=AsyncMock) as mock_help:
            await self.bot_module.handle_message(update, ctx)
            mock_help.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_pl_help_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Pomoc")
        ctx = make_context()
        with patch("bot.help_command", new_callable=AsyncMock) as mock_help:
            await self.bot_module.handle_message(update, ctx)
            mock_help.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_ru_lang_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Мой язык")
        ctx = make_context()
        with patch("bot.lang_command", new_callable=AsyncMock) as mock_lang:
            await self.bot_module.handle_message(update, ctx)
            mock_lang.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_en_lang_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="My language")
        ctx = make_context()
        with patch("bot.lang_command", new_callable=AsyncMock) as mock_lang:
            await self.bot_module.handle_message(update, ctx)
            mock_lang.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_de_lang_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Sprache")
        ctx = make_context()
        with patch("bot.lang_command", new_callable=AsyncMock) as mock_lang:
            await self.bot_module.handle_message(update, ctx)
            mock_lang.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_uk_lang_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Мова")
        ctx = make_context()
        with patch("bot.lang_command", new_callable=AsyncMock) as mock_lang:
            await self.bot_module.handle_message(update, ctx)
            mock_lang.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_pl_lang_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Język")
        ctx = make_context()
        with patch("bot.lang_command", new_callable=AsyncMock) as mock_lang:
            await self.bot_module.handle_message(update, ctx)
            mock_lang.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_ru_balance_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Баланс")
        ctx = make_context()
        with patch("bot.balance_command", new_callable=AsyncMock) as mock_bal:
            await self.bot_module.handle_message(update, ctx)
            mock_bal.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_en_balance_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Balance")
        ctx = make_context()
        with patch("bot.balance_command", new_callable=AsyncMock) as mock_bal:
            await self.bot_module.handle_message(update, ctx)
            mock_bal.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_de_balance_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Guthaben")
        ctx = make_context()
        with patch("bot.balance_command", new_callable=AsyncMock) as mock_bal:
            await self.bot_module.handle_message(update, ctx)
            mock_bal.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_pl_balance_button(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="Saldo")
        ctx = make_context()
        with patch("bot.balance_command", new_callable=AsyncMock) as mock_bal:
            await self.bot_module.handle_message(update, ctx)
            mock_bal.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_pdf_button_routes(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="PDF")
        ctx = make_context()
        with patch("bot.pdf_command", new_callable=AsyncMock) as mock_pdf:
            await self.bot_module.handle_message(update, ctx)
            mock_pdf.assert_called_once()

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("bot.update_last_activity")
    async def test_vip_button_routes(self, mock_activity, mock_load, mock_save):
        mock_load.return_value = {}
        update = make_update(text="VIP")
        ctx = make_context()
        with patch("bot.vip_command", new_callable=AsyncMock) as mock_vip:
            await self.bot_module.handle_message(update, ctx)
            mock_vip.assert_called_once()


# ── lang_command text ──────────────────────────────────────────────

class TestLangCommand(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    async def test_lang_command_shows_keyboard_with_all_languages(self):
        update = make_update(user_id=123)
        ctx = make_context()
        await self.bot_module.lang_command(update, ctx)
        update.message.reply_text.assert_called_once()
        call_args = update.message.reply_text.call_args
        keyboard = call_args[1]["reply_markup"]
        buttons = [btn.callback_data for row in keyboard.inline_keyboard for btn in row]
        self.assertIn("lang_ru", buttons)
        self.assertIn("lang_uk", buttons)
        self.assertIn("lang_en", buttons)
        self.assertIn("lang_de", buttons)
        self.assertIn("lang_pl", buttons)

    async def _check_lang_text(self, lang_code, expected_text):
        update = make_update(user_id=123)
        ctx = make_context()
        with patch("utils.get_user", return_value={"lang": lang_code}):
            await self.bot_module.lang_command(update, ctx)
        text = update.message.reply_text.call_args[0][0]
        self.assertIn(expected_text, text)

    async def test_lang_command_ru_text(self):
        await self._check_lang_text("ru", "Выберите язык")

    async def test_lang_command_en_text(self):
        await self._check_lang_text("en", "Choose language")

    async def test_lang_command_de_text(self):
        await self._check_lang_text("de", "Sprache wählen")

    async def test_lang_command_uk_text(self):
        await self._check_lang_text("uk", "Оберіть мову")

    async def test_lang_command_pl_text(self):
        await self._check_lang_text("pl", "Wybierz język")


# ── start command ──────────────────────────────────────────────────

class TestStartCommand(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("storage.load_data")
    async def test_start_creates_new_user(self, mock_sb_load, mock_load, mock_save):
        mock_load.return_value = {}
        mock_sb_load.return_value = {}
        update = make_update(user_id=456)
        ctx = make_context()
        await self.bot_module.start(update, ctx)
        saved = mock_save.call_args[0][0]
        self.assertIn("456", saved)
        user = saved["456"]
        self.assertEqual(user["free_used"], 0)
        self.assertEqual(user["balance"], 0)
        self.assertTrue(user["ref_code"].startswith("ref_"))

    @patch("bot.save_data")
    @patch("bot.load_data")
    @patch("storage.load_data")
    async def test_start_existing_user_not_overwritten(self, mock_sb_load, mock_load, mock_save):
        mock_load.return_value = {"123": {"lang": "de", "balance": 5, "ref_code": "ref_old"}}
        mock_sb_load.return_value = {"123": {"lang": "de", "balance": 5, "ref_code": "ref_old"}}
        update = make_update(user_id=123)
        ctx = make_context()
        await self.bot_module.start(update, ctx)
        # start() only saves for new users or when ref_code is missing
        # for existing user with ref_code, it still calls save_data to update activity
        if mock_save.called:
            saved = mock_save.call_args[0][0]
            self.assertEqual(saved["123"]["lang"], "de")
            self.assertEqual(saved["123"]["balance"], 5)


class TestStartSourceTracking(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import bot as bot_module
        self.bot_module = bot_module

    async def _run_start(self, args, existing=None, user_id=456):
        data = dict(existing or {})
        saved = {}

        def fake_save(new_data):
            saved.clear()
            saved.update(new_data)

        update = make_update(user_id=user_id)
        ctx = make_context()
        ctx.args = args
        with patch("bot.load_data", return_value=data), \
             patch("bot.save_data", side_effect=fake_save), \
             patch("bot.get_lang", return_value="ru"):
            await self.bot_module.start(update, ctx)
        return saved, data

    async def test_new_user_source_from_deep_link(self):
        saved, _ = await self._run_start(["instagram"])
        self.assertEqual(saved["456"]["source"], "instagram")

    async def test_new_user_without_payload_is_direct(self):
        saved, _ = await self._run_start([])
        self.assertEqual(saved["456"]["source"], "direct")

    async def test_new_user_findmini_label_normalized(self):
        saved, _ = await self._run_start(["_tgr_abc123"])
        self.assertEqual(saved["456"]["source"], "findmini")

    async def test_new_user_invalid_payload_becomes_other(self):
        saved, _ = await self._run_start(["bad source!"])
        self.assertEqual(saved["456"]["source"], "other")

    async def test_existing_user_source_not_overwritten(self):
        existing = {
            "123": {"lang": "de", "balance": 5, "ref_code": "ref_old", "source": "instagram"}
        }
        saved, data = await self._run_start(["tiktok"], existing=existing, user_id=123)
        self.assertEqual(saved, {})
        self.assertEqual(data["123"]["source"], "instagram")

    async def test_legacy_user_without_source_gets_direct_once(self):
        existing = {"123": {"lang": "de", "balance": 5, "ref_code": "ref_old"}}
        saved, data = await self._run_start(["instagram"], existing=existing, user_id=123)
        self.assertEqual(saved["123"]["source"], "direct")
        self.assertEqual(data["123"]["source"], "direct")

    async def test_ref_payload_sets_referral_source_and_referrer(self):
        existing = {
            "123": {"ref_code": "ref_abc12345", "source": "instagram", "referrals": []}
        }
        with patch("bot.log_referral_event") as mock_log:
            saved, data = await self._run_start(["ref_abc12345"], existing=existing, user_id=456)
        self.assertEqual(saved["456"]["source"], "referral")
        self.assertEqual(data["456"]["referred_by"], "123")
        mock_log.assert_called_once()


# ── All callback_data values match known branches ──────────────────

class TestCallbackDataCoverage(unittest.TestCase):
    def test_all_inline_button_callbacks_are_handled(self):
        """Every callback_data from keyboards should match a registered CallbackQueryHandler pattern."""
        from services.keyboards import get_analysis_inline_buttons
        inline_kb = get_analysis_inline_buttons()
        all_callbacks = set()
        for row in inline_kb.inline_keyboard:
            for btn in row:
                all_callbacks.add(btn.callback_data)

        lang_callbacks = {f"lang_{lang}" for lang in ["ru", "uk", "en", "de", "pl"]}
        all_callbacks.update(lang_callbacks)

        known_prefixes = {
            "new", "analyze_ad", "analyze_rss", "skip_ad", "copy",
            "share", "pdf", "show_pay_", "filter", "fav_save", "fav_del",
            "track", "gen_letter", "copy_letter", "pdf_letter",
        }
        known_starts = set()
        for prefix in known_prefixes:
            known_starts.add(prefix)
        known_starts.update(lang_callbacks)

        for cb in all_callbacks:
            prefix = cb.split(":")[0] if ":" in cb else cb
            found = prefix in known_starts
            self.assertTrue(
                found,
                f"callback_data '{cb}' has no registered handler"
            )


# ── storage schema round-trip ───────────────────────────────────────

class TestStorageSchemaRoundTrip(unittest.TestCase):
    """
    Регрессия: last_reminder/last_limit_reminder существовали в коде
    scheduler.py (читались и писались в user dict), но отсутствовали в
    _user_to_row/_row_to_user -- в Supabase-режиме эти поля полностью
    терялись при каждом save_data()/load_data(), из-за чего анти-спам
    защита от повторной отправки одного и того же напоминания никогда не
    переживала следующий запуск планировщика.

    Этот тест не проверяет конкретные поля по имени (чтобы не плодить
    список вручную при каждом новом поле) -- вместо этого проверяет
    инвариант: всё, что кладёт в user dict _row_to_user(_user_to_row(...)),
    должно совпадать с тем, что было передано, для полей, которые
    scheduler.py/bot.py реально читают и пишут.
    """

    def test_last_reminder_fields_survive_round_trip(self):
        from storage import _user_to_row, _row_to_user
        user = {
            "balance": 5,
            "last_paid_at": 1000.0,
            "last_activity": 2000.0,
            "last_reminder": 3000.5,
            "last_limit_reminder": 4000.5,
        }
        row = _user_to_row("123", user)
        restored = _row_to_user(row)
        self.assertEqual(restored["last_reminder"], 3000.5)
        self.assertEqual(restored["last_limit_reminder"], 4000.5)

    def test_last_reminder_fields_default_to_zero(self):
        from storage import _user_to_row, _row_to_user
        user = {"balance": 5}
        row = _user_to_row("123", user)
        restored = _row_to_user(row)
        self.assertEqual(restored.get("last_reminder", 0), 0)
        self.assertEqual(restored.get("last_limit_reminder", 0), 0)


# ── pay_stars_* invoice commands ────────────────────────────────────

class TestPayStarsInvoiceCommands(unittest.IsolatedAsyncioTestCase):
    """
    Regression: pay_stars_pdf was the only one of the five pay_stars_*
    invoice commands (3, 9, 19, pdf, vip) missing a try/except around
    reply_invoice() -- if Telegram's Payments API failed for any reason
    (network blip, transient error), this one command would raise an
    unhandled exception instead of gracefully showing "Не удалось создать
    счёт." like its four siblings.
    """

    async def test_pay_stars_pdf_handles_invoice_failure_gracefully(self):
        import handlers.payments as payments
        update = make_update()
        update.message.reply_invoice = AsyncMock(side_effect=Exception("Telegram API error"))
        ctx = make_context()
        await payments.pay_stars_pdf(update, ctx)
        update.message.reply_text.assert_called_once_with(
            "Не удалось создать счёт.", reply_markup=ANY
        )

    async def test_pay_stars_pdf_success_path_unaffected(self):
        import handlers.payments as payments
        update = make_update()
        update.message.reply_invoice = AsyncMock()
        ctx = make_context()
        await payments.pay_stars_pdf(update, ctx)
        update.message.reply_invoice.assert_called_once()
        update.message.reply_text.assert_not_called()


# ── /health endpoint ─────────────────────────────────────────────────

class TestHealthChecks(unittest.IsolatedAsyncioTestCase):
    """
    Regression coverage for run_health_checks -- the / healthCheckPath used
    by Render is a static page that always returns 200 regardless of actual
    bot health, so this is the only automated signal for "the bot can
    actually do its job" (Supabase reachable, webhook delivering, scheduler
    registered). These tests lock in the pass/fail logic for each of the
    three checks and the overall status combination.
    """

    async def test_all_healthy(self):
        import bot as bot_module
        application = MagicMock()
        fake_info = MagicMock()
        fake_info.last_error_message = None
        fake_info.url = "https://example.onrender.com/webhook"
        fake_info.pending_update_count = 0
        fake_info.last_error_date = None
        application.bot.get_webhook_info = AsyncMock(return_value=fake_info)
        application.job_queue.jobs.return_value = (MagicMock(),) * 9

        with patch("storage.get_user", return_value={}):
            ok, checks = await bot_module.run_health_checks(
                application, "https://example.onrender.com", "123:ABC"
            )

        self.assertTrue(ok)
        self.assertTrue(checks["storage"]["ok"])
        self.assertTrue(checks["webhook"]["ok"])
        self.assertTrue(checks["scheduler"]["ok"])
        self.assertEqual(checks["scheduler"]["job_count"], 9)

    async def test_webhook_delivery_failure_reported(self):
        """
        The exact scenario diagnosed in the 'buttons don't respond, zero
        log lines' investigation: Telegram has a last_error_message and a
        growing pending_update_count. The other two checks staying healthy
        must not mask this -- overall_ok must be False.
        """
        import bot as bot_module
        application = MagicMock()
        fake_info = MagicMock()
        fake_info.last_error_message = "Wrong response from the webhook: 502 Bad Gateway"
        fake_info.url = "https://example.onrender.com/webhook"
        fake_info.pending_update_count = 47
        fake_info.last_error_date = None
        application.bot.get_webhook_info = AsyncMock(return_value=fake_info)
        application.job_queue.jobs.return_value = (MagicMock(),) * 9

        with patch("storage.get_user", return_value={}):
            ok, checks = await bot_module.run_health_checks(
                application, "https://example.onrender.com", "123:ABC"
            )

        self.assertFalse(ok)
        self.assertFalse(checks["webhook"]["ok"])
        self.assertEqual(checks["webhook"]["pending_update_count"], 47)
        self.assertIn("502", checks["webhook"]["last_error_message"])
        # The other checks being fine shouldn't be hidden either -- callers
        # reading the response should see exactly which check(s) failed.
        self.assertTrue(checks["storage"]["ok"])
        self.assertTrue(checks["scheduler"]["ok"])

    async def test_webhook_url_mismatch_flagged_even_without_error(self):
        """Telegram reports no delivery error, but the registered URL doesn't
        match what this deploy expects (e.g. stale webhook from a previous
        Render service URL) -- must still fail the check."""
        import bot as bot_module
        application = MagicMock()
        fake_info = MagicMock()
        fake_info.last_error_message = None
        fake_info.url = "https://old-service-name.onrender.com/webhook"
        fake_info.pending_update_count = 0
        fake_info.last_error_date = None
        application.bot.get_webhook_info = AsyncMock(return_value=fake_info)
        application.job_queue.jobs.return_value = (MagicMock(),)

        with patch("storage.get_user", return_value={}):
            ok, checks = await bot_module.run_health_checks(
                application, "https://example.onrender.com", "123:ABC"
            )

        self.assertFalse(ok)
        self.assertFalse(checks["webhook"]["url_matches_expected"])
        # SECURITY: /health is unauthenticated; webhook URLs (legacy ones
        # contained the bot token) must never be returned.
        self.assertNotIn("actual_url", checks["webhook"])
        self.assertNotIn("expected_url", checks["webhook"])

    async def test_storage_failure_reported(self):
        import bot as bot_module
        application = MagicMock()
        fake_info = MagicMock()
        fake_info.last_error_message = None
        fake_info.url = "https://example.onrender.com/webhook"
        fake_info.pending_update_count = 0
        fake_info.last_error_date = None
        application.bot.get_webhook_info = AsyncMock(return_value=fake_info)
        application.job_queue.jobs.return_value = (MagicMock(),)

        with patch("storage.get_user", side_effect=Exception("Connection refused")):
            ok, checks = await bot_module.run_health_checks(
                application, "https://example.onrender.com", "123:ABC"
            )

        self.assertFalse(ok)
        self.assertFalse(checks["storage"]["ok"])
        self.assertIn("Connection refused", checks["storage"]["error"])

    async def test_scheduler_not_registered_reported(self):
        """job_queue.jobs() returning empty means register_jobs() either
        never ran or raised before registering anything -- e.g. the
        UnboundLocalError-style bugs found earlier in this project could
        have silently prevented jobs from being scheduled."""
        import bot as bot_module
        application = MagicMock()
        fake_info = MagicMock()
        fake_info.last_error_message = None
        fake_info.url = "https://example.onrender.com/webhook"
        fake_info.pending_update_count = 0
        fake_info.last_error_date = None
        application.bot.get_webhook_info = AsyncMock(return_value=fake_info)
        application.job_queue.jobs.return_value = ()

        with patch("storage.get_user", return_value={}):
            ok, checks = await bot_module.run_health_checks(
                application, "https://example.onrender.com", "123:ABC"
            )

        self.assertFalse(ok)
        self.assertFalse(checks["scheduler"]["ok"])
        self.assertEqual(checks["scheduler"]["job_count"], 0)


# ── channel_poster: blocking calls ──────────────────────────────────

class TestChannelPosterBlocking(unittest.IsolatedAsyncioTestCase):
    """
    Regression: post_to_channel and send_holy_grail_alert called
    create_url_token (a synchronous Supabase select+insert) directly inside
    async functions that run on the bot's main event loop via the
    scheduler's hourly job_queue task -- blocking the whole bot for every
    live user for the duration of the Supabase round-trip, once per
    listing posted (up to 5 per run).
    """

    async def test_post_to_channel_does_not_block_event_loop(self):
        import channel_poster
        channel_poster.bot = MagicMock()
        channel_poster.bot.send_message = AsyncMock()

        tick_count = {"n": 0}

        def slow_create_url_token(url):
            time.sleep(0.3)
            return "tok123"

        async def ticker():
            for _ in range(5):
                tick_count["n"] += 1
                await asyncio.sleep(0.05)

        with patch("channel_poster.create_url_token", side_effect=slow_create_url_token):
            await asyncio.gather(
                channel_poster.post_to_channel(12345, "test text", "testbot", "https://example.com/x"),
                ticker(),
            )

        self.assertEqual(tick_count["n"], 5)
        channel_poster.bot.send_message.assert_called_once()

    async def test_send_holy_grail_alert_does_not_block_event_loop(self):
        import channel_poster
        channel_poster.bot = MagicMock()
        channel_poster.bot.send_message = AsyncMock()
        channel_poster.POST_TARGET = -100123456
        channel_poster.CITY_CHANNELS = {}

        tick_count = {"n": 0}

        def slow_create_url_token(url):
            time.sleep(0.3)
            return "tok123"

        async def ticker():
            for _ in range(5):
                tick_count["n"] += 1
                await asyncio.sleep(0.05)

        entry = {"url": "https://example.com/x", "city": "berlin", "price": 1000, "score": 9, "grail_reason": "great deal"}
        with patch("channel_poster.create_url_token", side_effect=slow_create_url_token):
            with patch("channel_poster.format_holy_grail_alert", return_value="alert text"):
                await asyncio.gather(
                    channel_poster.send_holy_grail_alert(entry, "testbot"),
                    ticker(),
                )

        self.assertEqual(tick_count["n"], 5)
        channel_poster.bot.send_message.assert_called_once()


# ── metrics: event logging + daily summary ──────────────────────────

class TestMetrics(unittest.TestCase):
    """
    metrics.py is a lightweight append-only JSONL event log feeding the
    daily admin report. Known limitation documented in the module itself:
    the file lives on Render's ephemeral disk, so events are lost across a
    process restart -- these tests cover the aggregation logic itself,
    not that limitation (which isn't something code can fix).
    """

    def setUp(self):
        import metrics
        self.metrics = metrics
        self._orig_file = metrics.METRICS_FILE
        self.tmp_file = "/tmp/test_metrics_events_unittest.jsonl"
        metrics.METRICS_FILE = self.tmp_file
        if os.path.exists(self.tmp_file):
            os.remove(self.tmp_file)

    def tearDown(self):
        self.metrics.METRICS_FILE = self._orig_file
        if os.path.exists(self.tmp_file):
            os.remove(self.tmp_file)

    def test_empty_file_returns_zeros(self):
        summary = self.metrics.get_daily_summary()
        self.assertEqual(summary["new_users"], 0)
        self.assertEqual(summary["alerts_fired"], [])

    def test_logs_and_aggregates_events(self):
        self.metrics.log_event("new_user", user_id="1")
        self.metrics.log_event("new_user", user_id="2")
        self.metrics.log_event("analysis_completed", user_id="1")
        self.metrics.log_event("analysis_failed", user_id="2", error="timeout")
        self.metrics.log_event("payment_completed", user_id="1", plan="pay_stars_3")

        summary = self.metrics.get_daily_summary()
        self.assertEqual(summary["new_users"], 2)
        self.assertEqual(summary["analyses_completed"], 1)
        self.assertEqual(summary["analyses_failed"], 1)
        self.assertEqual(summary["payments_completed"], 1)

    def test_alerts_fired_deduplicated_by_key(self):
        self.metrics.log_event("alert_fired", alert_key="pgrst204")
        self.metrics.log_event("alert_fired", alert_key="pgrst204")
        self.metrics.log_event("alert_fired", alert_key="health_check_failed")

        summary = self.metrics.get_daily_summary()
        self.assertEqual(summary["alerts_fired"], ["health_check_failed", "pgrst204"])

    def test_events_older_than_window_excluded(self):
        old_ts = time.time() - 30 * 3600
        with open(self.tmp_file, "w") as f:
            f.write(json.dumps({"ts": old_ts, "type": "new_user"}) + "\n")
        self.metrics.log_event("new_user")

        summary = self.metrics.get_daily_summary(hours=24)
        self.assertEqual(summary["new_users"], 1)

    def test_corrupted_line_does_not_crash(self):
        with open(self.tmp_file, "w") as f:
            f.write("not valid json at all\n")
        self.metrics.log_event("new_user")

        summary = self.metrics.get_daily_summary()
        self.assertEqual(summary["new_users"], 1)

    def test_log_event_failure_does_not_raise(self):
        """log_event must never crash the caller even if writing fails
        (e.g. disk full, permission error) -- same principle as
        alert_admin's own safe-failure guarantee."""
        with patch("builtins.open", side_effect=OSError("disk full")):
            self.metrics.log_event("new_user")  # should not raise


# ── scheduler: daily admin report ───────────────────────────────────

class TestDailyAdminReport(unittest.IsolatedAsyncioTestCase):

    async def test_sends_formatted_report_with_metrics_and_health(self):
        import scheduler as scheduler_module
        context = MagicMock()
        application = MagicMock()
        application.bot.send_message = AsyncMock()
        context.application = application

        fake_summary = {
            "new_users": 5, "analyses_completed": 20, "analyses_failed": 2,
            "photos_analyzed": 3, "pdfs_generated": 1, "letters_generated": 2,
            "payments_completed": 1, "alerts_fired": ["pgrst204"],
        }

        async def fake_health_check(*a, **k):
            return True, {"storage": {"ok": True}, "webhook": {"ok": True}, "scheduler": {"ok": True}}

        with patch("os.getenv", side_effect=lambda k, d=None: {
            "ADMIN_ID": "999", "WEBHOOK_URL": "https://example.onrender.com", "TELEGRAM_TOKEN": "123:ABC"
        }.get(k, d)):
            with patch("metrics.get_daily_summary", return_value=fake_summary):
                with patch("health.run_health_checks", side_effect=fake_health_check):
                    await scheduler_module.send_daily_admin_report(context)

        application.bot.send_message.assert_called_once()
        call_kwargs = application.bot.send_message.call_args[1]
        self.assertEqual(call_kwargs["chat_id"], 999)
        text = call_kwargs["text"]
        self.assertIn("5", text)
        self.assertIn("pgrst204", text)
        self.assertIn("всё в порядке", text)

    async def test_reports_unhealthy_state(self):
        import scheduler as scheduler_module
        context = MagicMock()
        application = MagicMock()
        application.bot.send_message = AsyncMock()
        context.application = application

        fake_summary = {
            "new_users": 0, "analyses_completed": 0, "analyses_failed": 0,
            "photos_analyzed": 0, "pdfs_generated": 0, "letters_generated": 0,
            "payments_completed": 0, "alerts_fired": [],
        }

        async def fake_health_check(*a, **k):
            return False, {"storage": {"ok": True}, "webhook": {"ok": False}, "scheduler": {"ok": True}}

        with patch("os.getenv", side_effect=lambda k, d=None: {
            "ADMIN_ID": "999", "WEBHOOK_URL": "https://example.onrender.com", "TELEGRAM_TOKEN": "123:ABC"
        }.get(k, d)):
            with patch("metrics.get_daily_summary", return_value=fake_summary):
                with patch("health.run_health_checks", side_effect=fake_health_check):
                    await scheduler_module.send_daily_admin_report(context)

        text = application.bot.send_message.call_args[1]["text"]
        self.assertIn("webhook", text)

    async def test_no_admin_id_does_not_send(self):
        import scheduler as scheduler_module
        context = MagicMock()
        context.application = MagicMock()
        context.application.bot.send_message = AsyncMock()

        with patch("os.getenv", side_effect=lambda k, d=None: d):
            await scheduler_module.send_daily_admin_report(context)

        context.application.bot.send_message.assert_not_called()

    async def test_no_application_does_not_crash(self):
        import scheduler as scheduler_module
        await scheduler_module.send_daily_admin_report(None)
        context = MagicMock()
        context.application = None
        await scheduler_module.send_daily_admin_report(context)  # should not raise


# ── telegram_retry: safe_send ───────────────────────────────────────

class TestSafeSend(unittest.IsolatedAsyncioTestCase):
    """
    Regression coverage for telegram_retry.safe_send, the centralized retry
    wrapper for outgoing Telegram API calls. None of the ~159 send/reply
    call sites across the project previously retried on a transient
    network failure -- a single TimedOut/NetworkError meant the message
    was simply lost.

    One of these tests (test_bad_request_does_not_retry) caught a real bug
    during development: in this version of python-telegram-bot,
    BadRequest is unexpectedly a subclass of NetworkError
    (issubclass(BadRequest, NetworkError) == True), so an
    except (TimedOut, NetworkError) clause silently catches BadRequest too
    unless excluded explicitly first.
    """

    async def test_succeeds_immediately_without_retry(self):
        from telegram_retry import safe_send
        fn = AsyncMock(return_value="ok")
        result = await safe_send(fn, "arg", kw="x")
        self.assertEqual(result, "ok")
        self.assertEqual(fn.call_count, 1)

    async def test_retries_on_timed_out_then_succeeds(self):
        from telegram_retry import safe_send
        from telegram.error import TimedOut
        fn = AsyncMock(side_effect=[TimedOut(), "ok"])
        result = await safe_send(fn)
        self.assertEqual(result, "ok")
        self.assertEqual(fn.call_count, 2)

    async def test_retries_on_network_error_then_succeeds(self):
        from telegram_retry import safe_send
        from telegram.error import NetworkError
        fn = AsyncMock(side_effect=[NetworkError("connection reset"), "ok"])
        result = await safe_send(fn)
        self.assertEqual(result, "ok")
        self.assertEqual(fn.call_count, 2)

    async def test_respects_retry_after_duration(self):
        from telegram_retry import safe_send
        from telegram.error import RetryAfter
        fn = AsyncMock(side_effect=[RetryAfter(retry_after=0), "ok"])
        result = await safe_send(fn)
        self.assertEqual(result, "ok")
        self.assertEqual(fn.call_count, 2)

    async def test_retry_after_timedelta_does_not_crash(self):
        from telegram_retry import safe_send
        from telegram.error import RetryAfter
        from datetime import timedelta

        class FakeRetryAfterWithTimedelta(RetryAfter):
            def __init__(self):
                Exception.__init__(self, "flood control")
                self._retry_after = timedelta(seconds=0)

            @property
            def retry_after(self):
                return self._retry_after

        fn = AsyncMock(side_effect=[FakeRetryAfterWithTimedelta(), "ok"])
        result = await safe_send(fn)
        self.assertEqual(result, "ok")
        self.assertEqual(fn.call_count, 2)

    async def test_bad_request_does_not_retry(self):
        from telegram_retry import safe_send
        from telegram.error import BadRequest
        fn = AsyncMock(side_effect=BadRequest("chat not found"))
        with self.assertRaises(BadRequest):
            await safe_send(fn)
        self.assertEqual(fn.call_count, 1)

    async def test_forbidden_does_not_retry(self):
        from telegram_retry import safe_send
        from telegram.error import Forbidden
        fn = AsyncMock(side_effect=Forbidden("bot was blocked by the user"))
        with self.assertRaises(Forbidden):
            await safe_send(fn)
        self.assertEqual(fn.call_count, 1)

    async def test_raises_after_exhausting_retries(self):
        from telegram_retry import safe_send
        from telegram.error import TimedOut
        fn = AsyncMock(side_effect=TimedOut())
        with self.assertRaises(TimedOut):
            await safe_send(fn, max_retries=2)
        self.assertEqual(fn.call_count, 2)


# ── web.py: mobile app API (EuroRent Lens) ──────────────────────────

class TestMobileApiEndpoints(unittest.TestCase):
    """
    Regression coverage for the HTTP API the EuroRent Lens mobile app
    calls (previously untested). Includes the Telegram-verification flow
    (request-verification / verify-telegram / link-status), which closes
    a real identity-spoofing gap: /api/link-account alone accepted any
    telegram_user_id from the client with no proof of ownership, so
    anyone could link their Google account to someone else's Telegram ID
    and (if balances/limits were ever wired to it) see or affect someone
    else's data.
    """

    def setUp(self):
        import web
        self.web = web
        self.web.app.testing = True
        self.client = self.web.app.test_client()
        self.web._verification_codes.clear()

    def _make_fake_bot_module(self, send_side_effect=None):
        fake_bot_module = MagicMock()
        fake_bot_module.application.bot.send_message = AsyncMock(side_effect=send_side_effect)
        import asyncio
        loop = asyncio.new_event_loop()
        import threading
        t = threading.Thread(target=loop.run_forever, daemon=True)
        t.start()
        fake_bot_module.loop = loop
        return fake_bot_module

    def test_analyze_requires_api_key(self):
        resp = self.client.post("/api/analyze", json={"text": "x", "user_id": "u1"})
        self.assertEqual(resp.status_code, 401)

    def test_analyze_rejects_wrong_api_key(self):
        resp = self.client.post("/api/analyze", headers={"X-Api-Key": "wrong"},
                                 json={"text": "x", "user_id": "u1"})
        self.assertEqual(resp.status_code, 401)

    def test_analyze_requires_text_and_user_id(self):
        resp = self.client.post("/api/analyze", headers={"X-Api-Key": "test_mobile_secret"}, json={})
        self.assertEqual(resp.status_code, 400)

    def test_analyze_success_saves_history(self):
        fake_groq_response = MagicMock()
        fake_groq_response.status_code = 200
        fake_groq_response.json.return_value = {
            "choices": [{"message": {"content": "🏙 Berlin\nRisk Score: 8\n1200 EUR"}}]
        }
        with patch("requests.post", return_value=fake_groq_response):
            with patch("storage.save_mobile_analysis") as mock_save:
                resp = self.client.post(
                    "/api/analyze", headers={"X-Api-Key": "test_mobile_secret"},
                    json={"text": "Wohnung Berlin", "user_id": "u1", "lang": "ru"},
                )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["city"], "Berlin")
        mock_save.assert_called_once()

    def test_request_verification_rejects_non_numeric_id(self):
        resp = self.client.post(
            "/api/request-verification", headers={"X-Api-Key": "test_mobile_secret"},
            json={"telegram_user_id": "not_a_number"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_request_verification_sends_code(self):
        fake_bot_module = self._make_fake_bot_module()
        with patch.dict("sys.modules", {"bot": fake_bot_module}):
            resp = self.client.post(
                "/api/request-verification", headers={"X-Api-Key": "test_mobile_secret"},
                json={"telegram_user_id": "999888777"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["ok"])
        fake_bot_module.application.bot.send_message.assert_called_once()

    def test_request_verification_send_failure_cleans_up_code(self):
        """If Telegram send fails (invalid ID, bot blocked, etc), the
        pending code must not be left dangling in memory."""
        fake_bot_module = self._make_fake_bot_module(
            send_side_effect=Exception("Forbidden: bot was blocked by the user")
        )
        with patch.dict("sys.modules", {"bot": fake_bot_module}):
            resp = self.client.post(
                "/api/request-verification", headers={"X-Api-Key": "test_mobile_secret"},
                json={"telegram_user_id": "777888999"},
            )
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn("777888999", self.web._verification_codes)

    def test_verify_telegram_wrong_code_rejected(self):
        self.web._verification_codes["999888777"] = {
            "code": "123456", "expires_at": time.time() + 300, "attempts": 0,
        }
        resp = self.client.post(
            "/api/verify-telegram", headers={"X-Api-Key": "test_mobile_secret"},
            json={"google_user_id": "g1", "email": "a@b.com",
                  "telegram_user_id": "999888777", "code": "000000"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.get_json()["ok"])

    def test_verify_telegram_correct_code_links_account(self):
        self.web._verification_codes["999888777"] = {
            "code": "123456", "expires_at": time.time() + 300, "attempts": 0,
        }
        with patch("storage.link_mobile_account", return_value=True) as mock_link:
            resp = self.client.post(
                "/api/verify-telegram", headers={"X-Api-Key": "test_mobile_secret"},
                json={"google_user_id": "g1", "email": "a@b.com",
                      "telegram_user_id": "999888777", "code": "123456"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["ok"])
        mock_link.assert_called_once_with("g1", "999888777", "a@b.com")

    def test_verify_telegram_code_is_one_time_use(self):
        self.web._verification_codes["999888777"] = {
            "code": "123456", "expires_at": time.time() + 300, "attempts": 0,
        }
        with patch("storage.link_mobile_account", return_value=True):
            self.client.post(
                "/api/verify-telegram", headers={"X-Api-Key": "test_mobile_secret"},
                json={"google_user_id": "g1", "email": "a@b.com",
                      "telegram_user_id": "999888777", "code": "123456"},
            )
        # Reusing the same code a second time must fail
        resp = self.client.post(
            "/api/verify-telegram", headers={"X-Api-Key": "test_mobile_secret"},
            json={"google_user_id": "g1", "email": "a@b.com",
                  "telegram_user_id": "999888777", "code": "123456"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_verify_telegram_expired_code_rejected(self):
        self.web._verification_codes["999888777"] = {
            "code": "123456", "expires_at": time.time() - 1, "attempts": 0,
        }
        resp = self.client.post(
            "/api/verify-telegram", headers={"X-Api-Key": "test_mobile_secret"},
            json={"google_user_id": "g1", "email": "a@b.com",
                  "telegram_user_id": "999888777", "code": "123456"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("no pending verification", resp.get_json()["error"])

    def test_verify_telegram_rate_limits_after_five_attempts(self):
        self.web._verification_codes["999888777"] = {
            "code": "123456", "expires_at": time.time() + 300, "attempts": 0,
        }
        last_resp = None
        for _ in range(6):
            last_resp = self.client.post(
                "/api/verify-telegram", headers={"X-Api-Key": "test_mobile_secret"},
                json={"google_user_id": "g1", "email": "a@b.com",
                      "telegram_user_id": "999888777", "code": "000000"},
            )
        self.assertEqual(last_resp.status_code, 429)

    def test_link_status_returns_linked_id(self):
        with patch("storage.resolve_mobile_account", return_value="999888777"):
            resp = self.client.get(
                "/api/link-status?google_user_id=g1",
                headers={"X-Api-Key": "test_mobile_secret"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["telegram_user_id"], "999888777")

    def test_link_status_returns_empty_when_not_linked(self):
        with patch("storage.resolve_mobile_account", return_value=None):
            resp = self.client.get(
                "/api/link-status?google_user_id=g_unlinked",
                headers={"X-Api-Key": "test_mobile_secret"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["telegram_user_id"], "")


# ── scheduler: proactive health check job ───────────────────────────

class TestCheckBotHealthJob(unittest.IsolatedAsyncioTestCase):
    """
    Regression: check_bot_health (and its registration in register_jobs)
    disappeared entirely from scheduler.py during a merge -- no syntax
    error, no test failure signaled it, because the tests covering it had
    also been lost in the same merge. This class restores that coverage,
    so if the function or its job_queue.run_repeating() registration goes
    missing again, test_register_jobs / this class's own tests fail loudly
    instead of silently disabling proactive health alerting.
    """

    async def test_healthy_does_not_alert(self):
        import scheduler as scheduler_module
        context = MagicMock()
        context.application = MagicMock()

        async def healthy(*args, **kwargs):
            return True, {"storage": {"ok": True}, "webhook": {"ok": True}, "scheduler": {"ok": True}}

        with patch("os.getenv", side_effect=lambda k, d=None: "https://example.onrender.com" if k == "WEBHOOK_URL" else d):
            with patch("health.run_health_checks", side_effect=healthy):
                with patch("alerting.alert_admin") as mock_alert:
                    await scheduler_module.check_bot_health(context)

        mock_alert.assert_not_called()

    async def test_unhealthy_alerts_with_failure_details(self):
        import scheduler as scheduler_module
        context = MagicMock()
        context.application = MagicMock()

        async def broken(*args, **kwargs):
            return False, {
                "storage": {"ok": True},
                "webhook": {"ok": False, "pending_update_count": 47, "last_error_message": "502 Bad Gateway"},
                "scheduler": {"ok": True},
            }

        with patch("os.getenv", side_effect=lambda k, d=None: "https://example.onrender.com" if k == "WEBHOOK_URL" else d):
            with patch("health.run_health_checks", side_effect=broken):
                with patch("alerting.alert_admin") as mock_alert:
                    await scheduler_module.check_bot_health(context)

        mock_alert.assert_called_once()
        alert_key, alert_msg = mock_alert.call_args[0]
        self.assertEqual(alert_key, "health_check_failed")
        self.assertIn("webhook", alert_msg)
        self.assertIn("502 Bad Gateway", alert_msg)

    async def test_skips_in_polling_mode(self):
        """No WEBHOOK_URL means the bot runs in polling mode, where
        get_webhook_info() would always show an empty url -- checking it
        would be meaningless and could produce false-positive alerts."""
        import scheduler as scheduler_module
        context = MagicMock()
        context.application = MagicMock()

        with patch("os.getenv", side_effect=lambda k, d=None: d):
            with patch("health.run_health_checks") as mock_check:
                with patch("alerting.alert_admin") as mock_alert:
                    await scheduler_module.check_bot_health(context)

        mock_check.assert_not_called()
        mock_alert.assert_not_called()

    async def test_no_application_does_not_crash(self):
        """Defensive: if context or context.application is missing (e.g.
        called manually without a real job_queue context), the job should
        no-op rather than raise."""
        import scheduler as scheduler_module
        await scheduler_module.check_bot_health(None)
        context = MagicMock()
        context.application = None
        await scheduler_module.check_bot_health(context)  # should not raise

    def test_check_bot_health_is_registered_in_register_jobs(self):
        """Directly guards against the exact failure mode that happened:
        check_bot_health existing as a function but never being wired into
        job_queue, or the reverse (registered but the function deleted)."""
        import scheduler as scheduler_module
        self.assertTrue(hasattr(scheduler_module, "check_bot_health"),
                         "check_bot_health function is missing from scheduler.py")

        application = MagicMock()
        jq = MagicMock()
        application.job_queue = jq
        scheduler_module.register_jobs(application)

        registered_repeating_funcs = [c.args[0] for c in jq.run_repeating.call_args_list]
        self.assertIn(scheduler_module.check_bot_health, registered_repeating_funcs,
                      "check_bot_health is not registered via job_queue.run_repeating in register_jobs")



class TestGrowthAndGroupFixes(unittest.IsolatedAsyncioTestCase):
    async def test_group_listing_non_admin_with_url_does_not_crash(self):
        """Regression: has_url used to be referenced before assignment for
        non-admin members, causing UnboundLocalError on every group message."""
        from handlers import groups
        update = MagicMock()
        update.effective_user.id = 42
        update.effective_chat.id = -100123
        update.effective_chat.type = "supergroup"
        update.message.text = "Ребят, нормальная квартира? https://www.immowelt.de/expose/12345"
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.bot.username = "expat_rent_bot"

        with patch.object(groups, "get_lang", return_value="ru"),              patch.object(groups, "create_url_token", return_value="tok123") as mock_tok:
            await groups.handle_group_listing(update, context)

        mock_tok.assert_called_once_with("https://www.immowelt.de/expose/12345")
        update.message.reply_text.assert_awaited_once()

    async def test_group_start_uses_source_attribution(self):
        from handlers import groups
        update = MagicMock()
        update.effective_user.id = 42
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.bot.username = "expat_rent_bot"

        await groups.group_start(update, context)
        kb = update.message.reply_text.call_args.kwargs["reply_markup"]
        self.assertEqual(kb.inline_keyboard[0][0].url, "https://t.me/expat_rent_bot?start=group")

    async def test_organic_user_gets_aha_moment_and_share_picker(self):
        """Regression: aha-moment trigger was nested inside `if referred_by`,
        so organic users never received the referral invite after check #1."""
        from handlers import listing_analyzer
        update = MagicMock()
        update.effective_user.id = 999999
        update.effective_chat.type = "private"
        update.message.reply_text = AsyncMock()
        context = MagicMock()
        context.bot.username = "expat_rent_bot"

        fake_user = {"free_used": 0, "total_checks": 0, "balance": 0, "ref_code": "ref_abc", "source": "landing"}
        fake_resp = MagicMock()
        fake_resp.choices = [MagicMock(message=MagicMock(content="Score: 8/10. Good apartment."))]
        fake_client = MagicMock()
        fake_client.chat.completions.create.return_value = fake_resp

        with patch.object(listing_analyzer, "client", fake_client),              patch.object(listing_analyzer, "get_user", return_value=fake_user),              patch.object(listing_analyzer, "save_user"),              patch.object(listing_analyzer, "record_user_check"),              patch.object(listing_analyzer, "track_last_url"),              patch.object(listing_analyzer, "record_listing"),              patch.object(listing_analyzer, "record_price"),              patch.object(listing_analyzer, "log_referral_event") as mock_ref_log,              patch.object(listing_analyzer, "safe_send", new_callable=AsyncMock) as mock_send:
            await listing_analyzer.process_listing(update, context, "Berlin 1200 EUR 2 rooms", "999999", "ru")

        mock_ref_log.assert_any_call("aha_moment_shown", "999999")
        sent_text = mock_send.call_args.args[1]
        self.assertIn("https://t.me/share/url?url=", sent_text)

    def test_web_seo_endpoints_and_landing_pricing(self):
        import web as web_module
        client = web_module.app.test_client()

        home = client.get("/").get_data(as_text=True)
        self.assertIn("3 проверки", home)
        self.assertIn("10 проверок", home)
        self.assertIn("https://t.me/expat_rent_bot?start=landing", home)
        self.assertIn('property="og:title"', home)

        robots = client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        self.assertIn("sitemap.xml", robots.get_data(as_text=True))

        sitemap = client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        self.assertIn("/b2b", sitemap.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
