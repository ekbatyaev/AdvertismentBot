from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from openpyxl import load_workbook
from app.bot.functions import analysis
from app.bot.schemas import SendAnalysis
from app.bot.states import NavigateStates
import pytest


def post(text):
    return SimpleNamespace(body=SimpleNamespace(text=text))


@pytest.fixture
def env(monkeypatch):
    analyze, send, logger = AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(analysis, "get_text_analysis", analyze)
    monkeypatch.setattr(analysis, "safe_send_document", send)
    monkeypatch.setattr(analysis, "logger", logger)
    return SimpleNamespace(analyze=analyze, send=send, logger=logger)


@pytest.mark.asyncio
class TestSendAnalysis:
    async def test_empty_messages(self, env):
        result = await analysis.send_analysis([], "Канал", 123)

        assert not result.analysis_sent_status
        assert "не найдено" in result.status_description
        env.analyze.assert_not_awaited()
        env.send.assert_not_awaited()

    async def test_excel_report(self, env):
        env.analyze.side_effect = [
            [
                {"violations": "Да", "fine": 100, "description": "Первое", "recommendation": "Совет 1"},
                {"violations": "Нет", "fine": 500, "description": "Второе", "recommendation": "Совет 2"},
            ],
            [{"violations": "Нет", "fine": 0, "description": "Чистый пост", "recommendation": ""}],
            [],
        ]
        posts = [post("Реклама"), post(""), SimpleNamespace(body=None),
                 post("Обычный пост"), post("Ошибка анализа")]

        result = await analysis.send_analysis(posts, "Очень длинное название канала для анализа", 123)

        assert result.analysis_sent_status
        assert [c.kwargs["text"] for c in env.analyze.await_args_list] == [
            "Реклама", "Обычный пост", "Ошибка анализа",
        ]
        env.send.assert_awaited_once()
        kwargs = env.send.await_args.kwargs
        assert kwargs["chat_id"] == 123
        document = kwargs["document"]
        assert document.filename.endswith(".xlsx")

        with BytesIO(document.buffer) as buffer:
            wb = load_workbook(buffer)
            ws = wb.active
            rows = list(ws.values)
            assert len(ws.title) <= 31
            assert ws.freeze_panes == "A2"
            wb.close()

        assert rows[0] == ("Текст публикации", "Наличие нарушений", "Описание", "Рекомендации")
        assert len(rows) == 4
        assert rows[1][:2] == ("Реклама", "Присутствуют 🚨")
        assert rows[1][2].index("Второе") < rows[1][2].index("Первое")
        assert rows[1][3].index("Совет 2") < rows[1][3].index("Совет 1")
        assert rows[2][:2] == ("Обычный пост", "Отсутствуют ✅")
        assert rows[3][:2] == ("Ошибка анализа", "Отсутствуют ✅")
        env.logger.error.assert_called_once()

    async def test_document_send_error(self, env):
        env.analyze.return_value = []
        env.send.side_effect = RuntimeError("upload failed")

        result = await analysis.send_analysis([post("Реклама")], "Канал", 123)

        assert not result.analysis_sent_status
        assert "Ошибка отправки" in result.status_description
        env.send.assert_awaited_once()


@pytest.mark.asyncio
class TestRunChannelAnalysis:
    @pytest.mark.parametrize("sent", [True, False], ids=["success", "failure"])
    async def test_analysis_and_return_to_menu(self, monkeypatch, sent):
        get_messages = AsyncMock(return_value=[post("Реклама")])
        send = AsyncMock(return_value=SendAnalysis(
            analysis_sent_status=sent, status_description="Результат",
        ))
        monkeypatch.setattr(analysis, "get_channel_messages", get_messages)
        monkeypatch.setattr(analysis, "send_analysis", send)
        monkeypatch.setattr(analysis, "asyncio", SimpleNamespace(sleep=AsyncMock()))

        response = SimpleNamespace(delete=AsyncMock(), body=SimpleNamespace(mid="mid-1"))
        message = SimpleNamespace(answer=AsyncMock(return_value=SimpleNamespace(message=response)))
        context = SimpleNamespace(
            get_data=AsyncMock(return_value={"channel_chat_id": 456, "channel_name": "Канал"}),
            update_data=AsyncMock(), set_state=AsyncMock(),
        )
        start, end = datetime(2026, 12, 1), datetime(2026, 12, 20)

        await analysis.run_channel_analysis(message, context, 123, start, end)

        get_messages.assert_awaited_once_with(456, start, end)
        send.assert_awaited_once_with(get_messages.return_value, "Канал", 123)
        response.delete.assert_awaited_once()
        assert message.answer.await_count == (2 if sent else 3)
        if not sent:
            assert "Результат" in message.answer.await_args_list[1].args[0]
        context.update_data.assert_awaited_once_with(last_message_id="mid-1")
        context.set_state.assert_awaited_once_with(NavigateStates.option_user_choice)
