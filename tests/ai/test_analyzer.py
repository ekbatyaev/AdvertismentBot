import datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from app.ai.analyzer import functions as fn, task


class TestParseFine:
    def test_numeric_values(self):
        for value, expected in [(100, 100), (12.9, 12), (-50, 0), (0, 0)]:
            assert fn.parse_fine(value) == expected, value

    def test_string_values(self):
        cases = [
            ("50 000", 50_000),
            ("от 100 000 до 500 000", 500_000),
            ("500 000 – 100 000", 500_000),
            ("100\u00a0000 – 500\u202f000", 500_000),
            ("штраф не предусмотрен", 0),
        ]
        for value, expected in cases:
            assert fn.parse_fine(value) == expected, value

    def test_unsupported_values(self):
        for value in (None, True, False, [], {}):
            assert fn.parse_fine(value) == 0, value


class TestNormalizeAnswers:
    def test_normalize_valid_and_incomplete_answers(self):
        raw = [
            {"violations": "Да", "description": "Нарушение",
             "fine": 100, "recommendation": "Исправить", "extra": 1},
            {"description": 123, "fine": None},
            None, "invalid",
        ]
        expected = [
            {"violations": "Да", "description": "Нарушение",
             "fine": 100, "recommendation": "Исправить"},
            {"violations": "Нет", "description": "123",
             "fine": 0, "recommendation": ""},
        ]

        assert fn.normalize_answers(raw) == expected
        assert fn.normalize_answers({"analysis": raw}) == expected

    def test_invalid_response(self):
        for raw in (None, {}, [], "invalid", {"analysis": None}, {"analysis": "invalid"}):
            assert fn.normalize_answers(raw) == [], raw


@pytest.fixture
def log_env(monkeypatch, tmp_path):
    now = datetime.datetime(2026, 12, 21, 10, 30, 45, tzinfo=fn.MOSCOW_TZ)
    load, save, logger = AsyncMock(return_value=[]), AsyncMock(), Mock()

    monkeypatch.setattr(fn, "settings", SimpleNamespace(ai_logs_dir=tmp_path))
    monkeypatch.setattr(fn, "datetime", SimpleNamespace(datetime=Mock(now=Mock(return_value=now))))
    monkeypatch.setattr(fn, "load_data", load)
    monkeypatch.setattr(fn, "save_data", save)
    monkeypatch.setattr(fn, "logger", logger)

    path = tmp_path / f"{now.strftime('%B').lower()}_logs_{now.year}.json"
    return SimpleNamespace(path=path, load=load, save=save, logger=logger)


@pytest.mark.asyncio
class TestSaveAnalysisLog:
    async def test_append_and_sort(self, log_env):
        old = {"Текст публикации": "Старый лог"}
        log_env.load.return_value = [old]
        answers = [
            {"violations": "Нет", "fine": 100, "description": "Первое", "recommendation": "Совет 1"},
            {"violations": "Нет", "fine": 500, "description": "Второе", "recommendation": "Совет 2"},
        ]

        await fn.save_analysis_log("Реклама", answers, 20, 10, 125.5, None)

        log_env.load.assert_awaited_once_with(log_env.path)
        log_env.save.assert_awaited_once()
        path, data = log_env.save.await_args.args
        assert path == log_env.path
        assert len(data) == 2 and data[0] == old
        entry = data[1]
        assert entry["Текст публикации"] == "Реклама"
        assert entry["Наличие нарушений"] == "Присутствуют 🚨"
        assert entry["Описание"].index("Второе") < entry["Описание"].index("Первое")
        assert entry["Рекомендации"].index("Совет 2") < entry["Рекомендации"].index("Совет 1")
        assert (entry["input_tokens"], entry["output_tokens"], entry["Время ответа в мс"]) == (20, 10, 125.5)
        assert entry["Ошибка"] is None

    async def test_violation_status_and_error(self, log_env):
        for violations, expected in [("Да", "Присутствуют 🚨"), ("Нет", "Отсутствуют ✅")]:
            log_env.load.return_value = []
            answers = [{"violations": violations, "fine": 0, "description": "", "recommendation": ""}]
            await fn.save_analysis_log("text", answers, 0, 0, 1, None)
            assert log_env.save.await_args.args[1][-1]["Наличие нарушений"] == expected

        log_env.load.return_value = []
        await fn.save_analysis_log("text", [], 0, 0, 1, "Timeout")
        entry = log_env.save.await_args.args[1][-1]
        assert entry["Ошибка"] == "Timeout"
        assert entry["Описание"] == entry["Рекомендации"] == ""

    async def test_reset_invalid_log_data(self, log_env):
        log_env.load.return_value = {"invalid": True}

        await fn.save_analysis_log("text", [], 0, 0, 1, None)

        log_env.save.assert_awaited_once()
        data = log_env.save.await_args.args[1]
        assert isinstance(data, list) and len(data) == 1
        assert data[0]["Текст публикации"] == "text"

    async def test_recover_corrupted_file(self, log_env):
        log_env.path.write_text("{broken", encoding="utf-8")
        log_env.load.side_effect = json.JSONDecodeError("Invalid JSON", "{broken", 1)

        await fn.save_analysis_log("text", [], 0, 0, 1, None)

        backup = log_env.path.with_suffix(".broken-20261221103045.json")
        assert backup.read_text(encoding="utf-8") == "{broken"
        assert not log_env.path.exists()  # save_data замокирована
        log_env.logger.error.assert_called_once()
        log_env.save.assert_awaited_once()
        assert len(log_env.save.await_args.args[1]) == 1

    @pytest.mark.parametrize("operation", ["load", "save"])
    async def test_io_error_does_not_propagate(self, log_env, operation):
        getattr(log_env, operation).side_effect = OSError("disk unavailable")

        assert await fn.save_analysis_log("text", [], 0, 0, 1, None) is None
        log_env.logger.exception.assert_called_once()
        if operation == "load":
            log_env.save.assert_not_awaited()


@pytest.fixture
def analyzer_env(monkeypatch):
    send, save_log, logger = AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(task, "client", SimpleNamespace(send_request=send))
    monkeypatch.setattr(task, "save_analysis_log", save_log)
    monkeypatch.setattr(task, "logger", logger)
    return SimpleNamespace(send=send, save_log=save_log, logger=logger)


@pytest.mark.asyncio
class TestAnalyzeText:
    async def test_successful_analysis(self, analyzer_env):
        expected = [{"violations": "Да", "description": "Нарушение",
                     "fine": 100, "recommendation": "Исправить"}]
        analyzer_env.send.return_value = SimpleNamespace(
            result={"analysis": expected}, input_tokens=20, output_tokens=10,
        )

        assert await task.analyze_text("Реклама", "Закон", 0.3) == expected

        analyzer_env.send.assert_awaited_once()
        request = analyzer_env.send.await_args.kwargs
        assert request["system_prompt"] == task.SYSTEM_PROMPT
        assert request["guided_json"] == task.GUIDED_JSON
        assert request["temperature"] == 0.3
        assert "Реклама" in request["user_content"][0]["text"]
        assert "Закон" in request["user_content"][0]["text"]
        analyzer_env.save_log.assert_awaited_once()
        text, answers, tokens_in, tokens_out, elapsed, error = analyzer_env.save_log.await_args.args
        assert (text, answers, tokens_in, tokens_out, error) == ("Реклама", expected, 20, 10, None)
        assert elapsed >= 0

    async def test_empty_model_response(self, analyzer_env):
        analyzer_env.send.return_value = SimpleNamespace(
            result={"analysis": []}, input_tokens=None, output_tokens=None,
        )

        assert await task.analyze_text("text", "") == []

        request = analyzer_env.send.await_args.kwargs
        assert "Ничего не найдено." in request["user_content"][0]["text"]
        assert request["temperature"] is None
        analyzer_env.logger.error.assert_called_once()
        analyzer_env.save_log.assert_awaited_once()
        _, answers, tokens_in, tokens_out, _, error = analyzer_env.save_log.await_args.args
        assert answers == [] and tokens_in == tokens_out == 0
        assert "Модель вернула пустой или некорректный analysis" in error

    async def test_model_request_exception(self, analyzer_env):
        analyzer_env.send.side_effect = TimeoutError("timeout")

        assert await task.analyze_text("text", "reference") == []

        analyzer_env.logger.exception.assert_called_once()
        analyzer_env.save_log.assert_awaited_once()
        _, answers, tokens_in, tokens_out, _, error = analyzer_env.save_log.await_args.args
        assert answers == [] and tokens_in == tokens_out == 0
        assert error == "TimeoutError: timeout"
