# parser_core.py
import pandas as pd
import re
from pathlib import Path
from header_detector import detect_headers
from identifier import identify_product, load_json, PRODUCTS_FILE, MATCHES_FILE

def normalize_quantity(value) -> int:
    """Превращает '4,000' или '40.00' в целое число 4 или 40"""
    if pd.isna(value):
        return 0

    # Защита от дурака: если значение > 10000, это точно не количество (скорее всего штрих-код)
    try:
        if float(str(value).replace(',', '.')) > 10000:
            return 0
    except:
        pass

    s = str(value).replace(',', '.').strip()
    try:
        return int(float(s))
    except (ValueError, TypeError):
        m = re.search(r'\d+', s)
        return int(m.group()) if m else 0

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

def find_table_end(df: pd.DataFrame, start_row: int) -> int:
    """Находит конец таблицы по словам 'Итого' или пустым строкам"""
    end_row = len(df) - 1
    for idx in range(start_row + 1, len(df)):
        row = df.iloc[idx]
        row_text = ' '.join([str(val).lower() for val in row.values if pd.notna(val)])

        if 'итого' in row_text or 'всего' in row_text or 'total' in row_text:
            end_row = idx - 1
            break

        all_empty = all(pd.isna(val) or str(val).strip() == '' for val in row.values)
        if all_empty:
            has_data_after = False
            for next_idx in range(idx + 1, min(idx + 5, len(df))):
                next_row = df.iloc[next_idx]
                next_text = ' '.join([str(val).lower() for val in next_row.values if pd.notna(val)])
                if next_text.strip():
                    has_data_after = True
                    break
            if not has_data_after:
                end_row = idx - 1
                break
    return end_row

def process_file(file_path: str, client_id: int = None) -> list[dict]:
    """Главная функция обработки файла"""
    products = load_json(PRODUCTS_FILE)
    matches = load_json(MATCHES_FILE)

    path = Path(file_path)
    try:
        if path.suffix.lower() in ['.xlsx', '.xls']:
            df = pd.read_excel(file_path, header=None)
        elif path.suffix.lower() == '.csv':
            df = pd.read_csv(file_path, header=None)
        else:
            return [{'error': f'Неподдерживаемый формат файла: {path.suffix}'}]
    except Exception as e:
        return [{'error': f'Ошибка чтения файла: {str(e)}'}]

    if df.empty:
        return [{'error': 'Файл пуст'}]

    # Получаем шаблон клиента, если указан client_id
    client_template = None
    if client_id:
        from db import get_connection
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT col_barcode_idx, col_name_idx, col_qty_idx FROM clients WHERE id = ?', (client_id,))
        row = cursor.fetchone()
        conn.close()
        if row:
            client_template = {
                'barcode': row[0],
                'name': row[1],
                'qty': row[2]
            }

    # Если есть шаблон клиента — используем его, иначе автодетект
    if client_template and client_template.get('name') and client_template.get('qty'):
        # Используем шаблон клиента (номера столбцов, 1-based)
        start_row = find_table_start(df)
        data_df = df.iloc[start_row + 1:].copy()

        # Преобразуем 1-based индексы в 0-based для pandas
        barcode_col_idx = client_template['barcode'] - 1 if client_template.get('barcode') else None
        name_col_idx = client_template['name'] - 1
        qty_col_idx = client_template['qty'] - 1

        mapping = {}
        if barcode_col_idx is not None:
            mapping['barcode'] = data_df.columns[barcode_col_idx]
        mapping['product_name'] = data_df.columns[name_col_idx]
        mapping['quantity'] = data_df.columns[qty_col_idx]

        print(f"📋 Использован шаблон клиента: {mapping}")
    else:
        # Автодетект заголовков
        start_row = find_table_start(df)
        header_row = df.iloc[start_row]
        original_columns = [col for col in header_row.values if pd.notna(col)]
        mapping = detect_headers(original_columns)

        if 'product_name' not in mapping or 'quantity' not in mapping:
            return [{'error': f'Не удалось найти обязательные колонки. Распознано: {mapping}'}]

        print(f"🔍 Автодетект заголовков: {mapping}")

        end_row = find_table_end(df, start_row)
        data_df = df.iloc[start_row + 1:end_row + 1].copy()
        data_df.columns = header_row.values

    results = []
    qty_col_name = mapping.get('quantity', '')

    for index, row in data_df.iterrows():
        raw_name = str(row.get(mapping['product_name'], '')).strip()
        raw_qty = row.get(qty_col_name, '')
        raw_barcode = row.get(mapping.get('barcode'), None)

        if not raw_name or str(raw_name).lower() in ['итого:', 'всего', 'итого', 'nan', '']:
            continue

        raw_qty_str = str(raw_qty).strip().lower()
        dash_variants = ['—', '-', '–', '−', '―', 'н/д', 'n/a', 'н/у', 'n/d', '']

        if raw_qty_str in dash_variants or not raw_qty_str:
            qty = 0
        else:
            qty = normalize_quantity(raw_qty)

            if qty == 0:
                skip_keywords = ['п/п', '№', 'n/', 'id', 'номер', 'n ', 'nп/п', 'n п/п']
                for col_name, val in row.items():
                    if col_name == qty_col_name:
                        continue
                    col_name_lower = str(col_name).lower().strip()
                    if any(skip in col_name_lower for skip in skip_keywords):
                        continue
                    try:
                        num = float(str(val).replace(',', '.'))
                        if 0 < num <= 10000:
                            qty = int(num)
                            break
                    except:
                        pass

        identification = identify_product(raw_name, raw_barcode, products, matches)

        result = {
            'row_number': index + 2,
            'raw_name': raw_name,
            'quantity': qty,
            'barcode': identification['barcode'],
            'final_name': identification['product_name'],
            'match_method': identification['match_method'],
            'confidence': identification['confidence'],
            'status': 'SUCCESS' if identification['match_method'] in ['barcode', 'name_exact'] else 'NEEDS_REVIEW'
        }
        results.append(result)

    return results

if __name__ == '__main__':
    print("Парсер готов к работе через веб-интерфейс.")
