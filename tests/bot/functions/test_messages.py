from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from maxapi.exceptions.max import MaxApiError
from maxapi.utils.time import to_ms
from app.bot.functions import messages
from app.bot.states import NavigateStates
import pytest


@pytest.fixture
def bot(monkeypatch):
    bot = SimpleNamespace(send_message=AsyncMock(), get_messages=AsyncMock(), edit_message=AsyncMock())
    monkeypatch.setattr(messages, "bot", bot)
    monkeypatch.setattr(messages, "logger", Mock())
    monkeypatch.setattr(messages, "asyncio", SimpleNamespace(
        sleep=AsyncMock(), TimeoutError=TimeoutError,
    ))
    return bot


def post(mid, timestamp):
    return SimpleNamespace(body=SimpleNamespace(mid=mid), timestamp=timestamp)


def batch(*posts):
    return SimpleNamespace(messages=list(posts))


@pytest.mark.asyncio
class TestSendWelcome:
    async def test_welcome_and_state(self, bot):
        bot.send_message.return_value = SimpleNamespace(
            message=SimpleNamespace(body=SimpleNamespace(mid="mid-1")),
        )
        context = SimpleNamespace(update_data=AsyncMock(), set_state=AsyncMock())
        user = SimpleNamespace(username=None, first_name="Егор", user_id=1)

        await messages.send_welcome(SimpleNamespace(bot=bot), 123, user, context)

        bot.send_message.assert_awaited_once()
        assert "Егор" in bot.send_message.await_args.kwargs["text"]
        assert bot.send_message.await_args.kwargs["chat_id"] == 123
        context.update_data.assert_awaited_once_with(last_message_id="mid-1")
        context.set_state.assert_awaited_once_with(NavigateStates.option_user_choice)


@pytest.mark.asyncio
class TestGetChannelMessages:
    async def test_filter_and_sort(self, bot):
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        end = datetime(2026, 12, 2, tzinfo=timezone.utc)
        low, high = to_ms(start), to_ms(end)
        first, last = post("a", low), post("b", high)
        bot.get_messages.return_value = batch(
            last, post("outside", high + 1), first, first,
            post("before", low - 1), SimpleNamespace(body=None, timestamp=low),
        )

        assert await messages.get_channel_messages(123, start, end) == [first, last]
        bot.get_messages.assert_awaited_once_with(
            chat_id=123, after=low, before=high, count=messages.PAGE_LIMIT_MAX,
        )

    @pytest.mark.parametrize("descending", [True, False], ids=["descending", "ascending"])
    async def test_pagination_and_deduplication(self, bot, monkeypatch, descending):
        monkeypatch.setattr(messages, "PAGE_LIMIT_MAX", 3)
        a, b, c, d = [post(str(i), i) for i in range(1, 5)]
        bot.get_messages.side_effect = (
            [batch(d, c, b), batch(b, a)] if descending
            else [batch(a, b, c), batch(c, d)]
        )

        assert await messages.get_channel_messages(123) == [a, b, c, d]
        assert bot.get_messages.await_count == 2
        second = bot.get_messages.await_args.kwargs
        assert second["before" if descending else "after"] == (2 if descending else 3)

    async def test_stop_when_no_new_posts(self, bot, monkeypatch):
        monkeypatch.setattr(messages, "PAGE_LIMIT_MAX", 2)
        a, b = post("a", 1), post("b", 2)
        bot.get_messages.side_effect = [batch(a, b), batch(a, b)]

        assert await messages.get_channel_messages(123) == [a, b]
        assert bot.get_messages.await_count == 2


@pytest.mark.asyncio
class TestEditLastMessage:
    async def test_edit_only_when_message_id_exists(self, bot):
        context = SimpleNamespace(get_data=AsyncMock(return_value={}))

        await messages.edit_last_message(context, text="Текст")
        bot.edit_message.assert_not_awaited()

        context.get_data.return_value = {"last_message_id": "mid-1"}
        await messages.edit_last_message(context, text="Текст")
        bot.edit_message.assert_awaited_once_with(message_id="mid-1", text="Текст")


@pytest.mark.asyncio
class TestSafeSendDocument:
    async def test_successful_send_and_retry(self, bot):
        document = Mock()
        result = Mock()
        bot.send_message.side_effect = [TimeoutError("timeout"), result]

        assert await messages.safe_send_document(document, chat_id=123) is result
        assert bot.send_message.await_count == 2
        bot.send_message.assert_awaited_with(attachments=[document], chat_id=123)

    async def test_propagate_error_after_three_attempts(self, bot):
        bot.send_message.side_effect = MaxApiError(500, "failed")

        with pytest.raises(MaxApiError):
            await messages.safe_send_document(Mock(), chat_id=123)

        assert bot.send_message.await_count == 3
