-- ══════════════════════════════════════════════════════════════
-- EuroRent Bot — Supabase Schema
-- Безопасный запуск: повторный запуск не вызовет ошибок
-- ══════════════════════════════════════════════════════════════

-- 0. Авто-RLS: любая новая таблица сразу получает RLS + service_role policy
CREATE OR REPLACE FUNCTION auto_enable_rls()
RETURNS event_trigger AS $$
DECLARE
  obj record;
BEGIN
  FOR obj IN SELECT * FROM pg_event_trigger_ddl_commands() WHERE command_tag = 'CREATE TABLE'
  LOOP
    -- Включаем RLS
    EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY',
                   obj.schema_name, obj.object_identity::text);

    -- Создаём policy для service_role (если ещё нет)
    EXECUTE format(
      'DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_policies '
      'WHERE policyname = %L AND tablename = %L) THEN '
      'CREATE POLICY %I ON %I.%I FOR ALL USING (auth.role() = %L); END IF; END $$',
      'Service role full access on ' || obj.object_identity::text,
      obj.object_identity::text,
      'Service role full access on ' || obj.object_identity::text,
      obj.schema_name, obj.object_identity::text,
      'service_role'
    );

    RAISE NOTICE 'RLS + policy enabled on %.%', obj.schema_name, obj.object_identity;
  END LOOP;
END;
$$ LANGUAGE plpgsql;

DROP EVENT TRIGGER IF EXISTS on_table_created;
CREATE EVENT TRIGGER on_table_created ON ddl_command_end
  WHEN TAG IN ('CREATE TABLE')
  EXECUTE PROCEDURE auto_enable_rls();

-- 1. Таблицы (CREATE IF NOT EXISTS)
CREATE TABLE IF NOT EXISTS "Favorites" (id SERIAL PRIMARY KEY, user_id TEXT NOT NULL, listing_url TEXT NOT NULL, listing_title TEXT DEFAULT '', price TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "ApplicationTracker" (id SERIAL PRIMARY KEY, user_id TEXT NOT NULL, listing_url TEXT NOT NULL, listing_title TEXT DEFAULT '', status TEXT DEFAULT 'saved', notes TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT NOW(), updated_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "UserProfiles" (user_id TEXT PRIMARY KEY, full_name TEXT DEFAULT '', profession TEXT DEFAULT '', income TEXT DEFAULT '', employer TEXT DEFAULT '', move_in_date TEXT DEFAULT '', occupants TEXT DEFAULT '', pets TEXT DEFAULT '', cover_letter TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "AlertSubscriptions" (id SERIAL PRIMARY KEY, user_id TEXT NOT NULL, city TEXT NOT NULL, max_price NUMERIC DEFAULT 0, furnished BOOLEAN DEFAULT FALSE, pets_allowed BOOLEAN DEFAULT FALSE, parking BOOLEAN DEFAULT FALSE, active BOOLEAN DEFAULT TRUE, created_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "WebListings" (id SERIAL PRIMARY KEY, portal TEXT NOT NULL, url TEXT UNIQUE NOT NULL, title TEXT DEFAULT '', price NUMERIC DEFAULT 0, city TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "UrlTokens" (id SERIAL PRIMARY KEY, token TEXT UNIQUE NOT NULL, url TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "ListingHistory" (id SERIAL PRIMARY KEY, url TEXT DEFAULT '', city TEXT DEFAULT '', price NUMERIC DEFAULT 0, score INTEGER DEFAULT 0, timestamp NUMERIC DEFAULT 0, is_holy_grail BOOLEAN DEFAULT FALSE, grail_reason TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "PriceTrends" (id SERIAL PRIMARY KEY, city TEXT UNIQUE NOT NULL, prices JSONB DEFAULT '[]', avg NUMERIC DEFAULT 0, trend TEXT DEFAULT 'stable', trend_pct NUMERIC DEFAULT 0, updated_at TIMESTAMPTZ DEFAULT NOW());
CREATE TABLE IF NOT EXISTS "UserCities" (id SERIAL PRIMARY KEY, user_id TEXT UNIQUE NOT NULL, city TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT NOW());

-- 1b. Включаем RLS на все существующие таблицы (safety-net)
DO $$ DECLARE r record;
BEGIN
  FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public'
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', r.tablename);
  END LOOP;
END $$;

-- 2. Колонки в Users (ADD COLUMN IF NOT EXISTS)
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS filter_furnished BOOLEAN DEFAULT FALSE;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS filter_pets BOOLEAN DEFAULT FALSE;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS filter_parking BOOLEAN DEFAULT FALSE;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS work_address TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS balance NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS vip BOOLEAN DEFAULT FALSE;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS ref_code TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS referrals TEXT DEFAULT '[]';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS last_paid_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS last_activity NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS vip_criteria TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS pdf_state TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS pdf_started_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS vip_state TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS profile_state TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS timezone TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS last_letter TEXT DEFAULT '';
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS first_check_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS first_check_reminder_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS last_reactivation_at NUMERIC DEFAULT 0;
ALTER TABLE "Users" ADD COLUMN IF NOT EXISTS reminders_opt_out BOOLEAN DEFAULT FALSE;

-- 3. RLS (если ещё не включён)
ALTER TABLE "Favorites" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "ApplicationTracker" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "UserProfiles" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "AlertSubscriptions" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "WebListings" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "UrlTokens" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "ListingHistory" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "PriceTrends" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "UserCities" ENABLE ROW LEVEL SECURITY;

-- 4. Политики (только если ещё не существуют)
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on Favorites' AND tablename = 'Favorites') THEN
    CREATE POLICY "Service role full access on Favorites" ON "Favorites" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on ApplicationTracker' AND tablename = 'ApplicationTracker') THEN
    CREATE POLICY "Service role full access on ApplicationTracker" ON "ApplicationTracker" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on UserProfiles' AND tablename = 'UserProfiles') THEN
    CREATE POLICY "Service role full access on UserProfiles" ON "UserProfiles" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on AlertSubscriptions' AND tablename = 'AlertSubscriptions') THEN
    CREATE POLICY "Service role full access on AlertSubscriptions" ON "AlertSubscriptions" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on WebListings' AND tablename = 'WebListings') THEN
    CREATE POLICY "Service role full access on WebListings" ON "WebListings" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on UrlTokens' AND tablename = 'UrlTokens') THEN
    CREATE POLICY "Service role full access on UrlTokens" ON "UrlTokens" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on ListingHistory' AND tablename = 'ListingHistory') THEN
    CREATE POLICY "Service role full access on ListingHistory" ON "ListingHistory" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on PriceTrends' AND tablename = 'PriceTrends') THEN
    CREATE POLICY "Service role full access on PriceTrends" ON "PriceTrends" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on UserCities' AND tablename = 'UserCities') THEN
    CREATE POLICY "Service role full access on UserCities" ON "UserCities" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

-- ══════════════════════════════════════════════════════════════
-- НОВЫЕ ТАБЛИЦЫ (миграция из локальных JSON)
-- ══════════════════════════════════════════════════════════════

-- Email subscribers
CREATE TABLE IF NOT EXISTS "EmailSubscribers" (
  id SERIAL PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  user_id TEXT DEFAULT '',
  active BOOLEAN DEFAULT TRUE,
  created_at TIMESTAMPTZ DEFAULT NOW()
);
ALTER TABLE "EmailSubscribers" ENABLE ROW LEVEL SECURITY;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on EmailSubscribers' AND tablename = 'EmailSubscribers') THEN
    CREATE POLICY "Service role full access on EmailSubscribers" ON "EmailSubscribers" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

-- Posted listings (для дедупликации постов в канал)
CREATE TABLE IF NOT EXISTS "PostedListings" (
  id SERIAL PRIMARY KEY,
  url TEXT UNIQUE NOT NULL,
  title TEXT DEFAULT '',
  city TEXT DEFAULT '',
  posted_at TIMESTAMPTZ DEFAULT NOW()
);
ALTER TABLE "PostedListings" ENABLE ROW LEVEL SECURITY;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on PostedListings' AND tablename = 'PostedListings') THEN
    CREATE POLICY "Service role full access on PostedListings" ON "PostedListings" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

-- Referral events (лог реферальных событий)
CREATE TABLE IF NOT EXISTS "ReferralEvents" (
  id SERIAL PRIMARY KEY,
  event_type TEXT NOT NULL,
  user_id TEXT NOT NULL,
  extra JSONB DEFAULT '{}',
  created_at TIMESTAMPTZ DEFAULT NOW()
);
ALTER TABLE "ReferralEvents" ENABLE ROW LEVEL SECURITY;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on ReferralEvents' AND tablename = 'ReferralEvents') THEN
    CREATE POLICY "Service role full access on ReferralEvents" ON "ReferralEvents" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

-- PendingListings (для daily_poster)
CREATE TABLE IF NOT EXISTS "PendingListings" (
  id SERIAL PRIMARY KEY,
  short_id TEXT UNIQUE NOT NULL,
  url TEXT NOT NULL,
  title TEXT DEFAULT '',
  created_at TIMESTAMPTZ DEFAULT NOW()
);
ALTER TABLE "PendingListings" ENABLE ROW LEVEL SECURITY;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on PendingListings' AND tablename = 'PendingListings') THEN
    CREATE POLICY "Service role full access on PendingListings" ON "PendingListings" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;

-- UserChecks (журнал проверок для конверсии по источникам)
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
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname = 'Service role full access on UserChecks' AND tablename = 'UserChecks') THEN
    CREATE POLICY "Service role full access on UserChecks" ON "UserChecks" FOR ALL USING (auth.role() = 'service_role');
  END IF;
END $$;
