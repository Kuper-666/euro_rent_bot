-- Выполни этот SQL в Supabase Dashboard → SQL Editor
-- Жизненный цикл пользователя: напоминание после первой проверки,
-- реактивация после 14 дней без активности и отказ от напоминаний.
--
-- ВАЖНО: first_check_at НЕ бэкфиллим старым пользователям специально —
-- иначе планировщик разослал бы им напоминание «через 24 часа после первой
-- проверки» задним числом. Поле заполняется только для новых первых проверок.

ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS first_check_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS first_check_reminder_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS last_reactivation_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS reminders_opt_out BOOLEAN DEFAULT FALSE;
