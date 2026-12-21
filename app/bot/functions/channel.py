from app.settings import logger
from app.bot.config import bot
from maxapi.exceptions.max import MaxApiError
from maxapi.enums.chat_permission import ChatPermission
from app.bot.schemas import BotPermissions
from app.database.functions.channel_info.functions import (
    channel_alias,
    chat_id_from_link,
    get_channel_by_link,
)
from maxapi.enums.chat_type import ChatType


async def check_bot_channel_permissions(chat_id: int) -> BotPermissions:
    """
    Проверяет, является ли бот администратором канала и может ли читать все сообщения.
    Возвращает результат проверки с пояснением.
    """
    try:
        bot_info = await bot.get_me_from_chat(chat_id)
    except MaxApiError:
        return BotPermissions(permission_to_read=False,
                              bot_channel_status="Бот не добавлен в канал.")
    if not bot_info.is_admin:
        return BotPermissions(
            permission_to_read=False,
            bot_channel_status="Бот добавлен в канал, но не является администратором.")
    if ChatPermission.READ_ALL_MESSAGES not in (bot_info.permissions or []):
        return BotPermissions(
            permission_to_read=False,
            bot_channel_status="Бот не имеет права «Читать все сообщения».")
    return BotPermissions(permission_to_read=True,
                          bot_channel_status="Бот обладает всеми нужными правами.")


async def resolve_channel(link: str) -> int | None:
    """
    Определяет идентификатор канала по ссылке через БД, разбор ссылки или API.
    Возвращает None, если идентификатор определить не удалось.
    """
    channel = await get_channel_by_link(link)
    if channel is not None:
        logger.debug(f"Канал {channel_alias(link)} найден в БД: {channel.chat_id}")
        return channel.chat_id

    chat_id = chat_id_from_link(link)
    if chat_id is not None:
        logger.debug(f"Канал {channel_alias(link)} разобран как числовой id: {chat_id}")
        return chat_id

    try:
        chat = await bot.get_chat_by_link(link)
    except (ValueError, MaxApiError) as e:
        logger.warning(f"Не удалось найти канал по ссылке {link}: {e}")
        return None
    if chat is None or chat.type != ChatType.CHANNEL:
        logger.warning(f"По ссылке {link} канал не найден")
        return None
    return chat.chat_id


async def get_channel_title(chat_id: int, fallback: str) -> str:
    """
    Получает название канала по его идентификатору.
    Возвращает запасное значение, если название пустое или API вернул ошибку.
    """
    try:
        chat = await bot.get_chat_by_id(chat_id)
    except (ValueError, MaxApiError) as e:
        logger.warning(f"Не удалось получить название канала {chat_id}: {e}")
        return fallback
    return chat.title or fallback
