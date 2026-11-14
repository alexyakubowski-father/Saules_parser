# table_reader.py
"""Единая точка чтения заявки: любой формат → DataFrame с header=None.

Превью и парсер обязаны читать файл одинаково, поэтому чтение живёт только здесь.
Тяжёлые зависимости (python-docx, pdfplumber) импортируются лениво: без них
приложение照常 работает с Excel.
"""
from pathlib import Path

import pandas as pd

SUPPORTED_EXTENSIONS = {'.xlsx', '.xls', '.csv', '.docx', '.pdf'}

EXPLICIT_REJECTS = {
    '.doc': ('Старый формат Word (.doc) не поддерживается. '
             'Пересохраните документ как .docx или выгрузите заказ в Excel.'),
}


class TableReadError(Exception):
    """Файл нельзя прочитать или формат не поддерживается."""


def _read_csv(path: Path) -> pd.DataFrame:
    """Кодировка и разделитель определяются по началу файла."""
    for encoding in ('utf-8-sig', 'cp1251'):
        try:
            head = path.read_text(encoding=encoding)[:4096]
        except UnicodeDecodeError:
            continue
        sep = max((';', ',', '\t'), key=head.count)
        return pd.read_csv(path, header=None, encoding=encoding, sep=sep)
    raise TableReadError('Не удалось определить кодировку CSV (ожидались UTF-8 или CP1251).')


def read_table(file_path) -> pd.DataFrame:
    path = Path(file_path)
    ext = path.suffix.lower()

    if ext in EXPLICIT_REJECTS:
        raise TableReadError(EXPLICIT_REJECTS[ext])
    if ext not in SUPPORTED_EXTENSIONS:
        raise TableReadError(
            f'Формат {ext or "(без расширения)"} не поддерживается. '
            'Нужен Excel (.xlsx, .xls), CSV, Word (.docx) или PDF, '
            'напечатанный из учётной системы.'
        )

    try:
        if ext in ('.xlsx', '.xls'):
            return pd.read_excel(path, header=None)
        if ext == '.csv':
            return _read_csv(path)
        if ext == '.docx':
            from docx_reader import read_docx, DocxRejected
            try:
                return read_docx(path)
            except DocxRejected as e:
                raise TableReadError(str(e)) from e
        if ext == '.pdf':
            from pdf_reader import read_pdf, PdfRejected
            try:
                return read_pdf(path)
            except PdfRejected as e:
                raise TableReadError(str(e)) from e
    except TableReadError:
        raise
    except Exception as e:
        raise TableReadError(f'Не удалось прочитать файл: {e}') from e

    raise TableReadError(f'Формат {ext} не поддерживается.')
