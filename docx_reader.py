# docx_reader.py
"""Таблицы из .docx. Детерминированный разбор: структура Word, без OCR и конвертации."""
import pandas as pd


class DocxRejected(Exception):
    """Документ не содержит пригодных таблиц."""


def _norm(value):
    """Переносы внутри ячейки → один пробел; пустое → None."""
    if value is None:
        return None
    text = ' '.join(str(value).split())
    return text or None


def read_docx(path) -> pd.DataFrame:
    try:
        from docx import Document
    except ImportError as e:
        raise DocxRejected('Не установлен python-docx: pip install python-docx') from e

    try:
        document = Document(str(path))
    except Exception as e:
        raise DocxRejected(f'Не удалось открыть .docx: {e}') from e

    if not document.tables:
        raise DocxRejected(
            'В документе нет таблиц. Если заказ набран текстом или табуляцией, '
            'сохраните его в Excel.'
        )

    grid = []
    for index, table in enumerate(document.tables):
        if index:
            grid.append([])  # разделитель между таблицами документа
        for row in table.rows:
            cells = []
            prev_tc = None
            for cell in row.cells:
                # горизонтально объединённая ячейка повторяется — не дублируем текст
                if prev_tc is not None and cell._tc is prev_tc:
                    cells.append(None)
                else:
                    cells.append(_norm(cell.text))
                prev_tc = cell._tc
            if any(c for c in cells):
                grid.append(cells)

    if not grid:
        raise DocxRejected('Таблицы в документе пустые.')

    width = max(len(r) for r in grid)
    grid = [r + [None] * (width - len(r)) for r in grid]
    return pd.DataFrame(grid, dtype=object)
