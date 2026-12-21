-- Выполни этот SQL в Supabase Dashboard → SQL Editor
-- Учёт источников переходов:
--   1) Users.source — метка первого /start (first-touch), NULL у старых юзеров
--   2) UserChecks — журнал успешных проверок с user_id для расчёта конверсии

ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS source TEXT;

CREATE TABLE IF NOT EXISTS "UserChecks" (
  id BIGSERIAL PRIMARY KEY,
  user_id TEXT NOT NULL,
  source TEXT DEFAULT '',
  created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_userchecks_user_id ON "UserChecks" (user_id);
CREATE INDEX IF NOT EXISTS idx_userchecks_created_at ON "UserChecks" (created_at);

ALTER TABLE "UserChecks" ENABLE ROW LEVEL SECURITY;

DO $$ BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE policyname = 'Service role full access on UserChecks'
      AND tablename = 'UserChecks'
  ) THEN
    CREATE POLICY "Service role full access on UserChecks"
      ON "UserChecks" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;
