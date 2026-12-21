from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from app.ai.transformator import task


@pytest.fixture
def model_env(monkeypatch):
    send, logger = AsyncMock(), Mock()
    monkeypatch.setattr(task, "client", SimpleNamespace(send_request=send))
    monkeypatch.setattr(task, "logger", logger)
    return SimpleNamespace(send=send, logger=logger)


@pytest.mark.asyncio
class TestCreateDatabaseQueries:
    async def test_successful_request(self, model_env):
        text = "Наше оборудование надежнее аналогов"
        expected = ["Сравнение товаров конкурентов", "Технические характеристики товара"]
        model_env.send.return_value = SimpleNamespace(
            result={"queries": expected}, input_tokens=100, output_tokens=30,
        )

        assert await task.create_database_queries(text, 0.3) == expected

        model_env.send.assert_awaited_once()
        request = model_env.send.await_args.kwargs
        assert request["system_prompt"] == task.SYSTEM_PROMPT
        assert request["guided_json"] == task.GUIDED_JSON
        assert request["temperature"] == 0.3
        assert text in request["user_content"][0]["text"]

        model_env.logger.debug.assert_called_once()
        elapsed, tokens_in, tokens_out = model_env.logger.debug.call_args.args[0].split(", ")
        assert float(elapsed) >= 0
        assert (int(tokens_in), int(tokens_out)) == (100, 30)
        model_env.logger.error.assert_not_called()
        model_env.logger.exception.assert_not_called()

    async def test_empty_queries(self, model_env):
        for result in ({"queries": []}, {}):
            model_env.send.return_value = SimpleNamespace(
                result=result, input_tokens=None, output_tokens=None,
            )
            model_env.logger.reset_mock()

            assert await task.create_database_queries("Поздравляем с юбилеем!") == []

            assert model_env.send.await_args.kwargs["temperature"] is None
            model_env.logger.error.assert_not_called()
            model_env.logger.exception.assert_not_called()
            model_env.logger.debug.assert_called_once()
            assert model_env.logger.debug.call_args.args[0].endswith(", 0, 0")

    async def test_invalid_queries(self, model_env):
        for queries in (None, "query", 123, {"query": "text"}):
            model_env.send.return_value = SimpleNamespace(
                result={"queries": queries}, input_tokens=10, output_tokens=5,
            )
            model_env.logger.reset_mock()

            assert await task.create_database_queries("Реклама") == [], queries

            model_env.logger.error.assert_called_once()
            model_env.logger.exception.assert_not_called()

    async def test_invalid_response_structure(self, model_env):
        model_env.send.return_value = SimpleNamespace(
            result=None, input_tokens=10, output_tokens=5,
        )

        assert await task.create_database_queries("Реклама") == []

        model_env.logger.exception.assert_called_once()
        model_env.logger.debug.assert_called_once()

    async def test_request_exception(self, model_env):
        model_env.send.side_effect = TimeoutError("timeout")

        assert await task.create_database_queries("Реклама") == []

        model_env.send.assert_awaited_once()
        model_env.logger.exception.assert_called_once_with(
            "Ошибка при обработке запроса: TimeoutError: timeout",
        )
        model_env.logger.debug.assert_called_once()
        assert model_env.logger.debug.call_args.args[0].endswith(", 0, 0")
