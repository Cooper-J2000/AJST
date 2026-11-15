"Shared fixtures for the AJST acceptance tests. Put backend/ on sys.path so tests can import production code the way it originally does (`import extinction` / `from sedfit import closure`) — production code itself runs with backend/ as its working directory (see backend/start.sh). This file only sets up paths and lightweight fixtures: no server start, no network, no proactive database connection. DB-dependent checks (L2's count reconciliation, L3's data invariants) use the db_cur read-only cursor below; when the database is unreachable the fixture skips outright, so running on a machine without a database gives no false failures."
import os
import re
import sys
from types import SimpleNamespace

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BACKEND = os.path.join(_REPO_ROOT, 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


@pytest.fixture
def mk_lc():
    'Construct a minimal Lightcurve stand-in (only the fields that get read and written are needed). By default it provides a set of "correctable AB magnitude" values; individual fields are overridden via kw.'

    def _mk(**kw):
        base = dict(
            id=1,
            transient_id='TEST',
            # light-curve point fields
            flux_density=None,
            flux_density_unit='mag',
            flux_density_err=None,
            mag_system='ab',
            # the time ↔ mjd coupled fields
            time=None,
            mjd=None,
        )
        base.update(kw)
        return SimpleNamespace(**base)

    return _mk


def _dsn():
    "connection-string priority (same as test_l3_db_invariants.py): AJST_TEST_DATABASE_URL (for running against snapshots/copies) → DATABASE_URL → **the production config's default** (DB_URL in backend/config.py). The tests carry no default connection string of their own, keeping them same-origin with the backend: whichever database the backend connects to, the acceptance tests connect to the same one."
    for var in ('AJST_TEST_DATABASE_URL', 'DATABASE_URL'):
        v = os.environ.get(var)
        if v:
            return re.sub(r'^postgresql\+\w+://', 'postgresql://', v)
    from config import DB_URL                    # backend/ is already on sys.path
    return re.sub(r'^postgresql\+\w+://', 'postgresql://', DB_URL)


@pytest.fixture(scope='module')
def db_cur():
    'the read-only cursor (session forced READ ONLY + statement timeout). On connection failure the whole module skips.'
    psycopg2 = pytest.importorskip('psycopg2')
    from psycopg2.extras import RealDictCursor
    try:
        cn = psycopg2.connect(_dsn())
    except Exception as e:
        pytest.skip(f"database unreachable ({type(e).__name__}: {e})")
    cn.set_session(readonly=True, autocommit=True)
    cur = cn.cursor(cursor_factory=RealDictCursor)
    cur.execute("SET statement_timeout = '180s'")
    yield cur
    cur.close()
    cn.close()
