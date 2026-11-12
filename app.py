# app.py
import os
from flask import Flask, render_template, request, redirect, url_for, jsonify, session
from werkzeug.utils import secure_filename

from parser_core import process_file
from db import (
    save_order_items, get_all_clients,
    create_order, get_connection,
    get_orders_by_status, get_order_counts, get_order_details,
    change_order_status, update_item_quantity, delete_item,
    create_client, delete_order
)
from identifier import load_json, PRODUCTS_FILE

app = Flask(__name__)
app.secret_key = 'saules-manager-2026-secret-key'

UPLOAD_FOLDER = 'uploads'
ALLOWED_EXTENSIONS = {'xlsx', 'xls', 'csv'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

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

@app.route('/upload', methods=['POST'])
def upload_file():
    client_id = request.form.get('client_id')
    ship_date = request.form.get('ship_date')
    address = request.form.get('address')
    note = request.form.get('note')
    manual_entry = request.form.get('manual_entry') == 'on'

    # Сценарий 1: Ручное заполнение (файл не загружен)
    if manual_entry:
        order_id, order_number = create_order(client_id, 'manual', ship_date, address, note)
        return redirect(url_for('order_detail', order_id=order_id))

    # Сценарий 2: Загрузка файла
    if 'file' not in request.files:
        return redirect(request.url)

    file = request.files['file']
    if file.filename == '':
        return redirect(request.url)

    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(filepath)

        # Читаем только заголовки для страницы разметки
        import pandas as pd
        try:
            if filename.endswith('.csv'):
                df = pd.read_csv(filepath, nrows=5)
            else:
                df = pd.read_excel(filepath, nrows=5)

            columns = [str(col).strip() for col in df.columns]

            # Сохраняем временные данные формы в сессию
            session['pending_order'] = {
                'client_id': client_id,
                'ship_date': ship_date,
                'address': address,
                'note': note,
                'filename': filename,
                'filepath': filepath
            }

            return render_template('map_columns.html', columns=columns, filename=filename)

        except Exception as e:
            print(f"Ошибка чтения файла для разметки: {e}")
            os.remove(filepath)
            return "Ошибка чтения файла. Убедитесь, что это корректный Excel или CSV.", 400

    return redirect(url_for('index'))

@app.route('/process_mapped', methods=['POST'])
def process_mapped():
    pending = session.get('pending_order')
    if not pending:
        return redirect(url_for('index'))

    name_idx = request.form.get('name_idx')
    qty_idx = request.form.get('qty_idx')
    barcode_idx = request.form.get('barcode_idx')

    if not name_idx or not qty_idx:
        return "Не выбраны обязательные столбцы", 400

    # Создаем заявку
    order_id, order_number = create_order(
        pending['client_id'],
        pending['filename'],
        pending['ship_date'],
        pending['address'],
        pending['note']
    )

    # Вызываем парсер с явными индексами (1-based, как ожидает parser_core)
    results = process_file(
        pending['filepath'],
        client_id=int(pending['client_id']) if pending['client_id'] else None,
        force_cols={
            'name': int(name_idx),
            'qty': int(qty_idx),
            'barcode': int(barcode_idx) if barcode_idx else None
        }
    )

    if results and 'error' not in results[0]:
        save_order_items(order_id, results)
    else:
        print(f"Ошибка парсинга: {results}")

    # Очищаем сессию и удаляем файл
    session.pop('pending_order', None)
    if os.path.exists(pending['filepath']):
        os.remove(pending['filepath'])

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
        cursor.execute("SELECT COUNT(*) as cnt FROM order_items WHERE order_id = ? AND is_removed = 0", (o['id'],))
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

    has_issues = False
    for item in items:
        item['is_problem'] = False
        if not item.get('barcode') and item.get('match_method') not in ['name_exact', 'barcode', 'manual']:
            item['is_problem'] = True
            has_issues = True

    name_counts = {}
    for item in items:
        name = item.get('final_name') or item.get('raw_name')
        name_counts[name] = name_counts.get(name, 0) + 1
    for item in items:
        name = item.get('final_name') or item.get('raw_name')
        item['is_duplicate'] = False
        item['is_zero_qty'] = False
        if name_counts[name] > 1:
            item['is_problem'] = True
            item['is_duplicate'] = True
            has_issues = True
        if item.get('final_quantity', 0) == 0:
            item['is_problem'] = True
            item['is_zero_qty'] = True
            has_issues = True

    return render_template('order_detail.html',
                           order=order,
                           items=items,
                           clients=clients,
                           order_counts=order_counts,
                           has_issues=has_issues,
                           current_status=order['status'])  # ← добавлено

@app.route('/orders/<int:order_id>/export')
def export_order(order_id):
    """Экспорт заявки в Excel"""
    order, items = get_order_details(order_id)
    if not order:
        return "Заявка не найдена", 404

    import pandas as pd
    from io import BytesIO

    data = []
    for i, item in enumerate(items, 1):
        data.append({
            '№': i,
            'Штрих-код': item.get('barcode', ''),
            'Наименование': item.get('final_name') or item.get('raw_name', ''),
            'Количество': item.get('final_quantity', 0)
        })

    df = pd.DataFrame(data)

    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Заявка')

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
    if new_status:
        change_order_status(order_id, new_status)
        return jsonify({"success": True})
    return jsonify({"success": False}), 400

@app.route('/api/items/<int:item_id>/quantity', methods=['POST'])
def api_update_quantity(item_id):
    data = request.get_json()
    new_qty = data.get('quantity')
    if new_qty is not None:
        update_item_quantity(item_id, int(new_qty))
        return jsonify({"success": True})
    return jsonify({"success": False}), 400

@app.route('/api/items/<int:item_id>/remove', methods=['POST'])
def api_remove_item(item_id):
    delete_item(item_id)
    return jsonify({"success": True})

@app.route('/api/items/<int:item_id>/update', methods=['POST'])
def api_update_item(item_id):
    data = request.get_json()
    final_name = data.get('final_name')
    barcode = data.get('barcode')

    if not final_name:
        return jsonify({"success": False, "error": "Название обязательно"}), 400

    # Валидация: проверяем, существует ли товар с таким штрих-кодом в базе
    products = load_json(PRODUCTS_FILE)

    if barcode:
        # Если указан штрих-код, он должен быть в базе
        if barcode not in products:
            return jsonify({"success": False, "error": f"Товар со штрих-кодом {barcode} не найден в каталоге"}), 400
        # Используем каноническое название из базы, игнорируя то, что ввёл пользователь
        final_name = products[barcode]['name']
    else:
        # Если штрих-код не указан, ищем по названию
        found = False
        for bc, prod in products.items():
            if prod['name'].lower() == final_name.lower():
                barcode = bc
                final_name = prod['name']
                found = True
                break
        if not found:
            return jsonify({"success": False, "error": "Товар не найден в каталоге. Выберите из списка."}), 400

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE order_items
        SET final_name = ?, barcode = ?, match_method = 'manual'
        WHERE id = ?
    ''', (final_name, barcode, item_id))
    conn.commit()
    conn.close()

    return jsonify({"success": True})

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
    @app.route('/api/items/<int:item_id>/update', methods=['POST'])
    def api_update_item(item_id):
        """Обновление позиции заявки (название, штрих-код)"""
        data = request.get_json()
        final_name = data.get('final_name')
        barcode = data.get('barcode')

        if not final_name:
            return jsonify({"success": False, "error": "Название обязательно"}), 400

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE order_items
            SET final_name = ?, barcode = ?, match_method = 'manual'
            WHERE id = ?
        ''', (final_name, barcode, item_id))
        conn.commit()
        conn.close()

        return jsonify({"success": True})

@app.route('/api/catalog')
def api_catalog():
    """Возвращает список товаров из каталога для поиска"""
    products = load_json(PRODUCTS_FILE)
    catalog = [{"barcode": bc, "name": data["name"]} for bc, data in products.items()]
    return jsonify(catalog)

@app.route('/api/clients', methods=['POST'])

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
