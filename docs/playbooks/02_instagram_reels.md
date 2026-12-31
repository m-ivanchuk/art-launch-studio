# 02. Instagram Reels — Полный автопилот (через Meta + полку R2)

> Главный секрет для художников-одиночек: тебе **НЕ нужно** проходить страшную корпоративную проверку Meta App Review, если приложение остаётся в режиме **Development Mode** и постит только в **твой собственный** аккаунт!

## Карточка площадки (за 10 секунд)

| Параметр | Значение |
|---|---|
| **Бюджет** | **\$0** |
| **Режим** | **100% автопилот** (ежедневный робот) *или* ручной запасной планировщик на 30 дней |
| **Наш статус в Art Project** | ✅ Ключи и настройки готовы *(в `.env`)* |
| **Нужна ли облачная полка R2?** | **Да!** Без публичной HTTPS-ссылки Instagram видео не заберёт |
| **Главные лимиты** | Подпись `≤ 2 200` симв. *(у нас всё `≤ 275`!)*, видео 9:16 |
| **Руками после настройки** | **~2 минуты раз в 50 дней** (продлить ключик по напоминанию Telegram) |

---

## Шаг 1. Переводим аккаунт в Business и дружим с Facebook (~5 мин)

1. В приложении Instagram зайди в профиль (например, `@myartproject`):
   - **Settings → Account type and tools → Switch to professional account → выбери `Business`** *(именно Business, а не Creator — у Business стабильнее работает автоматический постинг!)*.
2. Создай простую **Facebook Page** с названием проекта (например, `Art Launch Studio` — на ней не нужно ничего постить, она просто «мостик» для Meta).
3. Свяжи Instagram со страницей Facebook: в Instagram **Settings → Sharing / Linked Accounts** (или в настройках Facebook Page → **Linked Accounts → Instagram**).

---

## Шаг 2. Создаём личное приложение в Meta и получаем 60-дневный ключ (~15 мин)

Не пугайся интерфейса Meta Developers — он немного занудный, но мы делаем это один раз на проект.

1. Открой [developers.facebook.com](https://developers.facebook.com/) → **My Apps → Create App**.
2. Выбери тип **Other → Business** (или *Manage messaging & content on Instagram*), назови `Art Project Publisher`.
3. Добавь внутрь продукт **Instagram** (Instagram Graph API).
   - **Оставь приложение в режиме `Development Mode`!** Не нажимай «Go Live» — для личного аккаунта, где ты админ, App Review не нужен.
4. Запомни (в настройках приложения **App settings → Basic**) `META_APP_ID` и `META_APP_SECRET` — пригодятся для продления ключика.
5. Открой [Graph API Explorer](https://developers.facebook.com/tools/explorer/):
   - Справа сверху выбери своё приложение `Art Project Publisher`.
   - Нажми **Generate Access Token** и отметь галочки:
     - `instagram_basic` *(или `instagram_business_basic`)*
     - `instagram_content_publish` *(или `instagram_business_content_publish`)*
     - `pages_show_list`
     - `pages_read_engagement`
   - В окне авторизации отметь свою Facebook Page и связанный `@myartproject`.
6. **Узнаём свой `IG_USER_ID`:**
   - В строке запроса Explorer введи `GET /me/accounts` → нажми Submit → найди свой `page_id`.
   - Затем введи `GET /{page_id}?fields=instagram_business_account` → скопируй длинное число `id` — это твой **`IG_USER_ID`**.
7. **Превращаем одночасовой ключик в 60-дневный:**
   - Положи `META_APP_ID` и `META_APP_SECRET` в локальный `.env`.
   - Скопируй свежий короткий токен из Graph API Explorer и запусти в Терминале:
     ```bash
     python3 scripts/refresh_meta_tokens.py --exchange-ig СЮДА_КОРОТКИЙ_ТОКЕН
     ```
   - Скрипт сам обменяет его и выдаст готовые `IG_ACCESS_TOKEN` (живёт ~60 дней!) и `IG_TOKEN_ISSUED_AT`.

---

## Шаг 3. Кладём ключики в сейф GitHub

Убедись, что твоя полка **Cloudflare R2** уже настроена и видео туда залиты ([см. гайд 00](00_core_infra_github_r2_telegram.md)).

В GitHub → **Settings → Secrets and variables → Actions**:
- **Secrets:**
  - `IG_USER_ID` = твоё число
  - `IG_ACCESS_TOKEN` = 60-дневный ключик
- **Variables:**
  - `IG_TOKEN_ISSUED_AT` = дата выдачи в формате `2026-12-23` *(чтобы Telegram-бот предупредил за 10 дней до конца!)*
  - `IG_SHARE_TO_FEED` = `true` *(показывать ли Reel в основной сетке профиля; ставь `false`, если хочешь оставить сетку нетронутой)*

**Проверка:** запусти `Actions → Daily Publish & Buffer Sync → Run workflow` (`only_platforms = instagram`, `dry_run = true`) — должна загореться зелёная галочка ✅.

---

## Шаг 4. Жизнь после запуска

- **Каждый день в `16:17 UTC`:** робот берёт ссылку на сегодняшний ролик из R2, передаёт в Instagram, ждёт пока тот обработает видео, публикует Reel и кидает ссылку в Telegram.
- **Раз в ~50 дней** (когда Telegram-бот вежливо напомнит):
  1. Заходишь в [Graph API Explorer](https://developers.facebook.com/tools/explorer/), нажимаешь **Generate Access Token**.
  2. Прогоняешь `python3 scripts/refresh_meta_tokens.py --exchange-ig НОВЫЙ_ТОКЕН`.
  3. Обновляешь `IG_ACCESS_TOKEN` и дату `IG_TOKEN_ISSUED_AT` в GitHub. *Всё, ещё 60 дней спокойствия!*

### 🛟 Запасной план (вообще без API!)
Если вдруг ключик протух в отпуске, у Meta есть бесплатный веб-планировщик **Meta Business Suite** (`business.facebook.com`) — там можно вручную запланировать Reels **до 30 дней вперёд**.

---

## ⚠️ Где можно споткнуться (грабли 2026)

1. **Аккаунт остался Personal или Creator вместо Business** → Meta может капризничать и не отдавать `instagram_business_account`.
2. **Ссылка R2 с `/` в конце или закрытая** → Instagram скажет «не могу скачать видео». Проверяй `R2_PUBLIC_BASE_URL` без косой черты и тестируй ссылку в режиме инкогнито браузера.
3. **Забыли обновить дату `IG_TOKEN_ISSUED_AT`** → бот не напомнит вовремя, и на 61-й день пост молча упадёт.
4. **Неправильная кнопка в Meta:** если нажмёшь «Go Live», Meta начнёт требовать App Review, видео и юриста. Сидим тихо в **Development Mode**!

---

## Чеклист для нового арт-проекта
- [ ] Instagram переведён в **Business** и связан с Facebook Page
- [ ] В Meta Developers создано приложение (**Development Mode!**)
- [ ] Получен `IG_USER_ID` и обменян 60-дневный `IG_ACCESS_TOKEN`
- [ ] Видео залиты в R2 и открываются по ссылке в браузере
- [ ] Ключики и `IG_TOKEN_ISSUED_AT` добавлены в GitHub
- [ ] Сделан пробный `dry_run = true`
