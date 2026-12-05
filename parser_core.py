# parser_core.py
import re
from pathlib import Path
import pandas as pd
from header_detector import detect_headers
from identifier import identify_product, load_json, PRODUCTS_FILE, MATCHES_FILE
from table_reader import read_table, TableReadError

MAX_QTY = 10000
NO_NAME = '(без названия)'

# Строка итогов: ячейка НАЧИНАЕТСЯ с «итого»/«total» или это «Всего:» / «Всего по …».
# Подстрока внутри названия («Гель для всего тела») итогом не считается.
_TOTAL_CELL = re.compile(
    r'^\s*(?:итого|total)(?![\w])'
    r'|^\s*всего\s*(?:[:.]|$|(?:по|позиц|единиц|наименован|кол)\w*)',
    re.IGNORECASE
)

DASH_VARIANTS = {'—', '-', '–', '−', '―', 'н/д', 'н/у', 'нет', 'n/a', 'n/d', ''}


def _finish_int(qty: int) -> tuple[int, str | None]:
    if qty == 0:
        return 0, 'клиент указал 0'
    if qty > MAX_QTY:
        return 0, f'подозрительно большое количество (больше {MAX_QTY})'
    return qty, None


def parse_quantity(value) -> tuple[int, str | None]:
    """Разбирает количество. Возвращает (число, причина).
    Правило: целые; пробел — разделитель тысяч; «5.000»/«5,000» → 5;
    любые другие дроби → 0 с пометкой; ничего не угадываем."""
    if value is None or pd.isna(value):
        return 0, 'количество не указано'

    # Числовая ячейка из Excel (в т.ч. 3.0, когда в колонке есть пустые)
    if pd.api.types.is_number(value):
        num = float(value)
        if num < 0:
            return 0, 'отрицательное количество'
        if num > MAX_QTY:
            return 0, f'подозрительно большое количество (больше {MAX_QTY})'
        if num != int(num):
            return 0, 'дробное количество — требуется уточнение'
        return _finish_int(int(num))

    text = str(value).strip()
    if text.lower() in DASH_VARIANTS:
        return 0, 'количество не указано'

    # Хвост-единицы: «3 шт» → «3»; неразрывные пробелы → обычные
    text = re.sub(r'\s*(шт\.?|штук|уп\.?|упак\.?)\s*$', '', text, flags=re.IGNORECASE).strip()
    text = re.sub(r'[\s\u00a0\u2007\u202f]+', ' ', text)
    # Пробел как разделитель тысяч: «1 234» → «1234»
    text = text.replace(' ', '')

    if not text:
        return 0, 'не удалось распознать количество'
    if text.startswith('-'):
        return 0, 'отрицательное количество'

    # Целое без разделителей
    if re.fullmatch(r'\d+', text):
        return _finish_int(int(text))

    # «5.000» / «5,000» → 5
    if re.fullmatch(r'\d+[.,]000', text):
        return _finish_int(int(text[:-4]))

    # Остальные дроби («1,2», «3,5») — ошибка в заявке
    if re.fullmatch(r'\d+[.,]\d+', text):
        return 0, 'дробное количество — требуется уточнение'

    return 0, 'не удалось распознать количество'


def _quantity_display(value) -> str:
    """Сырое количество для левой таблицы без артефактов вроде 3.0 или nan."""
    if value is None or pd.isna(value):
        return ''
    if isinstance(value, float) and float(value).is_integer():
        return str(int(value))
    return str(value).strip()


def _clean_column_labels(header_row) -> list:
    """Уникальные непустые метки колонок: защита от дублей и NaN-заголовков."""
    labels = []
    seen = {}
    for i, value in enumerate(header_row.values):
        label = str(value).strip() if pd.notna(value) else ''
        if not label or label.lower() == 'nan':
            label = f'(колонка {i + 1})'
        if label in seen:
            seen[label] += 1
            label = f'{label} [{seen[label]}]'
        else:
            seen[label] = 1
        labels.append(label)
    return labels


def find_table_start(df: pd.DataFrame) -> int:
    """Находит строку с заголовками таблицы по ключевым словам"""
    header_keywords = [
        'наименование', 'название', 'товар', 'номенклатура',
        'кол-во', 'количество', 'qty', 'шт',
        'штрих', 'barcode', 'ean', 'артикул',
        'цена', 'сумма', 'руб'
    ]
    for idx, row in df.iterrows():
        row_text = ' '.join([str(val).lower() for val in row.values if pd.notna(val)])
        matches = sum(1 for keyword in header_keywords if keyword in row_text)
        if matches >= 2:
            return idx
    return 0


def _cell_filled(value) -> bool:
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    return str(value).strip().lower() not in ('', 'nan')


def _is_total_row(row) -> bool:
    return any(_TOTAL_CELL.match(str(v)) for v in row.values if _cell_filled(v))


def find_table_end(df: pd.DataFrame, start_row: int) -> int:
    """Последняя строка данных: перед строкой итогов, иначе — конец файла.
    Пустые строки конец таблицы НЕ означают: они пропускаются при разборе,
    а строки после итогов проверяются отдельно и попадают в предупреждение."""
    for idx in range(start_row + 1, len(df)):
        if _is_total_row(df.iloc[idx]):
            return idx - 1
    return len(df) - 1


def _rows_after_total(df: pd.DataFrame, end_row: int, name_pos: int,
                      qty_pos: int, barcode_pos) -> list[int]:
    """Номера строк (как в Excel) после строки итогов, похожих на товары:
    есть название и количество либо ШК. Подписи и реквизиты сюда не попадают."""
    found = []
    for i in range(end_row + 2, len(df)):
        row = df.iloc[i]
        if not _cell_filled(row.iloc[name_pos]):
            continue
        if _cell_filled(row.iloc[qty_pos]) or (
                barcode_pos is not None and _cell_filled(row.iloc[barcode_pos])):
            found.append(i + 1)
    return found


def _fmt_rows(rows: list[int], limit: int = 10) -> str:
    text = ', '.join(str(r) for r in rows[:limit])
    return text + (f' и ещё {len(rows) - limit}' if len(rows) > limit else '')


def process_file(file_path: str, client_id: int = None, force_cols: dict = None,
                 header_row: int = None) -> list[dict]:
    """Совместимая обёртка: только позиции, без предупреждений."""
    return process_file_report(file_path, client_id, force_cols, header_row)[0]


def process_file_report(file_path: str, client_id: int = None, force_cols: dict = None,
                        header_row: int = None) -> tuple[list[dict], list[str]]:
    """Главная функция обработки файла.
    Возвращает (позиции, предупреждения). Предупреждения — всё, что парсер
    не смог загрузить как обычную позицию или оставил за пределами таблицы."""
    products = load_json(PRODUCTS_FILE)
    matches = load_json(MATCHES_FILE)
    warnings: list[str] = []

    try:
        df = read_table(file_path)
    except TableReadError as e:
        return [{'error': str(e)}], []

    if df.empty:
        return [{'error': 'Файл пуст'}], []

    # 1. Строка заголовков: явный выбор пользователя или автоопределение
    if header_row is None:
        start_row = find_table_start(df)
    else:
        start_row = max(0, min(int(header_row), len(df) - 1))

    if start_row >= len(df) - 1:
        return [{'error': 'После строки заголовков не осталось строк с данными'}], []

    column_labels = _clean_column_labels(df.iloc[start_row])
    n_cols = len(column_labels)

    def _in_range(idx):
        return idx is not None and 0 <= idx < n_cols

    mapping = {}

    # 2. Приоритет 1: Ручная разметка из интерфейса (force_cols)
    if force_cols and force_cols.get('name') and force_cols.get('qty'):
        name_idx = int(force_cols['name']) - 1
        qty_idx = int(force_cols['qty']) - 1
        barcode_idx = int(force_cols['barcode']) - 1 if force_cols.get('barcode') else None

        if not _in_range(name_idx) or not _in_range(qty_idx):
            return [{'error': 'Выбранный столбец выходит за границы файла'}], []
        if barcode_idx is not None and not _in_range(barcode_idx):
            return [{'error': 'Столбец штрих-кода выходит за границы файла'}], []

        mapping['product_name'] = column_labels[name_idx]
        mapping['quantity'] = column_labels[qty_idx]
        if barcode_idx is not None:
            mapping['barcode'] = column_labels[barcode_idx]

        print(f"📋 Использована ручная разметка: {mapping}")

    # 3. Приоритет 2: Шаблон клиента из БД
    if 'product_name' not in mapping or 'quantity' not in mapping:
        client_template = None
        if client_id:
            from db import get_connection
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute(
                'SELECT col_barcode_idx, col_name_idx, col_qty_idx FROM clients WHERE id = ?',
                (client_id,)
            )
            row = cursor.fetchone()
            conn.close()
            if row:
                client_template = {
                    'barcode': row[0],
                    'name': row[1],
                    'qty': row[2]
                }

        if client_template and client_template.get('name') and client_template.get('qty'):
            barcode_col_idx = client_template['barcode'] - 1 if client_template.get('barcode') else None
            name_col_idx = client_template['name'] - 1
            qty_col_idx = client_template['qty'] - 1

            if _in_range(name_col_idx) and _in_range(qty_col_idx):
                if _in_range(barcode_col_idx):
                    mapping['barcode'] = column_labels[barcode_col_idx]
                mapping['product_name'] = column_labels[name_col_idx]
                mapping['quantity'] = column_labels[qty_col_idx]
                print(f"📋 Использован шаблон клиента из БД: {mapping}")

    # 4. Приоритет 3: Автодетект
    if 'product_name' not in mapping or 'quantity' not in mapping:
        mapping = detect_headers(column_labels)
        print(f"🔍 Автодетект заголовков: {mapping}")

    if 'product_name' not in mapping or 'quantity' not in mapping:
        return [{'error': f'Не удалось найти обязательные колонки. Распознано: {mapping}'}], []

    end_row = find_table_end(df, start_row)
    data_df = df.iloc[start_row + 1: end_row + 1].copy()
    data_df.columns = column_labels

    # Строки после итогов, похожие на товары: не загружаем, но говорим об этом
    if end_row < len(df) - 1:
        after = _rows_after_total(
            df, end_row,
            column_labels.index(mapping['product_name']),
            column_labels.index(mapping['quantity']),
            column_labels.index(mapping['barcode']) if mapping.get('barcode') else None,
        )
        if after:
            warnings.append(
                f'Таблица оборвана на строке итогов (строка {end_row + 2}), но ниже '
                f'есть ещё {len(after)} строк с товарами (строки {_fmt_rows(after)}). '
                'Они НЕ загружены. Если это продолжение заказа — добавьте их вручную.'
            )

    results = []
    nameless_rows = []
    qty_col_name = mapping.get('quantity', '')
    name_label = mapping['product_name']
    barcode_label = mapping.get('barcode')

    for index, row in data_df.iterrows():
        name_value = row.get(name_label)
        raw_name = str(name_value).strip() if _cell_filled(name_value) else ''
        raw_qty = row.get(qty_col_name)
        raw_barcode = row.get(barcode_label) if barcode_label else None

        if raw_name.lower() in ('итого:', 'всего', 'итого'):
            continue
        if raw_name and raw_name.lower() == str(name_label).strip().lower():
            continue  # повторная шапка таблицы (склейка страниц/таблиц)
        if not raw_name:
            # Полностью пустая строка — не позиция. Но количество или ШК
            # без названия — это заказанный товар, молча терять его нельзя.
            if not (_cell_filled(raw_qty) or _cell_filled(raw_barcode)):
                continue
            nameless_rows.append(index + 1)

        qty, qty_note = parse_quantity(raw_qty)

        identification = identify_product(raw_name, raw_barcode, products, matches)
        display_name = raw_name or NO_NAME

        results.append({
            'row_number': index + 1,
            'raw_name': display_name,
            'raw_quantity': _quantity_display(raw_qty),
            'quantity': qty,
            'qty_note': qty_note,
            'barcode': identification['barcode'],
            'final_name': identification['product_name'] or display_name,
            'match_method': identification['match_method'],
            'confidence': identification['confidence'],
            'raw_barcode': identification['raw_barcode'],
        })

    if nameless_rows:
        warnings.append(
            f'Строки без наименования загружены с пометкой «{NO_NAME}» '
            f'(строки {_fmt_rows(nameless_rows)}): в них есть количество или штрих-код. '
            'Проверьте их и выберите товар.'
        )
    if warnings:
        warnings.insert(0, f'Загружено позиций: {len(results)}.')

    return results, warnings


if __name__ == '__main__':
    print("Парсер готов к работе через веб-интерфейс.")
