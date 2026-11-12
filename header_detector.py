# header_detector.py
"""Автоопределение ролей колонок. Только подсказка: ручная разметка всегда главнее."""
import pandas as pd

HEADER_RULES = {
    'barcode': {
        'include': ['штрих', 'barcode', 'ean'],
        'exclude': ['артикул', 'sku', ' id ', 'код товара', 'внутр'],
        'priority': 10,
    },
    'internal_sku': {
        'include': ['артикул', 'sku', 'код товара', ' id ', 'номер'],
        'exclude': ['штрих', 'barcode', 'ean'],
        'priority': 5,
    },
    'product_name': {
        'include': ['наименование', 'название', 'товар', 'описание', 'номенклатура'],
        'exclude': ['ед.', 'единиц', 'код', 'артикул', 'штрих', 'barcode', 'ean', 'sku'],
        'priority': 5,
    },
    'quantity': {
        'include': ['кол-во', 'количество', 'qty', 'шт', 'штук'],
        'exclude': ['упаковк', 'pack', 'короб', 'штрих', 'barcode', 'ean',
                    'артикул', 'sku', 'код'],
        'priority': 1,
    },
}

# Бонус за точное совпадение — только внутри своего поля
EXACT_BONUS = {
    'barcode': {'штрихкод', 'штрих-код', 'штриховой код', 'barcode', 'ean'},
    'internal_sku': {'артикул', 'sku', 'код товара'},
    'product_name': {'наименование', 'название', 'товар', 'номенклатура',
                     'наименование товара', 'название товара'},
    'quantity': {'кол-во', 'количество', 'qty', 'шт', 'штук'},
}


def detect_headers(columns: list) -> dict:
    """Возвращает {поле: метка колонки}. Одна колонка — не более одной роли."""
    candidates = []  # (score, field, label, position)

    for pos, col in enumerate(columns):
        if col is None or (isinstance(col, float) and pd.isna(col)):
            continue
        norm = str(col).lower().strip().replace('ё', 'е')
        if not norm:
            continue

        for field, rules in HEADER_RULES.items():
            if any(ex in norm for ex in rules['exclude']):
                continue
            if not any(inc in norm for inc in rules['include']):
                continue
            score = rules['priority']
            if norm in EXACT_BONUS.get(field, ()):
                score += 100
            candidates.append((score, field, col, pos))

    # Сильные совпадения разбирают колонки первыми
    candidates.sort(key=lambda t: (-t[0], t[3]))

    mapping = {}
    used_columns = set()
    for score, field, label, pos in candidates:
        if field in mapping or pos in used_columns:
            continue
        mapping[field] = label
        used_columns.add(pos)

    return mapping
