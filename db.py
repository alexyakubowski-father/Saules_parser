# db.py
import sqlite3
from pathlib import Path
from datetime import datetime

DATA_DIR = Path('data')
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / 'parser.db'

def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL") # Улучшает производительность
    return conn

def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    # 1. Клиенты
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            address TEXT,
            col_barcode_idx INTEGER,
            col_name_idx INTEGER,
            col_qty_idx INTEGER,
            is_active INTEGER DEFAULT 1
        )
    ''')

    # 2. Заявки (Orders)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE NOT NULL,
            client_id INTEGER,
            status TEXT NOT NULL DEFAULT 'draft',
            ship_date TEXT,
            address TEXT,
            note TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
    ''')

    # 3. Позиции заявки (Order Items)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            row_number INTEGER,
            raw_name TEXT NOT NULL,
            barcode TEXT,
            final_name TEXT,
            parsed_quantity INTEGER NOT NULL,
            final_quantity INTEGER NOT NULL,
            is_removed INTEGER DEFAULT 0,
            match_method TEXT,
            confidence REAL,
            FOREIGN KEY (order_id) REFERENCES orders(id)
        )
    ''')

    # Заполняем клиентов по умолчанию, если таблица пуста
    cursor.execute("SELECT COUNT(*) FROM clients")
    if cursor.fetchone()[0] == 0:
        default_clients = ['Триовист', 'Гиппо']
        for c in default_clients:
            cursor.execute("INSERT INTO clients (name) VALUES (?)", (c,))

    conn.commit()
    conn.close()
    print(f"✅ База данных инициализирована: {DB_PATH}")

# === Генерация номеров заявок ===

def generate_order_number():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT number FROM orders ORDER BY id DESC LIMIT 1")
    last = cursor.fetchone()
    conn.close()

    if last:
        # Парсим последний номер: "261109-0001" -> берём часть после дефиса
        try:
            last_seq = int(last['number'].split('-')[1])
            next_seq = last_seq + 1
        except (ValueError, IndexError):
            next_seq = 1
    else:
        next_seq = 1

    # Формат: ГГММДД-XXXX (например, 261109-0001)
    date_prefix = datetime.now().strftime('%y%m%d')
    return f"{date_prefix}-{next_seq:04d}"

# === Работа с заявками ===

def create_order(client_id, source_file, ship_date, address, note):
    conn = get_connection()
    cursor = conn.cursor()
    number = generate_order_number()

    cursor.execute('''
        INSERT INTO orders (number, client_id, status, ship_date, address, note)
        VALUES (?, ?, 'draft', ?, ?, ?)
    ''', (number, client_id, ship_date, address, note))

    order_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return order_id, number

def get_orders_by_status(status):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT o.*, c.name as client_name
        FROM orders o
        LEFT JOIN clients c ON o.client_id = c.id
        WHERE o.status = ?
        ORDER BY o.updated_at DESC
    ''', (status,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_order_counts():
    """Возвращает словарь {статус: количество} для левого сайдбара"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT status, COUNT(*) as count
        FROM orders
        GROUP BY status
    ''')
    rows = cursor.fetchall()
    conn.close()
    return {row['status']: row['count'] for row in rows}

def get_order_details(order_id):
    conn = get_connection()
    cursor = conn.cursor()

    # Данные шапки
    cursor.execute('''
        SELECT o.*, c.name as client_name
        FROM orders o
        LEFT JOIN clients c ON o.client_id = c.id
        WHERE o.id = ?
    ''', (order_id,))

    row = cursor.fetchone() # Сохраняем результат в переменную, чтобы не вызывать дважды
    order = dict(row) if row else None

    # Позиции
    cursor.execute('''
        SELECT * FROM order_items
        WHERE order_id = ? AND is_removed = 0
        ORDER BY row_number ASC
    ''', (order_id,))
    items = [dict(row) for row in cursor.fetchall()]

    conn.close()
    return order, items

def change_order_status(order_id, new_status):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE orders
        SET status = ?, updated_at = ?
        WHERE id = ?
    ''', (new_status, datetime.now(), order_id))
    conn.commit()
    conn.close()

# === Работа с позициями (для редактирования менеджером) ===

def save_order_items(order_id, items: list[dict]):
    """Сохраняет распознанные парсером позиции"""
    conn = get_connection()
    cursor = conn.cursor()
    for item in items:
        cursor.execute('''
            INSERT INTO order_items
            (order_id, row_number, raw_name, barcode, final_name,
             parsed_quantity, final_quantity, match_method, confidence)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            order_id, item.get('row_number'), item.get('raw_name'), item.get('barcode'),
            item.get('final_name'), item.get('quantity'), item.get('quantity'), # final = parsed initially
            item.get('match_method'), item.get('confidence')
        ))
    conn.commit()
    conn.close()

def update_item_quantity(item_id, new_quantity):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE order_items SET final_quantity = ? WHERE id = ?
    ''', (new_quantity, item_id))
    conn.commit()
    conn.close()

def remove_item(item_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE order_items SET is_removed = 1 WHERE id = ?
    ''', (item_id,))
    conn.commit()
    conn.close()

# === Утилиты (для обратной совместимости и клиентов) ===

def get_all_clients():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM clients WHERE is_active = 1 ORDER BY name")
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def create_client(name, address, col_barcode_idx, col_name_idx, col_qty_idx):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute('''
            INSERT INTO clients (name, address, col_barcode_idx, col_name_idx, col_qty_idx)
            VALUES (?, ?, ?, ?, ?)
        ''', (name, address, col_barcode_idx, col_name_idx, col_qty_idx))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()

def delete_order(order_id):
    """Физически удаляет заявку и все её позиции"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM order_items WHERE order_id = ?", (order_id,))
    cursor.execute("DELETE FROM orders WHERE id = ?", (order_id,))
    conn.commit()
    conn.close()

def delete_item(item_id):
    """Физически удаляет позицию из заявки"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM order_items WHERE id = ?", (item_id,))
    conn.commit()
    conn.close()

# Инициализируем БД при импорте
init_db()
