# app.py
import os
from flask import Flask, render_template, request, redirect, url_for, jsonify
from werkzeug.utils import secure_filename

from parser_core import process_file
from db import (save_results, get_all_results, get_all_clients,
                create_order, update_applications_order_id, get_connection)
from identifier import load_json, learn_match, PRODUCTS_FILE
from db import create_client, get_all_clients

app = Flask(__name__)

UPLOAD_FOLDER = 'uploads'
ALLOWED_EXTENSIONS = {'xlsx', 'xls', 'csv'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

@app.route('/')
def index():
    results = get_all_results(limit=50)
    clients = get_all_clients() # Получаем список клиентов для формы
    return render_template('index.html', results=results, clients=clients)

@app.route('/upload', methods=['POST'])
def upload_file():
    if 'file' not in request.files:
        return redirect(request.url)

    file = request.files['file']
    if file.filename == '':
        return redirect(request.url)

    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(filepath)

        # 1. Получаем данные формы
        client_id = request.form.get('client_id')
        ship_date = request.form.get('ship_date')
        address = request.form.get('address')
        note = request.form.get('note')

        # 2. Создаем заказ в БД
        order_id = create_order(client_id, filename, ship_date, address, note)

        # 3. Парсим файл
        results = process_file(filepath)

        if results and 'error' not in results[0]:
            save_results(results, filename)
            # 4. Привязываем товары к заказу
            update_applications_order_id(order_id, filename)
        else:
            print(f"Ошибка парсинга: {results}")

        os.remove(filepath)
        return redirect(url_for('index'))

    return redirect(url_for('index'))

@app.route('/review')
def review_page():
    from db import get_review_results
    review_items = get_review_results()
    products = load_json(PRODUCTS_FILE)
    product_list = [{"barcode": bc, "name": data["name"]} for bc, data in products.items()]
    return render_template('review.html', review_items=review_items, product_list=product_list)

@app.route('/api/learn_match', methods=['POST'])
def api_learn_match():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"success": False, "error": "Неверный формат данных"}), 400

        raw_name = data.get('raw_name')
        barcode = data.get('barcode')

        if not raw_name or not barcode:
            return jsonify({"success": False, "error": "Не указаны raw_name или barcode"}), 400

        products = load_json(PRODUCTS_FILE)
        canonical_name = learn_match(raw_name, barcode, products)

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE applications
            SET status = 'SUCCESS', barcode = ?, final_name = ?, match_method = 'name_exact'
            WHERE raw_name = ? AND status = 'NEEDS_REVIEW'
        ''', (barcode, canonical_name, raw_name))
        conn.commit()
        conn.close()

        return jsonify({"success": True, "final_name": canonical_name})
    except Exception as e:
        print(f"Ошибка в api_learn_match: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route('/clients', methods=['GET', 'POST'])
def manage_clients():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        address = request.form.get('address', '').strip()

        # Получаем номера столбцов (1-based индекс)
        col_barcode_idx = request.form.get('col_barcode_idx', '').strip()
        col_name_idx = request.form.get('col_name_idx', '').strip()
        col_qty_idx = request.form.get('col_qty_idx', '').strip()

        # Преобразуем в числа или None
        col_barcode_idx = int(col_barcode_idx) if col_barcode_idx else None
        col_name_idx = int(col_name_idx) if col_name_idx else None
        col_qty_idx = int(col_qty_idx) if col_qty_idx else None

        if name:
            success = create_client(name, address, col_barcode_idx, col_name_idx, col_qty_idx)
            if success:
                return redirect(url_for('manage_clients', success=1))
            else:
                return redirect(url_for('manage_clients', error=1))

    clients = get_all_clients()
    return render_template('clients.html', clients=clients,
                           success=request.args.get('success'),
                           error=request.args.get('error'))

if __name__ == '__main__':
    app.run(debug=True, host='127.0.0.1', port=5000)
