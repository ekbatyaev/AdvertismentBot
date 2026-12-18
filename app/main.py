import asyncio
from app.database.models.config import load_models
from app.database.init import init_database
from app.settings import settings, logger
from app.bot.config import dp, bot
from app.bot.routers.user import user_router
from app.bot.routers.events import event_router


async def main():
    """
    Загружает модель эмбеддингов, инициализирует БД и подключает роутеры бота.
    Заменяет подписку на вебхук и запускает сервер для приёма событий.
    """
    logger.info("Старт инициализации сервиса")

    logger.info("Загрузка embedding и cross-encoder моделей")

    load_models()

    logger.info("Загрузка базы данных")

    await init_database()

    logger.info("Инициализация бота")
    dp.include_routers(user_router)
    dp.include_routers(event_router)

    await bot.delete_webhook()  # убираем старые подписки
    await bot.subscribe_webhook(
        url=settings.webhook_url.rstrip("/") + settings.webhook_path,
        secret=settings.webhook_secret
    )

    await dp.handle_webhook(
        bot=bot,
        host="0.0.0.0",
        port=settings.webhook_port,
        path=settings.webhook_path,
        secret=settings.webhook_secret,
    )

if __name__ == "__main__":
    asyncio.run(main())
