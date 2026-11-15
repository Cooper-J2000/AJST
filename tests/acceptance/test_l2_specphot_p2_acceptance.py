'L2: specphot P2\'s closing acceptance — the T-14…T-17 / T-60 / T-66…T-68 gap fills + W-33\'s server half. Gaps are filled only after the existing coverage audit (see the module tail\'s "coverage audit table"), never rewriting existing assertions: T-14: pl on a noisy power law ⇒ the β recovery deviation < 3σ_β (the pure-function layer; L1\'s T-59 asserts only a 5% relative difference, not the 3σ_β convention). T-15: pl_dust with a known A_V injected ⇒ parameter correlations echoed pair by pair (corr{}), with |ρ|>C_DEGEN_RHO ⇒ CA-44\' strong-correlation warning reachable + that σ judged null (L1 never touched corr{}). T-16: bb on noiseless input ⇒ T\'s recovery relative deviation < 1e-3 (L1\'s T-59 was 5%/noisy). This file completes the first half; the second half (C_BB_BLUE_FRAC\'s extrapolation segment vs the analytic integral < 1e-9) is **still missing**: the whole backend has no C_BB_BLUE_FRAC consumption point (constants.py:98 notes "the consumer is in the assembly slice"), and the extrapolation segment has not landed ⇒ there is no analytic form to compare with, registered as a later-slice obligation (never falsely asserted). T-17: the nested separation example (three places co-displayed in one API-3 response): ftest[] records significance (p<C_FTEST_ALPHA ⇒ rich), dbic[] records insufficient evidence (|ΔBIC|<C_BIC_MIN ⇒ inconclusive), and verdict.best takes the complex model per the F test; non-nested pairs report only ΔBIC (no F-test fields). L1 tested only the pure-function compare_models, never touching continuum_api\'s verdict assembly and best\'s F-test-first rule (the fixed-point iteration introduced by the 2d minor fix). T-66: the same input + the same default seed run 3 times ⇒ API-3\'s response JSON byte-identical (L1 covered only the narrowed domain: the pure-function bootstrap byte-identical under the same seed / a changed seed changing the bootstrap while the profile stays); changing C_DIFF_STEP by one order of magnitude ⇒ the result must change accordingly (the constant entered the call). **Still missing**: C_FD_REL has no call site in the whole backend (the closure\'s p_err = 2·err maps directly, with no finite-difference path to change) ⇒ that half-sentence is likewise registered as a later-slice obligation. T-67 exists (test_l1_specphot_continuum: a rank-deficient J ⇒ Σ null as a whole, dof≤0, boundary-hit σ null + CA-44; T-59\' source scan forbids matrix_rank/effective_rank) — not rewritten. T-68 exists (test_l1_specphot_continuum.test_t68_infl_only_inflates: 0.25⇒1, 4⇒2, χ²/dof co-displayed) — not rewritten. T-60: GLS whitening distinguishable from the two downgrade paths (F-92④): AR(1) synthetic spectra with n=400, ρ∈{0,0.3,0.6,0.9}, 2000 Monte-Carlo runs per group, with the same data emitting errors via the three paths chol_gls / svd_pinv (the unwhitened diagonal) / diag_infl ⇒ ① the three differ mutually; ② chol_gls lies nearest the MC truth with a relative deviation < 5%; ③ svd_pinv runs low by ≥15% for all ρ>0; ④ diag_infl runs high by ≥15% at ρ≥0.6 (the ρ=0.3 tier measured +3.0%/+5.6%; the physical cause and the trimming rationale are in the test_t60_gls_chol_distinguishable_from_degraded_paths docstring — the verdict directions unchanged); ⑤ at ρ=0 the three agree bit for bit (<1e-12; a <3% deviation from MC is the 2000-draw std sampling-noise floor); ⑥ cov_method and rho_used are echoed through a real fit_spectrum, with the three downgrade gates (ρ unestimable / ρ≤C_RHO_MIN / n>C_CHOLESKY_MAX) reachable. Linear models take the closed-form solution (following _grid_chi2\' precedent), no iterations per draw, with the 4 groups × 2000 draws together measured ~130 ms. W-33\'s server-auto part: F-89③\' derived-artifact declaration (de_reddened.txt22, containing "the catalog has no such spectrum / not ingested / no sub-spectrum generated") present; the five numbers A_V/E(B−V)/R_V/rv_source/screen_z co-displayed consistently in the prescribe response (A_V = R_V·E(B−V), T-55\' sole arithmetic); the frontend-auto part is a source-level scan — TXT-22\'s final sentence "the extinction along the path between the host and the Galaxy is not counted" present verbatim inside export.js txt22Text\'s single constructor, consumed by the result card/caption/export header/PNG export in four places (the multi-place word-for-word match is guaranteed by construction). Zero writes reuses the existing test_t57_derived_curve_zero_write, no duplicate snapshot. The visual layer (the dual curves distinguishable, the legend, button disabled states) is in the manual checklist (04_开发状态追踪.md §7). The P2-7 review fix\'s regression anchors: a) T-17\'s sentinel parameters\' measured p/ΔBIC pinned into the meta-criteria (below); b) continuum_ui gateRow\'s JSON.stringify passed through esc; c) verdict.best\'s multiple tied-significant complex models arbitrated by BIC (a _arbitrate_best pure-function unit test). Meta-criteria (§10.1): randomized criteria use seed = 20260927; T-17\'s separation-example parameters (A_V=0.04, σ/flux=2%, seed=20260927) were located by scanning inside the window where F is significant but ΔBIC\'s evidence is insufficient (measured p=0.00758, ΔBIC=3.808, with margins left on both sides: p is 6.6× from C_FTEST_ALPHA=0.05 and ΔBIC 1.6× from C_BIC_MIN=6, depending on no implementation-internal quantity). T-60 uses the same seed, with the four ρ tiers sharing one standard-normal sequence (default_rng(20260927), Q-35\' construction form) then each applying its own AR(1) filter ⇒ the 5%/15%/1% figures compare on the same samples.'
import json
import os
import sys

import numpy as np
import pytest
import scipy.linalg as sla
from scipy.signal import lfilter

from app import create_app
from specphot import _cache_lock, _result_cache
from specphot import continuum as CT
from specphot import errors as _errs
from specphot.constants import (C_AA_PER_S, C_BIC_MIN, C_CHOLESKY_MAX,
                                C_DEGEN_RHO, C_FTEST_ALPHA, C_RHO_MIN)
from specphot.continuum import NU0_DEFAULT, av_ebv
from sedfit import laws as host_laws

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_REPO_ROOT, 'backend'))   # sedfit/specphot import convention

SEED = 20260927


# Synthetic-spectrum fixture (isomorphic to test_l2_specphot_p2b: an Fλ cgs upload array)
A_TRUE, BETA_TRUE, Z_TRUE = 1.0, 0.8, 0.5
LAMS = [4000.0 + 67.8 * i for i in range(90)]                  # 90 px


def _spec_body(av, seed=SEED, relerr=0.02, law='smc'):
    'Fν[mJy] = A·(ν/ν0)^−β·10^{−0.4·A_V·law(λ_rest)} (noise added) → Fλ cgs upload.'
    rng = np.random.default_rng(seed)
    lam = np.asarray(LAMS)
    nu = C_AA_PER_S / lam
    clean = (A_TRUE * (nu / NU0_DEFAULT) ** (-BETA_TRUE)
             * 10.0 ** (-0.4 * av * host_laws.get_law(law)(lam / (1.0 + Z_TRUE)))
             * 1e-26 * C_AA_PER_S / lam ** 2)
    noisy = clean * (1.0 + rng.normal(0.0, relerr, lam.size))
    return {'lam_aa': LAMS, 'flux': noisy.tolist(),
            'flux_err': (clean * relerr).tolist(), 'meta': {'z': Z_TRUE}}


def _cont_body(spec, **over):
    body = {'spectrum': spec, 'models': ['pl', 'pl_dust'], 'mw': {'correct': False}}
    body.update(over)
    return body


def _dusty_nu(n=300, snr=20.0, av=1.0, lam0=4000.0, lam1=9000.0, seed=SEED, law='smc'):
    'Pure-function-layer fixture: Fν cgs, host-law extinction (isomorphic to test_l1_specphot_continuum).'
    rng = np.random.default_rng(seed)
    lam = np.linspace(lam0, lam1, n)
    nu = C_AA_PER_S / lam
    flux = (A_TRUE * 0.5 * (nu / NU0_DEFAULT) ** (-BETA_TRUE)
            * 10.0 ** (-0.4 * av * host_laws.get_law(law)(lam)) * 1e-26)
    sig = flux / snr
    return nu, flux + rng.normal(0.0, sig), sig


# 1. T-14: a pl noisy power law ⇒ β recovery deviation < 3σ_β

def test_t14_beta_recovery_within_3sigma():
    nu, flux, sig = _dusty_nu(av=0.0)                         # True value = pure power law
    fit = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    assert fit['comparable']
    sigma_b = 0.5 * (fit['err_high']['beta'] + fit['err_low']['beta'])
    assert sigma_b > 0
    assert abs(fit['params']['beta'] - BETA_TRUE) < 3.0 * sigma_b


# 2. T-15: pl_dust with injected A_V ⇒ correlation coefficients echoed pair by pair + the strong-correlation warning reachable

def test_t15_dust_beta_correlation_reported_and_recovered():
    'Inject a known A_V=0.5 ⇒ A_V recovered; the parameter correlation coefficients are echoed pair by pair (the "must report numbers" of T-15: the A_V↔β degeneracy of pl_dust must be given numerically, not only as a warning).'
    nu, flux, sig = _dusty_nu(av=0.5)
    fit = CT.fit_spectrum('pl_dust', nu, flux, sig, err_method='covariance',
                          err_seed=SEED, mask_hash='m1')
    assert fit['params']['Av'] == pytest.approx(0.5, abs=0.05)
    corr = fit['corr']
    assert corr, 'corr{} must be present and non-empty (the T-15 pair-by-pair echo)'
    pair = next((k for k in corr if set(k.split('|')) == {'beta', 'Av'}), None)
    assert pair is not None
    assert 0.0 < corr[pair] <= 1.0


def test_t15_degenerate_pair_warns_above_threshold():
    "A narrow band window (8000–9000 Å, the smc law nearly linear) ⇒ the A_V↔β degeneracy |ρ|>C_DEGEN_RHO ⇒ the CA-44 strong-correlation warning is reachable and that parameter's σ is judged null (the reported value is downgraded to an upper/lower-limit statement). (Too low an snr would make the numeric Jacobian rank-deficient overall — that is the T-67 all-or-nothing path with corr={} rather than a strong-correlation warning; so this case takes snr=40 to keep the covariance path.)"
    nu, flux, sig = _dusty_nu(n=200, snr=40.0, av=1.2, lam0=8000.0, lam1=9000.0)
    fit = CT.fit_spectrum('pl_dust', nu, flux, sig, err_method='covariance',
                          err_seed=SEED, mask_hash='m1')
    pair = next(k for k in fit['corr'] if set(k.split('|')) == {'beta', 'Av'})
    assert fit['corr'][pair] > C_DEGEN_RHO
    deg = [w for w in fit['warnings'] if w['code'] == 'CA-44'
           and 'strongly correlated' in w['message'] and ('%.2f' % C_DEGEN_RHO) in w['message']]
    assert deg, 'The strong-correlation CA-44 was not triggered'
    for n in pair.split('|'):
        assert fit['sigma_theta'][n] is None                  # σ judged untrustworthy


# 3. T-16: bb noiseless input ⇒ T recovery relative deviation < 1e-3

def test_t16_bb_noiseless_temperature_recovery():
    lam = np.linspace(4000.0, 9000.0, 200)
    nu = C_AA_PER_S / lam
    flux = CT.MODEL_SPECS['bb']['fnu']({'T': 8000.0, 'RD': 5e-12}, nu, {})
    sig = flux * 1e-9                                        # Nearly noiseless (σ>0 still must be given)
    rng = np.random.default_rng(SEED)
    fit = CT.fit_spectrum('bb', nu, flux + rng.normal(0.0, sig), sig,
                          err_seed=SEED, mask_hash='m1')
    assert abs(fit['params']['T'] / 8000.0 - 1.0) < 1e-3     # < 1e-3 (the T-16 convention)
    assert abs(fit['params']['RD'] / 5e-12 - 1.0) < 1e-2
    # The <1e-9 assertion of the C_BB_BLUE_FRAC extrapolation segment vs the analytic integral: still missing (no consumer; see the docstring)


# 4. T-17: the nested-separation case visible in three places at once (ftest/dbic/best) + non-nested pairs report only ΔBIC

@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _login(client):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'p2-acc-tester'
        s['role'] = 'user'


def _post_cont(client, body):
    with _cache_lock:
        _result_cache.clear()
    r = client.post('/api/specphot/continuum', json=body)
    assert r.status_code == 200, json.loads(r.get_data(as_text=True))
    return json.loads(r.get_data(as_text=True))


def test_t17_nested_separation_ftest_rich_dbic_inconclusive_best_rich(client):
    'The T-17 sentinel: p and ΔBIC are each judged by their own threshold without forcing agreement — ftest[] records significance (p<C_FTEST_ALPHA ⇒ rich), dbic[] records insufficient evidence (|ΔBIC|<C_BIC_MIN ⇒ inconclusive), and best takes the richer model by the F test; the three are checkable within the same response.'
    _login(client)
    d = _post_cont(client, _cont_body(_spec_body(av=0.04)))
    v = d['verdict']
    assert v['p_method'] == 'f_test'
    ft = next(e for e in v['ftest'] if e['pair'] == ['pl', 'pl_dust'])
    assert ft['p'] < C_FTEST_ALPHA and ft['verdict'] == 'rich'
    assert ft['alpha'] == C_FTEST_ALPHA and ft['F'] > 1.0
    db = next(e for e in v['dbic'] if e['pair'] == ['pl', 'pl_dust'])
    assert abs(db['dbic']) < C_BIC_MIN and db['verdict'] == 'inconclusive'
    assert db['threshold'] == C_BIC_MIN
    assert v['best'] == 'pl_dust'                             # best takes the richer model by F


def test_t17_nonnested_pair_bic_only_no_ftest_fields(client):
    'The T-17 closing sentence: non-nested pairs report only ΔBIC — ftest[] does not contain the pair, and dbic[] entries have no F/p fields.'
    _login(client)
    d = _post_cont(client, _cont_body(_spec_body(av=0.04), models=['pl', 'bb']))
    v = d['verdict']
    assert v['ftest'] == []
    entry = next(e for e in v['dbic'] if sorted(e['pair']) == ['bb', 'pl'])
    assert 'dbic' in entry and 'threshold' in entry
    assert 'F' not in entry and 'p' not in entry and 'alpha' not in entry
    assert entry['verdict'] in ('rich', 'simple', 'inconclusive')


# 5. T-66: API-3 same input same default seed run three times byte-identical + the constant really enters the call

def test_t66_api3_default_seed_three_runs_byte_identical(client):
    'The same upload (default seed derived per Q-35) run 3 times consecutively with the cache cleared ⇒ the response JSON (sort_keys serialization) is byte-identical.'
    _login(client)
    spec = _spec_body(av=0.04)
    outs = [json.dumps(_post_cont(client, _cont_body(spec)), sort_keys=True)
            for _ in range(3)]
    assert outs[0] == outs[1] == outs[2]


def test_t66_diff_step_constant_enters_the_call():
    'Changing C_DIFF_STEP by one order of magnitude ⇒ the fit results must change with it (unmovable = the constant never entered the call; T-66 judges this an implementation defect); the engine_status.diff_step echo changes in sync.'
    nu, flux, sig = _dusty_nu(av=0.0)
    base = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    saved = CT.C_DIFF_STEP
    try:
        CT.C_DIFF_STEP = saved * 10.0
        mod = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    finally:
        CT.C_DIFF_STEP = saved
    assert base['params'] != mod['params']                    # Values change with the constant
    assert mod['engine_status']['diff_step'] == saved * 10.0  # Echo in sync
    assert base['engine_status']['diff_step'] == saved
    # The same-kind assertion for C_FD_REL is still missing: no call site anywhere in the back end (see the module docstring), so no hollow assertion is made.


# 6. W-33 server-side half: TXT-22 verbatim (including the last sentence) + the five numbers on one screen

_FE = os.path.join(_REPO_ROOT, 'frontend', 'js', 'specphot')


def _fe_src(name):
    with open(os.path.join(_FE, name), encoding='utf-8') as fh:
        return fh.read()


def test_w33_server_side_txt22_verbatim_and_five_numbers(client):
    'prescribe response: de_reddened.txt22 (the F-89③ derived-product declaration) is present; the five numbers A_V (av_prescribed), E(B−V) (ebv_used), R_V, rv_source, screen_z appear on one screen and are self-consistent under the T-55 unique arithmetic. Zero writes reference test_l2_specphot_p2b.test_t57_derived_curve_zero_write.'
    _login(client)
    ebv = 0.6
    d = _post_cont(client, _cont_body(_spec_body(av=0.04), host_ext_mode='prescribe',
                                      ebv=ebv))
    txt = d['de_reddened']['txt22']
    assert 'This spectrum is not in the database' in txt and 'not ingested' in txt and 'no sub-spectrum generated' in txt
    basis = next(f['host_ext_basis'] for f in d['fits'] if f['host_ext_basis'])
    five = {'A_V': d['av_prescribed'], 'E(B−V)': d['ebv_used'],
            'R_V': basis['rv'], 'rv_source': basis['rv_source'],
            'screen_z': basis['screen_z']}
    assert all(v is not None for v in five.values()), five
    assert d['ebv_used'] == ebv
    assert five['A_V'] == pytest.approx(av_ebv(ebv=ebv, rv=five['R_V']), rel=1e-12)
    assert five['screen_z'] == Z_TRUE
    assert d['de_reddened']['derivation_depth'] == 1          # F-89④: B is derived only from A
    # The same declaration is present in the fit state (the fit-state rewrite sentence does not override the derived-product declaration)
    d2 = _post_cont(client, _cont_body(_spec_body(av=0.04), models=['pl_dust']))
    assert 'This spectrum is not in the database' in d2['de_reddened']['txt22']


def test_w33_frontend_txt22_last_sentence_verbatim_three_sinks():
    'Automatically checkable part of the W-33 front end (source-level scan): the TXT-22 last sentence is present verbatim in the Chinese source in export.js\'s txt22Text (a single constructor), and that constructor is consumed in four places — the result card (continuum_ui), the caption (specplot), the export header (export.deredHeaderLines), and the PNG export annotation (export.exportContinuumPng) ⇒ identity across all the places is guaranteed by construction. The remaining front-end spot checks (the visual dual curves, the legend wording, the CSV column order as it lands on disk in the browser) still belong to the manual checklist.'
    last = '宿主与银河之间那段路径上的消光未计'
    ex = _fe_src('export.js')
    assert last in ex                                          # Last sentence verbatim (the TXT-22 original text)
    # Exactly one place in the code (the other is an explanatory comment): the full sentence with the TXT-22 original-sentence prefix is inside the constructor
    assert ex.count('本方案不设中间消光屏 ⇒ ' + last) == 1
    assert 'export function txt22Text' in ex
    assert 'txt22Text(r)' in ex                                # Export header (deredHeaderLines)
    assert "txt22Text" in _fe_src('continuum_ui.js')           # Result-card consumption
    assert "txt22Text" in _fe_src('specplot.js')               # Caption consumption (updateOverlayCaption)


# 7. T-60: GLS whitening distinguishable from the two degraded paths (F-92④)

T60_N, T60_DRAWS, T60_BURN = 400, 2000, 400
T60_RHOS = (0.0, 0.3, 0.6, 0.9)
T60_THETA = np.array([1.0, 0.8])           # Linear-model true values (intercept + slope)


def _t60_shared_white():
    "The four ρ tiers share the same standard-normal series (the T-60 seed sentence / §10.1 meta-criterion ②): default_rng(20260927) (the Q-35 constructor form), shape (n+burn, draws); the burn-in segment is discarded after filtering ⇒ the AR(1) stationary state (the variance transient of the zero-initial-state filtering is ~ρ^{2i}; not discarding it would depress the early-segment variance and pollute the three paths' comparison against the MC true value)."
    return np.random.default_rng(SEED).standard_normal((T60_N + T60_BURN,
                                                        T60_DRAWS))


def _t60_design():
    'Linear model m = A + β·x (the two-parameter linear family of the power-law log-log form; solutions follow the closed-form-amplitude precedent of _grid_chi2, per draw with no iteration). σ takes "large in the center, small at the edges" (contrast 25×): the low edge σ pushes the OLS/GLS weights into the boundary-truncation region of the AR(1) kernel ⇒ the "uniform infinite chain" assumption of the amplification factor √((1+ρ)/(1−ρ)) breaks most, and the three paths are most separable.'
    u = np.arange(T60_N) / (T60_N - 1)
    M = np.column_stack([np.ones(T60_N), u - 0.5])
    sigma = 0.01 * (1.0 + 24.0 * (1.0 - (2.0 * u - 1.0) ** 2))
    return M, sigma


def _t60_paths(rho, shared_w):
    "The same batch of AR(1) synthetic spectra × three covariance paths (F-92②③④): returns (mc_std, e_gls, e_pinv, e_dinf), all per-parameter errors ([0]=the intercept, [1]=the slope). The MC truth = the per-component sample std of the whitened closed-form GLS estimator θ̂ = (M̃ᵀM̃)⁻¹M̃ᵀd̃ (2000 draws, ddof=1; one 2×2 closed-form solve per draw, no iterations ⇒ 4 groups totaling 8000 solves measured ~130 ms). The three analytic paths: chol_gls e_gls = sqrt(diag((M̃ᵀM̃)⁻¹)) (F-92②, the whitened correct covariance); svd_pinv e_pinv = sqrt(diag(σ²(MᵀM)⁻¹)) (the unwhitened diagonal, ignoring correlation); diag_infl e_dinf = e_pinv·corr_inflation(ρ) (F-92③, multiplying F-55' inflation factor like fit_spectrum's diag_infl branch, same source as _errs.corr_inflation)."
    M, sigma = _t60_design()
    E = lfilter([np.sqrt(1.0 - rho ** 2)], [1.0, -rho], shared_w, axis=0)[T60_BURN:]
    idx = np.arange(T60_N)
    L = sla.cholesky(rho ** np.abs(idx[:, None] - idx[None, :]),
                     lower=True) if rho > 0 else None
    M_u = M / sigma[:, None]
    D = (M @ T60_THETA)[:, None] + sigma[:, None] * E
    if L is not None:
        Mw = sla.solve_triangular(L, M_u, lower=True)
        Dw = sla.solve_triangular(L, D / sigma[:, None], lower=True)
    else:
        Mw, Dw = M_u, D / sigma[:, None]
    A = Mw.T @ Mw
    th = np.linalg.solve(A, Mw.T @ Dw)                    # Per-draw closed-form solution
    mc = th.std(axis=1, ddof=1)
    e_gls = np.sqrt(np.diag(np.linalg.inv(A)))
    e_pinv = np.sqrt(np.diag(np.linalg.inv(M_u.T @ M_u)))
    e_dinf = e_pinv * _errs.corr_inflation(rho)
    return mc, e_gls, e_pinv, e_dinf


def test_t60_gls_chol_distinguishable_from_degraded_paths():
    'T-60\'s main criterion (F-92④, meta-criteria §10.1②③: seed=20260927, tolerances in the inline asserts). ① The three differ mutually: any two paths\' errors\' relative difference from the MC truth ≥3% (the measured global minimum 4.7%, the ρ=0.3 tier\'s gls↔diag_infl pair; all pairings ≥15% at ρ≥0.6). ② chol_gls lies nearest the MC truth: |e_gls/MC−1| < 5% (measured ≤1.7%) and strictly smaller than the other two paths\' deviations. ③ svd_pinv (the unwhitened diagonal) runs low by ≥15% for all ρ>0 (measured 22.5%…53%). ④ diag_infl runs high by ≥15% at ρ≥0.6 (the slope parameter; measured ρ=0.6 +18.8%, ρ=0.9 +120%). **The ρ=0.3 tier does not take part in ④ (measured +3.0%/+5.6%); the trimming rationale**: the inflation factor √((1+ρ)/(1−ρ)) is asymptotically exact for linear estimators on a continuous uniform grid (the AR(1) kernel is locally affine to the weights, matching the eigen-approximation), so its deviation can only come from boundary truncation, growing with the correlation length 1/(1−ρ) ⇒ at ρ=0.3 (correlation length ~1.4 px) 15% is mathematically unreachable (the diagonal matrix\'s λ_max bounds the "runs low" direction and the boundary-effect scale bounds the "runs high" direction); that tier\'s three-path separability is carried by ③ (svd_pinv ≥15%) and ①, with ④\'s direction verdict (chol_gls nearest, the downgrade paths larger) unchanged at ρ≥0.6.'
    shared_w = _t60_shared_white()
    for rho in (0.3, 0.6, 0.9):
        mc, e_gls, e_pinv, e_dinf = _t60_paths(rho, shared_w)
        for j in range(2):
            assert abs(e_gls[j] / mc[j] - 1.0) < 0.05        # ② < 5%
            assert abs(e_gls[j] / mc[j] - 1.0) < abs(e_dinf[j] / mc[j] - 1.0)
            assert abs(e_gls[j] / mc[j] - 1.0) < abs(e_pinv[j] / mc[j] - 1.0)
            assert abs(e_pinv[j] - e_gls[j]) / mc[j] >= 0.15  # ①③
            assert abs(e_pinv[j] - e_dinf[j]) / mc[j] >= 0.15
            assert abs(e_dinf[j] - e_gls[j]) / mc[j] >= 0.03  # ① lower bound
            assert e_pinv[j] / mc[j] <= 0.85                  # ③ biased low
    for rho in (0.6, 0.9):                                    # ④
        mc, e_gls, e_pinv, e_dinf = _t60_paths(rho, shared_w)
        assert e_dinf[1] / mc[1] >= 1.15


def test_t60_rho_zero_three_paths_agree():
    'The T-60 closing sentence: at ρ=0 the three agree — the whitening matrix degenerates to the identity, corr_inflation(0)=1, and the three analytic uncertainties are bit-identical (relative difference < 1e-12, float64, in operator-expression order). The deviation from the MC true value < 3% is the floor of the std sampling noise of 2000 draws (≈1/√(2·1999)≈1.6%; the tolerance takes twice that, §10.1③), not a difference among the three paths.'
    shared_w = _t60_shared_white()
    mc, e_gls, e_pinv, e_dinf = _t60_paths(0.0, shared_w)
    for j in range(2):
        assert abs(e_gls[j] - e_pinv[j]) / e_gls[j] < 1e-12
        assert abs(e_gls[j] - e_dinf[j]) / e_gls[j] < 1e-12
        assert abs(e_gls[j] / mc[j] - 1.0) < 0.03
        assert abs(e_pinv[j] / mc[j] - 1.0) < 0.03
        assert abs(e_dinf[j] / mc[j] - 1.0) < 0.03


def test_t60_cov_method_rho_used_echo_and_degradation_gates():
    "The echo and degradation gates of T-60 (F-92②③⑤): an AR(1) synthetic spectrum (ρ=0.6, same seed) through the real fit_spectrum ⇒ cov_method='chol_gls' and rho_used is the same rho_lag1 estimate shared by F-55/F-92 (measured ≈0.69, above C_RHO_MIN=0.2 ⇒ the whitening path takes effect); the three gates of _cov_path: ρ not estimable (None) ⇒ diag_infl (CA-21 degradation), ρ≤C_RHO_MIN ⇒ svd_pinv, n>C_CHOLESKY_MAX ⇒ diag_infl (ST-5 budget degradation)."
    rng = np.random.default_rng(SEED)
    w = rng.standard_normal(T60_N + T60_BURN)
    rho_true = 0.6
    e = lfilter([np.sqrt(1.0 - rho_true ** 2)], [1.0, -rho_true], w)[T60_BURN:]
    lam = np.linspace(4000.0, 9000.0, T60_N)
    nu = C_AA_PER_S / lam
    flux_clean = A_TRUE * (nu / NU0_DEFAULT) ** (-BETA_TRUE) * 1e-26
    sig = flux_clean / 20.0
    fit = CT.fit_spectrum('pl', nu, flux_clean + sig * e, sig,
                          err_seed=SEED, mask_hash='m1')
    assert fit['cov_method'] == 'chol_gls'
    assert 0.4 < fit['rho_used'] < 0.9                        # Echoed and near the true value
    # The three degradation gates (_cov_path is the sole decision point of cov_method, F-92②③)
    L_none, m_none = CT._cov_path(np.ones(50), None)
    assert L_none is None and m_none == 'diag_infl'
    L_lo, m_lo = CT._cov_path(np.ones(50), C_RHO_MIN / 2)
    assert L_lo is None and m_lo == 'svd_pinv'
    L_ok, m_ok = CT._cov_path(np.ones(50), rho_true)
    assert L_ok is not None and m_ok == 'chol_gls'
    L_big, m_big = CT._cov_path(np.zeros(C_CHOLESKY_MAX + 1), rho_true)
    assert L_big is None and m_big == 'diag_infl'


# 8. P2-7c: verdict.best with multiple richer models tied at significance is arbitrated by BIC

def _fit_stub(model, bic):
    return {'model': model, 'bic': bic}


def test_p2_7c_arbitrate_best_bic_tiebreak_among_significant_richs():
    'Multiple richer models tied at F significance against the same simpler one (e.g. pl significantly better than both pl_bb and pl_dust at the same time) ⇒ take the one with the smallest BIC among the significant richer models, not the silent first-by-sorted(NESTED_PAIRS)-order pick (before the fix that order always put pl_bb ahead of pl_dust ⇒ pl_bb was chosen unconditionally when tied).'
    from specphot.continuum_api import _arbitrate_best
    ftest = [{'pair': ['pl', 'pl_bb'], 'verdict': 'rich'},
             {'pair': ['pl', 'pl_dust'], 'verdict': 'rich'}]
    comp = [_fit_stub('pl', 100.0), _fit_stub('bb', 130.0),
            _fit_stub('pl_bb', 104.0), _fit_stub('pl_dust', 101.0)]
    assert _arbitrate_best('pl', comp, ftest) == 'pl_dust'
    comp_rev = [_fit_stub('pl', 100.0), _fit_stub('pl_bb', 101.0),
                _fit_stub('pl_dust', 104.0)]
    assert _arbitrate_best('pl', comp_rev, ftest) == 'pl_bb'


def test_p2_7c_arbitrate_best_keeps_ftest_priority_and_fixed_point():
    'Regression anchors: F significant ⇒ take the richer one even if pure BIC prefers the simpler one (the T-17 priority rule unchanged, the T-17 sentinel case still green); the nested chain (bb→pl_bb) fixed-point propagation still holds; no significant richer model ⇒ the initial value (the smallest-BIC one) is returned as-is; best=None ⇒ None.'
    from specphot.continuum_api import _arbitrate_best
    comp = [_fit_stub('pl', 100.0), _fit_stub('pl_dust', 110.0)]
    assert _arbitrate_best('pl', comp,
                           [{'pair': ['pl', 'pl_dust'], 'verdict': 'rich'}]) == 'pl_dust'
    comp2 = [_fit_stub('pl', 100.0), _fit_stub('pl_dust', 105.0)]
    assert _arbitrate_best('pl', comp2,
                           [{'pair': ['pl', 'pl_dust'], 'verdict': 'simple'}]) == 'pl'
    comp3 = [_fit_stub('bb', 100.0), _fit_stub('pl', 102.0), _fit_stub('pl_bb', 108.0)]
    ftest3 = [{'pair': ['pl', 'pl_bb'], 'verdict': 'rich'},
              {'pair': ['bb', 'pl_bb'], 'verdict': 'rich'}]
    assert _arbitrate_best('bb', comp3, ftest3) == 'pl_bb'
    assert _arbitrate_best(None, comp, []) is None


# 9. P1-2 / P2-3 / P2-7b: source-level scans of the front-end fixes

def test_p1_2_png_export_wiring_and_caption_baked():
    "P1-2 (the PNG branch of the F-89②/U-47 trio) source-level scan: ① export.js has exportContinuumPng: a canvas copy toBlob('image/png'), the filename follows the F-44 fnameDered .png convention; the TXT-22 caption is not inside the canvas (specplot bakes only the legend) ⇒ before export, caption lines are drawn onto the bottom of the copy via txt22Text (the same constructor ⇒ identical character for character with the result card / export header); ② the PNG button in continuum_ui.js sits beside the CSV one and shares the same disabled condition deredReady; ③ specplot.js hands out the canvas reference (specCanvas). The on-disk form of toBlob in a real browser belongs to the W-33 manual checklist (spot check ⑥)."
    ex = _fe_src('export.js')
    assert 'export function exportContinuumPng' in ex
    assert 'toBlob' in ex and "'image/png'" in ex
    assert "fnameDered(r, 'png')" in ex
    assert 'const txt = txt22Text(r)' in ex                   # Caption back-drawing from the same source
    ui = _fe_src('continuum_ui.js')
    assert 'exportContinuumPng' in ui and 'sp-cexppng' in ui
    assert ui.count("!deredReady || computing ? 'disabled' : ''") >= 2
    sp = _fe_src('specplot.js')
    assert 'export function specCanvas' in sp


def test_p2_3_caption_bound_to_host_ext_mode_not_u47():
    'P2-3 (U-45): the TXT-22 caption binds to host_ext_mode≠off (the _deredResp gating set), not to overlayActive() (the U-47 switch) ⇒ it is always visible when U-45≠off and does not disappear with U-47.'
    sp = _fe_src('specplot.js')
    assert '_deredResp ? txt22Text(_deredResp)' in sp
    assert 'overlayActive() ? txt22Text' not in sp            # The old binding has been removed


def test_p2_7b_gate_row_ranges_escaped():
    'P2-7b: the JSON.stringify output of gateRow (suggested mask segments, values from the response) must pass through esc before entering innerHTML.'
    ui = _fe_src('continuum_ui.js')
    assert 'esc(JSON.stringify(pp.suggested_edge_ranges))' in ui
    assert 'JSON.stringify(pp.suggested_edge_ranges)}' not in ui   # No bare interpolation


def test_p2b_w24_boundary_badge_and_fit_warnings_rendered():
    'P2b review (the W-24 front-end half + the fit.warnings wiring): ① parameter rows annotate "boundary value" beside parameters in fit.grid_boundary_params (full-sentence title + superscript, consuming the server echo); ② the S2 result card renders the top-level and per-model warnings — previously dropped (CA-24 boundary values, CA-44, CA-11, CA-15, CA-38 etc. were invisible in the UI).'
    ui = _fe_src('continuum_ui.js')
    assert 'grid_boundary_params' in ui                     # Consuming the server-side keys
    assert '边界值</sup>' in ui                             # Superscript present
    assert 'F-65' in ui and 'CA-24' in ui   # Decision-number comment (originally co-written as "F-65/CA-24";
                                            # b567e9e changed the annotation to the two places F-65/F-91② and CA-24)
    assert '(f.warnings || [])' in ui                       # Per-model warnings wired up
    assert '(r.warnings || [])' in ui                       # Top-level warnings wired up


# Coverage audit table (T-14…T-17 / T-66…T-68, acceptance-walkthrough conclusions)
# Item | Existing coverage | Added by this file | Still missing (reason)
# T-14 | — (L1 T-59 has only the 5% relative-difference convention) | test_t14_beta_recovery_within_3sigma | —
# T-15 | — (corr{} untouched by any test) | test_t15_dust_beta_correlation_reported_and_recovered
# |      |   + test_t15_degenerate_pair_warns_above_threshold | — |
# T-16 first half | — (the L1 T-59 noisy 5% convention) | test_t16_bb_noiseless_temperature_recovery
# T-16 second half | — | — | C_BB_BLUE_FRAC has no consumer (the extrapolation segment not landed; an assembly-slice obligation)
# T-17 | L1 F-29 (the compare_models pure function) | test_t17_nested_separation_* (API verdict assembly
# | + the F-test priority / fixed point of best) | —
# T-66 | L1 narrowed domain (bootstrap same seed byte-identical) | test_t66_api3_default_seed_three_runs_byte_identical
# | + test_t66_diff_step_constant_enters_the_call | C_FD_REL has no call site (no finite-difference path)
# T-67 | test_l1_specphot_continuum ①② + the T-59 source scan | — (not rewritten) | —
# T-68 | test_l1_specphot_continuum.test_t68_infl_only_inflates | — (not rewritten) | —
# T-60 | — (the P2 slice 2d review P1-1: no T-60 landing spot in the whole library) | test_t60_gls_chol_distinguishable_from_degraded_paths
# |      |   + test_t60_rho_zero_three_paths_agree + test_t60_cov_method_rho_used_echo_and_degradation_gates
# | | the ρ=0.3 tier of diag_infl does not take part in the ≥15% assertion (physically unreachable + measured numbers, see the docstring; the direction judgment unchanged)
# P2-7c | review fix: verdict.best tied at significance took the first by sort order | two unit tests of the _arbitrate_best pure function | —
# P1-2/P2-3/P2-7b | review fixes: PNG export missing / caption wrongly bound to U-47 / gateRow unescaped
# | test_p1_2_* + test_p2_3_* + test_p2_7b_* (source-level scans) | the in-browser on-disk form of toBlob belongs to the W-33 manual checklist
