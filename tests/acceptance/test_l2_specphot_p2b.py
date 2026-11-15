"L2: specphot P2 slice 2b — API-3 (POST /continuum) + the host extinction's three states + model calibration. Coverage (02 §3.8 / §3.3 / §5.2.2 / §4.2 / F-87…F-90): Q-13/Q-14/Q-15/Q-32/Q-33/Q-35: API-3's request-validation refusal family (400/501 explicit jsonify, never 500). F-87's three states: off (A_V≡0, n_par one fewer) / fit (A_V free + ebv_display display-only) / prescribe (ebv required, A_V pinned out of the free-parameter table, CA-43, n_par one fewer). T-55: A_V↔E(B−V) round-trip consistency: fit back-computes E(B−V) ⇒ prescribe backfills it ⇒ curve B's correction factor and the model's dust factor are point-wise reciprocals (relative deviation < 1e-9). The law×z full combination of 5×2=10 cases is **trimmed to 3** (smc's fixed-R_V linear law × z=0.5, mw's P92 wide domain × z=0 (the no-redshift observer-frame-equivalent branch), and mw_f99's parameterized R_V passed into the law × z=1.2) — the three law forms (fixed nominal/wide domain/parameterized) and the three z branches are fully covered. T-56: host_ext_basis's seven keys all required; rv_source's two values (lmc 3.16 vs 3.41, the host laws.py's measured values). T-57: derived artifacts write nothing: after the whole prescribe process, catadata/ and backend/'s file sets + mtimes and the DB's three tables' COUNT/max(id) unchanged item by item (the same snapshot convention as T-47). T-58: off/fit carrying ebv ⇒ only ebv_ignored=true echoed, everything else byte-identical; prescribe and fit's n_par differ by exactly 1 (the extinction factor appearing exactly once). §3.3's model row: photometry with mode='model' replaces the observed spectrum with the use_model model curve — a flat model (β=0, A=1 mJy) has the analytic solution f_mjy≡A, m_AB≡C_AB_MJY_ZERO; identical to direct mode's synthetic values for the same model-curve spectrum; effective when auto falls to model. No database writes; uploads never written to disk (carried by T-57's snapshot)."
import json
import os
import re
import sys

import numpy as np
import pytest

from app import create_app
from specphot import _result_cache, _cache_lock
from specphot.constants import C_AA_PER_S, C_AB_MJY_ZERO, C_HOST_EBV_MAX
from specphot.continuum import MODEL_SPECS, NU0_DEFAULT, av_ebv
from sedfit import laws as host_laws

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_REPO_ROOT, 'backend'))   # sedfit/specphot import convention


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _json(resp):
    return json.loads(resp.get_data(as_text=True))


def _login(client):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'p2b-tester'
        s['role'] = 'user'


def _clear_cache():
    with _cache_lock:
        _result_cache.clear()


# Synthetic spectrum: true-value power law + host dust (law/Av known), zero noise ⇒ the fit can be verified analytically
A_TRUE, BETA_TRUE, AV_TRUE = 1.0, 1.0, 0.8
Z_TRUE = 0.5
LAMS = [4000.0 + 67.8 * i for i in range(60)]                  # 60 px，3994–8062 Å


def _spec_body(law='smc', z=Z_TRUE, rv=None, with_err=True):
    'Fλ cgs upload array: Fν[mJy] = A·(ν/ν0)^-β·10^{-0.4·A_V·law(λ_rest)}.'
    lam = np.asarray(LAMS)
    nu = C_AA_PER_S / lam
    flam = A_TRUE * (nu / NU0_DEFAULT) ** (-BETA_TRUE)
    lam_rest = lam / (1.0 + z) if z else lam
    f_dust = host_laws.extinguish(nu, flam, z or None, law, AV_TRUE, rv=rv)
    flux = f_dust * 1e-26 * C_AA_PER_S / lam ** 2              # Fλ = Fν·c/λ²
    err = (flux * (0.02 + 0.0005 * (np.arange(lam.size) % 4))).tolist()
    meta = {'z': z}
    return {'lam_aa': LAMS, 'flux': flux.tolist(),
            'flux_err': err if with_err else None, 'meta': meta}


def _cont_body(spec, **over):
    body = {'spectrum': spec, 'models': ['pl', 'pl_dust'],
            'mw': {'correct': False}}
    body.update(over)
    return body


def _post_cont(client, body):
    r = client.post('/api/specphot/continuum', json=body)
    assert r.status_code == 200, _json(r)
    return _json(r)


# 1. Request-validation rejection family (Q-13/14/15/32/33/35 + Q-23)

def test_api3_validation_rejections(client):
    _login(client)
    spec = _spec_body()
    cases = [   # (body override, expected status, expected code/reason substring)
        ({'spectrum': None}, 400, 'source_ambiguous'),                   # Q-23 both missing
        ({'spectrum': spec, 'spectrum_id': 1}, 400, 'source_ambiguous'),  # Q-23 both given
        (_cont_body(spec, models='pl'), 400, 'Q-13'),
        (_cont_body(spec, models=[]), 400, 'Q-13'),
        (_cont_body(spec, models=['powerlaw_3seg']), 400, 'powerlaw_3seg'),
        (_cont_body(spec, models=['PowerLawDust']), 400, 'Q-13'),         # class name is not an alias
        (_cont_body(spec, law='cahloo'), 400, 'Q-14'),
        (_cont_body(spec, rv_free=True), 400, 'rv_free'),
        (_cont_body(spec, host_ext_mode='auto'), 400, 'host_ext_mode'),   # Q-32 closed set
        (_cont_body(spec, host_ext_mode='prescribe'), 400, 'ebv is required'),    # Q-32 no default
        (_cont_body(spec, host_ext_mode='prescribe', ebv=3.0), 400, 'C_HOST_EBV_MAX'),
        (_cont_body(spec, host_ext_mode='prescribe', ebv=-0.1), 400, 'host_ext_mode'),
        (_cont_body(spec, poly_order=0), 400, 'poly_order'),              # Q-15
        (_cont_body(spec, poly_order=8), 400, 'poly_order'),
        (_cont_body(spec, n_boot=0), 400, 'n_boot'),
        (_cont_body(spec, n_boot=1001), 400, 'n_boot'),                   # C_MAX_BOOT
        (_cont_body(spec, err_seed=1.5), 400, 'err_seed'),                # Q-35
        (_cont_body(spec, sigma_policy='nope'), 400, 'sigma_policy'),
        # From P2 slice 2c, factor=2 is admitted (the F-108 coaddition arithmetic lands, the original E-13 phase gate removed;
        # 5 outside the closed set is still E-14, with the positive case in test_l2_specphot_p2c.py)
        (_cont_body(spec, preprocess={'factor': 5}), 400, 'rebin_factor'),
        (_cont_body(spec, models=['pl'], z=-0.1), 400, 'z'),
    ]
    for over, status, needle in cases:
        body = dict(_cont_body(spec), **over) if over else _cont_body(spec)
        r = client.post('/api/specphot/continuum', json=body)
        assert r.status_code == status, (over, r.status_code, _json(r))
        d = _json(r)
        assert d['code'] in ('bad_request_state', 'feature_disabled'), d
        assert needle in json.dumps(d, ensure_ascii=False), (over, d)
        assert 'spec_phot_version' in d and isinstance(d['warnings'], list)   # A-5
    # The smc curve has no R_V parameter ⇒ any "third R_V" is rejected (F-64②, reason=rv_source)
    r = client.post('/api/specphot/continuum', json=_cont_body(spec, rv=3.3))
    assert r.status_code == 400 and _json(r).get('reason') == 'rv_source'
    # Not-logged-in guests can also use it (the 2026-10-05 read-only-computation opening): empty body ⇒ 400 parameter validation rather than 401
    with client.session_transaction() as s:
        s.clear()
    assert client.post('/api/specphot/continuum', json={}).status_code == 400
    _login(client)
    # The in-database spectrum does not exist ⇒ 404 spectrum_not_found (E-01)
    r = client.post('/api/specphot/continuum', json={'spectrum_id': 99999,
                                                     'models': ['pl']})
    assert r.status_code == 404 and _json(r)['code'] == 'spectrum_not_found'


def test_api3_too_few_pixels_after_masks(client):
    'Non-positive flux + fit region < 8 px after mask removal ⇒ E-04 band_unusable (the §3.8 window semantics).'
    _login(client)
    spec = _spec_body()
    spec['flux'] = [f if i < 6 else -abs(f) for i, f in enumerate(spec['flux'])]
    r = client.post('/api/specphot/continuum', json=_cont_body(spec, models=['pl']))
    assert r.status_code == 400 and _json(r)['code'] == 'band_unusable'


# 2. Three-state semantics + T-55 round-trip consistency + T-56/T-58

def _fit_mode(client, law, z, rv=None):
    'The fit state fits and returns (fit.response, pl_dust fit).'
    resp = _post_cont(client, _cont_body(_spec_body(law, z, rv), law=law, z=z))
    dust = next(f for f in resp['fits'] if f['model'] == 'pl_dust')
    return resp, dust


@pytest.mark.parametrize('law,z,rv', [('smc', 0.5, None), ('mw', 0.0, None),
                                      ('mw_f99', 1.2, 3.1)])
def test_t55_three_state_roundtrip_and_curve_b(client, law, z, rv):
    "T-55/F-87/F-90②: fit produces A_V ⇒ E(B−V) back-computed (display only) ⇒ prescribe back-fills ⇒ the A_V pinned value == the fitted value (1e-9), and curve B's correction factor and the model dust factor are point-by-point reciprocals of each other (|ratio_B·ratio_model − 1| < 1e-9: the same law on the same rest-frame wavelength axis, appearing exactly once and in opposite directions). law×z trimmed to 3 cases (see the module docstring)."
    _login(client)
    _clear_cache()
    resp_fit, dust = _fit_mode(client, law, z, rv)
    # fit state: A_V free (n_par=3), the fitted value recovers the true value; ebv_display is display only (F-90)
    assert dust['n_par'] == 3 and 'Av' in dust['params']
    assert dust['params']['Av'] == pytest.approx(AV_TRUE, abs=1e-6)
    assert dust['params']['beta'] == pytest.approx(BETA_TRUE, abs=1e-6)
    assert dust['ebv_ignored'] is False
    assert dust['ebv_display'] == pytest.approx(av_ebv(av=AV_TRUE, rv=dust['host_ext_basis']['rv']),
                                                rel=1e-9)
    basis = dust['host_ext_basis']
    assert set(basis) == {'law', 'rv', 'rv_source', 'rv_source_note', 'screen_z',
                          'lam_axis', 'form'}                        # The T-56 seven keys
    assert basis['law'] == law and basis['screen_z'] == z
    assert basis['form'] == 'A_V = R_V·E(B−V)；A_λ = A_V·[A(λ)/A(V)]'
    # prescribe back-fill: A_V pinned == the fitted value; n_par one fewer (T-58/F-87a); CA-43 present
    ebv_back = av_ebv(av=dust['params']['Av'], rv=basis['rv'])
    resp_pr = _post_cont(client, _cont_body(_spec_body(law, z, rv), law=law, z=z,
                                            models=['pl_dust'],
                                            host_ext_mode='prescribe', ebv=ebv_back))
    pr = next(f for f in resp_pr['fits'] if f['model'] == 'pl_dust')
    assert resp_pr['av_prescribed'] == pytest.approx(dust['params']['Av'],
                                                     rel=1e-9, abs=1e-12)
    assert resp_pr['ebv_used'] == pytest.approx(ebv_back, rel=1e-12)
    # A_V leaves the free-parameter table (F-87e): n_par one fewer, no Av in the uncertainty-inference table; in params it appears as
    # a fixed-value echo (the pinned value present as-is, the T-58 "extinction factor appears exactly once")
    assert pr['n_par'] == dust['n_par'] - 1
    assert pr['params']['Av'] == pytest.approx(resp_pr['av_prescribed'], rel=1e-12)
    assert 'Av' not in pr['err_low'] and 'Av' not in pr['sigma_theta']
    assert pr['ebv_display'] is None and pr['ebv_display_err'] is None   # §3.9.3.1 + CA-43
    assert any(w['code'] == 'CA-43' for w in resp_pr['warnings'])
    # Curve B is a pure derived product (F-89/T-57): depth=1, not exported, and its point-by-point correction factor is the reciprocal of the model dust factor
    dr = resp_pr['de_reddened']
    assert dr['derivation_depth'] == 1 and dr['exported'] is False
    assert dr['n_points'] == len(LAMS) and dr['txt22']
    lam_obs = np.asarray(dr['lam_obs_vac_aa'])
    assert dr['curve_hash'] and re.fullmatch(r'[0-9a-f]{12}', dr['curve_hash'])
    ratio_b = np.asarray(dr['flux_after']) / np.asarray(dr['flux_before'])
    nu = C_AA_PER_S / lam_obs
    cfg = {'nu0': NU0_DEFAULT, 'z': z, 'law': law, 'rv': pr['host_ext_basis']['rv']}
    th = dict(pr['params'])
    f_dust = MODEL_SPECS['pl_dust']['fnu'](th, nu, cfg)               # Dust-bearing model (mJy)
    th_nodust = {**th, 'Av': 0.0}
    f_nodust = MODEL_SPECS['pl']['fnu'](th_nodust, nu, cfg)           # Same parameters de-dusted
    ratio_model = f_dust / f_nodust                                   # = 10^{-0.4·A_V·law}
    assert np.max(np.abs(ratio_b * ratio_model - 1.0)) < 1e-9         # T-55 point-by-point <1e-9


def test_t56_rv_source_both_values(client):
    'T-56③: the nominal/intrinsic two baselines of the same law (lmc) must be distinguishable and take the measured values of the host laws.py (3.16 vs 3.41, F-88③); rv_source_note states the baseline provenance.'
    _login(client)
    _clear_cache()
    assert host_laws._NOMINAL_RV['lmc'] == 3.16 and host_laws._INTRINSIC_RV['lmc'] == 3.41
    r_nom = _post_cont(client, _cont_body(_spec_body('lmc'), law='lmc',
                                          models=['pl'], rv_source='nominal'))
    r_int = _post_cont(client, _cont_body(_spec_body('lmc'), law='lmc',
                                          models=['pl'], rv_source='intrinsic'))
    b_nom = r_nom['fits'][0]['host_ext_basis']
    b_int = r_int['fits'][0]['host_ext_basis']
    assert (r_nom['rv'], b_nom['rv_source']) == (3.16, 'nominal')
    assert (r_int['rv'], b_int['rv_source']) == (3.41, 'intrinsic')
    assert '_NOMINAL_RV' in b_nom['rv_source_note'] \
        and '_INTRINSIC_RV' in b_int['rv_source_note']
    assert 'intrinsic' in json.dumps(b_int, ensure_ascii=False)
    # Duplicate alias de-duplication (implementation discretion): 7 duplicated 'pl' ⇒ a single-model request rather than a rejection
    d = _post_cont(client, _cont_body(_spec_body(), models=['pl'] * 7))
    assert d['models_requested'] == ['pl']


def test_t58_off_fit_ebv_ignored_byte_identical(client):
    'T-58③/Q-32: off (and fit) carrying ebv ⇒ ignored and ebv_ignored=true echoed, with all other keys byte-identical to the response without ebv (two independent computations after clearing the cache).'
    _login(client)
    spec = _spec_body()
    for mode in ('off', 'fit'):
        _clear_cache()
        kw = dict(models=['pl'], host_ext_mode=mode)
        r_with = _post_cont(client, _cont_body(spec, ebv=0.5, **kw))
        r_wo = _post_cont(client, _cont_body(spec, **kw))
        assert r_with['ebv_ignored'] is True and r_wo['ebv_ignored'] is False
        assert r_with['ebv_used'] is None and r_wo['ebv_used'] is None

        def _strip(d):
            d = json.loads(json.dumps(d))
            d.pop('ebv_ignored')
            for f in d.get('fits', []):
                f.pop('ebv_ignored', None)
            return d
        assert json.dumps(_strip(r_with), sort_keys=True) \
            == json.dumps(_strip(r_wo), sort_keys=True), mode


def test_f87_off_state_dust_free(client):
    'F-87①: the A_V≡0 pinned branch of off-state pl_dust — it does not enter the free-parameter table and is permanently equivalent to pl, and curve B does not appear (depth=0); the CA-43(off) written reason is present.'
    _login(client)
    _clear_cache()
    resp = _post_cont(client, _cont_body(_spec_body(), host_ext_mode='off'))
    off = next(f for f in resp['fits'] if f['model'] == 'pl_dust')
    pl = next(f for f in resp['fits'] if f['model'] == 'pl')
    assert off['n_par'] == pl['n_par'] == 2
    assert off['params']['Av'] == 0.0 and off['host_ext_basis'] is None
    assert resp['de_reddened']['derivation_depth'] == 0
    assert resp['de_reddened']['n_points'] == 0
    assert any(w['code'] == 'CA-43' and w.get('reason') == 'host_off'
               for w in resp['warnings'])


# 3. T-57: zero writes for derived products (the same snapshot convention as T-47)

def _dsn():
    for var in ('AJST_TEST_DATABASE_URL', 'DATABASE_URL'):
        v = os.environ.get(var)
        if v:
            return re.sub(r'^postgresql\+\w+://', 'postgresql://', v)
    from config import DB_URL
    return re.sub(r'^postgresql\+\w+://', 'postgresql://', DB_URL)


def _db_snapshot():
    import psycopg2
    cn = psycopg2.connect(_dsn(), connect_timeout=5)
    try:
        cn.set_session(readonly=True, autocommit=False)
        with cn.cursor() as c:
            c.execute("SET statement_timeout = '10s'")
            out = {}
            for t in ('spectra', 'filters', 'lightcurves'):
                c.execute(f'SELECT COUNT(*), COALESCE(MAX(id)::text, \'\') FROM {t}')
                out[t] = tuple(c.fetchone())
        cn.rollback()
        return out
    finally:
        cn.close()


def _fs_snapshot(root):
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            snap[os.path.relpath(p, root)] = os.stat(p).st_mtime_ns
    return snap


def test_t57_derived_curve_zero_write(client):
    'T-57 (F-89③): after the whole prescribe + curve B process, the file sets and mtimes of catadata/ and backend/ and the row counts and max(id) of the three DB tables are unchanged item by item; the response carries no spectrum arrays and there is no sub-spectrum file.'
    _login(client)
    cat = os.path.join(_REPO_ROOT, 'catadata')
    bak = os.path.join(_REPO_ROOT, 'backend')
    fs0 = (_fs_snapshot(cat), _fs_snapshot(bak))
    db0 = _db_snapshot()
    spec = _spec_body()
    resp = _post_cont(client, _cont_body(spec, host_ext_mode='prescribe', ebv=0.5))
    assert resp['de_reddened']['exported'] is False
    assert 'lam_aa' not in json.dumps(resp)          # The response carries no spectrum arrays
    assert (_fs_snapshot(cat), _fs_snapshot(bak)) == fs0, 'The file side changed'
    assert _db_snapshot() == db0, 'DB row counts or max(id) changed'


# 4. §3.3 model row: the real implementation of photometry's model calibration

CC = {'band': 'test-custom-r', 'lam_aa': [3990.0, 4045.0, 4100.0],
      't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}
LAMS_M = [3900.0 + 10.0 * i for i in range(100)]


def _model_spectrum():
    'The observed spectrum = a sampling of the model curve itself (β=0 flat Fν, A=1 mJy): Fλ = 1e-26·c/λ².'
    lam = np.asarray(LAMS_M)
    flux = 1.0e-26 * C_AA_PER_S / lam ** 2
    return {'lam_aa': LAMS_M, 'flux': flux.tolist(),
            'flux_err': (flux * 0.02).tolist(), 'meta': {}}


def _um_body(client, mode, meta_extra=None, **over):
    # Run S2 once first (the same spectrum array ⇒ the same spec_hash/mask_hash/preprocess_hash, Q-9/Q-34)
    spec = _model_spectrum()
    cont = _post_cont(client, _cont_body(spec, models=['pl']))
    um = {'mask_hash': cont['mask_hash'],
          'preprocess_hash': cont['preprocess']['preprocess_hash'],
          'frame': 'obs', 'flux_transform_applied': 'none', 'comparable': True,
          'model': 'pl', 'params': {'A': 1.0, 'beta': 0.0},
          'nu0': NU0_DEFAULT, 'law': 'smc', 'rv': 3.1, 'z': None}
    body = {'spectrum': spec, 'bands': ['test-custom-r'], 'custom_curves': [CC],
            'mode': mode, 'use_model': um, 'weighting': 'photon',
            'mw': {'correct': False}}
    body.update(over)
    return body


def test_model_calibration_analytic_flat_model(client):
    "§3.3 model row: the model spectrum replaces the observed spectrum. β=0 ⇒ Fν is constantly A=1 mJy, with the analytic solution f_mjy≡1 and m_AB≡C_AB_MJY_ZERO; identical to direct's synthetic values for the same curve spectrum; the σ family is emitted as null (S2 parameter error propagation is not in this cycle, TXT-23/CA-15)."
    _login(client)
    _clear_cache()
    d = _json(client.post('/api/specphot/photometry', json=_um_body(client, 'model')))
    assert d['mode_requested'] == 'model' and d['mode_effective'] == 'model'
    row = d['results'][0]
    assert row['band'] == 'test-custom-r' and row['extrapolated'] is False
    assert row['f_mjy'] == pytest.approx(1.0, rel=1e-9)          # Flat-Fν analytic solution
    assert row['mag'] == pytest.approx(C_AB_MJY_ZERO, abs=1e-9)  # 16.4 − 2.5log10(1)
    assert row['mag_err_stat'] is None and row['f_err_mjy'] is None
    assert d['results'][0]['err_source']['mag_err_stat'] == 'none'
    assert any(w['code'] == 'CA-15' and w.get('reason') == 'model_mode_no_pixel_sigma'
               for w in row['warnings'])
    # Identical to direct for the same model curve spectrum (the model spectrum = a sampling of the observed spectrum ⇒ the same integral)
    spec = _model_spectrum()
    spec['meta'] = {'flux_unit': 'erg/s/cm^2/Angstrom'}
    direct_body = {'spectrum': spec, 'bands': ['test-custom-r'],
                   'custom_curves': [CC], 'mode': 'direct',
                   'mw': {'correct': False}}
    d2 = _json(client.post('/api/specphot/photometry', json=direct_body))
    assert d2['mode_effective'] == 'direct'
    assert d2['results'][0]['mag'] == pytest.approx(row['mag'], abs=1e-9)
    assert d2['results'][0]['f_mjy'] == pytest.approx(row['f_mjy'], rel=1e-9)


def test_model_calibration_auto_falls_through_to_model(client):
    "§3.3 auto row: direct (non-absolute) → anchored (no anchors) → model (use_model present) land in that order, with mode_effective='model' and results matching the explicit model."
    _login(client)
    _clear_cache()
    d = _json(client.post('/api/specphot/photometry', json=_um_body(client, 'auto')))
    assert d['mode_requested'] == 'auto' and d['mode_effective'] == 'model'
    assert d['results'][0]['f_mjy'] == pytest.approx(1.0, rel=1e-9)


def test_model_calibration_gates(client):
    "The server-side half of F-91⑦/Q-9: mode='model' without use_model ⇒ 501 phase='P2'; use_model.comparable=false ⇒ E-14 fit_not_comparable; mask_hash mismatch ⇒ E-14 mask_mismatch; model not in the registry alias set ⇒ E-14."
    _login(client)
    _clear_cache()
    spec = _model_spectrum()
    # The model path without use_model stays 501 (phase='P2')
    r = client.post('/api/specphot/photometry',
                    json={'spectrum': spec, 'bands': ['test-custom-r'],
                          'custom_curves': [CC], 'mode': 'model'})
    d = _json(r)
    assert r.status_code == 501 and d['code'] == 'feature_disabled' and d['phase'] == 'P2'
    # comparable=false (S2-side CA-44) must not be consumed
    body = _um_body(client, 'model')
    body['use_model']['comparable'] = False
    r = client.post('/api/specphot/photometry', json=body)
    assert r.status_code == 400 and _json(r).get('reason') == 'fit_not_comparable'
    # mask_hash disagrees with this run's mask
    body = _um_body(client, 'model')
    body['use_model']['mask_hash'] = '0' * 12
    r = client.post('/api/specphot/photometry', json=body)
    assert r.status_code == 400 and _json(r).get('reason') == 'mask_mismatch'
    # poly cannot be consumed by S1 (the Chebyshev basis depends on the fit-window definition)
    body = _um_body(client, 'model')
    body['use_model']['model'] = 'poly'
    body['use_model']['params'] = {'c0': 1.0}
    r = client.post('/api/specphot/photometry', json=body)
    assert r.status_code == 400 and _json(r).get('reason') == 'model_unsupported'
