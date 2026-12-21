from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from maxapi.enums.chat_permission import ChatPermission
from maxapi.enums.chat_type import ChatType
from maxapi.exceptions.max import MaxApiError
from app.bot.functions import channel
from app.schemas import BotChannelInfo
import pytest


@pytest.fixture
def env(monkeypatch):
    bot = SimpleNamespace(
        get_me_from_chat=AsyncMock(), get_chat_by_link=AsyncMock(), get_chat_by_id=AsyncMock(),
    )
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(channel, "bot", bot)
    monkeypatch.setattr(channel, "get_channel_by_link", lookup)
    monkeypatch.setattr(channel, "logger", Mock())
    return SimpleNamespace(bot=bot, lookup=lookup)


@pytest.mark.asyncio
class TestCheckPermissions:
    async def test_permission_combinations(self, env):
        cases = [
            (False, [ChatPermission.READ_ALL_MESSAGES], False),
            (True, [], False),
            (True, None, False),
            (True, [ChatPermission.READ_ALL_MESSAGES], True),
        ]
        for admin, permissions, expected in cases:
            env.bot.get_me_from_chat.return_value = SimpleNamespace(
                is_admin=admin, permissions=permissions,
            )
            result = await channel.check_bot_channel_permissions(123)
            assert result.permission_to_read == expected
            assert result.bot_channel_status
        assert env.bot.get_me_from_chat.await_count == len(cases)

    async def test_bot_not_added(self, env):
        env.bot.get_me_from_chat.side_effect = MaxApiError(403, "denied")
        result = await channel.check_bot_channel_permissions(123)

        assert not result.permission_to_read
        assert "не добавлен" in result.bot_channel_status


@pytest.mark.asyncio
class TestResolveChannel:
    async def test_database_and_numeric_link(self, env):
        env.lookup.return_value = BotChannelInfo(chat_id=-456)
        assert await channel.resolve_channel("https://max.ru/channel") == -456

        env.lookup.return_value = None
        assert await channel.resolve_channel("https://max.ru/123") == -123
        env.bot.get_chat_by_link.assert_not_awaited()

    async def test_api_lookup(self, env):
        link = "https://max.ru/channel"
        env.bot.get_chat_by_link.return_value = SimpleNamespace(chat_id=-456, type=ChatType.CHANNEL)

        assert await channel.resolve_channel(link) == -456
        env.bot.get_chat_by_link.assert_awaited_once_with(link)

    async def test_unknown_channel_or_api_error(self, env):
        link = "https://max.ru/channel"
        for chat in (None, SimpleNamespace(chat_id=456, type="chat")):
            env.bot.get_chat_by_link.return_value = chat
            assert await channel.resolve_channel(link) is None

        for error in (ValueError("invalid link"), MaxApiError(404, "not found")):
            env.bot.get_chat_by_link.side_effect = error
            assert await channel.resolve_channel(link) is None


@pytest.mark.asyncio
class TestGetChannelTitle:
    async def test_title_and_fallback(self, env):
        for title, expected in (("Канал", "Канал"), ("", "fallback"), (None, "fallback")):
            env.bot.get_chat_by_id.return_value = SimpleNamespace(title=title)
            assert await channel.get_channel_title(123, "fallback") == expected

        env.bot.get_chat_by_id.side_effect = MaxApiError(404, "not found")
        assert await channel.get_channel_title(123, "fallback") == "fallback"
