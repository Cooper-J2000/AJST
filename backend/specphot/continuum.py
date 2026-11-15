"specphot's S2 continuum fitting — the pure-function layer (spec 02 §3.8 + §3.9.3, P2 slice 2a). Delivered: the six-model library (pl/pl_dust/pl2/bb/pl_bb/dbb, aliases ↔ host registry keys, F-27) + the poly baseline (F-62) + the engine wrapper (F-91) + covariance gatekeeping (F-93) + GLS whitening (F-92) + statistical inference (F-28's profile / F-95's bootstrap / F-29's comparison / F-30's closure / F-29③' Davies parameterized bootstrap). No API routes attached; the host dust's three states (F-87…F-90) and the extinction-law out-of-domain echo (F-64①) are wired in slice 2c. Discipline anchors: - Engine unification (F-91, T-59): always least_squares(method='trf', x_scale='jac', diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX); 'lm'/curve_fit/loss= are forbidden (D-15: loss= makes 2·cost ≠ chi2). The grid and closed-form amplitude solutions produce only x0 (F-91⑤⑥, with grid_converged = initialization quality, never evidence of convergence; A remains a free parameter in the final fit). - Covariance all-or-nothing (F-93, T-67/T-68): any singular value ≤ eps·max(shape)·s₁ or dof ≤ 0 ⇒ Σ_θ null as a whole, all σ null + CA-44; editing singular values/taking the effective rank is forbidden; chi2=2·cost; infl=sqrt(max(1,chi2/dof)) only inflates, never shrinks. - GLS whitening (F-92): ρ comes from errors.rho_lag1, estimated once and reused throughout; AR(1) Cholesky whitening r̃=L⁻¹r, J̃=L⁻¹J; with n>C_CHOLESKY_MAX or ρ unestimable ⇒ the diag_infl downgrade + err_source='covariance_approx'. cov_method ∈ {chol_gls,svd_pinv,diag_infl,none}. - Error inference (F-28/F-95/Q-35): the default is the Δχ²=1 profile (one parameter fixed, the rest refit); the profile refits and the bootstrap share C_BOOT_N_BUDGET, falling back to bootstrap quantiles + CA-44③ + boot_budget_applied when over. err_seed (Q-35): null ⇒ int(spec_hash,16); the generator is constructed in exactly one way = Generator(PCG64(err_seed)), with rng_algo='pcg64'. - Model comparison (F-29): nested pairs get F tests (pl⊂pl_dust Δk=1; pl/bb⊂pl_bb Δk=2) with significance C_FTEST_ALPHA; non-nested pairs compare only BIC tiers (C_BIC_MIN); a mask_hash mismatch or either side CA-44① ⇒ comparison refused; BIC's k counts only free parameters. pl→pl2 is a nested pair but its break ν_b is unidentifiable under the null (the Davies problem, F-29③) ⇒ ordinary F/Δχ²/ΔBIC must never serve as the verdict; the sole verdict pathway = davies_bootstrap's parameterized bootstrap empirical null distribution (p_method='parametric_bootstrap'; the boundary χ² mixture 50:50 is only a self-check side witness). - The closure (F-30): three candidates p=2β/2β+1/2β+2 (the host models.py:96-99 derived() mapping), with interval endpoints = the linear map G=2·err (delta_method); the three candidates are alternatives, not the same physical quantity. - poly (F-62): the Chebyshev basis, ln λ normalized to [-1,1], the linear layer via lstsq (SVD, normal equations forbidden); cond_2 > C_COND_MAX reduces order automatically with CA-20, and refusing at order 1 still over the limit means the model is refused."
import math

import numpy as np
import scipy
import scipy.linalg
from scipy.optimize import least_squares
from scipy.stats import chi2 as _chi2_dist
from scipy.stats import f as _f_dist

from sedfit import laws as _host_laws          # F-64: the extinction law's sole pathway (five keys)
from sedfit.models import planck_nu as _planck_nu   # F-27's pure computation artifact

from . import errors as _errs                  # rho_lag1 / corr_inflation（F-92⑤）
from .constants import (C_AA_PER_S, C_BIC_MIN, C_BOOT_N, C_BOOT_N_BUDGET,
                        C_CHOLESKY_MAX, C_COND_MAX, C_DEGEN_RHO, C_DIFF_STEP,
                        C_EDGE_SPREAD_MAX, C_EDGE_WIN_FRAC, C_FTEST_ALPHA,
                        C_GRID_EVAL_MAX, C_GRID_MAX_PER_AXIS, C_LEVERAGE_K,
                        C_MAX_BOOT, C_MAX_STARTS, C_NFEV_MAX, C_NONPOS_FRAC_MAX,
                        C_OPTIMALITY_MAX, C_POLY_ORDER_MAX, C_RHO_MIN)

MJY_TO_CGS = 1e-26            # 1 mJy = 1e-26 erg/cm²/s/Hz (the same value as the host's models.py)
NU0_DEFAULT = 5e14            # The power law's reference frequency in Hz (the host convention, λ=5995.85 Å), echoed as-is
ENGINE = 'least_squares.trf'  # F-91⑦'s constant value
# The inner termination tolerance (implementation discretion): must be stricter than C_OPTIMALITY_MAX's post-hoc threshold, otherwise ftol/xtol
# terminate first and the post-hoc optimality always trips CA-44①; engine forms like C_DIFF_STEP/max_nfev still follow §7.7's table.
_FTOL = 1e-14
# The χ² threshold for the post-hoc optimality's plateau verdict (implementation discretion; §7.5 has no such constant name ⇒ no C_* is created): when a feasible descent
# probe's χ² gain falls below this value it is a numerical plateau (a 240-point spectrum's statistical resolution unit is Δχ²=1; 1e-3
# is far below any statistical significance; a genuinely unconverged descent gain is O(1) or more). See _posthoc_optimality.
_KKT_PLATEAU_CHI2 = 1e-3


class ContinuumError(Exception):
    'S2 fitting-side rejection (with E-/CA- codes and reason).'

    def __init__(self, code, reason):
        super().__init__(f'{code}: {reason}')
        self.code = code
        self.reason = reason


def _warn(code, message, **kw):
    'Same shape as continuum_api._warn (since the P2b review this module also emits warnings carrying a reason: the host β domain truncation of the pl2 reporting convention, CA-24/host_beta_domain).'
    w = {'code': code, 'message': message}
    w.update(kw)
    return w


def av_ebv(av=None, ebv=None, rv=3.1):
    "The **module-unique** A_V ↔ E(B−V) conversion of T-55/F-88 (A_V = R_V·E(B−V), same source as the RV definition at extinction.py:25 on the Galactic side). One-way given: give av to get ebv (on the fit side it is display-only; F-90 forbids feeding the displayed value back into computation); give ebv to get av (prescribe is the sole entry that pins A_V). Both given or both missing ⇒ E-14. Any other code path needing this pair must import this function (F-88: no second place with the arithmetic, pinned by T-55's round-trip consistency)."
    if (av is None) == (ebv is None):
        raise ContinuumError('E-14', 'av_ebv: exactly one of av and ebv must be given (T-55 single arithmetic)')
    r = float(rv)
    if not (math.isfinite(r) and r > 0.0):
        raise ContinuumError('E-14', f"R_V={rv!r} invalid: it must be a positive finite number")
    return (float(av) / r) if av is not None else (float(ebv) * r)


# 1. The model library (aliases ↔ host registry keys, F-27; the analytic forms follow §3.8's table, never invented)

# The parameter domains copy the host sedfit/models.py's params_schema item by item (lo/hi/scale):
_A_PL = (1e-6, 1e4)        # PowerLawDust.A（mJy，log）
_A_PLBB = (1e-8, 1e4)      # BBPowerLaw.A（mJy，log）
_BETA = (-2.0, 3.5)        # beta（linear）
_T = (1e3, 3e5)            # BlackBody.T（K，log）
_T1 = (2e4, 3e5)           # TwoBlackBody.T1 (the hot component; non-overlapping with T2's interval)
_T2 = (1e3, 2e4)           # TwoBlackBody.T2 (the cold component)
_R = (1e12, 1e18)          # R [cm] (with z, log)
_RD = (1e-16, 1e-6)        # RD = R/D_L (without z, log)
_AV = (0.0, 6.0)           # A_V [mag] (linear, the host's same domain)
_NUB = (1e8, 1e20)         # PowerLaw2Seg.nu_b [Hz] (log, the host's original domain; narrowed per
                           # F-91② to within the data's frequency coverage at fit time, see fit_spectrum)
_PL2_S = 3.0               # powerlaw_2seg's break smoothness s (§3.8's "s fixed at 3.0";
                           # the host's models.py:162 defaults to the same value. §7.5 has no such constant name ⇒
                           # no C_* is created; a module-internal fixed value only)


def _bb_rname(cfg, suffix=''):
    "The two branches of F-63: with z (and D_L given), fit R[cm] ⇒ T_semantics='effective'; without z, fit RD=R/D_L ⇒ 'colour' (R/L output null + CA-15)."
    return 'R' + suffix if (cfg.get('z') and cfg.get('dl_cm')) else 'RD' + suffix


def _nu0(cfg):
    return float(cfg.get('nu0') or NU0_DEFAULT)


def _fnu_pl(th, nu, cfg):
    'Fν = A·(ν/ν0)^(−β) (the A_V≡0 fixed branch), A in mJy → cgs.'
    return th['A'] * (nu / _nu0(cfg)) ** (-th['beta']) * MJY_TO_CGS


# The host-extinction A(λ_rest)/A(V) array memo (a P2b performance gap-fill): key = (law, rv, z, the ν grid
# byte-identical). The same spectrum's model evaluation runs tens of thousands of times with an unchanged ν grid ⇒ the curve is computed once; the host
# dust_extinction's G03/P92 curves rebuild splines on every evaluation (measured ~0.04 ms each), and without caching
# it would burn through ST-5's 5 s heavy-tier budget. A pure cache: on miss it still goes through sedfit.laws.get_law computed live
# (F-64's sole pathway unchanged), with the multiplication matching laws.extinguish term by term in the same formula and order ⇒ byte-identical values.
_LAW_MEMO = {}


def _extinguish(nu, f, cfg, av):
    'Fν × 10^(−0.4·A_V·law(λ_rest)) (the same formula as the host laws.extinguish, see the memo note above).'
    law = cfg.get('law', 'smc')
    rv = cfg.get('rv')
    z = cfg.get('z')
    nu = np.asarray(nu, dtype=float)
    key = (law, None if rv is None else float(rv),
           None if z is None else float(z), nu.tobytes())
    a = _LAW_MEMO.get(key)
    if a is None:
        lam_obs = C_AA_PER_S / nu
        lam_rest = lam_obs / (1.0 + float(z)) if z else lam_obs
        a = _host_laws.get_law(law, rv)(lam_rest)
        if len(_LAW_MEMO) > 8:
            _LAW_MEMO.clear()                 # Bounded: the spectrum count is finite; just clear and refill
        _LAW_MEMO[key] = a
    return np.asarray(f, dtype=float) * 10.0 ** (-0.4 * float(av) * a)


def _fnu_pl_dust(th, nu, cfg):
    'Fν = A·(ν/ν0)^(−β)·10^(−0.4·A_V·law(λ_rest)) (the same formula as the host laws.extinguish).'
    f = th['A'] * (nu / _nu0(cfg)) ** (-th['beta'])           # mJy
    f = _extinguish(nu, f, cfg, th['Av'])
    return f * MJY_TO_CGS


def _pl2_shape(nu, beta1, beta2, nu_b, nu0):
    'Two-segment smooth power-law shape (the same formula as the host PowerLaw2Seg._shape, largest exponent factored out to prevent overflow): A·[(ν/νb)^{sβ1}+(ν/νb)^{sβ2}]^{−1/s}, normalized to the value at ν0 (same as the host model_flux). For β1<β2, ν<νb asymptotes to ν^{−β1} and ν>νb to ν^{−β2}; for β1=β2 the shape is independent of ν_b (the Davies flat direction, F-29③).'
    x = np.asarray(nu, dtype=float) / float(nu_b)
    m = np.maximum(_PL2_S * beta1, _PL2_S * beta2)
    with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
        shape = x ** (-m / _PL2_S) * (x ** (_PL2_S * beta1 - m)
                                      + x ** (_PL2_S * beta2 - m)) ** (-1.0 / _PL2_S)
    x0 = np.asarray([nu0], dtype=float) / float(nu_b)
    with np.errstate(over='ignore', invalid='ignore', divide='ignore'):
        m0 = np.maximum(_PL2_S * beta1, _PL2_S * beta2)
        shape0 = (x0 ** (-m0 / _PL2_S)
                  * (x0 ** (_PL2_S * beta1 - m0)
                     + x0 ** (_PL2_S * beta2 - m0)) ** (-1.0 / _PL2_S))[0]
    return shape / shape0


def _fnu_pl2(th, nu, cfg):
    'Fν = A·[(ν/νb)^{sβ1}+(ν/νb)^{sβ2}]^{−1/s}·(extinction), with A in mJy normalized at ν0 (§3.8\'s pl2 row = the host\'s powerlaw_2seg; the A_V≡0 pinned branch skips extinction, same as pl). Internal parameterization: β2 = β1 + Δβ (th[\'dbeta\'] ≥ 0, the host\'s hard constraint β1 ≤ β2). The P2b review (β2\'s domain narrowed): when Δβ\'s box upper bound of 5.5 stands alone, β1 > β_lo would push β2 = β1+Δβ outside the [−2, 3.5] domain the host\'s params_schema gives β2 (breaking the "parameter domains copied item by item from the host" declaration). A box bound cannot express the coupled constraint Δβ ≤ β_hi−β1 (with β1 free); and **truncating at the evaluation site** (β2_eff = min(β1+Δβ, β_hi)) would introduce a zero-gradient truncation ridge into the objective surface — when the optimum of degenerate data such as amplitude-at-the-bound sits exactly on the ridge, trf crawls and overruns ST-5\'s budget (measured: an API-layer pl2 fit 0.74 s → 2.05 s) ⇒ truncation stays out of the evaluation path and lands in the **reporting convention** instead: fit_spectrum truncates th_out[\'beta2\'] at β_hi (rewriting dbeta in sync to keep the "β2=β1+Δβ" identity), flags the truncated state with CA-24 (the reported value is the host domain\'s boundary value, not the likelihood peak), and counts \'beta2\' into grid_boundary_params (W-24\'s annotation machine). Normal fits with β2 < β_hi (including all existing tests) are byte-for-byte unaffected.'
    f = float(th['A']) * _pl2_shape(nu, th['beta1'], th['beta1'] + th['dbeta'],
                                    th['nu_b'], _nu0(cfg))         # mJy
    if th.get('Av'):
        f = _extinguish(nu, f, cfg, th['Av'])
    return f * MJY_TO_CGS


def _bb_comp(nu, T, r, cfg):
    'Diluted single-component blackbody: π·Bν(T)·(R/D_L)² (without z, (R/D_L)²=RD² is fitted directly).'
    bnu = _planck_nu(nu, T)
    if _bb_rname(cfg) == 'R':
        return math.pi * bnu * (r / float(cfg['dl_cm'])) ** 2
    return math.pi * bnu * r ** 2


def _fnu_bb(th, nu, cfg):
    return _bb_comp(nu, th['T'], th[_bb_rname(cfg)], cfg)


def _fnu_pl_bb(th, nu, cfg):
    return _bb_comp(nu, th['T'], th[_bb_rname(cfg)], cfg) + _fnu_pl(th, nu, cfg)


def _fnu_dbb(th, nu, cfg):
    return (_bb_comp(nu, th['T1'], th[_bb_rname(cfg, '1')], cfg)
            + _bb_comp(nu, th['T2'], th[_bb_rname(cfg, '2')], cfg))


def _sanity(alias, pd, cfg):
    'Inherits the host sanity_checks verbatim (F-63; pure computation, never touches VegasAfterglow).'
    import sedfit.models as _hm
    meta = {'z': cfg.get('z'), 't_sel': cfg.get('t_sel_d'), 'has_uv': cfg.get('has_uv')}
    cls = {'pl': None, 'pl_dust': _hm.PowerLawDust, 'pl2': _hm.PowerLaw2Seg,
           'bb': _hm.BlackBody, 'pl_bb': _hm.BBPowerLaw, 'dbb': _hm.TwoBlackBody}[alias]
    return (_hm._beta_checks(pd.get('beta'), meta) if cls is None
            else cls.sanity_checks(pd, {}, meta))


# The parameter table/grid axes: the bb family swaps R↔RD parameter names per cfg's z branch (F-63); grid axes = non-linear
# parameters (log/linear domains, point counts), refined per dimension rather than a full Cartesian product (F-65).
def _params(alias, cfg):
    rr = (_R, 'R') if _bb_rname(cfg) == 'R' else (_RD, 'RD')
    if alias == 'pl':
        return [('A',) + _A_PL, ('beta',) + _BETA]
    if alias == 'pl_dust' or alias == 'pl2':
        # F-87③/F-87①: A_V pinned (prescribe-given / off constant 0) ⇒ it exits the free-parameter table
        # (n_par drops by one; the free-parameter table is built by this module per the host's domains, with zero host models.py changes)
        if alias == 'pl2':
            # The internal parameterization (β1 = the low-frequency slope, Δβ = β2−β1≥0): the host's hard constraint β1 ≤ β2
            # (models.py constraint) becomes Δβ's box lower bound of 0 — "no break" (Δβ=0) sits exactly on the allowed domain's **boundary** (F-29③'s original
            # convention); the exchange-symmetric full-box parameterization of (β1,β2)
            # has a mirror degeneracy plus an antisymmetric gradient identically 0 on the diagonal ridge — ill-conditioned, with trf on the ridge
            # early-stops on xtol and the post-hoc optimality always exceeds the limit. The reporting convention is β2 = β1 + Δβ (fit_spectrum
            # installs the beta2 key; Δβ echoes its own profile interval side by side as the dbeta key). The box upper bound 5.5 = the domain width
            # (β_hi−β_lo); Δβ's **effective** upper bound = min(β_hi−β1, 5.5) (the P2b review:
            # β2 always stays within the host's [−2,3.5] feasible domain) — a box bound cannot express the coupled
            # upper bound that varies with β1; the landing = narrowing the grid Δβ axis (_grid_starts) + truncating the reporting convention
            # (fit_spectrum, overruns raise CA-24), never truncating at the evaluation site (the reason is in
            # _fnu_pl2 docstring）。
            ps = [('A',) + _A_PL, ('beta1',) + _BETA, ('dbeta', 0.0, _BETA[1] - _BETA[0]),
                  ('nu_b',) + _NUB]
        else:
            ps = [('A',) + _A_PL, ('beta',) + _BETA]
        if cfg.get('av_fixed') is None:
            ps.append(('Av',) + _AV)
        return ps
    if alias == 'bb':
        return [('T',) + _T, (rr[1],) + rr[0]]
    if alias == 'pl_bb':
        return [('T',) + _T, (rr[1],) + rr[0], ('A',) + _A_PLBB, ('beta',) + _BETA]
    return [('T1',) + _T1, (rr[1] + '1',) + rr[0],       # dbb
            ('T2',) + _T2, (rr[1] + '2',) + rr[0]]


def _grid(alias, cfg):
    rn = _bb_rname(cfg)
    if alias == 'pl':
        return [('beta', 'linear', 9)]
    if alias == 'pl_dust':
        ax = [('beta', 'linear', 9)]
        if cfg.get('av_fixed') is None:      # With A_V pinned ⇒ the grid axis exits in sync (F-87③)
            ax.append(('Av', 'linear', 7))
        return ax
    if alias == 'pl2':
        # Av first (if free): with the dust level undetermined, single-axis scans of slope/breakpoints are absorbed by the dust,
        # so argmin always scans to an endpoint (a spurious initialization-quality difference, an empty CA-24 warning); only with Av settled are the slope and
        # ν_b scans meaningful. The β1 axis has 9 points at pl's resolution; the Δβ axis includes 0 (the Davies boundary).
        ax = [('Av', 'linear', 5), ('beta1', 'linear', 9), ('dbeta', 'linear', 5),
              ('nu_b', 'log', 9)]              # ν_b's log grid (F-65, the host scale='log')
        if cfg.get('av_fixed') is not None:
            ax = ax[1:]
        return ax
    if alias == 'bb':
        return [('T', 'log', 9), (rn, 'log', 7)]
    if alias == 'pl_bb':
        return [('T', 'log', 7), (rn, 'log', 5), ('beta', 'linear', 5)]
    return [('T1', 'log', 5), (rn + '1', 'log', 4),      # dbb
            ('T2', 'log', 5), (rn + '2', 'log', 4)]


# linear = the closed-form-solved linear-amplitude parameter name at grid points (F-27①: s = Σ w f m / Σ w m²,
# the same formula in whitened space); in the final fit it remains a free parameter (F-91⑥).
MODEL_SPECS = {
    'pl': {'host_key': 'powerlaw_dust', 'label': 'Power law (A_V≡0 fixed branch)',
           'linear': 'A', 'fixed': {'Av': 0.0}, 'fnu': _fnu_pl},
    'pl_dust': {'host_key': 'powerlaw_dust', 'label': 'Power law + host extinction',
                'linear': 'A', 'fixed': {}, 'fnu': _fnu_pl_dust},
    'pl2': {'host_key': 'powerlaw_2seg', 'label': 'Two-segment broken power law + host extinction',
            'linear': 'A', 'fixed': {}, 'fnu': _fnu_pl2},
    'bb': {'host_key': 'blackbody', 'label': 'Single blackbody',
           'linear': None, 'fixed': {}, 'fnu': _fnu_bb},
    'pl_bb': {'host_key': 'bb_powerlaw', 'label': 'Blackbody + power law',
              'linear': 'A', 'fixed': {}, 'fnu': _fnu_pl_bb},
    'dbb': {'host_key': '2blackbody', 'label': 'Double blackbody',
            'linear': None, 'fixed': {}, 'fnu': _fnu_dbb},
}

# F-29②: nested pairs → Δk (Δk must match the two sides' n_par difference to be comparable). pl⊂pl2's incremental
# parameters = β1/β2/ν_b (fit state, with pl2's A_V free and pl always A_V≡0 ⇒ 5−2=3); in the off/prescribe
# states with A_V pinned the difference is 2 — that state's actual Δk varies with the extinction state, so this pair **does not go through** this table's Δk check
# (compare_models returns early in the Davies branch), and the registered value is recorded per the default fit state.
NESTED_PAIRS = {('pl', 'pl_dust'): 1, ('pl', 'pl_bb'): 2, ('bb', 'pl_bb'): 2,
                ('pl', 'pl2'): 3}

# F-29③: nested but with the break ν_b unidentifiable under the null (the Davies problem), and the hard constraint β1 ≤ β2
# putting "no break" (Δβ=0) on the allowed domain's **boundary** ⇒ the test statistic's asymptotic distribution is not an ordinary χ²,
# and both the regular F test and the Δχ² threshold would **overstate** significance. This pair's verdict skips compare_models's
# F-test/BIC branches (compare_models only emits the davies_bootstrap_required bootstrapping marker);
# the sole verdict pathway = davies_bootstrap's parameterized bootstrap empirical null distribution, with p_method
# 'parametric_bootstrap'; the boundary χ² mixture (50:50) serves only as a self-check side witness (T-18).
DAVIES_PAIRS = {('pl', 'pl2')}

for _k, _s in MODEL_SPECS.items():      # Guard against slips: the alias set and the host key mapping are self-consistent
    assert _s['host_key'] in ('powerlaw_dust', 'powerlaw_2seg', 'blackbody',
                              'bb_powerlaw', '2blackbody')


def alias_table():
    'Alias → host MODELS key (the echo of the §3.8 table).'
    return {k: s['host_key'] for k, s in MODEL_SPECS.items()}


def _effective_spec(alias, cfg):
    "The pinned branch of F-87①③: for pl_dust/pl2 (any model with dust, per the Q-32 convention), when cfg['av_fixed'] is given (prescribe's R_V·E(B−V) or off's constant 0), A_V is folded into the fixed set — it does not enter the free-parameter table/grid axes and n_par drops by one. The host models.py's param_defs has no entry for pinning Av ⇒ the free-parameter table is built by this module itself (F-87e)."
    spec = MODEL_SPECS[alias]
    if alias in ('pl_dust', 'pl2') and cfg.get('av_fixed') is not None:
        return dict(spec, fixed={**spec['fixed'], 'Av': float(cfg['av_fixed'])})
    return spec


def _layout(alias, cfg):
    'θ layout: non-linear parameters first, the linear amplitude last (F-91⑥) → (names, lb, ub).'
    spec = MODEL_SPECS[alias]
    pnames = [p[0] for p in _params(alias, cfg)]
    names = [n for n in pnames if n != spec['linear']] + (
        [spec['linear']] if spec['linear'] else [])
    lo = {p[0]: p[1] for p in _params(alias, cfg)}
    hi = {p[0]: p[2] for p in _params(alias, cfg)}
    lb = np.array([lo[n] for n in names], dtype=float)
    ub = np.array([hi[n] for n in names], dtype=float)
    return names, lb, ub


# 2. GLS whitening (F-92)

def _ar1_chol(rho, n):
    'The Cholesky factor L (lower-triangular) of the AR(1) correlation matrix R_ij = ρ^|i−j|.'
    idx = np.arange(n)
    R = rho ** np.abs(idx[:, None] - idx[None, :])
    return scipy.linalg.cholesky(R, lower=True)


def _whiten(a, L):
    return scipy.linalg.solve_triangular(L, a, lower=True) if L is not None else a


def _cov_path(flux, rho):
    'F-92②③: cov_method selection + whitening factors. ρ is estimated once and reused throughout (F-92⑤).'
    n = flux.size
    if rho is None or n > C_CHOLESKY_MAX:
        return None, 'diag_infl'        # The downgrade path: ρ not estimable (CA-21) or the whitening cost over budget
    if rho <= C_RHO_MIN:
        return None, 'svd_pinv'         # Nearly independent noise ⇒ the unwhitened diagonal (T-60's diagonal branch)
    return _ar1_chol(rho, n), 'chol_gls'


# 3. Grid initial values (F-27's two-layer method + F-65's log grid/per-dimension refinement)

def _axis_values(name, kind, n, lo, hi, max_per_axis=None):
    n = max(3, min(int(n), C_GRID_MAX_PER_AXIS if max_per_axis is None
                   else min(int(max_per_axis), C_GRID_MAX_PER_AXIS)))
    return np.geomspace(lo, hi, n) if kind == 'log' else np.linspace(lo, hi, n)


def _grid_chi2(spec, th, nu, flux, sigma, d_w, L, cfg):
    'One evaluation per grid point. The linear model uses the closed-form amplitude (F-27①), otherwise the full-model χ².'
    th = {**spec['fixed'], **th}      # Pinned parameters (pl's Av≡0 / pl_dust's pinned branch) always present
    f = spec['fnu'](th, nu, cfg)
    m_w = _whiten(f / sigma, L)
    if spec['linear'] is None:
        return float(np.sum((m_w - d_w) ** 2)), None
    s = float(np.dot(d_w, m_w) / np.dot(m_w, m_w)) if np.dot(m_w, m_w) > 0 else 0.0
    return float(np.sum((s * m_w - d_w) ** 2)), s


def _grid_starts(alias, cfg, nu, flux, sigma, d_w, L, max_per_axis=None):
    'Non-linear grid × per-dimension refinement (F-65: full Cartesian products forbidden) → the candidate start list and initialization quality. Three-point parabolic interpolation in log space (log axes) / linear space (linear axes); when the optimum lands on a grid endpoint ⇒ grid_converged=False (poor initialization quality, CA-24), which is not evidence of convergence, and that parameter name enters grid_boundary_params (the echo of W-24 "annotate boundary values next to reported values"). The axis domain of break ν_b is narrowed per F-91② to within the data\'s frequency coverage (outside the host\'s original domain [1e8,1e20] the covered χ² is flat and scanning is meaningless).'
    spec = _effective_spec(alias, cfg)
    axes = []
    lo_d = {p[0]: p[1] for p in _params(alias, cfg)}
    hi_d = {p[0]: p[2] for p in _params(alias, cfg)}
    nu_lo_cov, nu_hi_cov = float(nu.min()), float(nu.max())
    for name, kind, npts in _grid(alias, cfg):
        lo, hi = lo_d[name], hi_d[name]
        if name == 'nu_b':                       # F-91②: breaks restricted to within coverage
            lo, hi = max(lo, nu_lo_cov), min(hi, nu_hi_cov)
        axes.append((name, kind, npts, lo, hi))
    cur = {}
    for name, kind, npts, lo, hi in axes:
        mid = math.sqrt(lo * hi) if kind == 'log' else 0.5 * (lo + hi)
        cur[name] = float(mid)
    n_eval, scans = 0, {}
    for _level in range(2):                      # Two rounds of per-dimension refinement
        for name, kind, npts, lo, hi in axes:
            if name == 'dbeta' and 'beta1' in cur:
                # The P2b review (β2's domain narrowed): the Δβ axis's upper bound narrows to min(box upper bound, β_hi − the current
                # β1) — grid initial values never land outside the host's β2 domain (for the reporting-convention truncation see _fnu_pl2's note
                # and fit_spectrum); scanning beyond is meaningless
                hi = min(hi, _BETA[1] - cur['beta1'])
            vals = _axis_values(name, kind, npts, lo, hi, max_per_axis)
            chi2s = np.empty(vals.size)
            for j, v in enumerate(vals):
                th = dict(cur)
                th[name] = float(v)
                if spec['linear']:
                    th[spec['linear']] = 1.0     # An A=1 shape, with the closed-form amplitude solved in _grid_chi2
                chi2s[j], _s = _grid_chi2(spec, th, nu, flux, sigma, d_w, L, cfg)
                n_eval += 1
            i = int(np.argmin(chi2s))
            cur[name] = float(vals[i])
            scans[name] = (kind, vals, chi2s)
            if n_eval > C_GRID_EVAL_MAX:
                break
        if n_eval > C_GRID_EVAL_MAX:
            break
    x0, interior = dict(cur), True
    boundary = []
    for name, (kind, vals, chi2s) in scans.items():
        i = int(np.argmin(chi2s))
        if i == 0 or i == vals.size - 1:
            interior = False                     # The profile optimum landing on a grid endpoint (CA-24)
            boundary.append(name)                # W-24: annotate "boundary value" next to the reported value
            continue
        x = np.log(vals) if kind == 'log' else vals
        a, b, c = np.polyfit(x[i - 1:i + 2], chi2s[i - 1:i + 2], 2)
        if a > 0:
            xv = -b / (2.0 * a)
            if x[i - 1] < xv < x[i + 1]:         # Interpolated points count as interior only when they fall inside the interval
                x0[name] = float(np.exp(xv) if kind == 'log' else xv)
    if spec['linear']:                           # The closed-form amplitude serves only as the initial-value source (F-91⑥)
        th = dict(x0)
        th[spec['linear']] = 1.0
        _c, s_lin = _grid_chi2(spec, th, nu, flux, sigma, d_w, L, cfg)
        plo, phi = lo_d[spec['linear']], hi_d[spec['linear']]
        s_lin = s_lin if (s_lin is not None and plo <= s_lin <= phi) \
            else math.sqrt(plo * phi)
        x0[spec['linear']] = float(s_lin)
        cur[spec['linear']] = float(s_lin)
    starts = [x0, dict(cur)]
    rng_d = {name: (lo, hi) for name, _k, _n, lo, hi in axes}   # The narrowed axis domain
    if len(axes) > 1:                            # The third start: each axis's midpoint (escaping bad basins)
        starts.append({name: (math.sqrt(rng_d[name][0] * rng_d[name][1])
                              if scans[name][0] == 'log'
                              else 0.5 * (rng_d[name][0] + rng_d[name][1]))
                       for name in scans})
    seen, uniq = set(), []
    for s in starts[:C_MAX_STARTS]:
        key = tuple(sorted((k, round(v, 12)) for k, v in s.items()))
        if key not in seen:
            seen |= {key}                           # The set-union notation (RO's static scan)
            uniq.append(s)
    return uniq, {'grid_converged': interior, 'n_eval': n_eval,
                  'grid_refine_levels': 2,
                  'grid_boundary_params': boundary}


# 4. Covariance and degeneracy gatekeeping (F-93)

def _cov_from_jac(J, dof):
    'F-93①②③: SVD on the whitened J̃ builds Σ₀, all-or-nothing truncation; returns (Σ₀|None, reason). Column equalization (a P2b implementation detail, mathematically lossless): pl2\'s ν_b is in Hz (5e14), the raw J column norms can span 15 orders of magnitude, and the raw SVD would misread a "unit mismatch" as "rank deficiency" (the T-67 semantics should trigger only on true rank deficiency). Set J\' = J·D (D = diag(1/‖colⱼ‖)), apply the rank criterion and Σ\' on it, then Σ₀ = D·Σ\'·D — identical to (J̃ᵀJ̃)⁻¹ (the inverse transform of D⁻¹(J̃ᵀJ̃)⁻¹D⁻¹); it only changes the numbers, not the definition. True rank deficiency (e.g. J\'s column 2 = 2 × column 1) still yields an all-zero singular value for that column after equalization ⇒ still all-or-nothing.'
    if dof <= 0:
        return None, 'dof_le_0'
    cn = np.linalg.norm(J, axis=0)
    scale = np.where(cn > 0, 1.0 / np.where(cn > 0, cn, 1.0), 1.0)
    Je = J * scale
    _u, s, vt = np.linalg.svd(Je, full_matrices=False)
    threshold = np.finfo(float).eps * max(J.shape) * float(s[0])
    if not bool(np.all(s > threshold)):          # Any singular value over the limit ⇒ the whole thing null (T-67)
        return None, 'rank_deficient'
    sigma0 = (vt.T * (1.0 / s ** 2)) @ vt
    return (scale[:, None] * sigma0) * scale[None, :], None


def _infl(chi2, dof):
    'F-93④: infl = sqrt(max(1, chi2/dof)) — only inflates, never shrinks (the T-68 sentinel).'
    return math.sqrt(max(1.0, chi2 / dof)) if dof > 0 else 1.0


def _hybrid_jac(fun, x):
    "Jacobian recompute rescuing collapsed difference steps (P2b review): first compute per column with the relative step C_DIFF_STEP·|x_k| (the same formula as the engine/scipy numdiff); if some column's result is all-zero or non-finite (the relative step is indistinguishable in floating point — inevitable when the parameter's true value sits near 0, e.g. A_V→0 for dust-free spectra, Δβ→0 on the Davies ridge) ⇒ that column falls back, per scipy numdiff's built-in rule for x0==0, to the absolute step C_DIFF_STEP·max(|x_k|, 1) and is recomputed. Healthy columns stay byte-identical."
    x = np.asarray(x, dtype=float)
    f0 = fun(x)
    J = np.empty((f0.size, x.size))
    for k in range(x.size):
        h = C_DIFF_STEP * (abs(float(x[k])) if x[k] != 0 else 1.0)
        xp = x.copy()
        xp[k] += h
        J[:, k] = (fun(xp) - f0) / h
        if not np.any(J[:, k] != 0.0) or not np.all(np.isfinite(J[:, k])):
            h = C_DIFF_STEP * max(abs(float(x[k])), 1.0)
            xp = x.copy()
            xp[k] += h
            J[:, k] = (fun(xp) - f0) / h
    return J


def _cond_sigma(J):
    "Conditional σ (only an internal scale for the magnitude of profile windows; **never echoed, never enters Σ**; the F-93 reporting-side discipline is unaffected): when Σ is null (true rank deficiency/boundary-hit zero column), the 2.5σ term of the profile's initial window has no value to take, and falling back to 0.05·span would give an absurd window for a linear amplitude like A (span of 10 orders of magnitude). Take the diagonal of the pinv of the equalized J' columns (conditional covariance; the Av boundary-hit zero-column direction gets a large σ, the other directions remain usable local curvature scales)."
    cn = np.linalg.norm(J, axis=0)
    scale = np.where(cn > 0, 1.0 / np.where(cn > 0, cn, 1.0), 1.0)
    Je = J * scale
    _u, s, _vt = np.linalg.svd(Je, full_matrices=False)
    s_max = float(s[0]) if s.size else 1.0
    s = np.where(s > np.finfo(float).eps * max(J.shape) * s_max, s, np.inf)
    cov_eq = (np.asarray(_vt).T * (1.0 / s ** 2)) @ np.asarray(_vt)
    diag = np.diag((scale[:, None] * cov_eq) * scale[None, :])
    return {i: float(math.sqrt(max(v, 0.0))) for i, v in enumerate(diag)}


def _posthoc_optimality(fun, x, lb=None, ub=None, active_mask=None):
    'F-91⑦\' "the **post-hoc** threshold of first-order optimality": at the returned solution, recompute ‖(Jᵀr)·v‖∞ (v=1/column norms, the same metric as x_scale=\'jac\'; boundary-hit components projected onto their feasible directions, matching trf\'s KKT convention). The optimality scipy reports at an xtol termination is the previous iteration\'s stale value (measured up to 10⁶ too large, while the returned solution sits <1e-9 from the true optimum), so it cannot be used as the threshold directly. The P2b gap-fill (required for pl2\'s Davies valley, zero impact on other models): a **plateau verdict** for over-limit components. When pl2 converges onto the Davies ridge of Δβ≈0 on pure-power-law data (F-29③), the optimum sits on a numerical plateau: the remaining cost improvement is ~1e-4 χ² (a 240-point spectrum\'s 1σ resolution unit is Δχ²=1, far below any statistical significance), but (a) numerical zero columns (ν_b\'s shape unchanged at Δβ=0 ⇒ ∂r/∂ν_b\'s column norm ~1e-20, which by F-93①\' same threshold should read rank-deficient) have inflated gradient noise/column norms; and (b) quasi-boundary-hit components (Δβ stopping 1e-7 from the bound) have g/column norm ~0.2. Neither is evidence of "non-convergence" — this function runs a **feasible-descent probe** on still-over-limit components (±{1e-3,1e-2,1e-1}·the domain width, truncated at the boundary): only a probe point lowering χ² by ≥ _KKT_PLATEAU_CHI2 counts as a true violation; otherwise the component passes as a numerical plateau. A genuinely unconverged fit (trapped in a local minimum) has a descent gain of O(1) χ² or more and is still pinned out.'
    f0 = fun(x)
    J = np.empty((f0.size, x.size))
    for k in range(x.size):
        h = C_DIFF_STEP * (abs(float(x[k])) if x[k] != 0 else 1.0)
        xp = np.asarray(x, dtype=float).copy()
        xp[k] += h
        J[:, k] = (fun(xp) - f0) / h
    g = J.T @ f0
    for k in range(x.size):                       # The feasible-direction projection of boundary-hit components
        at_lo = active_mask is not None and active_mask[k] == -1 or (
            lb is not None and lb[k] >= x[k])
        at_hi = active_mask is not None and active_mask[k] == 1 or (
            ub is not None and ub[k] <= x[k])
        if at_lo and g[k] > 0:
            g[k] = 0.0                            # At the lower bound, a legal descent needs g<0
        if at_hi and g[k] < 0:
            g[k] = 0.0                            # At the upper bound, a legal descent needs g>0
    colnorm = np.linalg.norm(J, axis=0)
    colnorm[colnorm == 0] = np.inf
    viol = np.abs(g / colnorm)
    if float(viol.max()) <= C_OPTIMALITY_MAX:
        return float(viol.max())
    # The plateau verdict: probes run only for components still over the limit with resolvable columns (P2b, see the docstring)
    cn_max = float(np.max(colnorm[np.isfinite(colnorm)])) if np.any(np.isfinite(colnorm)) else 0.0
    cn_null = np.finfo(float).eps * max(f0.size, x.size) * cn_max   # F-93①'s same-form threshold
    chi2_cur = float(np.sum(f0 ** 2))             # chi2 = ‖r‖² (no loss=, D-15)
    for k in range(x.size):
        if viol[k] <= C_OPTIMALITY_MAX:
            continue                              # Already compliant
        if not np.isfinite(colnorm[k]) or colnorm[k] <= cn_null:
            viol[k] = 0.0                         # A numerically zero column: the gradient/column norm is pure noise,
            continue                              # that direction is unresolvable ⇒ not counted as violation evidence
        span = (float(ub[k]) - float(lb[k])) if (lb is not None and ub is not None) \
            else 0.0
        descends = False
        if span > 0.0:
            for frac in (1e-3, 1e-2, 1e-1):
                for sgn in (1.0, -1.0):
                    xv = np.asarray(x, dtype=float).copy()
                    xv[k] = min(max(xv[k] + sgn * frac * span, lb[k]), ub[k])
                    if xv[k] == x[k]:
                        continue                  # No momentum left after a too-narrow domain truncates
                    red = chi2_cur - float(np.sum(fun(xv) ** 2))
                    if red >= _KKT_PLATEAU_CHI2:
                        descends = True
                        break
                if descends:
                    break
        if not descends:
            viol[k] = 0.0                         # A numerical plateau: this component is not evidence of non-convergence
    return float(viol.max())


# 5. The engine wrapper fit_spectrum (F-91's sole entry)

def fit_spectrum(alias, nu_hz, flux_fnu, flux_err, *, config=None, spec_hash=None,
                 mask_hash=None, err_method='profile', n_boot=C_BOOT_N,
                 n_profile_points=9, err_seed=None, grid_max_per_axis=None):
    "The sole entry of S2 non-linear model fitting (F-91). alias ∈ MODEL_SPECS; nu_hz/flux_fnu/flux_err are the observations in per-pixel Fν space (flux_err is mandatory; the proxy σ is supplied by the assembly layer per §3.5). config: nu0 / z / dl_cm / law / rv / t_sel_d / has_uv / av_fixed (F-87: pin A_V — prescribe gives R_V·E(B−V), off gives 0.0; absent = fit, A_V free). err_method: 'profile' (F-28 default) | 'covariance' | 'bootstrap' (F-95②). grid_max_per_axis: Q-15's request-side reduction (never above C_GRID_MAX_PER_AXIS). Returns a FitResult dict (the §4.2 subset)."
    if alias not in MODEL_SPECS:
        raise ContinuumError('E-14', f"Unknown model alias {alias!r}")
    cfg = dict(config or {})
    nu = np.asarray(nu_hz, dtype=float)
    flux = np.asarray(flux_fnu, dtype=float)
    sigma = np.asarray(flux_err, dtype=float)
    if nu.size != flux.size or nu.size != sigma.size:
        raise ContinuumError('E-14', 'nu/flux/sigma lengths are inconsistent')
    if not np.all(np.isfinite(flux)) or not np.all(sigma > 0):
        raise ContinuumError('E-14', 'flux contains non-finite values or sigma is non-positive')
    if nu.size < 8:
        raise ContinuumError('E-04', 'too_few_pixels')
    spec = _effective_spec(alias, cfg)
    warnings = []
    names, lb, ub = _layout(alias, cfg)
    if 'nu_b' in names:      # F-91②: the break ν_b's search bounds narrow to within the data's frequency coverage
        i = names.index('nu_b')
        lb[i] = max(lb[i], float(nu.min()))
        ub[i] = min(ub[i], float(nu.max()))

    # Whitening (F-92): ρ comes from the same pathway as errors.rho_lag1, estimated once and reused throughout
    rho, rho_warn = _errs.rho_lag1(flux)
    if rho_warn:
        warnings.append(rho_warn)
    L, cov_method = _cov_path(flux, rho)
    d_w = _whiten(flux / sigma, L)

    # Grid initial values (F-27②/F-65: producing only x0; the closed-form amplitude solution is recorded only as the initial-value source)
    starts, grid_info = _grid_starts(alias, cfg, nu, flux, sigma, d_w, L,
                                     max_per_axis=grid_max_per_axis)

    def fun(xv):
        th = dict(spec['fixed'])
        th.update(zip(names, xv))
        r = (spec['fnu'](th, nu, cfg) - flux) / sigma
        return _whiten(r, L)

    margin = 1e-9 * (ub - lb)
    best = None
    for s in starts:                              # Multi-start takes the minimum cost (the host's :209 same rule)
        x0v = np.clip([s.get(n, 0.5 * (l + u)) for n, l, u in zip(names, lb, ub)],
                      lb + margin, ub - margin)
        res = least_squares(fun, x0v, bounds=(lb, ub), method='trf', x_scale='jac',
                            diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX,
                            ftol=_FTOL, xtol=_FTOL)
        if best is None or res.cost < best.cost:
            best = res
    # P2b implementation discretion (required for pl2, harmless for the other models): degenerate valleys/boundary-hit components (such as pl2's flat
    # ν_b valley and Av→0's quasi-active bound) make trf early-stop on xtol/ftol while the returned solution's first-order optimality still exceeds the limit
    # (the post-hoc convention measured up to 0.4; restarting the same form reaches ~1e-7). **Continue running** the same
    # engine form in place from the returned solution (F-91①'s form unchanged; C_NFEV_MAX is the per-call cap, with nfev accumulated and echoed) for at most
    # 2 rounds, accepting only solutions whose cost does not rise — this is iterative continuation, not a second engine.
    _nfev_tot = int(best.nfev)
    for _polish in range(2):
        _probe = (_posthoc_optimality(fun, best.x, lb, ub, best.active_mask)
                  if best.status != 0 else float(best.optimality))
        if _probe <= C_OPTIMALITY_MAX or best.status == 0:
            break
        _res = least_squares(fun, np.clip(best.x, lb + margin, ub - margin),
                             bounds=(lb, ub), method='trf', x_scale='jac',
                             diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX,
                             ftol=_FTOL, xtol=_FTOL)
        _nfev_tot += int(_res.nfev)
        if _res.cost <= best.cost:
            best = _res
        else:
            break
    xhat = best.x.copy()
    chi2 = 2.0 * best.cost                        # F-93① (holds only without loss=, D-15)
    m, n_par = int(nu.size), int(xhat.size)
    dof = m - n_par

    optimality = (_posthoc_optimality(fun, best.x, lb, ub, best.active_mask)
                  if best.status != 0 else float(best.optimality))
    status_ok = best.status != 0 and optimality <= C_OPTIMALITY_MAX
    if not status_ok:                             # F-91⑦ + CA-44①
        warnings.append(_warn('CA-44', 'The fit did not converge (status=%d or optimality exceeded); the results must not enter model comparison' % best.status))
    comparable = status_ok

    # The covariance (F-93)
    sigma0, cov_reason = _cov_from_jac(best.jac, dof)
    if cov_reason == 'rank_deficient':
        # The P2b review fix (the **false** rank deficiency of collapsed difference steps): F-93's rank-deficiency semantics is "the model
        # is insensitive to that direction"; when a parameter's true value sits near 0, the relative difference step h=diff_step·|x
        # is indistinguishable in floating point, that column is exactly all-zero ⇒ SVD misreads rank deficiency (a coin toss depending on
        # x's landing spot, not a model property). Recompute J with the absolute-step fallback (scipy numdiff's built-in rule for x0==0)
        # and judge again; only still rank-deficient is it true rank deficiency. Healthy fits never enter this branch, and Σ's values stay
        # byte-identical.
        s2, r2 = _cov_from_jac(_hybrid_jac(fun, best.x), dof)
        if r2 is None:
            sigma0, cov_reason = s2, None
    infl = _infl(chi2, dof)
    extra = 1.0
    if cov_method == 'diag_infl':
        extra = _errs.corr_inflation(rho) ** 2    # F-92③: the downgrade path multiplies F-55's inflation factor
    if sigma0 is None:
        warnings.append(_warn('CA-44', 'The covariance is untrustworthy overall (%s); all per-parameter σ are set to null'
                              % cov_reason))
    sig_raw = {n: float(math.sqrt(sigma0[i, i])) for i, n in enumerate(names)} \
        if sigma0 is not None else {n: None for n in names}
    sig = {n: (None if sigma0 is None else
               float(math.sqrt(sigma0[i, i] * infl ** 2 * extra)))
           for i, n in enumerate(names)}
    bad = set()
    corr = {}
    for i, n in enumerate(names):                 # F-93③: boundary-hit / strongly correlated ⇒ that σ null
        if best.active_mask[i] != 0:
            bad |= {n}
        for j in range(i + 1, len(names)):
            if sigma0 is not None:
                r_ij = abs(sigma0[i, j] / (sig_raw[names[i]] * sig_raw[names[j]]))
                # T-15: parameter-pair correlations echoed pair by pair (pl_dust's A_V↔β degeneracy must be reported numerically),
                # with pairs above C_DEGEN_RHO also triggering the degeneracy warning above (reachable on the covariance path)
                corr[f'{names[i]}|{names[j]}'] = float(r_ij)
                if r_ij > C_DEGEN_RHO:
                    bad.update((names[i], names[j]))
    for n in bad:
        if sig.get(n) is not None:
            sig[n] = None
            warnings.append(_warn('CA-44', 'Parameter %s hits a boundary or is strongly correlated with a companion (|ρ|>%.2f); its σ is judged untrustworthy and the reported value is downgraded to an upper/lower-limit statement'
                                  % (n, C_DEGEN_RHO)))
    cov = None if sigma0 is None else (sigma0 * infl ** 2 * extra)

    # Error inference (F-28's profile / F-95's bootstrap; the budget pool C_BOOT_N_BUDGET, Q-15)
    seed = _resolve_seed(spec_hash, err_seed)
    err_low = {n: None for n in names}
    err_high = {n: None for n in names}
    err_source, n_boot_used = {n: 'none' for n in names}, 0
    budget = {'left': C_BOOT_N_BUDGET}
    boot_budget_applied = False
    if err_method == 'covariance':
        for n in names:
            if sig[n] is not None:
                err_low[n] = err_high[n] = sig[n]
                err_source[n] = ('covariance_approx' if cov_method == 'diag_infl'
                                 else 'covariance')
    else:
        prof_cost = n_par * max(3, int(n_profile_points))
        want_boot = err_method == 'bootstrap' or prof_cost > budget['left']
        if want_boot and prof_cost > budget['left']:
            boot_budget_applied = True            # CA-44③⑦: the profile over budget falls back to the bootstrap
            warnings.append(_warn('CA-44', 'The Δχ²=1 profile refit exceeded C_BOOT_N_BUDGET; falling back to bootstrap quantiles'))
        if want_boot:
            n_boot_used = min(int(n_boot), C_MAX_BOOT, max(budget['left'], 0))
            if n_boot_used < n_boot:
                boot_budget_applied = True
            if sigma0 is not None and n_boot_used >= 2:
                err_low, err_high = _bootstrap_intervals(
                    spec, names, lb, ub, xhat, cov, nu, flux, sigma, L, cfg,
                    n_boot_used, seed)
                budget['left'] -= n_boot_used
                for n in names:
                    err_source[n] = 'bootstrap'
            else:
                warnings.append(_warn('CA-44', 'Bootstrap unavailable (covariance null or budget exhausted)'))
        else:
            sig_fb = _cond_sigma(best.jac) if sigma0 is None else None
            err_low, err_high = _profile_intervals(
                spec, names, lb, ub, xhat, chi2, sig, nu, flux, sigma, L, cfg,
                max(3, int(n_profile_points)), sig_fb=sig_fb)
            budget['left'] -= prof_cost
            for n in names:
                if err_low[n] is not None or err_high[n] is not None:
                    err_source[n] = 'profile'
    for n in names:                               # F-94③: err_source='none' ⇒ null + reason
        if err_source[n] == 'none':
            warnings.append(_warn('CA-44', 'The uncertainty of parameter %s cannot be interpreted as 1σ (the profile has no Δχ²=1 crossing, or the covariance/bootstrap is unavailable)' % n))

    # Derived and echo assembly (§4.2's FitResult subset; the closure is closure_from_fit)
    th_out = dict(spec['fixed'])
    th_out.update(zip(names, xhat))
    if alias == 'pl2':
        # The reporting convention completed: β2 = β1 + Δβ (§3.8's table key set; dbeta echoes its own profile
        # interval side by side). β2's σ/interval go through delta_method — G = [1, 1] is an exact linear map, so the variance
        # propagation is closed-form; the internal two axes' profile intervals cannot combine linearly into an asymmetric interval ⇒ beta2 gets a symmetric
        # interval + err_source='delta_method' (the asymmetry requirement is satisfied by β1/dbeta each).
        i1, i2 = names.index('beta1'), names.index('dbeta')
        for d in (sig, sig_raw, err_low, err_high):
            d['beta2'] = None
        err_source['beta2'] = 'none'
        if sigma0 is not None:
            var = sigma0[i1, i1] + sigma0[i2, i2] + 2.0 * sigma0[i1, i2]
            if var > 0.0:
                s_raw = math.sqrt(var)
                sig_raw['beta2'] = s_raw
                sig['beta2'] = s_raw * infl * extra
                err_low['beta2'] = err_high['beta2'] = sig['beta2']
                err_source['beta2'] = 'delta_method'
        # The P2b review (β2's domain narrowed): the reporting-convention truncation — β2 = β1+Δβ leaving the host's
        # params_schema domain [−2, 3.5] (the Δβ box upper bound 5.5 can overrun when β1 > β_lo)
        # ⇒ truncate the report at the host domain's upper bound, rewriting dbeta in sync to keep the "β2 = β1+Δβ" identity
        # (T-18's regression test asserts the identity byte by byte). The truncated state = the reported value is the host domain's boundary value,
        # not the likelihood peak ⇒ raise CA-24 and count 'beta2' into grid_boundary_params
        # (W-24's annotation machine); the evaluation path never truncates (the reason is in _fnu_pl2's docstring).
        # Normal fits with β2 < β_hi are unaffected.
        b2_raw = th_out['beta1'] + th_out['dbeta']
        if b2_raw > _BETA[1]:
            th_out['beta2'] = _BETA[1]
            th_out['dbeta'] = th_out['beta2'] - th_out['beta1']
            warnings.append(_warn(
                'CA-24', 'For model pl2, β2=β1+Δβ=%.3g exceeds the upper domain bound %s that the host params_schema assigns to β2: the reported value is truncated to the host domain boundary (it is a boundary value, not the likelihood peak; the σ/interval are still given by the exact linear mapping of β1+Δβ)' % (b2_raw, _BETA[1]),
                reason='host_beta_domain'))
            grid_info['grid_boundary_params'].append('beta2')
        else:
            th_out['beta2'] = b2_raw
    t_sem = 'effective' if _bb_rname(cfg) == 'R' else (
        'colour' if 'T' in names or 'T1' in names else None)
    if t_sem == 'colour':
        warnings.append(_warn('CA-15', 'No redshift: R and L are uncomputable (only T and R/D_L), T_semantics=colour'))
    sanity = _sanity(alias, th_out, cfg)
    return {
        'model': alias, 'host_key': spec['host_key'], 'label': spec['label'],
        'params': th_out, 'err_low': err_low, 'err_high': err_high,
        'sigma_theta': sig, 'sigma_theta_raw': sig_raw, 'infl': infl,
        'chi2': chi2, 'dof': dof, 'n_par': n_par,
        'bic': chi2 + n_par * math.log(m),        # F-29④: k counts only free parameters
        'err_semantics': 'lower_bound', 'T_semantics': t_sem, 'L_bb': None,
        'L_bb_err': None,                          # The blackbody luminosity propagation is in the assembly slice (legacy)
        'nu0': _nu0(cfg), 'amplitude_solution': ('closed_form_linear'
                                                 if spec['linear'] else None),
        'grid_converged': grid_info['grid_converged'],
        'grid_boundary_params': grid_info['grid_boundary_params'],
        'grid_refine_levels': grid_info['grid_refine_levels'],
        'cond_2': None, 'poly_basis': None, 'poly_order': None,
        'engine': ENGINE,
        'engine_status': {'scipy_version': scipy.__version__, 'x_scale': 'jac',
                          'diff_step': C_DIFF_STEP, 'nfev': _nfev_tot,
                          'njev': int(best.njev), 'optimality': optimality,
                          'status': int(best.status),
                          'active_mask': [int(a) for a in best.active_mask],
                          'n_starts': len(starts)},
        'comparable': comparable, 'cov_method': cov_method, 'rho_used': rho,
        'corr': corr,
        'cond_G': None, 'err_seed': seed, 'n_boot': n_boot_used,
        'rng_algo': 'pcg64' if n_boot_used else None,
        'boot_budget_applied': boot_budget_applied,
        'err_source': err_source,
        'err_scope': {n: 'stat' for n in names},   # F-93⑥: S2's parameter σ includes only the random term
        'mask_hash': mask_hash, 'sanity_checks': sanity,
        'warnings': warnings, 'n_eval_grid': grid_info['n_eval'],
    }


# 6. Error inference: the profile (F-28) and the bootstrap (F-95②/Q-35)

def _resolve_seed(spec_hash, err_seed):
    'Q-35: err_seed int∈[0,2⁶³) or null; null ⇒ int(spec_hash,16) (stable across processes).'
    if err_seed is None:
        if not spec_hash:
            raise ContinuumError('E-14', 'When err_seed is omitted it must be derived from spec_hash')
        return int(spec_hash, 16)
    if not isinstance(err_seed, int) or isinstance(err_seed, bool) \
            or not 0 <= err_seed <= 2 ** 63 - 1:
        raise ContinuumError('E-14', 'err_seed type domain [0, 2^63-1]')
    return err_seed


def _refit_fixed(spec, i_fix, v_fix, names, lb, ub, nu, flux, sigma, L, cfg, xhat,
                 nfev_cap=None):
    "Fix parameter i_fix at v_fix and refit the rest (F-28 profile method), returning χ². nfev_cap: the nfev cap for profile refits (implementation discretion, a profile-tier shrink of C_NFEV_MAX). If a profile grid point lands in a flat valley (e.g. pl2's ν_b — the Davies direction), trf crawls along the valley burning large amounts of nfev, while **χ² within the valley has long plateaued** (crawling changes parameters, not the cost) ⇒ for a profile that only consumes χ², truncation does not change the Δχ²=1 crossing verdict (the cost deviation from in-valley truncation is far below 1); the main fit (F-91⑦) is not subject to this and always uses C_NFEV_MAX."

    def fun_red(x_red):
        th = dict(spec['fixed'])
        full = dict(zip(names, _insert(x_red, i_fix, v_fix)))
        th.update(full)
        r = (spec['fnu'](th, nu, cfg) - flux) / sigma
        return _whiten(r, L)

    keep = [k for k in range(len(names)) if k != i_fix]
    lb_r, ub_r = lb[keep], ub[keep]
    x0 = np.clip(np.array([xhat[k] for k in keep]), lb_r, ub_r)
    res = least_squares(fun_red, x0, bounds=(lb_r, ub_r), method='trf',
                        x_scale='jac', diff_step=C_DIFF_STEP,
                        max_nfev=C_NFEV_MAX if nfev_cap is None else int(nfev_cap),
                        ftol=_FTOL, xtol=_FTOL)
    return 2.0 * res.cost


def _insert(x_red, i, v):
    out = np.insert(np.asarray(x_red, dtype=float), i, v)
    return out


def _profile_intervals(spec, names, lb, ub, xhat, chi2_best, sig, nu, flux, sigma,
                       L, cfg, n_pts, sig_fb=None):
    "F-28: the profile χ² with one parameter fixed at several grid points and the rest refit, taking the Δχ²=1 crossings on both sides. The scan half-width adapts: starting from max(2.5σ_cov, 1e-3·span), rescaling step by step until each side has a near point with Δχ²<1 and a far point with Δχ²≥1 (so linear interpolation holds); a side that never reaches Δχ²≥1 within the parameter domain ⇒ null on that side (the interval degrades to limit wording, with the assembly layer responsible for the upper/lower-limit copy). The profile χ² is computed in whitened space (F-92②' same objective). Implementation discretion (P2b): refits carry an nfev-shrunk tier (_refit_fixed's nfev_cap — on a flat valley trf crawls changing parameters without changing cost, so truncation does not change the Δχ²-crossing verdict), with the adaptive attempt cap at 3; when σ_cov is null as a whole, the window scale falls back to the conditional σ (sig_fb, _cond_sigma's pinv diagonal, an internal scale only, never echoed), avoiding parameters like A whose huge value range would span 10 orders of magnitude in the initial window."
    err_low = {n: None for n in names}
    err_high = {n: None for n in names}
    sig_fb = sig_fb or {}
    for i, name in enumerate(names):
        span = ub[i] - lb[i]
        s_ref = sig.get(name)
        if s_ref is None:
            s_ref = sig_fb.get(i)
        d = max(2.5 * s_ref if s_ref else 0.05 * span, 1e-3 * span, 1e-12)
        lo_seg, hi_seg = [], []
        for _attempt in range(3):
            vals = np.linspace(max(xhat[i] - d, lb[i]), min(xhat[i] + d, ub[i]),
                               n_pts)
            prof = [(_refit_fixed(spec, i, float(v), names, lb, ub, nu, flux,
                                  sigma, L, cfg, xhat, nfev_cap=150), float(v))
                    for v in vals]
            prof = [(c - chi2_best, v) for c, v in prof]          # Δχ²
            lo_seg = sorted((p for p in prof if p[1] < xhat[i]), key=lambda p: -p[1])
            hi_seg = sorted((p for p in prof if p[1] > xhat[i]), key=lambda p: p[1])
            near_max = max([lo_seg[0][0] if lo_seg else 0.0,
                            hi_seg[0][0] if hi_seg else 0.0])
            far_min = min([lo_seg[-1][0] if lo_seg else 0.0,
                           hi_seg[-1][0] if hi_seg else 0.0])
            if near_max > 1.0 and d > 1e-10 * span:
                # A near point already past 1 ⇒ shrink the window. The scaling factor is adaptive (implementation discretion): Δχ² is approximately locally
                # quadratic ⇒ take 1/√(the near point's Δχ²) (clamped to [0.02, 0.2]); for small-σ linear
                # parameters like A, when σ_cov is unavailable (rank missing), the initial window spans 10² orders of magnitude, and a fixed ×0.2 would
                # burn all attempts, while one adaptive step lands it.
                d *= max(0.02, min(0.2, 1.0 / math.sqrt(max(near_max, 1.0))))
            elif far_min < 1.0 and d < 0.5 * span:
                d *= 4.0                                          # A far point not yet at 1 ⇒ widen the window
            else:
                break
        for side, seg in enumerate((lo_seg, hi_seg)):
            if not seg or seg[0][0] >= 1.0:
                continue                                          # The near point must have Δχ²<1
            cross = None
            for a, b in zip(seg, seg[1:]):                        # a near, b far
                if a[0] < 1.0 <= b[0]:
                    t = (1.0 - a[0]) / (b[0] - a[0])
                    cross = a[1] + t * (b[1] - a[1])
                    break
            if cross is None:
                continue                                          # No crossing on that side ⇒ null
            if side == 0:
                err_low[name] = float(xhat[i] - cross)
            else:
                err_high[name] = float(cross - xhat[i])
    return err_low, err_high


def _bootstrap_intervals(spec, names, lb, ub, xhat, cov, nu, flux, sigma, L, cfg,
                         n_boot, seed):
    'F-95②: parameterized bootstrap — resample residuals in whitened space, d̃* = m̃(θ̂) + ε*, re-solve with θ′ drawn on Σ_θ as the initial value, and take the 16/84 quantiles as err_lo/err_hi (asymmetric). Initial-value sampling follows the spec\'s original wording "draw on Σ_θ (re-solve with the drawn value as the initial value)"; what is re-solved is the data with resampled residuals (re-solving the same data would just return to θ̂ with zero spread, which cannot serve as an error convention). The generator is constructed in exactly one way (Q-35): Generator(PCG64(seed)); same input+seed ⇒ byte-identical (T-66).'
    rng = np.random.Generator(np.random.PCG64(int(seed)))
    lc = np.linalg.cholesky(cov) if cov is not None else None
    margin = 1e-9 * (ub - lb)

    def model_w(xv):
        th = dict(spec['fixed'])
        th.update(zip(names, xv))
        return _whiten(spec['fnu'](th, nu, cfg) / sigma, L)

    m_hat = model_w(xhat)
    samples = np.empty((int(n_boot), len(names)))
    for k in range(int(n_boot)):
        d_star = m_hat + rng.standard_normal(nu.size)            # Resample step by step (in whitened space)
        if lc is not None:
            th = xhat + lc @ rng.standard_normal(len(names))
        else:
            th = xhat.copy()
        th = np.clip(th, lb + margin, ub - margin)
        res = least_squares(lambda xv: model_w(xv) - d_star, th,
                            bounds=(lb, ub), method='trf', x_scale='jac',
                            diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX,
                            ftol=_FTOL, xtol=_FTOL)
        samples[k] = res.x
    lo_q = np.percentile(samples, 16, axis=0)
    hi_q = np.percentile(samples, 84, axis=0)
    return ({n: float(max(xhat[i] - lo_q[i], 0.0)) for i, n in enumerate(names)},
            {n: float(max(hi_q[i] - xhat[i], 0.0)) for i, n in enumerate(names)})


# 7. Model comparison (F-29)

def compare_models(fit_simple, fit_rich, alpha=None):
    "Nested-model F test (F-29②) / non-nested ΔBIC tiering (F-29④). Prerequisite gates: same mask_hash (F-29①), both sides comparable (F-91⑦; CA-44① ones refuse comparison), and Δk consistent with NESTED_PAIRS. Returns a verdict dict (no exceptions raised; refusals carry a reason). Exception pl→pl2 (DAVIES_PAIRS, F-29③): the break ν_b is unidentifiable under the null (the Davies problem), so this function **issues no verdict** and only emits a davies_bootstrap_required bootstrapping marker — the verdict must go through davies_bootstrap's parameterized bootstrap empirical null distribution."
    alpha = C_FTEST_ALPHA if alpha is None else float(alpha)
    out = {'pair': [fit_simple['model'], fit_rich['model']], 'alpha': alpha,
           'comparable': True, 'test': None, 'p': None, 'F': None,
           'dbic': None, 'verdict': None, 'reason': None, 'p_method': None}
    if not (fit_simple.get('comparable') and fit_rich.get('comparable')):
        out.update(comparable=False, verdict='rejected',
                   reason='CA-44①: some fits did not converge or exceeded optimality; they must not enter model comparison')
        return out
    if fit_simple.get('mask_hash') != fit_rich.get('mask_hash'):
        out.update(comparable=False, verdict='rejected',
                   reason='F-29①: mask_hash mismatch; reject the comparison outright')
        return out
    dpair = (fit_simple['model'], fit_rich['model'])
    if dpair not in DAVIES_PAIRS:
        dpair = (fit_rich['model'], fit_simple['model'])
    if dpair in DAVIES_PAIRS:
        out.update(p_method='parametric_bootstrap', verdict='davies_bootstrap_required',
                   reason='F-29③: the break ν_b is not identifiable under the null hypothesis (the Davies problem); conventional F tests and Δχ²/ΔBIC thresholds overestimate the significance; the verdict must go through the parametric-bootstrap empirical null distribution of davies_bootstrap (T-18)')
        return out
    dk = NESTED_PAIRS.get((fit_simple['model'], fit_rich['model']))
    if dk is None and NESTED_PAIRS.get((fit_rich['model'], fit_simple['model'])):
        # The caller passed the simple/complex order backwards: rerun per the registered direction (the nested table is directional)
        return compare_models(fit_rich, fit_simple, alpha=alpha)
    if dk is not None:
        if fit_rich['n_par'] - fit_simple['n_par'] != dk:
            out.update(comparable=False, verdict='rejected',
                       reason='Δk is inconsistent with the nesting registry')
            return out
        if fit_rich['dof'] <= 0:
            out.update(comparable=False, verdict='rejected', reason='dof ≤ 0')
            return out
        f_stat = ((fit_simple['chi2'] - fit_rich['chi2']) / dk) \
            / (fit_rich['chi2'] / fit_rich['dof'])
        p = float(_f_dist.sf(f_stat, dk, fit_rich['dof']))
        out.update(test='f_test', F=float(f_stat), p=p,
                   verdict='rich' if p < alpha else 'simple')
        return out
    dbic = fit_simple['bic'] - fit_rich['bic']    # >0 ⇒ the more complex model wins
    out.update(test='bic', dbic=float(dbic),
               verdict=('rich' if dbic > C_BIC_MIN else
                        'simple' if dbic < -C_BIC_MIN else 'inconclusive'))
    return out


def davies_bootstrap(fit_simple, fit_rich, nu_hz, flux_fnu, flux_err,
                     cfg_simple, cfg_rich=None, *, alpha=None, n_boot=C_BOOT_N,
                     seed=None, spec_hash=None, tick=None):
    'F-29③: pl→pl2\'s break test\'s **parameterized bootstrap** empirical null distribution (the sole verdict pathway). The original chain (F-29③): the break ν_b is unidentifiable under the null (the Davies problem), and the host powerlaw_2seg\'s hard constraint β1 ≤ β2 puts "no break" (Δβ=0) on the allowed domain\'s **boundary** ⇒ the test statistic\'s asymptotic distribution is not an ordinary χ², and both the regular F test and the Δχ² threshold would **overstate** significance. There is only one proper approach: the parameterized bootstrap empirical null distribution resampled under the pl assumption; the boundary χ² mixture (50:50) can only serve as a self-check side witness, never as the verdict basis (T-18), echoing p_method=\'parametric_bootstrap\'. Implementation: the statistic T = Δχ² = χ²_pl − χ²_pl2 (a monotone transform leaves the bootstrap p unchanged, so no F-type scaling by Δk/degrees of freedom). The null distribution: with pl\'s fitted curve m(θ̂_pl) as the mean, resample whitened residuals ε* ~ N(0,1) through F-92\'s same whitening path ⇒ flux* = m + σ·(L·ε*), refitting pl and pl2 each time to build T*\'s empirical null. The refits use F-91\'s same engine form (least_squares·trf·x_scale=\'jac\'·the same diff_step/max_nfev, box bounds with ν_b narrowed to within coverage) but **single-start** (each taking the observed fit\'s θ̂ as the initial value — the parameterized bootstrap\'s standard practice: under the null the resampled data stay nearest θ̂_pl; pl2 starts from the observed break solution and falls back to the Δβ=0 boundary itself) and never touch the grid/profile/covariance paths (a replicate consumes only χ²). p = (1 + #{T* ≥ T_obs}) / (1 + n_eff) (Davison\'s add-1 form, avoiding p=0\'s false precision), compared against C_FTEST_ALPHA for the verdict; the same screen echoes p_chi2mix = 0.5·1[T_obs≤0] + 0.5·P(χ²₁ ≥ T_obs) (the boundary-mixture side witness) with the written note that it must never serve as the verdict basis. The generator is constructed in exactly one way (Q-35): Generator(PCG64(seed)); the seed goes through _resolve_seed (null ⇒ int(spec_hash,16)). tick: ST-5\'s heavy-tier timeout\'s per-iteration checkpoint (the API passes in _deadline_check). ST-10\'s convention registration (the P2b review): this test\'s n_boot **does not count** into the C_BOOT_N_BUDGET pool. The original conventions diverge: ST-10\'s row says "the sum of all bootstrap counts in one request ≤ C_BOOT_N_BUDGET", while Q-15/F-28/F-95③ bind the same pool to **error inference** (F-95②\' sampling + F-28\'s profile refits), and F-29③ makes the parameterized bootstrap pl→pl2\'s **sole verdict pathway** — if the verdict pathway\'s required counts also squeezed into the error budget pool, the profile refits would crowd n_boot out of usability (the verdict pathway eaten by error inference, voiding F-29③). Discretion: the error-inference budget stays **hard-capped as before** inside fit_spectrum (C_BOOT_N_BUDGET\'s semantics unchanged); this test\'s n_boot is bounded only by C_MAX_BOOT (Q-15\'s request side) and ST-5\'s heavy-tier 5 s hard timeout (tick\'s per-iteration checkpoints; timeouts are always E-11), never mixed with error inference.'
    if (fit_simple['model'], fit_rich['model']) not in DAVIES_PAIRS:
        raise ContinuumError('E-14', f"davies_bootstrap applies only to DAVIES_PAIRS {sorted(DAVIES_PAIRS)} (F-29③), got ({fit_simple['model']}, {fit_rich['model']})")
    alpha = C_FTEST_ALPHA if alpha is None else float(alpha)
    nu = np.asarray(nu_hz, dtype=float)
    flux = np.asarray(flux_fnu, dtype=float)
    sigma = np.asarray(flux_err, dtype=float)
    if nu.size != flux.size or nu.size != sigma.size:
        raise ContinuumError('E-14', 'nu/flux/sigma lengths are inconsistent')
    seed = _resolve_seed(spec_hash, seed)
    cfg_r = dict(cfg_rich or cfg_simple)
    spec_s = _effective_spec('pl', cfg_simple)
    spec_r = _effective_spec('pl2', cfg_r)
    # The mean curve under the pl assumption (in observed flux space; the whitening path follows the same rules as the original fit, F-92⑤)
    m_hat = np.asarray(spec_s['fnu'](fit_simple['params'], nu, cfg_simple),
                       dtype=float)
    L, _cm = _cov_path(flux, fit_simple.get('rho_used'))
    t_obs = max(float(fit_simple['chi2']) - float(fit_rich['chi2']), 0.0)

    def _xhat_of(fit, names):
        return np.array([float(fit['params'][n]) for n in names])

    def _quick_chi2(spec, names, lb, ub, x0, cfg):
        'Single-start refit (same engine form as the main fit of F-91; returns χ² only).'
        margin = 1e-9 * (ub - lb)

        def fun(xv):
            th = dict(spec['fixed'])
            th.update(zip(names, xv))
            return _whiten((spec['fnu'](th, nu, cfg) - flux_star) / sigma, L)

        res = least_squares(fun, np.clip(x0, lb + margin, ub - margin),
                            bounds=(lb, ub), method='trf', x_scale='jac',
                            diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX,
                            ftol=_FTOL, xtol=_FTOL)
        return 2.0 * res.cost

    names_s, lb_s, ub_s = _layout('pl', cfg_simple)
    names_r, lb_r, ub_r = _layout('pl2', cfg_r)
    i_nu = names_r.index('nu_b')                 # F-91②: ν_b's bounds narrow with this run's coverage
    lb_r[i_nu] = max(lb_r[i_nu], float(nu.min()))
    ub_r[i_nu] = min(ub_r[i_nu], float(nu.max()))
    x0_s, x0_r = _xhat_of(fit_simple, names_s), _xhat_of(fit_rich, names_r)

    rng = np.random.Generator(np.random.PCG64(int(seed)))
    stats = []
    flux_star = np.empty(nu.size)
    for _k in range(max(1, int(n_boot))):
        if tick is not None:
            tick()
        eps = rng.standard_normal(nu.size)
        flux_star[:] = m_hat + sigma * (L @ eps if L is not None else eps)
        try:
            c_s = _quick_chi2(spec_s, names_s, lb_s, ub_s, x0_s, cfg_simple)
            c_r = _quick_chi2(spec_r, names_r, lb_r, ub_r, x0_r, cfg_r)
        except ContinuumError:
            continue                              # That replicate is unfittable ⇒ discard, not counted
        stats.append(max(c_s - c_r, 0.0))
    n_eff = len(stats)
    if n_eff < 2:
        raise ContinuumError('E-14', 'The Davies bootstrap has too few valid replicates (all fits were rejected)')
    p_boot = (1.0 + sum(1 for t in stats if t >= t_obs)) / (1.0 + n_eff)
    p_mix = (0.5 if t_obs <= 0.0 else 0.0) + 0.5 * float(_chi2_dist.sf(t_obs, 1.0))
    return {
        'pair': [fit_simple['model'], fit_rich['model']],
        'test': 'parametric_bootstrap', 'p_method': 'parametric_bootstrap',
        'stat_name': 'delta_chi2', 'stat_obs': t_obs,
        'p': float(p_boot), 'alpha': alpha,
        'verdict': 'rich' if p_boot < alpha else 'simple',
        'n_boot': n_eff, 'n_boot_requested': int(n_boot),
        'dk': int(fit_rich['n_par'] - fit_simple['n_par']),
        'p_chi2mix': float(p_mix),
        'note': 'The boundary χ² mixture distribution (50:50) serves only as self-check corroboration (p_chi2mix) and must not be used as the basis for the verdict (F-29③/T-18); the verdict p is given by the parametric-bootstrap empirical null distribution',
        'err_seed': seed, 'rng_algo': 'pcg64',
    }


# 8. The closure's three candidates (F-30)

_CAND_LABELS = (
    'p=2β (ν>ν_c, standard theory of Granot & Sari 2002)',
    'p=2β+1（ν_m<ν<ν_c，Granot & Sari 2002）',
    'p=2β+2 (kept by the host as an alternative: the host marks it as slow-cooling ν>ν_c, inconsistent with the textbook p=4β−2; not classified under L-31)',
)


def closure_from_fit(fit):
    "F-30: report three candidate exponents and state each one's applicable frequency band; interval endpoints pass through the linear map G=2·err (delta_method, the §3.9.3.1 closure row). The three candidates are alternative mappings; synthesizing a single σ is forbidden."
    beta = fit.get('params', {}).get('beta')
    if beta is None:
        raise ContinuumError('E-14', 'Closure diagnostics require a power-law β (models pl/pl_dust)')
    el = fit.get('err_low', {}).get('beta')
    eh = fit.get('err_high', {}).get('beta')
    es = fit.get('err_source', {}).get('beta')
    mapping = (2.0, 2.0, 2.0)                     # p=2β ⇒ err ×2 per candidate
    return {
        # The interval envelope = the union endpoints of the three candidates' intervals [2β+m−2el, 2β+m+2eh] (F-30: the output is an
        # interval, not a single closure factor; the three candidates' own intervals are additionally given in pairs via p_err_lo/hi)
        'factor_lo': None if el is None else 2.0 * beta - 2.0 * el,
        'factor_hi': None if eh is None else 2.0 * beta + 2.0 + 2.0 * eh,
        'cand': list(_CAND_LABELS),
        'p_indices': [2.0 * beta, 2.0 * beta + 1.0, 2.0 * beta + 2.0],
        'p_err_lo': [None if el is None else g * el for g in mapping],
        'p_err_hi': [None if eh is None else g * eh for g in mapping],
        'err_source': 'delta_method' if es in ('profile', 'covariance',
                                               'covariance_approx', 'bootstrap')
                      else 'none',
        'err_scope': 'stat',
        'note': 'The three candidates are alternatives, not three algorithms for the same physical quantity; the output is an interval, not a single closure factor',
    }


# 9. The poly empirical baseline (F-62 + F-112's leverage-endpoint gate, P2 slice 2c)

def _poly_axis(lam_aa):
    'The argument of F-62①: ln λ normalized to [-1,1] (both the Chebyshev basis and cond_2 are defined on it).'
    ln = np.log(np.asarray(lam_aa, dtype=float))
    span = float(ln.max() - ln.min())
    if span <= 0:
        raise ContinuumError('E-14', 'degenerate_axis: ln λ coverage is zero')
    return 2.0 * (ln - ln.min()) / span - 1.0


def _poly_design(lam_aa, order, sigma, L):
    'Chebyshev basis with argument ln λ normalized to [-1,1] (F-62①); returns the whitened design matrix.'
    u = _poly_axis(lam_aa)
    M = np.polynomial.chebyshev.chebvander(u, int(order))
    return _whiten(M / np.asarray(sigma, dtype=float)[:, None], L)


def poly_leverage(lam_aa, order, sigma, L):
    "F-112② leverage values: h_ii = diag(X(XᵀX)⁻¹Xᵀ) (in SVD form h_i = Σ_k U[i,k]², derivable in place), X = the **whitened** design matrix (σ weighting + AR(1) whitening, i.e. the matrix lstsq actually uses; after F-62③'s condition-number reduction, computed on the reduced X). h_ii is invariant under column scaling ⇒ independent of ln λ centering/scaling; when X has full rank, Σh_ii = p (p = X's column count, n = the number of rows taking part in placement). Returns (h, X)."
    X = _poly_design(lam_aa, order, sigma, L)
    u_, _s_, _vt_ = np.linalg.svd(X, full_matrices=False)
    return np.sum(u_ ** 2, axis=1), X


def _edge_spread(lam_aa, flux, coef, order, exclude):
    'F-112① baseline_edge_spread: the difference between the median residuals of the baseline within C_EDGE_WIN_FRAC (an ln λ window) at each end of the coverage ÷ the in-coverage median|F|. Residual = F − baseline (flux dimensions); the low-reliability end (rows flagged by the leverage gate) does not enter the statistics (F-112②). Returns (spread, blue_seg, red_seg); a window with no valid rows or an invalid median|F| ⇒ (None, None, None) (the criterion being undecidable ≠ 0).'
    lam = np.asarray(lam_aa, dtype=float)
    f = np.asarray(flux, dtype=float)
    u = _poly_axis(lam)
    M = np.polynomial.chebyshev.chebvander(u, int(order))
    resid = f - M @ np.asarray(coef, dtype=float)
    blue = u <= -1.0 + 2.0 * C_EDGE_WIN_FRAC
    red = u >= 1.0 - 2.0 * C_EDGE_WIN_FRAC
    ok = np.isfinite(resid) & ~exclude
    fin_f = np.isfinite(f) & ~exclude
    if not bool(fin_f.any()):
        return None, None, None
    med_f = float(np.median(np.abs(f[fin_f])))
    if not (med_f > 0) or not bool((blue & ok).any()) or not bool((red & ok).any()):
        return None, None, None
    mb = float(np.median(resid[blue & ok]))
    mr = float(np.median(resid[red & ok]))
    blue_seg = [float(lam[blue].min()), float(lam[blue].max())]
    red_seg = [float(lam[red].min()), float(lam[red].max())]
    # T-80①: the difference between the two end windows' baseline median residuals (absolute value ⇒ blue upturn/red downturn checked as mirrors)
    return abs(mr - mb) / med_f, blue_seg, red_seg


def _poly_solve(M_w, d_w, order, warnings):
    "F-62③: the cond_2 order-reduction loop; if still above C_COND_MAX at order 1 ⇒ refuse (CA-20). Only np.linalg.lstsq (SVD) is used; normal equations AᵀA are forbidden (F-62②). Returns (coef, cond, order, M_w, cond_initial) — cond_initial is the condition number at the requested order **before** reduction (the verdict quantity of CA-48②'s second branch, F-111⑤; the final cond after reduction is always ≤ C_COND_MAX, so if only the final cond were judged, branch ② would be unreachable)."
    def _cond(M):
        # With m < n the operator has a null space ⇒ an infinite condition number (invisible to np.linalg.cond; must be patched in place)
        return math.inf if M.shape[0] < M.shape[1] else float(np.linalg.cond(M))
    cond0 = _cond(M_w)
    cond = cond0
    while cond > C_COND_MAX and order > 1:
        order -= 1
        M_w = M_w[:, :-1]
        warnings.append(_warn('CA-20', 'poly design matrix cond_2=%.3g > C_COND_MAX; order downgraded to %d' % (cond, order)))
        cond = _cond(M_w)
    if cond > C_COND_MAX:
        raise ContinuumError('CA-20', 'After poly is downgraded to order 1, cond_2=%.3g still exceeds C_COND_MAX; the model is rejected' % cond)
    coef, _res, _rank, _sv = np.linalg.lstsq(M_w, d_w, rcond=None)
    return coef, cond, order, M_w, cond0


def fit_poly(lam_aa, flux, flux_err, order=C_POLY_ORDER_MAX, *, mask_hash=None,
             nonpos_frac=None):
    'The Chebyshev empirical baseline fit (F-62; used by S3, the same function reused on the S2 side) + F-112\'s leverage-endpoint gate (P2 slice 2c). order ≤ C_POLY_ORDER_MAX (Q-15); a linear model has no trf engine ⇒ engine=None and no engine_status (F-91 governs non-linear fits only). nonpos_frac: the fitting region\'s non-positive-flux fraction (passed by API-3, V-6\'s convention) — CA-48②\' second branch needs it over threshold simultaneously with cond_2_initial (F-111⑤, neither factor dispensable). F-112\'s assembly (the baseline_gate key, diagnostics only; S1 has no F-62 baseline ⇒ not applicable): - the leverage gate: h_ii > C_LEVERAGE_K·p/n flags the "low-reliability end", echoing n_high_leverage; **marked only, never removed** (X\'s row set unchanged ⇒ Σh_ii = p always holds, T-80②). - baseline_edge_spread > C_EDGE_SPREAD_MAX ⇒ CA-48①; first refit once at one order lower (echoing edge_spread_after_downgrade); still over ⇒ generate **suggested** mask segments from the two end windows (suggested_edge_ranges, taking U-52\'s confirmation path; no pixel is masked before confirmation). - CA-48\'s copy forbidden words (IGM/Lyman-forest/dust gradients/red-side evidence, T-80③) must never appear — endpoint wobble must never be read as physical evidence (F-112③).'
    if not 1 <= int(order) <= C_POLY_ORDER_MAX:
        raise ContinuumError('E-14', 'poly_order is outside [1, C_POLY_ORDER_MAX]')
    lam = np.asarray(lam_aa, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(flux_err, dtype=float)
    if lam.size != flux.size or lam.size != sigma.size:
        raise ContinuumError('E-14', 'lam/flux/sigma lengths are inconsistent')
    warnings = []
    rho, rho_warn = _errs.rho_lag1(flux)
    if rho_warn:
        warnings.append(rho_warn)
    L, cov_method = _cov_path(flux, rho)
    M_w = _poly_design(lam, order, sigma, L)
    d_w = _whiten(flux / sigma, L)
    coef, cond, order, M_w, cond0 = _poly_solve(M_w, d_w, int(order), warnings)
    resid = M_w @ coef - d_w
    chi2 = float(np.sum(resid ** 2))
    m, n_par = int(lam.size), int(order) + 1
    dof = m - n_par
    sigma0, cov_reason = _cov_from_jac(M_w, dof)
    infl = _infl(chi2, dof)
    if cov_reason is not None:
        warnings.append(_warn('CA-44', 'The poly covariance is untrustworthy overall (%s)' % cov_reason))
    extra = _errs.corr_inflation(rho) ** 2 if cov_method == 'diag_infl' else 1.0
    names = ['c%d' % k for k in range(n_par)]
    sig = {n: (None if sigma0 is None else
               float(math.sqrt(sigma0[i, i] * infl ** 2 * extra)))
           for i, n in enumerate(names)}
    sig_raw = {n: (None if sigma0 is None else float(math.sqrt(sigma0[i, i])))
               for i, n in enumerate(names)}
    err_source = {n: ('covariance_approx' if cov_method == 'diag_infl'
                      else 'covariance') if sig[n] is not None else 'none'
                  for n in names}

    # F-112②: the leverage-value gate (marks only, never removes; X = the whitened design matrix after order reduction)
    h_ii, X = poly_leverage(lam, order, sigma, L)
    p, n_rows = int(X.shape[1]), int(X.shape[0])
    lev = h_ii > C_LEVERAGE_K * p / n_rows
    n_high_leverage = int(np.count_nonzero(lev))
    # F-112①④: the endpoint-wobble diagnostics + one lower-order refit + suggested mask segments
    spread, blue_seg, red_seg = _edge_spread(lam, flux, coef, order, lev)
    edge_after, suggested = None, []
    if spread is not None and spread > C_EDGE_SPREAD_MAX:
        dg = int(order) - 1
        if dg >= 1:                              # One lower-order refit (F-112④)
            try:
                M_dg = _poly_design(lam, dg, sigma, L)
                coef_dg, _c, order_dg, _M, _c0 = _poly_solve(
                    M_dg, d_w, dg, [])
                edge_after, _b2, _r2 = _edge_spread(lam, flux, coef_dg, order_dg,
                                                    lev)
            except ContinuumError:
                edge_after = None                # The diagnostic refit refused (ill-conditioned cond) ⇒ not echoed
        if edge_after is None or edge_after > C_EDGE_SPREAD_MAX:
            if blue_seg and red_seg:             # Suggested mask segments (suggestions only, confirmed by U-52)
                suggested = [blue_seg, red_seg]
    # CA-48's closure trigger set (two branches; both true ⇒ one tier with the copy naming both, T-80④)
    branches = []
    if spread is not None and spread > C_EDGE_SPREAD_MAX:
        branches.append('① baseline_edge_spread=%.3g > C_EDGE_SPREAD_MAX=%s (the end baselines are untrustworthy: values in the middle covered segments remain usable, and any reading on the end segments is downgraded to reference only; %s)'
                        % (spread, C_EDGE_SPREAD_MAX,
                           ('After refitting one order lower, edge_spread_after_downgrade=%.3g'
                            % edge_after) if edge_after is not None
                           else 'Already at order 1; there is no room to downgrade further'))
    if nonpos_frac is not None and cond0 > C_COND_MAX \
            and float(nonpos_frac) > C_NONPOS_FRAC_MAX:
        branches.append('② nonpos_frac=%.3g > C_NONPOS_FRAC_MAX=%s and cond_2=%.3g > C_COND_MAX hold simultaneously (over-subtracted baseline + ill-conditioned design matrix, F-111⑤)'
                        % (nonpos_frac, C_NONPOS_FRAC_MAX, cond0))
    if branches:
        tail = ('The suggested mask segments are echoed via suggested_edge_ranges and will not be masked out without confirmation (F-112④/U-52); n_high_leverage=%d is echoed'
                % n_high_leverage if suggested else
                'n_high_leverage=%d is echoed; no suggested mask segments were generated this time' % n_high_leverage)
        warnings.append(_warn('CA-48', 'The end baselines are untrustworthy (CA-48): '
                              + '; '.join(branches) + '. ' + tail))
    return {
        'model': 'poly', 'params': {n: float(c) for n, c in zip(names, coef)},
        'err_low': dict(sig), 'err_high': dict(sig),   # The linear model's symmetric interval
        'sigma_theta': sig, 'sigma_theta_raw': sig_raw, 'infl': infl,
        'chi2': chi2, 'dof': dof, 'n_par': n_par,
        'bic': chi2 + n_par * math.log(m),
        'cond_2': cond, 'poly_basis': 'cheb_lnlambda', 'poly_order': int(order),
        'engine': None, 'engine_status': None,
        'cov_method': cov_method, 'rho_used': rho, 'cond_G': None,
        'err_source': err_source, 'err_scope': {n: 'stat' for n in names},
        'mask_hash': mask_hash, 'warnings': warnings,
        'err_semantics': 'lower_bound',
        # F-112's diagnostics package (consumed by continuum_api into preprocess{}'s S2 four keys and CA-48;
        # h_ii itself is not echoed, recomputed in place by poly_leverage per T-80②)
        'baseline_gate': {
            'n_high_leverage': n_high_leverage,
            'baseline_edge_spread': spread,
            'edge_spread_after_downgrade': edge_after,
            'suggested_edge_ranges': suggested,
            'cond_2_initial': (None if math.isinf(cond0) else cond0),
            'leverage_threshold': C_LEVERAGE_K * p / n_rows,
            'n_fit_rows': n_rows, 'p': p,
        },
    }
