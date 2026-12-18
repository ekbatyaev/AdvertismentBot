from time import perf_counter
from app.database.models import config
from app.database.schemas import Chunk
from app.settings import logger
import numpy as np


def count_tokens(text: str) -> int:
    """Возвращает число токенов в тексте с учётом служебных токенов."""
    if config.embedding_counting_tokenizer is None:
        raise RuntimeError("Токенизатор не загружен, вызовите load_embedding_model()")
    return len(config.embedding_counting_tokenizer.encode(text).ids)


def count_tokens_batch(texts: list[str]) -> list[int]:
    """
    Подсчитывает токены для списка текстов одним вызовом токенизатора.
    Возвращает количества в порядке входных текстов.
    """
    if config.embedding_counting_tokenizer is None:
        raise RuntimeError("Токенизатор не загружен, вызовите load_embedding_model()")
    return [len(e.ids) for e in config.embedding_counting_tokenizer.encode_batch(texts)]


def embed_texts(texts: list[str], batch_size: int = config.EMBEDDING_BATCH_SIZE) -> np.ndarray:
    """
    Вычисляет эмбеддинги текстов пакетами и нормализует каждый вектор.
    Возвращает матрицу float32 с одним вектором на текст в исходном порядке.
    """
    if config.embedding_model is None or config.embedding_tokenizer is None:
        raise RuntimeError("Embedding-модель не загружена, вызовите load_embedding_model()")
    if not texts:
        return np.empty((0, config.embedding_dim), dtype=np.float32)

    input_names = {i.name for i in config.embedding_model.get_inputs()}
    result = []

    for start in range(0, len(texts), batch_size):
        batch = config.embedding_tokenizer.encode_batch(texts[start:start + batch_size])

        inputs = {
            "input_ids": np.array([e.ids for e in batch], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in batch], dtype=np.int64),
        }
        if "token_type_ids" in input_names:
            inputs["token_type_ids"] = np.zeros_like(inputs["input_ids"])

        last_hidden_state = config.embedding_model.run(None, inputs)[0]   # (batch, seq_len, dim)
        vectors = last_hidden_state[:, 0]                # CLS-токен, как у bge-m3
        vectors = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
        result.append(vectors)

    return np.vstack(result).astype(np.float32)


def embed_text(text: str) -> np.ndarray:
    """Возвращает нормализованный вектор эмбеддинга для одного текста."""
    return embed_texts([text])[0]


def rerank_results(
    query: str,
    chunks: list[Chunk],
    founded: list[int],
    batch_size: int = config.RERANKER_BATCH_SIZE,
    max_batch_tokens: int = config.RERANKER_MAX_BATCH_TOKENS,
) -> list[tuple[int, float]]:
    """
    Оценивает релевантность найденных чанков запросу, группируя пары по длине для пакетной обработки.
    Возвращает индексы чанков и оценки после сигмоиды в порядке убывания исходных оценок модели.
    """

    if not founded:
        return []

    if batch_size < 1 or max_batch_tokens < 1:
        raise ValueError("Invalid batch configuration")

    started = perf_counter()

    # 1. Формируем пары query + document.
    pairs = [
        (query, chunks[idx].text)
        for idx in founded
    ]

    # 2. Токенизируем все пары за один вызов.
    encodings = config.reranker_tokenizer.encode_batch(
        pairs
    )

    lengths = np.asarray(
        [len(item.ids) for item in encodings],
        dtype=np.int32,
    )

    tokenizer_time = perf_counter() - started

    # 3. Сортируем пары по количеству токенов.
    order = np.argsort(lengths, kind="stable")

    scores = np.empty(len(pairs), dtype=np.float32)

    inference_time = 0.0
    batch_count = 0
    processed_tokens = 0

    position = 0

    # 4. Формируем адаптивные батчи.
    while position < len(order):

        end = position + 1

        while end < len(order):

            next_batch_size = end - position + 1
            next_max_length = int(lengths[order[end]])

            if next_batch_size > batch_size:
                break

            if (
                next_batch_size * next_max_length
                > max_batch_tokens
            ):
                break

            end += 1

        batch_indices = order[position:end]

        current_batch_size = len(batch_indices)
        max_length = int(lengths[batch_indices[-1]])

        shape = (current_batch_size, max_length)

        # 5. Создаем массивы сразу нужного размера.
        input_ids = np.full(
            shape,
            config.reranker_pad_id,
            dtype=np.int64,
        )

        attention_mask = np.zeros(
            shape,
            dtype=np.int64,
        )

        use_token_type_ids = (
            "token_type_ids"
            in config.reranker_input_names
        )

        if use_token_type_ids:
            token_type_ids = np.zeros(
                shape,
                dtype=np.int64,
            )

        # 6. Заполняем последовательности.
        for row, idx in enumerate(batch_indices):

            encoding = encodings[idx]
            length = int(lengths[idx])

            input_ids[row, :length] = encoding.ids

            attention_mask[row, :length] = (
                encoding.attention_mask
            )

            if use_token_type_ids:
                token_type_ids[row, :length] = (
                    encoding.type_ids
                )

        inputs = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }

        if use_token_type_ids:
            inputs["token_type_ids"] = token_type_ids

        # 7. Один вызов модели на весь батч.
        inference_started = perf_counter()

        logits = config.reranker_model.run(
            None,
            inputs,
        )[0].reshape(-1)

        inference_time += (
            perf_counter() - inference_started
        )

        if len(logits) != current_batch_size:
            raise RuntimeError(
                "Unexpected reranker output shape"
            )

        # 8. Восстанавливаем исходный порядок.
        scores[batch_indices] = logits

        batch_count += 1
        processed_tokens += (
            current_batch_size * max_length
        )

        position = end

    # 9. Нормализуем scores одним вызовом.
    normalized_scores = 1.0 / (
        1.0 + np.exp(-np.clip(scores, -80, 80))
    )

    # 10. Сортируем по исходным logits.
    ranked_indices = np.argsort(
        -scores,
        kind="stable",
    )

    ranked = [
        (
            int(founded[idx]),
            float(normalized_scores[idx]),
        )
        for idx in ranked_indices
    ]

    useful_tokens = int(lengths.sum())

    padding_ratio = (
        1.0 - useful_tokens / processed_tokens
        if processed_tokens
        else 0.0
    )

    logger.debug(
        "RERANK DONE | pairs={} | batches={} | "
        "tokens_min={} | tokens_max={} | "
        "tokens_avg={:.1f} | "
        "useful_tokens={} | processed_tokens={} | "
        "padding={:.1%} | tokenizer={:.3f}s | "
        "inference={:.3f}s | total={:.3f}s",
        len(pairs),
        batch_count,
        int(lengths.min()),
        int(lengths.max()),
        float(lengths.mean()),
        useful_tokens,
        processed_tokens,
        padding_ratio,
        tokenizer_time,
        inference_time,
        perf_counter() - started,
    )

    return ranked
