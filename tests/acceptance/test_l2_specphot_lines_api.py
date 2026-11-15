'L2: specphot P3 slice 2 — API-4 (POST /line) + the Q-20/F-72③ reconciliation + the frame gates. Coverage (02 §3.9 / §5.2.3 / §4.2 / §4.3 / §9\'s P3 row): Q-18…Q-22/Q-23/Q-15/Q-27/Q-33/Q-35: API-4\'s request-validation refusal family (explicit jsonify, never 500). Q-20 vs F-72③\' reconciliation: the wire reason=\'mask_conflict\' (Q-20\'s letter) + details.mask_conflict_kind / f72_reason carrying F-72③/T-20\'s category distinguishability; the two kinds\' messages keep F-72③\'s wording verbatim ("atmospheric absorption band"/"sky emission line") and are mutually different, never mixed (W-25\'s final sentence, the same discipline). **The reconciliation decision: Q-20\'s literal "both kinds of hits refused" is implemented per F-72③\' tiered semantics** — emission×airglow and absorption×absorption-band are not refused (F-72③ refuses only the emission×absorption-band and absorption×airglow branches). W-25①② (two independent gates) velocity_output\'s strong submission: an unverified line_frame ⇒ E-14 line_frame_unverified (the line-table-side copy); a spectrum-level lambda_frame=\'unknown\' ⇒ E-14 lambda_frame_unknown (the spectrum-level copy); the two reasons/copies differ mutually and neither mixes with mask_conflict; when both are violated ⇒ the line-table side is judged first (F-38\'s per-line systematic difference is more fundamental). M-6 (T-51\' skip premise): vel_fwhm_kms/vel_shift_kms/fwhm_intr_aa/z_fit always null + the velocity_family_note slot; frame_gates.vel_outputs_enabled=False. §4.2\'s LineResult key set: value and error keys present in the same batch (F-94⑤); F-67\' mutually exclusive empties; diagnostics.absorber_systems always present (F-105①). §3.9.3.1\' ratio row: a single-line request ⇒ ratio/ratio_ref/ratio_err always null + a written reason (notes); no orphan error keys appear. End-to-end recovery: synthetic Gaussian emission lines (center/EW/line flux) and absorption lines (depth) truth-recovered; the snr gate and ST-3\'s cache determinism. §4.3\'s line-export column order: the frontend export.js\'s L_COLS matches the spec\'s column order verbatim (a source-level assertion, T-63⑤\' column-set freeze sentinel). Read-only tests (T-57\' same convention: uploads never written to disk, no DB writes); batch runs keep time within C_MAX_BOOT with small n_boot (within ST-5\'s 5 s budget).'
import json
import os
import re
import sys

import numpy as np
import pytest

from app import create_app
from specphot import _result_cache, _cache_lock
from specphot.constants import C_BASE_ITER, C_BASE_SIDE, C_LINE_WIN, C_MASK_ABS_TABLE

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_REPO_ROOT, 'backend'))   # sedfit/specphot import convention
_FE_ROOT = os.path.join(_REPO_ROOT, 'frontend', 'js', 'specphot')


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
        s['username'] = 'p3-lines-tester'
        s['role'] = 'user'


def _clear_cache():
    with _cache_lock:
        _result_cache.clear()


# Synthetic-spectrum maker
C0 = 1e-14          # Continuum Fλ cgs
RNG = np.random.default_rng(2026)


def _flat_spec(lo, hi, step=1.0, frame=None):
    lam = np.arange(lo, hi + step / 2, step)
    noise = RNG.normal(0, 0.005, lam.size)
    spec = {'lam_aa': np.round(lam, 4).tolist(),
            'flux': (C0 * (1 + noise)).tolist(),
            'flux_err': [C0 * 0.005] * lam.size,
            'meta': {'z': 0.0}}
    if frame:
        spec['meta']['lambda_frame'] = frame
    return spec


def _emission_spec(mu=5007.0, amp=3e-15, sig=5.0, lo=4400.0, hi=5600.0, **kw):
    'Gaussian emission line: the true EW = amp·√(2π)·σ / C0 (analytic integral kernel in λ space).'
    lam = np.arange(lo, hi + 0.5, 1.0)
    flux = C0 + amp * np.exp(-0.5 * ((lam - mu) / sig) ** 2)
    noise = RNG.normal(0, 0.003, lam.size)
    spec = {'lam_aa': lam.tolist(), 'flux': (flux * (1 + noise)).tolist(),
            'flux_err': (flux * 0.003).tolist(), 'meta': {'z': 0.0}}
    spec.update(kw)
    return spec, amp * np.sqrt(2 * np.pi) * sig / C0


def _absorption_spec(mu=5200.0, depth=0.4, sig=6.0, lo=4400.0, hi=5600.0, **kw):
    lam = np.arange(lo, hi + 0.5, 1.0)
    prof = 1.0 - depth * np.exp(-0.5 * ((lam - mu) / sig) ** 2)
    flux = C0 * prof
    noise = RNG.normal(0, 0.003, lam.size)
    spec = {'lam_aa': lam.tolist(), 'flux': (flux * (1 + noise)).tolist(),
            'flux_err': (flux * 0.003).tolist(), 'meta': {'z': 0.0}}
    spec.update(kw)
    return spec


def _post(client, body):
    r = client.post('/api/specphot/line', json=body)
    return r, _json(r)


def _line_body(spec, lam_rest, kind, **over):
    body = {'spectrum': spec,
            'line': {'species': 'Test', 'lambda_rest_aa': lam_rest,
                     'id_table': 'spec_lines.js#h'},
            'line_kind': kind, 'n_boot': 16, 'err_seed': 7,
            'mw': {'correct': False}}
    body.update(over)
    return body


# 1. Request-validation rejection family (Q-18…Q-22/Q-23/Q-15/Q-27/Q-33/Q-35)

def test_api4_validation_rejections(client):
    _login(client)
    _clear_cache()
    spec, _ = _emission_spec()
    good = _line_body(spec, 5007.0, 'emission')
    cases = [   # (body override, expected http, expected code/reason/error substring)
        ({'spectrum': None}, 400, 'source_ambiguous'),                    # Q-23 both missing
        ({'spectrum': spec, 'spectrum_id': 1}, 400, 'source_ambiguous'),  # Q-23 both given
        ({'line_kind': None}, 400, 'line_kind_required'),                 # Q-18/E-09
        ({'line_kind': 'both'}, 400, 'line_kind_required'),               # Q-18 vocabulary
        ({'line': {'lambda_rest_aa': 0}}, 400, 'lambda_rest_aa'),         # F-34 line center
        ({'line': {}}, 400, 'lambda_rest_aa'),
        ({'window_halfwidth_aa': 0}, 400, 'window_halfwidth_aa'),
        ({'window_halfwidth_aa': 10 * C_LINE_WIN + 1}, 400, 'window_halfwidth_aa'),
        ({'baseline': {'order': -1}}, 400, 'baseline.order'),             # Q-15/F-62④
        ({'baseline': {'order': 8}}, 400, 'baseline.order'),
        ({'baseline': {'order': 1, 'side_px': 5}}, 400, 'C_BASE_SIDE'),   # pinned value explicitly rejected
        ({'baseline': {'order': 1, 'iter': 1}}, 400, 'C_BASE_ITER'),
        ({'profile': 'moffat'}, 400, 'profile'),                          # U-26 vocabulary
        ({'profile': 'voigt'}, 400, 'voigt'),                             # Q-21/F-39/T-22
        # sky_handling='subtract' was truly unlocked with P3c (F-86/U-31) ⇒ 200 goes through the real implementation,
        # and its two states (successful subtraction / CA-37 falling back to mask) are carried by test_l2_specphot_p3c.py
        ({'sky_handling': 'ignore'}, 400, 'sky_handling'),
        ({'line_frame': 'airish'}, 400, 'line_frame'),                    # F-38 vocabulary
        ({'z': -0.1}, 400, 'z'),                                          # Q-12
        ({'n_boot': 0}, 400, 'n_boot'),                                   # Q-15
        ({'n_boot': 1001}, 400, 'n_boot'),
        ({'err_seed': 1.5}, 400, 'err_seed'),                             # Q-35
        ({'velocity_output': 'yes'}, 400, 'velocity_output'),
        ({'diagnostics': {'absorber_ident': 'yes'}}, 400, 'boolean'),        # Q-27
        # U-48 goes real with P3d (the 501 has been removed): absorber_ident=True is legal (goes through the gate cells);
        # linked gate (W-35/U-48): when absorber_ident is off, the other two are disabled ⇒ E-14
        ({'diagnostics': {'wing_logn': True}}, 400, 'u48_requires_absorber_ident'),
        ({'diagnostics': {'metal_sat_check': True}}, 400, 'u48_requires_absorber_ident'),
        ({'mask': '4860-4870'}, 400, 'mask'),
        ({'preprocess': {'factor': 5}}, 400, 'factor'),                   # Q-33
    ]
    for over, http, needle in cases:
        body = dict(good)
        body.update(over)
        r, d = _post(client, body)
        assert r.status_code == http, (over, r.status_code, d)
        assert d['code'] in ('bad_request_state', 'metadata_required',
                             'feature_disabled'), (over, d)
        blob = json.dumps(d, ensure_ascii=False)
        assert needle in blob, (over, needle, blob[:300])
    # The wire code of E-09 = metadata_required (§5.3), with the reason pinned to line_kind_required
    body = dict(good); body.pop('line_kind')
    r, d = _post(client, body)
    assert r.status_code == 400 and d['code'] == 'metadata_required' \
        and d['reason'] == 'line_kind_required'


def test_api4_rejects_unusable_sigma(client):
    'Zero-noise perfect spectrum: the error-column verdict degenerates + proxy σ ≈ 0 ⇒ explicit rejection (must not pass off 0 as real, TXT-23).'
    _login(client)
    lam = np.arange(4900.0, 5100.0, 1.0)
    spec = {'lam_aa': lam.tolist(), 'flux': (C0 * np.ones(lam.size)).tolist(),
            'flux_err': None, 'meta': {}}
    r, d = _post(client, _line_body(spec, 5007.0, 'emission'))
    assert r.status_code == 400 and d['reason'] == 'sigma_unavailable'


# 2. Q-20 vs F-72③ reconciliation (an explicit decision of this slice; each of the three layers asserts per its source document)

def test_q20_f72_3_reconciliation_two_kinds(client):
    "Reconciliation decision: the wire reason is uniformly mask_conflict (the Q-20 literal), the category is carried by details' mask_conflict_kind/f72_reason (the F-72③/T-20 categories stay distinguishable), and the message preserves the two F-72③ wordings verbatim and distinct from each other (the wordings must not be mixed; same discipline as the last sentence of W-25)."
    _login(client)
    _clear_cache()
    # Emission × atmospheric absorption band (O2 B band 6867–6884) ⇒ reject (the first branch of F-72③)
    spec = _flat_spec(6200.0, 7600.0)
    r1, d1 = _post(client, _line_body(spec, 6875.0, 'emission'))
    assert r1.status_code == 400
    assert d1['code'] == 'bad_request_state' and d1['reason'] == 'mask_conflict'   # Q-20 literal
    assert d1['mask_conflict_kind'] == 'abs_band'                                  # F-72③ category
    assert d1['f72_reason'] == 'line_center_in_abs_band'
    assert 'atmospheric absorption band' in d1['error'] and 'sky emission' not in d1['error']           # T-20 wording
    # Absorption × airglow line ([O I] 5577) ⇒ reject (the second branch of F-72③)
    spec2 = _flat_spec(5000.0, 6200.0)
    r2, d2 = _post(client, _line_body(spec2, 5577.0, 'absorption'))
    assert r2.status_code == 400
    assert d2['reason'] == 'mask_conflict' and d2['mask_conflict_kind'] == 'skyline'
    assert d2['f72_reason'] == 'line_center_in_skyline'
    assert 'sky emission line' in d2['error'] and 'atmospheric absorption band' not in d2['error']
    # The two message kinds differ from each other (the wordings must not be mixed), and neither equals the merged wording of the reason
    assert d1['error'] != d2['error']


def test_f72_3_non_rejected_combinations(client):
    'Tiered semantics of the reconciliation decision (the OR rejection of the Q-20 literal is implemented per the F-72③ tiers): emission×airglow and absorption×absorption band are **not rejected** — they can only hit other reasons via mask removal / signal-to-noise.'
    _login(client)
    _clear_cache()
    # Emission × airglow: line center 6420 Å, window [6380,6460] against the [O I] 6363 mask (6323–6403)
    # Partial overlap ⇒ the mask segment is removed but the window is not empty ⇒ normal measurement (200), never rejected as mask_conflict
    lam = np.arange(6100.0, 6600.0, 1.0)
    flux = C0 + 4e-15 * np.exp(-0.5 * ((lam - 6420.0) / 4.0) ** 2)
    noise = RNG.normal(0, 0.003, lam.size)
    spec = {'lam_aa': lam.tolist(), 'flux': (flux * (1 + noise)).tolist(),
            'flux_err': (flux * 0.003).tolist(), 'meta': {}}
    r, d = _post(client, _line_body(spec, 6420.0, 'emission'))
    assert r.status_code == 200, d
    assert d['lines'][0]['detected'] is True
    assert d['lines'][0]['lambda_obs_vac_aa'] == pytest.approx(6420.0, abs=0.3)
    assert all(w.get('reason') != 'mask_conflict' for w in d['warnings'])
    # There really is a removed airglow segment inside the window (tiered semantics: removed but not refused for measurement)
    assert any(s['reason'].startswith('Excluded due to sky emission')
               for s in d['lines'][0]['excluded_segments'])
    # Emission × airglow (the whole window removed): F-72③ does not refuse the measurement, but the window is empty ⇒ E-04 too_few_pixels
    spec2 = _flat_spec(5300.0, 5900.0)
    r2, d2 = _post(client, _line_body(spec2, 5577.0, 'emission'))
    assert r2.status_code == 400 and d2['code'] == 'band_unusable' \
        and 'too_few_pixels' in d2['reason']
    # Absorption × absorption band: F-72③ only rejects emission×absorption band; absorption lines are allowed to be measured inside an atmospheric absorption band
    lam3 = np.arange(6500.0, 7200.0, 1.0)
    prof = 1.0 - 0.3 * np.exp(-0.5 * ((lam3 - 6900.0) / 8.0) ** 2)
    noise3 = RNG.normal(0, 0.003, lam3.size)
    spec3 = {'lam_aa': lam3.tolist(), 'flux': (C0 * prof * (1 + noise3)).tolist(),
             'flux_err': (C0 * prof * 0.003).tolist(), 'meta': {}}
    r3, d3 = _post(client, _line_body(spec3, 6900.0, 'absorption'))
    assert r3.status_code == 200, d3
    assert d3['lines'][0]['line_kind'] == 'absorption'
    # Mask segments carry their category wording segment by segment in the response (F-35: excluded due to atmospheric absorption / excluded due to sky emission)
    for seg in d3['lines'][0]['excluded_segments']:
        assert seg['reason'].startswith(('Excluded due to atmospheric absorption', 'Excluded due to sky emission'))


def test_q20_z_shifted_center_checked(client):
    'Q-20 "including after z shift": a z shift pushes the line center into an atmospheric absorption band ⇒ likewise rejected (the redshift branch of F-72③).'
    _login(client)
    spec = _flat_spec(6200.0, 7600.0)
    body = _line_body(spec, 6300.0, 'emission', z=0.09)   # 6300·1.09 = 6867 → the edge of the O2 B band
    lam = np.asarray(body['spectrum']['lam_aa'])
    if not (6867.0 <= 6300.0 * 1.09 <= 6884.0):
        pytest.skip('The z shift does not land inside the band (adjust the worked example if the table values change)')
    r, d = _post(client, body)
    assert r.status_code == 400 and d['reason'] == 'mask_conflict' \
        and d['mask_conflict_kind'] == 'abs_band'


# 3. End-to-end true-value recovery (synthetic-spectrum upload; the same loading pipeline as API-2/3)

def test_emission_line_recovery(client):
    _login(client)
    _clear_cache()
    mu, amp, sig = 5007.0, 3e-15, 5.0
    spec, ew_true = _emission_spec(mu=mu, amp=amp, sig=sig)
    r, d = _post(client, _line_body(spec, mu, 'emission'))
    assert r.status_code == 200, d
    row = d['lines'][0]
    assert row['detected'] is True
    assert abs(row['lambda_obs_vac_aa'] - mu) < 0.2            # Line-center recovery
    assert abs(row['ew_obs_aa'] - ew_true) / ew_true < 0.05    # EW recovery (closed-form integral kernel)
    flux_true = amp * np.sqrt(2 * np.pi) * sig
    assert abs(row['line_flux'] - flux_true) / flux_true < 0.05
    assert row['line_flux_err'] and row['line_flux_err'] > 0   # F-94⑤ value keys + error keys in the same batch
    assert row['ew_err_aa'] and row['ew_err_aa'] > 0
    assert row['ew_err_form'] == 'two_term'
    terms = row['ew_err_terms']
    assert set(terms) == {'photon', 'continuum', 'continuum_coherent'}
    assert row['err_source']['ew_obs_aa'] in ('closed_form', 'bootstrap')
    assert row['err_source']['line_flux'] in ('closed_form', 'bootstrap')
    assert d['lambda_center_obs_aa'] == pytest.approx(mu)
    # §3.9.3.1 single-line request: the ratio family is always null + a written reason (orphan error keys must not appear)
    assert row['ratio'] is None and row['ratio_ref'] is None and row['ratio_err'] is None
    assert any('line ratios' in n.lower() for n in row['notes'])
    # Column-density family: the M-6 oscillator-strength library is not provisioned ⇒ null + a written reason (F-71)
    assert row['column_density'] is None and row['f_oscillator'] is None
    assert any('column-density' in n.lower() for n in row['notes'])


def test_absorption_line_depth_recovery(client):
    _login(client)
    spec = _absorption_spec(mu=5200.0, depth=0.4, sig=6.0)
    r, d = _post(client, _line_body(spec, 5200.0, 'absorption'))
    assert r.status_code == 200, d
    row = d['lines'][0]
    assert row['detected'] is True
    assert abs(row['depth'] - 0.4) < 0.02                       # depth recovery (a ratio quantity)
    assert row['ew_signed_aa'] < 0                              # F-67 absorption is always negative
    assert abs(abs(row['ew_signed_aa']) - row['ew_obs_aa']) < 1e-12
    # F-67 mutually exclusive nulls: the absorption line_flux is always null (writing 0 or a negative value counts as an implementation error), and the emission depth is always null
    assert row['line_flux'] is None and row['line_flux_err'] is None \
        and row['line_flux_err_terms'] is None
    em_spec, _ = _emission_spec()
    _, d2 = _post(client, _line_body(em_spec, 5007.0, 'emission'))
    row2 = d2['lines'][0]
    assert row2['depth'] is None and row2['depth_err_lo'] is None \
        and row2['depth_err_hi'] is None


def test_snr_gate_nondetect_upper_limit(client):
    'F-68/Q-19: snr_res < C_LINE_SNR_MIN ⇒ no fitting; 200 + not detected + a 3σ upper limit.'
    _login(client)
    lam = np.arange(4800.0, 5200.0, 1.0)
    flux = C0 * (1 + RNG.normal(0, 1.0, lam.size))              # Very low signal-to-noise (≈√3×1σ)
    spec = {'lam_aa': lam.tolist(), 'flux': flux.tolist(),
            'flux_err': (flux * 1.0).tolist(), 'meta': {}}
    r, d = _post(client, _line_body(spec, 5007.0, 'emission'))
    assert r.status_code == 200, d
    row = d['lines'][0]
    assert row['detected'] is False
    assert row['upper_limit_3sigma'] and row['upper_limit_3sigma'] > 0
    assert row['ew_obs_aa'] is None and row['lambda_obs_vac_aa'] is None
    assert row['err_source']['upper_limit_3sigma'] == 'count'   # Pairing-exempt channels are registered as usual
    assert any(w.get('reason') == 'snr_res_below_gate' for w in row['warnings'])


# 4. The frame gates (the two independent W-25 ones) and the M-6 reserved slot

def test_m6_velocity_family_null_and_gate_structure(client):
    _login(client)
    spec, _ = _emission_spec()
    r, d = _post(client, _line_body(spec, 5007.0, 'emission'))
    assert r.status_code == 200, d
    row = d['lines'][0]
    for k in ('vel_fwhm_kms', 'vel_shift_kms', 'z_fit', 'fwhm_intr_aa'):
        assert row[k] is None, k                                # M-6: always null (the T-51 skip premise)
    assert row['velocity_family_note']                          # The reserved-slot reason is present
    g = d['frame_gates']
    assert g['vel_outputs_enabled'] is False
    assert g['w25_1_line_side']['line_frame'] is None
    assert g['w25_1_line_side']['verified'] is False
    assert g['w25_1_line_side']['reason'] == 'line_frame_unverified'
    assert g['w25_2_spectrum_side']['blocked'] is False         # Spectrum-level vacuum ⇒ no blocking
    # line_frame echoed after verification (item by item per F-38)
    body = _line_body(spec, 5007.0, 'emission', line_frame='vacuum')
    _, d2 = _post(client, body)
    assert d2['lines'][0]['line_frame'] == 'vacuum'
    assert d2['frame_gates']['w25_1_line_side']['verified'] is True


def test_w25_strong_submit_two_independent_gates(client):
    "velocity_output forced submission: ① the line-list side line_frame_unverified (line-list wording) and ② the spectrum-level lambda_frame_unknown (the spectrum's wavelength-axis wording) differ from each other and neither is mixed with mask_conflict; when ① and ② are both violated, the line-list side is judged first (the per-item systematics of F-38 are more fundamental)."
    _login(client)
    spec, _ = _emission_spec()
    # ①: line_frame null (default)
    r1, d1 = _post(client, _line_body(spec, 5007.0, 'emission', velocity_output=True))
    assert r1.status_code == 400
    assert d1['reason'] == 'line_frame_unverified'
    assert 'line-table' in d1['error'] and 'lambda_frame' not in d1['reason']
    # ②: line_frame verified, spectrum level unknown
    spec_u = _emission_spec()[0]
    spec_u['meta']['lambda_frame'] = 'unknown'
    r2, d2 = _post(client, _line_body(spec_u, 5007.0, 'emission',
                                      velocity_output=True, line_frame='vacuum'))
    assert r2.status_code == 400
    assert d2['reason'] == 'lambda_frame_unknown'
    # The message body speaks of the spectrum's wavelength axis (② spectrum level) and explicitly declares that it and the line-list side are two independent gates (not merged)
    assert 'wavelength axis' in d2['error'] and 'spectrum-level' in d2['error'].lower() \
        and 'two independent gates' in d2['error']
    # The two reason/message branches differ from each other, and neither is mixed with mask_conflict (the last sentence of W-25)
    assert d1['reason'] != d2['reason'] and d1['error'] != d2['error']
    assert d1['reason'] != 'mask_conflict' and d2['reason'] != 'mask_conflict'
    # Both ① and ② violated ⇒ the line-list side is judged first
    spec_u2 = _emission_spec()[0]
    spec_u2['meta']['lambda_frame'] = 'unknown'
    r3, d3 = _post(client, _line_body(spec_u2, 5007.0, 'emission', velocity_output=True))
    assert r3.status_code == 400 and d3['reason'] == 'line_frame_unverified'


# 5. The §4.2 LineResult key set + ST-3 cache determinism

_42_KEYS = {
    # Identity and frame
    'line_kind', 'species', 'lambda_rest_vac_aa', 'lambda_obs_vac_aa', 'line_frame',
    'model', 'params', 'fwhm_obs_aa', 'fwhm_intr_aa', 'vel_fwhm_kms', 'vel_shift_kms',
    'r_source', 'line_flux', 'depth',
    # EW family (the F-94⑤ completion set: value keys and error keys in the same batch)
    'ew_signed_aa', 'ew_obs_aa', 'ew_rest_aa', 'ew_err_aa',
    'lambda_err_aa', 'vel_shift_err_kms', 'fwhm_obs_err_aa', 'fwhm_intr_err_aa',
    'vel_fwhm_err_kms', 'ew_rest_err_aa', 'line_flux_err', 'depth_err_lo',
    'depth_err_hi', 'ratio', 'ratio_ref', 'ratio_err', 'column_density_err',
    # Detection gate and column-density family
    'snr_res', 'snr_def', 'detected', 'upper_limit_3sigma', 'column_density',
    'column_density_lower_bound', 'f_oscillator', 'f_source',
    # Convention and bookkeeping
    'sky_subtracted', 'baseline', 'baseline_type', 'mask_applied', 'notes',
    'err_source', 'err_scope', 'ew_err_form', 'ew_err_terms', 'engine',
    'engine_status', 'cov_method', 'rho_used', 'cond_G', 'infl',
    'sigma_theta_raw', 'err_seed', 'n_boot', 'rng_algo', 'warnings',
    # P3b/P3c added bookkeeping keys (always present): the F-86 subtraction information block (null on the mask path),
    # the F-58 lower-bound set for out-of-budget error components, and the F-95① depth gradient convention (voigt=fd)
    'sky_subtract', 'not_in_budget', 'depth_err_delta',
}


def test_line_result_key_set_and_top_level(client):
    _login(client)
    _clear_cache()
    spec, _ = _emission_spec()
    r, d = _post(client, _line_body(spec, 5007.0, 'emission'))
    assert r.status_code == 200, d
    row = d['lines'][0]
    missing = _42_KEYS - set(row)
    assert not missing, f"§4.2 LineResult missing keys: {sorted(missing)}"
    assert set(row['baseline']) >= {'type', 'order', 'cond_2', 'n_nodes'}
    assert set(row['mask_applied']) == {'abs_table', 'emis_table'}
    # Spectrum-level contract: dual hashes + frame-gate structure + the diagnostics placeholder always present (F-105①)
    for k in ('spec_phot_version', 'spectrum_source', 'spec_hash', 'mask_hash',
              'preprocess', 'frame_gates', 'lines', 'diagnostics', 'warnings'):
        assert k in d, k
    # F-105①/T-72①②: five keys always present (the P3d review P1-3 added absorber_system_masked,
    # §4.2 key slots); with everything off (no diagnostics passed), systems is an empty array, forest_stats is always
    # null, reasons is a non-empty closed set, cross_link_gate takes the "not enabled" value, and the top-level mask union is empty
    assert set(d['diagnostics']) == {'absorber_systems', 'forest_stats',
                                     'forest_stats_reasons', 'cross_link_gate',
                                     'absorber_system_masked'}
    assert d['diagnostics']['absorber_systems'] == []
    assert d['diagnostics']['absorber_system_masked'] == []
    assert d['diagnostics']['forest_stats'] is None
    assert d['diagnostics']['forest_stats_reasons'] and \
        set(d['diagnostics']['forest_stats_reasons']) <= {
            'single_sightline', 'continuum_unknown', 'resolution_below_gate',
            'lls_stochastic'}
    assert d['diagnostics']['cross_link_gate']['enabled'] is False
    assert d['mask_hash'] and d['preprocess']['preprocess_hash']
    assert 'line_requested' in d and d['line_requested']['lambda_rest_aa'] == 5007.0


def test_cache_determinism_and_seed(client):
    'ST-3: the same request hits the cache byte-for-byte; changing err_seed ⇒ the numeric path is the same, the echoed seed differs (Q-35).'
    _login(client)
    _clear_cache()
    spec, _ = _emission_spec()
    body = _line_body(spec, 5007.0, 'emission', n_boot=8)
    r1, d1 = _post(client, body)
    r2, d2 = _post(client, dict(body))
    assert r1.get_data() == r2.get_data()                       # Cache byte-identical
    b3 = dict(body); b3['err_seed'] = 99
    _, d3 = _post(client, b3)
    assert d3['lines'][0]['err_seed'] == 99 and d1['lines'][0]['err_seed'] == 7
    # err_seed=null ⇒ derived from spec_hash and the actual value echoed (Q-35①; the pcg64 constructor form)
    b4 = dict(body); b4.pop('err_seed')
    _, d4 = _post(client, b4)
    assert isinstance(d4['lines'][0]['err_seed'], int)
    assert d4['lines'][0]['rng_algo'] == 'pcg64'


# 6. The §4.3 spectral-line export column order (front-end export.js, source-level frozen assertion)

_43_LINE_COLS = (
    'species, line_kind, lambda_rest_vac_aa, lambda_obs_vac_aa, line_frame, model, '
    'ew_signed_aa, ew_obs_aa, ew_rest_aa, ew_err_aa, line_flux, depth, fwhm_obs_aa, '
    'fwhm_intr_aa, vel_fwhm_kms, r_source, snr_res, detected, upper_limit_3sigma, '
    'column_density, column_density_lower_bound, f_oscillator, f_source, '
    'sky_subtracted, baseline_type, mask_applied_abs, mask_applied_emis, snr_def, '
    'notes, lambda_err_aa, vel_shift_err_kms, fwhm_obs_err_aa, fwhm_intr_err_aa, '
    'vel_fwhm_err_kms, ew_rest_err_aa, line_flux_err, depth_err_lo, depth_err_hi, '
    'ratio, ratio_ref, ratio_err, column_density_err, ew_err_form, ew_err_photon, '
    'ew_err_continuum, ew_err_continuum_coherent, err_source, err_scope, '
    'engine_status, cov_method, spec_phot_version'
)


def test_export_lines_csv_column_order_frozen():
    '§4.3 second-block column order verbatim (frozen upon release, F-45); the TXT-11/TXT-23 header and the dual hashes present.'
    with open(os.path.join(_FE_ROOT, 'export.js'), encoding='utf-8') as fh:
        src = fh.read()
    m = re.search(r'const L_COLS = \[(.*?)\];', src, re.S)
    assert m, 'export.js missing L_COLS (the §4.3 spectral-line export block)'
    cols = re.findall(r"'([^']+)'", m.group(1))
    assert cols == [c.strip() for c in _43_LINE_COLS.split(',')], \
        '§4.3 spectral-line export column order drift (F-45: new columns may only be appended before spec_phot_version)'
    assert 'exportLinesCsv' in src
    assert 'TXT11' in src and 'TXT23' in src            # First-line declaration + header uncertainty convention
    assert 'mask_hash' in src and 'preprocess_hash' in src   # Dual hashes into the # header
    # The two W-25 gates each occupy one line in the export header and must not be merged into one statement
    assert 'W-25①' in src and 'W-25②' in src


def test_frontend_s3_tab_enabled_and_wizard_present():
    'S3 tab unlocked (U-03) + three-step wizard + vel_* controls disabled (M-6) + the E-09 gate (W-23).'
    with open(os.path.join(_FE_ROOT, 'workbench.js'), encoding='utf-8') as fh:
        wb = fh.read()
    assert "data-disabled" not in wb.split("item('s3'")[1].split('}')[0], \
        'S3 tab still disabled (unlocked from P3 slice 2)'
    assert 'lines_ui.js' in wb
    with open(os.path.join(_FE_ROOT, 'lines_ui.js'), encoding='utf-8') as fh:
        ui = fh.read()
    for needle in ("'选线区'", "'定基线'", "'拟合轮廓'",      # U-23 three steps
                   'line_kind_required' if 'line_kind_required' in ui else 'E-09',
                   'sp-lkind',                                # U-30 line type required
                   'vel_* 控件禁用',                # vel_* disabled slot (M-6; since d6e887e it is
                                                # the line_frame dropdown defaulting to null + M6_TIP
                                                # the ⚠ hint, and the velocity_output placeholder has been removed)
                   'M-6',
                   'w25_1_line_side', 'w25_2_spectrum_side',   # W-25①/② gate rows
                                                # (leading numbering stripped by b567e9e; anchored on wire
                                                # key names, the "line-list side / spectrum level" two rows remain)
                   'TXT-8', 'TXT-15',
                   'exportLinesCsv'):
        assert needle in ui, needle
    assert re.search(r'checkbox[^>]*disabled', ui)   # The control disabled slot remains (U-48 has no R coupling)
    # The dual-reason vocabulary of mask conflicts must not appear merged in the front end (mask_conflict belongs only to the back-end wire layer)
