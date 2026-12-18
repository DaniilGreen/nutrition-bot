"""Entrypoint бота (aiogram, long-polling) + фоновая задача напоминаний."""
from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramServerError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, GetUpdates

from app.bot.handlers import router
from app.bot.menu import setup_bot_commands, setup_miniapp_button
from app.bot.middlewares import ServicesMiddleware, WidgetQueryMiddleware
from app.bot.relay import relay_loop
from app.bot.reminders import run_reminder_loop
from app.config import get_settings
from app.container import Container, check_provider
from app.infrastructure.nlu.warm import run_warm_loop
from app.infrastructure.products.seed import seed_curated
from app.logging import setup_logging

_BG: set[asyncio.Task[None]] = set()  # держим ссылки на фоновые задачи, иначе их соберёт GC


async def ack_in_background(make_request: Any, bot: Bot, method: Any) -> Any:
    """Ответ на тап уходит фоном (NFR-2, D-102): хендлер не ждёт ~0,3 с, пока погаснет кружок.
    Сбой («query is too old») — в лог: записи он не отменяет и ошибкой человеку не нужен."""
    if not isinstance(method, AnswerCallbackQuery):
        return await make_request(bot, method)

    async def send() -> None:
        try:
            await make_request(bot, method)
        except Exception as exc:  # noqa: BLE001 — кружок погаснет сам
            logging.getLogger(__name__).warning("ответ на тап не ушёл: %s", exc)

    task = asyncio.create_task(send())
    _BG.add(task)
    task.add_done_callback(_BG.discard)
    return True


WARM_CONNECTIONS = 3  # одновременно на тап: ответ, «отправляет фото…» или удаление, карточка


async def keep_connections(bot: Bot) -> None:
    """Раз в минуту — три параллельных пустых запроса: столько соединений всегда открыто (D-102).
    В простое оставалось одно, его занимает приём апдейтов, и каждый тап открывал новое: фото
    92 КБ — 1,7 с вместо 0,4–0,9 (замер 16.12.2026)."""
    while True:
        await asyncio.gather(
            *(bot.get_me(request_timeout=15) for _ in range(WARM_CONNECTIONS)),
            return_exceptions=True,
        )
        await asyncio.sleep(60)


async def retry_once(make_request: Any, bot: Bot, method: Any) -> Any:
    """Один повтор при быстром сбое сети (NFR-4, AC-311): обрыв, DNS, 5xx. Таймаут не повторяем —
    сообщение могло уйти, будет дубль; у `getUpdates` свои повторы в aiogram."""
    try:
        return await make_request(bot, method)
    except (TelegramNetworkError, TelegramServerError) as exc:
        if isinstance(method, GetUpdates) or isinstance(exc.__cause__, TimeoutError):
            raise
        logging.getLogger(__name__).warning("Telegram: %s — повторяю", exc)
        await asyncio.sleep(1)
        return await make_request(bot, method)


def telegram_session() -> AiohttpSession:
    """Соединение с api.telegram.org держим 10 мин, а не 15 с (умолчание aiohttp). Малинка во
    Вьетнаме, Bot API в Амстердаме: новое соединение — ~1 с на TCP+TLS, фото 128 КБ по тёплому —
    0,3 с (замер 14.12.2026). Telegram держит простой ≥ 2 мин; закроет раньше — aiohttp увидит
    закрытие и подключится заново. ponytail: приватный `_connector_init` — параметра keepalive
    у aiogram нет; сменится внутренность aiogram — упадёт `test_telegram_session`."""
    session = AiohttpSession()
    session._connector_init["keepalive_timeout"] = 600
    session.middleware(ack_in_background)  # снаружи: повтор — внутри фоновой задачи
    session.middleware(retry_once)
    return session


async def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN не задан")

    container = Container.create(settings)
    try:
        await check_provider(settings)
    except Exception:
        # AC-264: без polling деплой краснеет — чинить ключ/модель, а не ловить «недоступна».
        logging.getLogger(__name__).exception(
            "провайдер модели не принял ключ или модель — бот не стартует"
        )
        await container.db.dispose()
        raise SystemExit(1) from None
    bot = Bot(
        token=settings.bot_token,
        session=telegram_session(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp["container"] = container  # error-handler шлёт владельцу алерт о балансе (NFR-4)
    middleware = ServicesMiddleware(container)
    dp.message.middleware(middleware)
    dp.callback_query.middleware(middleware)
    # FR-49, D-45: апдейт 10.4 `widget_query` aiogram не знает — перехват до разбора типа.
    dp.update.outer_middleware(WidgetQueryMiddleware(container))
    dp.include_router(router)

    await setup_bot_commands(bot)
    await setup_miniapp_button(bot, settings.miniapp_url)
    await seed_curated(container.db.session_factory)

    tasks: list[asyncio.Task[None]] = [asyncio.create_task(keep_connections(bot))]
    # FR-52: фразы с малинки — как сообщения владельца, через этот же диспетчер.
    tasks.append(asyncio.create_task(relay_loop(bot, dp)))
    if hasattr(container.nlu, "warm"):  # кэш с TTL есть только у Claude (D-99)
        tasks.append(asyncio.create_task(
            run_warm_loop(container.nlu, container.db.session_factory)
        ))
    if settings.reminder_enabled:
        tasks.append(asyncio.create_task(
            run_reminder_loop(
                bot, container, hour=settings.reminder_hour, minute=settings.reminder_minute
            )
        ))

    try:
        # allowed_updates явно: по умолчанию aiogram просит только типы своих хендлеров, и
        # Telegram не прислал бы `widget_query` вовсе (FR-49).
        await dp.start_polling(
            bot, allowed_updates=[*dp.resolve_used_update_types(), "widget_query"]
        )
    finally:
        for task in tasks:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await container.db.dispose()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
