from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
from app import functions
from app.ai.client.errors import LLMRequestError
import pytest


def reference(text):
    return SimpleNamespace(chunk=SimpleNamespace(text=text))


@pytest.fixture
def env(monkeypatch):
    queries, search, analyze, logger = AsyncMock(), AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(functions, "create_database_queries", queries)
    monkeypatch.setattr(functions, "vector_database_law_search", search)
    monkeypatch.setattr(functions, "analyze_text", analyze)
    monkeypatch.setattr(functions, "logger", logger)
    return SimpleNamespace(queries=queries, search=search, analyze=analyze, logger=logger)


@pytest.mark.asyncio
class TestGetTextAnalysis:
    async def test_success_and_reference_deduplication(self, env):
        env.queries.return_value = ["Запрос 1", "Запрос 2"]
        env.search.side_effect = [
            [reference("Норма A"), reference("Норма B")],
            [reference("Норма A"), reference("Норма C")],
        ]
        env.analyze.return_value = [{"violations": "Да", "fine": 100}]

        result = await functions.get_text_analysis("Реклама")

        assert result == env.analyze.return_value
        env.queries.assert_awaited_once_with(text="Реклама", temperature=0.0)
        env.search.assert_has_awaits([call("Запрос 1"), call("Запрос 2")])
        assert env.search.await_count == 2
        env.analyze.assert_awaited_once_with(
            text="Реклама",
            reference="[Выдержка 1]\nНорма A\n\n[Выдержка 2]\nНорма B\n\n[Выдержка 3]\nНорма C",
            temperature=0.2,
        )

    async def test_fallback_on_llm_request_error(self, env):
        env.queries.side_effect = LLMRequestError("Модель недоступна")
        env.search.return_value = [reference("Норма A")]
        env.analyze.return_value = [{"violations": "Нет", "fine": 0}]

        assert await functions.get_text_analysis("Реклама") == env.analyze.return_value

        env.logger.warning.assert_called_once()
        env.search.assert_awaited_once_with("Реклама")
        env.analyze.assert_awaited_once_with(
            text="Реклама", reference="[Выдержка 1]\nНорма A", temperature=0.2,
        )

    async def test_no_generated_queries(self, env):
        env.queries.return_value = []
        env.analyze.return_value = []

        assert await functions.get_text_analysis("Реклама") == []

        env.search.assert_not_awaited()
        env.analyze.assert_awaited_once_with(text="Реклама", reference="", temperature=0.2)

    async def test_no_search_results(self, env):
        env.queries.return_value = ["Запрос"]
        env.search.return_value = []
        env.analyze.return_value = [{"violations": "Нет", "fine": 0}]

        assert await functions.get_text_analysis("Реклама") == env.analyze.return_value

        env.search.assert_awaited_once_with("Запрос")
        env.analyze.assert_awaited_once_with(text="Реклама", reference="", temperature=0.2)

    @pytest.mark.parametrize("stage", ["queries", "search", "analyze"])
    async def test_unhandled_error_propagates(self, env, stage):
        env.queries.return_value = ["Запрос"]
        env.search.return_value = [reference("Норма A")]
        getattr(env, stage).side_effect = RuntimeError("unexpected error")

        with pytest.raises(RuntimeError, match="unexpected error"):
            await functions.get_text_analysis("Реклама")

        if stage == "queries":
            env.search.assert_not_awaited()
        if stage != "analyze":
            env.analyze.assert_not_awaited()
