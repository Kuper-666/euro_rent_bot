# ExpatRent Bot — Плейбук роста и продвижения

Все ссылки ниже используют first-touch атрибуцию (`source_tracking.py`), поэтому эффективность каждого канала автоматически видна в админ-команде `/sources` (запуски → первая проверка → конверсия %).

## 1. Трекинг-ссылки по каналам

| Канал | Ссылка |
|---|---|
| Лендинг (`/`) | `https://t.me/expat_rent_bot?start=landing` |
| Группа `ExpatRent Community` | `https://t.me/expat_rent_bot?start=group` |
| Telegram-чаты (общие) | `https://t.me/expat_rent_bot?start=tg_chats` |
| r/berlin | `https://t.me/expat_rent_bot?start=reddit_berlin` |
| r/germany / r/germany_housing | `https://t.me/expat_rent_bot?start=reddit_germany` |
| r/expats / r/IWantOut | `https://t.me/expat_rent_bot?start=reddit_expats` |
| Каталоги ботов / Product Hunt | `https://t.me/expat_rent_bot?start=producthunt` |
| YouTube / Reels / TikTok | `https://t.me/expat_rent_bot?start=video` |
| Партнёры / агентства | `https://t.me/expat_rent_bot?start=partner` |

> Для конкретного Telegram-чата заменяйте `tg_chats` на уникальную метку, например `tg_berlin_expats` (только `a-z0-9_-`).

## 2. Готовые тексты для продвижения

### Пост для Telegram-чатов экспатов (RU)
> Ребят, если кто-то сейчас ищет квартиру в Европе — сделали бесплатного AI-бота, который за 5 секунд разбирает объявления (ImmoScout24, WG-Gesucht, Immowelt, Idealista и др.):
> — считает реальную цену с Nebenkosten и залогом
> — подсвечивает признаки скама и скрытые условия
> — переводит на русский/украинский/английский
> — подсказывает, какие документы подготовить
>
> Можно просто кинуть ссылку, текст или скриншот. Первые 3 проверки бесплатно, без регистрации:
> https://t.me/expat_rent_bot?start=tg_chats

### Полезный комментарий для Reddit (EN, value-first, без спама)
> Quick tip if you're checking lots of listings: always separate *Kaltmiete* from *Nebenkosten* and watch out for anyone asking for a deposit before an in-person viewing (or via Western Union/Airbnb).
>
> If it helps, we built a small Telegram bot that parses/translates EU rental listings (or screenshots) and flags hidden fees & scam red flags in ~5 seconds — first 3 checks are free: https://t.me/expat_rent_bot?start=reddit_germany

### Закреплённый пост в `ExpatRent Community`
> 👋 Добро пожаловать в **ExpatRent Community**!
>
> Здесь мы помогаем экспатам находить жильё в Европе без скрытых платежей и мошенников.
> - Кидайте ссылку на объявление прямо в чат — бот предложит быстрый разбор в личке.
> - Или откройте бота напрямую (3 проверки бесплатно): https://t.me/expat_rent_bot?start=group
> - Пригласите друга по вашей ссылке из `/ref` — получите +1 бесплатную проверку за первую проверку друга.

### B2B-оффер для агентств / релокаторов
> Здравствуйте! Мы сделали AI-инструмент на базе ExpatRentBot для ускорения работы с европейскими объявлениями: разбор скрытых платежей, перевод, антифрод-проверка и генерация Mieterprofil PDF за секунды.
>
> Даём 14 дней бесплатного тест-драйва. Подробнее: https://euro-rent-bot.onrender.com/b2b

## 3. Еженедельный цикл кураторства (20 минут в неделю)

1. **Понедельник:** проверить `/sources` и `/stats` в боте — какой канал дал больше всего **первых проверок** (не просто запусков).
2. **Вт–Чт:** отработать 5–10 свежих веток из `reddit_monitor` (полезный ответ + аккуратная ссылка с `?start=reddit_<subname>`).
3. **Пятница:** опубликовать 1 разбор реального «скам vs нормального» объявления в `ExpatRent Community` и дружественных чатах (кейсы конвертят в 3–5× лучше прямой рекламы).
4. **Каждый день в 21:00 UTC:** автоматизация **Daily ExpatRent Bot Monitor** проверяет `/health`, webhook, утечки токена и прирост в Supabase.

## 4. Метрики, за которыми следим

- **Активация (`new → tried`):** цель ≥ 50% новых пользователей делают хотя бы 1 проверку.
- **Рефералы (`aha_moment_shown → referral_confirmed`):** отслеживать, сработало ли исправление триггеров после 1-й и 5-й проверок.
- **Монетизация (`exhausted_free → paying`):** проверять конверсию на тарифах `3€ / 3 проверки`, `9€ / 10 проверок`, `19€ / безлимит`.
- **Топ-источники в `/sources`:** масштабировать топ-2 канала с максимальной конверсией в первую проверку.

## 5. Следующие продуктовые рычаги (backlog)

1. Перевести лендинг `/` на английский (`/en`) для захвата международного трафика с Reddit и Product Hunt.
2. Перенести счётчики из эфемерного `metrics_events.jsonl` в таблицу Supabase `MetricsEvents`, чтобы не терять суточную статистику при деплоях Render.
3. Добавить еженедельный автопостинг «разбора недели» (анонимизированный пример объявления с оценкой риска и кнопкой «Проверить своё»).
4. Настроить крон/внешний uptime-мониторинг (например, UptimeRobot на `/health`), чтобы Render Free-план не засыпал и не давал кратковременных `503`.
