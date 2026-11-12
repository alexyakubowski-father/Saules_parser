# db.py
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from paths import DB_PATH, ensure_dirs

SCHEMA_VERSION = 1

_SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS clients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        address TEXT,
        col_barcode_idx INTEGER,
        col_name_idx INTEGER,
        col_qty_idx INTEGER,
        is_active INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        number TEXT UNIQUE NOT NULL,
        client_id INTEGER REFERENCES clients(id),
        status TEXT NOT NULL DEFAULT 'draft',
        ship_date TEXT,
        address TEXT,
        note TEXT,
        source_file TEXT,
        stored_file TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS order_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        row_number INTEGER,
        raw_name TEXT NOT NULL,
        raw_quantity TEXT,
        raw_barcode TEXT,
        barcode TEXT,
        final_name TEXT,
        parsed_quantity INTEGER NOT NULL DEFAULT 0,
        final_quantity INTEGER NOT NULL DEFAULT 0,
        qty_note TEXT,
        is_removed INTEGER NOT NULL DEFAULT 0,
        added_manually INTEGER NOT NULL DEFAULT 0,
        match_method TEXT,
        confidence REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS order_counters (
        year INTEGER PRIMARY KEY,
        last_seq INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_items_order ON order_items(order_id)",
    "CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)",
]


def now_str() -> str:
    """Единый формат времени в БД: локальное время, YYYY-MM-DD HH:MM:SS."""
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def db_read():
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def db_write():
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_db():
    """Явная инициализация. Вызывается из точки входа, не при импорте."""
    ensure_dirs()

    conn = get_connection()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    finally:
        conn.close()

    with db_write() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise RuntimeError(
                f"Схема БД версии {version}, ожидалась {SCHEMA_VERSION}. "
                f"Удали файл {DB_PATH} и запусти приложение снова."
            )

        for stmt in _SCHEMA:
            conn.execute(stmt)

        # Защита от старой базы без нужных колонок
        item_cols = {r['name'] for r in conn.execute("PRAGMA table_info(order_items)")}
        order_cols = {r['name'] for r in conn.execute("PRAGMA table_info(orders)")}
        if not {'raw_barcode', 'qty_note', 'added_manually'} <= item_cols \
                or not {'source_file', 'stored_file'} <= order_cols:
            raise RuntimeError(
                f"Обнаружена старая схема БД. Удали файл {DB_PATH} и запусти снова."
            )

        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

        if conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO clients (name) VALUES (?)",
                [('Триовист',), ('Гиппо',)]
            )

    print(f"База данных готова: {DB_PATH}")


def _normalize_client_id(client_id):
    if client_id in (None, '', 'new'):
        return None
    try:
        return int(client_id)
    except (TypeError, ValueError):
        return None


def create_order(client_id, source_file, ship_date, address, note):
    """Создаёт заявку. Номер: ггммчч-NNNN, счётчик сквозной за год."""
    now = datetime.now()
    ts = now.strftime('%Y-%m-%d %H:%M:%S')
    prefix = now.strftime('%y%m%d')
    year = now.year
    cid = _normalize_client_id(client_id)

    with db_write() as conn:
        conn.execute(
            "INSERT INTO order_counters (year, last_seq) VALUES (?, 1) "
            "ON CONFLICT(year) DO UPDATE SET last_seq = last_seq + 1",
            (year,)
        )
        seq = conn.execute(
            "SELECT last_seq FROM order_counters WHERE year = ?", (year,)
        ).fetchone()[0]
        number = f"{prefix}-{seq:04d}"

        cur = conn.execute(
            """
            INSERT INTO orders
                (number, client_id, status, ship_date, address, note,
                 source_file, created_at, updated_at)
            VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?)
            """,
            (number, cid, ship_date, address, note, source_file, ts, ts)
        )
        return cur.lastrowid, number


def attach_order_file(order_id, stored_file):
    """Записывает путь к архивной копии исходного файла."""
    with db_write() as conn:
        conn.execute(
            "UPDATE orders SET stored_file = ?, updated_at = ? WHERE id = ?",
            (str(stored_file), now_str(), order_id)
        )


def get_orders_by_status(status):
    with db_read() as conn:
        rows = conn.execute(
            """
            SELECT o.*, c.name AS client_name
            FROM orders o
            LEFT JOIN clients c ON o.client_id = c.id
            WHERE o.status = ?
            ORDER BY o.updated_at DESC
            """,
            (status,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_order_counts():
    with db_read() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS count FROM orders GROUP BY status"
        ).fetchall()
    return {r['status']: r['count'] for r in rows}


def get_order_details(order_id):
    with db_read() as conn:
        row = conn.execute(
            """
            SELECT o.*, c.name AS client_name
            FROM orders o
            LEFT JOIN clients c ON o.client_id = c.id
            WHERE o.id = ?
            """,
            (order_id,)
        ).fetchone()
        order = dict(row) if row else None

        items = conn.execute(
            "SELECT * FROM order_items WHERE order_id = ? ORDER BY row_number ASC",
            (order_id,)
        ).fetchall()
    return order, [dict(r) for r in items]


def change_order_status(order_id, new_status):
    with db_write() as conn:
        conn.execute(
            "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
            (new_status, now_str(), order_id)
        )


def save_order_items(order_id, items: list[dict]):
    with db_write() as conn:
        for item in items:
            qty = int(item.get('quantity') or 0)
            conn.execute(
                """
                INSERT INTO order_items
                    (order_id, row_number, raw_name, raw_quantity, raw_barcode,
                     barcode, final_name, parsed_quantity, final_quantity,
                     qty_note, added_manually, match_method, confidence)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    item.get('row_number'),
                    item.get('raw_name'),
                    item.get('raw_quantity'),
                    item.get('raw_barcode'),
                    item.get('barcode'),
                    item.get('final_name'),
                    qty,
                    qty,
                    item.get('qty_note'),
                    int(item.get('added_manually') or 0),
                    item.get('match_method'),
                    item.get('confidence'),
                )
            )


def update_item_quantity(item_id, new_quantity):
    """Обновляет количество и очищает qty_note (менеджер подтвердил значение)."""
    with db_write() as conn:
        conn.execute(
            "UPDATE order_items SET final_quantity = ?, qty_note = NULL WHERE id = ?",
            (new_quantity, item_id)
        )


def update_item_details(item_id, final_name, barcode, match_method='manual'):
    """Обновляет товар позиции (название и ШК)."""
    with db_write() as conn:
        conn.execute(
            """
            UPDATE order_items
            SET final_name = ?, barcode = ?, match_method = ?
            WHERE id = ?
            """,
            (final_name, barcode, match_method, item_id)
        )


def remove_item(item_id):
    """Мягкое удаление: помечает позицию, не стирает."""
    with db_write() as conn:
        conn.execute(
            "UPDATE order_items SET is_removed = 1 WHERE id = ?", (item_id,)
        )


def restore_item(item_id):
    """Восстанавливает удалённую позицию."""
    with db_write() as conn:
        conn.execute(
            "UPDATE order_items SET is_removed = 0 WHERE id = ?", (item_id,)
        )


def add_manual_item(order_id, raw_name, barcode, final_name, quantity):
    """Добавляет позицию вручную."""
    with db_write() as conn:
        cur = conn.execute(
            """
            INSERT INTO order_items
                (order_id, raw_name, barcode, final_name, final_quantity,
                 added_manually, match_method, confidence)
            VALUES (?, ?, ?, ?, ?, 1, 'manual', 1.0)
            """,
            (order_id, raw_name, barcode, final_name, quantity)
        )
        return cur.lastrowid


def check_order_readiness(order_id):
    """
    Проверяет готовность заявки к отправке на склад.
    Возвращает (is_ready: bool, issues: list[str]).
    Не учитывает удалённые позиции.
    """
    with db_read() as conn:
        items = conn.execute(
            """
            SELECT * FROM order_items
            WHERE order_id = ? AND is_removed = 0
            """,
            (order_id,)
        ).fetchall()

    if not items:
        return False, ["Заявка пустая"]

    issues = []
    trusted_methods = {'barcode', 'name_exact', 'manual'}

    # Группировка по ШК для поиска дубликатов
    barcode_groups = {}
    for item in items:
        bc = item['barcode']
        if bc:
            if bc not in barcode_groups:
                barcode_groups[bc] = []
            barcode_groups[bc].append(item)

    for item in items:
        # Проверка количества
        if item['final_quantity'] == 0:
            issues.append(f"Позиция '{item['raw_name']}': количество не указано")

        # Проверка qty_note (требуется уточнение)
        if item['qty_note']:
            issues.append(f"Позиция '{item['raw_name']}': {item['qty_note']}")

        # Проверка метода сопоставления
        if item['match_method'] not in trusted_methods:
            if item['barcode'] and item['match_method'] == 'barcode_unknown':
                issues.append(f"Позиция '{item['raw_name']}': ШК не найден в справочнике")
            elif item['match_method'] == 'fuzzy_hint':
                issues.append(f"Позиция '{item['raw_name']}': требует проверки (подсказка)")
            else:
                issues.append(f"Позиция '{item['raw_name']}': не распознана")

        # Проверка дубликатов по ШК
        bc = item['barcode']
        if bc and len(barcode_groups.get(bc, [])) > 1:
            issues.append(f"Позиция '{item['raw_name']}': дубликат (ШК {bc})")

    return len(issues) == 0, issues


def get_all_clients():
    with db_read() as conn:
        rows = conn.execute(
            "SELECT * FROM clients WHERE is_active = 1 ORDER BY name"
        ).fetchall()
    return [dict(r) for r in rows]


def create_client(name, address, col_barcode_idx, col_name_idx, col_qty_idx):
    try:
        with db_write() as conn:
            conn.execute(
                """
                INSERT INTO clients
                    (name, address, col_barcode_idx, col_name_idx, col_qty_idx)
                VALUES (?, ?, ?, ?, ?)
                """,
                (name, address, col_barcode_idx, col_name_idx, col_qty_idx)
            )
        return True
    except sqlite3.IntegrityError:
        return False


def delete_order(order_id):
    """Позиции удаляются каскадом (ON DELETE CASCADE)."""
    with db_write() as conn:
        conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))


def delete_item(item_id):
    """Физическое удаление позиции."""
    with db_write() as conn:
        conn.execute("DELETE FROM order_items WHERE id = ?", (item_id,))
