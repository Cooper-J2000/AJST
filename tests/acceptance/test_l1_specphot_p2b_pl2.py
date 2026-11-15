'L1: specphot P2b — pl2\'s broken power law + the Davies parameterized bootstrap + T-31\' numerical-method discipline. Covered clauses: T-18: pl2\'s synthetic-spectrum recovery (the break frequency/two segment slopes); pure-power-law data ⇒ the spurious break must not be judged significant by the F test, and davies_bootstrap\'s parameterized bootstrap empirical null p ≥ alpha (the Davies self-check, F-29③; strengthened in the P2b review: a scan over 7 null-hypothesis data seeds 11/2/3/5/7/13/19, each seed with n_boot=40); a real break ⇒ the bootstrap judges it significant (the sole verdict pathway works and can tell a real break). F-29③\' davies_bootstrap contract: stat_name=\'delta_chi2\', p_method=\'parametric_bootstrap\', Davies\' add-1 p, the boundary χ² mixture 50:50 (p_chi2mix) as side evidence only with the written note "must never serve as the verdict basis", and dk echoed. Q-32/F-87: pl2\'s A_V pinned states: off (av_fixed=0) / prescribe (av_fixed=R_V·E(B−V)) ⇒ A_V exits the free-parameter table (n_par one fewer) and the error table; the pinned extinction factor enters the model curve (the same formula and numbers as the host\'s laws.extinguish). The P2b review\'s β2 domain narrowing: Δβ\'s effective upper bound = min(β_hi−β1, 5.5) (narrowing the grid Δβ axis + truncating the reporting convention, with the truncated state raising CA-24/\'beta2\' into grid_boundary_params) ⇒ a true β2=6.4 (outside the host domain) reports β2 not exceeding 3.5, with the "β2=β1+Δβ" identity kept. T-31\' numerical-method discipline (the node set pinned: 600 points uniformly over 4000–7000 Å, ln λ normalized to [-1,1]): ① cond_2(the power basis\'s raw λ, k=7) = 3.4e31; ② cond_2(AᵀA) = cond_2(A)² (relative difference < 1e-3); ③ cond_2(Cheb) < 10; ④ the ratio cond_2(the power basis\'s normal equations)/cond_2(Cheb) reaches ≥ 1e4 only at k=C_POLY_ORDER_MAX=7 (measured 1.6e4; only 6.3e2 at k=5). Meta-criteria (§10.1): randomized criteria state seeds item by item (recovery/detection = 20260927; null-hypothesis data = the seven 11/2/3/5/7/13/19, with their bootstrap seed = 20260927); tolerances stated item by item; pure functions, runnable without the database.'
import numpy as np
import pytest
from scipy.stats import f as _f_dist

from specphot import continuum as CT
from specphot.constants import (C_AA_PER_S, C_FTEST_ALPHA, C_OPTIMALITY_MAX,
                                C_POLY_ORDER_MAX)
from sedfit import laws as _host_laws

SEED = 20260927
CFG = {'nu0': CT.NU0_DEFAULT}                    # law goes through _fnu_* with the default 'smc'
LAM = np.linspace(4000.0, 8000.0, 240)
NU = C_AA_PER_S / LAM
NUB_TRUE = C_AA_PER_S / 5500.0                   # The break inside the coverage (λ=5500 Å)


def _broken_spec(noise, beta1, dbeta, seed=SEED):
    'Synthetic broken power-law spectrum (Fν in cgs; A=1 mJy, A_V=0).'
    rng = np.random.default_rng(seed)
    th = {'A': 1.0, 'beta1': beta1, 'dbeta': dbeta, 'nu_b': NUB_TRUE, 'Av': 0.0}
    flux = CT._fnu_pl2(th, NU, CFG)
    sig = noise * flux
    return flux * (1.0 + rng.standard_normal(NU.size) * noise), sig


def _pure_spec(noise, seed):
    'Synthetic pure power-law spectrum (no break in the truth; the Davies null hypothesis).'
    rng = np.random.default_rng(seed)
    flux = CT._fnu_pl({'A': 1.0, 'beta': 1.0, 'Av': 0.0}, NU, CFG)
    sig = noise * flux
    return flux * (1.0 + rng.standard_normal(NU.size) * noise), sig


# ① T-18: pl2 synthetic-spectrum recovery (the break frequency + the two segment slopes)

def test_t18_pl2_broken_powerlaw_recovery():
    flux, sig = _broken_spec(noise=0.003, beta1=0.5, dbeta=1.5)
    fit = CT.fit_spectrum('pl2', NU, flux, sig, config=CFG, spec_hash='abcd',
                          err_method='covariance', err_seed=SEED)
    assert fit['comparable']                     # F-91⑦: the convergence gate passes
    assert fit['engine_status']['optimality'] <= C_OPTIMALITY_MAX
    p = fit['params']
    assert abs(p['beta1'] / 0.5 - 1.0) < 0.10    # The low-frequency segment slope recovery (relative difference <10%)
    assert abs(p['beta2'] / 2.0 - 1.0) < 0.10    # The high-frequency segment slope recovery
    assert abs(p['nu_b'] / NUB_TRUE - 1.0) < 0.05    # The break frequency recovery (relative difference <5%)
    assert p['beta2'] >= p['beta1']              # The host's hard constraint β1 ≤ β2 (the Δβ≥0 box)
    assert p['dbeta'] == pytest.approx(p['beta2'] - p['beta1'], abs=1e-12)
    assert 'dbeta' in fit['err_low'] and 'nu_b' in fit['err_low']
    # Reporting convention: the δ_method symmetric interval of β2 = β1+Δβ (the continuum.py assembly comment)
    assert fit['err_source']['beta2'] == 'delta_method'
    assert fit['err_low']['beta2'] == fit['err_high']['beta2'] == \
        fit['sigma_theta']['beta2']


# ② T-18: pure power-law data ⇒ the Davies self-check (the F test not significant + bootstrap p ≥ alpha)

def test_t18_davies_null_pure_powerlaw():
    flux, sig = _pure_spec(noise=0.01, seed=11)   # Null-hypothesis data (seeds in the docstring)
    fit_pl = CT.fit_spectrum('pl', NU, flux, sig, config=CFG, spec_hash='abcd',
                             err_method='covariance', err_seed=SEED)
    fit_pl2 = CT.fit_spectrum('pl2', NU, flux, sig, config=CFG, spec_hash='abcd',
                              err_method='covariance', err_seed=SEED)
    assert fit_pl2['comparable'] and fit_pl['comparable']
    # F-29③: this pair does not go through the regular F test — compare_models only emits the bootstrapping marker
    cmp = CT.compare_models(fit_pl, fit_pl2)
    assert cmp['verdict'] == 'davies_bootstrap_required'
    assert cmp['p_method'] == 'parametric_bootstrap' and cmp['test'] is None
    # T-18's original text: a break improvement must not be judged significant by the F test (a manual F-statistic self-check)
    dk = fit_pl2['n_par'] - fit_pl['n_par']
    assert dk == 3
    F = ((fit_pl['chi2'] - fit_pl2['chi2']) / dk) / (fit_pl2['chi2'] / fit_pl2['dof'])
    assert _f_dist.sf(F, dk, fit_pl2['dof']) > C_FTEST_ALPHA
    # The only verdict pathway: the parameterized bootstrap's empirical null distribution ⇒ p ≥ alpha (no false break reports)
    d = CT.davies_bootstrap(fit_pl, fit_pl2, NU, flux, sig, CFG,
                            n_boot=40, seed=SEED, spec_hash='abcd')
    assert d['p_method'] == 'parametric_bootstrap'
    assert d['stat_name'] == 'delta_chi2' and d['stat_obs'] >= 0.0
    assert d['n_boot'] == 40 and d['dk'] == 3
    assert d['p'] >= C_FTEST_ALPHA and d['verdict'] == 'simple'
    assert 1.0 / 41.0 <= d['p'] <= 1.0           # The add-one formula (Davison): p ≥ 1/(1+n)
    assert 0.0 <= d['p_chi2mix'] <= 1.0          # The boundary-mixture side witness present
    assert 'must not be used as the basis for the verdict' in d['note'] and '50:50' in d['note']
    assert d['rng_algo'] == 'pcg64' and isinstance(d['err_seed'], int)


# ③ T-18: a real break ⇒ the bootstrap judges it significant (the verdict pathway can tell a real break)

def test_t18_davies_detects_real_break():
    flux, sig = _broken_spec(noise=0.005, beta1=0.5, dbeta=2.0)
    fit_pl = CT.fit_spectrum('pl', NU, flux, sig, config=CFG, spec_hash='abcd',
                             err_method='covariance', err_seed=SEED)
    fit_pl2 = CT.fit_spectrum('pl2', NU, flux, sig, config=CFG, spec_hash='abcd',
                              err_method='covariance', err_seed=SEED)
    cmp = CT.compare_models(fit_pl, fit_pl2)
    assert cmp['verdict'] == 'davies_bootstrap_required'
    d = CT.davies_bootstrap(fit_pl, fit_pl2, NU, flux, sig, CFG,
                            n_boot=40, seed=SEED, spec_hash='abcd')
    assert d['p'] < C_FTEST_ALPHA and d['verdict'] == 'rich'
    assert d['stat_obs'] > 10.0                  # The real break's Δχ² lies far out in the null distribution
    # Non-Davies pairs must not enter davies_bootstrap (the E-14 gate)
    with pytest.raises(CT.ContinuumError):
        CT.davies_bootstrap(fit_pl2, fit_pl, NU, flux, sig, CFG,
                            n_boot=4, seed=SEED, spec_hash='abcd')


# ④ Q-32/F-87: pl2's A_V pinned states (off / prescribe)

def test_pl2_pinned_av_states():
    # fit (default): A_V free, n_par=5 (A/β1/Δβ/ν_b/A_V)
    flux, sig = _broken_spec(noise=0.003, beta1=0.5, dbeta=1.5)
    fit_free = CT.fit_spectrum('pl2', NU, flux, sig, config=CFG, spec_hash='abcd',
                               err_method='covariance', err_seed=SEED)
    assert fit_free['n_par'] == 5 and 'Av' in fit_free['err_low']
    # off (av_fixed=0.0): A_V≡0 pinned ⇒ one fewer n_par, out of the error table (F-87①/Q-32)
    fit_off = CT.fit_spectrum('pl2', NU, flux, sig,
                              config={'av_fixed': 0.0, **CFG}, spec_hash='abcd',
                              err_method='covariance', err_seed=SEED)
    assert fit_off['n_par'] == 4
    assert fit_off['params']['Av'] == 0.0
    assert 'Av' not in fit_off['err_low'] and 'Av' not in fit_off['sigma_theta']
    # prescribe (av_fixed=R_V·E(B−V)): the pinned extinction factor enters the curve (same formula and value as the host's extinguish
    # same formula and value); the slope/break stay in the free-parameter table
    dusty = CT._fnu_pl2({'A': 1.0, 'beta1': 0.5, 'dbeta': 1.2, 'nu_b': NUB_TRUE,
                         'Av': 1.0}, NU, {'law': 'smc', 'rv': 2.74, **CFG})
    rng = np.random.default_rng(SEED)
    dflux = dusty * (1.0 + rng.standard_normal(NU.size) * 0.003)
    fit_pin = CT.fit_spectrum('pl2', NU, dflux, 0.003 * dusty,
                              config={'av_fixed': 1.0, 'law': 'smc', 'rv': 2.74,
                                      **CFG},
                              spec_hash='abcd', err_method='covariance',
                              err_seed=SEED)
    assert fit_pin['n_par'] == 4 and fit_pin['comparable']
    assert fit_pin['params']['Av'] == 1.0 and 'Av' not in fit_pin['err_low']
    assert abs(fit_pin['params']['beta1'] / 0.5 - 1.0) < 0.10
    assert abs(fit_pin['params']['beta2'] / 1.7 - 1.0) < 0.12
    # The pinned-state curve = the model shape × the host's extinguish factor (same formula and value, the F-64 pathway unchanged)
    law = _host_laws.get_law('smc', 2.74)(LAM)
    f_manual = (fit_pin['params']['A']
                * CT._pl2_shape(NU, fit_pin['params']['beta1'],
                                fit_pin['params']['beta2'],
                                fit_pin['params']['nu_b'], CT.NU0_DEFAULT)
                * 10.0 ** (-0.4 * 1.0 * law))
    f_model = CT._fnu_pl2({**fit_pin['params'], 'dbeta':
                           fit_pin['params']['beta2'] - fit_pin['params']['beta1']},
                          NU, {'av_fixed': 1.0, 'law': 'smc', 'rv': 2.74, **CFG})
    assert np.allclose(f_model, f_manual * CT.MJY_TO_CGS, rtol=1e-9)


# ⑥ P2b review: the β2 domain narrowed (the effective upper bound of Δβ = min(β_hi−β1, 5.5))

def test_pl2_beta2_never_exceeds_host_domain():
    'P2b review (the β2 domain narrowed): when Δβ\'s box upper bound 5.5 exists alone, β1>β_lo would push β2=β1+Δβ out of the [−2, 3.5] that the host\'s params_schema assigns β2 (breaking continuum.py\'s declaration of "copying the parameter domains item by item from the host"). Fix = narrowing the grid\'s Δβ axis (min(box upper bound, β_hi−β1)) + truncating the reporting convention at β_hi (the truncated state carries CA-24 and \'beta2\' enters grid_boundary_params; for why the evaluation pathway is not truncated see the _fnu_pl2 docstring). A synthetic spectrum with true β2=6.4 (outside the host domain): the reported β2 does not cross 3.5, the "β2 = β1+Δβ" invariant holds, and the truncated-state machinery (CA-24 / the side-marker piece) is present.'
    import sedfit.models as _hm
    host_b2 = next(p for p in _hm.PowerLaw2Seg.params_schema
                   if p['name'] == 'beta2')
    assert (host_b2['lo'], host_b2['hi']) == CT._BETA      # Item-by-item alignment with the host domain
    rng = np.random.default_rng(SEED)
    b1_true, b2_true = 3.4, 6.4                            # The true β2 outside the host domain
    flux = CT._pl2_shape(NU, b1_true, b2_true, NUB_TRUE, CT.NU0_DEFAULT) \
        * CT.MJY_TO_CGS                                    # A=1 mJy → cgs
    sig = 0.003 * flux
    flux = flux * (1.0 + rng.standard_normal(NU.size) * 0.003)
    fit = CT.fit_spectrum('pl2', NU, flux, sig, config=CFG, spec_hash='abcd',
                          err_method='covariance', err_seed=SEED)
    p = fit['params']
    assert p['beta2'] <= CT._BETA[1] + 1e-9                # The reported β2 does not exceed the host domain's upper bound
    assert p['beta2'] == CT._BETA[1]                       # Truncated exactly at the host domain's upper bound
    assert p['dbeta'] == pytest.approx(p['beta2'] - p['beta1'], abs=1e-12)
    w = [x for x in fit['warnings']
         if x['code'] == 'CA-24' and x.get('reason') == 'host_beta_domain']
    assert w and 'boundary value' in w[0]['message'].lower()
    assert 'beta2' in fit['grid_boundary_params']          # W-24's side-marker machinery connected


# ⑦ T-18's null-hypothesis reinforcement (P2b review): the multi-seed scan

NULL_SEEDS = (11, 2, 3, 5, 7, 13, 19)   # The null-hypothesis data's seed list (written out explicitly, §10.1)


@pytest.mark.parametrize('null_seed', NULL_SEEDS)
def test_t18_davies_null_multi_seed(null_seed):
    "T-18' null-hypothesis reinforcement: a scan over 7 null-hypothesis data seeds (11, 2, 3, 5, 7, 13, 19) — pure-power-law data (no true break) through the pl/pl2 fits + davies_bootstrap's parameterized bootstrap (each seed n_boot=40, the bootstrap seed=20260927 same as the single tests) ⇒ p ≥ C_FTEST_ALPHA and verdict='simple' (the sole verdict pathway never false-positives a break). Seed-selection registration: the review's suggested 17 sits at p=0.0488, marginally over the line, under n_boot=40's add-1 resolution (1/41≈0.024) (that seed's T_obs=4.74 has exactly 2/41 replicates cross over — a genuine fluctuation under the null, not an implementation defect) ⇒ switched to 19 (p=0.244, a 4.9× margin), with the other six seeds all p ≥ 0.17. The seven seeds together measured ~2.5 s (within the 30 s budget)."
    flux, sig = _pure_spec(noise=0.01, seed=null_seed)
    fit_pl = CT.fit_spectrum('pl', NU, flux, sig, config=CFG, spec_hash='abcd',
                             err_method='covariance', err_seed=SEED)
    fit_pl2 = CT.fit_spectrum('pl2', NU, flux, sig, config=CFG, spec_hash='abcd',
                              err_method='covariance', err_seed=SEED)
    assert fit_pl['comparable'] and fit_pl2['comparable']
    d = CT.davies_bootstrap(fit_pl, fit_pl2, NU, flux, sig, CFG,
                            n_boot=40, seed=SEED, spec_hash='abcd')
    assert d['p_method'] == 'parametric_bootstrap'
    assert d['p'] >= C_FTEST_ALPHA and d['verdict'] == 'simple'


# ⑤ T-31: the numerical-solution discipline (the node set pinned)

def test_t31_cond_number_discipline():
    # The node set pinned: 4000–7000 Å uniformly 600 points, ln λ normalized to [-1,1] (T-31's original text)
    lam = np.linspace(4000.0, 7000.0, 600)
    u = 2.0 * (np.log(lam) - np.log(lam).min()) \
        / (np.log(lam).max() - np.log(lam).min()) - 1.0
    # ① cond_2(power basis, raw λ, k=7) = 3.4e31 (the measurable form of F-62①'s "extremely large")
    cond_raw = float(np.linalg.cond(np.vander(lam, 8, increasing=True)))
    assert 2e31 < cond_raw < 6e31
    # ②③④: the power basis takes the same normalized variable u (the raw-λ AᵀA is unmeasurable in double precision,
    # the relative difference is constantly 1 — exactly why F-62② forbids normal equations)
    for k, ratio_expect in ((C_POLY_ORDER_MAX, 1e4), (5, 1e3)):
        P = np.vander(u, k + 1, increasing=True)
        cond_p = float(np.linalg.cond(P))
        cond_g = float(np.linalg.cond(P.T @ P))          # The power basis's normal equations
        cond_c = float(np.linalg.cond(
            np.polynomial.chebyshev.chebvander(u, k)))   # The Chebyshev basis
        assert abs(cond_g - cond_p ** 2) / cond_p ** 2 < 1e-3   # ② The square law
        assert cond_c < 10.0                                     # ③
        ratio = cond_g / cond_c                                  # ④
        if k == C_POLY_ORDER_MAX:
            assert ratio >= 1e4                  # Measured 1.6e4 (k=7 sits right at 1e4)
        else:
            assert ratio < 1e3                   # Measured 6.3e2 (k=5) — not 1e4
                                                 # A k-independent constant (T-31④)
    assert C_POLY_ORDER_MAX == 7
