# build_catalog.py
"""Сборка каталога товаров из base.xlsx, лист «Каталог».

Запуск:
    python build_catalog.py                 # каталог строго из нового файла
    python build_catalog.py --keep-legacy   # + сохранить позиции, которых нет в новом
"""
import json
import re
import shutil
import sys
from datetime import datetime

import pandas as pd

from paths import BASE_DIR, DATA_DIR, ensure_dirs

SOURCE_FILE = BASE_DIR / 'base.xlsx'
SOURCE_SHEET = 'Каталог'
PRODUCTS_FILE = DATA_DIR / 'products.json'
MATCHES_FILE = DATA_DIR / 'name_matches.json'
REPORT_FILE = DATA_DIR / 'catalog_report.txt'

# Заведомо исправленные коды: старый справочник ошибался, новый верен.
# Формат: старый_ШК -> новый_ШК (применяется к name_matches.json)
BARCODE_REMAP = {
    '4813518008029': '4813518008026',  # ХВОЙНОЕ мыло 80 г: 8029 — битая контрольная сумма
}
# Позиции, которых нет в новом справочнике, но которые нужны в работе.
# Клиенты продолжают их заказывать, даже если товар снят с сайта.
LEGACY_KEEP = {
    '4813518007029': {
        'name': 'Крем для рук и ног UREA 30%, 75 мл',
        'aliases': [],
        'group': 'Кремы, бальзамы, гели',
        'subgroup': 'Кремы UREA',
        'pack': '75 мл',
        'manufacturer': 'Саулес Сапнис',
    },
}


def clean_barcode(value):
    """13 цифр или None. Числовые ячейки Excel (…013.0) приводим корректно."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() in ('nan', 'нет на сайте', '—', '-'):
        return None
    try:
        text = str(int(float(text)))
    except (ValueError, TypeError, OverflowError):
        pass
    digits = re.sub(r'\D', '', text)
    return digits if len(digits) == 13 else None


def ean13_ok(code: str) -> bool:
    if not code or len(code) != 13 or not code.isdigit():
        return False
    odd = sum(int(code[i]) for i in range(0, 12, 2))
    even = sum(int(code[i]) for i in range(1, 12, 2))
    return (10 - (odd + even * 3) % 10) % 10 == int(code[12])


def norm(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ''
    return re.sub(r'\s+', ' ', str(value)).strip()

def pick_number(value):
    """Целый номер группы отбора или None. Текст номером не считается."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value or '').strip()
    try:
        return int(text)
    except ValueError:
        return None


def pick_column(columns, keyword, exact=False):
    for col in columns:
        if (col == keyword) if exact else (keyword in col):
            return col
    return None


def load_json(path):
    if path.exists():
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {}


def save_json(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def build(keep_legacy=False):
    ensure_dirs()

    if not SOURCE_FILE.exists():
        print(f'❌ Не найден файл {SOURCE_FILE}')
        return

    old_products = load_json(PRODUCTS_FILE)
    if old_products:
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        shutil.copy(PRODUCTS_FILE, PRODUCTS_FILE.with_suffix(f'.json.bak-{stamp}'))

    df = pd.read_excel(SOURCE_FILE, sheet_name=SOURCE_SHEET, dtype=str)
    df.columns = [str(c).strip().lower() for c in df.columns]

    name_col = pick_column(df.columns, 'наименование')
    barcode_col = pick_column(df.columns, 'штрих')
    pack_col = pick_column(df.columns, 'фасовка')
    group_col = pick_column(df.columns, 'группа', exact=True)
    subgroup_col = pick_column(df.columns, 'подгруппа', exact=True)
    maker_col = pick_column(df.columns, 'производитель')

    if not name_col or not barcode_col:
        print(f'❌ Не найдены колонки. Есть: {list(df.columns)}')
        return

    products = {}
    no_barcode, bad_checksum, duplicates, skipped_rows = [], [], [], 0

    for _, row in df.iterrows():
        name = norm(row.get(name_col))
        if not name or name.lower() in ('наименование', '---'):
            skipped_rows += 1
            continue

        raw_code = norm(row.get(barcode_col))
        code = clean_barcode(raw_code)

        if not code:
            no_barcode.append((name, raw_code))
            continue

        entry = {
            'name': name,
            'aliases': [],
            'group': norm(row.get(group_col)) if group_col else '',
            'subgroup': norm(row.get(subgroup_col)) if subgroup_col else '',
            'pack': norm(row.get(pack_col)) if pack_col else '',
            'manufacturer': norm(row.get(maker_col)) if maker_col else '',
        }

        if not ean13_ok(code):
            bad_checksum.append((code, name))

        if code in products:
            if products[code]['name'] != name:
                duplicates.append((code, products[code]['name'], name))
            continue

        products[code] = entry

    # Сравнение со старым каталогом
    lost = [(bc, p['name']) for bc, p in old_products.items() if bc not in products]
    added = [bc for bc in products if bc not in old_products]
    renamed = [(bc, old_products[bc]['name'], products[bc]['name'])
               for bc in products
               if bc in old_products and old_products[bc]['name'] != products[bc]['name']]

    # Возвращаем нужные позиции, отсутствующие в новом справочнике
    restored = []
    for bc, entry in LEGACY_KEEP.items():
        if bc not in products:
            products[bc] = dict(entry)
            restored.append((bc, entry['name']))

    if keep_legacy and lost:
        for bc, _ in lost:
            if bc not in products:
                products[bc] = old_products[bc]

    # P2: маршрут отбора — ручная разметка, переносится по совпадающему ШК
    carried = 0
    for bc, entry in products.items():
        old = old_products.get(bc)
        if not old:
            continue
        for field in ('group', 'subgroup'):
            number = pick_number(old.get(field))
            if number is not None:
                entry[field] = number
                carried += 1

    marked_lost = [(bc, p['name']) for bc, p in old_products.items()
                   if bc not in products
                   and pick_number(p.get('group')) is not None]

    save_json(PRODUCTS_FILE, products)

    # Перенос ручных соответствий на исправленные коды
    matches = load_json(MATCHES_FILE)
    remapped, orphaned = [], []
    if matches:
        for raw_name, bc in list(matches.items()):
            target = BARCODE_REMAP.get(bc, bc)
            if target != bc:
                matches[raw_name] = target
                remapped.append((raw_name, bc, target))
            if target not in products:
                orphaned.append((raw_name, target))
        save_json(MATCHES_FILE, matches)

    # Отчёт
    lines = []
    add = lines.append
    add(f'Сборка каталога: {datetime.now():%Y-%m-%d %H:%M}')
    add(f'Источник: {SOURCE_FILE.name}, лист «{SOURCE_SHEET}»')
    add('')
    add(f'Строк прочитано:        {len(df)}')
    add(f'Служебных пропущено:    {skipped_rows}')
    add(f'Товаров в каталоге:     {len(products)}')
    add(f'Без штрих-кода:         {len(no_barcode)}')
    add(f'Битая контрольная сумма:{len(bad_checksum)}')
    add(f'Дубли кода:             {len(duplicates)}')
    add('')
    add(f'Новых относительно старого каталога: {len(added)}')
    add(f'Пропало из старого каталога:         {len(lost)}'
        + (' (сохранены)' if keep_legacy else ''))
    add(f'Изменилось названий:                {len(renamed)}')
    add(f'Перенесено номеров отбора:          {carried}')
    if restored:
        add('\n--- ВОЗВРАЩЕНЫ В КАТАЛОГ (нет в новом справочнике) ---')
        for bc, name in restored:
            add(f'  {bc}  {name}')

    if bad_checksum:
        add('\n--- БИТАЯ КОНТРОЛЬНАЯ СУММА (проверить по этикетке) ---')
        for code, name in bad_checksum:
            add(f'  {code}  {name}')

    if duplicates:
        add('\n--- ОДИН КОД, РАЗНЫЕ НАЗВАНИЯ (оставлено первое) ---')
        for code, first, second in duplicates:
            add(f'  {code}\n    оставлено: {first}\n    отброшено: {second}')

    if lost:
        add('\n--- БЫЛИ В СТАРОМ, НЕТ В НОВОМ ---')
        for bc, name in lost:
            add(f'  {bc}  {name}')

    if marked_lost:
        add('\n--- ПРОПАЛИ РАЗМЕЧЕННЫЕ ПОЗИЦИИ (номер отбора потерян) ---')
        for bc, name in marked_lost:
            add(f'  {bc}  {name}')

    if no_barcode:
        add('\n--- БЕЗ ШТРИХ-КОДА (в каталог не попали) ---')
        for name, raw in no_barcode:
            add(f'  {name}  [в файле: {raw or "пусто"}]')

    if renamed:
        add('\n--- ИЗМЕНИЛИСЬ НАЗВАНИЯ ---')
        for bc, old, new in renamed:
            add(f'  {bc}\n    было:  {old}\n    стало: {new}')

    if remapped:
        add('\n--- name_matches.json: код исправлен ---')
        for raw_name, old, new in remapped:
            add(f'  {raw_name}: {old} -> {new}')

    if orphaned:
        add('\n--- name_matches.json: код отсутствует в каталоге ---')
        for raw_name, bc in orphaned:
            add(f'  {raw_name} -> {bc}')

    report = '\n'.join(lines)
    REPORT_FILE.write_text(report, encoding='utf-8')
    print(report)
    print(f'\n💾 {PRODUCTS_FILE}')
    print(f'📄 Отчёт: {REPORT_FILE}')


if __name__ == '__main__':
    build(keep_legacy='--keep-legacy' in sys.argv)
