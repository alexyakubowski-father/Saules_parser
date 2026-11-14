# pdf_reader.py
"""Таблицы из PDF, напечатанного программой (1С и подобные).

Сканы отсекаем на входе. OCR не подключаем ни в каком виде.
При сомнении в типе файла — отказ.
"""
import pandas as pd

IMAGE_COVERAGE_LIMIT = 0.5   # доля страницы под растром, выше — считаем сканом
MIN_TEXT_CHARS = 20          # минимум символов текстового слоя на документ

LINES_SETTINGS = {
    'vertical_strategy': 'lines',
    'horizontal_strategy': 'lines',
    'snap_tolerance': 3,
    'join_tolerance': 3,
    'edge_min_length': 12,
    'intersection_tolerance': 5,
}

TEXT_SETTINGS = {
    'vertical_strategy': 'text',
    'horizontal_strategy': 'text',
    'text_x_tolerance': 2,
    'text_y_tolerance': 2,
}


class PdfRejected(Exception):
    """PDF не подходит: скан, нет текстового слоя или нет таблиц."""


def _norm(value):
    if value is None:
        return None
    text = ' '.join(str(value).split())
    return text or None


def _image_coverage(page) -> float:
    page_area = float(page.width) * float(page.height)
    if page_area <= 0:
        return 0.0
    total = 0.0
    for img in page.images:
        w = max(0.0, min(img['x1'], page.width) - max(img['x0'], 0.0))
        h = max(0.0, min(img['bottom'], page.height) - max(img['top'], 0.0))
        total += w * h
    return total / page_area


def _signature(row) -> tuple:
    return tuple((c or '').strip().lower() for c in row)


def read_pdf(path) -> pd.DataFrame:
    try:
        import pdfplumber
    except ImportError as e:
        raise PdfRejected('Не установлен pdfplumber: pip install pdfplumber') from e

    tables = []
    text_chars = 0
    used_text_strategy = False

    try:
        with pdfplumber.open(str(path)) as pdf:
            if not pdf.pages:
                raise PdfRejected('В PDF нет страниц.')

            for page in pdf.pages:
                if _image_coverage(page) > IMAGE_COVERAGE_LIMIT:
                    raise PdfRejected(
                        'PDF похож на скан: страница закрыта изображением. '
                        'Нужен PDF, напечатанный из учётной системы, или Excel.'
                    )
                text_chars += len(page.extract_text() or '')

                page_tables = page.extract_tables(LINES_SETTINGS)
                if not page_tables:
                    page_tables = page.extract_tables(TEXT_SETTINGS)
                    if page_tables:
                        used_text_strategy = True

                for table in page_tables:
                    rows = [[_norm(c) for c in row] for row in table]
                    rows = [r for r in rows if any(r)]
                    if rows:
                        tables.append(rows)
    except PdfRejected:
        raise
    except Exception as e:
        raise PdfRejected(f'Не удалось прочитать PDF: {e}') from e

    if text_chars < MIN_TEXT_CHARS:
        raise PdfRejected(
            'В PDF нет текстового слоя — вероятно, это скан. '
            'Нужен PDF, напечатанный из учётной системы, или Excel.'
        )
    if not tables:
        raise PdfRejected(
            'В PDF не найдено ни одной таблицы. '
            'Если заказ набран текстом без таблицы, сохраните его в Excel.'
        )

    # Склейка через страницы: повторяющуюся шапку выбрасываем
    header_signature = _signature(tables[0][0])
    merged = []
    for index, rows in enumerate(tables):
        for row in rows:
            if index > 0 and _signature(row) == header_signature:
                continue
            merged.append(row)

    width = max(len(r) for r in merged)
    grid = [r + [None] * (width - len(r)) for r in merged]
    df = pd.DataFrame(grid, dtype=object)

    if used_text_strategy:
        df.attrs['reader_warning'] = (
            'В PDF нет линий сетки — столбцы определены приблизительно. '
            'Проверьте положение плашек.'
        )
    return df
