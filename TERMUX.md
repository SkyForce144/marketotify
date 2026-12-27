# MarketNotify на телефоне с Termux (личный «VPS»)

Да, телефон с Termux можно использовать как круглосуточный сервер для MarketNotify: программе нужны только Python, SQLite и исходящий интернет. Публичный IP не требуется — все подключения исходящие (опрос площадок и Telegram long polling). Но у Android есть свои правила фоновой работы — их нужно настроить по шагам ниже.

## Что нужно от телефона

1. Постоянное питание: телефон подключён к зарядке. Учтите износ батареи при вечной зарядке на 100% (если прошивка умеет ограничивать заряд — включите лимит, например 80%).
2. Стабильный интернет (домашний Wi-Fi). Отключите «спящий режим Wi-Fi» в настройках Wi-Fi/батареи, иначе Android будет рвать соединение в фоне.
3. Разрешённая фоновая работа Termux:
   - Настройки Android → Приложения → Termux → Батарея → **Без ограничений**.
   - В Termux выполните `termux-wake-lock` (ставится скриптом запуска автоматически) — появится постоянное уведомление Termux, это нормально, не смахивайте его.
   - Для автозапуска после перезагрузки телефона установите **Termux:Boot** (из F-Droid) и создайте скрипт ниже.

## Установка (один раз)

В Termux выполните:

```sh
pkg update -y && pkg install -y git python
git clone https://github.com/<ВАШ_АККАУНТ>/marketotify.git
cd marketotify
bash install-termux.sh
```

Скрипт поставит зависимости и создаст `.env` из примера, если его ещё нет.

## Заполнение .env на телефоне

Откройте конфигурацию и впишите значения с вашего компьютера (не из GitHub — `.env` никогда не коммитится и не лежит в репозитории):

```sh
nano .env
```

Нужно:

```dotenv
TELEGRAM_BOT_TOKEN=8035781184:...
TELEGRAM_CHAT_ID=...
TELEGRAM_ADMIN_IDS=...        # ваш chat_id
FUNPAY_ENABLED=true
FUNPAY_GOLDEN_KEY=...
PLAYEROK_ENABLED=true
PLAYEROK_API_TOKEN=plk_...
```

(`TELEGRAM_CHAT_ID` и `ADMIN_IDS` на вашем ПК уже заполнены в `.env` — перепишите значения на телефон.)

Проверка перед долгой работой:

```sh
export PYTHONPATH="$PWD/src"
python -m marketotify --check-config
python -m marketotify --check-auth
python -m marketotify --test-telegram
```

## Запуск и автозапуск

Запуск вручную:

```sh
./run-termux.sh
```

Остановка: `Ctrl+C` в Termux.

Автозапуск после перезагрузки телефона (нужен Termux:Boot):

```sh
mkdir -p ~/.termux/boot
cat > ~/.termux/boot/marketotify <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
cd ~/marketotify
export PYTHONPATH="$PWD/src"
termux-wake-lock
python -m marketotify --env .env >> ~/marketotify/logs/termux.log 2>&1
EOF
chmod +x ~/.termux/boot/marketotify
```

## Обновление программы

```sh
cd ~/marketotify
git pull
# зависимости, если менялся requirements.txt:
pip install -r requirements.txt
```

## Важно: только один запущенный экземпляр

Нельзя одновременно запускать MarketNotify на ПК и на телефоне с одним токеном бота:

- Telegram отвечает `409 Conflict` на два одновременных getUpdates;
- обе копии будут уведомлять о каждом сообщении (базы SQLite у них разные, дедуп не общий).

Перед запуском на телефоне остановите сервис на ПК (закрыть окно/`Ctrl+C` на ПК), и наоборот. Это же относится к Botmother и любым другим программам с тем же токеном — у токена должен быть только один «хозяин» polling'а (webhook Botmother уже отключён).

## Ограничения телефона-сервера

- Android может всё равно убить Termux при сильной экономии батареи у отдельных производителей (Xiaomi/Huawei/Samsung) — отключите для Termux все оптимизации и «автозапуск запрещён»-списки.
- Термозащита и троттлинг при постоянной нагрузке: MarketNotify лёгкий, нагрев ожидается минимальный.
- При пропадании интернета программа сама восстановит опрос (backoff), сообщения не потеряются в пределах истории площадок.
- Для максимальной независимости от телефона предпочтителен дешёвый VPS (см. README), телефон — полноценная замена для одного аккаунта при стабильном питании и Wi-Fi.

## Диагностика на телефоне

```sh
tail -f logs/marketotify.log   # журнал (основная работа пишется в файл)
export PYTHONPATH="$PWD/src"
python -m marketotify --once   # один опрос площадок
```

Статус из Telegram: `/status`, `/funpay`, `/playerok`, `/errors`.
