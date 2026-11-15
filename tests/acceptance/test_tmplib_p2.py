'The template library × K-correction P2 acceptance: the template-making wizard (S2) — API-4/5/7/11/12, T-18/T-19/T-22/T-23/T-24/T-26/T-43/T-45, and the Q-2/Q-10/Q-12 validation battery. Anchors (all first measured against the catalog/engine, then written into asserts): - EP250108a: 328 total rows, 326 magnitude rows, z=0.176 (redshift_type=\'value\'), gext_distmod=39.718 (T-18; 01 §E.8); - GRB260321A: redshift/gext_distmod both NULL, sharing a date token with EP260321A ⇒ CA-12 (T-19); - the gext_corr semantics (the maintainer\'s 2026-11-06 redo): y = the ingested authoritative value was already corrected (the original/source was corrected), this catalog never computes it, the derived columns stay empty, with reference/comment left as evidence; "computed by this catalog" is reflected by whether the derived columns (mag_gextcor etc.) exist. T-23\'s catalog-side evidence = the live asserts of invariant A (y ⇒ all derived empty) and B (y ⇒ evidence present), both at 0 violations; - the nine templates\' in_domain measured by P2\'s migration and written into library.json (T-45\'s sum invariant). Build/delete cases always go through an isolated catalog root with AJST_TMPLIB_DIR pointing at tmp_path (the discipline: production tmplibrary disk writes are allowed only on real API-5/7/11 request paths). Catalog-write operations (T-24\'s discard flips, T-26\'s temporary admin) are all reverted in finally.'
import json
import os
import shutil
import sys

import pytest

_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_ROOT = os.path.join(os.path.dirname(_BACKEND), 'catadata', 'tmplibrary')
_FRONTEND = os.path.join(os.path.dirname(_BACKEND), 'frontend')

from tmplib import extract, guard, indomain, paths  # noqa: E402


@pytest.fixture(scope='module')
def client():
    try:
        from app import create_app
        app = create_app()
    except Exception as e:
        pytest.skip(f"the application factory unavailable (most likely the database unreachable): {type(e).__name__}: {e}")
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _login(c, role='admin', username='p2-acc'):
    with c.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = username
        s['role'] = role


def _logout(c):
    with c.session_transaction() as s:
        s.clear()


# : the baseline of a legal declaration (the validation battery breaks it item by item; the surface-build cases use it as-is)
def _good_decl(**over):
    d = {
        'id': 'p2acc-ep250108a',
        'transient_id': 'EP250108a',
        'object_class': 'GRB afterglow',
        'redshift': {'value': 0.176, 'source': 'the in-library redshift_ref (the T-18 anchor)'},
        'distance': {'kind': 'cosmological'},
        'rowset': 'raw',
        'null_system_policy': 'drop',
        'require_min_bands': 2,
    }
    d.update(over)
    return d


# tmp library root + a wizard surface build (shared at module level; the ~1–3 s build paid once)

@pytest.fixture(scope='module')
def built(client, tmp_path_factory):
    'a real run through API-5: builds the EP250108a template in the tmp library root. Yields (root_path, tid, response). env points at the tmp root only during the build and is restored before the yield; tests using the tmp root point it there themselves.'
    root = tmp_path_factory.mktemp('tmplib-p2')
    (root / 'templates').mkdir()
    (root / 'data' / 'raw').mkdir(parents=True)
    (root / 'data' / 'surfaces').mkdir(parents=True)
    shutil.copytree(os.path.join(_ROOT, 'data', 'filters'),
                    root / 'data' / 'filters')
    old = os.environ.get('AJST_TMPLIB_DIR')
    os.environ['AJST_TMPLIB_DIR'] = str(root)
    try:
        from tmplib import engine
        engine.reset_caches()
        _login(client)
        r = client.post('/api/tmplib/templates', json=_good_decl())
        assert r.status_code == 200, r.get_data(as_text=True)[:500]
        body = r.get_json()
        assert body['code'] == 'TL_OK'
        tid = body['id']
    finally:
        if old is None:
            os.environ.pop('AJST_TMPLIB_DIR', None)
        else:
            os.environ['AJST_TMPLIB_DIR'] = old
        from tmplib import engine
        engine.reset_caches()
    return root, tid, body


@pytest.fixture
def tmp_env(built):
    'tests using the tmp library root: the library root is pointed there for the request and restored when the function ends (function-level, no leaking into later cases that read the real library).'
    root, _, _ = built
    old = os.environ.get('AJST_TMPLIB_DIR')
    os.environ['AJST_TMPLIB_DIR'] = str(root)
    yield root
    if old is None:
        os.environ.pop('AJST_TMPLIB_DIR', None)
    else:
        os.environ['AJST_TMPLIB_DIR'] = old


# ── API-4 preview ─────────────────────────────────────────────────────────

def test_preview_requires_auth(client):
    _logout(client)
    r = client.get('/api/tmplib/preview?transient_id=EP250108a')
    assert r.status_code == 401


def test_preview_ep250108a_ledger(client):  # T-18
    _login(client)
    r = client.get('/api/tmplib/preview?transient_id=EP250108a')
    assert r.status_code == 200
    b = r.get_json()
    assert b['code'] == 'TL_OK'
    led = b['ledger']
    assert led['total'] == 328                       # 01 §E.8
    assert led['rejected']['nonmag'] == 2            # 326 magnitude rows
    assert led['kept'] + sum(led['rejected'].values()) == led['total']  # the row-ledger invariant
    tr = b['transient']
    assert tr['redshift'] == pytest.approx(0.176)
    assert tr['redshift_type'] == 'value'
    assert tr['gext_distmod'] == pytest.approx(39.718, abs=1e-3)
    assert b['bands'] and all('band' in x and 'in_registry' in x for x in b['bands'])
    assert b['indomain_estimate']['magnitude_rows'] == 326   # the U-19 estimate denominator
    assert b['suggested_id'] and b['suggested_id'] == b['suggested_id'].lower()


def test_preview_ca12_grb260321a(client):  # T-19
    _login(client)
    r = client.get('/api/tmplib/preview?transient_id=GRB260321A')
    assert r.status_code == 200
    b = r.get_json()
    assert b['transient']['redshift'] is None        # an empty shell
    ca12 = b['same_event']
    assert ca12 and ca12['code'] == 'CA-12'
    assert 'EP260321a' in ca12['message'] or 'EP260321a' in str(ca12)


def test_preview_unknown_transient_404(client):
    _login(client)
    r = client.get('/api/tmplib/preview?transient_id=NO_SUCH_TRANSIENT')
    assert r.status_code == 404
    assert r.get_json()['code'] == 'TL_TRANSIENT_UNKNOWN'


def test_preview_recompute_on_selection(client):  # U-13: changing ticks/tiers recomputes the ledger
    _login(client)
    base = client.get('/api/tmplib/preview?transient_id=EP250108a').get_json()
    kept_all = base['ledger']['kept']
    # keeping only one band ⇒ kept must shrink (recomputed server-side, not added/subtracted by the frontend)
    one_band = [b['band'] for b in base['bands']
                if b['in_registry']][0]
    r = client.get(f'/api/tmplib/preview?transient_id=EP250108a&bands={one_band}')
    b = r.get_json()
    assert b['query']['bands'] == [one_band]
    assert 0 < b['ledger']['kept'] < kept_all
    assert b['ledger']['rejected']['band_deselected'] > 0
    # the gext tier recomputed
    r = client.get('/api/tmplib/preview?transient_id=EP250108a&rowset=gext')
    assert r.get_json()['query']['rowset'] == 'gext'
    # an illegal tier gives 400
    assert client.get('/api/tmplib/preview?transient_id=EP250108a&rowset=both'
                      ).status_code == 400
    # declare with the declaration missing ⇒ 400 per the E-02 convention
    r = client.get('/api/tmplib/preview?transient_id=EP250108a&null_system_policy=declare')
    assert r.status_code == 400 and r.get_json()['code'] == 'TL_DECLARE_MISSING'


# the build_rowset pure functions (T-22/T-23)

def _row(band, t=1.0, mag=19.0, err=0.1, system='AB', unit='magnitude',
         gext_corr=False, mag_gextcor=None, gext_err=None,
         upperlimit=False, discard=False):
    return {'band': band, 'time': t, 'flux_density': mag,
            'flux_density_err': err, 'flux_density_unit': unit,
            'mag_system': system, 'gext_corr': gext_corr,
            'mag_gextcor': mag_gextcor, 'mag_gextcor_err': gext_err,
            'upperlimit': upperlimit, 'discard': discard}


def test_band_labels_case_strict():  # T-22: F-08 strict same-name, lower() folding forbidden
    rows = [_row('R'), _row('r')]      # the registry has only uppercase R
    csv_rows, ledger, _ = extract.build_rowset(
        rows, rowset='raw', registry_ids=frozenset({'R', 'B'}))
    assert ledger['total'] == 2 and ledger['kept'] == 1
    assert ledger['rejected']['unmapped_band'] == 1  # 'r' lands unmapped and is not folded into 'R'
    assert [r[0] for r in csv_rows] == ['R']


def test_gext_rowset_three_way_value_priority(client):  # T-23: the new F-11 extraction order
    'the gext tier\'s per-row three-level extraction (the convention after the 2026-11-06 semantics rework): ① mag_gextcor non-empty ⇒ use the engine-derived value (n rows too: "computed" is expressed by the derived column); ② gext_corr=true with no derived value ⇒ the entered authoritative value has been corrected, the raw value kept as fallback, and gext_fallback counted; ③ gext_corr not true with no derived value ⇒ uncorrected, rejected[\'gext_missing\'].'
    rows = [
        _row('B', t=1.0, mag=19.0, gext_corr=False, mag_gextcor=18.7),  # ①
        _row('B', t=2.0, mag=19.5, gext_corr=True,  mag_gextcor=None),  # ②
        _row('B', t=3.0, mag=20.0, gext_corr=False, mag_gextcor=None),  # ③
    ]
    csv_rows, ledger, _ = extract.build_rowset(
        rows, rowset='gext', registry_ids=frozenset({'B'}))
    assert ledger['total'] == 3
    assert ledger['rejected']['gext_missing'] == 1        # ③ dropped
    assert ledger['gext_fallback'] == 1                   # ② the fallback counted
    assert ledger['kept'] == 2                            # ①② kept
    assert sorted(r[2] for r in csv_rows) == [18.7, 19.5]  # the derived value + the raw-value fallback
    # library-side evidence (live assertions, the same convention as the new invariants A/B in test_l3_db_invariants,
    # without pinning a magic row count): y ⇒ derived columns always empty; y ⇒ a reference/comment kept as evidence.
    from app import get_session
    from sqlalchemy import text
    sess = get_session()
    try:
        n_derived = sess.execute(text(
            'SELECT count(*) FROM lightcurves'
            ' WHERE gext_corr IS TRUE'
            ' AND (mag_gextcor IS NOT NULL'
            '      OR flux_density_gextcor IS NOT NULL)')).scalar()
        n_unprovenanced = sess.execute(text(
            "SELECT count(*) FROM lightcurves"
            " WHERE gext_corr IS TRUE"
            " AND (reference IS NULL OR btrim(reference) = '')"
            " AND (comment IS NULL OR btrim(comment) = '')")).scalar()
    finally:
        sess.close()
    assert n_derived == 0
    assert n_unprovenanced == 0


def test_null_system_policies():  # the F-10 four-tier semantics
    rows = [_row('B', system=None), _row('B', t=2.0), _row('R', system=None)]
    reg = frozenset({'B', 'R'})
    # drop (default): dropped row by row
    _, led, _ = extract.build_rowset(rows, rowset='raw', registry_ids=reg)
    assert led['kept'] == 1 and led['rejected']['mag_system_missing'] == 2
    # declare: the declared bands are saved
    csv_rows, led, _ = extract.build_rowset(
        rows, rowset='raw', null_system_policy='declare',
        declarations={'B': 'ab'}, registry_ids=reg)
    assert led['kept'] == 2 and csv_rows[0][4] == 'ab'
    # drop-band: any band touched by NULL is dropped whole
    _, led, _ = extract.build_rowset(
        rows, rowset='raw', null_system_policy='drop-band', registry_ids=reg)
    assert led['kept'] == 0 and led['rejected']['mag_system_missing'] == 3
    # drop-source: the whole source voided
    with pytest.raises(extract.SourceRejected):
        extract.build_rowset(rows, rowset='raw',
                             null_system_policy='drop-source', registry_ids=reg)


# the Q-2/Q-10/Q-12 validation battery (T-33: these failures mean zero engine calls and zero disk writes)

def test_declaration_validation_battery(client, monkeypatch):
    _login(client)
    import chromashift
    calls = []
    monkeypatch.setattr(chromashift, 'build_template',
                        lambda *a, **k: calls.append((a, k)))

    def post(d):
        r = client.post('/api/tmplib/templates', json=d)
        assert r.status_code == 400, (d, r.status_code, r.get_data(as_text=True))
        return r.get_json()

    # Q-2: missing fields echoed field by field
    b = post({})
    assert b['code'] == 'TL_DECLARE_MISSING'
    assert set(b['missing']) >= {
        'id', 'transient_id', 'object_class', 'redshift.value',
        'redshift.source', 'distance.kind', 'rowset', 'null_system_policy'}
    # missing redshift.source
    d = _good_decl(); del d['redshift']['source']
    assert 'redshift.source' in post(d)['missing']
    # Q-12: the error/error_kind pairing (blocked in both directions)
    d = _good_decl(); d['redshift']['error'] = 0.01
    assert 'redshift.error_kind' in post(d)['missing']
    d = _good_decl(); d['redshift']['error_kind'] = 'line-precision'
    assert 'redshift.error' in post(d)['missing']
    d = _good_decl(); d['redshift'].update(error=0.01, error_kind='bogus')
    assert 'redshift.error_kind' in post(d)['missing']
    # Q-10/F-47: convention knobs explicit; the colour-term cap rejected
    d = _good_decl(); del d['require_min_bands']
    assert 'require_min_bands' in post(d)['missing']
    d = _good_decl(); d['require_min_bands'] = 3          # >2 requires a written reason
    assert 'validity_notes' in post(d)['missing']
    d = _good_decl(); d['max_colour_term_mag'] = 0.2
    assert post(d)['code'] == 'TL_DECLARE_MISSING'
    # F-18: non-cosmological requires mu/d_L; low-z cosmology needs an explicit allow_low_z
    d = _good_decl(); d['distance'] = {'kind': 'measured'}
    assert 'distance.mu|d_L_Mpc' in post(d)['missing']
    d = _good_decl(); d['redshift']['value'] = 0.01
    assert 'distance.allow_low_z' in post(d)['missing']
    d['distance']['allow_low_z'] = True                   # passes validation after being allowed
    d['transient_id'] = 'NO_SUCH_TRANSIENT'               # ⇒ 404, proving zero disk writes and zero surface builds
    r = client.post('/api/tmplib/templates', json=d)
    assert r.status_code == 404
    # a value outside the vocabulary
    d = _good_decl(); d['rowset'] = 'both'
    assert 'rowset' in post(d)['missing']
    d = _good_decl(); d['null_system_policy'] = 'guess'
    assert 'null_system_policy' in post(d)['missing']
    d = _good_decl(); d['null_system_policy'] = 'declare'  # missing declarations
    assert 'declarations' in post(d)['missing']
    # a legal declaration but a nonexistent source ⇒ 404 (proving zero surface builds even after validation passes)
    r = client.post('/api/tmplib/templates',
                    json=_good_decl(transient_id='NO_SUCH_TRANSIENT'))
    assert r.status_code == 404
    assert calls == []                    # T-33: all of the above make zero engine calls


# API-5/7/12: surface build (a real run, tmp library root)

def test_build_products_and_library_entry(built):
    root, tid, body = built
    # products complete: manifest + frozen CSV + surface + QC sidecar
    assert (root / 'templates' / f'{tid}.yaml').is_file()
    assert (root / 'data' / 'raw' / f'{tid}.csv').is_file()
    assert (root / 'data' / 'surfaces' / f'{tid}.npz').is_file()
    assert (root / 'data' / 'surfaces' / f'{tid}.qc.json').is_file()
    # response: row ledger + QC (including the band_admission partition) + the measured in-domain rate (U-18/TXT-20)
    assert body['state'] == 'fresh'
    assert body['row_ledger']['total'] == 328
    assert isinstance(body['qc'], dict)
    assert 'excluded_bands' in body['qc'] and 'excluded_reasons' in body['qc']
    idom = body['in_domain']
    assert idom['total'] > 0 and 0 <= idom['answered'] <= idom['total']
    # the library.json entry: origin/recipe/the 7th-item fingerprint/row ledger/in-domain rate
    lib = json.loads((root / 'library.json').read_text())
    e = lib['templates'][tid]
    assert e['origin'] == 'catalog' and e['transient_id'] == 'EP250108a'
    assert e['extract']['rowset'] == 'raw'
    assert len(e['rows_sha256']) == 64 and len(e['csv_sha256']) == 64
    assert e['in_domain']['total'] == idom['total']
    assert 'history' not in lib                        # the lineage has been removed
    # once on disk the manifest passes the engine's self-check (included in write_manifest); the key mappings re-verified here
    import yaml
    m = yaml.safe_load((root / 'templates' / f'{tid}.yaml').read_text())
    assert m['schema'] == 'chromashift-template-1'
    assert m['photometry']['time']['frame'] == 'observer'
    assert m['reddening']['mw_removed'] is False        # rowset=raw
    assert m['stretch']['supported'] is False
    assert m['validity']['require_min_bands'] == 2
    assert 'max_colour_term_mag' not in m.get('validity', {})   # F-47


def test_build_id_conflict_409(built, tmp_env, client):
    _login(client)
    _, tid, _ = built
    r = client.post('/api/tmplib/templates', json=_good_decl(id=tid))
    assert r.status_code == 409
    assert r.get_json()['code'] == 'TL_TEMPLATE_CONFLICT'   # F-01: a duplicate id is an error


def test_rebuild_and_in_domain_endpoint(built, tmp_env, client):
    root, tid, _ = built
    _login(client)
    r = client.post(f'/api/tmplib/templates/{tid}/rebuild')   # API-7
    assert r.status_code == 200, r.get_data(as_text=True)[:400]
    b = r.get_json()
    assert b['code'] == 'TL_OK' and b['state'] == 'fresh'
    assert b['in_domain']['total'] > 0
    # API-12 exposes the cached values for reading
    _logout(client)
    r = client.get(f'/api/tmplib/in_domain/{tid}')
    assert r.status_code == 200
    ib = r.get_json()['in_domain']
    assert ib['total'] == b['in_domain']['total']
    assert ib['answered'] == b['in_domain']['answered']
    assert r.get_json()['definition']                     # the convention given along with the value (TXT-20)


def test_catalog_derived_rebuild_rebaselines_rows(built, tmp_env, client, monkeypatch):
    root, tid, _ = built
    _login(client)
    lib = paths.read_library(root)
    entry = lib['templates'][tid]
    original = {'origin': entry['origin'], 'rows_sha256': entry['rows_sha256']}
    entry.update(origin='catalog-derived', rows_sha256='0' * 64)
    paths.write_library(lib, root)
    live_hash = 'a' * 64
    monkeypatch.setattr('routes.tmplib._live_rows_hash',
                        lambda *_args: live_hash)
    try:
        r = client.post(f'/api/tmplib/templates/{tid}/rebuild')
        assert r.status_code == 200, r.get_data(as_text=True)[:400]
        assert r.get_json()['state'] == 'fresh'
        saved = paths.read_library(root)['templates'][tid]
        assert saved['rows_sha256'] == live_hash
        assert saved['stale_because']['catalog_rows'] is None
    finally:
        lib = paths.read_library(root)
        lib['templates'][tid].update(original)
        paths.write_library(lib, root)


# T-24: library-row drift ⇒ the 7th-item fingerprint gate + predict 409 (E-12)

def test_catalog_rows_drift_stales_predict(built, tmp_env, client):
    root, tid, _ = built
    _login(client)
    # first prove predictability while fresh (taking the surface's first band)
    lib = json.loads((root / 'library.json').read_text())
    band = sorted(lib['templates'][tid]['in_domain']['by_band'])[0]
    body = {'template_id': tid, 'band': band, 'z': 0.176, 'times_rest_days': [5.0]}
    r = client.post('/api/tmplib/predict', json=body)
    assert r.status_code == 200, r.get_data(as_text=True)[:400]

    # flipping one row to discard ⇒ the live library row set no longer equals the frozen fingerprint (CA-11)
    from app import get_session
    from sqlalchemy import text
    sess = get_session()
    try:
        row_id = sess.execute(text(
            "SELECT id FROM lightcurves WHERE transient_id='EP250108a'"
            " AND flux_density_unit='magnitude' AND discard IS FALSE"
            " ORDER BY id LIMIT 1")).scalar()
        assert row_id is not None
        sess.execute(text('UPDATE lightcurves SET discard = TRUE WHERE id = :i'),
                     {'i': row_id})
        sess.commit()
        try:
            r = client.post('/api/tmplib/predict', json=body)
            assert r.status_code == 409
            b = r.get_json()
            assert b['code'] == 'TL_STALE'
            assert 'rows-drifted' in r.get_data(as_text=True)   # the E-12 attribution
            # API-3 likewise lights up the catalog_rows axis
            d = client.get(f'/api/tmplib/templates/{tid}').get_json()
            assert d['stale_because']['catalog_rows']
        finally:
            sess.execute(text(
                'UPDATE lightcurves SET discard = FALSE WHERE id = :i'),
                {'i': row_id})
            sess.commit()
    finally:
        sess.close()
    # restored to fresh after changing back (the fingerprint gate accepts only equality)
    r = client.post('/api/tmplib/predict', json=body)
    assert r.status_code == 200


# T-45: the in-domain-rate attribution summation invariant (real-library migration values + a closed enumeration)

def test_in_domain_invariants_shipped():
    from tmplib.indomain import REASONS
    lib = paths.read_library(_ROOT)
    for tid, e in lib['templates'].items():
        idom = e.get('in_domain')
        assert idom, tid
        n = sum(b['n'] for b in idom['by_band'].values())
        ok = sum(b['ok'] for b in idom['by_band'].values())
        assert n == idom['total'] and ok == idom['answered'], tid
        for b in idom['by_band'].values():
            for reason in b['reasons']:
                assert reason in REASONS or reason.startswith('error:'), (tid, reason)
            assert sum(b['reasons'].values()) + b['ok'] == b['n']
    # the nine-template total and the engine-side convention of the same magnitude (01 §E.6: 97.5%)
    tot = sum(e['in_domain']['total'] for e in lib['templates'].values())
    ans = sum(e['in_domain']['answered'] for e in lib['templates'].values())
    assert ans / tot > 0.95


def test_in_domain_endpoint_shipped(client):  # the API-12 contract (the T-35 side)
    r = client.get('/api/tmplib/in_domain/at2017gfo')
    assert r.status_code == 200
    b = r.get_json()
    lib = paths.read_library(_ROOT)
    assert b['in_domain'] == lib['templates']['at2017gfo']['in_domain']  # equal key by key
    assert b['definition']
    assert client.get('/api/tmplib/in_domain/no-such').status_code == 404


# T-43: no automatic surface-build trio

def test_read_paths_leave_library_untouched(client):
    "after the cold-start read path the tmplibrary files' mtimes are unchanged (POS-3/T-43 ①)."
    def snapshot():
        out = {}
        for dirpath, _, files in os.walk(_ROOT):
            for f in files:
                p = os.path.join(dirpath, f)
                out[p] = os.stat(p).st_mtime_ns
        return out

    before = snapshot()
    client.get('/api/tmplib/config')
    client.get('/api/tmplib/guards')
    client.get('/api/tmplib/templates')
    client.get('/api/tmplib/templates/sn2006aj')
    client.get('/api/tmplib/in_domain/sn2006aj')
    _login(client)
    client.get('/api/tmplib/preview?transient_id=EP250108a')
    client.post('/api/tmplib/predict', json={
        'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
        'times_rest_days': [6.0]})
    assert snapshot() == before


def test_frontend_build_callsites_static():
    'T-43 ②: the frontend call sites for build/rebuild live only in click callbacks; no timers.'
    src = open(os.path.join(_FRONTEND, 'js', 'pages', 'tmplib.js'),
               encoding='utf-8').read()
    assert src.count('createTmplibTemplate(') == 1      # the sole trigger point U-17
    # two rebuild call sites: the single-row [Rebuild] and the S4 batch rebuild (both still click callbacks, no automatic trigger)
    assert src.count('rebuildTmplibTemplate(') == 2
    assert 'setInterval' not in src and 'setTimeout(() => _doBuild' not in src
    assert '_doBuild()' in src.split("t.id === 'tlBuild'")[1].split('}')[0]
    assert '_doBatchRebuild()' in src.split("t.id === 'tlBatchRebuild'")[1].split('}')[0]
    api = open(os.path.join(_FRONTEND, 'js', 'api.js'), encoding='utf-8').read()
    for name in ('getTmplibPreview', 'createTmplibTemplate', 'rebuildTmplibTemplate',
                 'deleteTmplibTemplate', 'getTmplibInDomain'):
        assert f'export const {name}' in api or f'export function {name}' in api \
            or f'export async function {name}' in api


def test_backend_no_background_build_static():
    'T-43 ③: no thread/timer surface builds in the backend; build_template lives only in surfaces.py.'
    tmplib_dir = os.path.join(_BACKEND, 'tmplib')
    for fname in os.listdir(tmplib_dir):
        if not fname.endswith('.py'):
            continue
        src = open(os.path.join(tmplib_dir, fname), encoding='utf-8').read()
        assert 'Thread(' not in src and 'threading.Timer' not in src, fname
        assert 'rebuild=True' not in src, fname          # A-3: the read path never contains it
        if fname != 'surfaces.py':
            assert '.build_template(' not in src, fname    # POS-3's sole call site
    routes = open(os.path.join(_BACKEND, 'routes', 'tmplib.py'),
                  encoding='utf-8').read()
    assert '.build_template(' not in routes
    assert 'Thread(' not in routes


# T-26: soft-delete/hard-delete semantics (placed last: consumes the built template)

@pytest.fixture(scope='module')
def admin_user(client):
    'a temporary admin (one row in the users table; removed again after the yield).'
    from app import get_session
    from models import User
    sess = get_session()
    try:
        sess.query(User).filter(User.username == 'p2-acc-admin').delete()
        u = User(username='p2-acc-admin', role='admin')
        u.set_password('p2-acc-pw')
        sess.add(u)
        sess.commit()
    finally:
        sess.close()
    yield 'p2-acc-admin'
    sess = get_session()
    try:
        sess.query(User).filter(User.username == 'p2-acc-admin').delete()
        sess.commit()
    finally:
        sess.close()


def test_delete_semantics(built, tmp_env, client, admin_user):
    root, tid, _ = built
    url = f'/api/tmplib/templates/{tid}'

    _logout(client)                                       # anonymous ⇒ 401
    assert client.delete(url).status_code == 401
    _login(client, role='user')                           # non-admin ⇒ 403
    assert client.delete(url).status_code == 403

    _login(client, role='admin', username=admin_user)
    # origin protection: factory shadow entries cannot be deleted (F-19)
    libp = root / 'library.json'
    lib = json.loads(libp.read_text())
    lib['templates']['p2-fake-shipped'] = {
        'origin': 'shipped', 'state': 'fresh', 'deleted': None,
        'stale_because': {'engine_inputs': [], 'catalog_rows': None,
                          'filter_vendor': None}}
    libp.write_text(json.dumps(lib, ensure_ascii=False, indent=1))
    r = client.delete('/api/tmplib/templates/p2-fake-shipped')
    assert r.status_code == 409
    assert r.get_json()['code'] == 'TL_ORIGIN_PROTECTED'

    # soft delete: the file moves to .trash and the index keeps a deleted marker
    r = client.delete(url)
    assert r.status_code == 200, r.get_data(as_text=True)[:400]
    b = r.get_json()
    assert b['mode'] == 'soft'
    assert not (root / 'templates' / f'{tid}.yaml').exists()
    trash = root / 'data' / '.trash' / b['trash']
    assert (trash / f'{tid}.yaml').is_file()
    lib = json.loads(libp.read_text())
    assert lib['templates'][tid]['deleted']['mode'] == 'soft'
    # soft-deleting an already soft-deleted entry ⇒ 409
    r = client.delete(url)
    assert r.status_code == 409
    assert r.get_json()['code'] == 'TL_ALREADY_DELETED'
    # hard delete: missing password 403; wrong password 403; correct password 200 with the entry gone and .trash emptied
    assert client.delete(f'{url}?hard=true').status_code == 403
    r = client.delete(url, json={'hard': True, 'password': 'wrong'})
    assert r.status_code == 403 and r.get_json()['code'] == 'TL_FORBIDDEN'
    r = client.delete(url, json={'hard': True, 'password': 'p2-acc-pw'})
    assert r.status_code == 200 and r.get_json()['mode'] == 'hard'
    lib = json.loads(libp.read_text())
    assert tid not in lib['templates']
    assert not list((root / 'data' / '.trash').glob(f'{tid}-*'))
    # after a hard delete the id can be recreated (F-01's conflict applies only to live entries)
    assert paths.valid_id(tid)
