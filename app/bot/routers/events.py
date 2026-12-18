from maxapi import Router
from maxapi.enums.chat_permission import ChatPermission
from maxapi.types.updates.bot_added import BotAdded
from maxapi.types.updates.bot_removed import BotRemoved
from maxapi.types.updates.bot_admin_permissions_changed import (
    BotAdminPermissionsChanged,
)
from app.settings import logger
from app.schemas import BotChannelInfo
from app.database.functions.channel_info.functions import add_channel_info, delete_channel_info

# Инициализация путей использования бота
event_router = Router(router_id="event")


async def _save_channel(bot, chat_id: int) -> None:
    """
    Получает сведения о канале через API и сохраняет или обновляет их в БД.
    При ошибке получения данных записывает её в журнал.
    """

    try:
        data = await bot.get_chat_by_id(chat_id)
        chat_info = BotChannelInfo(chat_id=data.chat_id, title=data.title, link=data.link,
                                   description=data.description, is_public=data.is_public)
    except Exception as e:
        logger.exception(f"Ошибка, get_chat_by_id({chat_id}) failed: {e}")
        return

    logger.debug(
        f"Информация о канале: {chat_info.model_dump(exclude_none=True)}"
    )

    await add_channel_info(chat_info)


@event_router.bot_added()
async def process_bot_added(event: BotAdded):
    """Сохраняет сведения о канале при добавлении в него бота."""
    if not event.is_channel:
        logger.debug(f"Бот добавлен в чат {event.chat_id} — это не канал, пропускаем.")
        return

    logger.debug(f"Бот добавлен в канал {event.chat_id}")
    await _save_channel(event.bot, event.chat_id)


@event_router.bot_removed()
async def process_bot_removed(event: BotRemoved):
    """Удаляет сведения о канале из БД при удалении из него бота."""
    if not event.is_channel:
        logger.debug(f"Бот удалён из чата {event.chat_id} — это не канал, пропускаем.")
        return

    logger.debug(f"Бот удалён из канала {event.chat_id}")
    await delete_channel_info(event.chat_id)


@event_router.bot_admin_permissions_changed()
async def process_bot_admin_permissions_changed(event: BotAdminPermissionsChanged):
    """
    Обновляет сведения о канале, если у бота есть права администратора.
    Записывает предупреждение, если бот потерял эти права или у него отсутствует право читать все сообщения.
    """
    if not event.is_channel:
        logger.debug(
            f"Права бота изменились в чате {event.chat_id} — это не канал, пропускаем."
        )
        return

    if not event.is_admin:
        logger.warning(
            f"Бот перестал быть администратором канала {event.chat_id}: "
            "проверка канала недоступна до выдачи прав."
        )
        return

    if ChatPermission.READ_ALL_MESSAGES not in (event.permissions or []):
        logger.warning(
            f"Бот администратор канала {event.chat_id}, но без права "
            "«Читать все сообщения»."
        )

    # Права выдали — сохраняем или обновляем данные канала.
    logger.debug(f"Бот получил права администратора канала {event.chat_id}")
    await _save_channel(event.bot, event.chat_id)
