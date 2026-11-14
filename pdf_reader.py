# pdf_reader.py
"""Таблицы из PDF, напечатанного программой (DevExpress, 1С и подобные).

Сканы отсекаем на входе, OCR не подключаем.
Сетка ищется только по линиям и сторонам прямоугольников: текстовая стратегия
на таких формах рассыпает таблицу и потому не используется.
"""
import pandas as pd

IMAGE_COVERAGE_LIMIT = 0.5

# Параметры проверены на реальной форме ЗПЦ00893305.pdf (DevExpress):
# даёт 22x8 с корректной шапкой. text_x_tolerance=2 — иначе «№п/п», «Датапечати».
TABLE_SETTINGS = {
    'vertical_strategy': 'lines',
    'horizontal_strategy': 'lines',
    'snap_tolerance': 2,
    'join_tolerance': 2,
    'edge_min_length': 3,
    'intersection_tolerance': 3,
    'text_x_tolerance': 2,
}


class PdfRejected(Exception):
    """PDF не подходит: скан, нет текстового слоя или нет таблицы с сеткой."""


def _norm(value):
    """Переносы внутри ячейки → один пробел; пустое → None."""
    if value is None:
        return None
    text = ' '.join(str(value).split())
    return text or None


def _image_coverage(page) -> float:
    area = float(page.width) * float(page.height)
    if area <= 0:
        return 0.0
    total = 0.0
    for img in page.images:
        w = max(0.0, min(img['x1'], page.width) - max(img['x0'], 0.0))
        h = max(0.0, min(img['bottom'], page.height) - max(img['top'], 0.0))
        total += w * h
    return total / area


def _signature(row) -> tuple:
    return tuple((c or '').strip().lower() for c in row)


def read_pdf(path) -> pd.DataFrame:
    try:
        import pdfplumber
    except ImportError as e:
        raise PdfRejected('Не установлен pdfplumber: pip install pdfplumber') from e

    tables = []
    total_chars = 0
    total_curves = 0
    total_edges = 0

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
                total_chars += len(page.chars)
                total_curves += len(page.curves)
                total_edges += len(page.edges)

                for table in page.extract_tables(TABLE_SETTINGS):
                    rows = [[_norm(c) for c in row] for row in table]
                    rows = [r for r in rows if any(r)]
                    if rows:
                        tables.append(rows)
    except PdfRejected:
        raise
    except Exception as e:
        raise PdfRejected(f'Не удалось прочитать PDF: {e}') from e

    # Отказы опираются на улики, а не на догадку
    if total_chars == 0:
        if total_curves > 0:
            raise PdfRejected(
                'Текст в PDF переведён в векторные контуры — извлечь его нельзя. '
                'Нужен PDF с текстовым слоем или Excel.'
            )
        raise PdfRejected(
            'В PDF нет текстового слоя — это скан. '
            'Нужен PDF, напечатанный из учётной системы, или Excel.'
        )

    if not tables:
        raise PdfRejected(
            f'В PDF не найдена таблица с сеткой (линий и рёбер: {total_edges}). '
            'Откройте файл в Word и скопируйте таблицу в Excel, '
            'либо попросите выгрузку в Excel.'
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

    if len(tables) > 1:
        df.attrs['reader_warning'] = (
            f'Таблица найдена в {len(tables)} частях и склеена. '
            'Проверьте, не потерялись ли строки на стыке страниц.'
        )
    return df
