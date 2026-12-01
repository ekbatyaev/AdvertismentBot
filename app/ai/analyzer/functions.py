from app.settings import settings, logger, MOSCOW_TZ
from app.ai.functions import load_data, save_data
from pathlib import Path
import datetime
from typing import Any
import json
import re


async def save_analysis_log(
        text: str,
        answers: list[dict],
        input_tokens: int,
        output_tokens: int,
        response_time_ms: float,
        error: str | None) -> None:
    """Пишет результат анализа в месячный JSON-лог. Никогда не бросает исключений."""
    try:
        violations_flag = any(
            answer["violations"] == "Да" or answer["fine"] > 0
            for answer in answers)
        sorted_answers = sorted(
            answers,
            key=lambda answer: answer["fine"],
            reverse=True)

        descriptions = ""
        recommendations = ""
        for i, answer in enumerate(sorted_answers, start=1):
            descriptions += f"{i}) Описание:\n{
                answer['description']}\n\nВозможный штраф: {
                answer['fine']}\n\n"
            recommendations += f"{i}) Рекомендация:\n{
                answer['recommendation']}\n\n"

        cell = {
            "Текст публикации": text,
            "Наличие нарушений": "Присутствуют 🚨" if violations_flag else "Отсутствуют ✅",
            "Описание": descriptions,
            "Рекомендации": recommendations,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "Время ответа в мс": response_time_ms,
            "Ошибка": error,
        }

        now = datetime.datetime.now(MOSCOW_TZ).replace(tzinfo=None)
        logs_dir = Path(settings.ai_logs_dir)
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_name = logs_dir / \
            f"{now.strftime('%B').lower()}_logs_{now.year}.json"

        try:
            data = await load_data(file_name)

        except json.JSONDecodeError:
            backup = file_name.with_suffix(f".broken-{now:%Y%m%d%H%M%S}.json")
            file_name.rename(backup)
            logger.error(
                f"Файл логов повреждён, сохранён как {backup}, начинаю новый")
            data = []

        if not isinstance(data, list):
            data = []

        data.append(cell)
        await save_data(file_name, data)
    except Exception as e:
        logger.exception(f"Не удалось записать лог анализа: {e}")


def parse_fine(value: Any) -> int:
    """Максимальный штраф из значения модели.

    Модель может вернуть число, строку с диапазоном («от 100 000 до 500 000»)
    или null. Берём верхнюю границу: для диапазона — максимальное число.
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(int(value), 0)
    if isinstance(value, str):
        cleaned = (
            value.replace("\u00a0", " ")
            .replace("\u202f", " ")
            .replace(" ", "")
        )
        numbers = [int(number) for number in re.findall(r"\d+", cleaned)]
        return max(numbers) if numbers else 0
    return 0


def normalize_answers(raw: Any) -> list[dict]:
    """Приводит ответ модели к списку словарей с гарантированными полями и типами."""
    if isinstance(raw, dict):
        raw = raw.get("analysis", [])
    if not isinstance(raw, list):
        return []

    answers = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        answers.append({
            "violations": "Да" if item.get("violations") == "Да" else "Нет",
            "description": str(item.get("description") or ""),
            "fine": parse_fine(item.get("fine")),
            "recommendation": str(item.get("recommendation") or ""),
        })
    return answers
