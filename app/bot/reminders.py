"""Вечерние напоминания: фоновая asyncio-задача шлёт сводку дня и, раз в месяц,
напоминание о замере состава.

Дедуп итога — по локальной дате в памяти процесса (для 2 пользователей и одного
инстанса достаточно; при горизонтальном масштабировании вынести в Redis/БД).
Дедуп напоминания о замере — в БД (`users.scan_nudged_at`): оно редкое, а деплой
перезапускает бота по нескольку раз в день, и память процесса его задублировала
бы (MA-INV-63).
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from datetime import date, datetime
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.types import BufferedInputFile, InputRichMessage

from app.application.body_scans import FRESH_DAYS
from app.bot import shots
from app.bot.ui import gather, screens
from app.bot.widgets import evening, live
from app.container import Container
from app.domain.prefs import day_start
from app.domain.timeframe import local_date, reminder_due


def _local_date(moment: datetime | None, tzname: str) -> date | None:
    """Когда напоминали — по местному календарю человека, а не по UTC."""
    return None if moment is None else moment.astimezone(ZoneInfo(tzname)).date()

logger = logging.getLogger(__name__)


async def run_reminder_loop(
    bot: Bot,
    container: Container,
    *,
    hour: int = 23,
    minute: int = 59,
    interval_sec: int = 60,  # окно до полуночи — минута; 10-минутный тик промахнётся
) -> None:
    sent: dict[int, date] = {}
    while True:
        try:
            await _tick(bot, container, hour, minute, sent)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("reminder tick failed")
        await asyncio.sleep(interval_sec)


NUDGE_HOUR = 20     # вечер, а не утро: замер делают натощак, нужно время спланировать


async def _nudge(bot: Bot, container: Container, session: object, user: object) -> None:
    """Раз в месяц — «пора на замер» (§6.24). Молчим, если замеров нет вовсе."""
    scans = container.body_scans_for(session)
    last = await scans.nudge_due(user)
    if last is None:
        return
    days = (container.clock() - last.measured_at).days
    local = last.measured_at.astimezone(ZoneInfo(user.timezone))
    why = ("Цели уже считаются по формуле, а не по твоему составу тела."
           if days > FRESH_DAYS else
           "Обмен и белок считаются от безжировой массы, а за месяц она сдвигается.")
    with suppress(Exception):
        await bot.send_message(
            chat_id=user.telegram_id,
            text=(f"📋 <b>Пора на замер</b>\n\n"
                  f"Последний бланк InBody — {local:%d.%m}, {days} дн. назад. {why}\n\n"
                  "Сходи утром, натощак, без тренировки накануне, и пришли бланк фото — "
                  "прочитаю."),
            parse_mode="HTML",
        )
        await scans.mark_nudged(user)


async def _tick(
    bot: Bot, container: Container, hour: int, minute: int, sent: dict[int, date]
) -> None:
    async with container.db.session_factory() as session:
        assistant, users = container.assistant_for(session)
        now = container.clock()
        for user in await users.list_active():
            # Напоминание о замере — своя ветка: она не зависит от того, писал ли
            # человек сегодня в дневник, и уходит раньше вечернего итога.
            nudge_due_now, _ = reminder_due(
                now, user.timezone, NUDGE_HOUR, _local_date(user.scan_nudged_at, user.timezone)
            )
            if nudge_due_now:
                await _nudge(bot, container, session, user)
            due, today = reminder_due(
                now, user.timezone, hour, sent.get(user.telegram_id), minute
            )
            if not due:
                continue
            ctx = await gather(assistant, user, container.body_scans_for(session))
            if ctx.today.meals_count == 0:
                continue  # нечего подытоживать — не дёргаем
            sent[user.telegram_id] = today
            # FR-49.6: с флагом — виджетом с «✅ Всё записал»; не вышло — rich, как раньше.
            if live.enabled(user) and await evening.show(
                bot, user, assistant, ctx,
                local_date(now, user.timezone, day_start(user.ui_prefs)),
            ):
                continue
            if shots.enabled(user):  # FR-51: виджет не ушёл — картинкой; не вышло — rich
                try:
                    png = await shots.evening(ctx, local_date(now, user.timezone,
                                                             day_start(user.ui_prefs)),
                                              await assistant.streak(user))
                    if png is not None:
                        await bot.send_photo(user.telegram_id,
                                             BufferedInputFile(png, "evening.png"))
                        continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning("shot: вечерний итог картинкой не ушёл (%s)", exc)
            with suppress(Exception):  # вечерний итог единым Rich-стилем, как экран «Итог дня»
                await bot.send_rich_message(
                    chat_id=user.telegram_id,
                    rich_message=InputRichMessage(
                        html=screens.evening(ctx), skip_entity_detection=True
                    ),
                )
        await session.commit()
