from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from maxapi.enums.chat_permission import ChatPermission
from app.bot.routers import events
from app.schemas import BotChannelInfo
import pytest


@pytest.fixture
def env(monkeypatch):
    bot = SimpleNamespace(get_chat_by_id=AsyncMock())
    add, delete, logger = AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(events, "add_channel_info", add)
    monkeypatch.setattr(events, "delete_channel_info", delete)
    monkeypatch.setattr(events, "logger", logger)
    return SimpleNamespace(bot=bot, add=add, delete=delete, logger=logger)


@pytest.fixture
def handler_env(monkeypatch, env):
    env.save = AsyncMock()
    monkeypatch.setattr(events, "_save_channel", env.save)
    return env


def make_event(bot, **kwargs):
    data = {
        "bot": bot,
        "chat_id": 123,
        "is_channel": True,
        "is_admin": True,
        "permissions": [ChatPermission.READ_ALL_MESSAGES],
    }
    return SimpleNamespace(**(data | kwargs))


@pytest.mark.asyncio
class TestSaveChannel:
    async def test_success(self, env):
        channel = BotChannelInfo(
            chat_id=123, title="Канал", link="https://max.ru/channel",
            description="Описание", is_public=True,
        )
        env.bot.get_chat_by_id.return_value = SimpleNamespace(**channel.model_dump())

        await events._save_channel(env.bot, 123)

        env.bot.get_chat_by_id.assert_awaited_once_with(123)
        env.add.assert_awaited_once_with(channel)
        env.logger.exception.assert_not_called()

    async def test_api_error(self, env):
        env.bot.get_chat_by_id.side_effect = RuntimeError("API unavailable")

        await events._save_channel(env.bot, 123)

        env.bot.get_chat_by_id.assert_awaited_once_with(123)
        env.add.assert_not_awaited()
        env.logger.exception.assert_called_once()


@pytest.mark.asyncio
class TestBotAdded:
    async def test_channel_and_chat(self, handler_env):
        env = handler_env

        await events.process_bot_added(make_event(env.bot, is_channel=False))
        env.save.assert_not_awaited()

        await events.process_bot_added(make_event(env.bot))
        env.save.assert_awaited_once_with(env.bot, 123)


@pytest.mark.asyncio
class TestBotRemoved:
    async def test_channel_and_chat(self, env):
        await events.process_bot_removed(make_event(env.bot, is_channel=False))
        env.delete.assert_not_awaited()

        await events.process_bot_removed(make_event(env.bot))
        env.delete.assert_awaited_once_with(123)


@pytest.mark.asyncio
class TestBotAdminPermissionsChanged:
    async def test_ignore_non_channel(self, handler_env):
        env = handler_env

        await events.process_bot_admin_permissions_changed(
            make_event(env.bot, is_channel=False, is_admin=False),
        )

        env.save.assert_not_awaited()
        env.logger.warning.assert_not_called()

    async def test_admin_permissions_lost(self, handler_env):
        env = handler_env

        await events.process_bot_admin_permissions_changed(
            make_event(env.bot, is_admin=False, permissions=[]),
        )

        env.save.assert_not_awaited()
        env.logger.warning.assert_called_once()

    async def test_admin_permissions_granted(self, handler_env):
        env = handler_env
        cases = [
            ([ChatPermission.READ_ALL_MESSAGES], False),
            ([], True),
            (None, True),
        ]

        for permissions, warning_expected in cases:
            env.save.reset_mock()
            env.logger.reset_mock()

            await events.process_bot_admin_permissions_changed(
                make_event(env.bot, permissions=permissions),
            )

            env.save.assert_awaited_once_with(env.bot, 123)
            assert env.logger.warning.called == warning_expected, permissions
