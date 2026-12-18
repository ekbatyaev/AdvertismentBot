import json
from pathlib import Path
import tempfile
import os


async def load_data(data_file):
    """
    Загружает данные из JSON-файла в UTF-8.
    Возвращает пустой список, если файл отсутствует.
    """
    try:
        with open(data_file, 'r', encoding='utf-8') as file:
            return json.load(file)
    except FileNotFoundError:
        return []


async def save_data(data_file, data):
    """
    Записывает данные во временный JSON-файл и атомарно заменяет им целевой файл.
    При ошибке удаляет временный файл и повторно возбуждает исключение.
    """
    data_file = Path(data_file)
    fd, tmp_path = tempfile.mkstemp(
        dir=data_file.parent, prefix=f".{
            data_file.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=4)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp_path, data_file)
    except BaseException:
        Path(tmp_path).unlink(missing_ok=True)
        raise
