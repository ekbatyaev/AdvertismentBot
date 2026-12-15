class LLMClientError(Exception):
    """Базовое исключение клиента."""


class LLMRequestError(LLMClientError):
    """Не удалось получить корректный ответ после всех попыток."""


class LLMResponseParseError(LLMClientError):
    """Ответ модели пришёл, но его не удалось распарсить в ожидаемый формат."""


class LLMBadResponseError(LLMClientError):
    """Запрос завершился со статусом failed/incomplete (например, модель не найдена)."""
