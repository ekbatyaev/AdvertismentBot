from app.ai.client.errors import LLMRequestError
from app.ai.transformator.task import create_database_queries
from app.ai.analyzer.task import analyze_text
from app.database.functions.chunks.functions import vector_database_law_search
from app.settings import logger
import asyncio


async def get_text_analysis(text) -> list[dict]:
    """
    Формирует поисковые запросы по рекламному тексту и параллельно ищет правовые выдержки.
    При ошибке LLMRequestError использует исходный текст как поисковый запрос.
    Объединяет уникальные выдержки и возвращает результаты анализа текста с их учётом.
    """
    try:
        queries: list[str] = await create_database_queries(text=text, temperature=0.0)
    except LLMRequestError as e:
        logger.warning(f"Модель для обработки текстового запроса не работает: {e}")
        queries = [text]

    # Поиск в бд
    list_reference_info = await asyncio.gather(*(vector_database_law_search(query) for query in queries))

    unique_references = list(dict.fromkeys(
        cell.chunk.text
        for group in list_reference_info
        for cell in group
    ))

    reference_information = "\n\n".join(
        f"[Выдержка {i}]\n{
            reference}"
        for i, reference in enumerate(unique_references, start=1)
    )
    # Анализ текстов
    answers: list[dict] = await analyze_text(text=text,
                                             reference=reference_information,
                                             temperature=0.2)
    return answers
