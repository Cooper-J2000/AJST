'Database and application configuration'
import os
import secrets

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
# The data directory: defaults to <project root>/catadata (clone the AJST-Data repository there),
# or point AJST_DATA_DIR anywhere via the environment variable
DATA_DIR = os.environ.get('AJST_DATA_DIR', os.path.join(PROJECT_ROOT, 'catadata'))

# GCN circular archive (catadata/gcn/archive/<circularId>.json)
GCN_ARCHIVE_DIR = os.path.join(DATA_DIR, 'gcn', 'archive')

# PostgreSQL connection. Defaults to the local Unix socket, connecting as the current OS user (peer auth);
# for production/remote deployment override with the DATABASE_URL environment variable, e.g.
# postgresql+psycopg2://user:pass@host:5432/ajst_catalog
DB_URL = os.environ.get(
    'DATABASE_URL',
    'postgresql+psycopg2:///ajst_catalog'
)

# The auth password (auto-generated on first run, overridable via the environment variable)
AUTH_PASSWORD = os.environ.get('AJST_CATALOG_PASSWORD') or secrets.token_urlsafe(12)
SECRET_KEY = os.environ.get('AJST_SECRET_KEY') or secrets.token_hex(32)

# The ingest API's Bearer token; when unset the ingest endpoints are entirely unavailable (503)
AJST_INGEST_TOKEN = os.environ.get('AJST_INGEST_TOKEN')


# The CORS allowlist: overridden by the AJST_CORS_ORIGINS environment variable (comma-separated);
# defaults to common local ports only (enough for a single-user local deployment). Setting '*' explicitly restores the wildcard (not recommended).
_cors_env = os.environ.get('AJST_CORS_ORIGINS', '').strip()
# This service's own port: the same source as backend/start.sh's PORT (default 27101),
# so that changing the port does not leave a stale default allowlist here.
_AJST_PORT = os.environ.get('PORT', '27101')
if _cors_env == '*':
    CORS_ORIGINS = '*'
else:
    CORS_ORIGINS = [o.strip() for o in _cors_env.split(',') if o.strip()] or [
        'http://localhost:%s' % _AJST_PORT, 'http://127.0.0.1:%s' % _AJST_PORT,
        'http://localhost:8080', 'http://127.0.0.1:8080',
    ]

# Request body size cap (spectrum upload text < a few MB; 32 MB is plenty)
MAX_CONTENT_LENGTH = 32 * 1024 * 1024


class Config:
    SQLALCHEMY_DATABASE_URI = DB_URL
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    JSON_AS_ASCII = False  # Chinese supported
    CORS_ORIGINS = CORS_ORIGINS
    MAX_CONTENT_LENGTH = MAX_CONTENT_LENGTH
    SECRET_KEY = SECRET_KEY
    AUTH_PASSWORD = AUTH_PASSWORD
    AJST_INGEST_TOKEN = AJST_INGEST_TOKEN
    SESSION_COOKIE_SAMESITE = 'Lax'
