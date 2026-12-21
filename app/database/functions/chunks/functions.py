import asyncio
from time import perf_counter
import numpy as np
from app.database.models.functions import embed_text, rerank_results
from app.database.schemas import Chunk, SearchResult
from app.settings import settings, logger
from app.database.functions.chunks.fill import fill_chunks_table
from typing import Optional


chunks: list[Chunk] = []                 # все куски в памяти
matrix: Optional[np.ndarray] = None      # их векторы одной матрицей (n, 1024) для быстрого поиска


def search(
    query: str,
    top_k: int = 5,
    count_rerank: int = 20,
    similarity: float = 0.45,
) -> list[SearchResult]:
    """
    Отбирает до count_rerank чанков с наибольшим сходством с запросом выше порога similarity.
    Переранжирует кандидатов и возвращает до top_k результатов с оценками сходства и переранжирования.
    """

    started = perf_counter()

    emb_scores = matrix @ embed_text(query)

    emb_sorted = np.argsort(
        emb_scores
    )[::-1][:count_rerank]

    emb_best = [
        int(idx)
        for idx in emb_sorted
        if emb_scores[idx] > similarity
    ]

    embedding_time = perf_counter() - started

    if not emb_best:
        return []

    logger.debug(
        "EMBEDDING SEARCH | candidates={} | "
        "score_max={:.4f} | score_min={:.4f} | "
        "elapsed={:.3f}s",
        len(emb_best),
        float(emb_scores[emb_best[0]]),
        float(emb_scores[emb_best[-1]]),
        embedding_time,
    )

    ranked = rerank_results(
        query,
        chunks,
        emb_best,
    )[:top_k]

    logger.debug(
        "SEARCH DONE | candidates={} | "
        "results={} | elapsed={:.3f}s",
        len(emb_best),
        len(ranked),
        perf_counter() - started,
    )

    return [
        SearchResult(
            chunk=chunks[idx],
            embedding_score=float(emb_scores[idx]),
            rerank_score=score,
        )
        for idx, score in ranked
    ]


async def init_chunks(conn) -> None:
    """
    Создаёт таблицу chunks и заполняет её чанками из документов, если она пуста.
    Загружает чанки и матрицу эмбеддингов в память для поиска.
    Если база знаний пуста, возбуждает RuntimeError.
    """
    global chunks, matrix

    # Создание таблицы чанков
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY,
            text TEXT NOT NULL,
            normative_name TEXT NOT NULL,
            embedding BLOB NOT NULL
        )
    """)

    # Если таблица пустая — формируем чанки и эмбеддинги
    if conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0:
        rows: list[Chunk] = await fill_chunks_table(settings.docs_dir)

        conn.executemany(
            "INSERT INTO chunks (text, normative_name, embedding) VALUES (?, ?, ?)",
            [
                (
                    row.text,
                    row.normative_name,
                    row.embedding.astype(np.float32).tobytes(),
                )
                for row in rows
            ],
        )
        conn.commit()

    # Загружаем чанки в оперативную память
    chunks = [
        Chunk(
            id=id_,
            text=text,
            normative_name=normative_name,
            embedding=np.frombuffer(blob, dtype=np.float32),
        )
        for id_, text, normative_name, blob in conn.execute(
            "SELECT id, text, normative_name, embedding FROM chunks"
        )
    ]

    if not chunks:
        raise RuntimeError(
            f"База знаний пуста: в {settings.docs_dir} "
            f"не найдено ни одного документа"
        )

    matrix = np.vstack([chunk.embedding for chunk in chunks])

    logger.info(f"База знаний загружена: {len(chunks)} чанков")


async def vector_database_law_search(text: str) -> list[SearchResult]:
    """
    Ищет правовые выдержки в векторной базе знаний и устраняя найденные дубликаты.
    При ошибке поиска возвращает пустой список.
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
