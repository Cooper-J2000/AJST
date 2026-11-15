"Template library × K-correction P4 acceptance: the API-10 uncertainty budget (T-34/T-39/Q-7), the API-9 export (T-17 same-batch cross-comparison, T-40 header items all ticked, T-41 vendor drift not blocking export), the T-46 re-check, frontend static assertions. Degree of DB-freedom: the validate battery and the T-46 threshold assertions do not connect to the database; HTTP contracts go through the Flask test_client (create_app connects to the database; when unreachable the whole group skips — the same policy as P0–P3). Discipline: the DB read-only; write nothing into tmplibrary (T-41's copy built only under tmp_path, and only the copy's catadata filters.json changed); zero disk writes outside tmp_path."
import json
import os
import shutil
import sys
from urllib.parse import quote

import pytest

_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from tmplib import budget as tl_budget, engine, guard, paths, surfaces  # noqa: E402
from tmplib import predict as tl_predict  # noqa: E402

_ROOT = paths.default_root()

_CURVES = quote(json.dumps([{'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05}]))
_SOURCES = quote(json.dumps([{'transient_id': 'EP250108a'}]))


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


def _export(client, fmt, curves=_CURVES, sources=_SOURCES, extra=''):
    return client.get(f'/api/tmplib/export.{fmt}?curves={curves}'
                      f'&sources={sources}{extra}')


# API-10: the T-39 contract + F-34/35/36/37/39

def test_budget_contract_sn2006aj(client):  # T-39: the four items + per-band gains + warnings passed through
    r = client.post('/api/tmplib/budget',
                    json={'template_id': 'sn2006aj', 'band': 'B',
                          'z': 0.0331, 'n_draws': 3})
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert d['code'] == 'TL_OK'
    b = d['budget']
    # the four items always present (when n_draws≥3); the values are max mag
    for term in ('photometric', 'sed_residual', 'colour_term', 'distance'):
        assert b['terms_max_mag'][term] >= 0, term
    assert b['total_max_mag'] > 0 and b['dominant'] in b['terms_max_mag']
    assert b['n_draws'] == 3 and b['seed'] == tl_budget.DEFAULT_SEED
    assert d['z'] == pytest.approx(0.0331)
    # F-39: the "MC perturbs only the diagonal" warning must arrive verbatim
    assert any('cross_talk_mag_per_dex' in w for w in b['warnings'])
    # F-36: per-band gains + sources; the grey-out semantic flag (gain_from_unfold) present per band
    per_band = b['components']['photometric']['per_band']
    assert len(per_band) >= 5
    for band, g in per_band.items():
        assert 'gain_mag_per_dex' in g and 'gain_source' in g
        assert isinstance(g['gain_from_unfold'], bool)
    assert any(g['gain_source'] == 'unfold fit' for g in per_band.values())
    # F-37: the per-band sed_residual table
    assert len(b['components']['sed_residual']['all_bands_mag']) >= 5
    # F-35: distance in its own column (with describe; the dominant flag is a boolean)
    assert d['distance']['mag'] == pytest.approx(
        b['terms_max_mag']['distance'])
    assert d['distance']['describe']['kind'] == 'cosmological'
    assert isinstance(d['distance']['is_dominant'], bool)
    # surfaced: the default value and the bound written into provenance (UNVERIFIED-2 measured values, POS-6)
    prov = d['provenance']
    assert prov['host_n_draws_default'] == 32
    assert prov['host_max_draws'] == 200


def test_budget_t34_redshift_error_kind(client):
    'T-34: only line-precision/line-scatter enter the budget; unestablished does not.'
    r = client.post('/api/tmplib/budget',
                    json={'template_id': 'sn2006aj', 'band': 'B', 'n_draws': 0})
    d = r.get_json()
    # sn2006aj: z_err=0.0007 but error_kind=unestablished ⇒ not propagated into the distance item
    assert d['distance']['describe']['z_err'] is None
    # F-34: n_draws=0 ⇒ the photometric item absent rather than 0, and surfaced in notes
    assert 'photometric' not in d['budget']['terms_max_mag']
    assert any('absent' in n for n in d['notes'])
    r = client.post('/api/tmplib/budget',
                    json={'template_id': 'sn2010bh', 'band': 'B', 'n_draws': 0})
    d = r.get_json()
    # sn2010bh: z_err=0.0001 line-scatter ⇒ enters the distance item
    assert d['distance']['describe']['z_err'] == pytest.approx(0.0001)
    # with the redshift item included ⇒ the distance item strictly greater than the pure intrinsic-velocity floor (the 350 km/s item's separate value)
    import math as _m
    from chromashift.constants import DEFAULT_PECULIAR_V_KM_S, C_M_S
    floor = 5.0 / _m.log(10.0) * DEFAULT_PECULIAR_V_KM_S * 1e3 / (C_M_S * 0.0591)
    assert d['distance']['mag'] > floor


# API-10: the Q-7 battery + 429

def test_budget_validate_battery():  # pure functions: Q-7 tier by tier
    ok = {None: 32, 0: 0, 3: 3, 200: 200}
    for raw, want in ok.items():
        body = {'template_id': 'sn2006aj', 'band': 'B'}
        if raw is not None:
            body['n_draws'] = raw
        assert tl_budget.validate_request(body)['n_draws'] == want
    for bad in (1, 2, 201, -1, 2.5, '64', True):
        with pytest.raises(tl_predict.TLError) as ei:
            tl_budget.validate_request(
                {'template_id': 'sn2006aj', 'band': 'B', 'n_draws': bad})
        assert ei.value.http == 400, bad
    with pytest.raises(tl_predict.TLError):
        tl_budget.validate_request({'template_id': 'sn2006aj'})   # missing band
    with pytest.raises(tl_predict.TLError):
        tl_budget.validate_request({'template_id': 'Bad ID', 'band': 'B'})


def test_budget_quota_http(client):
    r = client.post('/api/tmplib/budget',
                    json={'template_id': 'sn2006aj', 'band': 'B', 'n_draws': 2})
    assert r.status_code == 400
    assert r.get_json()['code'] == 'TL_QUOTA'


def test_budget_busy_429(client):
    'ST-4: the same non-blocking semaphore as predict/surface build; when occupied, an immediate 429, no queuing.'
    assert surfaces.BUILD_SEM.acquire(blocking=False)
    try:
        r = client.post('/api/tmplib/budget',
                        json={'template_id': 'sn2006aj', 'band': 'B',
                              'n_draws': 3})
        assert r.status_code == 429
        assert r.get_json()['code'] == 'TL_BUSY'
    finally:
        surfaces.BUILD_SEM.release()


# API-9: the T-17 same-batch cross-comparison + T-40 header items all ticked

def _csv_val(cell):
    if cell == '':
        return None
    if cell in ('True', 'False'):
        return cell == 'True'
    try:
        return float(cell)
    except ValueError:
        return cell


def _norm(v):
    if v is None or isinstance(v, (bool, str)):
        return v
    return float(v)


def test_export_t17_csv_json_same_rows(client):
    'T-17: the CSV and the JSON are the same batch of numbers (cross-compared cell by cell after each is re-parsed).'
    r_csv = _export(client, 'csv')
    assert r_csv.status_code == 200
    assert r_csv.mimetype.startswith('text/csv')
    lines = r_csv.get_data(as_text=True).splitlines()
    header_idx = next(i for i, l in enumerate(lines) if not l.startswith('#'))
    columns = lines[header_idx].split(',')
    csv_rows = [l.split(',') for l in lines[header_idx + 1:] if l]

    r_json = _export(client, 'json')
    assert r_json.status_code == 200
    dj = r_json.get_json()
    assert dj['code'] == 'TL_OK' and dj['format'] == 'ajst-tmplib-export-1'
    assert dj['columns'] == columns                       # the column order is one contract (§4.3)
    assert len(dj['rows']) == len(csv_rows) > 0
    for jrow, crow in zip(dj['rows'], csv_rows):
        assert len(crow) == len(columns)
        for jv, cv in zip(jrow, crow):
            assert _csv_val(cv) == _norm(jv)
    # the comment header is the same batch too (F-56: the serialization layer produces no second convention)
    assert dj['comments'] == [l[2:] for l in lines[:header_idx]]


def test_export_t40_header_items(client):  # F-41' all items ticked ("N items" not allowed)
    r = _export(client, 'csv')
    lines = [l[2:] for l in r.get_data(as_text=True).splitlines()
             if l.startswith('# ')]
    tpl = [l for l in lines if l.startswith('curve[0]')]
    # CLI header template line 1: template/band/mode/z/stretch (item by item)
    assert any('template=sn2006aj' in l for l in tpl)
    assert any('band=B' in l for l in tpl)
    assert any('mode=' in l for l in tpl)
    assert any('z=0.05' in l for l in tpl)
    assert any('stretch=' in l for l in tpl)
    # CLI header template line 2: DM / peak / relocated (item by item)
    assert any(l.startswith('curve[0] DM=') for l in tpl)
    assert any('peak' in l and ' AB at t_obs=' in l for l in tpl)
    assert any('relocated=True' in l for l in tpl)   # z=0.05 ≠ the template z ⇒ relocated
    # F-41' six supplementary items (item by item)
    assert any(l.startswith('curve[0] transient_id=') for l in tpl)
    assert any('align=time_origin' in l and 'align_reference_epoch=' in l
               for l in tpl)
    assert any('mu_engine=' in l and 'mu_catalog=' in l and 'mu_delta=' in l
               and 'mu_cause=' in l for l in tpl)
    assert any('domain.state=' in l and 'reasons=' in l for l in tpl)
    assert any(l.startswith('curve[0] epoch_answered=') for l in tpl)
    # source curves (F-57': per-source time origin; F-06': upper-limit counts in their own column)
    src = [l for l in lines if 'transient_id=EP250108a' in l]
    assert src
    assert any('time_origin_kind=event-t0' in l for l in lines)
    assert any('counts detections=' in l and 'upper_limits=' in l
               and 'upper limits are listed separately and do not enter this table' in l for l in lines)
    # the template curves and the source curves form separate time_origin groups (sn2006aj's zeropoint is the first table row)
    assert any('time_origin_kind=table-first-row' in l for l in lines)


def test_export_quota_and_shape(client):
    nine = quote(json.dumps([{'transient_id': f'X{i}'} for i in range(9)]))
    r = client.get(f'/api/tmplib/export.csv?sources={nine}')
    assert r.status_code == 400 and r.get_json()['code'] == 'TL_QUOTA'
    r = client.get('/api/tmplib/export.csv?curves=%7Bbad')
    assert r.status_code == 400
    assert r.get_json()['code'] == 'TL_INCONSISTENT_ARGS'
    r = client.get('/api/tmplib/export.csv')
    assert r.status_code == 400                       # give at least one of curves/sources


# T-41: the vendor guard triggers CA-01 and the export path is not interrupted

def test_export_t41_vendor_drift_not_blocking(client, tmp_path, monkeypatch):
    'copy library + copy catadata: a one-byte drift in filters.json ⇒ CA-01 lights up, while export (including engine predictions) proceeds as usual — the vendor axis only reports, never blocks (ST-15).'
    lib = tmp_path / 'lib'
    (lib / 'data' / 'raw').mkdir(parents=True)
    (lib / 'data' / 'surfaces').mkdir(parents=True)
    shutil.copytree(_ROOT / 'data' / 'filters', lib / 'data' / 'filters')
    tid = 'sn2010bh'
    (lib / 'templates').mkdir()
    shutil.copy2(_ROOT / 'templates' / f'{tid}.yaml', lib / 'templates')
    shutil.copy2(_ROOT / 'data' / 'raw' / f'{tid}.csv', lib / 'data' / 'raw')
    for ext in ('.npz', '.qc.json'):
        shutil.copy2(_ROOT / 'data' / 'surfaces' / f'{tid}{ext}',
                     lib / 'data' / 'surfaces')
    data = tmp_path / 'catadata'
    data.mkdir()
    real = paths.default_root().parents[1] / 'catadata' / 'filters.json'
    shutil.copy2(real, data / 'filters.json')
    with open(data / 'filters.json', 'ab') as fh:
        fh.write(b' ')                                # one-byte drift (the real files untouched)

    monkeypatch.setenv('AJST_TMPLIB_DIR', str(lib))
    monkeypatch.setenv('AJST_DATA_DIR', str(data))
    engine.reset_caches()
    try:
        ax = guard.vendor_axis(lib, data_dir=data)    # the guard really lit up
        assert ax['ok'] is False and ax['code'] == 'CA-01'
        r = client.get('/api/tmplib/export.csv?curves='
                       + quote(json.dumps([{'template_id': tid, 'band': 'B'}])))
        assert r.status_code == 200                   # export not interrupted
        text = r.get_data(as_text=True)
        assert any(not l.startswith('#') and 'sn2010bh' not in l
                   for l in text.splitlines()[1:])    # there are data rows
        g = client.get('/api/tmplib/guards').get_json()
        assert g['axes']['filter_vendor']['ok'] is False
        assert g['axes']['filter_vendor']['code'] == 'CA-01'
    finally:
        monkeypatch.undo()
        engine.reset_caches()


# the T-46 re-check + the API-2 list + the capability surface

def test_t46_mu_delta_threshold_is_engine_owned(client):
    "T-46: the CA-13 threshold not self-invented — it must equal the engine build module's _MAX_COLOUR_TERM_MAG; a fork between the two places is a failure."
    from chromashift.build import _MAX_COLOUR_TERM_MAG
    lim = engine.limits()
    assert lim['mu_delta_alert'] == float(_MAX_COLOUR_TERM_MAG)
    assert lim['max_colour_term_mag'] == float(_MAX_COLOUR_TERM_MAG)
    body = client.get('/api/tmplib/config').get_json()
    assert body['limits']['mu_delta_alert'] == pytest.approx(
        float(_MAX_COLOUR_TERM_MAG))


def test_templates_list_and_capabilities(client):
    r = client.get('/api/tmplib/templates')
    body = r.get_json()
    assert 'history' not in body                       # the lineage has been removed
    assert isinstance(body.get('templates'), list)
    caps = client.get('/api/tmplib/config').get_json()['capabilities']
    assert caps['export'] is True and caps['budget'] is True
    assert '/api/tmplib/export.csv' in caps['endpoints']
    assert '/api/tmplib/export.json' in caps['endpoints']
    assert '/api/tmplib/budget' in caps['endpoints']


# frontend static assertions

_FRONTEND = os.path.join(os.path.dirname(_BACKEND), 'frontend', 'js')


def _read(*parts):
    with open(os.path.join(_FRONTEND, *parts), encoding='utf-8') as fh:
        return fh.read()


def test_p4_frontend_static():
    api = _read('api.js')
    assert 'budgetTmplib' in api and "'/tmplib/budget'" in api
    assert 'exportTmplib' in api and '/tmplib/export.' in api
    tpl = _read('pages', 'compare_template.js')
    for bid in ('tplExpCsv', 'tplExpJson', 'tplCopyImg'):
        assert bid in tpl
    cmpjs = _read('pages', 'compare.js')
    assert 'copyCompareChart' in cmpjs and 'ClipboardItem' in cmpjs
    page = _read('pages', 'tmplib.js')
    for fid in ('tlBatchRebuild', 'tlBudgetRun', 'tlBudgetDistOnly',
                'gain_from_unfold', '_doBatchRebuild'):
        assert fid in page
    # the budget panel must show F-36's grey-out semantics and F-39's warnings
    assert 'gain_source' in page and 'warnings' in page
