from app.settings import settings, logger
from typing import Optional
import onnxruntime as ort
from tokenizers import Tokenizer


# Глобальные переменные эмбеддинг модели
embedding_model: Optional[ort.InferenceSession] = None
embedding_tokenizer: Optional[Tokenizer] = None
embedding_counting_tokenizer: Optional[Tokenizer] = None
embedding_dim: Optional[int] = None
EMBEDDING_BATCH_SIZE = 10

MAX_TOKENS_LENGTH = 1024


# Глобальные переменные реранкинг модели
reranker_model: Optional[ort.InferenceSession] = None
reranker_tokenizer: Optional[Tokenizer] = None
reranker_input_names: set[str] = set()
reranker_pad_id: int = 0

RERANKER_BATCH_SIZE = 4
RERANKER_MAX_TOKENS_LENGTH = 1024
RERANKER_MAX_BATCH_TOKENS = 2048
RERANKER_THREADS = 4


def load_embedding_model() -> None:
    """
    Загружает ONNX-модель эмбеддингов для CPU и определяет размерность её выхода.
    Настраивает отдельные токенизаторы для подсчёта токенов и построения эмбеддингов.
    """
    global embedding_model, embedding_tokenizer, \
        embedding_dim, embedding_counting_tokenizer

    if embedding_model is not None:
        return

    model_path = settings.embedding_model_dir / "model_quantized.onnx"
    tokenizer_path = settings.embedding_model_dir / "tokenizer.json"

    if not model_path.is_file():
        raise FileNotFoundError(f"Embedding-модель не найдена: {model_path}")
    if not tokenizer_path.is_file():
        raise FileNotFoundError(f"Токенизатор не найден: {tokenizer_path}")

    logger.info(f"Загрузка embedding-модели: {model_path}")
    embedding_model = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])

    embedding_counting_tokenizer = Tokenizer.from_file(str(tokenizer_path))

    embedding_tokenizer = Tokenizer.from_file(str(tokenizer_path))
    embedding_tokenizer.enable_truncation(MAX_TOKENS_LENGTH)
    pad_id = embedding_tokenizer.token_to_id("<pad>")
    embedding_tokenizer.enable_padding(pad_id=pad_id if pad_id is not None else 1, pad_token="<pad>")

    embedding_dim = embedding_model.get_outputs()[0].shape[-1]
    if not isinstance(embedding_dim, int):
        raise RuntimeError("Не удалось определить размерность embedding-модели")
    logger.info(f"Embedding-модель загружена. Размерность: {embedding_dim}")


def load_reranker_model() -> None:
    """
    Загружает ONNX-реранкер для CPU и настраивает усечение текста в токенизаторе.
    Сохраняет идентификатор PAD-токена и имена входов модели.
    """
    global reranker_model, reranker_tokenizer
    global reranker_input_names, reranker_pad_id

    if reranker_model is not None:
        return

    model_path = settings.reranker_model_dir / "model_quantized.onnx"
    tokenizer_path = settings.reranker_model_dir / "tokenizer.json"

    if not model_path.is_file():
        raise FileNotFoundError(model_path)

    if not tokenizer_path.is_file():
        raise FileNotFoundError(tokenizer_path)

    reranker_tokenizer = Tokenizer.from_file(
        str(tokenizer_path)
    )

    reranker_tokenizer.enable_truncation(
        max_length=RERANKER_MAX_TOKENS_LENGTH
    )

    # Padding будем выполнять самостоятельно
    # после группировки по длине.
    reranker_tokenizer.no_padding()

    pad_id = reranker_tokenizer.token_to_id("[PAD]")

    if pad_id is None:
        pad_id = reranker_tokenizer.token_to_id("<pad>")

    if pad_id is None:
        raise RuntimeError(
            "Не удалось определить PAD-токен реранкера"
        )

    reranker_pad_id = pad_id

    options = ort.SessionOptions()

    options.intra_op_num_threads = RERANKER_THREADS
    options.inter_op_num_threads = 1

    options.execution_mode = (
        ort.ExecutionMode.ORT_SEQUENTIAL
    )

    options.graph_optimization_level = (
        ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    )

    reranker_model = ort.InferenceSession(
        str(model_path),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )

    reranker_input_names = {
        item.name
        for item in reranker_model.get_inputs()
    }

    logger.debug(
        "RERANKER LOADED | batch_size={} | "
        "max_length={} | max_batch_tokens={} | "
        "threads={} | pad_id={}",
        RERANKER_BATCH_SIZE,
        RERANKER_MAX_TOKENS_LENGTH,
        RERANKER_MAX_BATCH_TOKENS,
        RERANKER_THREADS,
        reranker_pad_id,
    )

    for item in reranker_model.get_inputs():
        logger.debug(
            "RERANKER INPUT | name={} | shape={}",
            item.name,
            item.shape,
        )


def load_models() -> None:
    """Последовательно загружает модель эмбеддингов и реранкер."""
    load_embedding_model()
    load_reranker_model()
