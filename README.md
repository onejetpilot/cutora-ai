# Cutora AI

Cutora AI монтирует разговорные ролики. Он распознаёт речь локально, сокращает паузы, пересчитывает субтитры и экспортирует MP4. Один проект доступен из Telegram-бота и Mini App.

## Быстрый запуск

Нужны Python 3.12, FFmpeg и FFprobe версии 7.1 или новее из одной сборки с libass, libx264, AAC и drawtext. Для одинаковой типографики на всех машинах установите DejaVu Sans и DejaVu Serif. На Windows может потребоваться Microsoft Visual C++ Redistributable x64. Для первого запуска ASR нужны веса Faster-Whisper. Можно использовать заранее скачанный локальный каталог.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
ffmpeg -version
ffprobe -version
```

На Linux используйте `python3.12` и `.venv/bin/python`. Если FFmpeg и FFprobe вне PATH, задайте абсолютные пути в переменных окружения `FFMPEG` и `FFPROBE`.

### CLI

```powershell
python main.py --input video.mp4 --output result.mp4 --language auto --style glass --cut-mode smart --format 9:16 --subtitles true --plan-out edit.json
python main.py --input video.mp4 --output revision.mp4 --plan-in edit.json --style karaoke --accent "#68EFC3"
```

Чтобы восстановить фрагмент, добавьте `"restored": true` в соответствующий элемент `cuts` сохранённого JSON. Чтобы исправить текст, отредактируйте поля `words[].text`. Таймкоды исходника сохраняются. Паузы в режимах `light` и `smart` сокращаются только там, где тихий участок не пересекается с защитной зоной распознанных слов. `smart` дополнительно ищет уверенно распознанные изолированные междометия и повторные начала слов. `none` оставляет длительность с точностью до кадра и упаковки AAC.

### Студия в браузере

```powershell
$env:CUTORA_LOCAL_KEY = [Guid]::NewGuid().ToString("N")
$env:CUTORA_LOCAL_KEY
python -m uvicorn cutora.service:app --host 127.0.0.1 --port 8765
```

Откройте [локальную студию](http://127.0.0.1:8765) и введите выведенный ключ. Для единственной копии сервиса используется один процесс Uvicorn без `--reload` и без дополнительных воркеров. По умолчанию хранилище находится в `data/`.

### Telegram

Задайте переменные из [.env.example](.env.example) в окружении обоих процессов. `CUTORA_LOCAL_KEY` используется только при локальной работе на loopback. Для запуска в Telegram нужен публично доступный HTTPS-адрес Mini App и токен от BotFather. Укажите адрес меню бота в BotFather либо откройте приложение кнопкой из `/start`. Задайте лимит тела запроса на прокси и используйте отдельную непривилегированную среду для FFmpeg. При замене старого webhook сначала переведите бота на long polling.

```powershell
python -m uvicorn cutora.service:app --host 127.0.0.1 --port 8765
# Во втором терминале с теми же переменными
python -m cutora.bot
```

Бот принимает видео примерно до 20 МБ и открывает оформление для того же проекта. Mini App принимает один файл до 100 МиБ и 5 минут по умолчанию. В студии можно уменьшить фоновый шум, выровнять громкость и сохранить текущий кадр плеера как PNG. Готовый ролик доступен в приложении через защищённую ссылку, которую бот присылает в личный чат. Публичная раздача папки `data/` отключена.

Покупки по умолчанию выключены. При положительном `CUTORA_PACK_STARS` и заданном `CUTORA_SUPPORT` включаются счёт в Telegram Stars, кредиты и один пробный экспорт до 60 секунд со стилем Glass или Minimal. Цена экспорта в кредитах рассчитывается по длительности и формату и показывается перед запуском. Настройте собственную цену и проверьте процесс в тестовой среде Telegram до коммерческого запуска. `CUTORA_ADMIN_IDS` открывает агрегированную статистику указанным Telegram ID. [Telegram Bot API](https://core.telegram.org/bots/api) · [Telegram Mini Apps](https://core.telegram.org/bots/webapps) · [Telegram Stars](https://core.telegram.org/bots/payments-stars)

## Тесты

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
node --check cutora/static/studio.js
```

Для реального двуязычного прогона требуется Node.js и локальный синтезатор `text2wav`. Он используется только в тестах. Сгенерированные видео содержат синтетическую английскую и русскую речь, паузу и контрольный ролик с тишиной.

```powershell
npm install --prefix .tools text2wav@0.0.14
$env:PYTHONPATH = (Get-Location).Path
python tests/make_fixtures.py .tools/node_modules/text2wav .tools/fixtures
$env:CUTORA_E2E_FIXTURES = (Resolve-Path .tools/fixtures).Path
$env:CUTORA_MODEL = "base"   # либо путь к локальным весам
python -m unittest discover -s tests -v
```

Тесты оплаты имитируют события Telegram и не создают реальные платежи. Покрытие и незакрытые проверки описаны в [PROGRESS.md](PROGRESS.md).

## Документы

- [AGENTS.md](AGENTS.md) — инструкции для разработки.
- [ROADMAP.md](ROADMAP.md) — этапы и критерии завершения.
- [ARCHITECTURE.md](ARCHITECTURE.md) — модули, данные и границы текущего развёртывания.
- [DECISIONS.md](DECISIONS.md) — технические решения и причины выбора.
- [Техническое задание](TZ_AI_VIDEO_STUDIO.md) · [Дополнительные референсы](references/additional/VISUAL_REFERENCES.md)


