#!/bin/bash
# AJST transient catalog — the service startup script
#
# Configurable via environment variables before running:
# DATABASE_URL the PostgreSQL connection string (default postgresql+psycopg2:///ajst_catalog)
# AJST_CATALOG_PASSWORD the admin's initial password (randomly generated at every startup when unset; set it explicitly)
# AJST_SECRET_KEY the Flask session key (random at every startup when unset; a restart logs everyone out)
# AJST_INGEST_TOKEN the ingest API's Bearer token (the ingest endpoints return 503 when unconfigured)
# AJST_DATA_DIR the data directory (default <project root>/catadata)
# AJST_CORS_ORIGINS the CORS allowed origins, comma-separated (default common local localhost/127.0.0.1 ports)
# AJST_PYTHON the Python interpreter to use (default python3)
# AJST_HOST the listen address (default 127.0.0.1; the local convention allows loopback only, exiting with an error on non-loopback)
# PORT the listen port (default 27101)
set -e
cd "$(dirname "$0")"
exec "${AJST_PYTHON:-python3}" -c "
import sys, os
host = os.environ.get('AJST_HOST', '127.0.0.1')
port = int(os.environ.get('PORT', 27101))
if host not in ('127.0.0.1', '::1', 'localhost'):
    sys.stderr.write('[start.sh] refusing to bind a non-loopback address: %s\n' % host)
    sys.stderr.write('[start.sh] local convention: the service listens on 127.0.0.1 only. For external reachability use an ssh tunnel, never 0.0.0.0.\n')
    raise SystemExit(1)
sys.path.insert(0, '.')
from app import create_app
create_app().run(host=host, port=port, debug=False)
"
