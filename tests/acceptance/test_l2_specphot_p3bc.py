'L2: specphot\'s **P3b/P3c closing acceptance** — voigt\'s two gate states + the line-side diagnostics\' three items (02 §9\'s P3b/P3c rows / F-39 / F-81 / F-85 / F-86 / T-22 / T-51 / W-32\' second half). The delivery form (this phase\'s ruling, registered in docs/TECHNICAL.md): the two prerequisites M-4 (the instrument R) and M-6 (the line table\'s frames and f values) are both unmet on in-catalog data ⇒ - voigt (F-39): the code in place, behind the gate — without R ⇒ E14 voigt_disabled_no_r (the frontend U-26 stays disabled + a tooltip citing the M-4 prerequisite); with R available (a test-synthetic R, not in-catalog data) ⇒ the numeric path reachable. - z_from_lines / frame_probe (F-81/F-85): the code in place, behind the gate — the M-6 review tables absent (registry.M6_LINE_TABLE / M6_FRAME_FEATURES = None, the in-catalog status quo) ⇒ 200 + null gate blocks (keys always present, F-94③\' none semantics); lambda_frame=\'unknown\' ⇒ E-14 (T-51). The numeric paths are driven by **in-test synthetic fixtures** (monkeypatching the registry\'s two keys) simulating the "M-6 verified" state — the fixtures are in-test synthetics, never forged catalog line tables. - sky_subtract (F-86): **truly unlocked** — depends only on the C_MASK_EMIS_TABLE constant and the spectrum data (not on M-6\'s line-table frames/f values, F-72②/U-31), with T-51\' last branch\'s two states both tested. T-22 (the original: without R, voigt is frontend-disabled and the backend returns E-14) — both halves tested, never skipped. T-51 (the original\'s four branches) — each branch fully tested under synthetic conventions, never skipped; a full re-run after the real M-6 re-verified line table lands is registered as a skip placeholder (test_t51_rerun_on_m6_reviewed_table). W-32\' second half: the identity (a single-on switch only grows the diagnostics sub-keys) and the frontend source-level scan (the M-6/U-31 badges and tooltips, U-26/U-31\'s steady states). Read-only tests (uploads never written to disk, no DB writes); the cache cleared per case (ST-3).'
import json
import math
import os
import sys

import numpy as np
import pytest

from app import create_app

import specphot
from specphot import registry as _reg

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FRONT_SPECPHOT = os.path.join(_REPO_ROOT, 'frontend', 'js', 'specphot')
sys.path.insert(0, os.path.join(_REPO_ROOT, 'backend'))

import wavconvert

C0 = 1e-14
SEED = 20260927

# the photometry request harness (anchored, a single custom band; the diagnostics block does not depend on photometric values)
_CC = {'band': 'test-p3bc', 'lam_aa': [5450.0, 6200.0, 6950.0],
       't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}


def _phot_body(spec, diag):
    return {'spectrum': spec, 'bands': ['test-p3bc'],
            'custom_curves': [dict(_CC)], 'weighting': 'photon',
            'anchor_rows': [{'band': 'test-p3bc', 'mag': 16.0,
                             'mag_system': 'AB', 'mag_err': 0.05,
                             'mjd': 60000.0}],
            'diagnostics': diag}



@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _json(resp):
    return json.loads(resp.get_data(as_text=True))


def _login(client, name='p3bc-tester'):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = name
        s['role'] = 'user'


def _clear_cache():
    with specphot._cache_lock:
        specphot._result_cache.clear()


def _post(client, body):
    _clear_cache()
    return client.post('/api/specphot/line', json=body)


# the synthetic-spectrum harness

def _emission_spec(mu=5007.0, amp=3e-15, sig=5.0, lo=4400.0, hi=5600.0,
                   step=1.0, seed=SEED, snr_factor=0.003, **meta):
    lam = np.arange(lo, hi + step / 2, step)
    rng = np.random.default_rng(seed)
    flux = C0 + amp * np.exp(-0.5 * ((lam - mu) / sig) ** 2)
    flux = flux * (1 + rng.normal(0, snr_factor, lam.size))
    m = {'z': 0.0}
    m.update(meta)
    return {'lam_aa': lam.tolist(), 'flux': flux.tolist(),
            'flux_err': (flux * snr_factor).tolist(), 'meta': m}


def _line_body(spec, lam_rest, kind='emission', **over):
    body = {'spectrum': spec,
            'line': {'species': 'Test', 'lambda_rest_aa': lam_rest,
                     'id_table': 'spec_lines.js#h'},
            'line_kind': kind, 'n_boot': 8, 'err_seed': 7,
            'mw': {'correct': False}}
    body.update(over)
    return body


# T-22: with no R, voigt is disabled in the frontend and the backend returns E-14 (F-39)

def test_t22_backend_voigt_without_r_e14(client):
    _login(client)
    spec = _emission_spec()
    r = _post(client, _line_body(spec, 5007.0, profile='voigt'))
    d = _json(r)
    assert r.status_code == 400 and d['code'] == 'bad_request_state'
    assert d['reason'] == 'voigt_disabled_no_r'
    assert 'F-39' in d['error'] and 'TXT-8' in d['error']
    # voigt in the vocabulary + a synthetic R (a fixture, not in-library data) ⇒ the numeric path is reachable (the unlocked state)
    spec_v = _emission_spec(lo=6300.0, hi=6700.0)
    lam = np.asarray(spec_v['lam_aa'])
    rng = np.random.default_rng(3)
    u = np.log(lam)
    from specphot import lines as LN
    prof = LN._voigt_profile(u - math.log(6500.0), 4e-4, 2e-4)
    fv = (C0 * (1 + 0.003 * rng.normal(0, 1, lam.size))
          + 3e-15 * prof)
    spec_v = {'lam_aa': lam.tolist(), 'flux': fv.tolist(),
              'flux_err': (abs(fv) * 0.003).tolist(), 'meta': {'z': 0.0}}
    r2 = _post(client, _line_body(spec_v, 6500.0, profile='voigt', R=5000.0))
    d2 = _json(r2)
    assert r2.status_code == 200, d2
    row = d2['lines'][0]
    assert row['model'] == 'voigt' and row['r_source'] == 'user'
    assert abs(row['lambda_obs_vac_aa'] - 6500.0) < 2.0
    assert {'A0', 'u00', 'w0', 'g0'} <= set(row['params'])


def test_t22_frontend_voigt_disabled_m4_tooltip():
    'the T-22 frontend half (source-level): U-26 renders voigt but disabled, with the tooltip stating the M-4 precondition (no instrument resolution R anywhere in the library) and the F-39 rejection semantics.'
    with open(os.path.join(FRONT_SPECPHOT, 'lines_ui.js'), encoding='utf-8') as f:
        ui = f.read()
    assert 'const PROFILES' in ui and 'voigt' not in \
        ui.split('const PROFILES', 1)[1].split(';', 1)[0]      # the option set has no voigt
    # rendered but disabled: since d6e887e it is a non-clickable sp-seg-item placeholder (not a radio input),
    # the title states "no instrument resolution R anywhere in the library ⇒ voigt disabled" (the M-4 numbering was stripped by b567e9e from
    # the visible text, semantics preserved); the F-39 rejection-semantics provenance comments remain in the source.
    i = ui.index('>voigt</span>')
    label = ui[max(0, i - 400):i]
    assert 'opacity' in label and 'voigt 禁用' in label
    assert 'F-39' in ui


# F-81 z_from_lines: the M-6 gate in both states + CA-36 (the API-2/3 photometry paths)

Z_TRUE = 0.031
_REST_LINES = [4861.33, 4958.91, 5006.84, 5875.60, 6562.80]


def _z_spec(z=Z_TRUE, meta_z=None, lo=4200.0, hi=7200.0, step=1.0, seed=SEED,
            noise=3e-16):
    'meta_z and the line-position z are separate: the CA-36 case = the line position at z while the z in use (meta) is elsewhere.'
    lam = np.arange(lo, hi + step / 2, step)
    rng = np.random.default_rng(seed)
    flux = np.full(lam.size, C0)
    for r in _REST_LINES:
        flux = flux + 5e-15 * np.exp(-0.5 * ((lam - r * (1 + z)) / 2.5) ** 2)
    flux = flux + rng.normal(0, noise, lam.size)
    return {'lam_aa': lam.tolist(), 'flux': flux.tolist(),
            'flux_err': None, 'meta': {'z': (z if meta_z is None else meta_z),
                                       'category': 'other',
                                       'mjd': 60000.0}}


def _m6_line_table():
    return [{'species': 'L%d' % i, 'lambda0_rest_aa': r, 'line_frame': 'vacuum',
             'f_source': 'synthetic-fixture'} for i, r in enumerate(_REST_LINES)]


def test_f81_gate_block_library_default(client):
    'the gated state (the current in-library state, M-6 not re-reviewed): 200 + a null gate block, keys always present; z is not rewritten (U-37/CA-36\'s "never rewrite automatically" holds in the gated state too).'
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_phot_body(_z_spec(), {'z_from_lines': True}))
    d = _json(r)
    assert r.status_code == 200, d.get('error')
    blk = d['diagnostics']['z_from_lines']
    assert blk['z_fit'] is None and blk['sigma_z'] is None
    assert blk['n_lines_used'] is None and blk['lines'] == []
    assert blk['verdict'] == 'disabled_line_frame_unverified'
    assert 'M-6' in blk['reason']
    assert d['meta']['z'] == Z_TRUE and d['frame']['x'] == 1.0 + Z_TRUE


def test_f81_numeric_with_synthetic_fixture(client, monkeypatch):
    'the numeric path (a synthetic fixture simulating the M-6 re-reviewed state, not a forged in-library line list): z_fit recovered and accepted line by line; CA-36: the z_used-vs-z_fit difference > C_Z_TOL ⇒ verdict + a CA-36 warning, and **z is not rewritten automatically**; matched lines < C_LINE_MATCH_MIN ⇒ z_fit=null (the first branch of T-51).'
    _login(client)
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_line_table())
    spec_bad = _z_spec(z=0.15, meta_z=0.0)     # line position at z=0.15, z in use = 0 (a contradictory spectrum)
    body = _phot_body(spec_bad, {'z_from_lines': True})
    _clear_cache()
    r = client.post('/api/specphot/photometry', json=body)
    d = _json(r)
    assert r.status_code == 200, d.get('error')
    blk = d['diagnostics']['z_from_lines']
    assert blk['verdict'] == 'ca36_mismatch' and blk['ca36']
    assert abs(blk['z_fit'] - 0.15) < 0.005          # inferring back the spectrum's true z
    assert blk['n_lines_used'] >= 3
    statuses = {r_['status'] for r_ in blk['lines']}
    assert 'accepted' in statuses
    assert any(w['code'] == 'CA-36' for w in d['warnings'])
    assert d['meta']['z'] == 0.0 and d['frame']['x'] == 1.0     # z is not rewritten
    # too few matched lines: a single-line line list ⇒ z_fit=null (the first branch of T-51)
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_line_table()[:1])
    _clear_cache()
    r2 = client.post('/api/specphot/photometry', json=body)
    blk2 = _json(r2)['diagnostics']['z_from_lines']
    assert blk2['verdict'] == 'too_few_lines' and blk2['z_fit'] is None
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)


def test_f81_frame_unknown_e14(client):
    "the second branch of T-51 (the z_from_lines half): lambda_frame='unknown' ⇒ E-14 lambda_frame_unknown (F-81②)."
    _login(client)
    spec = _z_spec()
    spec['meta']['lambda_frame'] = 'unknown'
    _clear_cache()
    r = client.post('/api/specphot/photometry',
                    json=_phot_body(spec, {'z_from_lines': True}))
    d = _json(r)
    assert r.status_code == 400 and d['reason'] == 'lambda_frame_unknown'


# F-85 frame_probe: the M-6 gate in both states + the air determination + inconclusive

_FEATURES = [{'name': 'OI5577', 'kind': 'emis', 'lambda_vac_aa': 5577.339},
             {'name': 'OI6300', 'kind': 'emis', 'lambda_vac_aa': 6300.304},
             {'name': 'O2B', 'kind': 'abs', 'lambda_vac_aa': 6871.0}]


def _frame_spec(frame='air', lo=5400.0, hi=7000.0, step=0.5, noise=0.5,
                seed=SEED):
    lam = np.arange(lo, hi + step / 2, step)
    flux = np.full(lam.size, 100.0)
    for ft in _FEATURES:
        c = (wavconvert.vacuum_to_air(ft['lambda_vac_aa'])
             if frame == 'air' else ft['lambda_vac_aa'])
        if ft['kind'] == 'emis':
            flux = flux + 20.0 * np.exp(-4 * math.log(2) * ((lam - c) / 2.0) ** 2)
        else:
            flux = flux - 30.0 * np.exp(-4 * math.log(2) * ((lam - c) / 4.0) ** 2)
    rng = np.random.default_rng(seed)
    flux = flux + rng.normal(0, noise, lam.size)
    return {'lam_aa': lam.tolist(), 'flux': flux.tolist(), 'flux_err': None,
            'meta': {'z': 0.0, 'category': 'other', 'mjd': 60000.0,
                     'lambda_frame': 'vacuum'}}    # uploads are assumed vacuum by default (CA-34)


def test_f85_gate_block_library_default(client):
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_phot_body(_frame_spec(), {'frame_probe': True}))
    d = _json(r)
    assert r.status_code == 200, d.get('error')
    blk = d['diagnostics']['frame_probe']
    assert blk['frame_suggestion'] == 'inconclusive'
    assert blk['n_support'] is None and blk['log_lik_ratio'] is None
    assert 'M-6' in blk['reason']
    assert 'not a default' in blk['note']


def test_f85_air_spectrum_suggests_air(client, monkeypatch):
    "the third branch of T-51: a synthetic **air-wavelength** spectrum (the upload processed as vacuum by default) ⇒ frame_suggestion='air' (the supporting point count and likelihood ratio present); lambda_frame is not rewritten automatically (F-79②/F-85; the response key stays vacuum). A low-S/N spectrum ⇒ inconclusive (silently passing as vacuum is forbidden, the fourth branch of T-51)."
    _login(client)
    monkeypatch.setattr(_reg, 'M6_FRAME_FEATURES', _FEATURES)
    body = _phot_body(_frame_spec(frame='air'), {'frame_probe': True})
    _clear_cache()
    r = client.post('/api/specphot/photometry', json=body)
    d = _json(r)
    assert r.status_code == 200, d.get('error')
    blk = d['diagnostics']['frame_probe']
    assert blk['frame_suggestion'] == 'air'
    assert blk['n_support'] >= 1 and blk['log_lik_ratio'] < 0     # negative ⇒ favors air
    assert d['lambda_frame'] == 'vacuum'              # goes only into diagnostics{}, no rewriting
    assert len(blk['features']) == len(_FEATURES)
    # low S/N ⇒ inconclusive
    _clear_cache()
    r2 = client.post('/api/specphot/photometry', json=dict(
        body, spectrum=_frame_spec(frame='air', noise=60.0)))
    blk2 = _json(r2)['diagnostics']['frame_probe']
    assert blk2['frame_suggestion'] == 'inconclusive' and blk2['n_support'] == 0
    monkeypatch.setattr(_reg, 'M6_FRAME_FEATURES', None)


def test_f85_frame_unknown_e14(client):
    "the second branch of T-51 (the frame_probe half): lambda_frame='unknown' ⇒ E-14."
    _login(client)
    spec = _frame_spec()
    spec['meta']['lambda_frame'] = 'unknown'
    _clear_cache()
    r = client.post('/api/specphot/photometry',
                    json=_phot_body(spec, {'frame_probe': True}))
    d = _json(r)
    assert r.status_code == 400 and d['reason'] == 'lambda_frame_unknown'


# F-86 sky_subtract (U-31, genuinely unlocked): the last branch of T-51 + the success branch

def test_f86_revert_no_skyline_ca37_not_in_budget(client):
    'the last branch of T-51: switching sky_subtract on for a synthetic spectrum with no sky lines ⇒ falls back to mask + CA-37 + not_in_budget including sky_subtraction (F-58/F-72②).'
    _login(client)
    spec = _emission_spec()
    r = _post(client, _line_body(spec, 5007.0, sky_handling='subtract'))
    d = _json(r)
    assert r.status_code == 200, d
    row = d['lines'][0]
    assert row['sky_handling'] == 'subtract'
    assert row['sky_subtracted'] is False
    assert row['sky_subtract']['reverted'] is True
    assert any(w['code'] == 'CA-37' and 'must not be described' in w['message']
               for w in row['warnings'])
    assert 'sky_subtraction' in row['not_in_budget']


def test_f86_effective_subtract_recovers_ew(client):
    'the success branch: the [O I] 5577 sky segment hit within the line window ⇒ joint linear subtraction takes effect (the RMS ratio drops, sky_subtracted=true, the subtracted segment leaves the mask, atmospheric bands unaffected), and EW recovery outperforms the mask.'
    _login(client)
    lam = np.arange(4900.0, 6200.0, 1.0)
    rng = np.random.default_rng(SEED)
    sci = 3e-15 * np.exp(-0.5 * ((lam - 5500.0) / 12.0) ** 2)
    sky = 8e-15 * np.exp(-4 * math.log(2) * ((lam - 5577.3) / 2.2) ** 2)
    flux = C0 + sci + sky + rng.normal(0, 2e-17, lam.size)
    spec = {'lam_aa': lam.tolist(), 'flux': flux.tolist(),
            'flux_err': (flux * 0.003).tolist(), 'meta': {'z': 0.0}}
    r1 = _post(client, _line_body(spec, 5500.0, sky_handling='subtract',
                                  window_halfwidth_aa=60, n_boot=1))
    d1 = _json(r1)
    assert r1.status_code == 200, d1
    row1 = d1['lines'][0]
    assert row1['sky_subtracted'] is True
    assert row1['sky_subtract']['rms_ratio'] < 0.7
    assert row1['sky_subtract']['n_sky_lines'] == 1
    kept = {s['reason'] for s in row1['excluded_segments']
            if 'sky emission' in s['reason']}
    r2 = _post(client, _line_body(spec, 5500.0, sky_handling='mask',
                                  window_halfwidth_aa=60, n_boot=1))
    row2 = _json(r2)['lines'][0]
    masked = {s['reason'] for s in row2['excluded_segments']
              if 'sky emission' in s['reason']}
    assert kept < masked                              # The subtracted segment leaves the mask
    assert abs(row1['ew_obs_aa'] - 9.02) < abs(row2['ew_obs_aa'] - 9.02) + 0.3
    assert abs(row1['lambda_obs_vac_aa'] - 5500.0) < 1.0
    assert 'sky_subtraction' in row1['not_in_budget']
    # the cache key distinguishes the two states (ST-3: sky_handling enters the key)
    assert row1['ew_obs_aa'] != row2['ew_obs_aa']


# the T-48/T-51 identity regression: enabling one alone only adds a diagnostics subkey; the main result unchanged

def _main_part(resp):
    return {k: v for k, v in resp.items() if k not in ('diagnostics', 'warnings')}


def test_t48_p3c_single_switch_identity(client):
    'W-32 second half (automatic closure): enabling z_from_lines/frame_probe alone ⇒ only a diagnostics subkey added; all other keys byte-identical (the gate block is a null block and enters no numeric path).'
    _login(client)
    spec = _z_spec()
    body = _phot_body(spec, {})
    _clear_cache()
    r0 = client.post('/api/specphot/photometry', json=body)
    base = _json(r0)
    assert base['diagnostics'] == {}
    for k in ('z_from_lines', 'frame_probe'):
        _clear_cache()
        r1 = client.post('/api/specphot/photometry',
                         json=dict(body, diagnostics={k: True}))
        d1 = _json(r1)
        assert json.dumps(_main_part(base), sort_keys=True) == \
            json.dumps(_main_part(d1), sort_keys=True), k
        assert list(d1['diagnostics'].keys()) == [k]


# W-32 second half: a source-level scan of the frontend

def test_w32_second_half_frontend_source_scan():
    with open(os.path.join(FRONT_SPECPHOT, 'workbench.js'), encoding='utf-8') as f:
        wb = f.read()
    for k in ('z_from_lines', 'frame_probe'):
        seg = wb.split(f"['{k}', 'M6',", 1)[1].split(']', 1)[0]
        # the tooltip states non-unlocking and its conditions (the review incomplete). The "Unlock condition: M-6 complete" phrasing
        # was changed to "not unlocked for now" when b567e9e stripped the numbering, semantically equivalent; the M-6/unlock-condition provenance anchor
        # the DIAG_META header comment (maintainer-facing, still required to be present).
        assert '暂不解锁' in seg and '复核' in seg, k
    head = wb.split('const DIAG_META', 1)[0]
    assert 'M-6' in head and '解锁条件' in head
    assert "['sky_subtract', 'U31'," in wb and 'S3' in \
        wb.split("['sky_subtract', 'U31',", 1)[1].split(']', 1)[0]  # pointer to the consumption sites
    badge = wb.split('const badge =', 1)[1].split(';', 1)[0]
    assert "'M6'" in badge and '待复核' in badge and '见 S3' in badge
    with open(os.path.join(FRONT_SPECPHOT, 'lines_ui.js'), encoding='utf-8') as f:
        ui = f.read()
    # U-31 subtract available (genuinely unlocked): an interactive radio (sp-lsky class) + F-86 subtraction
    # the description and the CA-37 failure-fallback semantics (numbering stripped by b567e9e, anchored to the current text)
    assert ui.count("class=\"sp-lsky\" value=\"subtract\"") == 1
    assert '[O I] 气辉线' in ui and '失败自动退回 mask' in ui
    # U-26 voigt disabled + the M-4 tooltip (the T-22 frontend half; the radio placeholder was changed to
    # a non-clickable span in d6e887e; the M-4 semantics = no instrument resolution R anywhere in the library ⇒ voigt disabled)
    assert '>voigt</span>' in ui and 'voigt 禁用' in ui


# the T-51 rerun on real M-6 data registered (skipped per the T-10/T-21 precedent)

@pytest.mark.skip(reason='all four branches of T-51 fully tested under the synthetic convention (this file + test_l1_specphot_p3b_voigt.py); the M-6 re-review line list required by the acceptance original (a registry re-review item, with line_frame/f_source registered entry by entry against NIST ASD) is not yet in place; the full rerun waits for M-6 to complete (F-38②, registered per the T-10/T-21 precedent)')
def test_t51_rerun_on_m6_reviewed_table():
    'the four branches of T-51 fully tested under the **synthetic convention** (this file + test_l1_specphot_p3b_voigt); but the acceptance original requires rerunning the full walkthrough on the M-6 re-review line list (the registry re-review item in place, line_frame and f_source registered entry by entry against NIST ASD) — before M-6 is complete this carries no criterion weight (F-38②); registered as skip per the T-10/T-21 precedent.'
    raise AssertionError('M-6 not completed')


# the F-94 key set: newly added bookkeeping keys always present (sky_subtract / not_in_budget / the depth convention)

def test_line_row_new_bookkeeping_keys(client):
    _login(client)
    spec = _emission_spec()
    r = _post(client, _line_body(spec, 5007.0))
    row = _json(r)['lines'][0]
    assert row['not_in_budget'] == ['wavecal', 'aperture', 'flux_calibration',
                                    'sky_subtraction']
    assert row['sky_subtract'] is None                # the mask path: the block present and always null
    assert row['depth_err_delta'] == 'analytic'
