# file_preview.py
"""Превью файла для страницы разметки.

Читает файл ровно так же, как парсер (header=None), и использует те же
функции поиска шапки и построения меток колонок — чтобы пользователь видел
именно то, с чем потом будет работать parser_core.
"""
from pathlib import Path

import pandas as pd

from header_detector import detect_headers
from parser_core import find_table_start, _clean_column_labels

PREVIEW_ROWS = 12
HEADER_CHOICE_LIMIT = 20


class PreviewError(Exception):
    """Файл нельзя прочитать или он пуст."""


def col_letter(index0: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    n = index0 + 1
    letters = ''
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(ord('A') + rem) + letters
    return letters


def _read_table(file_path) -> pd.DataFrame:
    suffix = Path(file_path).suffix.lower()
    if suffix in ('.xlsx', '.xls'):
        return pd.read_excel(file_path, header=None)
    if suffix == '.csv':
        return pd.read_csv(file_path, header=None)
    raise PreviewError(f'Неподдерживаемый формат файла: {suffix}')


def _cell_text(value) -> str:
    if value is None or pd.isna(value):
        return ''
    if isinstance(value, float) and float(value).is_integer():
        return str(int(value))
    return str(value).strip()


def _client_template(client_id):
    if not client_id:
        return None
    from db import get_connection
    conn = get_connection()
    try:
        row = conn.execute(
            'SELECT col_barcode_idx, col_name_idx, col_qty_idx FROM clients WHERE id = ?',
            (client_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {'barcode': row[0], 'name': row[1], 'qty': row[2]}


def _suggest(labels: list, client_id):
    """Предвыбор ролей: автодетект, поверх него — шаблон клиента (если задан)."""
    mapping = detect_headers(labels)

    def idx_of(label):
        if label is None:
            return None
        try:
            return labels.index(label) + 1
        except ValueError:
            return None

    suggested = {
        'name': idx_of(mapping.get('product_name')),
        'qty': idx_of(mapping.get('quantity')),
        'barcode': idx_of(mapping.get('barcode')),
    }
    source = 'автоопределение' if (suggested['name'] or suggested['qty']) else None

    tpl = _client_template(client_id)
    if tpl and tpl.get('name') and tpl.get('qty'):
        n, q = int(tpl['name']), int(tpl['qty'])
        b = int(tpl['barcode']) if tpl.get('barcode') else None
        if 1 <= n <= len(labels) and 1 <= q <= len(labels) and n != q:
            suggested = {
                'name': n,
                'qty': q,
                'barcode': b if b and 1 <= b <= len(labels) else None,
            }
            source = 'шаблон клиента'

    return suggested, source


def build_preview(file_path, client_id=None, header_row=None,
                  preview_rows: int = PREVIEW_ROWS) -> dict:
    try:
        df = _read_table(file_path)
    except PreviewError:
        raise
    except Exception as e:
        raise PreviewError(f'Ошибка чтения файла: {e}')

    if df.empty:
        raise PreviewError('Файл пуст')

    total = len(df)
    if header_row is None:
        header_row = find_table_start(df)
    header_row = max(0, min(int(header_row), total - 1))

    labels = _clean_column_labels(df.iloc[header_row])
    columns = [
        {'idx': i + 1, 'letter': col_letter(i), 'label': label}
        for i, label in enumerate(labels)
    ]

    start = 0 if header_row < preview_rows else header_row
    end = min(total, start + preview_rows)
    rows = [
        {
            'excel_row': idx + 1,
            'cells': [_cell_text(v) for v in df.iloc[idx].values],
            'is_header': idx == header_row,
        }
        for idx in range(start, end)
    ]

    header_options = []
    for idx in range(min(total, HEADER_CHOICE_LIMIT)):
        cells = [_cell_text(v) for v in df.iloc[idx].values]
        hint = ' | '.join(c for c in cells if c)[:70]
        header_options.append({
            'idx': idx,
            'excel_row': idx + 1,
            'hint': hint or '(пустая строка)',
        })

    suggested, source = _suggest(labels, client_id)

    return {
        'columns': columns,
        'rows': rows,
        'header_row': header_row,
        'header_options': header_options,
        'total_rows': total,
        'suggested': suggested,
        'suggestion_source': source,
    }
