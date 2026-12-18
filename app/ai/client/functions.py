import re
import json
from typing import Any
from app.ai.client.errors import LLMResponseParseError

_CODE_FENCE_RE = re.compile(
    r"^```(?:json)?\s*|\s*```$",
    re.IGNORECASE | re.MULTILINE)


def extract_json(content: str) -> Any:
    """
    Разбирает JSON из ответа модели, предварительно убрав Markdown-ограждение.
    Если ответ целиком не разбирается, пытается извлечь JSON-объект из окружающего текста.
    При неудаче выбрасывает LLMResponseParseError.
    """
    cleaned = content.strip()

    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = cleaned[start: end + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError as e:
            raise LLMResponseParseError(
                f"Не удалось распарсить content как JSON: {content!r}"
            ) from e

    raise LLMResponseParseError(
        f"Не удалось распарсить content как JSON: {
            content!r}")
