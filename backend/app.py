'Flask application factory. Registers all blueprints, unified error handling + authentication.'
from flask import Flask, session, request, jsonify, abort
from flask_cors import CORS
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from functools import wraps
import threading
import time

from config import Config
from models import Base, User


# The global engine + session factory (non-ORM integration mode, kept simple and direct)
_engine = None
_engine_lock = threading.Lock()


def get_engine():
    global _engine
    if _engine is None:
        with _engine_lock:  # Race protection for the first wave of multi-threaded requests (double-checked)
            if _engine is None:
                _engine = create_engine(Config.SQLALCHEMY_DATABASE_URI,
                                        pool_pre_ping=True)
    return _engine


def get_session():
    return Session(get_engine())


def init_db():
    'Creates all tables (idempotent) + lightweight column migration + admin seed account'
    engine = get_engine()
    Base.metadata.create_all(engine)
    # create_all does not add columns to existing tables, so this does an idempotent column migration
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE lightcurves ADD COLUMN IF NOT EXISTS source VARCHAR(128)"))
        conn.execute(text(
            "ALTER TABLE articles ADD COLUMN IF NOT EXISTS title TEXT"))
        conn.execute(text(
            "ALTER TABLE articles ADD COLUMN IF NOT EXISTS bibtex TEXT"))
        conn.execute(text(
            "ALTER TABLE spectra ADD COLUMN IF NOT EXISTS parent_id BIGINT"
            " REFERENCES spectra(id) ON DELETE CASCADE"))
        conn.execute(text(
            "ALTER TABLE spectra ADD COLUMN IF NOT EXISTS spec_type VARCHAR(16)"
            " NOT NULL DEFAULT 'transient'"))
        # 2026-09-23: spectra gains a wavelength-type column (vacuum/air/NULL = blank, treated as air wavelength)
        conn.execute(text(
            "ALTER TABLE spectra ADD COLUMN IF NOT EXISTS wavelength_type VARCHAR(8)"))
        conn.execute(text(
            "ALTER TABLE filters ADD COLUMN IF NOT EXISTS gext_coeff DOUBLE PRECISION"))
        conn.execute(text(
            "ALTER TABLE transients ADD COLUMN IF NOT EXISTS gext_ebv DOUBLE PRECISION"))
        conn.execute(text(
            "ALTER TABLE host_galaxies ADD COLUMN IF NOT EXISTS gext_ebv DOUBLE PRECISION"))
        conn.execute(text(
            "ALTER TABLE transients ADD COLUMN IF NOT EXISTS gext_distmod DOUBLE PRECISION"))
        conn.execute(text(
            "ALTER TABLE host_galaxies ADD COLUMN IF NOT EXISTS gext_distmod DOUBLE PRECISION"))
        # 2026-11-22: host_galaxies.source 承载的是宿主出处文献串（不是建模时的「提交账号名」），
        # ETL 按 info.host_galaxy.source 原样写入；128 字符余量已被长出处串撞破（DES15C3mgq 150 字符
        # 让整批 --sync 事务回滚）。varchar→text 是元数据变更，不重写表、可重复执行。
        conn.execute(text(
            "ALTER TABLE host_galaxies ALTER COLUMN source TYPE TEXT"))
        # 2026-09-22: T0 reference/offset (pure metadata, not used in time computation)
        conn.execute(text(
            "ALTER TABLE transients ADD COLUMN IF NOT EXISTS t0_ref TEXT"))
        conn.execute(text(
            "ALTER TABLE transients ADD COLUMN IF NOT EXISTS t0_offset DOUBLE PRECISION"))
        conn.execute(text(
            "ALTER TABLE transients ADD COLUMN IF NOT EXISTS t0_offset_ref TEXT"))
        # 2026-10-12: positional-uncertainty confidence level (controlled values 90/68/3sigma/1sigma, see AJST-Data SCHEMA §2)
        conn.execute(text(
            "ALTER TABLE transients ADD COLUMN IF NOT EXISTS pos_error_confidence VARCHAR(16)"))
        # 2026-09-22: the light-curve table gains an MJD column (the authoritative basis of observation time; time is a cache column relative to T0)
        conn.execute(text(
            "ALTER TABLE lightcurves ADD COLUMN IF NOT EXISTS mjd DOUBLE PRECISION"))
        # 2026-09-22: the tags table becomes the unified index table for primary/secondary tags (kind distinguishes the layers, unique constraint (name, kind))
        conn.execute(text(
            "ALTER TABLE tags ADD COLUMN IF NOT EXISTS kind VARCHAR(8)"
            " NOT NULL DEFAULT 'main'"))
        conn.execute(text(
            "ALTER TABLE tags DROP CONSTRAINT IF EXISTS tags_name_key"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_tags_name_kind ON tags(name, kind)"))
    # Seed admin: when there is no admin account at all, create admin with the password from AUTH_PASSWORD
    # (the AJST_CATALOG_PASSWORD environment variable; when unset, randomly generated at every startup,
    # so be sure to set a strong password explicitly via the environment variable, see docs/TECHNICAL.md §7.1)
    sess = Session(engine)
    try:
        has_admin = sess.query(User).filter(User.role == 'admin').first()
        if not has_admin:
            admin = User(username='admin', role='admin')
            admin.set_password(Config.AUTH_PASSWORD)
            sess.add(admin)
            sess.commit()
    finally:
        sess.close()


# Authentication decorators
def require_auth(f):
    'Operations requiring write access must be logged in (admin or regular user)'
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('authenticated'):
            abort(401, description='You must log in to perform this action')
        return f(*args, **kwargs)
    return decorated


def require_admin(f):
    'Admin-only operations (deleting/modifying data, user management, etc.)'
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('authenticated'):
            abort(401, description='You must log in to perform this action')
        if session.get('role') != 'admin':
            abort(403, description='Only admins can perform this action')
        return f(*args, **kwargs)
    return decorated


def require_export_auth(f):
    'Export permission: login required'
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('authenticated'):
            abort(401, description='You must log in to export data')
        return f(*args, **kwargs)
    return decorated


def current_username():
    'Currently logged-in account name (None when not logged in), used for automatic data-source recording'
    return session.get('username')


# Login-failure rate limiting (in-process counting: 5 failures within 15 minutes for the same IP+account locks it)
_login_fails = {}        # 'ip|username' → [failure timestamps]
_login_fails_lock = threading.Lock()
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_S = 15 * 60
# A cap on dict entries, preventing masses of random usernames from bloating memory; when over the cap, lazily clean expired entries first,
# and if still over, clear everything (the cost is that existing locks reset, traded for bounded memory)
LOGIN_FAILS_MAX_KEYS = 10000


def _login_key(username):
    return f'{request.remote_addr}|{username}'


def _login_is_blocked(key):
    now = time.time()
    with _login_fails_lock:
        fails = [t for t in _login_fails.get(key, []) if now - t < LOGIN_WINDOW_S]
        if fails:
            _login_fails[key] = fails
        else:
            _login_fails.pop(key, None)
        return len(fails) >= LOGIN_MAX_FAILS


def _record_login_fail(key):
    now = time.time()
    with _login_fails_lock:
        if len(_login_fails) >= LOGIN_FAILS_MAX_KEYS:
            for k in [k for k, ts in _login_fails.items()
                      if not any(now - t < LOGIN_WINDOW_S for t in ts)]:
                del _login_fails[k]
            if len(_login_fails) >= LOGIN_FAILS_MAX_KEYS:
                _login_fails.clear()
        fails = [t for t in _login_fails.get(key, []) if now - t < LOGIN_WINDOW_S]
        fails.append(now)
        _login_fails[key] = fails


def create_app():
    app = Flask(__name__, static_folder='../frontend', static_url_path='')
    app.config.from_object(Config)
    # CORS allowlist (config.py: the AJST_CORS_ORIGINS environment variable, defaulting to local ports);
    # sessions are cookie-based, so origins='*' + supports_credentials must never be combined
    CORS(app, origins=app.config['CORS_ORIGINS'], supports_credentials=True)

    # Create tables
    init_db()

    # Auth routes
    @app.route('/api/auth/login', methods=['POST'])
    def auth_login():
        data = request.get_json(force=True)
        username = (data.get('username') or '').strip() or 'admin'  # Legacy password-only login → admin
        password = data.get('password', '')
        key = _login_key(username)
        if _login_is_blocked(key):
            abort(429, description='Too many failed login attempts; please try again in 15 minutes')
        sess = get_session()
        try:
            user = sess.query(User).filter(User.username == username).first()
            if user and user.check_password(password):
                with _login_fails_lock:
                    _login_fails.pop(key, None)
                session['authenticated'] = True
                session['user_id'] = user.id
                session['username'] = user.username
                session['role'] = user.role
                session.permanent = True
                return {'status': 'ok', 'message': 'Logged in.',
                        'username': user.username, 'role': user.role}
        finally:
            sess.close()
        _record_login_fail(key)
        abort(403, description='Incorrect username or password')

    @app.route('/api/auth/logout', methods=['POST'])
    def auth_logout():
        for k in ('authenticated', 'user_id', 'username', 'role'):
            session.pop(k, None)
        return {'status': 'ok', 'message': 'Logged out.'}

    @app.route('/api/auth/status', methods=['GET'])
    def auth_status():
        return {
            'authenticated': bool(session.get('authenticated')),
            'username': session.get('username'),
            'role': session.get('role'),
        }

    # Register blueprints
    from routes.transients import transients_bp
    from routes.lightcurves import lightcurves_bp
    from routes.filters import filters_bp
    from routes.tags import tags_bp
    from routes.stats import stats_bp
    from routes.export import export_bp
    from routes.extinction import extinction_bp
    from routes.relations import relations_bp
    from routes.fitting import fitting_bp
    from routes.spectra import spectra_bp
    from routes.ingest import ingest_bp
    from routes.gcn import gcn_bp
    from routes.admin import admin_bp
    from routes.articles import articles_bp
    # Phase 2: host-galaxy data + pcigale host fitting
    from routes.hosts import hosts_bp
    from routes.hostfit import hostfit_bp
    # Phase 3: transient SED analysis
    from routes.sedfit import sedfit_bp
    # Template library × K-correction (P0: engine self-check and guards, read-only)
    from routes.tmplib import tmplib_bp
    from specphot import specphot_bp

    app.register_blueprint(transients_bp, url_prefix='/api/transients')
    app.register_blueprint(lightcurves_bp, url_prefix='/api/lightcurves')
    app.register_blueprint(filters_bp, url_prefix='/api/filters')
    app.register_blueprint(tags_bp, url_prefix='/api/tags')
    app.register_blueprint(stats_bp, url_prefix='/api/stats')
    app.register_blueprint(export_bp, url_prefix='/api/export')
    app.register_blueprint(extinction_bp, url_prefix='/api/extinction')
    app.register_blueprint(relations_bp, url_prefix='/api/relations')
    app.register_blueprint(fitting_bp, url_prefix='/api/fitting')
    app.register_blueprint(spectra_bp, url_prefix='/api/spectra')
    app.register_blueprint(ingest_bp, url_prefix='/api/ingest')
    app.register_blueprint(gcn_bp, url_prefix='/api/gcn')
    app.register_blueprint(admin_bp, url_prefix='/api/admin')
    app.register_blueprint(articles_bp, url_prefix='/api/articles')
    # Phase 2: host-galaxy data + pcigale host fitting
    app.register_blueprint(hosts_bp, url_prefix='/api/hosts')
    app.register_blueprint(hostfit_bp, url_prefix='/api/hostfit')
    # Phase 3: transient SED analysis
    app.register_blueprint(sedfit_bp, url_prefix='/api/sed')
    app.register_blueprint(tmplib_bp, url_prefix='/api/tmplib')
    app.register_blueprint(specphot_bp, url_prefix='/api/specphot')

    # ST-6: one-shot warm-up of the template-library engine (FilterBank + shipped surfaces, purely read-only, zero write side effects).
    # A background thread; failures are only recorded in engine.warm_status() for API-1 to surface, without affecting startup;
    # skipped in test processes (acceptance cases re-point AJST_TMPLIB_DIR, and the warm-up thread would race the cases).
    import os as _os
    import threading as _threading
    if 'PYTEST_CURRENT_TEST' not in _os.environ:
        def _tmplib_warm():
            from routes.tmplib import startup_warm
            startup_warm()
        _threading.Thread(target=_tmplib_warm, daemon=True,
                          name='tmplib-warm').start()

    # Leftover pending/running fitting jobs from the last run are marked interrupted
    from fitting.jobs import mark_interrupted
    mark_interrupted()
    # Phase 2: hostfit (pcigale host fitting) jobs handled the same way
    from hostfit.jobs import mark_interrupted as hostfit_mark_interrupted
    hostfit_mark_interrupted()
    # Phase 3: sedfit (SED fitting) jobs handled the same way
    from sedfit.jobs import mark_interrupted as sedfit_mark_interrupted
    sedfit_mark_interrupted()

    # Root path → SPA
    @app.route('/')
    def index():
        return app.send_static_file('index.html')

    # Admin maintenance backend (a separate page)
    @app.route('/admin')
    def admin_page():
        return app.send_static_file('admin.html')

    # Global error handling
    @app.errorhandler(400)
    def bad_request(e):
        return {'error': 'Bad request', 'message': str(e.description)}, 400

    @app.errorhandler(401)
    def unauthorized(e):
        return {'error': 'Unauthorized', 'message': str(e.description)}, 401

    @app.errorhandler(403)
    def forbidden(e):
        return {'error': 'Forbidden', 'message': str(e.description)}, 403

    @app.errorhandler(404)
    def not_found(e):
        return {'error': 'Not found'}, 404

    @app.errorhandler(413)
    def too_large(e):
        return {'error': 'Payload too large',
                'message': 'Request body exceeds the size limit (32 MB).'}, 413

    @app.errorhandler(429)
    def too_many(e):
        return {'error': 'Too many requests', 'message': str(e.description)}, 429

    @app.errorhandler(500)
    def server_error(e):
        return {'error': 'Internal server error'}, 500

    return app
