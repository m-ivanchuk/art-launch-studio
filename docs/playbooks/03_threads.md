# 03. Threads — Полный автопилот (ключик продлевается сам!)

> Самая приятная площадка из семьи Meta: работает на той же облачной полке R2, что и Instagram, **не требует App Review**, а её 60-дневный ключик умеет **автоматически продлеваться одной командой**.

## Карточка площадки (за 10 секунд)

| Параметр | Значение |
|---|---|
| **Бюджет** | **\$0** |
| **Режим** | **100% автопилот** (ежедневный робот) |
| **Наш статус в Art Project** | ✅ Настроено и ключи уже в `.env` |
| **Нужна ли облачная полка R2?** | **Да!** (та же самая полка, что для Instagram — ничего догружать не нужно) |
| **Главные лимиты** | Текст `≤ 500` симв. *(у нас всё `≤ 275`!)*, видео до 5 мин / 1 ГБ, до 250 постов/сутки |
| **Руками после настройки** | **0 мин/нед** (продлевается одной командой `refresh_meta_tokens.py`) |

---

## Шаг 1. Профиль (2 минуты)

1. Открой приложение Threads и войди через свой Instagram (например, `@myartproject`).
2. Аватар, имя и Bio подтянутся сами!

---

## Шаг 2. Добавляем приложение Threads API (~10 мин)

1. Зайди в [developers.facebook.com](https://developers.facebook.com/) (в то же Meta-приложение или создай отдельное со сценарием **`Access the Threads API`**).
2. **🚨 Главный секрет (чтобы не проходить App Review):**
   - Внутри настроек **Threads API → Settings** добавь свой аккаунт `@myartproject` в список **Threads Testers**.
   - Открой сам **Threads** (в приложении или на сайте) → **Settings → Account → Website permissions → Tester Invitations** → нажми **Accept (Принять)**.
   - *Пока не нажмёшь Accept, Meta не даст тебе выдать ключик!*
3. В разделе прав отметь галочки:
   - `threads_basic`
   - `threads_content_publish`
4. Нажми кнопку генерации токена / пройди OAuth → получи **`THREADS_USER_ID`** и 60-дневный **`THREADS_ACCESS_TOKEN`**.

---

## Шаг 3. Кладём ключики в сейф GitHub

В GitHub → **Settings → Secrets and variables → Actions**:
- **Secrets:**
  - `THREADS_USER_ID` = твой ID
  - `THREADS_ACCESS_TOKEN` = 60-дневный ключик
- **Variables:**
  - `THREADS_TOKEN_ISSUED_AT` = дата выдачи `YYYY-MM-DD` *(например, `2026-12-23`)*

**Проверка:** запусти `Actions → Daily Publish & Buffer Sync → Run workflow` (`only_platforms = threads`, `dry_run = true`) → зелёная галочка ✅.

---

## Шаг 4. Жизнь после запуска

- **Каждый день в `16:17 UTC`:** робот берёт ту же ссылку на видео из R2, загружает ролик в Threads с подписью и отправляет ссылку тебе в Telegram.
- **Продление ключика раз в ~50 дней (10 секунд!):** не нужно лезть ни в какие браузеры — просто запусти в Терминале:
  ```bash
  python3 scripts/refresh_meta_tokens.py --refresh-threads
  ```
  и обнови `THREADS_ACCESS_TOKEN` и `THREADS_TOKEN_ISSUED_AT` в GitHub!
  *(А чтобы проверить здоровье обоих Meta-ключиков в любой момент: `python3 scripts/refresh_meta_tokens.py --check`.)*

---

## ⚠️ Где можно споткнуться (грабли 2026)

1. **Забыли нажать `Accept` в приглашении Tester** внутри самого приложения Threads → самая частая причина ошибки при получении токена.
2. **Пытаешься обновить токен, которому меньше 24 часов** → Meta не даст (`refresh_access_token` работает только когда токену > 1 дня и он ещё не протух).
3. **Нет публичной ссылки R2** → без неё Threads не сможет забрать видео (см. [гайд 00](00_core_infra_github_r2_telegram.md)).

---

## Чеклист для нового арт-проекта
- [ ] Профиль Threads создан через Instagram
- [ ] В Meta Developers включён сценарий **Access the Threads API**
- [ ] Аккаунт добавлен в **Threads Testers**, приглашение принято в приложении (`Tester Invitations → Accept`)
- [ ] `THREADS_USER_ID`, `THREADS_ACCESS_TOKEN` и `THREADS_TOKEN_ISSUED_AT` лежат в GitHub
- [ ] Прошла зелёная репетиция `dry_run = true`
