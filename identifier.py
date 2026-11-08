# identifier.py
import json
import re
from pathlib import Path

DATA_DIR = Path('data')
DATA_DIR.mkdir(exist_ok=True)
PRODUCTS_FILE = DATA_DIR / 'products.json'
MATCHES_FILE = DATA_DIR / 'name_matches.json'

# Стоп-слова, которые не влияют на смысл товара
STOP_WORDS = {
    'для', 'и', 'с', 'в', 'на', 'из', 'по', 'от', 'до', 'без',
    'мл', 'гр', 'г', 'кг', 'шт', 'уп', 'л', 'мм', 'см',
    'арома', 'saules', 'aroma', 'натуральное', 'эфирное', 'масло',
    'косметический', 'раствор', 'гель', 'мыло', 'шампунь', 'настой'
}

def load_json(path: Path, default=None) -> dict:
    if default is None: default = {}
    if path.exists():
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    return default

def save_json(path: Path, data: dict):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def validate_barcode(value) -> str | None:
    if not value: return None
    cleaned = re.sub(r'[^\d]', '', str(value))
    return cleaned if len(cleaned) == 13 else None

def get_significant_words(text: str) -> set:
    """Разбивает текст на слова и убирает мусор"""
    text = text.lower()
    # Оставляем только буквы и цифры
    text = re.sub(r'[^\wа-яё\s]', ' ', text)
    words = set(text.split())
    return words - STOP_WORDS

def calculate_word_similarity(name1: str, name2: str) -> float:
    """Считает похожесть по пересечению значимых слов (Jaccard)"""
    words1 = get_significant_words(name1)
    words2 = get_significant_words(name2)
    if not words1 or not words2:
        return 0.0
    intersection = words1.intersection(words2)
    union = words1.union(words2)
    return len(intersection) / len(union)

def identify_product(raw_name: str, raw_barcode, products: dict, matches: dict) -> dict:
    result = {
        'barcode': None, 'product_name': raw_name,
        'match_method': 'unknown', 'confidence': 0.0
    }

    # 1. Штрих-код (абсолютный приоритет)
    barcode = validate_barcode(raw_barcode)
    if barcode and barcode in products:
        result['barcode'] = barcode
        result['product_name'] = products[barcode]['name']
        result['match_method'] = 'barcode'
        result['confidence'] = 1.0
        return result

    # 2. Точное совпадение в базе ручных правок
    if raw_name in matches:
        matched_barcode = matches[raw_name]
        if matched_barcode in products:
            result['barcode'] = matched_barcode
            result['product_name'] = products[matched_barcode]['name']
            result['match_method'] = 'name_exact'
            result['confidence'] = 1.0
            return result

    # 3. Умный fuzzy-поиск по словам
    best_barcode = None
    best_score = 0.0
    raw_words = get_significant_words(raw_name)

    for bc, prod in products.items():
        # Сравниваем основное название
        score = calculate_word_similarity(raw_name, prod['name'])
        if score > best_score:
            best_score = score
            best_barcode = bc

        # Сравниваем с алиасами
        for alias in prod.get('aliases', []):
            score2 = calculate_word_similarity(raw_name, alias)
            if score2 > best_score:
                best_score = score2
                best_barcode = bc

    # Порог для Jaccard выше, так как метрика строже
    if best_score >= 0.6 and best_barcode:
        result['barcode'] = best_barcode
        result['product_name'] = products[best_barcode]['name']
        result['match_method'] = 'name_fuzzy'
        result['confidence'] = round(best_score, 3)
        return result

    return result

def learn_match(raw_name: str, barcode: str, products: dict):
    matches = load_json(MATCHES_FILE)
    matches[raw_name] = barcode
    save_json(MATCHES_FILE, matches)
    if barcode in products:
        return products[barcode]['name']
    return raw_name
