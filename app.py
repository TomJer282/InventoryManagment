import os
from flask import Flask, request, jsonify, g
from datetime import datetime, timedelta
import psycopg2
from psycopg2.extras import RealDictCursor

# --- FLASK APP SETUP ---
# The static_folder ('templates') needs to be correct for Flask to find your HTML file
app = Flask(__name__, static_folder='templates')
app.json.sort_keys = False

# This environment variable will be set on the hosting platform (e.g., Render)
DATABASE_URL = os.environ.get('DATABASE_URL')


# --- Database Connection Functions ---

def get_db():
    """Opens a new PostgreSQL database connection, creating it if necessary."""
    db = getattr(g, '_database', None)
    if db is None:
        if not DATABASE_URL:
            # Crucial check: if we are missing the URL, we cannot run
            raise Exception("DATABASE_URL environment variable is not set. Cannot connect to database.")

            # Connect to the PostgreSQL database using the URL
        db = g._database = psycopg2.connect(DATABASE_URL)
        # Allows fetching results as dictionaries/JSON objects
        db.cursor_factory = RealDictCursor
    return db


@app.teardown_appcontext
def close_connection(exception):
    """Closes the database connection at the end of the request."""
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()


def init_db(app_context=True):
    """Initializes the PostgreSQL database schema (Run this ONCE after deployment)."""

    def run_init():
        db = get_db()
        cursor = db.cursor()

        # NOTE: DROPPING tables is useful for initial setup but REMOVES ALL DATA!
        # Once your app is live and running, you should COMMENT OUT the DROP TABLE lines.
        cursor.execute('DROP TABLE IF EXISTS usage_log CASCADE;')
        cursor.execute('DROP TABLE IF EXISTS inventory CASCADE;')

        # 1. Inventory Table (using SERIAL for auto-increment in Postgres)
        cursor.execute('''
            CREATE TABLE inventory (
                id SERIAL PRIMARY KEY, 
                generic_name TEXT NOT NULL,
                brand TEXT,
                pedia_adult TEXT,
                strength_content TEXT,
                expiry_date DATE NOT NULL,
                purchase_date DATE,
                total_available_meds INTEGER NOT NULL,
                cabinet TEXT,
                box TEXT,
                packs INTEGER,
                total_packs INTEGER
            );
        ''')
        # 2. Usage Log Table
        cursor.execute('''
            CREATE TABLE usage_log (
                id SERIAL PRIMARY KEY,
                item_id INTEGER NOT NULL,
                quantity_used INTEGER NOT NULL,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (item_id) REFERENCES inventory(id) ON DELETE CASCADE
            );
        ''')
        db.commit()

    # Run the function either in the app context or directly (for the Render shell init)
    if app_context:
        with app.app_context():
            run_init()
    else:
        run_init()


# --- Routes and API Logic (Updated for PostgreSQL's %s syntax) ---

@app.route('/')
def index():
    # Assumes index.html is in a folder called 'templates'
    return app.send_static_file('index.html')


@app.route('/api/inventory', methods=['GET'])
def get_inventory():
    db = get_db()
    cursor = db.cursor()
    cursor.execute('SELECT * FROM inventory ORDER BY generic_name')
    items = cursor.fetchall()
    return jsonify(items)


@app.route('/api/inventory', methods=['POST'])
def add_item():
    data = request.json
    required_fields = ['generic_name', 'expiry_date', 'total_available_meds']
    if not all(field in data for field in required_fields):
        return jsonify({'error': 'Missing required fields'}), 400

    db = get_db()
    try:
        cursor = db.cursor()
        # NOTE: PostgreSQL uses %s for parameter substitution
        cursor.execute('''
            INSERT INTO inventory (
                generic_name, brand, pedia_adult, strength_content, expiry_date, 
                purchase_date, total_available_meds, cabinet, box, packs, total_packs
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id;
        ''', (
            data.get('generic_name'), data.get('brand'), data.get('pedia_adult'),
            data.get('strength_content'), data.get('expiry_date'), data.get('purchase_date'),
            int(data.get('total_available_meds')), data.get('cabinet'), data.get('box'),
            int(data.get('packs') or 0), int(data.get('total_packs') or 0)
        ))
        new_item = cursor.fetchone()
        new_id = new_item['id'] if new_item else None
        db.commit()
        return jsonify({'message': 'Item added successfully', 'id': new_id}), 201
    except Exception as e:
        db.rollback()
        return jsonify({'error': str(e)}), 500


@app.route('/api/inventory/<int:item_id>', methods=['PUT'])
def update_item(item_id):
    data = request.json
    db = get_db()
    cursor = db.cursor()

    # Ensure item exists
    cursor.execute('SELECT id FROM inventory WHERE id = %s', (item_id,))
    if cursor.fetchone() is None:
        return jsonify({'error': 'Item not found'}), 404

    try:
        cursor.execute('''
            UPDATE inventory SET 
                generic_name = %s, brand = %s, pedia_adult = %s, strength_content = %s, 
                expiry_date = %s, purchase_date = %s, total_available_meds = %s, 
                cabinet = %s, box = %s, packs = %s, total_packs = %s
            WHERE id = %s
        ''', (
            data.get('generic_name'), data.get('brand'), data.get('pedia_adult'),
            data.get('strength_content'), data.get('expiry_date'), data.get('purchase_date'),
            int(data.get('total_available_meds')), data.get('cabinet'), data.get('box'),
            int(data.get('packs') or 0), int(data.get('total_packs') or 0),
            item_id
        ))
        db.commit()
        return jsonify({'message': f'Item {item_id} updated successfully'}), 200
    except Exception as e:
        db.rollback()
        return jsonify({'error': str(e)}), 500


@app.route('/api/inventory/<int:item_id>', methods=['DELETE'])
def delete_item(item_id):
    db = get_db()
    cursor = db.cursor()
    try:
        # The ON DELETE CASCADE on the foreign key handles usage_log deletion
        cursor.execute('DELETE FROM inventory WHERE id = %s', (item_id,))
        db.commit()
        return jsonify({'message': f'Item {item_id} and logs removed'}), 200
    except Exception as e:
        db.rollback()
        return jsonify({'error': str(e)}), 500


@app.route('/api/usage', methods=['POST'])
def log_usage():
    data = request.json
    item_id = data.get('item_id')
    quantity_used = data.get('quantity_used')

    if not item_id or not quantity_used:
        return jsonify({'error': 'Missing item_id or quantity_used'}), 400

    db = get_db()
    cursor = db.cursor()

    # 1. Fetch current stock
    cursor.execute('SELECT total_available_meds FROM inventory WHERE id = %s', (item_id,))
    item = cursor.fetchone()
    if item is None:
        return jsonify({'error': f'Item ID {item_id} not found.'}), 404

    current_stock = item['total_available_meds']
    new_stock = current_stock - quantity_used

    if new_stock < 0:
        return jsonify({'error': f'Cannot remove {quantity_used} units. Only {current_stock} available.'}), 400

    try:
        # 2. Update inventory stock
        cursor.execute('UPDATE inventory SET total_available_meds = %s WHERE id = %s', (new_stock, item_id))

        # 3. Log the usage
        cursor.execute(
            'INSERT INTO usage_log (item_id, quantity_used) VALUES (%s, %s)',
            (item_id, quantity_used)
        )
        db.commit()
        return jsonify({'message': f'Usage logged. New stock for ID {item_id}: {new_stock} units.'}), 201
    except Exception as e:
        db.rollback()
        return jsonify({'error': str(e)}), 500


@app.route('/api/trends', methods=['GET'])
def get_trends():
    timeframe = request.args.get('timeframe', 'today')
    db = get_db()

    if timeframe == 'week':
        # Postgres supports interval syntax
        time_filter = "INTERVAL '7 days'"
    elif timeframe == 'month':
        time_filter = "INTERVAL '30 days'"
    else:  # Default to 'today'
        time_filter = "INTERVAL '1 day'"

    try:
        cursor = db.cursor()
        # Use f-string to safely inject the timeframe filter (not user input)
        cursor.execute(f'''
            SELECT
                i.id,
                i.generic_name,
                i.total_available_meds,
                SUM(ul.quantity_used) AS total_removed
            FROM usage_log ul
            JOIN inventory i ON ul.item_id = i.id
            WHERE ul.timestamp >= NOW() - {time_filter}::interval
            GROUP BY i.id, i.generic_name, i.total_available_meds
            ORDER BY total_removed DESC
            LIMIT 10
        ''')

        trends = cursor.fetchall()
        return jsonify(trends)

    except Exception as e:
        return jsonify({'error': str(e)}), 500

# We do not include app.run() because the hosting service (Render) runs the app