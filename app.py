# app.py
import shutil
import uuid
from pathlib import Path

from flask import Flask, render_template, request, redirect, url_for, jsonify, session, flash

from parser_core import process_file_report
from file_preview import build_preview, PreviewError
from table_reader import SUPPORTED_EXTENSIONS
from paths import TMP_DIR, ARCHIVE_DIR, ensure_dirs
from db import (
    init_db, attach_order_file,
    save_order_items, get_all_clients, create_client,
    create_order, get_connection,
    get_orders_by_status, get_order_counts, get_order_details,
    change_order_status, update_item_quantity, update_item_details,
    remove_item, restore_item, delete_item,
    add_manual_item, check_order_readiness,
    delete_order
)
from identifier import load_json, PRODUCTS_FILE

app = Flask(__name__)
app.secret_key = 'saules-manager-2026-secret-key'

ALLOWED_EXTENSIONS = {e.lstrip('.') for e in SUPPORTED_EXTENSIONS}

ensure_dirs()
init_db()


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def _client_id_or_none(value):
    if value in (None, '', 'new'):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _int_or_none(value):
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _render_mapping(pending, header_row=None, selected=None, error=None):
    """Единая точка отрисовки страницы разметки."""
    preview = build_preview(
        pending['filepath'],
        client_id=_client_id_or_none(pending.get('client_id')),
        header_row=header_row
    )
    if selected is None:
        selected = dict(preview['suggested'])
    selected = dict(selected)
    selected['header_row'] = preview['header_row']

    session['pending_order'] = {**pending, 'header_row': preview['header_row']}

    return render_template('map_columns.html',
                           filename=pending['filename'],
                           preview=preview,
                           selected=selected,
                           error=error,
                           suggestion_source=preview['suggestion_source'])


def excel_col_to_number(col_str: str):
    """Конвертирует буквенное обозначение колонки Excel в число. A=1, B=2, AA=27..."""
    if not col_str:
        return None
    col_str = col_str.strip().upper()
    if col_str.isdigit():
        return int(col_str)
    result = 0
    for char in col_str:
        if not ('A' <= char <= 'Z'):
            return None
        result = result * 26 + (ord(char) - ord('A') + 1)
    return result

TRUSTED_MATCH_METHODS = {'barcode', 'name_exact', 'manual'}
EDITABLE_STATUS = 'draft'


def _decorate_items(items):
    """Флаги проблем. Удалённые позиции в проверках не участвуют."""
    active = [i for i in items if not i['is_removed']]
    barcode_counts = {}
    for item in active:
        bc = item.get('barcode')
        if bc:
            barcode_counts[bc] = barcode_counts.get(bc, 0) + 1

    for item in items:
        item['is_problem'] = False
        item['is_duplicate'] = False
        item['is_zero_qty'] = False
        item['is_qty_note'] = False
        item['is_unrecognized'] = False

        if item['is_removed']:
            continue

        if item.get('final_quantity', 0) == 0:
            item['is_problem'] = True
            item['is_zero_qty'] = True
        if item.get('qty_note'):
            item['is_problem'] = True
            item['is_qty_note'] = True
        if item.get('match_method') not in TRUSTED_MATCH_METHODS:
            item['is_problem'] = True
            item['is_unrecognized'] = True
        bc = item.get('barcode')
        if bc and barcode_counts.get(bc, 0) > 1:
            item['is_problem'] = True
            item['is_duplicate'] = True
    return items


def _order_state(order_id):
    """Единое состояние заявки для страницы и для всех API-ответов."""
    order, items = get_order_details(order_id)
    if not order:
        return None

    _decorate_items(items)
    is_ready, issues = check_order_readiness(order_id)
    is_draft = order['status'] == EDITABLE_STATUS
    visible = items if is_draft else [i for i in items if not i['is_removed']]
    counted = [i for i in items if not i['is_removed'] and i.get('final_quantity', 0) > 0]

    return {
        'status': order['status'],
        'is_draft': is_draft,
        'show_source': is_draft and bool(order.get('source_file')),
        'has_issues': not is_ready,
        'issues': issues,
        'positions': len(counted),
        'units': sum(i['final_quantity'] for i in counted),
        'items': [{
            'id': i['id'],
            'raw_name': i.get('raw_name') or '',
            'raw_quantity': i.get('raw_quantity') or '',
            'raw_barcode': i.get('raw_barcode') or '',
            'final_name': i.get('final_name') or i.get('raw_name') or '',
            'barcode': i.get('barcode') or '',
            'final_quantity': i.get('final_quantity', 0),
            'qty_note': i.get('qty_note') or '',
            'match_method': i.get('match_method') or '',
            'is_removed': bool(i['is_removed']),
            'is_problem': i['is_problem'],
            'is_duplicate': i['is_duplicate'],
            'is_zero_qty': i['is_zero_qty'],
            'is_qty_note': i['is_qty_note'],
            'is_unrecognized': i['is_unrecognized'],
        } for i in visible],
    }


def _state_response(order_id, extra=None):
    state = _order_state(order_id)
    if state is None:
        return jsonify({'success': False, 'error': 'Заявка не найдена'}), 404
    payload = {'success': True, 'state': state}
    if extra:
        payload.update(extra)
    return jsonify(payload)


def _order_editable_guard(order_id):
    order, _ = get_order_details(order_id)
    if not order:
        return jsonify({'success': False, 'error': 'Заявка не найдена'}), 404
    if order['status'] != EDITABLE_STATUS:
        return jsonify({'success': False,
                        'error': 'Заявка передана на склад — правки запрещены'}), 409
    return None


def _item_editable_guard(item_id):
    """Правки позиции разрешены только в черновике."""
    conn = get_connection()
    try:
        row = conn.execute(
            """SELECT o.id AS order_id, o.status AS status
               FROM order_items i JOIN orders o ON o.id = i.order_id
               WHERE i.id = ?""",
            (item_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None, (jsonify({'success': False, 'error': 'Позиция не найдена'}), 404)
    if row['status'] != EDITABLE_STATUS:
        return None, (jsonify({'success': False,
                               'error': 'Заявка передана на склад — правки запрещены'}), 409)
    return row['order_id'], None


def _clear_qty_note(item_id):
    """Ручная правка количества снимает пометку парсера."""
    conn = get_connection()
    try:
        conn.execute("UPDATE order_items SET qty_note = NULL WHERE id = ?", (item_id,))
        conn.commit()
    finally:
        conn.close()

@app.route('/')
def index():
    clients = get_all_clients()
    order_counts = get_order_counts()
    return render_template('index.html',
                           clients=clients,
                           order_counts=order_counts)


@app.route('/api/clients/<int:client_id>/addresses')
def api_client_addresses(client_id):
    """Адреса клиента: из карточки + последние из истории заявок (ветка H)."""
    conn = get_connection()
    try:
        client = conn.execute(
            "SELECT address FROM clients WHERE id = ?", (client_id,)
        ).fetchone()
        if not client:
            return jsonify({"error": "Клиент не найден"}), 404

        rows = conn.execute(
            """SELECT address, MAX(created_at) AS last_used, COUNT(*) AS uses
               FROM orders
               WHERE client_id = ? AND address IS NOT NULL AND TRIM(address) <> ''
               GROUP BY address
               ORDER BY last_used DESC
               LIMIT 8""",
            (client_id,)
        ).fetchall()
    finally:
        conn.close()

    result = []
    seen = set()

    default_address = (client['address'] or '').strip()
    if default_address:
        result.append({'address': default_address, 'source': 'default'})
        seen.add(default_address.lower())

    for row in rows:
        value = (row['address'] or '').strip()
        if not value or value.lower() in seen:
            continue
        seen.add(value.lower())
        result.append({'address': value, 'source': 'history', 'uses': row['uses']})

    return jsonify({'addresses': result})


@app.route('/upload', methods=['POST'])
def upload_file():
    client_id = request.form.get('client_id')
    ship_date = request.form.get('ship_date')
    address = request.form.get('address')
    note = request.form.get('note')
    manual_entry = request.form.get('manual_entry') == 'on'

    if manual_entry:
        order_id, order_number = create_order(client_id, None, ship_date, address, note)
        return redirect(url_for('order_detail', order_id=order_id))

    if 'file' not in request.files:
        return redirect(url_for('index'))

    file = request.files['file']
    if file.filename == '':
        return redirect(url_for('index'))

    if file and allowed_file(file.filename):
        original_name = file.filename
        ext = Path(original_name).suffix.lower()
        tmp_path = TMP_DIR / f"{uuid.uuid4().hex}{ext}"
        file.save(tmp_path)

        pending = {
            'client_id': client_id,
            'ship_date': ship_date,
            'address': address,
            'note': note,
            'filename': original_name,
            'filepath': str(tmp_path)
        }

        try:
            return _render_mapping(pending)
        except PreviewError as e:
            print(f"Ошибка чтения файла для разметки: {e}")
            tmp_path.unlink(missing_ok=True)
            return f"Ошибка чтения файла: {e}", 400

    return redirect(url_for('index'))


@app.route('/map_columns', methods=['GET', 'POST'])
def map_columns():
    """Перерисовка разметки: смена строки заголовков без создания заявки."""
    pending = session.get('pending_order')
    if not pending:
        return redirect(url_for('index'))

    if not Path(pending['filepath']).exists():
        session.pop('pending_order', None)
        return redirect(url_for('index'))

    header_row = _int_or_none(request.values.get('header_row'))

    try:
        preview = build_preview(
            pending['filepath'],
            client_id=_client_id_or_none(pending.get('client_id')),
            header_row=header_row
        )
    except PreviewError as e:
        return f"Ошибка чтения файла: {e}", 400

    if request.method == 'POST':
        selected = {}
        for key, field in (('name', 'name_idx'), ('qty', 'qty_idx'), ('barcode', 'barcode_idx')):
            if field in request.form:
                selected[key] = _int_or_none(request.form.get(field))
            else:
                selected[key] = preview['suggested'].get(key)
    else:
        selected = dict(preview['suggested'])

    return _render_mapping(pending, header_row=preview['header_row'], selected=selected)


@app.route('/process_mapped', methods=['POST'])
def process_mapped():
    pending = session.get('pending_order')
    if not pending:
        return redirect(url_for('index'))

    name_idx = _int_or_none(request.form.get('name_idx'))
    qty_idx = _int_or_none(request.form.get('qty_idx'))
    barcode_idx = _int_or_none(request.form.get('barcode_idx'))
    header_row = _int_or_none(request.form.get('header_row'))
    if header_row is None:
        header_row = pending.get('header_row')

    selected = {'name': name_idx, 'qty': qty_idx, 'barcode': barcode_idx}

    def fail(message):
        try:
            return _render_mapping(pending, header_row=header_row,
                                   selected=selected, error=message)
        except PreviewError as e:
            return f"Ошибка чтения файла: {e}", 400

    if not name_idx or not qty_idx:
        return fail('Выберите столбцы «Наименование» и «Количество».')
    if name_idx == qty_idx:
        return fail('Наименование и количество не могут быть одним столбцом.')
    if barcode_idx and barcode_idx in (name_idx, qty_idx):
        return fail('Штрих-код не может совпадать с наименованием или количеством.')

    tmp_path = Path(pending['filepath'])
    if not tmp_path.exists():
        session.pop('pending_order', None)
        return redirect(url_for('index'))

    results, parse_warnings = process_file_report(
        str(tmp_path),
        client_id=_client_id_or_none(pending['client_id']),
        force_cols={'name': name_idx, 'qty': qty_idx, 'barcode': barcode_idx},
        header_row=header_row
    )

    # Заявка создаётся только после успешного разбора — номер не расходуется зря
    if not results:
        return fail('В файле не найдено ни одной строки с товаром. '
                    'Проверьте строку заголовков и разметку столбцов.')
    if 'error' in results[0]:
        return fail(results[0]['error'])

    order_id, order_number = create_order(
        pending['client_id'],
        pending['filename'],
        pending['ship_date'],
        pending['address'],
        pending['note']
    )
    save_order_items(order_id, results)

    try:
        archive_path = ARCHIVE_DIR / f"{order_number}{tmp_path.suffix.lower()}"
        shutil.move(str(tmp_path), str(archive_path))
        attach_order_file(order_id, archive_path)
    except Exception as e:
        print(f"Не удалось переместить файл в архив: {e}")

    session.pop('pending_order', None)
    for message in parse_warnings:
        flash(message, 'warning')
    return redirect(url_for('order_detail', order_id=order_id))


@app.route('/orders/<status>')
def orders_by_status(status):
    orders = get_orders_by_status(status)
    clients = get_all_clients()
    order_counts = get_order_counts()

    status_titles = {
        'draft': 'Черновик',
        'warehouse': 'Отправлено на склад',
        'assembly': 'На сборке',
        'ready': 'Скомплектовано',
        'shipped': 'Отгружено'
    }

    conn = get_connection()
    cursor = conn.cursor()
    for o in orders:
        cursor.execute(
            "SELECT COUNT(*) as cnt FROM order_items WHERE order_id = ? AND is_removed = 0",
            (o['id'],)
        )
        row = cursor.fetchone()
        o['items_count'] = row['cnt'] if row else 0
    conn.close()

    return render_template('orders_list.html',
                           orders=orders,
                           status=status,
                           clients=clients,
                           order_counts=order_counts,
                           status_titles=status_titles)


PICK_UNSET = 10 ** 9

def _pick_number(value):
    """Номер группы отбора: целое или None. Текст и пустое значение — не номер."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value or '').strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _pick_sort_key(item, products):
    """Маршрут отбора: группа → подгруппа → наименование. Без номера — в конец."""
    product = products.get(item.get('barcode') or '') or {}
    group = _pick_number(product.get('group'))
    subgroup = _pick_number(product.get('subgroup'))
    name = ' '.join((item.get('final_name') or '').split()).lower().replace('ё', 'е')
    return (
        group if group is not None else PICK_UNSET,
        subgroup if subgroup is not None else PICK_UNSET,
        name,
    )


def _print_items(items):
    """Порядок отбора для печати. Новый список: экранная таблица не меняется."""
    products = load_json(PRODUCTS_FILE)
    return sorted(items, key=lambda i: _pick_sort_key(i, products))

@app.route('/orders/<int:order_id>')
def order_detail(order_id):
    order, _ = get_order_details(order_id)
    if not order:
        return "Заявка не найдена", 404

    state = _order_state(order_id)

    return render_template('order_detail.html',
                           order=order,
                           items=state['items'],
                           print_items=_print_items(state['items']),
                           initial_state=state,
                           clients=get_all_clients(),
                           order_counts=get_order_counts(),
                           has_issues=state['has_issues'],
                           issues=state['issues'],
                           show_source=state['show_source'],
                           is_draft=state['is_draft'],
                           positions=state['positions'],
                           units=state['units'],
                           current_status=order['status'])

@app.route('/orders/<int:order_id>/export')
def export_order(order_id):
    """Экспорт заявки в Excel (без удалённых и нулевых, с шапкой)."""
    order, items = get_order_details(order_id)
    if not order:
        return "Заявка не найдена", 404

    import pandas as pd
    from io import BytesIO

    # Фильтр: только активные позиции с количеством > 0
    active_items = [
        i for i in items
        if not i['is_removed'] and i.get('final_quantity', 0) > 0
    ]

    # Шапка
    header_data = [
        ['Номер заявки', order['number']],
        ['Клиент', order.get('client_name') or '—'],
        ['Дата отгрузки', order.get('ship_date') or '—'],
        ['Адрес', order.get('address') or '—'],
        ['Исходный файл', order.get('source_file') or '—'],
        [],
        ['№', 'Штрих-код', 'Наименование', 'Количество']
    ]

    # Позиции
    item_data = []
    for i, item in enumerate(active_items, 1):
        item_data.append([
            i,
            item.get('barcode', ''),
            item.get('final_name') or item.get('raw_name', ''),
            item.get('final_quantity', 0)
        ])

    # Итог
    total_qty = sum(i['final_quantity'] for i in active_items)
    item_data.append([])
    item_data.append(['', '', 'Итого позиций:', len(active_items)])
    item_data.append(['', '', 'Итого единиц:', total_qty])

    all_data = header_data + item_data
    df = pd.DataFrame(all_data)

    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, header=False, sheet_name='Заявка')

    output.seek(0)

    from flask import send_file
    return send_file(
        output,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f"Заявка_{order['number']}.xlsx"
    )


@app.route('/api/orders/<int:order_id>/status', methods=['POST'])
def api_change_status(order_id):
    data = request.get_json(silent=True) or {}
    new_status = data.get('status')

    allowed_statuses = {'draft', 'warehouse', 'assembly', 'ready', 'shipped'}
    if new_status not in allowed_statuses:
        return jsonify({"success": False, "error": "Недопустимый статус"}), 400

    order, _ = get_order_details(order_id)
    if not order:
        return jsonify({"success": False, "error": "Заявка не найдена"}), 404

    if order['status'] == 'draft' and new_status == 'warehouse':
        is_ready, issues = check_order_readiness(order_id)
        if not is_ready:
            return jsonify({"success": False,
                            "error": "Заявка не готова к отправке",
                            "issues": issues}), 400

    change_order_status(order_id, new_status)
    return _state_response(order_id)


@app.route('/api/items/<int:item_id>/quantity', methods=['POST'])
def api_update_quantity(item_id):
    order_id, error = _item_editable_guard(item_id)
    if error:
        return error

    data = request.get_json(silent=True) or {}
    try:
        qty_int = int(data.get('quantity'))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Некорректное количество"}), 400
    if qty_int < 0:
        return jsonify({"success": False,
                        "error": "Количество не может быть отрицательным"}), 400

    update_item_quantity(item_id, qty_int)
    _clear_qty_note(item_id)
    return _state_response(order_id)


@app.route('/api/items/<int:item_id>/remove', methods=['POST'])
def api_remove_item(item_id):
    order_id, error = _item_editable_guard(item_id)
    if error:
        return error
    remove_item(item_id)
    return _state_response(order_id)


@app.route('/api/items/<int:item_id>/restore', methods=['POST'])
def api_restore_item(item_id):
    order_id, error = _item_editable_guard(item_id)
    if error:
        return error
    restore_item(item_id)
    return _state_response(order_id)


@app.route('/api/items/<int:item_id>/update', methods=['POST'])
def api_update_item(item_id):
    order_id, error = _item_editable_guard(item_id)
    if error:
        return error

    data = request.get_json(silent=True) or {}
    barcode = (data.get('barcode') or '').strip()
    final_name = (data.get('final_name') or '').strip()

    products = load_json(PRODUCTS_FILE)
    if barcode:
        if barcode not in products:
            return jsonify({"success": False,
                            "error": f"Товар со штрих-кодом {barcode} не найден в каталоге"}), 400
        final_name = products[barcode]['name']
    else:
        for bc, prod in products.items():
            if prod['name'].lower() == final_name.lower():
                barcode, final_name = bc, prod['name']
                break
        else:
            return jsonify({"success": False,
                            "error": "Выберите товар из списка"}), 400

    update_item_details(item_id, final_name, barcode, 'manual')
    return _state_response(order_id)


@app.route('/api/orders/<int:order_id>/add-item', methods=['POST'])
def api_add_item(order_id):
    error = _order_editable_guard(order_id)
    if error:
        return error

    data = request.get_json(silent=True) or {}
    barcode = (data.get('barcode') or '').strip()
    final_name = (data.get('final_name') or '').strip()

    products = load_json(PRODUCTS_FILE)
    if barcode not in products:
        return jsonify({"success": False, "error": "Выберите товар из списка"}), 400
    final_name = products[barcode]['name']

    try:
        quantity = int(data.get('quantity', 0))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Некорректное количество"}), 400
    if quantity < 0:
        return jsonify({"success": False,
                        "error": "Количество не может быть отрицательным"}), 400

    item_id = add_manual_item(order_id, final_name, barcode, final_name, quantity)
    return _state_response(order_id, {'item_id': item_id})


@app.route('/api/orders/<int:order_id>/delete', methods=['POST'])
def api_delete_order(order_id):
    error = _order_editable_guard(order_id)
    if error:
        return error
    delete_order(order_id)
    return jsonify({"success": True})


@app.route('/clients', methods=['GET', 'POST'])
def manage_clients():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        address = request.form.get('address', '').strip()

        col_barcode_raw = request.form.get('col_barcode_idx', '').strip()
        col_name_raw = request.form.get('col_name_idx', '').strip()
        col_qty_raw = request.form.get('col_qty_idx', '').strip()

        col_barcode_idx = excel_col_to_number(col_barcode_raw)
        col_name_idx = excel_col_to_number(col_name_raw)
        col_qty_idx = excel_col_to_number(col_qty_raw)

        if name and col_name_idx and col_qty_idx:
            success = create_client(name, address, col_barcode_idx, col_name_idx, col_qty_idx)
            if success:
                return redirect(url_for('manage_clients', success=1))
            else:
                return redirect(url_for('manage_clients', error=1))
        else:
            return redirect(url_for('manage_clients', error=2))

    clients = get_all_clients()
    return render_template('clients.html', clients=clients,
                           success=request.args.get('success'),
                           error=request.args.get('error'))


@app.route('/api/catalog')
def api_catalog():
    """Возвращает список товаров из каталога для поиска"""
    products = load_json(PRODUCTS_FILE)
    catalog = [{"barcode": bc, "name": data["name"]} for bc, data in products.items()]
    return jsonify(catalog)

@app.route('/api/clients/<int:client_id>', methods=['GET'])
def api_get_client(client_id):
    """Возвращает данные клиента для автозаполнения адреса (ветка H)"""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT name, address FROM clients WHERE id = ?", (client_id,)
        ).fetchone()
        if row:
            return jsonify({"name": row['name'], "address": row['address'] or ""})
        return jsonify({"error": "Клиент не найден"}), 404
    finally:
        conn.close()

@app.route('/api/clients', methods=['POST'])
def api_create_client():
    """Создаёт клиента и возвращает его id, чтобы форма не перезагружалась."""
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    address = (data.get('address') or '').strip()

    if not name:
        return jsonify({"success": False, "error": "Название клиента обязательно"}), 400

    # Сравнение с учётом регистра и пробелов (SQLite NOCASE не работает с кириллицей)
    conn = get_connection()
    try:
        rows = conn.execute("SELECT id, name, address FROM clients").fetchall()
    finally:
        conn.close()

    existing = next((r for r in rows if (r['name'] or '').strip().lower() == name.lower()), None)
    if existing:
        return jsonify({
            "success": False,
            "error": f"Клиент «{existing['name']}» уже есть в списке",
            "existing": {
                "id": existing['id'],
                "name": existing['name'],
                "address": existing['address'] or ""
            }
        }), 409

    try:
        created = create_client(name, address, None, None, None)
    except Exception as e:
        print(f"Ошибка создания клиента: {e}")
        return jsonify({"success": False, "error": f"Ошибка базы: {e}"}), 500

    if not created:
        return jsonify({"success": False,
                        "error": "Клиент с таким названием уже существует"}), 409

    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, name, address FROM clients WHERE name = ?", (name,)
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return jsonify({"success": False,
                        "error": "Клиент сохранён, но не найден в базе"}), 500

    return jsonify({
        "success": True,
        "client": {"id": row['id'], "name": row['name'], "address": row['address'] or ""}
    })

if __name__ == '__main__':
    app.run(debug=False, host='127.0.0.1', port=5000)
