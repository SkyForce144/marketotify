# MarketNotify — уведомления FunPay и PlayerOK в Telegram

Автономный сервис на Python 3.11+ (asyncio, httpx, SQLite): круглосуточно отслеживает новые входящие сообщения на **FunPay** и **PlayerOK** и отправляет уведомления в ваш личный Telegram — с отправителем, полным текстом, временем, ссылкой на чат и кнопкой «Открыть чат».

Программа только **читает** сообщения площадок. Она не отправляет ответы покупателям и не меняет товары, цены, заказы, балансы и настройки аккаунтов.

## Быстрый старт

### 1. Создайте Telegram-бота

1. Откройте [@BotFather](https://t.me/BotFather) → `/newbot` → имя и username (заканчивается на `bot`).
2. Скопируйте токен вида `123456789:AA...`.
3. Напишите вашему боту любое сообщение (например, `привет`) — иначе бот не сможет вам писать.
4. Узнайте свой `chat_id`: откройте в браузере `https://api.telegram.org/bot<ВАШ_ТОКЕН>/getUpdates` и найдите `message.chat.id`. Это и есть ваш Telegram ID.

### 2. Заполните .env

Скопируйте `.env.example` в `.env` и впишите значения:

```dotenv
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=123456789
TELEGRAM_ADMIN_IDS=           # необязательно; пусто = только TELEGRAM_CHAT_ID

FUNPAY_ENABLED=true
FUNPAY_GOLDEN_KEY=...         # см. раздел FunPay ниже

PLAYEROK_ENABLED=true
PLAYEROK_API_TOKEN=plk_...    # см. раздел PlayerOK ниже

TIMEZONE_OFFSET_HOURS=5
```

### 3. Запуск

Windows (Python 3.11+ установлен, `python` в PATH):

```bat
start.bat
```

Проверка перед запуском (необязательные команды):

```bat
python -m marketotify --check-config
python -m marketotify --check-auth
python -m marketotify --test-telegram
```

Linux / VPS:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # заполните секреты
./start.sh             # скрипт сам выставляет PYTHONPATH=src
```

Сервис через systemd: скопируйте проект в `/opt/marketotify`, создайте venv, установите файл `deploy/marketotify.service`:

```sh
sudo cp deploy/marketotify.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now marketotify
sudo journalctl -u marketotify -f
```

Docker:

```sh
cp .env.example .env   # заполните
docker compose up -d --build
docker compose logs -f
```

### Termux (Android)

Поставьте Termux и (рекомендуется) Termux:Boot. Затем в Termux:

```sh
pkg install -y git
git clone <ваш-репозиторий> marketotify && cd marketotify
bash install-termux.sh   # поставит Python и зависимости, создаст .env
nano .env                # заполните секреты
./run-termux.sh
```

Нюансы Android: фоновые процессы могут останавливаться при сворачивании/экономии батареи — `run-termux.sh` берёт wake-lock (`termux-wake-lock`, нужен пакет `termux-api`), для автозапуска после перезагрузки телефона настройте Termux:Boot скриптом `~/.termux/boot/marketotify` с запуском `run-termux.sh`. Для круглосуточной работы надёжнее VPS.

## Подключение FunPay

Нужна cookie `golden_key` вашего авторизованного аккаунта (это не пароль):

1. Войдите на [funpay.com](https://funpay.com) в браузере под своим аккаунтом.
2. Откройте DevTools (F12) → вкладка **Application** (Chrome) / **Хранилище** (Firefox) → **Cookies** → `https://funpay.com`.
3. Скопируйте значение cookie `golden_key` в `FUNPAY_GOLDEN_KEY`.

Как это работает: программа опрашивает веб-интерфейс FunPay (`POST /runner/`, объекты `chat_bookmarks`/`chat_node`) — тот же механизм, что использует веб-сайт. Это неофициальный протокол: FunPay может его изменить. CAPTCHA/2FA не обходятся; при истечении cookie программа пришлёт в Telegram ошибку авторизации — обновите `FUNPAY_GOLDEN_KEY` в `.env` и выполните `/restart` в боте (или перезапустите сервис).

## Подключение PlayerOK

Нужен API-ключ площадки:

1. Войдите на [playerok.com](https://playerok.com) под своим аккаунтом.
2. Откройте [Страница API-ключей](https://playerok.com/api-keys), нажмите «Выпустить ключ», выберите срок действия.
3. Скопируйте ключ (начинается с `plk_`, показывается только один раз) в `PLAYEROK_API_TOKEN`.

Как это работает: официальный GraphQL API v2 (`https://public-api.playerok.com/v2/graphql`, Bearer-токен): `viewer`, `chats`, `chatMessages`. Программа опрашивает список чатов и историю изменившихся чатов с интервалами и обработкой 429, поэтому задержка обычно равна интервалу опроса (`PLAYEROK_POLL_INTERVAL`, по умолчанию 5 сек) + доставка в Telegram.

## Команды бота

Доступ — только у ID из `TELEGRAM_ADMIN_IDS` (или `TELEGRAM_CHAT_ID`).

| Команда | Что делает |
|---|---|
| `/start` | Главное меню с кнопками |
| `/status` | Состояние системы и модулей |
| `/funpay` | Статус подключения FunPay |
| `/playerok` | Статус подключения PlayerOK |
| `/test` | Тестовое уведомление |
| `/stats` | Статистика уведомлений |
| `/settings` | Текущие настройки (секреты скрыты) |
| `/pause` | Приостановить уведомления о сообщениях (очередь копится) |
| `/resume` | Возобновить уведомления |
| `/errors` | Последние ошибки |
| `/restart` | Переинициализировать подключения площадок без перезапуска сервиса |

Кнопки меню: Статус системы, FunPay, PlayerOK, Настройки, Статистика, Проверить уведомления, Перезапустить подключение.

## Как устроена надёжность

- **Дедуп:** каждое сообщение идентифицируется `marketplace + account + chat + message_id` и навсегда записывается в SQLite (`seen_events`). Перезапуск не вызывает повторных уведомлений.
- **Первый запуск — baseline:** существующая история помечается обработанной без уведомлений, чтобы не засыпать Telegram старыми сообщениями.
- **Очередь:** уведомления сначала пишутся в outbox (та же транзакция, что и seen). Если Telegram недоступен — повтор с экспоненциальной задержкой до `OUTBOX_MAX_ATTEMPTS`. Если ответ Telegram не получен (таймаут), запись помечается `unknown` и автоматически не повторяется: сообщение могло уже уйти, и повтор дал бы дубль.
- **Независимые модули:** сбой FunPay не останавливает PlayerOK и наоборот. Есть heartbeat (`health`), watchdog, backoff при сетевых ошибках и 429, уведомления об ошибках авторизации и о восстановлении связи.
- **Логи:** ротация 5×5 МБ в `logs/marketotify.log`; секреты в логах маскируются.

## Настройки (.env)

| Переменная | По умолчанию | Описание |
|---|---|---|
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | — | Бот и получатель |
| `TELEGRAM_ADMIN_IDS` | пусто (= chat_id) | Доп. администраторы через запятую |
| `FUNPAY_ENABLED` / `FUNPAY_GOLDEN_KEY` | `true` / — | Модуль FunPay и cookie |
| `FUNPAY_POLL_INTERVAL` | `3` | Интервал опроса FunPay, сек |
| `PLAYEROK_ENABLED` / `PLAYEROK_API_TOKEN` | `true` / — | Модуль PlayerOK и API-ключ |
| `PLAYEROK_POLL_INTERVAL` | `5` | Интервал опроса PlayerOK, сек |
| `PLAYEROK_PAGE_SIZE` | `24` | Чатов за один запрос PlayerOK |
| `TIMEZONE_OFFSET_HOURS` | `5` | Сдвиг времени в уведомлениях (UTC+5) |
| `DB_PATH` | `data/notify.db` | Путь к SQLite |
| `OUTBOX_MAX_ATTEMPTS` | `8` | Макс. попыток отправки в Telegram |
| `CATCH_UP_MAX_AGE` | `86400` | После простоя не уведомлять о сообщениях старше N сек (PlayerOK) |

## Диагностика

```sh
python -m marketotify --check-config   # конфигурация без секретов
python -m marketotify --check-auth     # проверка авторизации площадок
python -m marketotify --test-telegram  # тестовое сообщение в Telegram
python -m marketotify --once           # один опрос + отправка очереди
```

## Тесты

Модульные тесты на моках (реальные аккаунты не нужны):

```sh
pip install -r requirements-dev.txt
python -m pytest -q
```

Покрыто: дедуп и рестарт БД, baseline, пропуск своих/системных сообщений, catch-up, пауза, очередь и `unknown`, парсеры FunPay/PlayerOK по реальным форматам ответов, авторизация команд бота, 429 Telegram.

## Известные ограничения

1. **FunPay** — неофициальный веб-протокол runner: может меняться; для истории нужны отдельные запросы на изменившиеся чаты. Время у отдельных сообщений FunPay в истории не всегда передаётся — в уведомлении используется момент обнаружения (для новых сообщений это секунды после отправки покупателем).
2. **PlayerOK** — опрос вместо WebSocket: по API-ключу события WS площадка может не присылать (отмечено в Playerok Universal), поэтому задержка определяется интервалом опроса. После долгого простоя догоняются только сообщения, ещё присутствующие в последних страницах истории чатов.
3. Название товара/номер заказа выводятся, если площадка отдала их в сообщении (обычно для чатов сделок PlayerOK; для FunPay runner эти поля надёжно не предоставляет — ссылка на чат всегда есть).
4. Вложения добавляются в уведомление ссылками (до 3). Отдельная пересылка файлов в Telegram не выполняется.
5. Неопределённый результат отправки (`unknown`) виден в `/stats` и `/errors`, но автоматически не повторяется осознанно — проверьте Telegram вручную.
6. Android/Termux может останавливать фоновые процессы при жёсткой экономии батареи; для гарантированной работы 24/7 предпочтителен VPS.

## Структура проекта

```
src/marketotify/
  main.py            CLI (--check-config/--check-auth/--test-telegram/--once/сервис)
  app.py             Оркестрация: EventManager, outbox, коннекторы, watchdog
  config.py          Настройки из .env
  db.py              SQLite: seen/outbox/курсоры/health/ошибки
  models.py          События и ошибки коннекторов
  formatters.py      Формат уведомлений (HTML Telegram)
  telegram_client.py Прямой клиент Bot API (httpx)
  telegram_control.py Команды и меню бота
  connectors/
    funpay.py        FunPay runner/bookmarks/history (своя реализация протокола)
    playerok.py      PlayerOK GraphQL v2 (viewer/chats/chatMessages, fallback-запросы)
tests/               Pytest на моках httpx
deploy/              systemd-юнит
RESEARCH.md          Отчёт об исследовании FunPayCardinal/PlayerOK Universal/аналогов
```

## Безопасность

- Секреты только в `.env`; файл не в репозитории (см. `.gitignore`), в примере `.env.example` секретов нет.
- Токены, cookie и bearer-ключи маскируются в логах и ошибках.
- Управление ботом — только разрешённые Telegram ID.
- Перед публикацией зависимостей проверяйте их на уязвимости (например, `pip-audit`) и обновляйте по `requirements.txt`.

## Дополнительный канал Slack

Telegram продолжает работать отдельно, независимо от Slack. Включение Slack не требует
передачи Telegram-токена или ключей площадок в Slack.

1. Создайте **закрытый** Slack-канал, например `#zakupka-notify` (доступ только владельцу и нужному ассистенту).
2. Создайте Slack App в [API Slack](https://api.slack.com/apps), включите **Incoming Webhooks**,
   добавьте webhook именно в этот канал. Скопируйте URL в локальный `.env` бота, не публикуйте его.
3. Добавьте в `.env`:
   ```dotenv
   SLACK_ENABLED=true
   SLACK_WEBHOOK_URL=<секретный URL из Slack>
   SLACK_INCLUDE_MESSAGE_TEXT=false
   ```
   При необходимости зеркала текста покупателя поставьте `SLACK_INCLUDE_MESSAGE_TEXT=true`.
   По умолчанию передаются только площадка, ID события, время, товар/заказ (если известны),
   ссылка на чат; без логина, текста и вложений покупателя.
4. Остановите старый сервис, обновите файлы этой версии, выполните проверку:
   ```sh
   python -m marketotify --check-config
   python -m marketotify --test-slack
   ```
   В Linux/Termux без установки пакета задайте `PYTHONPATH=src` перед командами.
   Затем перезапустите сервис обычным способом (start.bat / run-termux.sh / systemd).

Slack использует отдельную SQLite-очередь: дедупликация с Telegram атомарна,
ошибка одного канала не блокирует другой. При HTTP 429 учитывается Retry-After,
при неоднозначной доставке повторы отключены; состояние видно в `/stats` и `/errors`.
Не запускайте два экземпляра с одной БД. Старые события при включении не рассылаются.

**Важное ограничение:** существующие коннекторы отслеживают новые сообщения, а не достоверно
оплаченные сделки. Slack-уведомление помечается `NEW_MESSAGE` и «Статус оплаты: не подтверждён».
Не начинайте закупку по тексту уведомления без проверки оплаченного статуса на площадке.
Для автоматической отправки отдельного `PAID_ORDER` потребуется проверенный источник
статусов заказов/сделок; не определяйте оплату по словам покупателя.
