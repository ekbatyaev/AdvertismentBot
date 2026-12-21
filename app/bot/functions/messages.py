import asyncio
from app.settings import logger
from app.bot.config import bot
from maxapi.types import InputMedia, InputMediaBuffer
from maxapi.exceptions.max import MaxApiError, MaxConnection, MaxUploadFileFailed
from maxapi.enums.parse_mode import TextFormat
from maxapi.context.base import BaseContext
from aiohttp import ClientError
from app.bot.states import NavigateStates
from app.bot.keyboards import option_user_choice
from datetime import datetime
from maxapi.types.message import Message
from maxapi.utils.time import to_ms

PAGE_LIMIT_MAX = 100


async def send_welcome(event, chat_id: int, user, context: BaseContext):
    """
    Отправляет приветствие с главным меню и сохраняет идентификатор сообщения в контексте.
    Переводит диалог в состояние выбора действия.
    """
    username = user.username or user.first_name
    welcome_message = await event.bot.send_message(
        chat_id=chat_id,
        text=(
            f"Привет, **{username}**!\n\n"
            "Я являются ботом компании **Systeme Electric**, созданным для проверки "
            "сообщений на **наличие рекламы.**\n\nБуду рад помочь 🤝"
        ),
        attachments=[option_user_choice()],
        format=TextFormat.MARKDOWN,
    )
    logger.info(f"Пользователь {user.user_id} начал диалог")
    await context.update_data(last_message_id=welcome_message.message.body.mid)
    await context.set_state(NavigateStates.option_user_choice)


async def get_channel_messages(
    chat_id: int,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Message]:
    """
    Постранично загружает сообщения канала за указанный период.
    Удаляет дубликаты и возвращает сообщения от старых к новым.
    """
    start_ms = to_ms(start) if start else None
    end_ms = to_ms(end) if end else None

    # Текущее окно запроса; None = граница не передаётся в API
    low, high = start_ms, end_ms
    result: dict[str, Message] = {}

    while True:
        batch = (await bot.get_messages(
            chat_id=chat_id,
            after=low,
            before=high,
            count=PAGE_LIMIT_MAX,
        )).messages

        new = 0
        for m in batch:
            if m.body and m.body.mid not in result:
                result[m.body.mid] = m
                new += 1

        if len(batch) < PAGE_LIMIT_MAX or new == 0:
            break  # окно исчерпано или нет прогресса

        # Определяем, в какую сторону сервер отдаёт сообщения,
        # и сдвигаем ту границу, от которой он «обрезал» пачку.
        first, last = batch[0].timestamp, batch[-1].timestamp
        if first >= last:              # от новых к старым
            high = min(m.timestamp for m in batch)
        else:                          # от старых к новым
            low = max(m.timestamp for m in batch)
        # без ±1: сообщения с той же мс не теряются, дубли отсекает result

        if low is not None and high is not None and high < low:
            break

    # Финальная проверка периода на нашей стороне
    messages = [
        m for m in result.values()
        if (start_ms is None or m.timestamp >= start_ms)
        and (end_ms is None or m.timestamp <= end_ms)
    ]
    return sorted(messages, key=lambda m: m.timestamp)


async def edit_last_message(context: BaseContext, **kwargs):
    """Редактирует сообщение по идентификатору, сохранённому в контексте диалога."""
    data = await context.get_data()
    mid = data.get("last_message_id")
    if mid:
        await bot.edit_message(message_id=mid, **kwargs)


async def safe_send_document(document: InputMedia | InputMediaBuffer,
                             **kwargs):
    """
    Отправляет документ вложением к сообщению, повторяя попытку при ошибках API, загрузки или соединения.
    При третьей неудаче пробрасывает исключение.
    """
    for attempt in range(3):
        try:
            return await bot.send_message(
                attachments=[document],
                **kwargs
            )
        except (MaxConnection, MaxUploadFileFailed, MaxApiError,
                ClientError, asyncio.TimeoutError) as e:
            logger.error(f"Ошибка: {e}")
            if attempt == 2:
                raise
            await asyncio.sleep(2)
