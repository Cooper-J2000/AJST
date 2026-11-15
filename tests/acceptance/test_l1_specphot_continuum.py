"L1: specphot's continuum.py (S2's continuum-fitting pure-function layer, 02 §3.8 + §3.9.3). Covered clauses: T-59 engine unification: the source scan forbids lm/curve_fit/loss=/dogbox/matrix_rank; responses carry engine='least_squares.trf' + engine_status's nine keys; the trf solution is reported (never a grid interpolation). T-67 covariance truncation all-or-nothing: rank deficiency ⇒ Σ null as a whole + all σ null (no partial truncation); an active_mask boundary hit ⇒ that parameter's σ null + CA-44. T-68 infl only inflates: chi2/dof=0.25 ⇒ infl=1 with σ=σ_raw; =4 ⇒ infl=2. F-28/F-95/Q-35: profile and bootstrap same-line consistency (directions), budget fallback, and the seed contract. F-29: the nested F test (pl⊂pl_dust) has a small p; non-nested pairs refuse F and compare only BIC; mask_hash mismatches refuse comparison. F-30: the closure's three-candidate mapping p=2β / 2β+1 / 2β+2, with interval endpoints = 2·err (delta_method). F-62 poly: the Chebyshev·lnλ basis, cond_2 order reduction, and refusal (CA-20) when still over at order 1. Meta-criteria (§10.1): randomized criteria use seed = 20260927 with tolerances stated item by item; pure functions, runnable without the database."
import numpy as np
import pytest

from specphot import continuum as CT
from specphot.constants import C_BIC_MIN, C_FTEST_ALPHA, C_OPTIMALITY_MAX

SEED = 20260927
ENGINE_KEYS = {'scipy_version', 'x_scale', 'diff_step', 'nfev', 'njev',
               'optimality', 'status', 'active_mask', 'n_starts'}   # F-91⑦'s nine keys


def _pl_spec(n=300, snr=20.0, A=0.5, beta=0.8, seed=SEED):
    'Synthetic pure power-law spectrum (Fν in cgs; A in mJy, ν0=5e14 per the host convention).'
    rng = np.random.default_rng(seed)
    lam = np.linspace(4000.0, 9000.0, n)
    nu = 2.99792458e18 / lam
    flux = A * (nu / 5e14) ** (-beta) * 1e-26
    sig = flux / snr
    return nu, flux + rng.normal(0.0, sig), sig


def _dusty_spec(n=300, snr=20.0, A=0.5, beta=0.8, av=1.0, seed=SEED):
    "Synthetic power-law × host-extinction spectrum (law goes through the host's sedfit.laws, F-64's only pathway)."
    from sedfit import laws as _hl
    rng = np.random.default_rng(seed)
    lam = np.linspace(4000.0, 9000.0, n)
    nu = 2.99792458e18 / lam
    law = _hl.get_law('smc')(lam)
    flux = A * (nu / 5e14) ** (-beta) * 10.0 ** (-0.4 * av * law) * 1e-26
    sig = flux / snr
    return nu, flux + rng.normal(0.0, sig), sig


# ① T-59: synthetic-spectrum analytic-solution recovery + the engine echo

def test_t59_powerlaw_recovery_and_engine_echo():
    nu, flux, sig = _pl_spec()
    fit = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    assert fit['engine'] == 'least_squares.trf'
    assert abs(fit['params']['beta'] / 0.8 - 1.0) < 0.05      # Relative difference < 5%
    assert abs(fit['params']['A'] / 0.5 - 1.0) < 0.05
    assert 0.7 < fit['chi2'] / fit['dof'] < 1.4
    assert fit['comparable'] and fit['grid_converged']        # Initialization quality on target
    assert fit['engine_status']['optimality'] <= C_OPTIMALITY_MAX
    assert not CT.compare_models(fit, fit)['reason']          # Self-comparison is not refused by the engine


def test_t59_bb_recovery_colour_branch():
    nu, _, _ = _pl_spec()
    rng = np.random.default_rng(SEED)
    flux = CT.MODEL_SPECS['bb']['fnu']({'T': 8000.0, 'RD': 5e-12}, nu, {})
    sig = flux / 20.0
    flux = flux + rng.normal(0.0, sig)
    fit = CT.fit_spectrum('bb', nu, flux, sig, err_seed=SEED)
    assert abs(fit['params']['T'] / 8000.0 - 1.0) < 0.05      # Relative difference < 5%
    assert abs(fit['params']['RD'] / 5e-12 - 1.0) < 0.10
    assert fit['T_semantics'] == 'colour'                     # No z: F-63


# ② T-67: all-or-nothing truncation + boundary hits judged untrustworthy

def test_t67_rank_deficient_cov_is_all_or_nothing():
    # Rank-deficient J (the 2nd column = 2× the 1st) ⇒ Σ null as a whole, no finite σ from "editing the singular values"
    J = np.array([[1.0, 2.0], [2.0, 4.0], [3.0, 6.0]])
    s0, reason = CT._cov_from_jac(J, dof=1)
    assert s0 is None and reason == 'rank_deficient'
    # dof ≤ 0 ⇒ the same verdict (F-93③)
    s0, reason = CT._cov_from_jac(np.eye(3), dof=0)
    assert s0 is None and reason == 'dof_le_0'
    # Full-rank contrast: Σ finite
    s0, reason = CT._cov_from_jac(np.array([[1.0, 0.2], [2.0, 1.0], [3.0, 0.4]]), dof=1)
    assert s0 is not None and reason is None


def test_t67_bound_hit_sigma_null_with_ca44():
    nu, flux, sig = _pl_spec(beta=-2.0)                       # The true value lands on the lower bound
    fit = CT.fit_spectrum('pl', nu, flux, sig, err_method='covariance',
                          err_seed=SEED, mask_hash='m1')
    assert fit['engine_status']['active_mask'][0] != 0        # beta hits the lower bound
    assert fit['sigma_theta']['beta'] is None                 # That σ is judged untrustworthy
    assert fit['sigma_theta']['A'] is not None                # Those hitting no boundary are emitted as usual
    assert fit['err_source']['beta'] == 'none'
    assert fit['err_low']['beta'] is None and fit['err_high']['beta'] is None
    codes = [w['code'] for w in fit['warnings']]
    assert 'CA-44' in codes


# ③ F-28 profile vs F-95 bootstrap: same-line agreement, direction, and fallback

def test_f28_profile_asymmetric_default():
    nu, flux, sig = _pl_spec()
    fit = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    assert fit['err_source'] == {'beta': 'profile', 'A': 'profile'}
    for k in ('beta', 'A'):
        assert fit['err_low'][k] is not None and fit['err_high'][k] is not None
    assert fit['err_low']['A'] != fit['err_high']['A']        # F-28: the asymmetric interval


def test_f95_bootstrap_consistent_reproducible_seeded():
    nu, flux, sig = _pl_spec()
    prof = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    boot = CT.fit_spectrum('pl', nu, flux, sig, err_method='bootstrap',
                           n_boot=80, err_seed=SEED, mask_hash='m1')
    assert boot['err_source'] == {'beta': 'bootstrap', 'A': 'bootstrap'}
    assert boot['rng_algo'] == 'pcg64' and boot['err_seed'] == SEED
    for k in ('beta', 'A'):
        assert boot['err_low'][k] > 0 and boot['err_high'][k] > 0
        # Same-line direction/magnitude agreement: the bootstrap width and the profile width differ by less than a factor of 2 (tolerance)
        ratio = boot['err_high'][k] / prof['err_high'][k]
        assert 0.5 < ratio < 2.0
    # T-66 (shrunk domain): same seed byte-identical; changing the seed changes the bootstrap but not the profile
    boot2 = CT.fit_spectrum('pl', nu, flux, sig, err_method='bootstrap',
                            n_boot=80, err_seed=SEED, mask_hash='m1')
    assert boot['err_low'] == boot2['err_low'] and boot['err_high'] == boot2['err_high']
    prof2 = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED + 1, mask_hash='m1')
    assert prof2['err_low'] == prof['err_low']                # The profile is seed-independent


def test_f28_profile_budget_fallback_to_bootstrap():
    nu, flux, sig = _pl_spec()
    fit = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED,
                          n_profile_points=300, mask_hash='m1')  # 600 refits > 500
    assert fit['boot_budget_applied'] is True                 # F-28/CA-44⑦
    assert set(fit['err_source'].values()) == {'bootstrap'}
    assert any(w['code'] == 'CA-44' for w in fit['warnings'])


# ④ F-29: the nested F test and non-nested BIC tiering

def test_f29_nested_pair_small_p():
    nu, flux, sig = _dusty_spec()                             # Truth = pl_dust
    simple = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    rich = CT.fit_spectrum('pl_dust', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    out = CT.compare_models(simple, rich)
    assert out['test'] == 'f_test'
    assert out['p'] < C_FTEST_ALPHA                           # Nested true model ⇒ small p
    assert out['verdict'] == 'rich' and out['F'] > 1.0


def test_f29_mask_mismatch_and_nonnested_bic():
    nu, flux, sig = _pl_spec()
    a = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    b = CT.fit_spectrum('pl_dust', nu, flux, sig, err_seed=SEED, mask_hash='m2')
    out = CT.compare_models(a, b)
    assert out['verdict'] == 'rejected' and 'mask_hash' in out['reason']
    bb = CT.fit_spectrum('bb', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    out = CT.compare_models(a, bb)                            # pl vs bb is non-nested
    assert out['test'] == 'bic' and out['p'] is None
    assert out['verdict'] in ('rich', 'simple', 'inconclusive')
    if out['dbic'] is not None:
        assert abs(out['dbic']) >= C_BIC_MIN or out['verdict'] == 'inconclusive'


# ⑤ F-62: poly's Chebyshev basis and the cond_2 order reduction

def _poly_data(n=300):
    rng = np.random.default_rng(SEED)
    lam = np.linspace(4000.0, 9000.0, n)
    u = 2.0 * (np.log(lam) - np.log(lam.min())) / (np.log(lam.max()) - np.log(lam.min())) - 1.0
    M = np.polynomial.chebyshev.chebvander(u, 2)
    sig = np.full(n, 0.01)
    return lam, M @ [0.3, -0.8, 0.5] + rng.normal(0.0, sig), sig


def test_f62_poly_recovers_and_echoes_basis():
    lam, flux, sig = _poly_data()
    fit = CT.fit_poly(lam, flux, sig, order=7)
    assert fit['poly_basis'] == 'cheb_lnlambda' and fit['cond_2'] < 10.0
    for k, truth in (('c0', 0.3), ('c1', -0.8), ('c2', 0.5)):
        assert abs(fit['params'][k] / truth - 1.0) < 0.05     # Relative difference < 5%
    assert fit['poly_order'] == 7 and fit['warnings'] == []
    assert fit['engine'] is None                              # The linear layer does not go through trf


def test_f62_order_reduction_and_rejection():
    lam5 = np.linspace(4000.0, 9000.0, 5)
    u5 = 2.0 * (np.log(lam5) - np.log(lam5.min())) / (np.log(lam5.max()) - np.log(lam5.min())) - 1.0
    f5 = np.polynomial.chebyshev.chebvander(u5, 3) @ [0.1, 0.2, 0.3, 0.1]
    fit = CT.fit_poly(lam5, f5, np.full(5, 0.01), order=7)    # m<n ⇒ cond infinite
    assert fit['poly_order'] < 7                              # Automatic order reduction
    assert 'CA-20' in [w['code'] for w in fit['warnings']]
    with pytest.raises(CT.ContinuumError) as ei:              # Still over the limit at order 1 ⇒ refuse
        CT._poly_solve(np.ones((3, 2)), np.ones(3), 1, [])    # A rank-1 design matrix
    assert ei.value.code == 'CA-20'
    with pytest.raises(CT.ContinuumError) as ei:              # Q-15: the order cap
        CT.fit_poly(lam5, f5, np.full(5, 0.01), order=8)
    assert ei.value.code == 'E-14'


# ⑥ F-91⑦/Q-35: engine_status's nine keys and the err_seed contract

def test_q35_engine_status_nine_keys_and_seed_derivation():
    nu, flux, sig = _pl_spec()
    fit = CT.fit_spectrum('pl', nu, flux, sig, spec_hash='abc123456789', mask_hash='m1')
    assert set(fit['engine_status']) == ENGINE_KEYS
    assert fit['engine_status']['x_scale'] == 'jac'
    assert fit['err_seed'] == int('abc123456789', 16)         # Q-35's derived form
    assert fit['err_scope'] == {'beta': 'stat', 'A': 'stat'}  # F-93⑥
    for key in ('cov_method', 'rho_used', 'cond_G', 'n_boot', 'rng_algo', 'infl',
                'sigma_theta', 'sigma_theta_raw', 'amplitude_solution',
                'grid_converged', 'bic', 'err_semantics'):
        assert key in fit
    assert fit['amplitude_solution'] == 'closed_form_linear'  # F-27/F-91⑥
    with pytest.raises(CT.ContinuumError) as ei:
        CT.fit_spectrum('pl', nu, flux, sig, err_seed='x')    # The type domain
    assert ei.value.code == 'E-14'
    with pytest.raises(CT.ContinuumError) as ei:
        CT.fit_spectrum('pl', nu, flux, sig)                  # No seed, no hash
    assert ei.value.code == 'E-14'


# ⑦ T-59's source-level scan: engine uniqueness and no partial truncation

def test_t59_source_scan_no_forbidden_engines():
    'T-59②: AST-level scan of call sites ("forbidden words" in docstrings/comments do not count as call sites).'
    import ast
    import os
    src = open(os.path.join(os.path.dirname(CT.__file__), 'continuum.py'),
               encoding='utf-8').read()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, 'id', '')
        assert name not in ('curve_fit', 'spline', 'matrix_rank', 'effective_rank'), name
        if name == 'least_squares':
            kws = {k.arg: k.value for k in node.keywords}
            if 'method' in kws:
                assert kws['method'].value == 'trf'          # F-91①②: the unique engine form
            assert 'loss' not in kws and 'f_scale' not in kws  # D-15: robust loss forbidden
    assert "method='trf'" in src                              # The engine form is present in the source


# ⑧ F-30: the closure's three-candidate mapping

def test_f30_closure_three_candidates():
    nu, flux, sig = _pl_spec()
    fit = CT.fit_spectrum('pl', nu, flux, sig, err_seed=SEED, mask_hash='m1')
    cl = CT.closure_from_fit(fit)
    beta = fit['params']['beta']
    assert len(cl['cand']) == 3 and len(cl['p_indices']) == 3
    assert cl['p_indices'] == pytest.approx(
        [2 * beta, 2 * beta + 1.0, 2 * beta + 2.0], rel=1e-12)
    assert cl['p_err_lo'] == pytest.approx([2 * fit['err_low']['beta']] * 3, rel=1e-12)
    assert cl['p_err_hi'] == pytest.approx([2 * fit['err_high']['beta']] * 3, rel=1e-12)
    assert cl['err_source'] == 'delta_method' and cl['err_scope'] == 'stat'
    assert cl['factor_lo'] <= min(cl['p_indices']) and cl['factor_hi'] >= max(cl['p_indices'])
    assert len(cl['note']) > 0                                # The three candidates are alternative mappings
    with pytest.raises(CT.ContinuumError):                    # Models without β do not apply
        bb = CT.fit_spectrum('bb', nu, flux, sig, err_seed=SEED)
        CT.closure_from_fit(bb)


# T-68: infl only inflates, never shrinks (the F-93④ sentinel)

def test_t68_infl_only_inflates():
    nu, flux, sig = _pl_spec()
    base = CT.fit_spectrum('pl', nu, flux, sig, err_method='covariance',
                           err_seed=SEED)
    r0 = base['chi2'] / base['dof']                            # ≈1 (for calibration)
    flat = CT.fit_spectrum('pl', nu, flux, sig * (2.0 * r0 ** 0.5),
                           err_method='covariance', err_seed=SEED)   # ⇒ chi2/dof=0.25
    assert flat['chi2'] / flat['dof'] == pytest.approx(0.25, rel=1e-6)
    assert flat['infl'] == 1.0                                # Only inflates, never shrinks
    for k in flat['sigma_theta']:
        assert flat['sigma_theta'][k] == pytest.approx(
            flat['sigma_theta_raw'][k], rel=1e-12)
    tight = CT.fit_spectrum('pl', nu, flux, sig * (0.5 * r0 ** 0.5),
                            err_method='covariance', err_seed=SEED)  # ⇒ chi2/dof=4
    assert tight['chi2'] / tight['dof'] == pytest.approx(4.0, rel=1e-6)
    assert tight['infl'] == pytest.approx(2.0, rel=1e-9)      # infl = sqrt(chi2/dof)
    for k in tight['sigma_theta']:
        assert tight['sigma_theta'][k] == pytest.approx(
            2.0 * tight['sigma_theta_raw'][k], rel=1e-9)
    assert tight['chi2'] is not None and tight['dof'] is not None  # Echoed side by side
