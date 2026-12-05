import sqlite3
import os
import shutil
import tempfile
import threading
from werkzeug.security import generate_password_hash, check_password_hash

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DB = os.path.join(_BASE_DIR, 'rumorbuster.db')
_LEGACY_DB = os.path.join(_BASE_DIR, 'truthscan.db')
_TMP_DIR = '/tmp' if os.name != 'nt' else tempfile.gettempdir()
_TMP_DB = os.path.join(_TMP_DIR, 'rumorbuster.db')

_db_lock = threading.Lock()
_initialized_paths = set()


def _is_serverless_env() -> bool:
    return bool(
        os.environ.get('VERCEL')
        or os.environ.get('VERCEL_ENV')
        or os.environ.get('VERCEL_URL')
        or os.environ.get('AWS_LAMBDA_FUNCTION_NAME')
    )


def _is_path_writable(target_db: str) -> bool:
    parent = os.path.dirname(target_db) or '.'
    if not os.access(parent, os.W_OK):
        return False
    if os.path.exists(target_db) and not os.access(target_db, os.W_OK):
        return False
    probe = os.path.join(parent, f'.rb_write_probe_{os.getpid()}')
    try:
        with open(probe, 'wb') as f:
            f.write(b'1')
        os.remove(probe)
        return True
    except OSError:
        return False


def _prepare_tmp_db() -> str:
    os.makedirs(_TMP_DIR, exist_ok=True)
    if not os.path.exists(_TMP_DB):
        for seed in (_REPO_DB, _LEGACY_DB):
            if os.path.exists(seed):
                try:
                    shutil.copy2(seed, _TMP_DB)
                    os.chmod(_TMP_DB, 0o666)
                    break
                except Exception:
                    pass
    return _TMP_DB


def _resolve_db_file() -> str:
    if _is_serverless_env():
        return _prepare_tmp_db()
    if not os.path.exists(_REPO_DB) and os.path.exists(_LEGACY_DB):
        try:
            shutil.copy2(_LEGACY_DB, _REPO_DB)
        except Exception:
            pass
    if _is_path_writable(_REPO_DB):
        return _REPO_DB
    return _prepare_tmp_db()


DB_FILE = _resolve_db_file()


def _switch_to_tmp_db():
    global DB_FILE
    DB_FILE = _prepare_tmp_db()
    _initialized_paths.discard(DB_FILE)
    init_db()
    return DB_FILE


def _apply_schema(conn):
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS forensic_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_id TEXT UNIQUE NOT NULL,
            analysis_type TEXT NOT NULL,
            input_name TEXT NOT NULL,
            file_type TEXT,
            file_size INTEGER,
            sha256_hash TEXT,
            perceptual_hash TEXT,
            result TEXT,
            confidence REAL,
            metadata_json TEXT,
            fact_check_info TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS origin_traces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trace_id TEXT UNIQUE NOT NULL,
            query_text TEXT NOT NULL,
            query_type TEXT NOT NULL,
            query_hash TEXT NOT NULL,
            earliest_date TEXT,
            ground_zero_source TEXT,
            ground_zero_url TEXT,
            domain_age_days INTEGER,
            submitter_ip TEXT,
            submitter_geo TEXT,
            summary_json TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()

    # Seed default admin user if not exists
    admin_user = c.execute('SELECT id FROM users WHERE username = ?', ('admin',)).fetchone()
    if not admin_user:
        hashed_pw = generate_password_hash('admin123')
        c.execute(
            'INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)',
            ('admin', 'admin@rumorbuster.local', hashed_pw),
        )
        conn.commit()


def get_db_connection():
    global DB_FILE
    target = DB_FILE
    try:
        conn = sqlite3.connect(target, timeout=10.0)
    except sqlite3.OperationalError:
        target = _prepare_tmp_db()
        DB_FILE = target
        conn = sqlite3.connect(target, timeout=10.0)
    conn.row_factory = sqlite3.Row

    if target not in _initialized_paths:
        with _db_lock:
            if target not in _initialized_paths:
                try:
                    _apply_schema(conn)
                    _initialized_paths.add(target)
                except sqlite3.OperationalError:
                    conn.close()
                    target = _prepare_tmp_db()
                    DB_FILE = target
                    conn = sqlite3.connect(target, timeout=10.0)
                    conn.row_factory = sqlite3.Row
                    _apply_schema(conn)
                    _initialized_paths.add(target)
    return conn


def init_db():
    global DB_FILE
    try:
        conn = sqlite3.connect(DB_FILE, timeout=10.0)
        conn.row_factory = sqlite3.Row
        _apply_schema(conn)
        _initialized_paths.add(DB_FILE)
        conn.close()
    except sqlite3.OperationalError:
        DB_FILE = _prepare_tmp_db()
        conn = sqlite3.connect(DB_FILE, timeout=10.0)
        conn.row_factory = sqlite3.Row
        _apply_schema(conn)
        _initialized_paths.add(DB_FILE)
        conn.close()


def _execute_write(query, params):
    """Executes parameterized SQL write with automatic /tmp/ failover if read-only."""
    conn = get_db_connection()
    try:
        conn.execute(query, params)
        conn.commit()
        conn.close()
    except sqlite3.OperationalError as e:
        try:
            conn.close()
        except Exception:
            pass
        if any(msg in str(e).lower() for msg in ('readonly', 'read-only', 'no such table', 'unable to open')):
            _switch_to_tmp_db()
            conn2 = get_db_connection()
            conn2.execute(query, params)
            conn2.commit()
            conn2.close()
        else:
            raise


def create_user(username, email, password):
    hashed_pw = generate_password_hash(password)
    params = (username.strip(), email.strip().lower(), hashed_pw)
    try:
        _execute_write(
            'INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)',
            params,
        )
        return True, "User registered successfully."
    except sqlite3.IntegrityError as e:
        err_str = str(e).lower()
        if 'username' in err_str:
            return False, "Username already exists."
        if 'email' in err_str:
            return False, "Email already registered."
        return False, "Registration failed due to a constraint conflict."


def get_user_by_username(username):
    conn = get_db_connection()
    user = conn.execute('SELECT * FROM users WHERE username = ?', (username.strip(),)).fetchone()
    conn.close()
    return dict(user) if user else None


def get_user_by_email(email):
    conn = get_db_connection()
    user = conn.execute('SELECT * FROM users WHERE email = ?', (email.strip().lower(),)).fetchone()
    conn.close()
    return dict(user) if user else None


def verify_user_password(username, password):
    user = get_user_by_username(username)
    if not user:
        return False, None
    if check_password_hash(user['password_hash'], password):
        return True, user
    return False, None


def save_record(data):
    _execute_write(
        '''
        INSERT INTO forensic_records (
            record_id, analysis_type, input_name, file_type, file_size,
            sha256_hash, perceptual_hash, result, confidence, metadata_json, fact_check_info
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            data.get('record_id'), data.get('analysis_type'), data.get('input_name'),
            data.get('file_type'), data.get('file_size'), data.get('sha256_hash'),
            data.get('perceptual_hash'), data.get('result'), data.get('confidence'),
            data.get('metadata_json'), data.get('fact_check_info'),
        ),
    )


def get_all_records():
    conn = get_db_connection()
    records = conn.execute('SELECT * FROM forensic_records ORDER BY timestamp DESC').fetchall()
    conn.close()
    return [dict(r) for r in records]


def get_record_by_id(record_id):
    conn = get_db_connection()
    record = conn.execute('SELECT * FROM forensic_records WHERE record_id = ?', (record_id,)).fetchone()
    conn.close()
    return dict(record) if record else None


def save_origin_trace(data):
    _execute_write(
        '''
        INSERT INTO origin_traces (
            trace_id, query_text, query_type, query_hash, earliest_date,
            ground_zero_source, ground_zero_url, domain_age_days,
            submitter_ip, submitter_geo, summary_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            data.get('trace_id'), data.get('query_text'), data.get('query_type'),
            data.get('query_hash'), data.get('earliest_date'), data.get('ground_zero_source'),
            data.get('ground_zero_url'), data.get('domain_age_days'), data.get('submitter_ip'),
            data.get('submitter_geo'), data.get('summary_json'),
        ),
    )


def get_origin_trace_recurrence(query_hash):
    """Checks if a claim/URL hash was previously analyzed, returns count and first timestamp."""
    conn = get_db_connection()
    rows = conn.execute(
        'SELECT trace_id, submitter_geo, timestamp FROM origin_traces WHERE query_hash = ? ORDER BY timestamp ASC',
        (query_hash,),
    ).fetchall()
    conn.close()
    if not rows:
        return {"count": 0, "first_seen": None, "first_geo": None}
    return {
        "count": len(rows),
        "first_seen": rows[0]['timestamp'],
        "first_geo": rows[0]['submitter_geo'],
    }


def get_all_origin_traces(limit=25):
    conn = get_db_connection()
    traces = conn.execute(
        'SELECT * FROM origin_traces ORDER BY timestamp DESC LIMIT ?',
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(t) for t in traces]
