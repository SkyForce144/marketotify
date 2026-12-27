# Отчёт о тестировании MarketNotify

## Что выполнено

Автотесты на моках транспортных слоёв (httpx.MockTransport) — реальные аккаунты FunPay/PlayerOK и реальный Telegram-бот не использовались, так как учётные данные не передавались. Это честно отражено: «живое» подключение не имитируется.

```sh
pip install -r requirements-dev.txt
python -m pytest -q
# 22 passed
```

Дополнительно выполнены дымовые проверки CLI:
- `python -m marketotify --check-config --env .env.example` — корректно распознаёт пустой пример и перечисляет отсутствующие секреты.
- `python -m marketotify --once --env .env.example` (площадки выключены) — завершается без ошибок.

## Покрытие сценариев из задания

| Сценарий | Проверка |
|---|---|
| Новое сообщение FunPay | `test_funpay.py::test_connector_baseline_then_new_message` — baseline без уведомлений, затем 1 уведомление с собеседником/текстом/ссылкой чата |
| Новое сообщение PlayerOK | `test_playerok.py::test_connector_baseline_then_new_and_system` — включая название товара и номер сделки |
| Оба коннектора независимо | отдельные коннекторы/курсоры/health; ошибка авторизации одного не влияет на цикл другого (архитектура + тесты AuthError по каждой площадке) |
| Несколько сообщений одного покупателя | последовательные poll с новыми id дают отдельные уведомления, без дублей (`poll_once()` повторно = 0) |
| Несколько покупателей / разные чаты | FunPay-тест с двумя чатами (555/777), курсор на чат |
| Одинаковые тексты разных сообщений | дедуп по message_id, а не по тексту (`test_dedup_same_message`) |
| Свои исходящие сообщения | FunPay: author == account_id → mark_seen без уведомления; PlayerOK: `user.id == viewer.id` → пропуск |
| Системные сообщения | FunPay author=0; PlayerOK `event`/текст `{{...}}` → без уведомления |
| Перезапуск программы | `test_restart_persistence` — seen/курсор/outbox переживают переоткрытие БД |
| Истечение авторизации | AuthError → health=auth_failed + алерт в Telegram (код app.py), тесты AuthError обоих коннекторов |
| Недоступность Telegram | outbox retry с backoff; таймаут → статус `unknown` без автоматического повтора (`test_outbox_unknown_not_retried`) |
| Ограничение частоты (429) | Telegram 429 с retry_after (`test_rate_limit_parsed`); коннекторы: RateLimitError → адаптивная задержка |
| Восстановление очереди | очередь в SQLite, claim/reschedule/mark_sent (`test_db_and_flow.py`) |
| Пауза/возобновление | сообщения не отправляются при паузе, алерты — отправляются (`test_pause_skips_messages_but_not_alerts`); команды /pause /resume только админу |
| Доступ только разрешённым ID | `test_control_only_admin` |
| Безопасность данных | санитизация токенов/cookie/bearer/plk в логах и ошибках (`test_sanitize_and_mask`) |
| Формат и экранирование | HTML-экранирование, товар/заказ, обрезка по лимитам Telegram, UTC+5 |

## Аудит собственного кода: найденные и исправленные ошибки

1. **Самоблокировка SQLite**: `threading.Lock` вызывался повторно изнутри (`stats()`/`claim_due()` → `paused` → `get_meta`) — тесты зависали. Заменено на `RLock`.
2. **Неверное число параметров в SQL** `mark_sent` (лишний `None` при `last_error=NULL`) — падало на отправке. Исправлено, покрыто тестами отправки и рестарта.
3. **Запуск без установленного пакета**: `python -m marketotify` не находил модуль — в start.bat/start.sh/run-termux.sh добавлен `PYTHONPATH=src` (в Docker и systemd путь уже был задан).
4. **Некорректная строка в обработчике `/playerok`** (`await` на обычной строке) — исправлено.
5. **Выборка offset/limit в PlayerOK**: слои fallback history-запросов (`last`/`first`) и экономичный поиск позиции курсора вместо повторного `list.index`.

## Что НЕ проверено (требует ваших данных)

- Реальное получение сообщений с ваших аккаунтов FunPay (`golden_key`) и PlayerOK (`plk_…`).
- Реальная доставка в ваш Telegram (токен бота и chat_id).

Безопасный способ проверки после заполнения `.env` (секреты не печатаются):

```sh
python -m marketotify --check-config
python -m marketotify --check-auth     # FunPay/PlayerOK: OK + имя аккаунта
python -m marketotify --test-telegram  # тестовое сообщение придёт в Telegram
python -m marketotify --once           # один опрос + отправка очереди
./start.sh                             # круглосуточный сервис
```

Известные ограничения живого протокола — см. раздел «Известные ограничения» в README.md и RESEARCH.md.
