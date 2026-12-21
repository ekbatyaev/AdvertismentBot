from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
import numpy as np
import pytest
from app.database.models import config, functions as fn
from app.database.schemas import Chunk


@pytest.fixture
def folder():
    with TemporaryDirectory(prefix="test-models-") as directory:
        yield Path(directory)


def encoding(ids, type_ids=None):
    return SimpleNamespace(
        ids=ids, attention_mask=[1] * len(ids),
        type_ids=type_ids if type_ids is not None else [0] * len(ids),
    )


@pytest.fixture
def model_state(monkeypatch):
    # Изолируем все глобальные модели и токенизаторы, не загружая ONNX.
    for name in (
        "embedding_model", "embedding_tokenizer", "embedding_counting_tokenizer",
        "embedding_dim", "reranker_model", "reranker_tokenizer",
    ):
        monkeypatch.setattr(config, name, None)
    monkeypatch.setattr(config, "reranker_input_names", set())
    monkeypatch.setattr(config, "reranker_pad_id", 0)
    monkeypatch.setattr(config, "logger", Mock())
    monkeypatch.setattr(fn, "logger", Mock())


class TestTokenCounting:
    def test_count_tokens(self, model_state, monkeypatch):
        tokenizer = Mock()
        tokenizer.encode.return_value = encoding([101, 5, 102])
        tokenizer.encode_batch.return_value = [encoding([101, 5, 102]), encoding([101, 102])]
        monkeypatch.setattr(config, "embedding_counting_tokenizer", tokenizer)

        assert fn.count_tokens("текст") == 3
        assert fn.count_tokens_batch(["текст", ""]) == [3, 2]
        tokenizer.encode.assert_called_once_with("текст")
        tokenizer.encode_batch.assert_called_once_with(["текст", ""])

    def test_tokenizer_not_loaded(self, model_state):
        for function, value in ((fn.count_tokens, "текст"), (fn.count_tokens_batch, ["текст"])):
            with pytest.raises(RuntimeError, match="Токенизатор не загружен"):
                function(value)


@pytest.fixture
def embedding_env(model_state, monkeypatch):
    tokenizer = Mock()
    model = Mock()
    model.get_inputs.return_value = [
        SimpleNamespace(name=name) for name in ("input_ids", "attention_mask", "token_type_ids")
    ]
    monkeypatch.setattr(config, "embedding_model", model)
    monkeypatch.setattr(config, "embedding_tokenizer", tokenizer)
    monkeypatch.setattr(config, "embedding_dim", 2)
    return SimpleNamespace(model=model, tokenizer=tokenizer)


class TestEmbeddings:
    def test_batch_processing_and_normalization(self, embedding_env):
        env = embedding_env
        env.tokenizer.encode_batch.side_effect = [
            [encoding([1, 2]), encoding([3, 4])], [encoding([5, 6])],
        ]
        env.model.run.side_effect = [
            [np.array([[[3, 4], [9, 9]], [[0, 2], [9, 9]]], dtype=np.float32)],
            [np.array([[[-3, 0], [9, 9]]], dtype=np.float32)],
        ]

        vectors = fn.embed_texts(["A", "B", "C"], batch_size=2)

        np.testing.assert_allclose(vectors, [[0.6, 0.8], [0, 1], [-1, 0]])
        assert vectors.dtype == np.float32
        assert env.tokenizer.encode_batch.call_args_list == [call(["A", "B"]), call(["C"])]
        assert env.model.run.call_count == 2
        inputs = env.model.run.call_args_list[0].args[1]
        np.testing.assert_array_equal(inputs["input_ids"], [[1, 2], [3, 4]])
        np.testing.assert_array_equal(inputs["attention_mask"], [[1, 1], [1, 1]])
        np.testing.assert_array_equal(inputs["token_type_ids"], [[0, 0], [0, 0]])
        assert inputs["input_ids"].dtype == np.int64

    def test_empty_input(self, embedding_env):
        vectors = fn.embed_texts([])
        assert vectors.shape == (0, 2) and vectors.dtype == np.float32
        embedding_env.model.run.assert_not_called()

    def test_model_not_loaded(self, model_state):
        with pytest.raises(RuntimeError, match="Embedding-модель не загружена"):
            fn.embed_texts(["A"])

    def test_single_text_wrapper(self, monkeypatch):
        embed = Mock(return_value=np.array([[0.6, 0.8]], dtype=np.float32))
        monkeypatch.setattr(fn, "embed_texts", embed)

        np.testing.assert_allclose(fn.embed_text("A"), [0.6, 0.8])
        embed.assert_called_once_with(["A"])


@pytest.fixture
def reranker_env(model_state, monkeypatch):
    tokenizer, model = Mock(), Mock()
    monkeypatch.setattr(config, "reranker_tokenizer", tokenizer)
    monkeypatch.setattr(config, "reranker_model", model)
    monkeypatch.setattr(config, "reranker_pad_id", 99)
    return SimpleNamespace(tokenizer=tokenizer, model=model,
                           docs=[Chunk(text=t, normative_name="Закон", embedding=np.array([1.0, 0.0]))
                                 for t in ("A", "B", "C")])


class TestReranker:
    def test_adaptive_batches_and_ranking(self, reranker_env, monkeypatch):
        env = reranker_env
        monkeypatch.setattr(config, "reranker_input_names", {"token_type_ids"})
        env.tokenizer.encode_batch.return_value = [
            encoding([21, 22, 23, 24, 25]), encoding([1, 2], [0, 1]), encoding([11, 12, 13]),
        ]
        env.model.run.side_effect = [[np.array([[2.0], [-1.0]])], [np.array([[0.5]])]]

        ranked = fn.rerank_results("Q", env.docs, [2, 0, 1], batch_size=3, max_batch_tokens=6)

        env.tokenizer.encode_batch.assert_called_once_with([("Q", "C"), ("Q", "A"), ("Q", "B")])
        assert [idx for idx, _ in ranked] == [0, 2, 1]
        np.testing.assert_allclose([score for _, score in ranked], 1 / (1 + np.exp(-np.array([2, .5, -1]))))
        assert env.model.run.call_count == 2
        first = env.model.run.call_args_list[0].args[1]
        np.testing.assert_array_equal(first["input_ids"], [[1, 2, 99], [11, 12, 13]])
        np.testing.assert_array_equal(first["attention_mask"], [[1, 1, 0], [1, 1, 1]])
        np.testing.assert_array_equal(first["token_type_ids"], [[0, 1, 0], [0, 0, 0]])

    def test_batch_size_and_stable_ties(self, reranker_env):
        env = reranker_env
        env.tokenizer.encode_batch.return_value = [encoding([1]), encoding([2])]
        env.model.run.side_effect = [[np.array([0.0])], [np.array([0.0])]]

        assert fn.rerank_results("Q", env.docs, [1, 0], batch_size=1) == [(1, 0.5), (0, 0.5)]
        assert env.model.run.call_count == 2
        assert "token_type_ids" not in env.model.run.call_args.args[1]

    def test_empty_candidates_and_invalid_configuration(self, model_state):
        assert fn.rerank_results("Q", [], []) == []
        for batch, tokens in ((0, 10), (1, 0)):
            with pytest.raises(ValueError, match="Invalid batch configuration"):
                fn.rerank_results("Q", [], [0], batch_size=batch, max_batch_tokens=tokens)

    def test_invalid_output_shape(self, reranker_env):
        env = reranker_env
        env.tokenizer.encode_batch.return_value = [encoding([1])]
        env.model.run.return_value = [np.array([1.0, 2.0])]

        with pytest.raises(RuntimeError, match="Unexpected reranker output shape"):
            fn.rerank_results("Q", env.docs, [0])


@pytest.fixture
def loader_env(model_state, monkeypatch, folder):
    for name in ("embedding", "reranker"):
        path = folder / name
        path.mkdir()
        (path / "model_quantized.onnx").touch()
        (path / "tokenizer.json").touch()
    monkeypatch.setattr(config, "settings", SimpleNamespace(
        embedding_model_dir=folder / "embedding", reranker_model_dir=folder / "reranker",
    ))
    model, tokenizer = Mock(), Mock()
    model.get_inputs.return_value = [SimpleNamespace(name="input_ids", shape=[None, None])]
    model.get_outputs.return_value = [SimpleNamespace(shape=[None, None, 2])]
    tokenizer.token_to_id.return_value = 7
    session = Mock(return_value=model)
    from_file = Mock(return_value=tokenizer)
    monkeypatch.setattr(config.ort, "InferenceSession", session)
    monkeypatch.setattr(config, "Tokenizer", SimpleNamespace(from_file=from_file))
    return SimpleNamespace(model=model, tokenizer=tokenizer, session=session, from_file=from_file)


class TestModelLoading:
    def test_load_embedding_and_skip_reload(self, loader_env):
        env = loader_env

        config.load_embedding_model()
        config.load_embedding_model()

        assert config.embedding_model is env.model
        assert config.embedding_tokenizer is env.tokenizer
        assert config.embedding_dim == 2
        env.session.assert_called_once()
        assert env.from_file.call_count == 2
        env.tokenizer.enable_truncation.assert_called_once_with(config.MAX_TOKENS_LENGTH)
        env.tokenizer.enable_padding.assert_called_once_with(pad_id=7, pad_token="<pad>")

    def test_load_reranker_and_skip_reload(self, loader_env):
        env = loader_env
        env.tokenizer.token_to_id.side_effect = [None, 7]

        config.load_reranker_model()
        config.load_reranker_model()

        assert config.reranker_model is env.model
        assert config.reranker_pad_id == 7
        assert config.reranker_input_names == {"input_ids"}
        env.session.assert_called_once()
        env.tokenizer.no_padding.assert_called_once()

    @pytest.mark.parametrize("kind", ["embedding", "reranker"])
    def test_missing_model_or_tokenizer(self, loader_env, kind):
        directory = getattr(config.settings, f"{kind}_model_dir")
        load = getattr(config, f"load_{kind}_model")
        model_file = directory / "model_quantized.onnx"
        model_file.unlink()
        with pytest.raises(FileNotFoundError):
            load()
        model_file.touch()
        (directory / "tokenizer.json").unlink()
        with pytest.raises(FileNotFoundError):
            load()
        loader_env.session.assert_not_called()

    def test_load_models_order(self, monkeypatch):
        calls = Mock()
        monkeypatch.setattr(config, "load_embedding_model", calls.embedding)
        monkeypatch.setattr(config, "load_reranker_model", calls.reranker)

        config.load_models()

        assert calls.mock_calls == [call.embedding(), call.reranker()]
