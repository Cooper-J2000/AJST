'L2: specphot\'s **P3d closing acceptance** — damping wings and absorber systems (02b §3.13 / §9\'s P3d row / F-98…F-105 / U-48 / §7.9 / T-69…T-74 / W-35). The delivery form (this phase\'s ruling, registered in docs/TECHNICAL.md): the prerequisites M-4 (the instrument R) and M-6 (the line table\'s frames and f values) are both unmet in the catalog ⇒ the whole family is an optional family: the code in place + gated behind U-48\'s three switches — - All three switches off ⇒ API-4\'s numbers and existing keys are byte-identical to the P3c baseline (T-72①; this family\'s always-present absorber_systems/forest_stats/forest_stats_reasons + cross_link_gate four keys belong to the criteria, not the comparison domain). - M-6 missing ⇒ identification/wing fitting always emit gate cells (value keys null + a written reason; F-98① keeps no separate Lyα constant in this module ⇒ the rest-frame Lyα has no input source); z explicit ⇒ the user_z route\'s downgrade (§3.9.3.1\' z_abs row\'s original semantics); F-102\' forest_stats closed-set empty outputs depend on no prerequisite ⇒ **a real implementation**. - The numeric paths are driven by **in-test synthetic fixtures** (monkeypatching registry.M6_LINE_TABLE + synthetic damping-wing spectra) — the fixtures are in-test synthetics, never forged catalog line tables. - CA-45\' trigger pathway: family A\'s continuum = "the currently selected model" (supplied by cont_a_override or self-fitted then frozen by this module); API-4 has no S2 model supply ⇒ the two families are same-sourced by default and CA-45 can only be accepted via the injection pathway (this file\'s assembly-level tests), naturally reachable after S2 integration. Read-only tests (uploads never written to disk, no DB writes); the cache cleared per case (ST-3).'
import json
import math
import os
import sys

import numpy as np
import pytest

from app import create_app

import specphot
from specphot import diagnostics as _diag
from specphot import registry as _reg
from specphot.constants import (C_ABS_CLASS_DLA, C_ABS_CLASS_LLS,
                                C_ABS_CLASS_SUBDLA, C_ABS_DETECT_SIGMA,
                                C_AOD_SAMP_MIN, C_AOD_SNR_RES_MIN,
                                C_SAT_DEPTH_FLOOR, C_WING_B_KMS,
                                C_WING_FIT_MIN_SNR, C_WING_SPREAD_DEX,
                                C_WING_Z_WIN_SIGMA, C_XLINK_MASK_MAX)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FRONT_SPECPHOT = os.path.join(_REPO_ROOT, 'frontend', 'js', 'specphot')
sys.path.insert(0, os.path.join(_REPO_ROOT, 'backend'))

C0 = 1e-14
LYA_VAC = 1215.67                 # the Lyα rest-frame vacuum wavelength of the synthetic fixture (test-only;
F_LYA = 0.4164                    # production code does not define this constant — F-98①)
Z_SYS = 2.0
C_KMS = 299792.458
_FOREST_CLOSED = {'single_sightline', 'continuum_unknown',
                  'resolution_below_gate', 'lls_stochastic'}


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _login(client, name='p3d-tester'):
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


def _json(resp):
    return json.loads(resp.get_data(as_text=True))


def r_ok(d):
    assert 'diagnostics' in d, d.get('error') or d
    return True


# the synthetic harness

def _wing_spec(logn=20.3, z=Z_SYS, b=25.0, noise=3e-17, span_kms=2.4 * 3000.0,
               seed=11, forest_dips=0):
    'a synthetic damped-wing spectrum: the red wing of Lyα(1+z) + a linear continuum (covering up to +span_kms; when span≥2e4 the red-side forest determination region has data). forest_dips>0 ⇒ narrow dips injected (foreground frame).'
    lam_a = LYA_VAC * (1.0 + z)
    lam = np.arange(lam_a * 0.999, lam_a * (1.0 + span_kms / C_KMS), 1.0)
    cont = C0 * (1.0 + 0.05 * (lam - lam[0]) / 1000.0)
    flux = cont * np.exp(-_diag._voigt_tau(lam, LYA_VAC, z, b, logn, F_LYA))
    rng = np.random.default_rng(seed)
    for k in range(forest_dips):
        c = lam_a * (1.0 + (6000.0 + 900.0 * k) / C_KMS)
        flux = flux - cont * 0.5 * np.exp(
            -0.5 * ((lam - c) / 1.2) ** 2)
    flux = flux + rng.normal(0, noise, lam.size)
    return {'lam_aa': lam.tolist(), 'flux': flux.tolist(),
            'flux_err': (noise * (1.0 + 0.05 * (np.random.default_rng(seed + 1)
                            .random(lam.size) - 0.5))).tolist(),
            'meta': {'z': z, 'category': 'other'}}


def _m6_table():
    return [{'species': 'Ly alpha 1215', 'lambda0_rest_aa': LYA_VAC,
             'line_frame': 'vacuum', 'f_source': 'synthetic-fixture',
             'f_osc': F_LYA},
            {'species': 'CIV 1548', 'lambda0_rest_aa': 1548.204,
             'line_frame': 'vacuum', 'f_source': 'synthetic-fixture',
             'f_osc': 0.1908}]


def _metal_wing_spec(logn=20.3, z=Z_SYS, depth=0.5, noise=3e-17, seed=13):
    'the wing + one metal absorption line matching the M-6 table (CIV 1548 ⇒ λ_obs=1548.204·(1+z)), serving as the linked-line row for the metal_lines routing and metal_sat_check. The spectrum covers both the wing window and the metal line.'
    lam_a = LYA_VAC * (1.0 + z)
    lam = np.arange(lam_a * 0.999, 4790.0, 1.0)
    cont = C0 * (1.0 + 0.05 * (lam - lam[0]) / 1000.0)
    flux = cont * np.exp(-_diag._voigt_tau(lam, LYA_VAC, z, 25.0, logn, F_LYA))
    rng = np.random.default_rng(seed)
    lam_m = 1548.204 * (1.0 + z)
    line = cont * depth * np.exp(-0.5 * ((lam - lam_m) / 2.5) ** 2)
    flux = flux - line + rng.normal(0, noise, lam.size)
    return {'lam_aa': lam.tolist(), 'flux': flux.tolist(),
            'flux_err': (noise * (1.0 + 0.05 * (np.random.default_rng(seed + 1)
                            .random(lam.size) - 0.5))).tolist(),
            'meta': {'z': z, 'category': 'other'}}


def _line_body(spec, lam_rest, kind='absorption', **over):
    body = {'spectrum': spec,
            'line': {'species': 'CIV 1548', 'lambda_rest_aa': lam_rest,
                     'id_table': 'fixture'},
            'line_kind': kind, 'n_boot': 8, 'err_seed': 7,
            'mw': {'correct': False}}
    body.update(over)
    return body


# T-69: the three disciplines of wing fitting (F-99①②③)

def test_t69_pinned_zb_and_profile_interval():
    '① z/b must not appear in the free-parameter table (n_par = the count after pinning); ② the Δχ²=1 profile interval recovers the ground truth (synthetic logN=20.3, b=25 pinned).'
    spec = _wing_spec()
    lam = np.asarray(spec['lam_aa'])
    flux = np.asarray(spec['flux'])
    sigma = np.asarray(spec['flux_err'])
    res = _diag.absorber_ident_numeric(
        lam, flux, sigma, z_abs=Z_SYS, lambda_rest_lya_vac_aa=LYA_VAC,
        f_osc=F_LYA, b_kms=C_WING_B_KMS)
    wf = res['wing_fit']
    assert wf['verdict'] == 'ok'
    for fp in (wf['free_params_a'], wf['free_params_b']):
        assert all(p not in ('z', 'b', 'z_abs', 'b_kms') for p in fp)
        assert all('z' != p.lower() and p.lower() != 'b' for p in fp)
    assert wf['n_par_a'] == 1 and wf['n_par_b'] == 3       # the count after pinning
    assert wf['n_par_a'] + wf['n_par_b'] == 4
    assert abs(wf['wing_logn'] - 20.3) < 0.05              # ground-truth recovery
    lo, hi = wf['wing_logn_err_lo'], wf['wing_logn_err_hi']
    assert 0.0 < lo <= 0.5 and 0.0 < hi <= 0.5             # the Δχ²=1 profile endpoints present
    assert abs(wf['wing_logn_alt'] - 20.3) < 0.05
    # ③ the echoed wing_b_assumption_kms matches what was actually used (the call passes 25 ⇒ the fit uses 25):
    res2 = _diag.absorber_ident_numeric(
        lam, flux, sigma, z_abs=Z_SYS, lambda_rest_lya_vac_aa=LYA_VAC,
        f_osc=F_LYA, b_kms=10.0)
    assert abs(res2['wing_fit']['wing_logn'] - 20.3) > abs(
        wf['wing_logn'] - 20.3)    # changing b ⇒ the fit really consumed the new b (drifting further from the ground truth)
    assert res2['wing_fit']['wing_logn'] != wf['wing_logn'] or \
        res2['wing_fit']['wing_logn_err_hi'] != wf['wing_logn_err_hi']


def test_t69_b_pin_three_routes():
    '② the three-way priority for pinning b (metal_cog > resolution_element > engineering_default), with b_source verbatim from the vocabulary.'
    b, src = _diag.b_pin(b_metal_cog=18.0, r_res=5000.0)
    assert src == 'metal_cog' and b == 18.0
    b, src = _diag.b_pin(r_res=5000.0)
    assert src == 'resolution_element' and abs(b - 299792.458 / 5000.0) < 1e-9
    b, src = _diag.b_pin()
    assert src == 'engineering_default' and b == C_WING_B_KMS


def test_t69_reverse_injection_static_scan():
    '④ reverse injection: an implementation that puts z/b into the free-parameter table must fail — source-level scan: the free-parameter name-list literal has only logN/continuum coefficients; z_abs/b_kms are keyword-only pinned arguments.'
    with open(os.path.join(_REPO_ROOT, 'backend/specphot/diagnostics.py'),
              encoding='utf-8') as f:
        src = f.read()
    body = src.split('def wing_logn_two_families', 1)[1].split(
        '\ndef ', 1)[0]
    assert "'free_params_a': ['logN']" in body
    assert "b_kms," in src.split('def wing_logn_two_families', 1)[1].split(
        ')', 1)[0] and '*, ' in src.split('def wing_logn_two_families',
                                          1)[1].split('):', 1)[0]


# T-70: threshold closure of the three-tier classification (F-98②③④)

def test_t70_threshold_closure_half_open():
    'tier names flip only within the three half-open intervals of F-98③; the sub-DLA upper bound == C_ABS_CLASS_DLA (seamless, no overlap); below LLS ⇒ empty (the strings none/other forbidden); class_thresholds_dex matches log10(C_ABS_CLASS_*) on item-by-item recomputation.'
    th = _diag.class_thresholds_dex()
    assert th == {'dla': math.log10(C_ABS_CLASS_DLA),
                  'sub_dla': math.log10(C_ABS_CLASS_SUBDLA),
                  'lls': math.log10(C_ABS_CLASS_LLS)}
    cases = [(1.5e17, None), (C_ABS_CLASS_LLS, 'lls'),
             (C_ABS_CLASS_SUBDLA * (1.0 - 1e-9), 'lls'),
             (C_ABS_CLASS_SUBDLA, 'sub_dla'),
             (C_ABS_CLASS_DLA * (1.0 - 1e-9), 'sub_dla'),
             (C_ABS_CLASS_DLA, 'dla'), (3e21, 'dla')]
    for n, want in cases:
        got = _diag.classify_logn(math.log10(n))
        assert got is want, (n, got, want)
        assert got not in ('none', 'other', 'sub-DLA', '')


def test_t70_intervening_host_undetermined():
    '④ no forest lines on the red side ⇒ host; some ⇒ intervening; insufficient red-side coverage ⇒ undetermined (writing host is a failure).'
    base = dict(z_abs=Z_SYS, lambda_rest_lya_vac_aa=LYA_VAC, f_osc=F_LYA,
                b_kms=C_WING_B_KMS, do_fit=False)
    lam = np.asarray(_wing_spec(span_kms=21000.0)['lam_aa'])
    flux = np.asarray(_wing_spec(span_kms=21000.0, forest_dips=0)['flux'])
    sigma = np.asarray(_wing_spec(span_kms=21000.0)['flux_err'])
    assert _diag.absorber_ident_numeric(lam, flux, sigma,
                                        **base)['intervening_or_host'] == 'host'
    flux_i = np.asarray(_wing_spec(span_kms=21000.0, forest_dips=3)['flux'])
    assert _diag.absorber_ident_numeric(lam, flux_i, sigma,
                                        **base)['intervening_or_host'] == \
        'intervening'
    lam_s = np.asarray(_wing_spec(span_kms=2.2 * 3000.0)['lam_aa'])
    flux_s = np.asarray(_wing_spec(span_kms=2.2 * 3000.0)['flux'])
    sigma_s = np.asarray(_wing_spec(span_kms=2.2 * 3000.0)['flux_err'])
    r = _diag.absorber_ident_numeric(lam_s, flux_s, sigma_s, **base)
    assert r['intervening_or_host'] == 'undetermined'   # legal final values


def test_t70_low_snr_no_extrapolation():
    'wing_snr_res < C_WING_FIT_MIN_SNR ⇒ no fitting: all four endpoints of both families empty + a written reason; extrapolated values must not appear.'
    spec = _wing_spec(noise=1.5e-15)
    lam = np.asarray(spec['lam_aa'])
    r = _diag.absorber_ident_numeric(
        lam, np.asarray(spec['flux']), np.asarray(spec['flux_err']),
        z_abs=Z_SYS, lambda_rest_lya_vac_aa=LYA_VAC, f_osc=F_LYA,
        b_kms=C_WING_B_KMS)
    assert r['verdict'] == 'wing_snr_below_gate'
    assert r['wing_snr_res'] < C_WING_FIT_MIN_SNR
    assert r['wing_fit'] is None and 'C_WING_FIT_MIN_SNR' in r['reason']


# T-71: the forest_stats closed-set empty output + "description ≠ criterion" (F-102/F-101①)

def test_t71_forest_closed_set_both_r_states(client):
    "① under any input forest_stats is always null with reasons non-empty and ⊆ the four-value closed set; r_source='none' ⇒ resolution_below_gate is in the set, an R given ⇒ it is not (class ② not caught by mistake)."
    _login(client)
    spec = _wing_spec(span_kms=21000.0)
    body = _line_body(spec, 1253.0,
                      diagnostics={'absorber_ident': True})
    _clear_cache()
    d = _json(_post(client, body))
    assert d['diagnostics']['forest_stats'] is None
    rs = d['diagnostics']['forest_stats_reasons']
    assert rs and set(rs) <= _FOREST_CLOSED
    assert 'resolution_below_gate' in rs and 'single_sightline' in rs
    body_r = dict(body, R=5000.0)
    _clear_cache()
    d2 = _json(_post(client, body_r))
    rs2 = d2['diagnostics']['forest_stats_reasons']
    assert set(rs2) <= _FOREST_CLOSED and 'resolution_below_gate' not in rs2
    assert 'single_sightline' in rs2 and 'lls_stochastic' in rs2


def test_t71_forbidden_keys_and_fifth_reason(client):
    '②③ x_HI/xHI, lyc_transmission, flux_pdf/power_spectrum/dN_dz do not exist in the response or the frontend source; the reasons set is closed (no fifth-value path).'
    _login(client)
    spec = _metal_wing_spec()
    body = _line_body(spec, 1548.204,
                      diagnostics={'absorber_ident': True, 'wing_logn': True,
                                   'metal_sat_check': True})
    _clear_cache()
    d = _json(_post(client, body))
    assert r_ok(d)
    blob = json.dumps(d, ensure_ascii=False)
    for bad in ('x_HI', 'xHI', 'lyc_transmission', 'flux_pdf',
                'power_spectrum', 'dN_dz'):
        assert bad not in blob, bad
    assert set(d['diagnostics']['forest_stats_reasons']) <= _FOREST_CLOSED
    for path in (os.path.join(FRONT_SPECPHOT, 'lines_ui.js'),
                 os.path.join(FRONT_SPECPHOT, 'export.js')):
        with open(path, encoding='utf-8') as f:
            ui = f.read()
        for bad in ('x_HI', 'xHI', 'lyc_transmission', 'flux_pdf',
                    'power_spectrum', 'dN_dz'):
            assert bad not in ui, (path, bad)


def test_t71_document_sentinel_descriptions_not_gates():
    '④ a documentation-level sentinel: the in-repo specphot sources and docs/TECHNICAL.md must not present sample descriptions like "SNR∼50" or "R ∼ 45 000 / S/N ∼ 20–50" as threshold statements (L-59②/L-58② were already registered as descriptions in 01 §4).'
    roots = [os.path.join(_REPO_ROOT, 'backend', 'specphot'),
             os.path.join(_REPO_ROOT, 'docs')]
    for root in roots:
        for fn in os.listdir(root):
            if not fn.endswith(('.py', '.md')):
                continue
            with open(os.path.join(root, fn), encoding='utf-8') as f:
                txt = f.read()
            for bad in ('S/N ∼ 20', 'R ∼ 45 000', 'SNR∼50', 'SNR ∼ 50'):
                assert bad not in txt, (fn, bad)


# T-72: switching off means byte-identical + a constant column set (F-105①②③)

def test_t72_off_switch_byte_identity(client):
    '① all three switches off (explicit false) vs. not sending the diagnostics key ⇒ byte-identical responses; and no new keys beyond the five always-present keys (the comparison domain = the values and existing keys; the fifth key absorber_system_masked was added by P3d review P1-3, always present, [] in the off state).'
    _login(client)
    spec = _metal_wing_spec()
    _clear_cache()
    base = _json(_post(client, _line_body(spec, 1548.204)))
    assert r_ok(base)
    off = dict(_line_body(spec, 1548.204),
               diagnostics={'absorber_ident': False, 'wing_logn': False,
                            'metal_sat_check': False})
    _clear_cache()
    d1 = _json(_post(client, off))
    assert json.dumps(base, sort_keys=True) == json.dumps(d1, sort_keys=True)
    assert set(base['diagnostics']) == {'absorber_systems', 'forest_stats',
                                        'forest_stats_reasons',
                                        'cross_link_gate',
                                        'absorber_system_masked'}
    assert base['diagnostics']['absorber_systems'] == []
    assert base['diagnostics']['absorber_system_masked'] == []
    assert base['diagnostics']['forest_stats'] is None
    assert base['diagnostics']['cross_link_gate']['enabled'] is False


# the §4.3 fourth-block column order (frozen at release, F-45): verbatim-identical to the spec original (the T-72② source-level sentinel)
_ABS_COLS_SPEC = [
    'system_id', 'class', 'class_thresholds_dex', 'intervening_or_host',
    'z_abs', 'z_err', 'z_source', 'lambda_rest_lya_vac_aa',
    'wing_logn', 'wing_logn_err_lo', 'wing_logn_err_hi',
    'wing_logn_alt', 'wing_logn_alt_err_lo', 'wing_logn_alt_err_hi',
    'wing_spread_dex', 'wing_b_assumption_kms', 'b_source',
    'cont_family_a', 'cont_family_b', 'wing_snr_res', 'wing_n_pixels',
    'metal_line_ids', 'metal_sat_flags', 'masked_ranges',
    'forest_stats', 'forest_stats_reasons', 'blue_side_igm_masked',
    'n_lines_in_masked_absorbers', 'notes', 'warnings', 'err_source',
    'err_scope', 'spec_phot_version']


def test_t72_export_column_set_frozen_and_header_always():
    '② the absorber-system CSV column names frozen and U-48 off ⇒ the header still written with no data rows (the export function does not early-return on empty systems); the carrier of the always-empty forest_stats column and the never-empty reasons column is present.'
    with open(os.path.join(FRONT_SPECPHOT, 'export.js'), encoding='utf-8') as f:
        src = f.read()
    seg = src.split('const ABS_COLS = [', 1)[1].split('];', 1)[0]
    cols = [c.strip().strip("'\"") for c in seg.replace('\n', ' ').split(',')
            if c.strip()]
    assert cols == _ABS_COLS_SPEC
    body = src.split('export function exportAbsorberCsv', 1)[1]
    assert 'if (!r) return;' in body                 # only a wholly missing response skips the export
    assert 'absorber_systems' in body                # an empty array ⇒ only the header row
    assert 'forest_stats_reasons' in src             # the reasons-column carrier present (never empty)


def test_t72_diag_ignored_api2_api3(client, monkeypatch):
    "④ sending the U-48 keys to API-2/API-3 ⇒ wing_logn/metal_sat_check appear in diagnostics_ignored[] and the result is identical to not sending them (no 500, no silent adoption, F-105③). The P3d review P1-2 revision of absorber_ident (registered in TECHNICAL): in API-2 it is consumed as the fifth-class mask/CA-46① gate (the current empty-library M-6 state ⇒ no segments ⇒ the result still byte-identical to not sending it) and no longer enters API-2's diagnostics_ignored[]; API-3 unchanged (still ignored + echoed)."
    _login(client)
    spec = _wing_spec(span_kms=3000.0)
    ph_body = {'spectrum': spec,
               'bands': ['test-p3d'],
               'custom_curves': [{'band': 'test-p3d',
                                  'lam_aa': [3640.0, 3680.0, 3700.0],
                                  't': [0.0, 1.0, 0.0],
                                  'curve_kind': 'unknown'}],
               'weighting': 'photon',
               'anchor_rows': [{'band': 'test-p3d', 'mag': 16.0,
                                'mag_system': 'AB', 'mag_err': 0.05,
                                'mjd': 60000.0}]}
    _clear_cache()
    base = _json(client.post('/api/specphot/photometry', json=ph_body))
    _clear_cache()
    d = _json(client.post('/api/specphot/photometry', json=dict(
        ph_body, diagnostics={'absorber_ident': True, 'wing_logn': True,
                              'metal_sat_check': True})))
    assert d['diagnostics_ignored'] == ['wing_logn', 'metal_sat_check']
    assert 'cross_link_gate' not in d['diagnostics']      # M-6 empty ⇒ no mask, no echo
    assert 'diagnostics_ignored' not in base
    d2 = dict(d)
    d2.pop('diagnostics_ignored')
    assert json.dumps(base, sort_keys=True) == json.dumps(d2, sort_keys=True)
    # API-3 (continuum): a minimal legal request + the U-48 keys ⇒ the same discipline (absorber_ident still ignored)
    c_body = {'spectrum': spec, 'models': ['pl'], 'mw': {'correct': False}}
    _clear_cache()
    cb = _json(client.post('/api/specphot/continuum', json=c_body))
    _clear_cache()
    cd = _json(client.post('/api/specphot/continuum', json=dict(
        c_body, diagnostics={'absorber_ident': True})))
    assert cd['diagnostics_ignored'] == ['absorber_ident']
    cd.pop('diagnostics_ignored')
    assert json.dumps(cb, sort_keys=True) == json.dumps(cd, sort_keys=True)


# T-73: the dual-continuum-family comparison and CA-45 (F-100)

def test_t73_spread_recompute_and_ca45_trigger():
    "the same wing data: under the defaults (family A = the currently selected self-drafted one, frozen; family B = a joint lnλ poly refit) the two families agree (spread≈0); deliberately shifting family A's continuum placement by 35% ⇒ spread>|threshold|, consistent on recomputation with |A−B|, with all four interval endpoints present."
    spec = _wing_spec()
    lam, flux, sigma = (np.asarray(spec['lam_aa']), np.asarray(spec['flux']),
                        np.asarray(spec['flux_err']))
    wf0 = _diag.wing_logn_two_families(
        lam, flux, sigma, z_abs=Z_SYS, b_kms=C_WING_B_KMS,
        lambda_rest_lya_vac_aa=LYA_VAC, f_osc=F_LYA)
    assert abs(wf0['wing_spread_dex']) < 1e-3
    ok = np.ones(lam.size, dtype=bool)
    w, m, _ = _diag._wing_windows(lam, ok, LYA_VAC, Z_SYS)
    fit = w | m
    cont = C0 * (1.0 + 0.05 * (lam[fit] - lam[0]) / 1000.0)
    wf1 = _diag.wing_logn_two_families(
        lam, flux, sigma, z_abs=Z_SYS, b_kms=C_WING_B_KMS,
        lambda_rest_lya_vac_aa=LYA_VAC, f_osc=F_LYA,
        cont_a_override=cont * 1.35)                # family A's placement deliberately shifted by 35%
    assert abs(wf1['wing_spread_dex']
               - abs(wf1['wing_logn'] - wf1['wing_logn_alt'])) < 1e-12
    assert wf1['wing_spread_dex'] > C_WING_SPREAD_DEX
    for k in ('wing_logn', 'wing_logn_alt', 'wing_logn_err_lo',
              'wing_logn_err_hi', 'wing_logn_alt_err_lo',
              'wing_logn_alt_err_hi'):
        assert wf1[k] is not None, k                # the two families' four endpoints on the same screen


def test_t73_ca45_assembly_and_txt24_swap(monkeypatch):
    'assembly level: the wing-fit spread over threshold ⇒ the system-level warning CA-45 present (quadrature combination forbidden; family B is not a competing model); the frontend TXT-24 switches to the "system term" sentence (source-level).'
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_table())

    ident = {'detected': True, 'detect_sigma': 40.0, 'wing_snr_res': 100.0,
             'wing_n_pixels': 60, 'intervening_or_host': 'host',
             'verdict': 'ok',
             'wing_fit': {'cont_family_a': 'selected_fixed',
                          'cont_family_b': 'poly_lnlambda_refit',
                          'verdict': 'ok', 'wing_logn': 20.3,
                          'wing_logn_err_lo': 0.01, 'wing_logn_err_hi': 0.01,
                          'wing_logn_alt': 19.9, 'wing_logn_alt_err_lo': 0.02,
                          'wing_logn_alt_err_hi': 0.02,
                          'wing_spread_dex': 0.4, 'ca44': None,
                          'n_profile_evals': 10}}
    monkeypatch.setattr(_diag, 'absorber_ident_numeric',
                        lambda *a, **k: dict(ident))
    lam = np.arange(3600.0, 4700.0, 1.0)
    from specphot import lines_api as _la
    systems, gate, _rs = _la._absorber_stage(
        lam, np.full(lam.size, C0), np.full(lam.size, 3e-17),
        {'absorber_ident': True, 'wing_logn': True, 'metal_sat_check': True},
        Z_SYS, True, None, 'none',
        {'detected': False, 'warnings': []}, {'lambda_rest_aa': 1548.204},
        budget_left=None)
    e = systems[0]
    ca45 = [w for w in e['warnings'] if w['code'] == 'CA-45']
    assert ca45 and 'must not be read as 1σ' in ca45[0]['message']
    assert 'quadrature' in ca45[0]['message']
    assert 'wing_logn_alt' in e and e['wing_logn_alt'] == 19.9   # family B on the same screen
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)
    with open(os.path.join(FRONT_SPECPHOT, 'lines_ui.js'), encoding='utf-8') as f:
        ui = f.read()
    assert 'TXT24_CA45' in ui and '主导项是连续谱安置' in ui


# T-74: the cross-link gate and "the pinned are not double-counted" (F-103/F-104)

def test_t74_band_frac_reuses_s1_arithmetic():
    "① a band's passband ~25% masked by an absorber system ⇒ frac equals S1 band_integrals' n_masked/(n_masked+n_used) (the same convention reused, not computed separately)."
    from specphot.response import band_integrals
    lam = np.arange(4000.0, 5000.0, 1.0)
    flux = (np.arange(lam.size, dtype=float) * 0.0) + C0
    segs = [[4750.0, 4999.0]]                      # 25% inside the 4000–5000 passband
    mask = (lam >= 4750.0) & (lam <= 4999.0)
    cl, ct = [4000.0, 5000.0], [1.0, 1.0]
    rows = _diag.cross_link_band_fracs(lam, mask, [('t', cl, ct)])
    integ = band_integrals(lam.tolist(), flux.tolist(), cl, ct,
                           mask_ranges=segs)
    frac_si = integ['n_masked_pixels'] / (integ['n_masked_pixels']
                                          + integ['n_used_pixels'])
    assert abs(rows[0]['bands_masked_frac'] - frac_si) < 1e-12
    assert rows[0]['bands_masked_frac'] > 0.20      # > C_XLINK_MASK_MAX ⇒ CA-46①
    assert rows[0]['n_masked_pixels'] == integ['n_masked_pixels']


def _stage_with_m6(monkeypatch, row_over=None, spec_lam=(3600.0, 4700.0),
                   flags=None):
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_table())
    lam = np.arange(spec_lam[0], spec_lam[1], 1.0)
    row = {'detected': True, 'lambda_obs_vac_aa': 1548.204 * (1.0 + Z_SYS),
           'lambda_err_aa': 0.2, 'depth': 0.5, 'depth_err_lo': 0.02,
           'depth_err_hi': 0.02, 'snr_res': 50.0, 'n_pix_per_res': 3.0,
           'lambda_center_input_aa': 1548.204 * (1.0 + Z_SYS),
           'warnings': []}
    row.update(row_over or {})
    from specphot import lines_api as _la
    out = _la._absorber_stage(
        lam, np.full(lam.size, C0), np.full(lam.size, 3e-17),
        flags or {'absorber_ident': True, 'wing_logn': True,
                  'metal_sat_check': True},
        Z_SYS, True, None, 'none', row, {'lambda_rest_aa': 1548.204},
        budget_left=None)
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)
    return row, out


def test_t74_metal_route_z_and_cross_link_line_center(monkeypatch):
    '②③ the metal_lines routing: z_abs/z_err substituted from the linked metal-line row (F-70); a line core falling in a blue-side mask segment ⇒ the line row flags CA-46 and counts into n_lines_in_masked_absorbers; pinned quantities not double-counted (b_source/metadata and z_abs go only through the single covariance path).'
    row, (systems, gate, _rs) = _stage_with_m6(
        monkeypatch, row_over={'lambda_center_input_aa': 3630.0})
    e = systems[0]
    assert e['z_source'] == 'metal_lines'
    assert abs(e['z_abs'] - Z_SYS) < 1e-3
    assert e['z_err'] is not None and e['z_err'] > 0
    assert e['masked_ranges'] and e['blue_side_igm_masked'] is True
    assert gate['blue_side_igm_masked'] is True
    assert gate['n_lines_in_masked_absorbers'] == 1          # the line core inside the mask segment
    assert any(w['code'] == 'CA-46' for w in row['warnings'])
    assert e['err_source']['wing_logn'] == 'profile'         # one path: profile
    assert e['err_source'].get('wing_b_assumption_kms') == 'metadata'
    assert e['err_source']['z_abs'] == 'covariance'
    for pinned in ('wing_b_assumption_kms', 'b_source'):
        assert e['err_source'].get(pinned) == 'metadata'     # does not enter profile/cov


def test_t74_no_sat_err_columns_and_aod_notes(monkeypatch):
    "④⑥ sat_flag derived only from the linked line row's depth (no sat_*_err columns); the AOD-applicability two-branch counter-cases ⇒ the notes name which branch; two-way notes + the single-cloud declaration always present; the input arrays not modified."
    lam = np.arange(3600.0, 4700.0, 1.0)
    flux = np.full(lam.size, C0)
    sig = np.full(lam.size, 3e-17)
    flux0, sig0 = flux.copy(), sig.copy()
    row, (systems, _g, _rs) = _stage_with_m6(
        monkeypatch, row_over={'snr_res': 5.0, 'n_pix_per_res': 1.0,
                               'depth': 0.97},
        flags={'absorber_ident': True, 'wing_logn': False,
               'metal_sat_check': True})
    e = systems[0]
    assert e['sat_flag'] == 'saturated'                  # 1−0.97 < 0.05
    assert not [k for k in e if k.startswith('sat_') and k.endswith('_err')]
    with open(os.path.join(FRONT_SPECPHOT, 'export.js'), encoding='utf-8') as f:
        assert not [c for c in _ABS_COLS_SPEC
                    if c.startswith('sat_') and c.endswith('_err')]
    notes = '；'.join(e['notes'])
    assert 'C_AOD_SNR_RES_MIN' in notes and 'C_AOD_SAMP_MIN' in notes
    assert 'integral high' in notes and 'column density low' in notes            # two-way (F-104②)
    assert 'single absorbing cloud' in notes             # F-104⑤ always present
    # applicability satisfied ⇒ the notes do not name a branch
    row2, (systems2, _g2, _r2) = _stage_with_m6(
        monkeypatch, row_over={'depth': 0.3},
        flags={'absorber_ident': True, 'wing_logn': False,
               'metal_sat_check': True})
    e2 = systems2[0]
    assert e2['sat_flag'] == 'unsaturated'
    notes2 = '；'.join(e2['notes'])
    assert 'C_AOD_SNR_RES_MIN' in notes2                 # the applicability statement present
    assert 'not applicable (' not in notes2
    assert np.array_equal(flux, flux0) and np.array_equal(sig, sig0)
    assert np.array_equal(flux, flux0) and np.array_equal(sig, sig0)


def test_t74_b_envelope_monotonic_and_budget_pool():
    '④⑤ the b envelope monotonic in b (logN(b=10) ≥ logN(b=25) ≥ logN(b=50), the low-N wing); insufficient shared-pool headroom ⇒ no fallback emitted + a written reason (F-95③).'
    spec = _wing_spec(logn=18.7)
    lam, flux, sigma = (np.asarray(spec['lam_aa']), np.asarray(spec['flux']),
                        np.asarray(spec['flux_err']))
    rows, reason = _diag.b_envelope(
        lam, flux, sigma, z_abs=Z_SYS, lambda_rest_lya_vac_aa=LYA_VAC,
        f_osc=F_LYA, budget_left=None)
    assert reason is None and len(rows) == 3
    lns = [r['wing_logn'] for r in rows]
    assert lns[0] >= lns[1] >= lns[2] and lns[0] - lns[2] > 0.005
    rows2, reason2 = _diag.b_envelope(
        lam, flux, sigma, z_abs=Z_SYS, lambda_rest_lya_vac_aa=LYA_VAC,
        f_osc=F_LYA, budget_left=100)
    assert rows2 == [] and 'C_BOOT_N_BUDGET' in reason2 and 'fall back' in reason2


# the gated state and unlock conditions (U-48 + M-4/M-6; the HTTP layer)

def test_u48_gate_entry_library_default(client):
    'M-6 missing (the current in-library state) + absorber_ident ⇒ 200 + a gate cell: all value keys null + a written reason (F-94③/F-105①); the legitimate degraded form before M-4/M-6 are complete.'
    _login(client)
    spec = _metal_wing_spec()
    body = _line_body(spec, 1253.0, diagnostics={'absorber_ident': True})
    _clear_cache()
    d = _json(_post(client, body))
    assert r_ok(d)
    assert d['diagnostics']['forest_stats'] is None
    e = d['diagnostics']['absorber_systems'][0]
    for k in ('z_abs', 'z_err', 'z_source', 'class', 'wing_logn',
              'wing_spread_dex', 'lambda_rest_lya_vac_aa', 'b_source'):
        assert e[k] is None, k
    assert 'M-6' in e['reason'] and 'Lyα' in e['reason']
    assert e['masked_ranges'] == [] and e['metal_line_ids'] == []


def test_u48_z_source_missing_gate(client, monkeypatch):
    'M-6 has Lyα but the request has no explicit z and the line core matches no metal line ⇒ a gate cell with no input source for z_abs.'
    _login(client)
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_table())
    spec = _wing_spec(span_kms=21000.0)
    spec['meta'].pop('z')                       # the spectrum record has no z either ⇒ the user_z route missing
    body = _line_body(spec, 3760.0, diagnostics={'absorber_ident': True})
    try:
        _clear_cache()
        d = _json(_post(client, body))
        assert r_ok(d)
        e = d['diagnostics']['absorber_systems'][0]
        assert 'z_abs has no input source' in e['reason']
        assert e['z_source'] is None and e['wing_logn'] is None
    finally:
        monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)


def test_u48_full_numeric_with_fixture(client, monkeypatch):
    "the unlocked state (a synthetic fixture simulating the M-6 re-review): all three switches on ⇒ metal_lines routes z_abs, engineering_default b, the two families' log N, class, the blue-side fifth-class mask (mask_hash changes), TXT-25 reasons, and two-way/single-cloud notes; err_source[wing_logn]='profile'."
    _login(client)
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_table())
    try:
        spec = _metal_wing_spec()
        body = _line_body(spec, 1548.204,
                          diagnostics={'absorber_ident': True,
                                       'wing_logn': True,
                                       'metal_sat_check': True})
        _clear_cache()
        d = _json(_post(client, body))
        assert d['diagnostics']['forest_stats'] is None
        e = d['diagnostics']['absorber_systems'][0]
        assert e['z_source'] == 'metal_lines' and e['z_err'] is not None
        assert e['b_source'] == 'engineering_default'
        assert e['wing_b_assumption_kms'] == C_WING_B_KMS
        assert e['wing_logn'] is not None and e['wing_logn_alt'] is not None
        assert e['wing_spread_dex'] is not None
        assert e['class'] in ('dla', 'sub_dla', 'lls')
        assert e['err_source']['wing_logn'] == 'profile'
        assert e['class_thresholds_dex']['dla'] == \
            math.log10(C_ABS_CLASS_DLA)
        assert e['blue_side_igm_masked'] is True and e['masked_ranges']
        assert e['sat_flag'] in ('saturated', 'unsaturated')
        notes = '；'.join(e['notes'])
        assert 'single absorbing cloud' in notes
        # the fifth-class mask ⇒ mask_hash differs from the off state (the absorber slot non-empty)
        _clear_cache()
        d0 = _json(_post(client, _line_body(spec, 1548.204)))
        assert d0['mask_hash'] != d['mask_hash']
        assert d0['diagnostics']['cross_link_gate']['enabled'] is False
        assert d['diagnostics']['cross_link_gate']['enabled'] is True
    finally:
        monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)


# F-103① the fifth-class mask (the absorber slot of preprocess.merge_masks)

def test_f103_fifth_mask_category_merge_and_hash():
    from specphot import preprocess as pre
    lam = np.arange(4000.0, 5000.0, 1.0)
    m0 = pre.merge_masks(lam, [])
    m1 = pre.merge_masks(lam, [], absorber_ranges=[[4500.0, 4525.0]])
    assert m0['absorber'] == [] and m1['absorber'] == [[4500.0, 4525.0]]
    assert m1['n_masked'] == 26 and m0['n_masked'] == 0
    assert bool(np.any(m1['mask_bool'])) and not bool(np.any(m0['mask_bool']))
    assert pre.mask_hash(m0, lam, 'h') != pre.mask_hash(m1, lam, 'h')
    # V-13 filtering (out-of-range segments filtered) + deduplication: repeated declarations of the same segment change neither the mask nor the hash (same family as W-36)
    m2 = pre.merge_masks(lam, [], absorber_ranges=[[4500.0, 4525.0],
                                                   [4500.0, 4525.0],
                                                   [9000.0, 9100.0]])
    assert m2['absorber'] == [[4500.0, 4525.0]]
    assert pre.mask_hash(m1, lam, 'h') == pre.mask_hash(m2, lam, 'h')


# P3d review fixes (4 P1 + 5 P2; registered in the P3d review-fixes section of docs/TECHNICAL.md)

def test_p1_1_cross_link_gate_keyset(client, monkeypatch):
    'P1-1: the cross_link_gate key set = the seven keys of the §4.2 original + implementation-added keys {enabled, bands_ca46} (the added keys registered in docs/TECHNICAL.md); in the not-enabled state n_bands_over_gate=0, b_source/z_source=null (F-105①\'s "not enabled" values).'
    _login(client)
    spec = _metal_wing_spec()
    # the off state: the not-enabled values
    _clear_cache()
    d0 = _json(_post(client, _line_body(spec, 1548.204)))
    g0 = d0['diagnostics']['cross_link_gate']
    assert set(g0) == {'bands_masked_frac', 'n_bands_over_gate',
                       'n_lines_in_masked_absorbers', 'blue_side_igm_masked',
                       'b_source', 'z_source', 'note', 'enabled',
                       'bands_ca46'}
    assert g0['enabled'] is False and g0['n_bands_over_gate'] == 0
    assert g0['b_source'] is None and g0['z_source'] is None
    # the on state (the M-6 fixture): the key set constant, b/z sources echoing the pinned routes, no band integrals ⇒
    # bands_masked_frac always empty, n_bands_over_gate=0 (F-103①'s decision quantity lives on the API-2 side)
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_table())
    try:
        _clear_cache()
        d = _json(_post(client, _line_body(spec, 1548.204,
                                           diagnostics={'absorber_ident': True})))
        g = d['diagnostics']['cross_link_gate']
        assert set(g) == set(g0)
        assert g['enabled'] is True
        assert g['b_source'] == 'engineering_default'
        assert g['z_source'] == 'metal_lines'
        assert g['bands_masked_frac'] == [] and g['n_bands_over_gate'] == 0
        assert isinstance(g['n_bands_over_gate'], int)
    finally:
        monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)


def test_p1_3_absorber_system_masked_top_level(client, monkeypatch):
    "P1-3: top-level diagnostics.absorber_system_masked always present (the §4.2 key position); the value = the union of the systems' masked_ranges (same source, no separate mask path); U-48 off ⇒ []."
    _login(client)
    spec = _metal_wing_spec()
    _clear_cache()
    d0 = _json(_post(client, _line_body(spec, 1548.204)))
    assert d0['diagnostics']['absorber_system_masked'] == []
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_table())
    try:
        _clear_cache()
        d = _json(_post(client, _line_body(
            spec, 1548.204, diagnostics={'absorber_ident': True})))
        systems = d['diagnostics']['absorber_systems']
        assert systems and systems[0]['masked_ranges']
        assert d['diagnostics']['absorber_system_masked'] == \
            systems[0]['masked_ranges']
    finally:
        monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)


def test_p1_4_z_envelope_unit():
    'P1-4/F-99① unit: z_err unavailable ⇒ nothing emitted + a written reason; normal ⇒ the pinned value centered, the three z points ascending, window width = C_WING_Z_WIN_SIGMA·σ_z; insufficient shared-pool headroom ⇒ no fallback emitted (F-95③).'
    spec = _wing_spec(logn=18.7)
    lam = np.asarray(spec['lam_aa'])
    flux = np.asarray(spec['flux'])
    sigma = np.asarray(spec['flux_err'])
    kw = dict(z_abs=Z_SYS, lambda_rest_lya_vac_aa=LYA_VAC, f_osc=F_LYA,
              b_kms=C_WING_B_KMS)
    rows, reason = _diag.z_envelope(lam, flux, sigma, z_err=None, **kw)
    assert rows == [] and 'z_err' in reason and 'F-99①' in reason
    zerr = 6.5e-5
    rows, reason = _diag.z_envelope(lam, flux, sigma, z_err=zerr, **kw)
    assert reason is None and len(rows) == 3
    zs = [r['z_abs'] for r in rows]
    assert zs == sorted(zs) and rows[1]['z_abs'] == Z_SYS
    dz = C_WING_Z_WIN_SIGMA * zerr
    assert abs(zs[0] - (Z_SYS - dz)) < 1e-12 and abs(zs[2] - (Z_SYS + dz)) < 1e-12
    rows2, reason2 = _diag.z_envelope(lam, flux, sigma, z_err=zerr,
                                      budget_left=100, **kw)
    assert rows2 == [] and 'C_BOOT_N_BUDGET' in reason2


def test_p1_4_logn_spread_over_z_assembly(monkeypatch):
    'P1-4/F-99① assembly: the metal_lines route (z_err available) ⇒ logn_spread_over_z echoed (an added key, always present, used only for sensitivity display, not entering err_source); the user_z route (z_err unavailable) ⇒ null + a written reason (F-94③).'
    row, (systems, _g, _rs) = _stage_with_m6(monkeypatch)
    e = systems[0]
    assert e['z_source'] == 'metal_lines'
    assert e['logn_spread_over_z'] is not None and e['logn_spread_over_z'] >= 0
    assert 'logn_spread_over_z' not in e['err_source']     # does not enter the uncertainty path
    row2, (systems2, _g2, _r2) = _stage_with_m6(
        monkeypatch, row_over={'detected': False, 'lambda_obs_vac_aa': None,
                               'lambda_err_aa': None})
    e2 = systems2[0]
    assert e2['z_source'] == 'user_z'
    assert e2['logn_spread_over_z'] is None
    assert any('the z-window sensitivity' in n and 'z_err' in n for n in e2['notes'])


def test_p1_2_ca46_band_rows_api2(client, monkeypatch):
    'P1-2 (the HTTP layer): U-48 absorber_ident on + the M-6 fixture providing Lyα + a spectrum at z=2 ⇒ the absorber-system fifth-class mask merged in (the 4th slot of mask_hash), band rows whose masked passband fraction exceeds C_XLINK_MASK_MAX flagged CA-46 (branch ①), and diagnostics.cross_link_gate echoed; off ⇒ no CA-46, no cross_link_gate (S1 produces no absorber_systems).'
    _login(client)
    monkeypatch.setattr(_reg, 'M6_LINE_TABLE', _m6_table())
    try:
        lam = np.arange(3600.0, 4000.0, 1.0)
        spec = {'lam_aa': lam.tolist(),
                'flux': np.full(lam.size, C0).tolist(),
                'flux_err': np.full(lam.size, 3e-17).tolist(),
                'meta': {'z': 2.0, 'category': 'other'}}
        ph_body = {'spectrum': spec,
                   'bands': ['test-p3d'],
                   'custom_curves': [{'band': 'test-p3d',
                                      'lam_aa': [3590.0, 3640.0, 3690.0],
                                      't': [1.0, 1.0, 1.0],
                                      'curve_kind': 'unknown'}],
                   'weighting': 'photon',
                   'anchor_rows': [{'band': 'test-p3d', 'mag': 16.0,
                                    'mag_system': 'AB', 'mag_err': 0.05,
                                    'mjd': 60000.0}]}
        _clear_cache()
        d_on = _json(client.post('/api/specphot/photometry', json=dict(
            ph_body, diagnostics={'absorber_ident': True})))
        _clear_cache()
        d_off = _json(client.post('/api/specphot/photometry', json=ph_body))
        row = next(r for r in d_on['results'] if r['band'] == 'test-p3d')
        ca46 = [w for w in row['warnings'] if w['code'] == 'CA-46']
        assert ca46 and 'absorber_mask_frac_over' == ca46[0]['reason']
        assert 'C_XLINK_MASK_MAX' in ca46[0]['message']
        gate = d_on['diagnostics']['cross_link_gate']
        frac = gate['bands_masked_frac'][0]
        assert frac > C_XLINK_MASK_MAX
        assert gate['n_bands_over_gate'] == 1
        assert gate['blue_side_igm_masked'] is True
        assert 'absorber_systems' not in d_on['diagnostics']   # family results only in API-4
        assert 'diagnostics_ignored' not in d_on               # absorber_ident consumed
        # the fifth-class mask ⇒ mask_hash changes (the 4th slot non-empty)
        assert d_on['mask_hash'] != d_off['mask_hash']
        # off ⇒ no CA-46, no cross_link_gate
        blob = json.dumps(d_off, ensure_ascii=False)
        assert 'CA-46' not in blob
        assert 'cross_link_gate' not in d_off['diagnostics']
    finally:
        monkeypatch.setattr(_reg, 'M6_LINE_TABLE', None)


# W-35: the frontend walkthrough (source-level scan)

def test_w35_frontend_source_scan():
    with open(os.path.join(FRONT_SPECPHOT, 'lines_ui.js'), encoding='utf-8') as f:
        ui = f.read()
    for k in ('absorber_ident', 'wing_logn', 'metal_sat_check'):
        assert f'data-k="{k}"' in ui, k                  # the three U-48 switches rendered
    assert 'TXT24' in ui and 'TXT25' in ui and 'TXT24_CA45' in ui
    # coupling: with ident unticked the other two are disabled; R unavailable ⇒ wing_logn disabled (F-69)
    assert "(!p.absorber_ident || nOr(p.R) == null || computing) ? 'disabled'" in ui
    assert '只随 API-4 提交' in ui
    # the result card on one screen: the two families' logN + the four endpoints + the spread badge + b/z sources + class + thresholds
    for needle in ('wing_logn_alt', 'wing_logn_alt_err_hi', 'wing_spread_dex',
                   'b_source', 'z_source', 'class_thresholds_dex', 'sat_flag',
                   'TXT-25', 'forest_stats_reasons', 'cross_link_gate'):
        assert needle in ui, needle
    # the export button + the request side carries the other two only when ident is ticked (no silent enabling along with it)
    assert 'sp-lexpabs' in ui
    assert 'if (p.absorber_ident) {' in ui and 'diag.absorber_ident = true;' in ui


# the real-M-4/M-6-data rerun registered (skipped per the T-10/T-51 precedent)

@pytest.mark.skip(reason='the numeric paths of T-69…T-74 fully tested under the synthetic convention (this file); the acceptance original requires rerunning the full walkthrough once M-4 (R) and M-6 (the re-review line list) are really in place — before both prerequisites are complete, production requests are always gate cells (F-98①); registered as skip per the T-10/T-21/T-51 precedent.')
def test_p3d_rerun_on_m4_m6_completed():
    raise AssertionError('M-4/M-6 not complete')
