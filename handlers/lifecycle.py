"""Хендлеры жизненного цикла: активность, отключение/включение напоминаний."""
import asyncio
import logging
from telegram import Update
from telegram.ext import ContextTypes

from storage import get_user, save_user
from scheduler import update_last_activity

logger = logging.getLogger(__name__)


async def touch_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Обновляет last_activity для любого приватного апдейта.

    Регистрируется в group=-1, поэтому срабатывает до основных хендлеров:
    сообщения, фото, команды, нажатия inline-кнопок и платежи — всё
    считается активностью. Групповые чаты пропускаем.
    """
    try:
        user = getattr(update, "effective_user", None)
        if not user or getattr(user, "is_bot", False) is True:
            return
        chat = getattr(update, "effective_chat", None)
        chat_type = getattr(chat, "type", None) if chat is not None else None
        if chat_type is not None and chat_type != "private":
            return
        await asyncio.to_thread(update_last_activity, str(user.id))
    except Exception as e:
        logger.warning("touch_activity failed: %s", e)


async def handle_mute_reminders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Кнопка «Не присылать такие сообщения»: отключает проактивные напоминания."""
    query = update.callback_query
    if not query or not query.from_user:
        return
    uid = str(query.from_user.id)
    try:
        user = await asyncio.to_thread(get_user, uid)
        user["reminders_opt_out"] = True
        await asyncio.to_thread(save_user, uid, user)
    except Exception as e:
        logger.error("Failed to opt out reminders for %s: %s", uid, e)
        try:
            await query.answer(
                "Не удалось сохранить настройку, попробуйте ещё раз.",
                show_alert=True,
            )
        except Exception:
            pass
        return

    try:
        await query.answer("Готово! Больше не будем присылать такие сообщения.")
    except Exception:
        pass
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    try:
        await context.bot.send_message(
            chat_id=int(uid),
            text=(
                "🔕 Хорошо, больше не будем присылать напоминания. "
                "Включить обратно можно командой /reminders_on."
            ),
        )
    except Exception as e:
        logger.warning("Failed to send opt-out confirmation to %s: %s", uid, e)


async def reminders_on_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /reminders_on — снова включить напоминания после отказа."""
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    try:
        user = await asyncio.to_thread(get_user, uid)
        user["reminders_opt_out"] = False
        await asyncio.to_thread(save_user, uid, user)
    except Exception as e:
        logger.error("Failed to re-enable reminders for %s: %s", uid, e)
        await update.message.reply_text("❌ Не удалось сохранить настройку, попробуйте ещё раз.")
        return
    await update.message.reply_text("🔔 Напоминания снова включены.")
