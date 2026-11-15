'T-24\'s read-only regression\'s cycle-level snapshot (session-level autouse, spec 02\'s T-24). At the acceptance cycle\'s start, snapshot the host repository: catadata/ and backend/\'s file counts + per-file mtime_ns, and the DB spectra/filters/lightcurves three tables\' COUNT + MAX(id); at session end (the finalizer) compare item by item, with any change ⇒ fail listing the differing items. git status is forbidden as the criterion (catadata/ is gitignored, so git status is always clean). The snapshot and DB-path logic is **same-source** with test_l2_specphot_p1_acceptance.py\'s T-47 (_dsn/_db_snapshot/_fs_snapshot are one implementation, copied here rather than imported from the test module, avoiding conftest pulling in test-module imports at collection); the DSN resolution chain follows T-24\'s plain text: AJST_TEST_DATABASE_URL → DATABASE_URL → ajst_catalog (the production configuration\'s default), with transactions READ ONLY + statement_timeout, never writing. An unreachable DB ⇒ record db_snapshot_status=\'absent\', with the finalizer failing — T-24 states plainly that the absent state must not claim green ("runnable without the database" covers the other T-* only, not this item).'
import os
import re
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_BACKEND = os.path.join(_REPO_ROOT, 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _dsn():
    "The T-24 DSN chain (same source as T-47's _dsn): AJST_TEST_DATABASE_URL → DATABASE_URL → the production config default; postgresql+driver:// normalized to postgresql://."
    for var in ('AJST_TEST_DATABASE_URL', 'DATABASE_URL'):
        v = os.environ.get(var)
        if v:
            return re.sub(r'^postgresql\+\w+://', 'postgresql://', v)
    from config import DB_URL
    return re.sub(r'^postgresql\+\w+://', 'postgresql://', DB_URL)


def _db_snapshot():
    '(snapshot, error). Read-only transaction + statement_timeout; never writes. (same source as T-47)'
    try:
        import psycopg2
        cn = psycopg2.connect(_dsn(), connect_timeout=5)
    except Exception as e:      # noqa: BLE001 - the no-database outcome is handled by the finalizer per T-24
        return None, f'{type(e).__name__}: {e}'
    try:
        cn.set_session(readonly=True, autocommit=False)
        with cn.cursor() as c:
            c.execute("SET statement_timeout = '10s'")
            out = {}
            for t in ('spectra', 'filters', 'lightcurves'):
                c.execute(f'SELECT COUNT(*), COALESCE(MAX(id)::text, \'\') FROM {t}')
                out[t] = tuple(c.fetchone())
        cn.rollback()           # Read-only transaction; the rollback only releases
        return out, None
    finally:
        cn.close()


def _fs_snapshot(root):
    'File count + per-file mtime_ns (__pycache__ bytecode cache is not part of the data domain, excluded). (same source as T-47)'
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            snap[os.path.relpath(p, root)] = os.stat(p).st_mtime_ns
    return snap


def _fs_diff(name, a, b, limit=10):
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    if not (added or removed or changed):
        return None
    return (f"{name}: added {added[:limit]} removed {removed[:limit]} mtime changed {changed[:limit]} ({len(added)}/{len(removed)}/{len(changed)} items in total)")


@pytest.fixture(scope='session', autouse=True)
def t24_readonly_snapshot():
    'Cycle-level read-only sentinel: snapshot at session start, item-by-item comparison at the end (T-24).'
    cat = os.path.join(_REPO_ROOT, 'catadata')
    bak = os.path.join(_REPO_ROOT, 'backend')
    fs0 = (_fs_snapshot(cat), _fs_snapshot(bak))
    db0, err0 = _db_snapshot()
    db_status = 'ok' if db0 is not None else 'absent'
    yield {'db_snapshot_status': db_status}
    # finalizer: item-by-item comparison
    fs1 = (_fs_snapshot(cat), _fs_snapshot(bak))
    diffs = []
    d = _fs_diff('catadata/', fs0[0], fs1[0])
    if d:
        diffs.append(d)
    d = _fs_diff('backend/', fs0[1], fs1[1])
    if d:
        diffs.append(d)
    if diffs:
        pytest.fail('T-24 只读快照：文件侧在验收周期内发生变化（RO-1…RO-4）—— '
                    + '；'.join(diffs))
    if db_status == 'absent':
        pytest.fail(f"T-24: database unreachable ({err0}) ⇒ db_snapshot_status=\"absent\"; this item is treated as incomplete and must not be declared green (T-24 in plain text)")
    db1, err1 = _db_snapshot()
    assert db1 is not None, f"T-24: second DB fetch failed ({err1})"
    if db1 != db0:
        moved = {t: (db0[t], db1[t]) for t in db0 if db0[t] != db1[t]}
        pytest.fail(f"T-24 read-only snapshot: DB row count/max(id) changed — {moved}")
