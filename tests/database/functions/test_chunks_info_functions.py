import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
import numpy as np
import pandas as pd
import pytest
from app.database.functions.chunks import functions as fn, fill
from app.database.functions.chunks.processing import txt, xlsx
from app.database.functions.chunks.schemas import LegalBlock
from app.database.schemas import Chunk, SearchResult


def chunk(text, vector=(1, 0), name="Закон"):
    return Chunk(text=text, normative_name=name, embedding=np.array(vector, dtype=np.float32))


@pytest.fixture
def folder():
    with TemporaryDirectory(prefix="test-chunks-") as directory:
        yield Path(directory)


@pytest.fixture
def search_env(monkeypatch):
    docs = [chunk("A", (1, 0)), chunk("B", (0.8, 0)),
            chunk("C", (0.6, 0)), chunk("D", (0.5, 0))]
    embed = Mock(return_value=np.array([1, 0], dtype=np.float32))
    rerank = Mock()
    monkeypatch.setattr(fn, "chunks", docs)
    monkeypatch.setattr(fn, "matrix", np.vstack([c.embedding for c in docs]))
    monkeypatch.setattr(fn, "embed_text", embed)
    monkeypatch.setattr(fn, "rerank_results", rerank)
    monkeypatch.setattr(fn, "logger", Mock())
    return SimpleNamespace(docs=docs, embed=embed, rerank=rerank)


class TestSearch:
    def test_select_and_rerank_candidates(self, search_env):
        env = search_env
        env.rerank.return_value = [(1, 0.99), (0, 0.8)]

        results = fn.search("Запрос", top_k=1, count_rerank=2, similarity=0.5)

        env.embed.assert_called_once_with("Запрос")
        env.rerank.assert_called_once_with("Запрос", env.docs, [0, 1])
        assert len(results) == 1
        assert results[0].chunk.text == "B"
        assert results[0].embedding_score == pytest.approx(0.8)
        assert results[0].rerank_score == pytest.approx(0.99)

    def test_similarity_threshold(self, search_env):
        env = search_env
        env.rerank.return_value = [(0, 0.9), (1, 0.8), (2, 0.7)]

        results = fn.search("Запрос", count_rerank=10, similarity=0.5)

        assert env.rerank.call_args.args[2] == [0, 1, 2]
        assert [r.chunk.text for r in results] == ["A", "B", "C"]

    def test_no_candidates(self, search_env):
        assert fn.search("Запрос", similarity=1.0) == []
        search_env.rerank.assert_not_called()


@pytest.fixture
def chunks_db(monkeypatch):
    # SQLite существует только в RAM; close() полностью уничтожает БД.
    monkeypatch.setattr(fn, "chunks", [])
    monkeypatch.setattr(fn, "matrix", None)
    monkeypatch.setattr(fn, "settings", SimpleNamespace(docs_dir=Path("unused-test-docs")))
    monkeypatch.setattr(fn, "logger", Mock())
    fill_table = AsyncMock()
    monkeypatch.setattr(fn, "fill_chunks_table", fill_table)

    with closing(sqlite3.connect(":memory:")) as conn:
        yield SimpleNamespace(conn=conn, fill=fill_table)


@pytest.mark.asyncio
class TestInitChunks:
    async def test_fill_empty_table_and_load_matrix(self, chunks_db):
        env = chunks_db
        env.fill.return_value = [chunk("A"), chunk("B", (0, 1))]

        await fn.init_chunks(env.conn)

        env.fill.assert_awaited_once_with(fn.settings.docs_dir)
        assert [c.text for c in fn.chunks] == ["A", "B"]
        assert [c.id for c in fn.chunks] == [1, 2]
        np.testing.assert_array_equal(fn.matrix, [[1, 0], [0, 1]])
        assert fn.matrix.dtype == np.float32
        assert env.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 2

        # Повторный запуск не должен заново заполнять таблицу.
        await fn.init_chunks(env.conn)
        env.fill.assert_awaited_once()
        assert env.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 2

    async def test_empty_knowledge_base(self, chunks_db):
        chunks_db.fill.return_value = []

        with pytest.raises(RuntimeError, match="База знаний пуста"):
            await fn.init_chunks(chunks_db.conn)

        assert fn.chunks == []


@pytest.mark.asyncio
class TestVectorDatabaseLawSearch:
    async def test_remove_duplicates_preserve_order(self, monkeypatch):
        def result(text, score):
            return SearchResult(chunk=chunk(text), embedding_score=score, rerank_score=score)

        search = Mock(return_value=[result("A", 0.9), result("B", 0.8), result("A", 0.6)])
        monkeypatch.setattr(fn, "search", search)
        monkeypatch.setattr(fn, "logger", Mock())

        results = await fn.vector_database_law_search("Запрос")

        search.assert_called_once_with("Запрос", 3, 50, 0.5)
        assert [r.chunk.text for r in results] == ["A", "B"]
        assert results[0].rerank_score == 0.9

    async def test_search_error(self, monkeypatch):
        logger = Mock()
        monkeypatch.setattr(fn, "search", Mock(side_effect=RuntimeError("search failed")))
        monkeypatch.setattr(fn, "logger", logger)

        assert await fn.vector_database_law_search("Запрос") == []
        logger.warning.assert_called_once()


@pytest.mark.asyncio
class TestFillChunksTable:
    async def test_process_supported_files_in_order(self, monkeypatch, folder):
        for name in ("b.xlsx", "a.xlsx", "b.txt", "a.txt", "ignore.pdf"):
            (folder / name).touch()

        process_xlsx = AsyncMock(side_effect=lambda path: [chunk(path.name)])
        process_txt = AsyncMock(side_effect=lambda path: [chunk(path.name)])
        monkeypatch.setattr(fill, "process_xlsx_file", process_xlsx)
        monkeypatch.setattr(fill, "process_txt_file", process_txt)

        results = await fill.fill_chunks_table(folder)

        assert [c.text for c in results] == ["a.xlsx", "b.xlsx", "a.txt", "b.txt"]
        assert process_xlsx.await_args_list == [call(folder / "a.xlsx"), call(folder / "b.xlsx")]
        assert process_txt.await_args_list == [call(folder / "a.txt"), call(folder / "b.txt")]

    async def test_empty_folder(self, folder):
        assert await fill.fill_chunks_table(folder) == []


@pytest.mark.asyncio
class TestProcessXlsxFile:
    async def test_convert_rows_to_chunks(self, monkeypatch, folder):
        path = folder / "law.xlsx"
        pd.DataFrame({"Название": ["Закон 1", "Закон 2"], "Текст": ["A", "B"]}).to_excel(path, index=False)
        embed = Mock(return_value=np.array([[1, 0], [0, 1]], dtype=np.float32))
        monkeypatch.setattr(xlsx, "embed_texts", embed)

        results = await xlsx.process_xlsx_file(path)

        embed.assert_called_once_with(["A", "B"])
        assert [(c.normative_name, c.text) for c in results] == [("Закон 1", "A"), ("Закон 2", "B")]
        np.testing.assert_array_equal(results[1].embedding, [0, 1])

    async def test_embedding_count_mismatch(self, monkeypatch, folder):
        path = folder / "law.xlsx"
        pd.DataFrame({"Название": ["Закон 1", "Закон 2"], "Текст": ["A", "B"]}).to_excel(path, index=False)
        monkeypatch.setattr(xlsx, "embed_texts", Mock(return_value=np.array([[1, 0]], dtype=np.float32)))

        with pytest.raises(ValueError):
            await xlsx.process_xlsx_file(path)


@pytest.fixture
def txt_models(monkeypatch):
    # Подсчёт слов имитирует токенизацию, не загружая ONNX/токенизатор.
    monkeypatch.setattr(txt, "count_tokens", lambda text: len(text.split()))
    monkeypatch.setattr(txt, "count_tokens_batch", lambda texts: [len(t.split()) for t in texts])
    embed = Mock(side_effect=lambda texts: np.tile([1.0, 0.0], (len(texts), 1)))
    monkeypatch.setattr(txt, "embed_texts", embed)
    return embed


class TestTextChunking:
    def test_clean_text(self):
        assert txt.clean_text("  A\r\n\tB\xa0  C\r\n\n\n D  ") == "A\nB C\n\nD"

    def test_split_article_preserves_context(self):
        blocks = txt.split_article(
            "Статья 1. Требования\n1. Общие правила\n1) Пункт\nа) Подпункт\nб) Второй подпункт\n2. Другая часть",
            "Закон",
        )

        assert [b.text for b in blocks] == ["а) Подпункт", "б) Второй подпункт", "2. Другая часть"]
        assert blocks[0].context == ("1. Общие правила", "1) Пункт")
        assert all(b.document_title == "Закон" and b.article_title == "Статья 1. Требования" for b in blocks)
        assert blocks[-1].context == ()

    def test_split_long_block_preserves_text_and_limit(self, txt_models):
        for original in ("один два\n\nтри четыре пять", "Первое предложение. Второе предложение.",
                         "один два три четыре пять шесть семь"):
            pieces = txt.split_long_block(original, lambda value: "Закон " + value, target=4, limit=4)
            assert " ".join(pieces).split() == original.split()
            assert all(len(("Закон " + p).split()) <= 4 for p in pieces)

    def test_pack_blocks_groups_same_context(self, txt_models):
        blocks = [
            LegalBlock(text="Первый пункт", document_title="Закон", article_title="Статья 1"),
            LegalBlock(text="Второй пункт", document_title="Закон", article_title="Статья 1"),
            LegalBlock(text="Третий пункт", document_title="Закон", article_title="Статья 2"),
        ]

        assert txt.pack_blocks(blocks) == [
            "Закон\nСтатья 1\nПервый пункт\nВторой пункт",
            "Закон\nСтатья 2\nТретий пункт",
        ]

    def test_context_too_large(self, txt_models):
        with pytest.raises(ValueError, match="не влезает"):
            txt.split_long_block("слово", lambda value: "один два три четыре " + value, target=3, limit=3)


@pytest.mark.asyncio
class TestProcessTxtFile:
    async def test_convert_legal_document_to_chunks(self, folder, txt_models):
        path = folder / "law.txt"
        path.write_text("# [ТИП_ДОКУМЕНТА]: Закон\nСтатья 1. Требования\n1. Общие правила\n1) Условие",
                        encoding="utf-8")

        results = await txt.process_txt_file(path)

        assert len(results) == 1
        assert "Статья 1. Требования" in results[0].text
        assert "1. Общие правила" in results[0].text
        assert "1) Условие" in results[0].text
        txt_models.assert_called_once_with([results[0].text])
        np.testing.assert_array_equal(results[0].embedding, [1, 0])

    async def test_reject_oversized_chunk(self, monkeypatch, folder, txt_models):
        path = folder / "law.txt"
        path.write_text("Закон\nСтатья 1. Требования\n1. Правило", encoding="utf-8")
        monkeypatch.setattr(txt, "count_tokens_batch", lambda texts: [txt.MAX_CHUNK_TOKENS + 1] * len(texts))

        with pytest.raises(ValueError, match="Чанк"):
            await txt.process_txt_file(path)
        txt_models.assert_not_called()
