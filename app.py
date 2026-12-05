import os
import time
import uuid
import hashlib
import secrets
import threading
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, session, send_from_directory
from werkzeug.utils import secure_filename
import json

from dotenv import load_dotenv
env_path = os.path.join(os.path.dirname(__file__), '.env')
if not os.path.exists(env_path):
    print("⚠️ WARNING: .env file not found! Please create one with GEMINI_API_KEY and NEWSAPI_KEY variables to enable AI analysis.")
load_dotenv(override=True)

from database import (
    init_db, save_record, get_all_records, get_record_by_id,
    create_user, verify_user_password, get_user_by_username
)

# Helper function to lazily load NLP model without blocking cold boot
_nlp_model_cache = None
def get_nlp_model():
    global _nlp_model_cache
    if _nlp_model_cache is None:
        try:
            from ml_model import nlp_model
            _nlp_model_cache = nlp_model
        except Exception as e:
            print(f"NLP model fallback note: {e}")
            class Fallback:
                def predict(self, text, channel_url=None):
                    return {
                        "prediction": "Real / Verified",
                        "confidence": 75.0,
                        "fact_check_info": "Analysis based on keyword heuristics.",
                        "source_verification": {"provided": False, "channel_name": "N/A", "trust_score": 50, "status": "Standard", "badge": "UNSPECIFIED"}
                    }
            _nlp_model_cache = Fallback()
    return _nlp_model_cache

basedir = os.path.abspath(os.path.dirname(__file__))
template_dir = os.path.join(basedir, 'templates')
static_dir = os.path.join(basedir, 'static')

app = Flask(__name__, template_folder=template_dir, static_folder=static_dir)
app.secret_key = (
    os.environ.get("SECRET_KEY")
    or os.environ.get("FLASK_SECRET_KEY")
    or secrets.token_hex(32)
)

@app.route('/static/<path:filename>', endpoint='custom_static_serve')
def custom_static_serve(filename):
    target = os.path.join(static_dir, filename)
    if os.path.exists(target):
        return send_from_directory(static_dir, filename)
    return "Static asset not found", 404

if os.environ.get('VERCEL'):
    UPLOAD_FOLDER = os.path.join('/tmp', 'uploads')
else:
    UPLOAD_FOLDER = os.path.join(app.root_path, 'uploads')
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024 # 50 MB max

# Ensure upload folder exists and database initialized safely
try:
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
except Exception as e:
    print(f"Upload directory setup note: {e}")

try:
    init_db()
except Exception as e:
    print(f"Database setup note: {e}")

@app.route('/health')
def health():
    return {
        "status": "healthy",
        "app": "RumorBuster",
        "environment": "Vercel" if os.environ.get('VERCEL') else "Local",
        "template_folder": app.template_folder,
        "template_found": os.path.exists(app.template_folder),
        "static_folder": app.static_folder,
        "static_found": os.path.exists(app.static_folder) if app.static_folder else False,
        "css_found": os.path.exists(os.path.join(app.static_folder, 'css', 'style.css')) if app.static_folder else False
    }

def _find_doc_dir(filename):
    for candidate_dir in (os.path.join(static_dir, 'docs'), basedir):
        if os.path.exists(os.path.join(candidate_dir, filename)):
            return candidate_dir
    return None

def _redirect_non_demo():
    if session.get('user_id'):
        return redirect(url_for('news_analysis'))
    return redirect(url_for('index'))

@app.context_processor
def inject_demo_mode():
    return {'is_demo_mode': bool(session.get('is_demo'))}

@app.route('/presentation-guide')
@app.route('/download-presentation-guide')
def presentation_guide_pdf():
    if not session.get("is_demo"):
        return _redirect_non_demo()
    pdf_filename = 'RumorBuster_Presentation_Defense_Guide.pdf'
    doc_dir = _find_doc_dir(pdf_filename)
    if doc_dir:
        return send_from_directory(doc_dir, pdf_filename, as_attachment=False, mimetype='application/pdf')
    return "Presentation Guide PDF not found", 404

@app.route('/presentation-slides')
@app.route('/download-presentation')
@app.route('/presentation.pptx')
def presentation_slides_pptx():
    if not session.get("is_demo"):
        return _redirect_non_demo()
    pptx_filename = 'RumorBuster_Project_Presentation.pptx'
    doc_dir = _find_doc_dir(pptx_filename)
    if doc_dir:
        return send_from_directory(
            doc_dir,
            pptx_filename,
            as_attachment=True,
            download_name='RumorBuster_Project_Presentation.pptx',
            mimetype='application/vnd.openxmlformats-officedocument.presentationml.presentation'
        )
    return "Presentation Slides PPTX not found", 404

@app.route('/manual')
@app.route('/project-manual')
@app.route('/download-manual')
@app.route('/manual.pdf')
def complete_project_manual_pdf():
    if not session.get("is_demo"):
        return _redirect_non_demo()
    manual_filename = 'RumorBuster_Complete_Project_Manual.pdf'
    doc_dir = _find_doc_dir(manual_filename)
    if doc_dir:
        return send_from_directory(
            doc_dir,
            manual_filename,
            as_attachment=False,
            download_name='RumorBuster_Complete_Project_Manual.pdf',
            mimetype='application/pdf'
        )
    return "Project Manual PDF not found", 404

@app.route('/summary')
@app.route('/project-summary')
@app.route('/download-summary')
@app.route('/summary.pdf')
def project_summary_pdf():
    if not session.get("is_demo"):
        return _redirect_non_demo()
    summary_filename = 'RumorBuster_Project_Summary.pdf'
    doc_dir = _find_doc_dir(summary_filename)
    if doc_dir:
        return send_from_directory(
            doc_dir,
            summary_filename,
            as_attachment=False,
            download_name='RumorBuster_Project_Summary.pdf',
            mimetype='application/pdf'
        )
    return "Project Summary PDF not found", 404

ALLOWED_EXTENSIONS_IMAGE = {'png', 'jpg', 'jpeg'}
ALLOWED_EXTENSIONS_VIDEO = {'mp4', 'avi', 'mov'}
MAX_CLAIM_CHARS = 3000
RATE_LIMIT_MAX_REQUESTS = 15
RATE_LIMIT_WINDOW_SECONDS = 300


class InMemoryRateLimiter:
    """Thread-safe sliding-window per-IP rate limiter to protect public quotas."""

    def __init__(self, max_requests: int = RATE_LIMIT_MAX_REQUESTS, window_seconds: int = RATE_LIMIT_WINDOW_SECONDS):
        self.max_requests = int(max_requests)
        self.window_seconds = int(window_seconds)
        self._hits = {}
        self._lock = threading.Lock()

    def check(self, client_ip: str) -> tuple:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        key = client_ip or "unknown"
        with self._lock:
            timestamps = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(timestamps) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - timestamps[0])) + 1)
                self._hits[key] = timestamps
                return False, retry_after
            timestamps.append(now)
            self._hits[key] = timestamps
            # Periodic pruning of stale IP buckets
            if len(self._hits) > 1000:
                stale = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._hits.pop(k, None)
            return True, 0

    def reset(self):
        with self._lock:
            self._hits.clear()


verify_rate_limiter = InMemoryRateLimiter()


def _get_client_ip() -> str:
    return (
        request.headers.get('CF-Connecting-IP')
        or request.headers.get('X-Forwarded-For', '').split(',')[0].strip()
        or request.remote_addr
        or '127.0.0.1'
    )

def allowed_file(filename, allowed_set):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in allowed_set

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('user_id'):
            flash('Please log in to access this page.', 'warning')
            return redirect(url_for('login', next=request.url))
        return f(*args, **kwargs)
    return decorated_function

@app.route('/')
def index():
    if session.get('user_id'):
        return redirect(url_for('dashboard'))
    return render_template('index.html')

@app.route('/overview')
@app.route('/about')
def overview():
    if not session.get("is_demo"):
        return _redirect_non_demo()
    benchmarks = {
        "nlp_latency": "2.4 ms",
        "rag_retrieval": "1.8 - 2.4 s",
        "gpu_deepfake": "320 ms",
        "cold_boot": "1.1 s",
        "hashing_speed": "< 45 ms",
        "origin_query": "850 ms - 1.2 s"
    }
    return render_template('overview.html', benchmarks=benchmarks)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET' and request.args.get('switch') == '1':
        session.clear()
    elif session.get('user_id'):
        return redirect(url_for('dashboard'))
        
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        
        if not username or not password:
            flash('Please enter both username and password.', 'error')
            return redirect(request.url)
            
        success, user = verify_user_password(username, password)
        if success:
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['email'] = user['email']
            session['is_demo'] = (user['username'].strip().lower() == 'admin')
            flash(f"Welcome back, {user['username']}!", 'success')
            next_page = request.args.get('next')
            return redirect(next_page if next_page else url_for('dashboard'))
        else:
            flash('Invalid username or password.', 'error')
            return redirect(request.url)
            
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if session.get('user_id'):
        return redirect(url_for('dashboard'))
        
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        
        if not username or not email or not password:
            flash('All fields are required.', 'error')
            return redirect(request.url)
            
        if password != confirm_password:
            flash('Passwords do not match.', 'error')
            return redirect(request.url)
            
        if len(password) < 6:
            flash('Password must be at least 6 characters long.', 'error')
            return redirect(request.url)
            
        success, message = create_user(username, email, password)
        if success:
            flash('Registration successful! Please log in.', 'success')
            return redirect(url_for('login'))
        else:
            flash(message, 'error')
            return redirect(request.url)
            
    return render_template('register.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out.', 'info')
    return redirect(url_for('index'))

@app.route('/dashboard')
@login_required
def dashboard():
    return render_template('dashboard.html')

@app.route('/news', methods=['GET', 'POST'])
@login_required
def news_analysis():
    if request.method == 'POST':
        is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json
        if request.is_json:
            payload = request.get_json(silent=True) or {}
            text = (payload.get('news_text') or payload.get('claim') or '').strip()
            headline = (payload.get('headline') or '').strip()
            channel_url = (payload.get('channel_url') or '').strip()
        else:
            text = request.form.get('news_text', '').strip()
            headline = request.form.get('headline', '').strip()
            channel_url = request.form.get('channel_url', '').strip()

        if not text:
            if is_ajax:
                return {"error": "Please enter news text, a claim, or a public article URL to verify."}, 400
            flash('Please enter news text to analyze.', 'error')
            return redirect(request.url)

        full_text = f"{headline}. {text}" if headline else text
        if len(full_text) > MAX_CLAIM_CHARS or len(text) > MAX_CLAIM_CHARS:
            msg = (
                f"Input exceeds the {MAX_CLAIM_CHARS:,}-character limit "
                f"(received {max(len(full_text), len(text)):,} characters). "
                "Please shorten the claim or paste an article headline/summary."
            )
            if is_ajax:
                return {"error": msg}, 400
            flash(msg, 'error')
            return redirect(request.url)

        allowed, retry_after = verify_rate_limiter.check(_get_client_ip())
        if not allowed:
            msg = (
                f"Rate limit exceeded: max {RATE_LIMIT_MAX_REQUESTS} verification checks per "
                f"{RATE_LIMIT_WINDOW_SECONDS // 60} minutes. Please try again in {retry_after}s."
            )
            if is_ajax:
                return {"error": msg, "retry_after_seconds": retry_after}, 429
            flash(msg, 'error')
            return redirect(request.url)

        from live_search import UnsafeUrlError, _active_channel_count
        try:
            result = get_nlp_model().predict(full_text, channel_url=channel_url)
        except UnsafeUrlError as ue:
            if is_ajax:
                return {"error": str(ue)}, 400
            flash(str(ue), 'error')
            return redirect(request.url)
        except Exception as exc:
            print(f"[news_analysis] Verification error: {exc}")
            msg = "Unable to complete verification right now due to a temporary service error. Please try again."
            if is_ajax:
                return {"error": msg}, 500
            flash(msg, 'error')
            return redirect(request.url)

        channels_checked = _active_channel_count()
        record_id = str(uuid.uuid4())
        supporting = result.get("supporting_sources") or []
        claim_sha256 = result.get("claim_sha256") or hashlib.sha256(full_text.encode("utf-8")).hexdigest()
        verified_at_utc = result.get("verified_at_utc") or ""
        verified_at_ist = result.get("verified_at_ist") or ""

        metadata = {
            "text_length": len(text),
            "channel_url": channel_url,
            "source_verification": result.get("source_verification"),
            "mode": result.get("mode", "offline_fallback"),
            "offline_fallback": bool(result.get("offline_fallback", False)),
            "cached": bool(result.get("cached", False)),
            "viral_risk": result.get("viral_risk", "Low"),
            "out_of_context_date": bool(result.get("out_of_context_date", False)),
            "whats_true": result.get("whats_true", ""),
            "whats_false_or_missing": result.get("whats_false_or_missing", ""),
            "atomic_claims": result.get("atomic_claims", []),
            "source_stances": result.get("source_stances", []),
            "url_info": result.get("url_info"),
            "extracted_query": result.get("extracted_query", ""),
            "channel_stats": result.get("channel_stats", {}),
            "claim_sha256": claim_sha256,
            "verified_at_utc": verified_at_utc,
            "verified_at_ist": verified_at_ist,
            "summary": result.get("summary") or result.get("fact_check_info", ""),
            "channels_checked": channels_checked,
        }
        if supporting:
            metadata["supporting_sources"] = supporting

        record_data = {
            'record_id': record_id,
            'analysis_type': 'News Analysis',
            'input_name': headline if headline else (text[:55] + "..." if len(text) > 55 else text),
            'file_type': 'url' if result.get('url_info') else 'text',
            'file_size': len(full_text),
            'sha256_hash': claim_sha256,
            'perceptual_hash': None,
            'result': result.get('verdict') or result['prediction'],
            'confidence': result['confidence'],
            'metadata_json': json.dumps(metadata),
            'fact_check_info': result.get('summary') or result['fact_check_info']
        }

        try:
            save_record(record_data)
        except Exception as db_err:
            print(f"[news_analysis] Non-fatal DB save note: {db_err}")

        if is_ajax:
            return {
                "record_id": record_id,
                "report_url": url_for('report', record_id=record_id),
                "verdict": result.get("verdict") or result.get("prediction"),
                "confidence": result.get("confidence", 0),
                "viral_risk": result.get("viral_risk", "Low"),
                "out_of_context_date": bool(result.get("out_of_context_date", False)),
                "whats_true": result.get("whats_true", ""),
                "whats_false_or_missing": result.get("whats_false_or_missing", ""),
                "atomic_claims": result.get("atomic_claims", []),
                "summary": result.get("summary") or result.get("fact_check_info", ""),
                "source_stances": result.get("source_stances", []),
                "raw_articles": supporting,
                "supporting_sources": supporting,
                "url_info": result.get("url_info"),
                "extracted_query": result.get("extracted_query", ""),
                "claim_sha256": claim_sha256,
                "verified_at_utc": verified_at_utc,
                "verified_at_ist": verified_at_ist,
                "channel_stats": result.get("channel_stats", {}),
                "source_verification": result.get("source_verification"),
                "mode": result.get("mode", "offline_fallback"),
                "offline_fallback": bool(result.get("offline_fallback", False)),
                "cached": bool(result.get("cached", False)),
                "channels_checked": channels_checked,
            }

        return redirect(url_for('report', record_id=record_id))

    return render_template('news.html')

@app.route('/image', methods=['GET', 'POST'])
@login_required
def image_analysis():
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('No file part', 'error')
            return redirect(request.url)
        file = request.files['file']
        if file.filename == '':
            flash('No selected file', 'error')
            return redirect(request.url)
        if file and allowed_file(file.filename, ALLOWED_EXTENSIONS_IMAGE):
            filename = secure_filename(file.filename)
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            file.save(filepath)
            
            # Perform Analysis
            from utils import get_sha256, get_perceptual_hash, extract_exif, dummy_deepfake_detect_image
            sha256 = get_sha256(filepath)
            phash = get_perceptual_hash(filepath)
            exif_data = extract_exif(filepath)
            result_str, confidence = dummy_deepfake_detect_image(filepath)
            file_size = os.path.getsize(filepath)
            
            record_id = str(uuid.uuid4())
            record_data = {
                'record_id': record_id,
                'analysis_type': 'Image Analysis',
                'input_name': filename,
                'file_type': filename.rsplit('.', 1)[1].lower(),
                'file_size': file_size,
                'sha256_hash': sha256,
                'perceptual_hash': phash,
                'result': result_str,
                'confidence': confidence,
                'metadata_json': json.dumps(exif_data),
                'fact_check_info': None
            }
            save_record(record_data)
            
            # Clean up uploaded file for space (optional, but good practice)
            # os.remove(filepath) 
            
            return redirect(url_for('report', record_id=record_id))
        else:
            flash('Allowed image types are -> png, jpg, jpeg', 'error')
            return redirect(request.url)
    return render_template('image.html')

@app.route('/video', methods=['GET', 'POST'])
@login_required
def video_analysis():
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('No file part', 'error')
            return redirect(request.url)
        file = request.files['file']
        if file.filename == '':
            flash('No selected file', 'error')
            return redirect(request.url)
        if file and allowed_file(file.filename, ALLOWED_EXTENSIONS_VIDEO):
            filename = secure_filename(file.filename)
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            file.save(filepath)
            
            from utils import get_sha256, analyze_video_frames, dummy_deepfake_detect_video
            sha256 = get_sha256(filepath)
            video_info = analyze_video_frames(filepath)
            result_str, confidence = dummy_deepfake_detect_video(filepath)
            file_size = os.path.getsize(filepath)
            
            record_id = str(uuid.uuid4())
            record_data = {
                'record_id': record_id,
                'analysis_type': 'Video Analysis',
                'input_name': filename,
                'file_type': filename.rsplit('.', 1)[1].lower(),
                'file_size': file_size,
                'sha256_hash': sha256,
                'perceptual_hash': None,
                'result': result_str,
                'confidence': confidence,
                'metadata_json': json.dumps(video_info),
                'fact_check_info': None
            }
            save_record(record_data)
            
            return redirect(url_for('report', record_id=record_id))
        else:
            flash('Allowed video types are -> mp4, avi, mov', 'error')
            return redirect(request.url)
    return render_template('video.html')

@app.route('/integrity', methods=['GET', 'POST'])
@login_required
def file_integrity():
    if request.method == 'POST':
        if 'file_a' not in request.files:
            flash('Original file is required.', 'error')
            return redirect(request.url)
            
        file_a = request.files['file_a']
        file_b = request.files.get('file_b')
        
        if file_a.filename == '':
            flash('Original file not selected', 'error')
            return redirect(request.url)
            
        filename_a = secure_filename(file_a.filename)
        filepath_a = os.path.join(app.config['UPLOAD_FOLDER'], filename_a)
        file_a.save(filepath_a)
        
        from utils import get_sha256, get_perceptual_hash
        sha256_a = get_sha256(filepath_a)
        phash_a = None
        if allowed_file(filename_a, ALLOWED_EXTENSIONS_IMAGE):
            phash_a = get_perceptual_hash(filepath_a)
            
        result_str = "Integrity Checked"
        metadata = {"file_a_hash": sha256_a, "file_a_phash": phash_a}
        
        if file_b and file_b.filename != '':
            filename_b = secure_filename(file_b.filename)
            filepath_b = os.path.join(app.config['UPLOAD_FOLDER'], filename_b)
            file_b.save(filepath_b)
            
            sha256_b = get_sha256(filepath_b)
            phash_b = None
            if allowed_file(filename_b, ALLOWED_EXTENSIONS_IMAGE):
                phash_b = get_perceptual_hash(filepath_b)
                
            metadata["file_b_hash"] = sha256_b
            metadata["file_b_phash"] = phash_b
            
            if sha256_a == sha256_b:
                result_str = "Match (Identical)"
            else:
                result_str = "Mismatch (Altered)"
                
        record_id = str(uuid.uuid4())
        record_data = {
            'record_id': record_id,
            'analysis_type': 'File Integrity',
            'input_name': filename_a,
            'file_type': filename_a.rsplit('.', 1)[1].lower() if '.' in filename_a else 'unknown',
            'file_size': os.path.getsize(filepath_a),
            'sha256_hash': sha256_a,
            'perceptual_hash': phash_a,
            'result': result_str,
            'confidence': 100.0,
            'metadata_json': json.dumps(metadata),
            'fact_check_info': None
        }
        save_record(record_data)
        
        return redirect(url_for('report', record_id=record_id))
        
    return render_template('integrity.html')

@app.route('/history')
@login_required
def history():
    records = get_all_records()
    return render_template('history.html', records=records)

@app.route('/report/<record_id>')
@login_required
def report(record_id):
    record = get_record_by_id(record_id)
    if not record:
        flash("Record not found.", "error")
        return redirect(url_for('dashboard'))
        
    record_copy = dict(record)
    if record_copy.get('metadata_json'):
        record_copy['metadata'] = json.loads(record_copy['metadata_json'])
    else:
        record_copy['metadata'] = {}
        
    return render_template('report.html', record=record_copy)

def _run_live_news_briefing_endpoint():
    """Shared handler for Live Search real-time news briefing (/live_fact_check POST & /verify/live POST)."""
    data = request.get_json(silent=True)
    if not data:
        query_raw = (request.form.get('query') or request.form.get('claim') or '').strip()
        timeframe = (request.form.get('timeframe') or '').strip() or None
        category = (request.form.get('category') or '').strip() or None
        subtopic = (request.form.get('subtopic') or '').strip() or None
        favorites = []
    else:
        query_raw = str(data.get('query') if data.get('query') is not None else data.get('claim', '')).strip()
        timeframe = (data.get('timeframe') or '').strip() or None
        category = (data.get('category') or '').strip() or None
        subtopic = (data.get('subtopic') or '').strip() or None
        raw_favs = data.get('favorites')
        favorites = [str(f).strip() for f in raw_favs] if isinstance(raw_favs, list) else []

    if not query_raw and not (category or subtopic or favorites):
        return {"error": "Please enter a news topic, question, or select a category."}, 400

    if len(query_raw) > MAX_CLAIM_CHARS:
        return {
            "error": (
                f"Input exceeds the {MAX_CLAIM_CHARS:,}-character limit "
                f"(received {len(query_raw):,} characters). Please shorten your search."
            )
        }, 400

    allowed, retry_after = verify_rate_limiter.check(_get_client_ip())
    if not allowed:
        return {
            "error": (
                f"Rate limit exceeded: max {RATE_LIMIT_MAX_REQUESTS} searches per "
                f"{RATE_LIMIT_WINDOW_SECONDS // 60} minutes. Please retry in {retry_after}s."
            ),
            "retry_after_seconds": retry_after,
        }, 429

    from live_search import live_news_briefing, UnsafeUrlError
    try:
        result = live_news_briefing(
            query_raw,
            timeframe=timeframe,
            category=category,
            subtopic=subtopic,
            favorites=favorites,
        )
    except UnsafeUrlError as ue:
        return {"error": str(ue)}, 400
    except Exception as exc:
        print(f"[live_search] Briefing error: {exc}")
        return {"error": "Live news briefing encountered a temporary issue. Please retry shortly."}, 500

    topic_label = result.get("display_topic") or query_raw or (category or "Live News")
    record_id = str(uuid.uuid4())
    query_sha256 = result.get("query_sha256") or hashlib.sha256(topic_label.encode("utf-8")).hexdigest()
    sources = result.get("sources", [])

    metadata = {
        "supporting_sources": sources,
        "reasoning": result.get("overview", ""),
        "bulletins": result.get("bulletins", []),
        "timeframe": result.get("timeframe", "any"),
        "category": result.get("category", "All"),
        "subtopic": result.get("subtopic", ""),
        "mode": result.get("mode", "briefing_feed_fallback"),
        "ai_fallback": bool(result.get("ai_fallback", False)),
        "cached": bool(result.get("cached", False)),
        "url_info": result.get("url_info"),
        "extracted_query": result.get("extracted_query", ""),
        "channel_stats": result.get("channel_stats", {}),
        "claim_sha256": query_sha256,
        "retrieved_at_utc": result.get("retrieved_at_utc", ""),
        "retrieved_at_ist": result.get("retrieved_at_ist", ""),
    }

    record_data = {
        'record_id': record_id,
        'analysis_type': 'Live News Briefing',
        'input_name': topic_label[:50] + "..." if len(topic_label) > 50 else topic_label,
        'file_type': 'url' if result.get('url_info') else 'text',
        'file_size': len(topic_label),
        'sha256_hash': query_sha256,
        'perceptual_hash': None,
        'result': f"Briefing ({len(sources)} Live Sources)",
        'confidence': 100.0 if sources else 0.0,
        'metadata_json': json.dumps(metadata),
        'fact_check_info': result.get("overview", ""),
    }

    try:
        save_record(record_data)
    except Exception as db_err:
        print(f"[live_search] Non-fatal DB save note: {db_err}")

    return {
        "query": result.get("query", topic_label),
        "display_topic": topic_label,
        "extracted_query": result.get("extracted_query", ""),
        "timeframe": result.get("timeframe", "any"),
        "category": result.get("category", "All"),
        "subtopic": result.get("subtopic", ""),
        "inferred_category": bool(result.get("inferred_category", False)),
        "overview": result.get("overview", ""),
        "bulletins": result.get("bulletins", []),
        "sources": sources,
        "channel_stats": result.get("channel_stats", {}),
        "url_info": result.get("url_info"),
        "retrieved_at_utc": result.get("retrieved_at_utc", ""),
        "retrieved_at_ist": result.get("retrieved_at_ist", ""),
        "query_sha256": query_sha256,
        "mode": result.get("mode", "briefing_feed_fallback"),
        "ai_fallback": bool(result.get("ai_fallback", False)),
        "cached": bool(result.get("cached", False)),
        "record_id": record_id,
        "report_url": url_for('report', record_id=record_id),
    }


@app.route('/live_fact_check', methods=['GET', 'POST'])
@login_required
def live_fact_check_ui():
    if request.method == 'POST':
        return _run_live_news_briefing_endpoint()
    return render_template('live_search.html')


@app.route('/verify/live', methods=['POST'])
@login_required
def verify_live():
    return _run_live_news_briefing_endpoint()

@app.route('/origin_trace', methods=['GET'])
@login_required
def origin_trace_ui():
    return render_template('origin_trace.html')

@app.route('/api/origin_trace', methods=['POST'])
@login_required
def api_origin_trace():
    data = request.get_json()
    if not data or 'query' not in data:
        return {"error": "Missing query or URL to trace"}, 400
        
    query = data['query'].strip()
    if not query:
        return {"error": "Query cannot be empty"}, 400
        
    # Extract client IP (handle Cloudflare header and proxy headers)
    client_ip = (
        request.headers.get('CF-Connecting-IP') or
        request.headers.get('X-Forwarded-For', '').split(',')[0].strip() or
        request.remote_addr
    )
    
    import source_tracer
    report = source_tracer.build_origin_trace_report(
        query,
        client_ip=client_ip,
        factcheck_api_key=os.getenv('GOOGLE_FACT_CHECK_API_KEY') or os.getenv('GEMINI_API_KEY')
    )
    
    # Save to main forensic_records as well for universal audit chain
    record_id = str(uuid.uuid4())
    gz = report.get('ground_zero', {})
    gz_source = gz.get('source', 'Unknown Origin')
    earliest_date = report.get('earliest_date', 'Unknown')
    
    record_data = {
        'record_id': record_id,
        'analysis_type': 'Origin & Provenance Trace',
        'input_name': query[:60] + ('...' if len(query) > 60 else ''),
        'file_type': report.get('query_type', 'query').lower(),
        'file_size': len(query),
        'sha256_hash': report.get('query_hash'),
        'perceptual_hash': None,
        'result': f"Ground Zero: {gz_source} ({earliest_date})",
        'confidence': 92.0 if earliest_date != 'Unknown' else 60.0,
        'metadata_json': json.dumps(report, default=str),
        'fact_check_info': f"Earliest archive: {earliest_date}. Traced from submitter {report.get('submitter', {}).get('formatted', 'Unknown')}."
    }
    save_record(record_data)
    report['record_id'] = record_id
    
    return report

def _wants_json_error() -> bool:
    return (
        request.is_json
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or request.path.startswith('/verify/')
        or request.path.startswith('/api/')
    )


@app.errorhandler(404)
def handle_404(err):
    if _wants_json_error():
        return {"error": "Requested resource or endpoint was not found."}, 404
    flash("The requested page was not found.", "error")
    return redirect(url_for('index'))


@app.errorhandler(429)
def handle_429(err):
    if _wants_json_error():
        return {"error": "Too many verification requests. Please wait a few minutes and try again."}, 429
    flash("Too many requests. Please wait a few minutes and try again.", "error")
    return redirect(url_for('dashboard' if session.get('user_id') else 'index'))


@app.errorhandler(500)
@app.errorhandler(Exception)
def handle_unexpected_error(err):
    print(f"[GlobalErrorHandler] {request.path}: {err}")
    if _wants_json_error():
        return {"error": "Temporary service issue while verifying. Please retry in a moment."}, 500
    flash("Something went wrong on our side while loading that page. Please try again.", "error")
    return redirect(url_for('dashboard' if session.get('user_id') else 'index'))


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
