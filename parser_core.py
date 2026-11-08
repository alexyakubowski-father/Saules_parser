# parser_core.py
import pandas as pd
import re
from pathlib import Path
from header_detector import detect_headers
from identifier import identify_product, load_json, PRODUCTS_FILE, MATCHES_FILE
from db import save_results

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

def process_file(file_path: str) -> list[dict]:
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

    # 1. Находим границы таблицы
    start_row = find_table_start(df)
    header_row = df.iloc[start_row]
    original_columns = [col for col in header_row.values if pd.notna(col)]

    # 2. Определяем заголовки
    mapping = detect_headers(original_columns)

    if 'product_name' not in mapping or 'quantity' not in mapping:
        return [{'error': f'Не удалось найти обязательные колонки. Распознано: {mapping}'}]

    end_row = find_table_end(df, start_row)

    # 3. Извлекаем только данные таблицы
    data_df = df.iloc[start_row + 1:end_row + 1].copy()
    data_df.columns = header_row.values

    results = []
    qty_col_name = mapping.get('quantity', '')

    for index, row in data_df.iterrows():
        raw_name = str(row.get(mapping['product_name'], '')).strip()
        raw_qty = row.get(qty_col_name, '')
        raw_barcode = row.get(mapping.get('barcode'), None)

        # Пропускаем служебные строки
        if not raw_name or str(raw_name).lower() in ['итого:', 'всего', 'итого', 'nan', '']:
            continue

        # 4. Обработка количества
        raw_qty_str = str(raw_qty).strip().lower()
        # Варианты явных прочерков и пустых значений
        dash_variants = ['—', '-', '–', '−', '―', 'н/д', 'n/a', 'н/у', 'n/d', '']

        if raw_qty_str in dash_variants or not raw_qty_str:
            qty = 0
            skip_fallback = True  # Запрещаем умный поиск, если был явный прочерк
        else:
            qty = normalize_quantity(raw_qty)
            skip_fallback = False

            # Умный поиск количества (только если не было прочерка и нормализация дала 0)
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

        # 5. Идентификация товара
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

        # Отладка: записываем первую строку в лог
        if index == data_df.index[0]:
            with open('debug_log.txt', 'w', encoding='utf-8') as f:
                f.write(f"Файл: {file_path}\n")
                f.write(f"Распознанные колонки: {mapping}\n")
                f.write(f"Сырая строка данных: {dict(row)}\n")
                f.write(f"Извлеченное количество: {qty} (skip_fallback={skip_fallback})\n")

    return results

if __name__ == '__main__':
    print("Парсер готов к работе через веб-интерфейс.")
