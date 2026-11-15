'L2: specphot\'s **P2c closing acceptance** — the diagnostics enhancement\'s S1/S2-side three keys (02b §3.12 / §9\'s P2c row). T-49 resp_perturb (F-83): perturb_n 60 → 240 ⇒ mag_err_resp\'s relative change < 20% (the pure-function layer, with the seed derived per (spec_hash, band, group number) ⇒ deterministic); with the switch off resp_method stays \'lower_bound\' forever, and on it becomes \'perturbation\' with the group count echoed; once on, mag_err_resp ≥ the lower-bound value (the perturbation must never shrink the error; CA-39 reachable). T-50 beta_matrix + anchor_reinsert (F-82/F-84): a pure power law + a single-band outlier anchor ⇒ that cell\'s β_ij exceeds 3σ_β with CA-40 reachable and the matrix\'s permanent causal_use=\'diagnostic_only\'; m_syn_local differs from the main mag column while the main column is unchanged (the local correction must never flow back, F-11). T-48\'s second half (the testable part this phase): each of the three keys on alone ⇒ only the diagnostics{} sub-keys and warnings[] grow (resp_perturb additionally switches the mag_err_resp/resp_method two columns per T-49\'s original text; anchor_reinsert additionally takes the m_syn_local column from null to a value — both §4.3\'s appended column slots/stated exceptions), with the other main result columns\' names and values unchanged; the all-off identity (all six keys false byte-identical to the baseline) is carried by test_l2_specphot_p1_acceptance.py\'s T-48①. W-32\'s first half, the server-auto verifiable part: the identity + the single-on increments + CA-39/CA-40\'s tiers reachable; the frontend half\'s source-level scan (P3c badges disabled + tooltips pointing to the phase + the new columns/scale copy beside each item + groupOf tiering) comes at the end of this file. P2c\'s closing review (P1-1/P1-2/P2-1): σ_β\'s κ* covariance tiered by participation (+2/0/−2·Var(κ)_mag, with pure-function + GLS Monte-Carlo + API three-layer magnitude/direction asserts); color_err_cal changed to §3.9.3.1\'s leverage form (the same κ* cancels exactly to 0.0 / null + TXT-23\'s written reason); CA-02\'s copy tiered by resp_method. Q-27: the P3c three keys stay 501 phase=\'P3c\' (per-key gating); diagnostics accepts booleans only. Meta-criteria (§10.1): the randomized criterion\'s seed = 20260927; the synthetic spectrum is a noiseless pure power law (T-50\'s "pure power law" premise), with the outlier\'s +0.6 mag located by scanning inside the dual-reachable window of |β| > 3σ_β and CA-40. Read-only tests: uploads never written to disk, no DB writes (T-24\'s snapshot convention unchanged).'
import json
import math
import os
import sys
import time

import numpy as np
import pytest

from app import create_app

import specphot
from specphot import diagnostics as DIAG
from specphot import fluxcal
from specphot.constants import C_AA_PER_S, C_SHAPE_PERT_EPS, C_SHAPE_PERT_P

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FRONT_SPECPHOT = os.path.join(_REPO_ROOT, 'frontend', 'js', 'specphot')
sys.path.insert(0, os.path.join(_REPO_ROOT, 'backend'))

SEED = 20260927
P2C_KEYS = ('beta_matrix', 'resp_perturb', 'anchor_reinsert')
P3C_KEYS = ('z_from_lines', 'frame_probe', 'sky_subtract')


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _json(resp):
    return json.loads(resp.get_data(as_text=True))


def _login(client, name='p2c-diagnostics-tester'):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = name
        s['role'] = 'user'


def _clear_result_cache():
    with specphot._cache_lock:
        specphot._result_cache.clear()


# Synthetic fixture: noiseless pure power law (Fν cgs, AB magnitudes inside the sane domain) + three 60-node
# Gaussian passbands (resp_perturb needs this: a 3-node triangular curve degenerates under shape perturbation, see the T-49 case note)
A_FNU = 10 ** (-(16.0 + 48.6) / 2.5)          # m_AB ≈ 16 at the pivot (inside the sane domain)
BETA_TRUE, Z_TRUE = 0.8, 0.0
LAMS = [4000.0 + 5.0 * i for i in range(260)]  # 4000–5295 Å
MJD = 60000.0
BANDS = {'d-b1': (4100.0, 250.0), 'd-b2': (4600.0, 250.0), 'd-b3': (5100.0, 250.0)}


def _powerlaw_flux():
    lam = np.asarray(LAMS, dtype=float)
    nu = C_AA_PER_S / lam
    fnu = A_FNU * (nu / (C_AA_PER_S / 4650.0)) ** (-BETA_TRUE)
    return (fnu * C_AA_PER_S / lam ** 2).tolist()      # Fλ cgs (observer frame, z=0)


def _custom_curves():
    out = []
    for b, (c, w) in BANDS.items():
        x = np.linspace(c - 2.5 * w, c + 2.5 * w, 60)
        t = np.exp(-0.5 * ((x - c) / w) ** 2)
        out.append({'band': b, 'lam_aa': x.tolist(), 't': t.tolist(),
                    'curve_kind': 'unknown'})
    return out


def _anchors(outlier=None):
    'Three manually added band anchors (AB, with mjd ⇒ cells form within the F-61 tolerance); magnitudes strictly follow the pure power-law colors of the spectrum: Fν ∝ ν^−β = λ^+β ⇒ m decreases with λ, mag_i = C − 2.5β·log10(λ_i/λ_ref) (clean cells give ΔC_obs − ΔC_syn ≈ 0 ⇒ the reachability of CA-40 comes only from the outlier anchor); the outlier band gets a uniform +0.6 mag offset.'
    rows = []
    for b in BANDS:
        mag = 16.0 - 2.5 * BETA_TRUE * math.log10(BANDS[b][0] / BANDS['d-b1'][0])
        rows.append({'band': b, 'mag': mag + (0.6 if b == outlier else 0.0),
                     'mag_system': 'AB', 'mag_err': 0.05, 'mjd': MJD})
    return rows


def _body(anchor_rows, **over):
    body = {'spectrum': {'lam_aa': list(LAMS), 'flux': _powerlaw_flux(),
                         'flux_err': None,
                         'meta': {'mjd': MJD, 'category': 'other'}},
            'bands': list(BANDS), 'custom_curves': _custom_curves(),
            'weighting': 'photon', 'anchor_rows': anchor_rows}
    body.update(over)
    return body


def _post(client, body):
    _clear_result_cache()
    r = client.post('/api/specphot/photometry', json=body)
    assert r.status_code == 200, _json(r)
    return _json(r)


def _main_part(resp):
    'T-48 comparison domain: diagnostics{} (always present, not in the domain) and warnings[] (append-only) are excluded.'
    return {k: v for k, v in resp.items() if k not in ('diagnostics', 'warnings')}


# T-48① (regression for this cycle): with all off, still byte-identical + the P3c per-key gate

def test_t48_all_off_still_byte_identical(client):
    _login(client)
    body = _body(_anchors())
    base = _post(client, body)
    assert base['diagnostics'] == {}
    for dg in ({}, {k: False for k in P2C_KEYS + P3C_KEYS}):
        r2 = _post(client, dict(body, diagnostics=dg))
        assert json.dumps(_main_part(base), sort_keys=True) == \
            json.dumps(_main_part(r2), sort_keys=True)
        assert r2['diagnostics'] == {}
        assert r2['warnings'] == base['warnings']


def test_q27_p3c_gate_state(client):
    'Post-P3c settled state of the Q-27 per-key gate: the consumer of sky_subtract is U-31 in S3 step 1 (F-86), which this S1/S2 photometry path does not accept ⇒ still 501 (points the way, does not pass off); z_from_lines/frame_probe go through the real implementation + the M-6 gate (null block), carried by the two states of test_l2_specphot_p3c.py.'
    _login(client)
    _clear_result_cache()
    r = client.post('/api/specphot/photometry',
                    json=dict(_body(_anchors()), diagnostics={'sky_subtract': True}))
    d = _json(r)
    assert r.status_code == 501 and d['phase'] == 'P3c'
    assert d.get('reason') == 'sky_subtract_use_u31'


# ═══ T-49：resp_perturb（F-83） ═══════════════════════════════════════════

def test_t49_resp_perturb_api_contract(client):
    'With the switch off, always lower_bound; turning it on switches to perturbation + echoes the group count + CA-39; when on, mag_err_resp ≥ the lower-bound value; apart from mag_err_resp/resp_method/diagnostics/warnings, everything else matches the baseline item by item (the explicit exception domain of T-48).'
    _login(client)
    body = _body(_anchors())
    base = _post(client, body)
    assert all(r['resp_method'] == 'lower_bound' for r in base['results'])
    on = _post(client, dict(body, diagnostics={'resp_perturb': True}))
    rp = on['diagnostics']['resp_perturb']
    assert rp['resp_method'] == 'perturbation'
    assert rp['perturb_n'] == C_SHAPE_PERT_P and rp['perturb_n_requested'] == C_SHAPE_PERT_P
    assert rp['downscaled'] is False and rp['eps'] == C_SHAPE_PERT_EPS
    assert all(r['resp_method'] == 'perturbation' for r in on['results'])
    for rb, ro in zip(base['results'], on['results']):
        assert ro['mag_err_resp'] >= rb['mag_err_resp'], (rb['band'], 'CA-39')
    # CA-02 messages are tiered by resp_method (§5.4; P2c review P2-1)
    for r in base['results']:
        ca02 = next(w for w in r['warnings'] if w['code'] == 'CA-02')
        assert ca02['message'] == 'σ_resp is the lower bound of the difference between the two weightings (F-57)'
    for r in on['results']:
        ca02 = next(w for w in r['warnings'] if w['code'] == 'CA-02')
        assert ca02['message'] == 'σ_resp is the larger of the perturbation scatter and the lower bound of the difference between the two weightings (F-83)'
    # All remaining keys (including the main quantities mag/f_mjy/mag_err_stat/mag_err_cal/delta_m*) unchanged
    b2 = json.loads(json.dumps(_main_part(base)))
    o2 = json.loads(json.dumps(_main_part(on)))
    for rb, ro in zip(b2['results'], o2['results']):
        rb.pop('mag_err_resp'), ro.pop('mag_err_resp')
        rb.pop('resp_method'), ro.pop('resp_method')
        # Row-level CA-02 messages are tiered by resp_method (P2-1, §5.4) ⇒ together with resp_method
        # they belong to the same "convention change" action and leave the comparison domain together
        rb['warnings'] = [w for w in rb['warnings'] if w['code'] != 'CA-02']
        ro['warnings'] = [w for w in ro['warnings'] if w['code'] != 'CA-02']
    assert b2 == o2
    # warnings append-only: the prefix equals the baseline, and the additions include CA-39
    assert on['warnings'][:len(base['warnings'])] == base['warnings']
    assert any(w['code'] == 'CA-39' for w in on['warnings'][len(base['warnings']):])


def test_t49_perturb_n_60_vs_240_within_20pct():
    'T-49 first half (pure-function layer): perturb_n 60 → 240 ⇒ the relative change of mag_err_resp < 20%. 60-node Gaussian passband (a 3-node curve degenerates under low-frequency shape perturbation: single-point peak scaling is absorbed by the zeroth-order homogeneity of F-1); seeds are derived from (spec_hash, band, group number) ⇒ deterministic and recomputable.'
    lam = np.asarray(LAMS, dtype=float)
    flux = np.asarray(_powerlaw_flux())
    defs = {c['band']: {'lam': c['lam_aa'], 't': c['t']} for c in _custom_curves()}
    s60, _i60 = DIAG.resp_perturb(lam, flux, defs, list(defs), weighting='photon',
                                  mask_ranges=None,
                                  sigma_lnl={b: 0.02 for b in defs},
                                  seed_base=SEED, deadline=time.monotonic() + 30)
    s240, _i240 = DIAG.resp_perturb(lam, flux, defs, list(defs), weighting='photon',
                                    mask_ranges=None,
                                    sigma_lnl={b: 0.02 for b in defs},
                                    seed_base=SEED, deadline=time.monotonic() + 30,
                                    p_req=240)
    for b in defs:
        assert s60[b] is not None and s240[b] is not None, b
        assert abs(s240[b] - s60[b]) < 0.2 * s60[b], b
    # Determinism: same seed twice gives bit-identical results (same family as F-93⑤)
    s60b, _ = DIAG.resp_perturb(lam, flux, defs, list(defs), weighting='photon',
                                mask_ranges=None, sigma_lnl={b: 0.02 for b in defs},
                                seed_base=SEED, deadline=time.monotonic() + 30)
    assert s60b == s60
    # Reasonable magnitude: a shape error of C_SHAPE_PERT_EPS=0.05 gives a color term at the 1e-3 mag level (the F-17 message)
    assert 0.0 < s60['d-b1'] < 0.05


# ═══ T-50：beta_matrix + anchor_reinsert（F-82/F-84） ═════════════════════

def test_t50_outlier_anchor_flags_cell_and_ca40(client):
    "Pure power law + a single-band outlier anchor ⇒ cells containing the outlier band have |β| > 3σ_β, CA-40 is reachable, causal_use='diagnostic_only' is persistent; m_syn_local differs from the main-column mag but the main column is unchanged."
    _login(client)
    clean = _post(client, _body(_anchors()))          # Clean anchors: no diagnostics, no CA-40
    assert clean['diagnostics'] == {}
    body_out = _body(_anchors(outlier='d-b2'))
    out = _post(client, dict(body_out, diagnostics={'beta_matrix': True,
                                                    'anchor_reinsert': True}))
    bm = out['diagnostics']['beta_matrix']
    assert bm['causal_use'] == 'diagnostic_only'
    assert 'must not be reported as a physical β' in bm['note'] and 'discovering inconsistencies' in bm['note']
    cells = {(c['band_i'], c['band_j']): c for c in bm['cells']}
    assert set(cells) == {('d-b1', 'd-b2'), ('d-b1', 'd-b3'), ('d-b2', 'd-b3')}
    # Cells containing the outlier band have |β| beyond 3σ_β; clean cells (d-b1,d-b3) do not
    hot = [c for c in cells.values()
           if 'd-b2' in (c['band_i'], c['band_j'])]
    assert hot and all(abs(c['beta']) > 3.0 * c['sigma_beta'] for c in hot)
    cool = cells[('d-b1', 'd-b3')]
    assert abs(cool['beta']) <= 3.0 * cool['sigma_beta']
    assert any(w['code'] == 'CA-40' for w in out['warnings'])
    # anchor_reinsert: the outlier band's m_syn_local = the locally corrected value ≠ the main-column mag
    ar = out['diagnostics']['anchor_reinsert']
    assert ar['causal_use'] == 'diagnostic_only'
    by_band = {c['band']: c for c in ar['cells']}
    row_b2 = next(r for r in out['results'] if r['band'] == 'd-b2')
    assert row_b2['m_syn_local'] is not None
    assert row_b2['m_syn_local'] != row_b2['mag']          # T-50: different values
    assert abs(row_b2['m_syn_local'] - row_b2['m_obs']) < 1e-9   # Local correction in place
    assert 0.0 < by_band['d-b2']['shrink_1_minus_h'] < 1.0       # (1−h_i) side by side
    # Main column unchanged: same outlier input, diagnostics all off vs on, identical item by item (except the m_syn_local column)
    base = _post(client, body_out)
    bc = json.loads(json.dumps(_main_part(base)))
    oc = json.loads(json.dumps(_main_part(out)))
    for rb, ro in zip(bc['results'], oc['results']):
        rb.pop('m_syn_local'), ro.pop('m_syn_local')
    assert bc == oc
    assert out['warnings'][:len(base['warnings'])] == base['warnings']


def test_t50_anchor_reinsert_requires_anchored(client):
    'When not anchored (direct), the premise of F-84 does not hold ⇒ m_syn_local is always null + a written reason (same family as TXT-23); the main results are unchanged and there is no 500.'
    _login(client)
    body = _body(_anchors(), mode='direct',
                 spectrum={'lam_aa': list(LAMS), 'flux': _powerlaw_flux(),
                           'flux_err': None,
                           'meta': {'mjd': MJD, 'category': 'other',
                                    'flux_unit': 'erg/s/cm^2/Angstrom'}},
                 diagnostics={'anchor_reinsert': True})
    out = _post(client, body)
    assert out['mode_effective'] == 'direct'
    ar = out['diagnostics']['anchor_reinsert']
    assert ar['causal_use'] == 'diagnostic_only'
    assert all(c['m_syn_local'] is None for c in ar['cells'])
    assert 'mode_effective=direct' in ar['note']
    assert all(r['m_syn_local'] is None for r in out['results'])


def test_t50_beta_matrix_without_eligible_pairs(client):
    'Anchor without an epoch (the F-77 no_time branch) ⇒ no cells can form: cells=[], note present, no 500.'
    _login(client)
    rows = [{'band': b, 'mag': 16.0, 'mag_system': 'AB', 'mag_err': 0.05}
            for b in BANDS]                          # no mjd
    out = _post(client, _body(rows, diagnostics={'beta_matrix': True}))
    bm = out['diagnostics']['beta_matrix']
    assert bm['cells'] == [] and bm['causal_use'] == 'diagnostic_only'
    assert not any(w['code'] == 'CA-40' for w in out['warnings'])


# P2c review close-out (P1-1/P1-2): the κ* covariance of σ_β is tiered by participation +
# color_err_cal changed to the §3.9.3.1 leverage form (exact cancellation with the same κ*)

def test_p1_sigma_beta_cov_split_by_participation():
    'P1-1 pure-function layer: the κ* covariance term is tiered by the participation of the two rows (the first-order exact form of the F-94⑤ "-2Cov for the same band pair") — both participate: +2Var(κ)_mag (GLS residuals are anti-correlated); exactly one participates: 0; neither participates: −2Var(κ)_mag (each row\'s delta_m_err contains +Var(κ), which cancels exactly). The same physical configuration (var_in=2.5e-3, Var(κ)_mag=1e-3 ⇒ h=0.4, via the identity h·var_in=Var(κ)) gives the same true value σ_β²·lg² = 5e-3 under all three accountings; the old implementation wrote −2 for participating pairs ⇒ 1e-3 (a systematic underestimate). color_err_cal: with both rows\' σ_cal present ⇒ exact cancellation to 0.0; if any row is null ⇒ null + note with a written reason (TXT-23).'
    lg = math.log10(4600.0 / 4100.0)
    v_kappa, var_in = 1.0e-3, 2.5e-3
    h = v_kappa / var_in                       # F-56 identity: h_i·var_in = Var(κ)_mag
    dm2 = {'part': var_in * (1.0 - h), 'non': var_in + v_kappa}

    def row(band, part):
        return {'band': band, 'pivot_aa': 4100.0 if band == 'a' else 4600.0,
                'mag': 16.0, 'm_obs': 16.0, 'm_obs_mjd': 60000.0,
                'mag_err_stat': None, 'mag_err_resp': None,
                'mag_err_cal': math.sqrt(v_kappa),
                'delta_m_err': math.sqrt(dm2['part' if part else 'non']),
                'participating': part}

    cells, cross_expect = {}, {'pp': 2.0 * v_kappa, 'mx': 0.0, 'nn': -2.0 * v_kappa}
    for name, pa, pb in (('pp', True, True), ('mx', True, False),
                         ('nn', False, False)):
        block, _ = DIAG.beta_matrix([row('a', pa), row('b', pb)], 60000.0, 3.0,
                                    var_kappa_mag=v_kappa)
        cells[name] = block['cells'][0]
    for name, c in cells.items():
        dm_sum = (dm2['part' if name != 'nn' else 'non']
                  + (dm2['part'] if name == 'pp' else dm2['non']))
        # All three accountings return exactly to the same true value (review: the participating-pair old value of the 0.00135 kind ⇒ the true 0.00405 kind)
        assert c['sigma_beta'] ** 2 * lg ** 2 == pytest.approx(
            dm_sum + cross_expect[name], rel=1e-12), name
        # Direction assertion: the sign/value of cross is checked tier by tier
        assert c['sigma_beta'] ** 2 * lg ** 2 - dm_sum \
            == pytest.approx(cross_expect[name], rel=1e-12), name
    # Both rows' σ_cal present ⇒ the same κ* cancels exactly in the color (P1-2, closed form 0.0)
    assert all(c['color_err_cal'] == 0.0 for c in cells.values())
    # Any row with mag_err_cal=null ⇒ color_err_cal=null + a TXT-23 written reason (P1-2)
    r = row('b', True)
    r['mag_err_cal'] = None
    block_nocal, _ = DIAG.beta_matrix([row('a', True), r], 60000.0, 3.0,
                                      var_kappa_mag=v_kappa)
    assert block_nocal['cells'][0]['color_err_cal'] is None
    assert 'TXT-23' in block_nocal['note'] and 'cancel exactly' in block_nocal['note']


def test_p1_sigma_beta_matches_gls_monte_carlo():
    'P1-1 empirical layer: three bands, equal weights, all participating (review case) — the Var(ΔC) of the GLS Monte Carlo agrees with the σ_β²·lg² of DIAG.beta_matrix (rel 5%). True value = 2·var_in·(1−1/3) + 2·Var(κ)_mag = 0.005; the old convention (−2Var(κ)) gives 0.001667 (an underestimate by √3, the same kind as the factor-of-three ratio of the assessed 0.00135 vs 0.00405). Fixed seed ⇒ deterministic.'
    mag_per_lnf = 2.5 / math.log(10.0)
    sig_mag, n, ntrial = 0.05, 3, 40000
    f = np.ones(n)
    c_mat = np.diag((f * sig_mag / mag_per_lnf) ** 2)
    rng = np.random.default_rng(SEED)
    dms = np.empty((ntrial, n))
    for t in range(ntrial):
        g = f * np.exp(rng.normal(0.0, sig_mag / mag_per_lnf, size=n))
        k = fluxcal.anchored_fit(f.tolist(), g.tolist(), c_mat)['value']
        # dm_i = m_obs − (m_syn − MAG·ln κ*): κ* is solved in real time from the same batch of GLS weights
        dms[t] = -mag_per_lnf * np.log(g) + mag_per_lnf * math.log(k)
    rows = [{'band': f'b{i}', 'pivot_aa': p, 'mag': 16.0, 'm_obs': 16.0,
             'm_obs_mjd': 60000.0, 'mag_err_stat': None, 'mag_err_resp': None,
             'mag_err_cal': math.sqrt(sig_mag ** 2 / 3.0),
             'delta_m_err': math.sqrt(sig_mag ** 2 * (1.0 - 1.0 / 3.0)),
             'participating': True}
            for i, p in enumerate((4100.0, 4600.0, 5100.0))]
    block, _ = DIAG.beta_matrix(rows, 60000.0, 3.0,
                                var_kappa_mag=sig_mag ** 2 / 3.0)
    c12 = next(c for c in block['cells'] if c['band_i'] == 'b0' and c['band_j'] == 'b1')
    lg = math.log10(4600.0 / 4100.0)
    emp = float(np.var(dms[:, 0] - dms[:, 1]))
    assert c12['sigma_beta'] ** 2 * lg ** 2 == pytest.approx(emp, rel=0.05)
    assert c12['sigma_beta'] ** 2 * lg ** 2 == pytest.approx(0.005, rel=0.01)


def test_t50_sigma_beta_magnitude_and_color_cal_anchored(client):
    'P1-1/P1-2 API layer: three bands, equal weights, all participating, anchor σ=0.05, flux_err=None (σ_stat=null, C diagonal) ⇒ each cell has σ_β²·lg² = δm_i²+δm_j²+resp²+2·Var(κ)_mag, where the equal-weight identity gives h_i=1/3, Var(κ)_mag=0.05²/3 ⇒ σ_β(d-b1,d-b2)≈1.41 (old convention ≈0.82, an underestimate by √3); color_err_cal = 0.0 (exact cancellation with the same κ*).'
    _login(client)
    out = _post(client, _body(_anchors(), diagnostics={'beta_matrix': True}))
    rows = {r['band']: r for r in out['results']}
    bm = out['diagnostics']['beta_matrix']
    me2 = 0.05 ** 2
    assert len(bm['cells']) == 3
    for c in bm['cells']:
        ri, rj = rows[c['band_i']], rows[c['band_j']]
        lg = math.log10(rj['lambda_pivot_aa'] / ri['lambda_pivot_aa'])
        # Var(κ)_mag = me²/3 is only the equal-weight ideal: the anchor magnitudes (analytic power-law form) and the synthetic magnitudes
        # (truncated Gaussian passband integrals) give per-band κ_i = g_i/f_i with first-order discretization ⇒ h_i/Var(κ) has
        # a relative deviation at the 1e-4 level; the assertion takes 5e-3 (exactness is guarded at the pure-function/MC layers)
        pred = (ri['delta_m_err'] ** 2 + rj['delta_m_err'] ** 2
                + (ri['mag_err_resp'] or 0.0) ** 2
                + (rj['mag_err_resp'] or 0.0) ** 2 + 2.0 * (me2 / 3.0))
        assert c['sigma_beta'] ** 2 * lg ** 2 == pytest.approx(pred, rel=5e-3)
        assert c['color_err_cal'] == 0.0
        # Direction: the κ* covariance term of a participating pair is positive (inflating σ_β), not the old convention's −2Var(κ)
        assert c['sigma_beta'] ** 2 * lg ** 2 > (ri['delta_m_err'] ** 2
                                                 + rj['delta_m_err'] ** 2)
    c12 = next(c for c in bm['cells']
               if (c['band_i'], c['band_j']) == ('d-b1', 'd-b2'))
    lg12 = math.log10(rows['d-b2']['lambda_pivot_aa']
                      / rows['d-b1']['lambda_pivot_aa'])
    assert c12['sigma_beta'] == pytest.approx(math.sqrt(0.005) / lg12, rel=5e-3)


def test_t50_two_band_pair_kappa_cancels_to_noise_residual(client):
    'P1-1 API layer (review case): a two-band equal-weight participating pair — n=2, h=1/2 ⇒ the κ term cancels completely in the color, σ_β²·lg² = 2·var_in + resp² (pure per-band noise residual, ≈0.005); the old convention (−2Var(κ)) gives exactly 0 here.'
    _login(client)
    out = _post(client, _body(_anchors()[:2], diagnostics={'beta_matrix': True}))
    rows = {r['band']: r for r in out['results']}
    bm = out['diagnostics']['beta_matrix']
    assert len(bm['cells']) == 1
    c = bm['cells'][0]
    ri, rj = rows[c['band_i']], rows[c['band_j']]
    lg = math.log10(rj['lambda_pivot_aa'] / ri['lambda_pivot_aa'])
    var_in = 0.05 ** 2
    # First-order discretization of κ_i ⇒ h_i/Var(κ) has a relative deviation of about the 1e-4 level from the equal-weight ideal (exactness guarded
    # at the pure-function/MC layers); the assertion takes 5e-3
    pred = (ri['delta_m_err'] ** 2 + rj['delta_m_err'] ** 2
            + (ri['mag_err_resp'] or 0.0) ** 2
            + (rj['mag_err_resp'] or 0.0) ** 2 + 2.0 * (var_in / 2.0))
    assert c['sigma_beta'] ** 2 * lg ** 2 == pytest.approx(pred, rel=5e-3)
    assert c['sigma_beta'] ** 2 * lg ** 2 == pytest.approx(2.0 * var_in, rel=5e-3)


def test_t50_color_err_cal_null_with_reason_when_not_anchored(client):
    'P1-2 API layer: when not anchored (direct), σ_cal cannot be evaluated ⇒ every cell has color_err_cal=null + a note with a written reason (TXT-23); β/σ_β/color_err_stat are still emitted, no 500.'
    _login(client)
    body = _body(_anchors(), mode='direct',
                 spectrum={'lam_aa': list(LAMS), 'flux': _powerlaw_flux(),
                           'flux_err': None,
                           'meta': {'mjd': MJD, 'category': 'other',
                                    'flux_unit': 'erg/s/cm^2/Angstrom'}},
                 diagnostics={'beta_matrix': True})
    out = _post(client, body)
    assert out['mode_effective'] == 'direct'
    bm = out['diagnostics']['beta_matrix']
    assert bm['cells'] and all(c['color_err_cal'] is None for c in bm['cells'])
    assert 'TXT-23' in bm['note'] and 'cancel exactly' in bm['note']
    assert all(c['sigma_beta'] is not None for c in bm['cells'])


# W-32 first half (the server-side automatically checkable part + the front-end source-level scan)

def test_w32_frontend_switch_panel_source_scan():
    'Automatically checkable part of the front-end half: the first three U-44 items (P2c) are tickable (via the sp-diag event path), each annotated beside it with the added columns and the added computation scale (the W-32 first-half walkthrough copy); results.js carries only the ticked keys + the CA-39/CA-40 tiers. The P3c settled state of the last three keys (M-6/U-31 badges and tooltips, the two states of the M-6 gate) is carried by the W-32 second-half scan in test_l2_specphot_p3c.py. The visual layer (disabled-state rendering, tooltip hover) belongs to the manual checklist (W-32 first half).'
    with open(os.path.join(FRONT_SPECPHOT, 'workbench.js'), encoding='utf-8') as f:
        wb = f.read()
    for k in P2C_KEYS:
        assert f"['{k}', 'P2c'," in wb, k
    assert "locked || computing ? 'disabled'" in wb and "E-15/A-3" in wb
    # Each item's tooltip states the added columns and the added computation scale (the W-32 first-half walkthrough copy). The lead-in "added computation
    # scale:" was removed in the b567e9e copy trim while the scale sentence was kept; pin each item against the current wording
    # Equivalent convention (resp_perturb by design adds no columns; the convention is that existing columns are anchored and get changed values)
    P2C_SEG_NEEDLES = {'beta_matrix': ('新增', 'O(波段²)'),
                       'resp_perturb': ('mag_err_resp', '60 组'),
                       'anchor_reinsert': ('新增 m_syn_local', '重积分')}
    for k, needles in P2C_SEG_NEEDLES.items():
        seg = wb.split(f"['{k}', 'P2c',", 1)[1].split(']', 1)[0]
        for n in needles:
            assert n in seg, (k, n)
    assert 'sp-diag' in wb and 'diagFlags' in wb
    with open(os.path.join(FRONT_SPECPHOT, 'results.js'), encoding='utf-8') as f:
        rs = f.read()
    assert 'S.diagFlags' in rs and "'CA-39': 'approx'" in rs \
        and "'CA-40': 'interp'" in rs
    assert 'renderDiagnostics' in rs         # The diagnostics card renders the contents of diagnostics{}


def test_w32_off_response_untouched_by_other_params(client):
    'Automatic close-out of the W-32 first-half walkthrough: the three toggled on then all off + changes to other parameters (the weighting energy side) ⇒ diagnostics is still an empty object — the off state of the switch group is orthogonal to any other parameter.'
    _login(client)
    out = _post(client, _body(_anchors(), weighting='energy',
                              diagnostics={k: False for k in P2C_KEYS}))
    assert out['diagnostics'] == {}
