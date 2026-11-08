# build_catalog.py
import pandas as pd
import json
import re
from pathlib import Path

DATA_DIR = Path('data')
DATA_DIR.mkdir(exist_ok=True)
PRODUCTS_FILE = DATA_DIR / 'products.json'

def clean_barcode(value):
    """Оставляет только 13 цифр"""
    if pd.isna(value):
        return None

    # На всякий случай превращаем в целое, если вдруг прилетело число
    try:
        value = int(float(value))
    except (ValueError, TypeError, OverflowError):
        pass

    cleaned = re.sub(r'[^\d]', '', str(value))
    return cleaned if len(cleaned) == 13 else None

def build_catalog_from_excel(excel_path: str):
    print(f"📖 Читаем файл: {excel_path}")
    try:
        # dtype=str заставляет читать всё как текст
        df = pd.read_excel(excel_path, dtype=str)
    except Exception as e:
        print(f"❌ Ошибка чтения: {e}")
        return

    # ГЛАВНОЕ ИСПРАВЛЕНИЕ: нормализуем названия колонок
    df.columns = [str(col).lower().strip() for col in df.columns]

    print(f"🔍 Нормализованные колонки: {list(df.columns)}")

    # Ищем колонки (теперь они уже нормализованы)
    barcode_col = next((col for col in df.columns if 'штрих' in col or 'barcode' in col or 'ean' in col), None)
    name_col = next((col for col in df.columns if 'наименование' in col or 'название' in col or 'товар' in col), None)

    if not barcode_col or not name_col:
        print("❌ Не удалось найти колонки 'Штрих-код' и 'Наименование'.")
        print(f"Доступные колонки в файле: {list(df.columns)}")
        return

    print(f"✅ Найдены колонки: Штрих-код='{barcode_col}', Наименование='{name_col}'")

    # Загружаем старый каталог
    existing_catalog = {}
    if PRODUCTS_FILE.exists():
        with open(PRODUCTS_FILE, 'r', encoding='utf-8') as f:
            existing_catalog = json.load(f)

    new_items_count = 0
    updated_items_count = 0
    skipped_count = 0

    # Проходим по строкам
    for index, row in df.iterrows():
        raw_barcode = row.get(barcode_col)
        raw_name = row.get(name_col)

        # Пропускаем пустые строки
        if pd.isna(raw_name) or not str(raw_name).strip():
            skipped_count += 1
            continue

        barcode = clean_barcode(raw_barcode)
        name = str(raw_name).strip()

        # Пропускаем, если штрих-код не валидный
        if not barcode:
            skipped_count += 1
            continue

        # Добавляем или обновляем
        if barcode not in existing_catalog:
            existing_catalog[barcode] = {
                "name": name,
                "aliases": []
            }
            new_items_count += 1
        else:
            if existing_catalog[barcode]['name'] != name:
                existing_catalog[barcode]['name'] = name
                updated_items_count += 1

    # Сохраняем
    with open(PRODUCTS_FILE, 'w', encoding='utf-8') as f:
        json.dump(existing_catalog, f, ensure_ascii=False, indent=2)

    print(f"🎉 Готово!")
    print(f"   ➕ Добавлено новых товаров: {new_items_count}")
    print(f"   🔄 Обновлено названий: {updated_items_count}")
    print(f"   ⏭️ Пропущено строк: {skipped_count}")
    print(f"   📦 Всего товаров в каталоге: {len(existing_catalog)}")
    print(f"   💾 Файл сохранен: {PRODUCTS_FILE}")

if __name__ == '__main__':
    REFERENCE_FILE = "baza.xlsx"

    if Path(REFERENCE_FILE).exists():
        build_catalog_from_excel(REFERENCE_FILE)
    else:
        print(f"⚠️ Файл '{REFERENCE_FILE}' не найден в папке проекта.")
