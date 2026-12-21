import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from app.database.functions.channel_info import functions as fn
from app.schemas import BotChannelInfo
import pytest
import pytest_asyncio


class TestChannelLinks:
    def test_normalize_channel_link(self):
        cases = [
            (" HTTP://WWW.MAX.RU/Channel/?x=1#fragment ", "https://max.ru/Channel"),
            ("max.ru/channel/", "https://max.ru/channel"),
            ("https://web.max.ru/channel", "https://web.max.ru/channel"),
            ("", ""),
            ("   ", ""),
        ]
        for value, expected in cases:
            assert fn.normalize_channel_link(value) == expected, value

    def test_channel_alias(self):
        for link, expected in (
            ("https://max.ru/My_Channel/?x=1", "My_Channel"),
            ("https://web.max.ru/-123/", "-123"),
            ("", ""),
        ):
            assert fn.channel_alias(link) == expected, link

    def test_chat_id_from_link(self):
        for link, expected in (
            ("https://max.ru/123", -123),
            ("https://max.ru/-123/", -123),
            ("https://max.ru/channel", None),
            ("", None),
        ):
            assert fn.chat_id_from_link(link) == expected, link

    def test_is_channel_link(self):
        valid = ("max.ru/channel", "https://web.max.ru/-123", "https://max.ru/my-channel_1")
        invalid = ("", "https://example.com/channel", "https://max.ru/a/b",
                   "https://max.ru/", "https://max.ru/invalid!", "https://max.ru.evil.org/channel")

        for link in valid:
            assert fn.is_channel_link(link), link
        for link in invalid:
            assert not fn.is_channel_link(link), link


@pytest.fixture
def db_path(monkeypatch):
    # В отличие от tmp_path, этот каталог удаляется сразу после каждого теста,
    # включая файл БД и возможные SQLite journal/WAL/SHM.
    with TemporaryDirectory(prefix="test-channel-info-") as directory:
        path = Path(directory) / "channels.sqlite3"
        monkeypatch.setattr(fn, "settings", SimpleNamespace(database_path=path))
        monkeypatch.setattr(fn, "logger", Mock())
        yield path


@pytest_asyncio.fixture
async def database(db_path):
    with closing(sqlite3.connect(db_path)) as conn, conn:
        await fn.init_channel_info(conn)
    return db_path


def sample_channel():
    return BotChannelInfo(
        chat_id=-123, title="Тестовый канал", link="https://max.ru/Example",
        description="Описание", is_public=True,
    )


def insert_channel(path, channel):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO channelInfo (chat_id, title, link, description, is_public) "
            "VALUES (?, ?, ?, ?, ?)",
            (channel.chat_id, channel.title, channel.link, channel.description, channel.is_public),
        )


def select_channel(path, chat_id):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT chat_id, title, link, description, is_public FROM channelInfo WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()


@pytest.mark.asyncio
class TestChannelDatabase:
    async def test_initialize_database(self, db_path):
        with closing(sqlite3.connect(db_path)) as conn, conn:
            await fn.init_channel_info(conn)
            await fn.init_channel_info(conn)

            rows = conn.execute("SELECT chat_id, link FROM channelInfo").fetchall()
            assert set(rows) == {(c.chat_id, c.link) for c in fn.SEED_CHANNELS}
            assert len(rows) == len(fn.SEED_CHANNELS)
            indexes = conn.execute("PRAGMA index_list(channelInfo)").fetchall()
            assert any(row[1] == "idx_channelInfo_link" and row[2] == 1 for row in indexes)

    async def test_add_and_update_channel(self, database):
        channel = sample_channel()

        assert await fn.add_channel_info(channel)
        assert select_channel(database, channel.chat_id) == (
            -123, "Тестовый канал", "https://max.ru/Example", "Описание", 1,
        )

        updated = channel.model_copy(update={
            "title": "Новое название", "link": "https://max.ru/new",
            "description": None, "is_public": False,
        })
        assert await fn.add_channel_info(updated)
        assert select_channel(database, channel.chat_id) == (
            -123, "Новое название", "https://max.ru/new", None, 0,
        )

    async def test_duplicate_link(self, database):
        channel = sample_channel()
        insert_channel(database, channel)
        duplicate = channel.model_copy(update={"chat_id": -999})

        assert not await fn.add_channel_info(duplicate)
        assert select_channel(database, duplicate.chat_id) is None
        assert select_channel(database, channel.chat_id) is not None

    async def test_get_channel_by_chat_id(self, database):
        channel = sample_channel()
        insert_channel(database, channel)

        assert await fn.get_channel_by_chat_id(channel.chat_id) == channel
        assert await fn.get_channel_by_chat_id(-999) is None

    async def test_get_channel_by_link(self, database):
        channel = sample_channel()
        insert_channel(database, channel)

        for link in ("https://max.ru/Example", "https://web.max.ru/example/", "max.ru/EXAMPLE?x=1"):
            assert await fn.get_channel_by_link(link) == channel, link

        assert await fn.get_channel_by_link("https://max.ru/not_found") is None
        assert await fn.get_channel_by_link("") is None

    async def test_delete_channel(self, database):
        channel = sample_channel()
        insert_channel(database, channel)

        assert await fn.delete_channel_info(channel.chat_id)
        assert select_channel(database, channel.chat_id) is None
        assert not await fn.delete_channel_info(channel.chat_id)

    @pytest.mark.parametrize(
        ("operation", "expected"),
        [("get_by_id", None), ("get_by_link", None), ("add", False), ("delete", False)],
    )
    async def test_database_errors(self, db_path, operation, expected):
        # SQLite создаёт пустой временный файл, но таблица отсутствует.
        channel = sample_channel()
        actions = {
            "get_by_id": (fn.get_channel_by_chat_id, channel.chat_id),
            "get_by_link": (fn.get_channel_by_link, channel.link),
            "add": (fn.add_channel_info, channel),
            "delete": (fn.delete_channel_info, channel.chat_id),
        }
        action, argument = actions[operation]

        assert await action(argument) is expected
