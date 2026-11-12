# app.py
import shutil
import uuid
from pathlib import Path

from flask import Flask, render_template, request, redirect, url_for, jsonify, session

from parser_core import process_file
from file_preview import build_preview, PreviewError
from paths import TMP_DIR, ARCHIVE_DIR, ensure_dirs
from db import (
    init_db, attach_order_file,
    save_order_items, get_all_clients,
    create_order, get_connection,
    get_orders_by_status, get_order_counts, get_order_details,
    change_order_status, update_item_quantity, update_item_details,
    remove_item, restore_item, add_manual_item, check_order_readiness,
    delete_order
)
from identifier import load_json, PRODUCTS_FILE

app = Flask(__name__)
app.secret_key = 'saules-manager-2026-secret-key'

ALLOWED_EXTENSIONS = {'xlsx', 'xls', 'csv'}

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


@app.route('/')
def index():
    clients = get_all_clients()
    order_counts = get_order_counts()
    return render_template('index.html',
                           clients=clients,
                           order_counts=order_counts)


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

    results = process_file(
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


@app.route('/orders/<int:order_id>')
def order_detail(order_id):
    order, items = get_order_details(order_id)
    if not order:
        return "Заявка не найдена", 404

    clients = get_all_clients()
    order_counts = get_order_counts()

    # Проверка готовности (без удалённых)
    is_ready, issues = check_order_readiness(order_id)

    # Группировка дубликатов по ШК (без удалённых)
    active_items = [i for i in items if not i['is_removed']]
    barcode_counts = {}
    for item in active_items:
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

        # Количество
        if item.get('final_quantity', 0) == 0:
            item['is_problem'] = True
            item['is_zero_qty'] = True

        # qty_note
        if item.get('qty_note'):
            item['is_problem'] = True
            item['is_qty_note'] = True

        # Метод сопоставления
        trusted = {'barcode', 'name_exact', 'manual'}
        if item.get('match_method') not in trusted:
            item['is_problem'] = True
            item['is_unrecognized'] = True

        # Дубликаты по ШК
        bc = item.get('barcode')
        if bc and barcode_counts.get(bc, 0) > 1:
            item['is_problem'] = True
            item['is_duplicate'] = True

    has_issues = not is_ready

    return render_template('order_detail.html',
                           order=order,
                           items=items,
                           clients=clients,
                           order_counts=order_counts,
                           has_issues=has_issues,
                           issues=issues,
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
    data = request.get_json()
    new_status = data.get('status')

    # Белый список статусов
    allowed_statuses = {'draft', 'warehouse', 'assembly', 'ready', 'shipped'}
    if new_status not in allowed_statuses:
        return jsonify({"success": False, "error": "Недопустимый статус"}), 400

    order, _ = get_order_details(order_id)
    if not order:
        return jsonify({"success": False, "error": "Заявка не найдена"}), 404

    if order['status'] == 'draft' and new_status == 'warehouse':
        is_ready, issues = check_order_readiness(order_id)
        if not is_ready:
            return jsonify({
                "success": False,
                "error": "Заявка не готова к отправке",
                "issues": issues
            }), 400

    change_order_status(order_id, new_status)
    return jsonify({"success": True})


@app.route('/api/items/<int:item_id>/quantity', methods=['POST'])
def api_update_quantity(item_id):
    data = request.get_json()
    new_qty = data.get('quantity')
    if new_qty is not None:
        try:
            qty_int = int(new_qty)
            if qty_int < 0:
                return jsonify({"success": False, "error": "Количество не может быть отрицательным"}), 400
            update_item_quantity(item_id, qty_int)
            return jsonify({"success": True})
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Некорректное количество"}), 400
    return jsonify({"success": False}), 400


@app.route('/api/items/<int:item_id>/remove', methods=['POST'])
def api_remove_item(item_id):
    remove_item(item_id)
    return jsonify({"success": True})


@app.route('/api/items/<int:item_id>/restore', methods=['POST'])
def api_restore_item(item_id):
    restore_item(item_id)
    return jsonify({"success": True})


@app.route('/api/items/<int:item_id>/update', methods=['POST'])
def api_update_item(item_id):
    data = request.get_json()
    final_name = data.get('final_name')
    barcode = data.get('barcode')

    if not final_name:
        return jsonify({"success": False, "error": "Название обязательно"}), 400

    products = load_json(PRODUCTS_FILE)

    if barcode:
        if barcode not in products:
            return jsonify({"success": False, "error": f"Товар со штрих-кодом {barcode} не найден в каталоге"}), 400
        final_name = products[barcode]['name']
    else:
        found = False
        for bc, prod in products.items():
            if prod['name'].lower() == final_name.lower():
                barcode = bc
                final_name = prod['name']
                found = True
                break
        if not found:
            return jsonify({"success": False, "error": "Товар не найден в каталоге. Выберите из списка."}), 400

    update_item_details(item_id, final_name, barcode, 'manual')
    return jsonify({"success": True})


@app.route('/api/orders/<int:order_id>/add-item', methods=['POST'])
def api_add_item(order_id):
    data = request.get_json()
    raw_name = data.get('raw_name', '').strip()
    barcode = data.get('barcode', '').strip()
    final_name = data.get('final_name', '').strip()
    quantity = data.get('quantity', 0)

    if not final_name:
        return jsonify({"success": False, "error": "Название обязательно"}), 400

    try:
        quantity = int(quantity)
        if quantity < 0:
            return jsonify({"success": False, "error": "Количество не может быть отрицательным"}), 400
    except (ValueError, TypeError):
        return jsonify({"success": False, "error": "Некорректное количество"}), 400

    item_id = add_manual_item(order_id, raw_name or final_name, barcode, final_name, quantity)
    return jsonify({"success": True, "item_id": item_id})


@app.route('/api/orders/<int:order_id>/delete', methods=['POST'])
def api_delete_order(order_id):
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


@app.route('/api/clients', methods=['POST'])
def api_create_client():
    data = request.get_json()
    name = data.get('name', '').strip()
    address = data.get('address', '').strip()

    if not name:
        return jsonify({"success": False, "error": "Название клиента обязательно"}), 400

    success = create_client(name, address, None, None, None)
    if success:
        return jsonify({"success": True})
    else:
        return jsonify({"success": False, "error": "Клиент с таким названием уже существует"}), 400


if __name__ == '__main__':
    app.run(debug=True, host='127.0.0.1', port=5000)
