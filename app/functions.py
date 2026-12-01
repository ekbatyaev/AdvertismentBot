from app.ai.clients.errors import LLMRequestError
from app.ai.transformator.task import create_database_queries
from app.ai.analyzer.task import analyze_text
from app.database.functions.chunks.functions import search
from app.database.schemas import SearchResult
from app.settings import logger
import asyncio


async def vector_database_law_search(text: str) -> list[SearchResult]:
    """
    Находит выдержки из базы знаний и собирает их в контекст для промпта.
    При ошибке поиска возвращает пустую строку — анализ продолжается без контекста.
    """
    try:
        founded_chunks: list[SearchResult] = await asyncio.to_thread(
            search, text, 3, 50, 0.5)
    except Exception as e:
        logger.warning(
            f"Поиск по базе знаний не удался, анализ без контекста: {e}")
        return []

    unique: list[SearchResult] = []
    seen: set[str] = set()
    for cell in founded_chunks:
        if cell.chunk.text in seen:
            continue
        seen.add(cell.chunk.text)
        unique.append(cell)

    logger.info(
        f"Найдено выдержек в базе знаний: {len(unique)} ")
    return unique


async def get_text_analysis(text) -> list[dict]:
    # Обращение в локальную ллм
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
