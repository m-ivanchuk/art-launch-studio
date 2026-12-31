# Art Launch Studio

Чистый, многоразовый шаблон-комбайн для запуска любых визуальных и анимационных серий за **\$0** (YouTube Shorts, Instagram Reels, Threads, Bluesky, Pinterest, TikTok).

В Git этого репозитория **нет данных ни одного конкретного проекта** — весь контент, списки, рендеры и логи каждого нового проекта живут строго внутри одной изолированной папки **`projects/<slug>/`**.

## Быстрый старт (3 шага)

### 1. Создай папку нового проекта
```bash
python3 scripts/new_project.py my-series \
  --title "100 Days Around the World" \
  --handle "@myseries" \
  --days 100 \
  --start 2027-03-01 \
  --hashtags "#artproject,#illustration,#timelapse"
```

### 2. Запусти единую студию (Studio Hub)
```bash
python3 studio.py
```
Или дважды кликни **`Open Studio.command`** в Finder.

В хабе можно:
- переключаться между проектами и создавать новые (`+ Новый проект`);
- открывать все разделы из общего верхнего меню (`Hub`, `Review`, `План`, `Звук`, `16:9`, `Shorts`, `Компиляции`);
- открывать папки проекта в Finder в 1 клик;
- читать пошаговые плейбуки из `docs/playbooks/` прямо внутри окна.

### 3. Наполни проект и запусти
1. Положи исходники в `projects/<slug>/sources/`.
2. Собери рабочие страницы и видеоформаты нужными скриптами (с `--project <slug>` или через активный проект).
3. Подключи площадки по инструкциям из `docs/playbooks/` (написаны максимально просто — «как для художников»).

## Структура репозитория

```text
art-launch-studio/
├── studio.py                 # Единая точка запуска Studio Hub
├── Open Studio.command       # Ярлык запуска двойным кликом (macOS)
├── .env.example              # Шаблон секретов (скопируй в .env)
├── .github/workflows/        # Универсальный автопилот (читает PROJECT_SLUG)
├── scripts/                  # Чистый движок (рендер, студия, автопилот)
│   ├── project_ctx.py        # Резолвер папок и настроек projects/<slug>/
│   ├── new_project.py        # Мастер создания нового проекта
│   ├── publish_daily.py      # Ежедневный публикатор и буфер-менеджер
│   └── publish_lib/          # Адаптеры соцсетей, R2 и Telegram
├── studio/                   # Универсальный UI (Hub, Sound, 16:9, общая навигация)
├── docs/playbooks/           # Пошаговые гайды по каждой площадке (00..08)
└── projects/
    ├── _template/            # Единственная папка, отслеживаемая в Git шаблона
    └── <slug>/               # Всё про конкретный проект (в .gitignore!)
        ├── project.json      # Название, хэндл, дата старта, дни, хештеги
        ├── sources/          # Исходники и проекты (.aep/.psd/.fla/экспорты)
        ├── media_1080/       # Эталонные квадратные лупы 1080×1080
        ├── raw_sounds/       # Сырой звук и библиотеки
        ├── assets/           # Сгенерированные SFX/музыка
        ├── luts/             # Локальные LUT (.cube)
        ├── data/             # Каталог, планы и publish_log.json
        ├── pages/            # Сгенерированные HTML (review.html, plan.html)
        ├── output/
        │   ├── shorts/       # 9:16 ролики + youtube_shorts.csv / tiktok.csv
        │   ├── square/       # 1:1 квадратные ролики с ватермаркой
        │   ├── widescreen_16x9/ # Full HD 1920×1080
        │   └── compilations/ # Еженедельные компиляции
        └── logs/             # Логи запусков автопилота
```

## Подключение автопилота (GitHub Actions) для своего проекта

Чтобы запустить автопилот для конкретного проекта `<slug>`:
1. Сделай **приватную** копию (форк / шаблон) этого репозитория.
2. В `.gitignore` раскомментируй блок `!projects/<slug>/...` — чтобы в Git попали **только** `project.json`, `data/publish_log.json`, `output/shorts/*.csv` и `logs/` (тяжёлые `.mp4` лежат в Cloudflare R2).
3. В GitHub → **Settings → Secrets and variables → Actions** добавь переменную `PROJECT_SLUG=<slug>` и ключи из `.env.example`.
4. Workflow `publish_daily.yml` начнёт работать сам каждый день за **\$0**.
