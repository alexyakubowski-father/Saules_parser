# header_detector.py
import pandas as pd

HEADER_RULES = {
    'barcode': {
        'include': ['штрих', 'barcode', 'ean', 'штриховой код'],
        'exclude': ['артикул', 'sku', ' id ', 'код товара', 'внутр'],
        'priority': 10
    },
    'internal_sku': {
        'include': ['артикул', 'sku', 'код товара', ' id ', 'номер'],
        'exclude': ['штрих', 'barcode', 'ean'],
        'priority': 5
    },
    'product_name': {
        'include': ['наименование', 'название', 'товар', 'описание', 'номенклатура'],
        'exclude': ['ед.', 'единиц'],
        'priority': 5
    },
    'quantity': {
        'include': ['кол-во', 'количество', 'qty', 'шт', 'штук'],
        'exclude': ['упаковк', 'pack', 'короб'],
        'priority': 1
    }
}

def detect_headers(columns: list) -> dict:
    mapping = {}
    norm_to_orig = {}
    for col in columns:
        if col is None or (isinstance(col, float) and pd.isna(col)):
            continue
        norm_name = str(col).lower().strip().replace('ё', 'е')
        norm_to_orig[norm_name] = col

    for field, rules in HEADER_RULES.items():
        best_orig_col = None
        best_priority = -1

        for norm_name, orig_col in norm_to_orig.items():
            if any(ex in norm_name for ex in rules['exclude']):
                continue

            current_priority = rules['priority']

            # БОНУС: если название совпадает почти идеально, даем огромный приоритет
            if norm_name in ['кол-во', 'количество', 'qty']:
                current_priority += 100
            elif norm_name in ['наименование', 'название товара']:
                current_priority += 50

            if any(inc in norm_name for inc in rules['include']):
                if current_priority > best_priority:
                    best_priority = current_priority
                    best_orig_col = orig_col

        if best_orig_col:
            mapping[field] = best_orig_col

    return mapping
