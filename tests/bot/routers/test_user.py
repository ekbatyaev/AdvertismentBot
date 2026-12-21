from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from app.bot.routers import user as router
from app.bot.schemas import BotPermissions, DateValidation
from app.bot.states import AnalyzeStates, NavigateStates
from app.schemas import BotChannelInfo
import pytest


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Общее окружение обработчиков: без API, БД, LLM и ожиданий sleep."""
    response = SimpleNamespace(edit=AsyncMock(), body=SimpleNamespace(mid="mid-1"))
    member = SimpleNamespace(user_id=1, username="user", first_name="User")
    message = SimpleNamespace(
        body=SimpleNamespace(text="Реклама"), link=None, sender=member,
        recipient=SimpleNamespace(chat_id=123),
        answer=AsyncMock(return_value=SimpleNamespace(message=response)),
    )
    event = SimpleNamespace(message=message, edit=AsyncMock(), chat_id=123,
                            user=member, callback=SimpleNamespace(user=member, payload="week"))
    context = SimpleNamespace(set_state=AsyncMock(), update_data=AsyncMock())

    names = (
        "load_data", "safe_send_document", "validate_date_pair", "edit_last_message",
        "run_channel_analysis", "send_welcome", "check_bot_channel_permissions",
        "get_channel_title", "resolve_channel", "get_text_analysis", "get_channel_by_link",
    )
    mocks = {name: AsyncMock() for name in names}
    for name, mock in mocks.items():
        monkeypatch.setattr(router, name, mock)

    logger = Mock()
    now = datetime(2026, 12, 21, 12, 0)
    clock = Mock(wraps=datetime)
    clock.now.return_value = now.replace(tzinfo=router.MOSCOW_TZ)
    monkeypatch.setattr(router, "datetime", clock)
    monkeypatch.setattr(router, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(router, "logger", logger)
    monkeypatch.setattr(router, "settings", SimpleNamespace(ai_logs_dir=tmp_path))
    return SimpleNamespace(event=event, context=context, response=response,
                           logger=logger, now=now, log_dir=tmp_path, **mocks)


@pytest.mark.asyncio
class TestAdminStatistics:
    async def test_empty_statistics(self, env):
        env.load_data.return_value = []
        await router.handle_admin_request(env.event, env.context)

        env.event.message.answer.assert_awaited_once()
        assert "запросов ещё не было" in env.event.message.answer.await_args.args[0]
        env.safe_send_document.assert_not_awaited()

    async def test_statistics_and_document_delivery(self, env):
        env.load_data.return_value = [
            {"input_tokens": 10, "output_tokens": 4, "Время ответа в мс": 100},
            {"input_tokens": 30, "output_tokens": 6, "Время ответа в мс": 300},
        ]
        await router.handle_admin_request(env.event, env.context)

        path = env.log_dir / f"{env.now.strftime('%B').lower()}_logs_{env.now.year}.json"
        env.load_data.assert_awaited_once_with(path)
        summary = env.event.message.answer.await_args_list[0].args[0]
        for fragment in ("модели: **2**", "**20**", "**5**", "**200**"):
            assert fragment in summary
        env.safe_send_document.assert_awaited_once()
        assert env.safe_send_document.await_args.kwargs["chat_id"] == 123
        assert "/start" in env.event.message.answer.await_args.args[0]

    async def test_document_delivery_error(self, env):
        env.load_data.return_value = [
            {"input_tokens": 10, "output_tokens": 5, "Время ответа в мс": 100},
        ]
        env.safe_send_document.side_effect = RuntimeError("upload failed")
        await router.handle_admin_request(env.event, env.context)

        assert "Отправить документ не удалось" in env.event.message.answer.await_args.args[0]
        env.logger.error.assert_called_once()


@pytest.mark.asyncio
class TestNavigation:
    async def test_start_commands(self, env):
        for handler in (router.handle_bot_started, router.handle_start_message):
            env.send_welcome.reset_mock()
            await handler(env.event, env.context)
            env.send_welcome.assert_awaited_once_with(
                env.event, 123, env.event.user, env.context,
            )

    async def test_text_in_main_menu(self, env):
        await router.attention_message_to_user(env.event, env.context)
        assert "выбери одну из опций" in env.event.message.answer.await_args.args[0]
        env.context.set_state.assert_not_awaited()

    async def test_menu_transitions(self, env):
        for handler, expected in (
            (router.option_message_check, AnalyzeStates.message_analyze),
            (router.option_channel_check, NavigateStates.get_channel_url),
            (router.get_timestamps_interval, NavigateStates.get_interval),
            (router.back_to_time_choice, NavigateStates.get_time_choice),
        ):
            env.context.set_state.reset_mock()
            env.event.edit.reset_mock()
            await handler(env.event, env.context)
            env.context.set_state.assert_awaited_once_with(expected)
            env.event.edit.assert_awaited_once()

    async def test_back_to_previous_menu(self, env):
        for handler in (router.back_to_previous_message, router.back_to_previous_channel):
            env.context.set_state.reset_mock()
            env.event.edit.reset_mock()
            await handler(env.event, env.context)
            env.context.set_state.assert_awaited_once_with(NavigateStates.option_user_choice)
            env.event.edit.assert_awaited_once()
            assert env.event.edit.await_args.kwargs["attachments"]


@pytest.mark.asyncio
class TestMessageAnalyze:
    async def test_missing_text(self, env):
        env.event.message.body.text = "  "
        await router.message_analyze(env.event, env.context)

        env.get_text_analysis.assert_not_awaited()
        env.context.set_state.assert_not_awaited()
        assert "Пришли **текст**" in env.event.message.answer.await_args.args[0]

    async def test_successful_analysis_and_sorting(self, env):
        env.get_text_analysis.return_value = [
            {"violations": "Да", "fine": 100, "description": "Первое", "recommendation": "Совет 1"},
            {"violations": "Да", "fine": 500, "description": "Второе", "recommendation": "Совет 2"},
        ]
        await router.message_analyze(env.event, env.context)

        env.get_text_analysis.assert_awaited_once_with(text="Реклама")
        result = env.response.edit.await_args.kwargs["text"]
        assert "Присутствуют 🚨" in result
        assert result.index("Второе") < result.index("Первое")
        env.context.update_data.assert_awaited_once_with(last_message_id="mid-1")
        env.context.set_state.assert_awaited_once_with(NavigateStates.option_user_choice)

    async def test_forwarded_message_and_no_violations(self, env):
        env.event.message.link = SimpleNamespace(
            type="forward", message=SimpleNamespace(text="Пересланный текст"),
        )
        env.get_text_analysis.return_value = [
            {"violations": "Нет", "fine": 0, "description": "Нет нарушений", "recommendation": ""},
        ]
        await router.message_analyze(env.event, env.context)

        env.get_text_analysis.assert_awaited_once_with(text="Пересланный текст")
        assert "Отсутствуют ✅" in env.response.edit.await_args.kwargs["text"]

    async def test_empty_analysis_result(self, env):
        env.get_text_analysis.return_value = []
        await router.message_analyze(env.event, env.context)

        env.response.edit.assert_awaited_once_with(text="Пожалуйста, попробуйте позже.")
        env.context.set_state.assert_not_awaited()
        env.logger.error.assert_called_once()

    async def test_markdown_fallback(self, env):
        env.get_text_analysis.return_value = [
            {"violations": "Нет", "fine": 0, "description": "Нет нарушений", "recommendation": ""},
        ]
        env.response.edit.side_effect = [ValueError("Invalid markdown"), None]
        await router.message_analyze(env.event, env.context)

        assert env.response.edit.await_count == 2
        assert "format" in env.response.edit.await_args_list[0].kwargs
        assert "format" not in env.response.edit.await_args.kwargs
        env.context.set_state.assert_awaited_once_with(NavigateStates.option_user_choice)


@pytest.mark.asyncio
class TestChannelRights:
    async def test_invalid_or_unknown_channel(self, env):
        env.event.message.body.text = "https://example.org"
        await router.check_bot_rights(env.event, env.context)
        env.resolve_channel.assert_not_awaited()

        env.event.message.body.text = "https://max.ru/channel"
        env.resolve_channel.return_value = None
        await router.check_bot_rights(env.event, env.context)
        env.resolve_channel.assert_awaited_once_with("https://max.ru/channel")
        env.check_bot_channel_permissions.assert_not_awaited()
        env.context.set_state.assert_not_awaited()

    async def test_insufficient_permissions(self, env):
        env.event.message.body.text = "https://max.ru/channel"
        env.resolve_channel.return_value = 456
        env.get_channel_by_link.return_value = BotChannelInfo(chat_id=456, title="Канал")
        env.check_bot_channel_permissions.return_value = BotPermissions(
            permission_to_read=False, bot_channel_status="Нет прав",
        )
        await router.check_bot_rights(env.event, env.context)

        env.check_bot_channel_permissions.assert_awaited_once_with(456)
        assert "Нет прав" in env.event.message.answer.await_args.args[0]
        env.context.update_data.assert_not_awaited()
        env.context.set_state.assert_not_awaited()

    async def test_allowed_channel_and_fallback_title(self, env):
        env.event.message.body.text = "https://max.ru/channel"
        env.resolve_channel.return_value = 456
        env.check_bot_channel_permissions.return_value = BotPermissions(
            permission_to_read=True, bot_channel_status="OK",
        )
        env.get_channel_title.return_value = "Название из API"

        for info, title in (
            (BotChannelInfo(chat_id=456, title="Название из БД"), "Название из БД"),
            (None, "Название из API"),
        ):
            env.get_channel_by_link.return_value = info
            env.get_channel_title.reset_mock()
            env.context.update_data.reset_mock()
            env.context.set_state.reset_mock()

            await router.check_bot_rights(env.event, env.context)

            if info is None:
                env.get_channel_title.assert_awaited_once_with(456, "456")
            else:
                env.get_channel_title.assert_not_awaited()
            env.context.update_data.assert_awaited_once_with(
                channel_name=title, channel_chat_id=456, last_message_id="mid-1",
            )
            env.context.set_state.assert_awaited_once_with(NavigateStates.get_time_choice)


@pytest.mark.asyncio
class TestChannelPeriods:
    async def test_all_posts(self, env):
        await router.get_all_timestamp(env.event, env.context)
        env.run_channel_analysis.assert_awaited_once_with(
            message=env.event.message, context=env.context, chat_id=123,
            start_date=None, end_date=None,
        )

    async def test_predefined_periods(self, env):
        for period, start in (
            ("week", datetime(2026, 12, 14, 12)),
            ("month", datetime(2026, 11, 21, 12)),
            ("year", datetime(2025, 12, 21, 12)),
        ):
            env.event.callback.payload = period
            env.run_channel_analysis.reset_mock()
            await router.get_exact_timestamp(env.event, env.context)
            env.run_channel_analysis.assert_awaited_once_with(
                message=env.event.message, context=env.context, chat_id=123,
                start_date=start, end_date=env.now,
            )

    async def test_invalid_custom_interval(self, env):
        env.event.message.body.text = "не даты"
        env.validate_date_pair.return_value = DateValidation(
            validation_status=False, status_description="Неверный формат",
        )
        await router.get_interval(env.event, env.context)

        assert "Неверный формат" in env.event.message.answer.await_args.args[0]
        env.run_channel_analysis.assert_not_awaited()

    async def test_valid_custom_interval(self, env):
        env.event.message.body.text = "08.12.2026 20.12.2026"
        env.validate_date_pair.return_value = DateValidation(
            validation_status=True, status_description="OK",
        )
        await router.get_interval(env.event, env.context)

        env.validate_date_pair.assert_awaited_once_with("08.12.2026 20.12.2026")
        env.run_channel_analysis.assert_awaited_once_with(
            message=env.event.message, context=env.context, chat_id=123,
            start_date=datetime(2026, 12, 8), end_date=datetime(2026, 12, 20),
        )
