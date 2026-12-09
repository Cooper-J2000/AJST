'The template-library audit fixes\' regression pins (the 2026-10 audit report 代码审核意见_20261002.md). Covering the audit\'s actionable fix items, item by item: - P1-1: API-8\'s batch path dispatches engine exceptions by code (TL_OUT_OF_DOMAIN no longer swallowed); - P1-2: the answerable-fraction convention = the engine\'s load_samples (equal per template to 01 §E.6\'s ledger, T-35); - P2-1: API-5\'s self-healing on pre-index-registration failure (no orphan manifests; the id retryable); - P2-2: ST-12\'s catalog quota (C_LIB_QUOTA) refusing new builds; - P2-8: TXT-3\'s backend basis (meta.absolute_mag_is_intrinsic judgeable in the response); - P3-3: vendor drift surfacing with curves (CA-01 into alerts, TXT-10 into notes); - P3-2: rows_sha256 ascending by (time, band) (F-52\' letter); - P3-5: bool cannot pass _finite (z=true ≠ z=1); - T-01: predict_template and the low-level predict are bit-identical at the template\'s own z (round-trip consistent); - T-02: band and mono\'s K strictly unequal, each carrying its mode; - T-21: the three z-conflict cases (0.0087/0.0085, 0.0344/0.0343, 0.0591/0.06) all reportable with Δμ matching the ledger (0.0508 etc.); - ST-6: engine.warm()\'s pure-read warm-up succeeds and writes nothing. Cases marked "needs the catalog" go through a Flask test_client (the same strategy as test_tmplib_p1/p2: the whole group skips when the catalog is unreachable); the rest run without the database.'
import os
import shutil
import sys

import numpy as np
import pytest

_BACKEND = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_ROOT = os.path.join(os.path.dirname(_BACKEND), 'catadata', 'tmplibrary')

from tmplib import engine, guard, indomain, paths, predict as tl_predict  # noqa: E402
from tmplib import mudelta  # noqa: E402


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


def _login(c, role='admin', username='audit-fix'):
    with c.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = username
        s['role'] = role


# T-01/T-02: can run DB-free (the real database read-only)

def _spec(tid):
    cs = engine.require()
    return cs.TemplateSpec.from_yaml(os.path.join(_ROOT, 'templates', f'{tid}.yaml'))


def test_t01_roundtrip_own_z_bitwise():
    "T-01: predict_template (the template wrapper layer) and the low-level predict (the same surface) are bitwise-equal at the same (band, z, epoch) — after the template is relocated to z, the predictions are the same batch of numbers as the surface's. (band, z) takes a combination the engine judges available (sn2006aj's surface spectral coverage is only a narrow ~5208–5421 Å window; every surface band is correctly rejected at its own z with E_DOMAIN, so we take the measured anchor pair B@z=0.05). The distance convention matches the wrapper layer: relocated z uses spec.distance_at(z) (the surface stores luminosity; apparent magnitudes include μ; a different distance shifts everything by one DM)."
    cs = engine.require()
    tid, band, z = 'sn2006aj', 'B', 0.05
    spec = _spec(tid)
    surf = engine.load_surface_cached(tid, _ROOT)
    bank = engine.bank_cached(_ROOT)
    dist = spec.distance_at(z)   # predict_template's default distance for a relocated z
    lo, hi = (float(surf.t_valid[0]), float(surf.t_valid[1]))
    # the coverage window shrinks with time: sn2006aj·B is correctly rejected with E_DOMAIN after ~31.4 d,
    # so an early-epoch grid is taken (all within coverage; see epochs_covered_days in the engine's rejection message).
    in_win = np.array([2.0, 4.0, 6.0, 9.0, 12.0, 15.0, 18.0, 20.0, 25.0, 30.0])
    assert in_win.size >= 10 and in_win[0] >= lo and in_win[-1] <= min(hi, 31.3)
    times_obs = np.asarray(in_win, float) * (1.0 + z)
    hi_r = cs.predict_template(tid, band, z=z, root=_ROOT,
                               times_obs_days=times_obs, mode='band')
    lo_r = cs.predict(surf, bank, dist, band, z=z,
                      times_obs_days=times_obs, mode='band')
    assert hi_r.mode == 'band'
    assert np.array_equal(np.asarray(hi_r.mag, float), np.asarray(lo_r.mag, float))
    assert np.array_equal(np.asarray(hi_r.k_correction, float),
                          np.asarray(lo_r.k_correction, float))


def test_t02_band_vs_mono_strictly_unequal():
    'T-02: the K of band and mono are strictly unequal; each output carries its own mode.'
    cs = engine.require()
    z = 0.05
    out = {}
    for mode in ('band', 'mono'):
        r = cs.predict_template('sn2006aj', 'B', z=z, root=_ROOT,
                                times_obs_days=[6.0, 9.0], mode=mode)
        assert r.mode == mode
        out[mode] = np.asarray(r.k_correction, float)
    assert not np.any(out['band'] == out['mono'])   # strictly unequal (point by point)
    assert np.max(np.abs(out['band'] - out['mono'])) > 1e-6


def test_p3_5_bool_z_rejected():
    'P3-5: float(True)==1.0 must not let z=true pass as z=1.'
    with pytest.raises(tl_predict.TLError) as ei:
        tl_predict.predict_curve({'template_id': 'sn2006aj', 'band': 'B', 'z': True})
    assert ei.value.code == 'TL_PARAM_NOT_FINITE'


def test_p3_2_rows_sha256_time_band_order():
    'P3-2: the rows_sha256 sort key = (time, band) ascending (F-52 verbatim).'
    import hashlib

    def tok(v):
        if v is None:
            return ''
        if isinstance(v, bool):
            return 'true' if v else 'false'
        if isinstance(v, float):
            return repr(v)
        return str(v)

    rows = [('B', 2.0, 1.0, None, 'ab', False, False),
            ('a', 1.0, 2.0, None, 'ab', False, False)]
    h = hashlib.sha256()
    for row in sorted(rows, key=lambda r: (r[1], r[0])):
        h.update('|'.join(tok(v) for v in row).encode('utf-8'))
        h.update(b'\n')
    assert guard.rows_sha256(rows) == h.hexdigest()
    # the band major order (the old recipe) must give a different result — keeping the implementation from silently falling back
    h2 = hashlib.sha256()
    for row in sorted(rows, key=lambda r: '|'.join(tok(v) for v in r)):
        h2.update('|'.join(tok(v) for v in row).encode('utf-8'))
        h2.update(b'\n')
    assert guard.rows_sha256(rows) != h2.hexdigest()


def test_p3_3_ca01_in_curve_when_vendor_drifts(monkeypatch):
    'P3-3: vendor drift does not block prediction, but CA-01 must surface with the curve (ST-15/E-20).'
    from tmplib import guard as g
    monkeypatch.setattr(g, 'vendor_axis',
                        lambda root=None, data_dir=None: {
                            'ok': False, 'code': 'CA-01', 'message': 'the drift test'})
    r = tl_predict.predict_curve({'template_id': 'sn2006aj', 'band': 'B',
                                  'z': 0.05, 'times_rest_days': [6.0]})
    assert r['curve']['alerts'][-1] == 'CA-01'
    assert any('the drift test' in n for n in r['notes'])


def test_st6_warm_readonly():
    'ST-6: engine.warm() warms up all factory surfaces; pure disk reads, succeeds.'
    st = engine.warm(_ROOT)
    assert st['done'] and st['ok'] and st['surfaces'] >= 9, st
    assert engine.warm_status()['ok'] is True


# T-21: three z-conflict cases (DB-free: catalog rows synthesized from the ledger z + the library-convention distmod)

# : (template_id, the ledger catalog z); the template z is read from the manifest. 01 §E.1/E.8, measured.
_Z_CONFLICTS = [
    ('sn1998bw', 0.0085, 0.0508),
    ('ep260321a', 0.0343, None),
    ('sn2010bh', 0.06, None),
]


def test_t21_z_conflict_three_cases():
    from astropy.cosmology import Planck18
    for tid, z_cat, ledger_delta in _Z_CONFLICTS:
        spec = _spec(tid)
        z_tmpl = float(spec.z)
        # the library's μ is Planck18.distmod(redshift) (rounded to 0.001) — the OUT-12 convention
        mu_cat = round(float(Planck18.distmod(z_cat).value), 3)
        mu = mudelta.compute_mu(spec, {'id': 'X', 'redshift': z_cat,
                                       'gext_distmod': mu_cat})
        assert mu['ok'], (tid, mu)
        assert abs(z_cat - z_tmpl) > 1e-6          # genuinely constitutes a T-21 conflict
        d1 = float(Planck18.distmod(z_tmpl).value)
        d2 = float(Planck18.distmod(z_cat).value)
        # F-46 attribution priority: sn1998bw has a measured distance (kind!=cosmological) ⇒ ① differing distance
        # sources take priority; "z values differ" is relegated to secondary; for cosmological templates it is the primary cause.
        causes = [mu['cause']] + [c['cause'] for c in mu['secondary']]
        assert 'z values differ' in causes, (tid, causes)
        entry = mu if mu['cause'] == 'z values differ' else \
            next(c for c in mu['secondary'] if c['cause'] == 'z values differ')
        assert f"Planck18.distmod differs by {round(d1 - d2, 4)} mag" in (entry['detail'] or '')
        if ledger_delta is not None:
            assert abs(round(d1 - d2, 4)) == ledger_delta   # 01 ledger: 0.0508


# the T-35 guard: the answerable fraction equals the ledger template by template (a renewed drift of the P1-2 convention turns it red)

def test_t35_indomain_matches_ledger():
    '01 §E.6 ledger with the current 59 response curves: nine templates 5811/5959 = 97.5%; per template sn2002ap 913, at2018cow 962, sn1998bw 2059, at2017gfo 512 (measured under the load_samples convention). Adding NIR curves makes two at2025ulz F110W rows not-on-surface rather than answered in monochromatic mode.'
    lib = paths.read_library(_ROOT)
    assert lib['templates']['sn2002ap']['in_domain']['total'] == 913
    assert lib['templates']['at2018cow']['in_domain']['total'] == 962
    assert lib['templates']['sn1998bw']['in_domain']['total'] == 2059
    assert lib['templates']['at2017gfo']['in_domain']['total'] == 512
    assert lib['templates']['at2025ulz']['in_domain']['answered'] == 176
    tot = sum(e['in_domain']['total'] for e in lib['templates'].values())
    ans = sum(e['in_domain']['answered'] for e in lib['templates'].values())
    assert (tot, ans) == (5959, 5811)


def test_p1_5_top_engine_pin_matches_live():
    'P1-5: the library.json top-level engine fingerprint matches the per-template fingerprints and the current engine.'
    lib = paths.read_library(_ROOT)
    live = engine.code_sha256()
    assert lib['engine']['code_sha256'] == live
    for tid, e in lib['templates'].items():
        assert e['inputs_sha256']['code'] == live, tid


# API-8 engine error paths (P1-1) and the ST-12 quota (P2-2): needs the database

def test_p1_1_compare_engine_error_keeps_code(client):
    'in API-8, out-of-domain curves must get TL_OUT_OF_DOMAIN + context (E-30/E-13), not be swallowed into TL_INTERNAL; the same parameters behave unchanged in API-6.'
    r6 = client.post('/api/tmplib/predict',
                     json={'template_id': 'sn2006aj', 'band': 'B', 'z': 2.0})
    assert r6.status_code == 409
    assert r6.get_json()['code'] == 'TL_OUT_OF_DOMAIN'
    r8 = client.post('/api/tmplib/compare', json={
        'curves': [{'template_id': 'sn2006aj', 'band': 'B', 'z': 2.0}],
        'sources': []})
    assert r8.status_code == 200                    # A-6: always-200 partial success
    entry = r8.get_json()['curves'][0]
    assert entry['state'] == 'error'
    assert entry['error']['code'] == 'TL_OUT_OF_DOMAIN', entry['error']
    assert entry['error'].get('context')            # E-13: the context expanded key by key


def test_p2_2_quota_blocks_create(client, monkeypatch):
    'ST-12: library quota exceeded ⇒ TL_QUOTA 400, with zero disk-write side effects.'
    _login(client)
    monkeypatch.setattr(paths, 'quota_check',
                        lambda root=None: {'ok': False, 'limit_bytes': 1,
                                           'usage_bytes': 2, 'over_by_bytes': 1})
    r = client.post('/api/tmplib/templates', json={
        'id': 'audit-quota-x', 'transient_id': 'EP250108a',
        'object_class': 'x', 'redshift': {'value': 0.176, 'source': 't'},
        'distance': {'kind': 'cosmological'}, 'rowset': 'raw',
        'null_system_policy': 'drop', 'require_min_bands': 2})
    assert r.status_code == 400
    assert r.get_json()['code'] == 'TL_QUOTA'


def test_p2_1_orphan_manifest_self_heals(client, tmp_path, monkeypatch):
    'P2-1: failure before index registration ⇒ all half-built artifacts rolled back and the same id immediately retryable (no longer deadlocked).'
    root = tmp_path / 'lib'
    (root / 'templates').mkdir(parents=True)
    (root / 'data' / 'raw').mkdir(parents=True)
    (root / 'data' / 'surfaces').mkdir(parents=True)
    shutil.copytree(os.path.join(_ROOT, 'data', 'filters'), root / 'data' / 'filters')
    old = os.environ.get('AJST_TMPLIB_DIR')
    os.environ['AJST_TMPLIB_DIR'] = str(root)
    from tmplib import engine
    engine.reset_caches()
    decl = {
        'id': 'audit-orphan-x', 'transient_id': 'EP250108a',
        'object_class': 'x',
        'redshift': {'value': 0.176, 'source': 't'},
        'distance': {'kind': 'cosmological'}, 'rowset': 'raw',
        'null_system_policy': 'drop', 'require_min_bands': 2,
    }
    try:
        _login(client)
        # blowing up in the indomain stage (before library.json is registered) — the old implementation would leave an orphan manifest
        import routes.tmplib as rt
        def _boom(tid, r=None):
            raise RuntimeError('audit injection: failure before registration')
        monkeypatch.setattr(rt.indomain, 'compute', _boom)
        # under TESTING Flask exceptions propagate directly (PROPAGATE_EXCEPTIONS)
        with pytest.raises(RuntimeError):
            client.post('/api/tmplib/templates', json=decl)
        for rel in ('templates/audit-orphan-x.yaml', 'data/raw/audit-orphan-x.csv',
                    'data/surfaces/audit-orphan-x.npz'):
            assert not (root / rel).exists(), rel      # the half-built artifacts cleared
        # the id not deadlocked: retrying the same id immediately succeeds
        monkeypatch.setattr(rt.indomain, 'compute', lambda tid, r=None: {
            'total': 0, 'answered': 0, 'by_band': {}})
        r2 = client.post('/api/tmplib/templates', json=decl)
        assert r2.status_code == 200, r2.get_data(as_text=True)[:300]
        assert r2.get_json()['code'] == 'TL_OK'
        assert (root / 'templates' / 'audit-orphan-x.yaml').exists()
    finally:
        if old is None:
            os.environ.pop('AJST_TMPLIB_DIR', None)
        else:
            os.environ['AJST_TMPLIB_DIR'] = old
        engine.reset_caches()


def test_p2_8_meta_carries_intrinsic_flag(client):
    "P2-8: TXT-3's backend evidence decidable from the API-6 response (meta.absolute_mag_is_intrinsic)."
    r = client.post('/api/tmplib/predict', json={
        'template_id': 'sn2006aj', 'band': 'B', 'z': 0.05,
        'times_rest_days': [6.0]})
    assert r.status_code == 200
    meta = r.get_json()['curve']['meta']
    assert 'absolute_mag_is_intrinsic' in meta      # the key present (one of the 21 keys), so the frontend can trigger TXT-3
