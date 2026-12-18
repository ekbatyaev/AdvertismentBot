from pathlib import Path
from app.database.models.functions import embed_texts
from app.database.schemas import Chunk
import pandas as pd


async def process_xlsx_file(file_path: Path) -> list[Chunk]:
    """
    Читает столбцы «Название» и «Текст» из Excel-файла.
    Вычисляет эмбеддинги текстов и возвращает по одному чанку на строку.
    """
    dataframe = pd.read_excel(file_path)
    embeddings = embed_texts(dataframe['Текст'].tolist())

    results = [
        Chunk(
            normative_name=cell['Название'],
            text=cell['Текст'],
            embedding=embedding,
        )
        for cell, embedding in zip(
            dataframe.to_dict(orient="records"),
            embeddings,
            strict=True,
        )
    ]

    return results
