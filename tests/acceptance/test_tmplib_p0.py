"Template library × K-correction P0 acceptance: the API-1/API-13 contracts, the T-13 vendor axis, T-25 atomic writes, T-30 path-leak prevention. Degree of DB-freedom: cases marked ① do not connect to the database (they read only tmplibrary files and a tmp_path copy); HTTP contract cases go through the Flask test_client (create_app connects to the database for init_db; when unreachable the whole group skips — the same policy as test_l2_http.py). Discipline: do not modify the real catadata (T-13's vendor variants built only under tmp_path), write nothing into tmplibrary (library.json read-only), zero disk writes outside tmp_path."
import json
import os
import re
import shutil
import sys

import pytest

_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from tmplib import engine, guard, paths  # noqa: E402

_ROOT = paths.default_root()
_NO_ABS = re.compile(r'/home/|/Users/|/root/')   # T-30: responses must not leak absolute paths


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


# the pure-function layer (① DB-free)

def test_engine_available_and_deps():  # ①
    avail = engine.available(_ROOT)
    assert avail['ok'], avail['reasons']
    for mod, d in engine.deps().items():
        assert d['ok'], f"{mod} below the engine floor: {d}"


def test_code_sha256_matches_engine_recipe():  # ① — the C_ENGINE_PIN convention guard
    'the self-implemented code fingerprint must match the code entry of registry.input_hashes bit for bit, to keep us from silently pinning the wrong thing if the engine changes the _hash_tree recipe.'
    import chromashift
    from chromashift import registry
    spec = chromashift.TemplateSpec.from_yaml(
        _ROOT / 'templates' / 'sn2006aj.yaml')
    assert engine.code_sha256() == registry.input_hashes(spec, _ROOT)['code']


def test_id_rule():  # ①  —— C_ID_RE
    assert paths.valid_id('sn2006aj')
    assert paths.valid_id('a' * 48)
    for bad in ('Sn2006aj', '', '-x', 'a/b', '../etc', 'a' * 49, 'a b'):
        assert not paths.valid_id(bad), bad
    with pytest.raises(ValueError):
        paths.check_id('../escape')


def test_engine_axis_all_fresh():  # ① — the 9 factory surfaces match the in-library files
    ax = guard.engine_inputs_axis(_ROOT)
    assert ax['ok'] is True
    assert len(ax['templates']) == 9
    assert ax['code_only_templates'] == []


def test_engine_axis_detects_manifest_edit(tmp_path):  # ① — T-13's ① axis (copy-triggered)
    'copy the minimal library root to tmp_path and change one byte of the manifest ⇒ engine_inputs contains manifest.'
    lib = tmp_path / 'lib'
    (lib / 'data' / 'raw').mkdir(parents=True)
    (lib / 'data' / 'surfaces').mkdir(parents=True)
    shutil.copytree(_ROOT / 'data' / 'filters', lib / 'data' / 'filters')
    tid = 'sn2010bh'  # the minimal factory template (csv 4.5K)
    (lib / 'templates').mkdir()
    shutil.copy2(_ROOT / 'templates' / f'{tid}.yaml', lib / 'templates' / f'{tid}.yaml')
    shutil.copy2(_ROOT / 'data' / 'raw' / 'sn2010bh.csv', lib / 'data' / 'raw')
    for ext in ('.npz', '.qc.json'):
        shutil.copy2(_ROOT / 'data' / 'surfaces' / f'{tid}{ext}',
                     lib / 'data' / 'surfaces')
    ax = guard.engine_inputs_axis(lib)
    assert ax['ok'] is True, ax           # the copy first self-certifies freshness
    with open(lib / 'templates' / f'{tid}.yaml', 'a') as fh:
        fh.write('\n# touched by test\n')
    ax = guard.engine_inputs_axis(lib)
    assert ax['templates'][tid]['stale']
    assert 'manifest' in ax['templates'][tid]['reasons']


def test_vendor_axis_real_library():  # ① — T-13's ③ axis (a negative control; only the real files are read)
    ax = guard.vendor_axis(_ROOT)
    assert ax['ok'] is True, ax
    assert ax['recorded_source_sha256'] == ax['current_sha256']


def test_vendor_axis_detects_drift(tmp_path):  # ① — T-13/T-41: copy variants trigger CA-01
    'change the filters.json variant under tmp_path ⇒ CA-01 lights up; the real catadata untouched.'
    lib = tmp_path / 'lib'
    (lib / 'data').mkdir(parents=True)
    shutil.copytree(_ROOT / 'data' / 'filters', lib / 'data' / 'filters')
    data = tmp_path / 'catadata'
    data.mkdir()
    real = paths.default_root().parents[1] / 'catadata' / 'filters.json'
    shutil.copy2(real, data / 'filters.json')
    ax = guard.vendor_axis(lib, data_dir=data)
    assert ax['ok'] is True               # unchanged ⇒ consistent
    with open(data / 'filters.json', 'ab') as fh:
        fh.write(b' ')                    # one-byte drift
    ax = guard.vendor_axis(lib, data_dir=data)
    assert ax['ok'] is False
    assert ax['code'] == 'CA-01'
    assert ax['recorded_source_sha256'] != ax['current_sha256']


def test_catalog_rows_axis_after_p2_stamp():  # ① — F-52/F-19: the drift probes already registered by P2
    ax = guard.catalog_rows_axis(_ROOT)   # no provider ⇒ those with registered values deferred, never silently "ok"
    assert ax['ok'] is True
    assert len(ax['templates']) == 9
    probes = sorted(t for t, v in ax['templates'].items() if v['drift_probe'])
    assert probes == sorted(guard.CATALOG_DERIVED_IDS)
    for tid, t in ax['templates'].items():
        if t['drift_probe']:
            # the 4 catalog-derived ones: the P2 migration already registered live-library fingerprints per the raw+drop recipe
            assert t['status'] == 'deferred' and t['rows_sha256']
        else:
            # the other 5 factory templates have no recipe binding to this library and stay untracked
            assert t['status'] == 'untracked' and t['rows_sha256'] is None


def test_rows_sha256_entry_point():  # ① — the F-52 placeholder computation entry (a pure function, sort-stable)
    rows = [('B', 2.0, 19.0, 0.1, 'ab', False, False),
            ('B', 1.0, 18.5, 0.1, 'ab', False, False)]
    a = guard.rows_sha256(rows)
    b = guard.rows_sha256(list(reversed(rows)))
    assert a == b and len(a) == 64
    assert guard.rows_sha256(rows + [('B', 3.0, 19.5, None, None, False, False)]) != a


def test_library_json_schema_and_state():  # ① — the §4.1 schema contract
    lib = paths.read_library(_ROOT)
    assert lib['schema'] == 'ajst-tmplib-2'
    assert set(lib['engine']) >= {'version', 'code_sha256', 'cosmology'}
    assert lib['filters']['source_sha256']
    tpls = lib['templates']
    assert len(tpls) == 9
    derived = sorted(t for t, v in tpls.items() if v['origin'] == 'catalog-derived')
    assert derived == sorted(guard.CATALOG_DERIVED_IDS)   # F-19
    for t, v in tpls.items():
        assert v['state'] == 'fresh', t                   # state comes from an actual stale check
        assert v['stale_because'] == {'engine_inputs': [],
                                      'catalog_rows': None, 'filter_vendor': None}
        mu = v['mu']                                    # the Δμ block (§4.2): shipped not registered as None;
        if mu is not None:                              # after build/rebuild registered as a structured object (μ recomputation is
            assert {'engine', 'ok'} <= set(mu), t       # _post_build_entry's established responsibility)
            assert isinstance(mu.get('ok'), bool), t
        idom = v['in_domain']                           # the P2 migration written and verified in practice (F-45)
        assert idom['total'] > 0, t
        assert 0 <= idom['answered'] <= idom['total']
        n_sum = sum(b['n'] for b in idom['by_band'].values())      # the T-45 summation
        ok_sum = sum(b['ok'] for b in idom['by_band'].values())
        assert n_sum == idom['total'] and ok_sum == idom['answered']
        assert set(v['inputs_sha256']) == {
            'manifest', 'photometry', 'filter_index',
            'filter_curves', 'extinction', 'code'}
        assert v['deleted'] is None


def test_library_write_atomic_and_bak_recoverable(tmp_path):  # ①  —— T-25
    root = tmp_path / 'lib'
    v1 = {'schema': paths.SCHEMA_LIB, 'templates': {'a': {'v': 1}}}
    v2 = {'schema': paths.SCHEMA_LIB, 'templates': {'a': {'v': 2}}}
    paths.write_library(v1, root)
    paths.write_library(v2, root)
    # after success there are no tmp leftovers; .bak holds the complete previous generation
    assert not list(root.glob('library.json.tmp-*'))
    assert json.loads(paths.backup_path(root).read_text())['templates']['a']['v'] == 1
    # simulated mid-way failure: main file lost ⇒ restored from .bak
    paths.library_json_path(root).unlink()
    assert paths.restore_library_backup(root) is True
    assert paths.read_library(root)['templates']['a']['v'] == 1
    # a write with the wrong schema is rejected and produces no files
    n = len(list(root.iterdir()))
    with pytest.raises(ValueError):
        paths.write_library({'schema': 'bogus'}, root)
    assert len(list(root.iterdir())) == n


# the HTTP contract layer (test_client; skips when the database is unreachable)

def test_config_contract(client):
    r = client.get('/api/tmplib/config')
    assert r.status_code == 200
    assert _NO_ABS.search(r.get_data(as_text=True)) is None      # T-30
    body = r.get_json()
    assert body['code'] == 'TL_OK' and body['available'] is True
    assert body['backend'] == 'in-process'
    eng = body['engine']
    assert eng['name'] == 'chromashift' and eng['version']
    assert len(eng['code_sha256']) == 64                         # C_ENGINE_PIN
    assert eng['cosmology'] == 'Planck18'
    assert all(d['ok'] for d in body['deps'].values())
    enums = body['enums']
    assert enums['source'] == 'engine'
    assert 'line-scatter' in enums['z_error_kinds']
    assert 'cosmological' in enums['distance_kinds']
    assert 'ab' in enums['known_systems'] and 'vega' in enums['known_systems']
    lim = body['limits']
    assert lim['max_curves'] == 8 and lim['max_points'] == 512
    assert lim['low_z'] == pytest.approx(0.02)
    assert lim['max_colour_term_mag'] == pytest.approx(0.15)
    assert lim['mu_delta_alert'] == pytest.approx(               # T-46: thresholds not self-invented
        lim['max_colour_term_mag'])
    assert body['vendor']['ok'] is True
    assert body['library']['schema'] == 'ajst-tmplib-2'
    assert body['library']['templates_registered'] == 9
    caps = body['capabilities']                    # P1 enables predict; P2 enables build/admin; P3 enables compare
    assert caps['predict'] is True
    assert caps['build'] is True and caps['library_admin'] is True
    assert caps['compare'] is True
    assert '/api/tmplib/compare' in caps['endpoints']
    bank = body['bank_bands']                      # the data source of the band dropdown's second group
    assert bank and any(b['band'] == 'B' for b in bank)
    assert all('lambda_pivot_A' in b and 'mode' in b for b in bank)


def test_config_engine_unavailable_still_200(client, monkeypatch):
    'A-2: library root missing ⇒ 200 + an explicit TL_ENGINE_UNAVAILABLE code (the host never gives 501)'
    monkeypatch.setenv('AJST_TMPLIB_DIR', '/nonexistent-tmplib')
    try:
        r = client.get('/api/tmplib/config')
        assert r.status_code == 200
        body = r.get_json()
        assert body['available'] is False
        assert body['code'] == 'TL_ENGINE_UNAVAILABLE'
        assert body['engine'] is None
        codes = [x['code'] for x in body['unavailable_reasons']]
        assert 'root-missing' in codes
        assert _NO_ABS.search(r.get_data(as_text=True)) is None  # T-30 holds equally on the degraded path
    finally:
        monkeypatch.delenv('AJST_TMPLIB_DIR')


def test_guards_contract(client):
    r = client.get('/api/tmplib/guards')
    assert r.status_code == 200
    assert _NO_ABS.search(r.get_data(as_text=True)) is None      # T-30
    body = r.get_json()
    assert body['code'] == 'TL_OK'
    axes = body['axes']
    assert set(axes) == {'engine_inputs', 'catalog_rows', 'filter_vendor'}  # IA-13
    assert axes['engine_inputs']['ok'] is True
    assert len(axes['engine_inputs']['templates']) == 9
    assert axes['filter_vendor']['ok'] is True
    assert axes['catalog_rows']['ok'] is True
