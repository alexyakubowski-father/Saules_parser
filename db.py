# db.py
import sqlite3
from pathlib import Path

DATA_DIR = Path('data')
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / 'parser.db'

def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    # 1. Таблица заявок (товары)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER,
            source_file TEXT NOT NULL,
            row_number INTEGER,
            raw_name TEXT NOT NULL,
            barcode TEXT,
            final_name TEXT,
            quantity INTEGER NOT NULL,
            match_method TEXT,
            confidence REAL,
            status TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    try: cursor.execute('ALTER TABLE applications ADD COLUMN order_id INTEGER')
    except: pass

    # 2. Таблица клиентов (справочник + шаблоны по НОМЕРАМ СТОЛБЦОВ)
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
    # Удаляем старые текстовые колонки, если они были
    try: cursor.execute('ALTER TABLE clients DROP COLUMN col_barcode')
    except: pass
    try: cursor.execute('ALTER TABLE clients DROP COLUMN col_name')
    except: pass
    try: cursor.execute('ALTER TABLE clients DROP COLUMN col_qty')
    except: pass
    # Добавляем новые числовые колонки
    try: cursor.execute('ALTER TABLE clients ADD COLUMN col_barcode_idx INTEGER')
    except: pass
    try: cursor.execute('ALTER TABLE clients ADD COLUMN col_name_idx INTEGER')
    except: pass
    try: cursor.execute('ALTER TABLE clients ADD COLUMN col_qty_idx INTEGER')
    except: pass

    # 3. Таблица заказов
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER,
            source_file TEXT,
            ship_date TEXT,
            address TEXT,
            note TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (client_id) REFERENCES clients(id)
        )
    ''')

    # Заполняем клиентов по умолчанию, если таблица пуста
    cursor.execute("SELECT COUNT(*) FROM clients")
    if cursor.fetchone()[0] == 0:
        default_clients = ['Эрнесс', 'Долгиновский']
        for c in default_clients:
            cursor.execute("INSERT INTO clients (name) VALUES (?)", (c,))

    conn.commit()
    conn.close()
    print(f"✅ База данных инициализирована: {DB_PATH}")

# === Новые функции для клиентов ===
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

def create_order(client_id, source_file, ship_date, address, note):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO orders (client_id, source_file, ship_date, address, note)
        VALUES (?, ?, ?, ?, ?)
    ''', (client_id, source_file, ship_date, address, note))
    conn.commit()
    order_id = cursor.lastrowid
    conn.close()
    return order_id

def update_applications_order_id(order_id, source_file):
    """Привязывает товары к заказу по имени файла"""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE applications SET order_id = ?
        WHERE source_file = ? AND order_id IS NULL
    ''', (order_id, source_file))
    conn.commit()
    conn.close()

# === Функции для работы с товарами ===

def save_results(results: list[dict], source_file: str):
    conn = get_connection()
    cursor = conn.cursor()
    for r in results:
        cursor.execute('''
            INSERT INTO applications
            (source_file, row_number, raw_name, barcode, final_name, quantity, match_method, confidence, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            source_file, r.get('row_number'), r.get('raw_name'), r.get('barcode'),
            r.get('final_name'), r.get('quantity'), r.get('match_method'),
            r.get('confidence'), r.get('status')
        ))
    conn.commit()
    conn.close()

def get_all_results(limit=100):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT a.*, c.name as client_name
        FROM applications a
        LEFT JOIN orders o ON a.order_id = o.id
        LEFT JOIN clients c ON o.client_id = c.id
        ORDER BY a.id DESC LIMIT ?
    ''', (limit,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_review_results():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT a.*, c.name as client_name
        FROM applications a
        LEFT JOIN orders o ON a.order_id = o.id
        LEFT JOIN clients c ON o.client_id = c.id
        WHERE a.status = 'NEEDS_REVIEW'
        ORDER BY a.id DESC
    ''')
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def clear_db():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM applications')
    cursor.execute('DELETE FROM orders')
    conn.commit()
    conn.close()

# Инициализируем БД при импорте
init_db()
