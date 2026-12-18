from pathlib import Path
from app.database.schemas import Chunk
from app.database.functions.chunks.processing.xlsx import process_xlsx_file
from app.database.functions.chunks.processing.txt import process_txt_file


async def fill_chunks_table(folder_path: Path) -> list[Chunk]:
    """Обрабатывает XLSX- и TXT-файлы из указанной папки и возвращает общий список чанков."""
    chunks_list = []
    for xlsx_file in sorted(folder_path.glob("*.xlsx")):
        document_chunks: list[Chunk] = await process_xlsx_file(xlsx_file)
        chunks_list.extend(document_chunks)

    for txt_file in sorted(folder_path.glob("*.txt")):
        document_chunks: list[Chunk] = await process_txt_file(txt_file)
        chunks_list.extend(document_chunks)

    return chunks_list
