"L2: specphot's API-2 (POST /photometry, S1 synthetic photometry) wiring and contract tests. Coverage (02 §5.2.1 / §3.2 / §3.3 / §3.5 / §7.6 / §8.2): Q-23/Q-1/Q-5/Q-6/Q-25/Q-27/Q-31 request validation (400/501 explicit jsonify, never 500). A-7/F-77/V-3a/V-20/F-79② the upload-array path: numeric normalization, λ's valid domain, coordinates, the wavelength frame. §3.5/TXT-23 non-anchored: mag_err_cal=null + err_source='none' + a written reason (never passing off 0), with err_scope aligned to 'stat'. F-49/F-11' single-band anchored closed-form analytic solution: the output mag == the anchor magnitude (κ=g/f ⇒ mag = m_syn − 2.5log10 κ = m_obs, derivable in place). F-47: under a flat spectrum (Fλ=const), λ_iso degenerates to λ_pivot (the analytic identity λ_iso ≡ sqrt(∫Tλdλ/∫T dλ/λ) = λ_pivot). Eq.(5)/F-7: f_mjy = 10^((C_AB_MJY_ZERO − mag)/2.5) (the zeropoint 16.4). ST-3/F-80①: the same request hits the same cache twice; a change in anchor_rows' values (dict serialization per sorted (key,value) pairs) ⇒ a different cache key. Q-31: custom_curves usable for unregistered bands; echoing curve_source='upload' + the node count (len(lam), not the spectrum's pixel count). No database writes; uploads never written to disk; asserts never depend on specific in-catalog numbers (the band ids and curves inlined as goldens)."
import json

import pytest

from app import create_app
from specphot.constants import C_AB_MJY_ZERO, C_MAX_BANDS, C_MIN_UPLOAD_POINTS


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _json(resp):
    assert resp.headers.get('Content-Type', '').startswith('application/json'), \
        f"{resp.request.path} is not a JSON response"
    return json.loads(resp.get_data(as_text=True))


def _login(client):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'photometry-tester'
        s['role'] = 'user'


# synthetic data (golden values inline; every assertion derivable in place)

LAMS = [4000.0 + 10.0 * i for i in range(12)]                  # 12 points ≥ C_MIN_UPLOAD_POINTS
F0 = 1e-14                                                     # median|F| ≪ 1e-13 (the V-17 low cluster)
NOISE = [0.5, 1.3, 0.8, 1.6, 0.9, 1.4, 0.7, 1.2, 1.0, 0.6, 1.1, 0.75]
FLUX = [F0 * m for m in NOISE]                                 # non-linear mode ⇒ the second-difference proxy > 0
CC = {'band': 'test-custom-r', 'lam_aa': [3990.0, 4045.0, 4100.0],
      't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}           # a triangular passband (3 nodes)
ANCHOR18 = [{'band': 'test-custom-r', 'mag': 18.0, 'mag_system': 'AB', 'mag_err': 0.05}]


def _upload_body(flux=None, meta=None, anchor_rows=None, **over):
    body = {'spectrum': {'lam_aa': list(LAMS), 'flux': list(flux or FLUX),
                         'flux_err': None, 'meta': meta or {}},
            'bands': ['test-custom-r'], 'custom_curves': [dict(CC)],
            'weighting': 'photon'}
    if anchor_rows is not None:
        body['anchor_rows'] = anchor_rows
    body.update(over)
    return body


def _post(client, body):
    return _json(client.post('/api/specphot/photometry', json=body))


# 1. the upload-array path gives 200 + the flat-spectrum analytic solution (F-47 / Eq. (5))

def test_upload_flat_spectrum_direct_and_analytic_iso(client):
    'Fλ=const + no flux_unit (kind=absolute, a single upload key) ⇒ direct; λ_iso ≡ λ_pivot (the flat-spectrum analytic identity, F-47); f_mjy and mag satisfy Eq. (5).'
    _login(client)
    d = _post(client, _upload_body(flux=[F0] * 12,                      # a strictly flat spectrum
                                   meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    assert d['spectrum_source'] == 'upload' and d['spectrum_id'] is None
    assert d['mode_effective'] == 'direct'
    r = d['results'][0]
    assert r['curve_source'] == 'upload'
    assert r['curve_nodes'] == len(CC['lam_aa']) == 3        # Q-31: the node count is not the spectrum's pixel count
    assert r['lambda_iso_aa'] == pytest.approx(r['lambda_pivot_aa'], rel=1e-12)
    assert r['f_mjy'] == pytest.approx(10.0 ** ((C_AB_MJY_ZERO - r['mag']) / 2.5),
                                       rel=1e-12)            # Eq. (5), zeropoint 16.4 (F-7)
    assert 12.0 <= r['mag'] <= 27.0                          # m_syn within a reasonable domain


def test_upload_anchored_single_band_mag_equals_anchor(client):
    "the single-band anchored closed-form analytic solution: κ = g/f ⇒ mag = m_syn − 2.5log10 κ = the anchor magnitude (F-49's scaling direction scales_spectrum + F-11's flux-space GLS; derivable in place)."
    _login(client)
    d = _post(client, _upload_body(anchor_rows=ANCHOR18))
    assert d['mode_effective'] == 'anchored'
    assert d['results'][0]['mag'] == pytest.approx(18.0, rel=1e-9)
    assert d['results'][0]['mag_err_cal'] is not None        # anchored: σ_cal evaluable
    assert d['results'][0]['err_source']['mag_err_cal'] == 'closed_form'
    assert d['s_anchor']['n_bands_used'] == 1
    assert d['s_anchor']['chi2'] is None                     # F-12: a single band has no consistency check


def test_upload_curve_kind_unknown_warns_ca01(client):
    _login(client)
    d = _post(client, _upload_body(anchor_rows=ANCHOR18))
    r = d['results'][0]
    assert r['curve_kind'] == 'unknown'
    assert any(w.get('reason') == 'kind_unknown' for w in r['warnings'])   # TXT-2


def test_manual_anchor_without_mag_err_is_used(client):
    "U-41's manually-added-row editor has no mag_err field ⇒ manually added anchors must be able to take part in anchoring (rows without σ_obs are constrained only via C_syn, F-51); κ=g/f ⇒ the mag==anchor-magnitude identity still holds exactly. delta_m_err contains only the synthetic-side term and carries a CA-15 written explanation (the §4.2 delta_m row / TXT-23)."
    _login(client)
    anchor = [{'band': 'test-custom-r', 'mag': 18.0, 'mag_system': 'AB',
               'mjd': 53000.0}]                     # no mag_err key
    # a non-flat spectrum (σ_syn estimable): flat + no σ_obs would make C wholly singular ⇒ E-10 degenerate rejection
    d = _post(client, _upload_body(flux=[F0 * 1.3 * m for m in NOISE],
                                   anchor_rows=anchor))
    assert d['mode_effective'] == 'anchored'
    assert d['results'][0]['mag'] == pytest.approx(18.0, rel=1e-9)
    assert d['results'][0]['delta_m_err'] is not None
    assert any(w.get('reason') == 'anchor_mag_err_absent'
               for w in d['results'][0]['warnings'])


def test_row_level_no_overlap_others_return(client):
    "V-7: the spectrum not overlapping a band at all ⇒ that row emits no result while the rest return normally (a row-level E-04); the dropped band's warning joins the CA-05 family with the E-04 reason noted."
    _login(client)
    far = {'band': 'test-far-uv', 'lam_aa': [9000.0, 9050.0, 9100.0],
           't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}
    body = _upload_body(flux=[F0] * 12, meta={'flux_unit': 'erg/s/cm^2/Angstrom'},
                        bands=['test-custom-r', 'test-far-uv'],
                        custom_curves=[dict(CC), far])
    d = _post(client, body)
    assert [r['band'] for r in d['results']] == ['test-custom-r']
    ca05 = [w for w in d['warnings'] if w.get('code') == 'CA-05'
            and w.get('reason') == 'row_rejected_no_overlap']
    assert ca05 and 'test-far-uv' in ca05[0]['message']


# 2. non-anchored: σ_cal = null + a written reason (§3.5 / TXT-23, P0-4)

def test_direct_mode_mag_err_cal_is_null_with_reason(client):
    _login(client)
    d = _post(client, _upload_body(meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    r = d['results'][0]
    assert r['mag_err_cal'] is None                          # not 0 passed off
    assert r['err_source']['mag_err_cal'] == 'none'          # the TXT-23 vocabulary
    assert r['err_scope']['f_err_mjy'] == 'stat'             # total contains only the stat item
    assert r['err_scope']['delta_m_err'] == 'stat'
    assert any('written reason' in w.get('message', '') for w in r['warnings'])


# 3. validation rejections (either-or / upper limit / gate / enumeration; 400/501 explicit, 500 forbidden)

def test_q23_source_ambiguous(client):
    _login(client)
    body = _upload_body()
    body['spectrum_id'] = 1
    r = client.post('/api/specphot/photometry', json=body)
    assert r.status_code == 400 and _json(r)['reason'] == 'source_ambiguous'
    r = client.post('/api/specphot/photometry', json={})
    assert r.status_code == 400 and _json(r)['reason'] == 'source_ambiguous'


def test_q1_bands_limits(client):
    _login(client)
    r = client.post('/api/specphot/photometry', json=_upload_body(bands=[]))
    assert r.status_code == 400 and _json(r)['reason'] == 'too_many_bands'
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(bands=[f'b{i}' for i in range(C_MAX_BANDS + 1)]))
    assert r.status_code == 400 and _json(r)['reason'] == 'too_many_bands'


def test_q5_mono_requires_explicit_allow(client):
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, band_mode='mono'))
    assert r.status_code == 400 and _json(r)['reason'] == 'curve_missing'


def test_q27_diagnostics_true_is_501_p3c(client):
    "from P3c on, z_from_lines runs the real implementation + the M-6 gate (an upload's lambda_frame, when absent, is treated as vacuum and is not unknown ⇒ E-14 not triggered; the M-6 re-review table missing ⇒ 200 + a null gate block). The 501 fixed form and the two-state values are carried by test_l2_specphot_p3c.py; here we only verify the gate block's presence."
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, diagnostics={'z_from_lines': True}))
    d = _json(r)
    assert r.status_code == 200
    assert d['diagnostics']['z_from_lines']['verdict'] == 'disabled_line_frame_unverified'
    assert d['diagnostics']['z_from_lines']['z_fit'] is None
    assert 'M-6' in d['diagnostics']['z_from_lines']['reason']


def test_q27_diagnostics_non_bool_rejected(client):
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18,
                                      diagnostics={'z_from_lines': 'yes'}))
    assert r.status_code == 400 and _json(r)['reason'] == 'bad_enum'


def test_preprocess_p2_options_are_live_p2(client):
    'P2 slice 2c: the coaddition/smoothing arithmetic is in place (F-108/F-109) ⇒ smooth=3 allowed through and V-21\'s "decimate first, then judge" in effect: a 12-point spectrum coadded with k=2 ⇒ 6 complete blocks < C_MIN_PIXELS ⇒ a row-level E-04 too_few_pixels (400, V-7/V-13); a factor outside the table still gives E-14(rebin_factor) (the F-108① closed set). The 200 positive case for factor=2 (a 40-point corpus) and the numeric criteria belong to test_l1_specphot_preprocess_p2.py / test_l2_specphot_p2c.py.'
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, preprocess={'factor': 2}))
    d = _json(r)
    assert r.status_code == 400 and 'too_few_pixels' in json.dumps(d, ensure_ascii=False)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, preprocess={'smooth': 3}))
    assert r.status_code == 200 and _json(r)['preprocess']['identity'] is True
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, preprocess={'factor': 5}))
    assert r.status_code == 400 and _json(r)['reason'] == 'rebin_factor'


def test_mode_model_is_501_p2(client):
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, mode='model'))
    d = _json(r)
    assert r.status_code == 501 and d['phase'] == 'P2'


def test_f48_mag_system_st_rejected(client):
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, mag_system='ST'))
    d = _json(r)
    assert r.status_code == 400
    assert d['code'] == 'vega_or_st_unavailable' and d['reason'] == 'st_unavailable'


def test_spectrum_id_bad_type_is_400_not_500(client):
    _login(client)
    for bad in ('abc', 1.5, '1.5', True):
        r = client.post('/api/specphot/photometry', json={'spectrum_id': bad, 'bands': ['r']})
        d = _json(r)
        assert r.status_code == 400, bad
        assert d['code'] == 'bad_request_state', bad


def test_input_type_defenses(client):
    'bands not a list / mask not a list / mw not a dict / custom_curves not a list / anchor_bands not a list / a negative dt_tol_d ⇒ 400 (the E-14 family), not 500.'
    _login(client)
    cases = [
        (_upload_body(anchor_rows=ANCHOR18, bands='r'), 'bad_enum'),
        (_upload_body(anchor_rows=ANCHOR18, mask='4000-4100'), 'bad_enum'),
        (_upload_body(anchor_rows=ANCHOR18, mw=[1]), 'bad_enum'),
        (_upload_body(anchor_rows=ANCHOR18, custom_curves='x'), 'bad_enum'),
        (_upload_body(anchor_rows=ANCHOR18, anchor_bands='test-custom-r'), 'bad_enum'),
        (_upload_body(anchor_rows=ANCHOR18, dt_tol_d=-1.0), 'bad_enum'),
    ]
    for body, reason in cases:
        r = client.post('/api/specphot/photometry', json=body)
        d = _json(r)
        assert r.status_code == 400, d
        assert d['reason'] == reason, d


def test_q31_custom_curve_invalid_rejected(client):
    _login(client)
    bad = dict(CC, t=[0.0, 1.0])                 # the lam/t equal-length violation
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, custom_curves=[bad]))
    d = _json(r)
    assert r.status_code == 400 and d['reason'] == 'curve_invalid'


def test_q31_unregistered_band_via_custom_curve_ok(client):
    "Q-31 semantics (this implementation's discretion): custom_curves are merged first and missing bands checked afterwards ⇒ unregistered bands usable; overriding registered bands is also allowed but discernible via the curve_source='upload' echo (not silent)."
    _login(client)
    body = _upload_body(anchor_rows=ANCHOR18)
    d = _post(client, body)
    assert d['results'][0]['curve_source'] == 'upload'
    # overriding the registered band 'V': the echo is upload and the node count = the value carried in the request body
    body_v = {'spectrum': dict(body['spectrum']), 'bands': ['V'],
              'custom_curves': [dict(CC, band='V')],
              'anchor_rows': [{'band': 'V', 'mag': 18.0, 'mag_system': 'AB',
                               'mag_err': 0.05}]}
    d_v = _post(client, body_v)
    assert d_v['results'][0]['curve_source'] == 'upload'
    assert d_v['results'][0]['curve_nodes'] == 3


def test_q6_vega_with_unregistered_vega2ab_rejected(client):
    _login(client)
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(anchor_rows=ANCHOR18, mag_system='Vega'))
    d = _json(r)
    assert r.status_code == 400
    assert d['code'] == 'vega_or_st_unavailable' and d['reason'] == 'vega_unavailable'


# 4. upload normalization (V-3a / V-20 / F-77 / F-79②)

def test_v3a_string_numbers_normalized_same_result(client):
    'JSON string numbers normalized value by value through _to_float (V-3a): the same analytic solution as for numeric input.'
    _login(client)
    d_num = _post(client, _upload_body(anchor_rows=ANCHOR18))
    body_str = _upload_body(anchor_rows=ANCHOR18)
    body_str['spectrum']['lam_aa'] = [str(x) for x in LAMS]
    body_str['spectrum']['flux'] = [repr(f) for f in FLUX]
    d_str = _post(client, body_str)
    assert d_str['results'][0]['mag'] == pytest.approx(18.0, rel=1e-9)
    assert d_str['results'][0]['mag'] == pytest.approx(d_num['results'][0]['mag'], rel=1e-9)


def test_upload_nonnumeric_row_counted_not_500(client):
    'containing 1 unparseable flux row ⇒ counted and dropped per the read-side discipline (CA-10 / n_dropped), not 500.'
    _login(client)
    flux = list(FLUX)
    flux[3] = 'garbage'
    d = _post(client, _upload_body(flux=flux, anchor_rows=ANCHOR18))
    assert d['read_stats']['n_dropped'] == 1
    assert any(w['code'] == 'CA-10' for w in d['warnings'])
    assert d['results'][0]['mag'] == pytest.approx(18.0, rel=1e-9)


def test_upload_too_few_parseable_points_rejected(client):
    'after dropping, < C_MIN_UPLOAD_POINTS ⇒ E-14 (Q-26), not 500.'
    _login(client)
    flux = list(FLUX)
    for i in range(12 - C_MIN_UPLOAD_POINTS + 1):
        flux[i] = None
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(flux=flux, anchor_rows=ANCHOR18))
    d = _json(r)
    assert r.status_code == 400 and d['reason'] == 'too_few_points'


def test_upload_meta_bad_types_rejected(client):
    _login(client)
    for meta in ({'mjd': 'abc'}, {'z': 'abc'}, {'ra_deg': 'garbage'},
                 {'dec_deg': 95.0}):
        r = client.post('/api/specphot/photometry',
                        json=_upload_body(anchor_rows=ANCHOR18, meta=meta))
        d = _json(r)
        assert r.status_code == 400, meta
        assert d['code'] == 'bad_request_state', meta
        assert d['reason'] in ('bad_enum', 'bad_coordinates'), meta


def test_upload_coords_valid_and_ca34_default_frame(client):
    _login(client)
    d = _post(client, _upload_body(anchor_rows=ANCHOR18,
                                   meta={'ra_deg': 188.7362, 'dec_deg': -5.102}))
    assert d['meta']['ra_deg'] == pytest.approx(188.7362)
    assert d['meta']['dec_deg'] == pytest.approx(-5.102)
    assert d['meta_provenance']['ra_deg'] == 'user'
    # lambda_frame absent ⇒ treated as vacuum and CA-34 necessarily flagged (an assumed value, TXT-21)
    assert any(w['code'] == 'CA-34' for w in d['warnings'])


def test_upload_lambda_frame_air_converted_once(client):
    'F-79②: air ⇒ wavconvert converts to vacuum exactly once, lambda_frame echoes vacuum.'
    _login(client)
    d = _post(client, _upload_body(anchor_rows=ANCHOR18,
                                   meta={'lambda_frame': 'air'}))
    assert d['lambda_frame_converted'] == 'air_to_vac'
    assert d['meta']['lambda_frame'] == 'vacuum'
    assert d['n_below_convert'] == 0               # all points ≥ CONVERT_MIN_A=2000


def test_upload_lambda_frame_unknown_ca34(client):
    _login(client)
    d = _post(client, _upload_body(anchor_rows=ANCHOR18,
                                   meta={'lambda_frame': 'unknown'}))
    assert d['meta']['lambda_frame'] == 'unknown'
    assert any(w['code'] == 'CA-34' for w in d['warnings'])


# 5. caching (ST-3 / F-80① dict serialization)

def test_cache_hit_consistent_and_anchor_value_changes_key(client):
    'the same request twice ⇒ the same cached response; a changed mag value in anchor_rows ⇒ a different key ⇒ a different mag (the dict must be serialized as sorted (key,value) pairs; otherwise value changes go undetected and the wrong cache entry is hit).'
    _login(client)
    d1 = _post(client, _upload_body(anchor_rows=ANCHOR18))
    d2 = _post(client, _upload_body(anchor_rows=ANCHOR18))
    assert d1 == d2
    anchor19 = [dict(ANCHOR18[0], mag=19.0)]
    d3 = _post(client, _upload_body(anchor_rows=anchor19))
    assert d3['results'][0]['mag'] == pytest.approx(19.0, rel=1e-9)
    assert d3['results'][0]['mag'] != pytest.approx(d1['results'][0]['mag'])


# 6. constant wiring (§7.6)

def test_constants_wired():
    from specphot import constants
    assert constants.C_MAX_BANDS == 16                       # §7.6 / Q-1
    assert constants.C_ENDPOINT_TIMEOUT_S == 2.0             # the §7.6 light tier (S1)


# 7. the ST-5 hard timeout (E-11 / 504, A-3's explicit jsonify)

def test_st5_timeout_returns_504_and_releases_gate(client, monkeypatch):
    "the deadline forced to expire ⇒ 504 + code=compute_timeout (not 500); the gate already released (a subsequent identical request returns normally, no more 429). The monkeypatch replaces only the time binding in the photometry module's namespace and does not affect other time consumers in the process."
    import types
    _login(client)
    import specphot.photometry as pm
    # distinct fluxes ⇒ a different spec_hash ⇒ bypassing the result cache already written by other tests (ST-3)
    uniq = [F0 * (1.0 + 1e-9)] * 12
    # the fake clock advances +1e6 s per call: after the first call (which sets the deadline), any subsequent phase check necessarily times out
    clock = {'t': 0.0}
    monkeypatch.setattr(pm, 'time', types.SimpleNamespace(
        monotonic=lambda: (clock.update(t=clock['t'] + 1.0e6) or clock['t'])))
    r = client.post('/api/specphot/photometry',
                    json=_upload_body(flux=uniq,
                                      meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    assert r.status_code == 504
    d = _json(r)
    assert d['code'] == 'compute_timeout'
    monkeypatch.undo()
    d2 = _post(client, _upload_body(flux=uniq,
                                    meta={'flux_unit': 'erg/s/cm^2/Angstrom'}))
    assert d2['spectrum_source'] == 'upload'    # the gate released ⇒ not 429


# 8. the gapped-spectrum regression (W-22 P0: read_stats.gaps is a [lo,hi] pair, not a dict)

def test_gapped_spectrum_gap_bridged_not_500(client):
    "a large gap left between two spectrum segments with the passband spanning it ⇒ 200 and gap_bridged=true; the regression pins down the gaps element shape (a [lo,hi] pair; g.get('lam0') was once misused, causing 500s)."
    _login(client)
    lams = [4000.0 + 40.0 * i for i in range(10)] + [6000.0 + 40.0 * i for i in range(10)]
    noise20 = NOISE + [1.1, 0.7, 1.3, 0.9, 1.2, 0.8, 1.0, 0.75]
    flux = [F0 * m for m in noise20]                    # a non-flat spectrum ⇒ the proxy σ estimable
    cc = {'band': 'test-span-gap', 'lam_aa': [4200.0, 5300.0, 6400.0],
          't': [0.0, 1.0, 0.0], 'curve_kind': 'unknown'}
    body = _upload_body(flux=flux, bands=['test-span-gap'],
                        custom_curves=[cc],
                        meta={'flux_unit': 'erg/s/cm^2/Angstrom'})
    body['spectrum']['lam_aa'] = lams                    # _upload_body defaults to 12 points; here swapped for a 20-point two-segment one
    d = _post(client, body)
    assert d['spectrum_source'] == 'upload'
    r = d['results'][0]
    assert r['gap_bridged'] is True
    assert r['n_used_pixels'] >= 8                       # C_MIN_PIXELS


def test_anchored_fit_empty_anchor_set_is_e10():
    'found during the final-acceptance spot check: an empty anchor set entering anchored_fit ⇒ must fail cleanly with E-10/409; a 500 from np.linalg.cond on an empty array (LinAlgError) is not allowed (a defense-in-depth guard).'
    import numpy as np
    from specphot import fluxcal
    with pytest.raises(Exception) as ei:
        fluxcal.anchored_fit([], [], np.empty((0, 0)))
    assert 'E-10' in str(ei.value) or 'the anchor set is empty' in str(ei.value).lower()
