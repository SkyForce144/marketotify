# Отчёт об исследовании существующих решений

Дата проверки: 27.12.2026. Изучались репозитории и документация, код не копировался целиком; протоколы перепроверялись по исходникам и документации.

## FunPayCardinal (sidor0912/FunPayCardinal) и FunPayAPI (LIMBODS/FunPayAPI)

- Авторизация: cookie `golden_key` авторизованного аккаунта. Дополнительно клиенты обновляют `PHPSESSID`, читая главную страницу `https://funpay.com`: из `body[data-app-data]` берутся `userId` и `csrf-token`, имя — из `.user-link-name`.
- События: `POST https://funpay.com/runner/` с form-полями `objects` (JSON), `request=false`, `csrf_token`. Объекты `chat_bookmarks` и `orders_counters` содержат `tag` для инкрементального опроса: сервер возвращает только изменившиеся данные либо все закладки при несовпадении тега.
- Список чатов приходит HTML-фрагментом: `a.contact-item[data-id]`, внутри `.media-user-name`, `.contact-item-message`, `.contact-item-time`, класс `unread`.
- История чата: runner-объекты `type=chat_node` с `data={node,last_message,content}`; ответ `data.messages[]` — `{id, author, html}`. В HTML: `.media-user-name a`, `.message-text`, `a.chat-img-link`.
- Ссылка на чат: `https://funpay.com/chat/?node=<chat_id>` (подтверждено в FunPayCardinal `chat_link` и парсерах FunPayHub).
- Ограничения/риски: это неофициальный веб-протокол (не публичный API FunPay). Может меняться без анонсов; возможны 403 при недействительном `golden_key`, 429 при частых запросах. FunPayAPI распространяется под GPL-3.0, поэтому в этой программе протокол реализован самостоятельно на базе изученного контракта, код библиотеки не копировался.
- Вывод для реализации: тот же механизм (bookmarks → изменённые чаты → история), собственная реализация на httpx + BeautifulSoup, опрос по умолчанию 3 сек с backoff при 429/ошибках, baseline при первом запуске.

## PlayerOK Universal (alleexxeeyy/playerok-universal), PlayerokAPI и playerok-api

- Официальный путь: GraphQL API v2 `https://public-api.playerok.com/v2/graphql`, авторизация `Authorization: Bearer <API-ключ>`. Ключ выпускается в `playerok.com/api-keys` (формат `plk_...`, показывается один раз; по README Universal с 2027 года боты пускаются только по ключу).
- Запросы: `viewer { id username unreadChatsCounter }`; `chats(pagination, filter)` с `edges/node/pageInfo/totalCount` (поля узла: `id`, `type`, `status`, `unreadMessagesCounter`, `participants`, `lastMessage`, `deals`); `chatMessages(pagination, filter:{chatId})` с полями сообщения `id/text/createdAt/event/user/images/file/deal/item`.
- Ссылка на чат: `https://playerok.com/chats/<chat_id>` (подтверждено моделями Chat.url в открытых клиентах).
- События: Universal использует WebSocket-подписки `chatUpdated`/`chatMessageCreated` (graphql-transport-ws), но прямо отмечает: по API-ключу WS подключается, но события может не присылать — поэтому сообщения добираются опросом списка чатов и истории. Для надёжности в этой программе выбран опрос: список чатов → изменившийся `lastMessage` → история чата, с дедупом по message id и курсорами в SQLite.
- Системные сообщения площадки имеют поле `event` и/или текст вида `{{ITEM_PAID}}` — такие события не являются сообщениями покупателя и не уведомляются.
- Лицензия Universal — MIT; в этой программе GraphQL-запросы написаны заново в минимальном объёме (полный вариант + fallback-варианты при изменении схемы).

## Telegram Bot API

- Используется официальный Bot API напрямую по HTTPS: `getMe`, `getUpdates` (long polling, `allowed_updates=["message","callback_query"]`), `sendMessage` (с `inline_keyboard` URL-кнопкой «Открыть чат»), `answerCallbackQuery`.
- `429` обрабатывается с `parameters.retry_after`.
- Прямой клиент на httpx выбран вместо aiogram из-за меньшего количества зависимостей (важно для Termux и слабых VPS) при сохранении всех требуемых команд и меню.

## Принятые архитектурные решения

1. Только чтение площадок: отправка сообщений покупателям, изменение товаров/заказов/настроек не реализованы.
2. SQLite (WAL) хранит: seen_events (дедуп по marketplace+account+chat+message id), outbox-очередь отправок, курсоры чатов и baseline, health, ошибки, offset Telegram.
3. Неопределённый результат отправки в Telegram (таймаут после запроса) помечается `unknown` и не повторяется автоматически — приоритет у отсутствия дублей.
4. Коннекторы независимы: ошибка/пауза одного не останавливает другой; watchdog и heartbeat в health-таблице; восстановление соединения уведомляется только при переходе error→ok.
5. Секреты только в `.env` (вне репозитория), в логах/ошибках маскируются.
