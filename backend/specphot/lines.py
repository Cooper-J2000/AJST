"specphot S3's line measurement — the pure-function layer (spec 02 §3.9 + §3.9.3, P3 slice 1). Delivered: selection and the dual mask (F-34…F-36/F-72) + the baseline (F-36, additive/multiplicative dual paths, poly per F-62) + profile fitting (gauss1/gauss2/lorentz/voigt, ln λ space F-70; voigt belongs to P3b and sits behind the gate — the whole catalog lacks R (r_source='none', M-4 unfinished) ⇒ the E-14 refusal stands, F-39) + the EW closed form's three-term decomposition (F-41/F-96) + line_flux/depth (F-67) + the curve of growth (F-71/CA-27) + the snr_res gate (F-68) + the bootstrap cross-check (F-95②/F-96⑦/CA-44⑥) + the sky emission lines' joint linear subtraction (F-86, U-31='subtract', P3c's true unlock; a CA-37 fallback to mask). API-4 (POST /line) is assembled by lines_api.py (live since P3 slice 2; meta.py's 501 placeholder deleted), and this module stays pure-function with no API routes. Discipline anchors: - Engine unification (F-91): always least_squares(method='trf', x_scale='jac', diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX); 'lm'/curve_fit/loss= forbidden; engine_status's nine keys echoed; covariance via continuum._cov_from_jac all-or-nothing (F-93, chi2=2·cost, infl only inflating). - The joint baseline (F-96⑥): the polynomial baseline coefficients and the line parameters enter the same θ; treating the baseline as an error-free known quantity is forbidden — EW/depth errors without the baseline term ⇒ E-15 (class d, F-94③). - The EW term decomposition (F-96②③): ew_err_terms{photon, continuum, continuum_coherent}'s three keys must all be present; ew_err_form='two_term'; the window factor (Δλ−W) is derived in place from the EW definition (δW = −(Δλ−W)·δC/C); coherent/continuum > 3× ⇒ CA-44⑤ (baseline.order, Δλ, W into the note, TXT-23); changing the formula or shrinking the window to make it disappear without declaring is forbidden. - Signs and empties (F-67): internally always compute the signed W_signed, exposing ew_obs_aa=|W_signed| outward while echoing both line_kind and ew_signed_aa; an absorption line's line_flux is always null (writing 0/negative counts as an implementation error) and an emission line's depth always null; never filling one into the other. - The width convention (F-39/F-70/TXT-8): the whole catalog lacks R ⇒ widths are reported only as the observed width fwhm_obs_aa (TXT-8's permanent footnote); the FWHM solved in u=lnλ space is multiplied by λ back to Å; EW/line-flux integrals are always in λ space (the Jacobian dλ=λ·du explicit on the dλ array; treating the u-space area as the EW is forbidden). - The velocity-family slots (F-38②/M-6): the line table's frames unverified ⇒ vel_shift_kms/vel_fwhm_kms/fwhm_intr_aa/z_fit always null + the slot reason (the interface slot of E-14 line_frame_unverified); this module implements no velocity/redshift inversion (P3c). - The budget (F-95③/Q-15): bootstrap refits ≤ min(C_BOOT_N, the shared C_BOOT_N_BUDGET pool, with the request side passing the remaining allowance via budget_left), falling back when over + boot_budget_applied + CA-44③; a closed-form vs bootstrap difference > 2× ⇒ CA-44⑥ with both listed (T-65). The seed contract follows Q-35 (Generator(PCG64(seed)), rng_algo='pcg64'; a null err_seed ⇒ derived from spec_hash)."
import math

import numpy as np
import scipy
from scipy.optimize import least_squares

from . import errors as _errs                        # rho_lag1 / corr_inflation
from . import continuum as _ct                       # Engine/covariance/whitening reuse
from .constants import (C_BASE_ITER, C_BASE_SIDE, C_BOOT_N, C_BOOT_N_BUDGET,
                        C_CLIP_NSIGMA, C_COND_MAX, C_DEGEN_RHO, C_DIFF_STEP,
                        C_DLAM_OVER_FWHM_MAX, C_LINE_SNR_MIN, C_LINE_WIN,
                        C_MAD_SCALE, C_MASK_ABS_TABLE, C_MASK_EMIS_TABLE,
                        C_MAX_COMPONENTS, C_NFEV_MAX, C_OPTIMALITY_MAX,
                        C_REL_NONLIN, C_SKY_RESID_FLOOR, C_SKY_SIDE)
from .continuum import (ENGINE, _cov_from_jac, _cov_path, _FTOL, _infl,
                        _posthoc_optimality, _resolve_seed, _whiten)

# F-71's column-density coefficient N = K·W[mÅ]/(λ0²[Å]·f): K = m_e c²/(π e²) (cgs) = 1.1296e12
# cm⁻¹; through the Å↔cm conversions (W_mÅ→1e-11 cm, λ0²→1e-16 cm²) it picks up exactly 1e5 ⇒ 1.1296e17.
# The spec states plainly "derive in place, never copy second-hand values" — tests pin the value by recomputing each item from scipy.constants.
N_COEF_CGS = 1.1296e17

_LINE_KINDS = ('emission', 'absorption')
_PROFILES = ('gauss1', 'gauss2', 'lorentz', 'voigt')  # voigt behind the gate (F-39/U-26)
_NPAR_OF = {'gauss1': 3, 'gauss2': 3, 'lorentz': 3, 'voigt': 4}
_FWHM_U_GAUSS = 2.0 * math.sqrt(2.0 * math.log(2.0))   # 2.3548（F-70）
_TXT8 = ('No instrument resolution provided: the width is the observed width (including instrumental convolution), not the intrinsic line width (TXT-8)')
_VEL_SLOT = ('Reserved for P3c: the line-table frame has not been reviewed by M-6; the velocity family/deconvolution/redshift back-inference are disabled (F-38②/E-14 line_frame_unverified)')


class LineError(Exception):
    'S3 line-measurement-side rejection (with E-/CA- codes and reason; structure aligned with SpecLoadError).'

    def __init__(self, code, reason, details=None):
        super().__init__(f'{code}: {reason}')
        self.code = code
        self.reason = reason
        self.details = details or {}


def _warn(code, message, **kw):
    w = {'code': code, 'message': message}
    w.update(kw)
    return w


# 1. Selection and the dual mask (F-34/F-35/F-72; the two kinds' wording must never be mixed, T-20)

def _segs_in(lo, hi, table):
    'Mask segments intersecting [lo,hi] (clipped to the window).'
    out = []
    for row in table:
        a, b = max(float(row[0]), lo), min(float(row[1]), hi)
        if a < b:
            out.append((a, b, row[2]))
    return out


def _excluded_mask(lam, win):
    bad = np.zeros(np.asarray(lam).size, dtype=bool)
    for seg in win['excluded']:
        bad |= (lam >= seg['lo']) & (lam <= seg['hi'])
    return bad


def _window_mask(lam, win):
    'The boolean mask of in-window, unmasked, finite pixels (the fitting/integration pixel set of the line region).'
    fin = np.isfinite(lam)
    ok = fin & (lam >= win['lo']) & (lam <= win['hi']) & ~_excluded_mask(lam, win)
    return ok


def select_window(lam, lam_center, line_kind, *, half_width=C_LINE_WIN,
                  mask_abs=None, mask_emis=None):
    "F-35 step 1 selection + F-72's two mask kinds (different handling, registered separately). The reason wording of mask-hit segments is pinned: 'excluded due to atmospheric absorption' (can only be removed, F-72①) / 'excluded due to sky emission' (removed by default; line-profile subtraction belongs to diagnostics' P3c entry, F-72②). F-72③: judged an emission line with the line center inside an atmospheric absorption band, or judged an absorption line with the center on an airglow line ⇒ E-14 refusing the measurement with the reason stated (redshift-shifted candidate lines are checked the same way — the shift is given by the caller in the observer frame; before M-6 is re-verified this module performs no z shifting)."
    if line_kind not in _LINE_KINDS:
        raise LineError('E-14', f"line_kind is required and must be ∈ {_LINE_KINDS} (F-66; no default)",
                        {'reason': 'line_kind_required'})
    lam = np.asarray(lam, dtype=float)
    center = float(lam_center)
    lo, hi = center - float(half_width), center + float(half_width)
    if lo < float(lam.min()) or hi > float(lam.max()):
        raise LineError('E-04', 'too_few_pixels: the line window extends beyond the spectral coverage',
                        {'window': [lo, hi]})
    m_abs = C_MASK_ABS_TABLE if mask_abs is None else mask_abs
    m_emis = C_MASK_EMIS_TABLE if mask_emis is None else mask_emis
    for row in m_abs:                                 # F-72③ emission × absorption band
        if row[0] <= center <= row[1]:
            raise LineError('E-14', 'The emission-line center %.2f Å falls inside an atmospheric absorption band (%s); this measurement is rejected (F-72③)' % (center, row[2]),
                            {'reason': 'line_center_in_abs_band'})
    if line_kind == 'absorption':                     # F-72③ absorption × airglow line
        for row in m_emis:
            if row[0] <= center <= row[1]:
                raise LineError('E-14', 'The absorption-line center %.2f Å falls on a sky emission line (%s); this measurement is rejected (F-72③)' % (center, row[2]),
                                {'reason': 'line_center_in_skyline'})
    # The Q-20 vs F-72③ tension registered (this slice changes no behavior; the API-4 slice must reconcile explicitly):
    # Q-20 requires the refusal reason to be the single reason='mask_conflict'; F-72③/T-20 require the two mask kinds
    # (atmospheric absorption bands / sky emission lines) to be wording-distinguishable. This implementation takes the dual reasons per F-72③
    # (line_center_in_abs_band / line_center_in_skyline), literally inconsistent with Q-20 — the API-4 assembly layer must reconcile
    # explicitly before exposing the reason outward (mapping back to
    # mask_conflict or revising Q-20); leaving both unaddressed is forbidden.
    excluded = [(a, b, 'Excluded due to atmospheric absorption: %s' % name) for a, b, name
                in _segs_in(lo, hi, m_abs)]
    excluded += [(a, b, 'Excluded due to sky emission: %s' % name) for a, b, name
                 in _segs_in(lo, hi, m_emis)]
    excl_d = [{'lo': a, 'hi': b, 'reason': r} for a, b, r in excluded]
    n_win = int(np.count_nonzero(
        np.isfinite(lam) & (lam >= lo) & (lam <= hi)
        & ~_excluded_mask(lam, {'excluded': excl_d})))
    if n_win <= 0:
        # F-72③'s "emission × airglow does not refuse" empty-window branch: the mask removes the whole line window ⇒ the measurement is infeasible,
        # refused explicitly as E-04 (too_few_pixels); an empty window must never flow into the integration layer (fixed in the P3 slice 2
        # review: previously an IndexError at _ew_terms' lw[-1]).
        raise LineError('E-04', 'too_few_pixels: no unmasked usable pixels inside the line window (the window is empty after F-72 mask removal)', {'window': [lo, hi]})
    return {'lo': lo, 'hi': hi, 'center': center, 'line_kind': line_kind,
            'excluded': excl_d, 'n_pix_win': n_win}


def _sideband_idx(lam, win, n_side=C_BASE_SIDE):
    'F-36: n_side baseline points on each side of the window (skipping masked/non-finite pixels, scanning alternately outward). Direction discipline (the P0 review fix): the lo edge scans from the first point outside the window toward −1 (**outside** the window), and the hi edge toward +1. Previously the lo edge scanned from searchsorted\'s first in-window point toward +1, sampling the sidebands into the line window\'s interior and pressing onto the line wings ⇒ for coarse sampling + wide lines the EW was systematically too small by up to −50% (review-measured: gauss FWHM=30 ⇒ −32.6%, lorentz ⇒ −44.9%), violating F-36\'s "C_BASE_SIDE points on each side of the line region" and this document string\'s "outward" promise.'
    idx_all = np.flatnonzero(np.isfinite(lam))
    excl = _excluded_mask(lam, win)
    out = []
    # The lo edge: searchsorted(side='left') gives the first in-window point, so −1 is the last out-of-window point; the hi edge:
    # searchsorted itself is the first out-of-window point. Both branches step **outward** from the window edges.
    for j0, step in ((int(np.searchsorted(lam[idx_all], win['lo'])) - 1, -1),
                     (int(np.searchsorted(lam[idx_all], win['hi'])), +1)):
        got, j = [], j0
        while len(got) < n_side and 0 <= j < idx_all.size:
            i = int(idx_all[j])
            if np.isfinite(lam[i]) and not excl[i]:
                got.append(i)
            j += step
        if len(got) < n_side:
            raise LineError('E-04', 'too_few_pixels: too few points in the baseline side band (F-36)',
                            {'side_points': len(got), 'need': n_side})
        out.append(got)
    return out[0] + out[1]


# 2. The baseline (F-36: poly per F-62 — Chebyshev + ln λ + a cond_2 echo)

def _axis_params(lam_region):
    ln = np.log(np.asarray(lam_region, dtype=float))
    a, b = float(ln.min()), float(ln.max() - ln.min())
    if b <= 0:
        raise LineError('E-04', 'too_few_pixels: ln λ coverage is zero')
    return a, b


def _u_of(lam, axis):
    a, b = axis
    return 2.0 * (np.log(np.asarray(lam, dtype=float)) - a) / b - 1.0


def _lam_of_u(u, axis):
    a, b = axis
    return np.exp(a + (np.asarray(u, dtype=float) + 1.0) * b / 2.0)


def _cheb_design(u, order):
    return np.polynomial.chebyshev.chebvander(u, int(order))


def baseline_fit(lam, flux, sigma, side_idx, region_idx, order=3):
    "F-36 step 2: the sideband poly baseline (C_BASE_SIDE points per side, C_BASE_ITER rounds of σ clipping). The clipping is a robust σ clip on the weighted residual (F−C)/σ (scale s = C_MAD_SCALE·MAD, threshold C_CLIP_NSIGMA; the same formula as preprocess's outlier candidates, serving only initial values and the convention echo). The coefficients are only the joint fit's initial-value source (F-91⑤); cond_2 is echoed per F-62③, with the linear layer lstsq(SVD) and normal equations forbidden (F-62②). Returns a dict (coef/order/cond_2/poly_basis/axis/n_clip/active/ca20). F-62③' order reduction: cond_2 > C_COND_MAX ⇒ refit one order lower with CA-20, stepping down to order 0 (a constant); still over at order 0 ⇒ refuse the measurement E-14 (reason=baseline_cond_max; an order-0 Cheb design matrix is an all-ones column with cond always 1, so in practice only too few active points/pathological weights can reach it)."
    lam = np.asarray(lam, dtype=float)
    f = np.asarray(flux, dtype=float)
    sg = np.asarray(sigma, dtype=float)
    side_idx = np.asarray(side_idx, dtype=int)
    region_idx = np.asarray(region_idx, dtype=int)
    axis = _axis_params(lam[region_idx])
    u_side = _u_of(lam[side_idx], axis)

    def _clip_fit(od):
        "σ clipping at the given order + weighted lstsq + cond_2 (F-62③'s linear-layer discipline)."
        active = np.ones(side_idx.size, dtype=bool)
        n_clip = 0
        for _ in range(C_BASE_ITER):                  # C_BASE_ITER iterations of clipping
            coef, *_ = np.linalg.lstsq(_cheb_design(u_side, od)[active],
                                       f[side_idx[active]] / sg[side_idx[active]],
                                       rcond=None)
            resid = f[side_idx] / sg[side_idx] \
                - _cheb_design(u_side, od) @ coef
            med = float(np.median(resid[active]))
            s = C_MAD_SCALE * float(np.median(np.abs(resid[active] - med)))
            if s <= 0:
                break
            newly = active & (np.abs(resid - med) > C_CLIP_NSIGMA * s)
            if not bool(np.any(newly)):
                break
            active &= ~newly
            n_clip += int(np.count_nonzero(newly))
        M_w = _cheb_design(u_side, od)[active] / sg[side_idx[active]][:, None]
        d_w = f[side_idx[active]] / sg[side_idx[active]]
        cond = (math.inf if M_w.shape[0] < M_w.shape[1]
                else float(np.linalg.cond(M_w)))      # F-62③' cond_2 echo
        coef, *_ = np.linalg.lstsq(M_w, d_w, rcond=None)
        return active, n_clip, coef, cond, M_w

    order_try = int(order)
    ca20 = []
    active, n_clip, coef, cond, M_w = _clip_fit(order_try)
    while cond > C_COND_MAX and order_try > 0:        # F-62③' automatic order reduction + CA-20
        ca20.append(_warn(
            'CA-20', 'cond_2=%.3g > C_COND_MAX=%s: the baseline poly is automatically downgraded from order %d to %d and refitted (F-62③)' % (cond, C_COND_MAX, order_try,
                                       order_try - 1)))
        order_try -= 1
        active, n_clip, coef, cond, M_w = _clip_fit(order_try)
    if cond > C_COND_MAX:                             # Still over at order 0 (a constant) ⇒ refuse the measurement
        raise LineError('E-14', 'cond_2=%.3g still exceeds C_COND_MAX=%s after downgrading to order 0 (a constant baseline); this baseline fit is rejected (F-62③/E-14)'
                        % (cond, C_COND_MAX), {'reason': 'baseline_cond_max'})
    # The sideband placement covariance (F-96⑥'s parenthetical branch "solve blockwise, then stitch per F-93"): Σ_cc,side
    # = (M̃ᵀM̃)⁻¹·s², with s² = the sideband whitened-residual variance. The EW/line-flux continuum-placement terms use this, not the
    # joint posterior — the baseline placement is pinned by F-36's design (C_BASE_SIDE points per side) and is independent of the line-window
    # width, which is what lets F-96③'s window factor (Δλ−W) hold literally (T-65); the line parameters'
    # (λ/FWHM/depth) errors still go through the joint Σ_θ (F-96⑥'s main branch, with off-diagonals). The all-or-nothing
    # truncation follows F-93②; when the sideband covariance is unavailable ⇒ the EW baseline term is missing (the trigger source of E-15's class d).
    dof_side = int(M_w.shape[0]) - M_w.shape[1]
    cov_side, cov_side_reason = _cov_from_jac(M_w, dof_side)
    # cov_side keeps the σ-column-trusted deterministic value ((M̃ᵀM̃)⁻¹, F-41's σ_C being the σ column): sampling noise is not
    # put into the covariance (so T-65's window-factor assertion is reproducible); over-dispersion is backstopped by CA-44⑥/⑤
    # and the joint-fit side's infl discipline (F-93④), never inflated again inside the placement terms.
    return {'coef': coef, 'order': int(order_try), 'cond_2': cond,
            'poly_basis': 'cheb_lnlambda', 'axis': axis, 'n_clip': n_clip,
            'side_idx': np.asarray(side_idx, dtype=int),
            'active': np.asarray(active, dtype=bool), 'ca20': ca20,
            'cov': cov_side, 'cov_reason': cov_side_reason}


# 3. The profile (F-37/F-70: u=lnλ space, peak-normalized; FWHM gives only the observed width)

def _shape_gauss(u, u0, w):
    return np.exp(-0.5 * ((u - u0) / w) ** 2)


def _shape_lorentz(u, u0, w):
    return 1.0 / (1.0 + ((u - u0) / w) ** 2)


# P3b · voigt (F-39/F-40: the scipy.special implementation; the VoigtFit package itself is forbidden)
# F-40 only forbids integrating the VoigtFit package itself (its numpy<2 conflict and mandatory resolution input), not
# scipy.special.voigt_profile — scipy is an existing dependency (zero new, ST-6/ST-14).
# The peak-normalization convention matches gauss/lorentz (peak height 1), making (A,u0)'s semantics consistent across the three families; after solving in u=lnλ space,
# multiply by λ to convert back to Å (F-70). Width parameters: w=σ_u (the Gaussian component), g=γ_u (the Lorentz component's
# HWHM), with θ carrying 4 parameters per component (_NPAR_OF).

def _voigt_profile(x, sigma, gamma):
    'Peak-normalized Voigt profile V(x;σ,γ)/V(0;σ,γ) (scipy.special.voigt_profile is a unit-area Voigt; dividing by the line-center value peak-normalizes it). Pure function; σ and γ share dimensions (here u=lnλ).'
    x = np.asarray(x, dtype=float)
    v = scipy.special.voigt_profile(x, float(sigma), float(gamma))
    v0 = scipy.special.voigt_profile(0.0, float(sigma), float(gamma))
    return v / v0


def _shape_voigt(u, u0, w, g):
    return _voigt_profile(np.asarray(u, dtype=float) - float(u0), w, g)


# The Olivero & Longbothum approximation: FWHM ≈ 0.5346·fL + √(0.2166·fL² + fG²)
# (fL=2γ, fG=2.3548σ; accuracy ~0.02%, with the numerical property checked point by point against _voigt_profile's
# numerical FWHM by unit tests — never extrapolated as a literature value; the approximation is in-place derivable numerical algebra).
_OL_A, _OL_B = 0.5346, 0.2166


def _voigt_fwhm_u(w, g):
    fL, fG = 2.0 * float(g), _FWHM_U_GAUSS * float(w)
    return _OL_A * fL + math.sqrt(_OL_B * fL * fL + fG * fG)


def _voigt_fwhm_u_grad(w, g):
    '∂FWHM_u/∂w, ∂FWHM_u/∂g (the O-L analytic form; ∂/∂u0=0 is handled by the caller).'
    fL, fG = 2.0 * float(g), _FWHM_U_GAUSS * float(w)
    root = math.sqrt(_OL_B * fL * fL + fG * fG)
    return _FWHM_U_GAUSS * fG / root, \
        2.0 * (_OL_A + _OL_B * fL / root)


def _profile_fn(profile):
    'Returns (shape_fn, a multiple of FWHM_u): gauss FWHM_u=2.3548σ_u, lorentz=2γ (F-70). The voigt FWHM_u depends on both (w,g) and is not a constant multiple ⇒ returns mult=None, and the caller (measure_line) takes the _voigt_fwhm_u branch.'
    if profile == 'lorentz':
        return _shape_lorentz, 2.0
    if profile == 'voigt':
        return _shape_voigt, None
    return _shape_gauss, _FWHM_U_GAUSS


def _ew_analytic_gauss(u0, w, axis):
    "The analytic λ-space integral kernel of a Gaussian line, ∫shape·dλ (the closed-form cross-check of T-19): substitute v=u−u0, dλ=λ(u)du=λ0·(b/2)·e^{kv}dv (k=b/2) ⇒ ∫exp[−v²/2w²]·e^{kv}dv = √(2π)·w·exp(k²w²/2) (completing the square; the peak shifts by k·w², the width is still the normalized domain's w). Returns λ0·(b/2)·√(2π)·w·exp((k·w)²/2)."
    a, b = axis
    lam0 = math.exp(a + (float(u0) + 1.0) * b / 2.0)
    k = b / 2.0
    return lam0 * k * math.sqrt(2.0 * math.pi) * float(w) \
        * math.exp((k * float(w)) ** 2 / 2.0)


# 4. The joint fit (F-91/F-93: baseline coefficients + line parameters in one θ, F-96⑥)

def _seed_line(resid_u, u, du):
    'Initial line parameters (peak position/FWHM) from the baseline-subtracted residual; only produces x0 (F-91⑤).'
    k = int(np.argmax(resid_u))
    a0 = float(resid_u[k])
    half = a0 / 2.0
    l = k
    while l > 0 and resid_u[l] > half:
        l -= 1
    r = k
    while r < resid_u.size - 1 and resid_u[r] > half:
        r += 1
    fwhm = max(float(u[r] - u[l]) * 0.5, 2.0 * du)    # The normalized-domain FWHM (a lower-bound backstop)
    return a0, float(u[k]), max(fwhm / 2.0, du / 4.0)   # The γ or σ_u tier's initial value


def _bounds_and_x0(win, base, lam, flux, sigma, idx_fit, profile, axis):
    'θ layout: baseline coefficients first, then line parameters (A,u0,w[,g])×n_comp (the same θ as F-96⑥; voigt adds one γ_u=g per component, _NPAR_OF). Returns (x0, (lb,ub), names, shape_fn, fwhm_mult).'
    shape_fn, mult = _profile_fn(profile)
    n_par = _NPAR_OF[profile]
    u = _u_of(lam[idx_fit], axis)
    f, sg = flux[idx_fit], sigma[idx_fit]
    coef0 = list(base['coef'])
    bl, bu = [], []
    # Baseline coefficients get finite-width boxes (initial value ± max(10·|c|,10)): F-91's post-hoc optimality probe needs a finite
    # span to define feasible directions; the box width far exceeds any reasonable baseline variation and is no substantive constraint.
    for c in coef0:
        w_c = max(10.0 * abs(float(c)), 10.0)
        bl.append(float(c) - w_c)
        bu.append(float(c) + w_c)
    names = ['c%d' % k for k in range(len(coef0))]
    du = float(np.median(np.abs(np.diff(u)))) if u.size > 1 else 0.01
    u_lo, u_hi = float(_u_of(win['lo'], axis)), float(_u_of(win['hi'], axis))
    span = u_hi - u_lo
    C_fit = _cheb_design(u, base['order']) @ base['coef']
    if win['line_kind'] == 'emission':
        resid = np.where(np.isfinite(f - C_fit), f - C_fit, 0.0)
    else:
        with np.errstate(divide='ignore', invalid='ignore'):
            resid = np.where(np.isfinite(1.0 - f / C_fit), 1.0 - f / C_fit, 0.0)
    comps = [int(np.argmax(resid))]
    if profile == 'gauss2':                           # The second component: a secondary peak (spacing ≥3px)
        r = resid.copy()
        k1 = comps[0]
        r[max(0, k1 - 3):k1 + 4] = -np.inf
        k2 = int(np.argmax(r))
        comps.append(k2 if np.isfinite(r[k2]) and r[k2] > 0.1 * resid[k1]
                     else min(k1 + 3, u.size - 1))
    for m, k in enumerate(comps):
        a0, u0, w0 = _seed_line(resid, u, du)
        if m:
            a0 = max(0.2 * abs(resid[comps[0]]), du)
            u0 = float(u[k])
        a0 = max(abs(a0), 1e-12)
        hi_a = (max(3.0 * float(np.nanmax(np.abs(f))), 10.0 * a0)
                if win['line_kind'] == 'emission' else 1.0)   # Absorption 0≤r≤1 (F-66)
        bl += [0.0, u_lo, du / 4.0]
        bu += [hi_a, u_hi, span]
        names += ['A%d' % m, 'u0%d' % m, 'w%d' % m]
        coef0 += [a0, u0, w0]
        if n_par == 4:                                # voigt: γ_u (the Lorentz component)
            bl.append(du / 8.0)
            bu.append(span)
            names.append('g%d' % m)
            coef0.append(0.5 * w0)                    # Initial value: the Lorentz component takes σ's half value
    return np.array(coef0), (np.array(bl), np.array(bu)), names, shape_fn, mult


def _model(theta, base, u, win, shape_fn, n_comp, n_par=3):
    'Emission additive C+L (L≥0) / absorption multiplicative C·[1−r] (0≤r≤1, F-66 bounds as box constraints). n_par: the number of line parameters per component (voigt=4 including γ_u, the rest 3, _NPAR_OF).'
    nc = base['order'] + 1
    C = _cheb_design(u, base['order']) @ np.asarray(theta[:nc], dtype=float)
    prof = np.zeros_like(C)
    for m in range(n_comp):
        i = nc + n_par * m
        A, u0, w = theta[i], theta[i + 1], theta[i + 2]
        if n_par == 4:                                # voigt（_shape_voigt）
            prof = prof + float(A) * shape_fn(u, float(u0), float(w),
                                              float(theta[i + 3]))
        else:
            prof = prof + float(A) * shape_fn(u, float(u0), float(w))
    if win['line_kind'] == 'emission':
        return C + prof
    return C * (1.0 - prof)


def _fit_joint(lam, flux, sigma, idx_fit, base, x0, bounds, win, shape_fn,
               n_comp, axis, L, n_par=3):
    'The least_squares trf single engine (F-91①): converges on the whitened residual; on exceeding the limit, continues for at most 2 more rounds and accepts only solutions whose cost does not rise (the same iteration-continuation discipline as continuum.fit_spectrum).'
    f, sg = flux[idx_fit], sigma[idx_fit]
    u = _u_of(lam[idx_fit], axis)

    def fun(xv):
        return _whiten((_model(xv, base, u, win, shape_fn, n_comp, n_par) - f)
                       / sg, L)

    lb, ub = bounds
    span = np.where(np.isfinite(ub) & np.isfinite(lb), ub - lb, 1.0)
    # margin only guards trf's requirement that x0 be strictly interior: baseline and line parameters are all finite boxes in _bounds_and_x0
    # (baseline coef ± max(10|c|,10), line parameters' physical boxes), so a 1e-9 relative inset is no substantive constraint
    # (the old note "unbounded coef side margin=0" is obsolete — the unbounded coef form has been retired).
    margin = 1e-9 * span
    best = least_squares(fun, np.clip(x0, lb + margin, ub - margin),
                         bounds=(lb, ub), method='trf', x_scale='jac',
                         diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX,
                         ftol=_FTOL, xtol=_FTOL)
    nfev = int(best.nfev)
    for _polish in range(2):
        probe = (_posthoc_optimality(fun, best.x, lb, ub, best.active_mask)
                 if best.status != 0 else float(best.optimality))
        if probe <= C_OPTIMALITY_MAX or best.status == 0:
            break
        res = least_squares(fun, np.clip(best.x, lb + margin, ub - margin),
                            bounds=(lb, ub), method='trf', x_scale='jac',
                            diff_step=C_DIFF_STEP, max_nfev=C_NFEV_MAX,
                            ftol=_FTOL, xtol=_FTOL)
        nfev += int(res.nfev)
        if res.cost <= best.cost:
            best = res
        else:
            break
    optimality = (_posthoc_optimality(fun, best.x, lb, ub, best.active_mask)
                  if best.status != 0 else float(best.optimality))
    return best, fun, nfev, optimality


# 5. The EW/line-flux closed-form errors (F-41's two terms + F-96's three-key decomposition)

def _grad(lam):
    lam = np.asarray(lam, dtype=float)
    g = np.zeros_like(lam)
    if lam.size >= 2:
        g[1:-1] = (lam[2:] - lam[:-2]) / 2.0
        g[0], g[-1] = lam[1] - lam[0], lam[-1] - lam[-2]
    return g


def _ew_terms(win, lam, flux, sigma, base, dlam):
    'F-41\'s closed-form two terms + F-96③\'s window factor (W = Σ(F/C−1)Δλ, in λ space with the Jacobian explicit on the dλ array; treating the u-space area as the EW is forbidden, F-70). photon: Σ Δλᵢ²(σᵢ/Cᵢ)² (F-41\'s first term, counting noise). continuum: the joint-covariance-correct algorithm for F-41\'s second term (F-96②) — G_c=∂W/∂coef propagates through the baseline block Σ_cc (including off-diagonals; the per-pixel terms of "each baseline coefficient has its own error" merge under the summation, and the correlation structure is not lost). continuum_coherent: the global-shift limit |Δλ−W|·δC/C (F-96③, derivable in one line from ∫(F/C)dλ=Δλ−W; δC/C takes the relative uncertainty of the baseline placement at the line center).'
    nc = base['order'] + 1
    widx = np.flatnonzero(_window_mask(lam, win))
    lw, fw, sgw = lam[widx], flux[widx], sigma[widx]
    uw = _u_of(lw, base['axis'])
    Mw = _cheb_design(uw, base['order'])
    Cw = Mw @ np.asarray(base['coef'], dtype=float)   # F-36's sideband baseline (the two-step convention)
    dl = dlam[widx]
    with np.errstate(divide='ignore', invalid='ignore'):
        W = float(np.sum((fw / Cw - 1.0) * dl))       # The signed W_signed (F-67)
        photon2 = float(np.sum((dl * sgw / Cw) ** 2))
        G = -(dl * fw / Cw ** 2) @ Mw                 # ∂W/∂coef (the continuum term)
    dl_tot = float(lw[-1] - lw[0])
    scc = base.get('cov')                             # The sideband placement covariance (F-96⑥'s parenthetical branch)
    if scc is not None:
        cont = math.sqrt(max(float(G @ scc @ G), 0.0))
        u_c = 0.5 * (float(uw[0]) + float(uw[-1]))
        g_c = _cheb_design(np.array([u_c]), base['order'])[0]
        C_c = float(g_c @ np.asarray(base['coef'], dtype=float))
        s_c = math.sqrt(max(float(g_c @ scc @ g_c), 0.0))
        # The window factor: δW = −(δC/C)·∫(F/C)dλ = −(Δλ+W_signed)·δC/C (emission ∫F/C
        # = Δλ+|W|, absorption = Δλ−|W|; F-96③'s "Δλ−W" is this formula under its |W| convention)
        coherent = abs(dl_tot + W) * s_c / abs(C_c) if C_c != 0 else None
    else:
        cont, coherent = None, None
    return {'W_signed': W, 'dl_tot': dl_tot, 'n_win': int(widx.size),
            'photon': math.sqrt(max(photon2, 0.0)), 'continuum': cont,
            'continuum_coherent': coherent,
            'baseline_ok': scc is not None}


def _flux_terms(win, lam, flux, sigma, base, dlam):
    'Emission line_flux = Σ(F−C)Δλ (additive baseline, §3.9.1) and the isomorphic three-term decomposition.'
    nc = base['order'] + 1
    widx = np.flatnonzero(_window_mask(lam, win))
    lw, fw, sgw = lam[widx], flux[widx], sigma[widx]
    uw = _u_of(lw, base['axis'])
    Mw = _cheb_design(uw, base['order'])
    Cw = Mw @ np.asarray(base['coef'], dtype=float)   # F-36's sideband baseline (the same convention)
    dl = dlam[widx]
    S = float(np.sum((fw - Cw) * dl))
    photon = math.sqrt(max(float(np.sum((dl * sgw) ** 2)), 0.0))
    G = -np.sum(dl[:, None] * Mw, axis=0)             # ∂S/∂coef = −∫∂C/∂c dλ
    scc = base.get('cov')
    if scc is not None:
        cont = math.sqrt(max(float(G @ scc @ G), 0.0))
        u_c = 0.5 * (float(uw[0]) + float(uw[-1]))
        g_c = _cheb_design(np.array([u_c]), base['order'])[0]
        s_c = math.sqrt(max(float(g_c @ scc @ g_c), 0.0))
        coherent = float(lw[-1] - lw[0]) * s_c        # Additive: Δλ·δC
    else:
        cont, coherent = None, None
    return {'line_flux': S, 'photon': photon, 'continuum': cont,
            'continuum_coherent': coherent}


def _depth_of(theta, base, shape_fn, n_comp, n_par=3):
    "Absorption depth = the r at the first component's line center (a model-ratio quantity; §3.9.1 depth=1−F/C)."
    nc = base['order'] + 1
    u01 = float(theta[nc + 1])
    r = 0.0
    for m in range(n_comp):
        i = nc + n_par * m
        A, u0, w = theta[i], theta[i + 1], theta[i + 2]
        if n_par == 4:
            r += float(A) * float(shape_fn(np.array([u01]), float(u0),
                                           float(w), float(theta[i + 3]))[0])
        else:
            r += float(A) * float(shape_fn(np.array([u01]), float(u0),
                                           float(w))[0])
    return r


def _depth_grad(theta, base, shape_fn, n_comp, n_par=3):
    "∂depth/∂θ. gauss/lorentz analytic (the shape is in-place differentiable in A/u0/w, F-95①); voigt's ∂V/∂(u0,w,g) has no simple closed form ⇒ F-95① explicitly allows finite differences (central differences, step C_FD_REL·|θ|), with the caller echoing depth_err_delta='fd'. The dead-code declaration (the P2 review): depth is evaluated at the first component's line center; with n_comp=1 (gauss1/lorentz's only reachable form), u01≡u0 ⇒ x≡0 ⇒ the cross terms g[u0]/g[w] are identically 0 — the cross terms are kept only for gauss2-absorption's (n_comp=2) generality. The gauss and lorentz derivatives differ (the original implementation misapplied the Gaussian form to Lorentz; numerically indistinguishable at x≡0 so never exposed; fixed here together): gauss ∂s/∂u0 = s·x/w, ∂s/∂w = s·x²/w; lorentz ∂s/∂u0 = 2·s²·x/w, ∂s/∂w = 2·s²·x²/w (with s=1/(1+x²) derivable in place)."
    g = np.zeros(np.asarray(theta).size)
    nc = base['order'] + 1
    u01 = float(theta[nc + 1])
    if n_par == 4:                                    # voigt: F-95①' fd branch
        from .constants import C_FD_REL
        for k in range(nc, theta.size):
            d = C_FD_REL * max(abs(float(theta[k])), 1e-12)
            tp = np.asarray(theta, dtype=float).copy()
            tm = tp.copy()
            tp[k] += d
            tm[k] -= d
            g[k] = (_depth_of(tp, base, shape_fn, n_comp, n_par)
                    - _depth_of(tm, base, shape_fn, n_comp, n_par)) / (2.0 * d)
        return g
    is_lorentz = shape_fn is _shape_lorentz
    for m in range(n_comp):
        i = nc + 3 * m
        A, u0, w = float(theta[i]), float(theta[i + 1]), float(theta[i + 2])
        x = (u01 - u0) / w
        s = float(shape_fn(np.array([u01]), u0, w)[0])
        g[i] = s
        if w > 0 and s > 0:
            if is_lorentz:
                g[i + 1] = 2.0 * A * s * s * x / w
                g[i + 2] = 2.0 * A * s * s * x * x / w
            else:
                g[i + 1] = A * s * x / w
                g[i + 2] = A * s * x * x / w
    return g


def _closed_vs_boot(closed, boot_lo, boot_hi):
    'F-96⑦/T-65: closed-form vs bootstrap differing by > 2× ⇒ the trigger wording (both values are echoed side by side by the caller).'
    if closed is None or boot_lo is None or boot_hi is None:
        return None
    boot = 0.5 * (float(boot_hi) - float(boot_lo))
    if closed <= 0 or boot <= 0:
        return None
    ratio = max(closed, boot) / min(closed, boot)
    if ratio > 2.0:
        return ('The closed-form σ_W=%.4g and the bootstrap-quantile half-width %.4g differ by %.1f× (>2×, F-96⑦): both are listed; the uncertainties cannot be interpreted as a single 1σ (CA-44⑥)'
                % (closed, boot, ratio))
    return None


# 6. The bootstrap cross-check (F-95②: parameterized resampling of whitened residuals + refitting)

def _bootstrap(win, lam, flux, sigma, idx_fit, base, theta, shape_fn, n_comp,
               axis, L, n_boot, seed, bounds, n_par=3):
    'Parameterized bootstrap: flux* = m(θ̂) + σ·(L·ε*), single-start refits (initial value θ̂, the same engine form and box as F-91), recomputing |W_signed|/line_flux/depth each time. Returns the array of quantile inputs.'
    f, sg = flux[idx_fit], sigma[idx_fit]
    u = _u_of(lam[idx_fit], axis)
    m_hat = _model(theta, base, u, win, shape_fn, n_comp, n_par)
    lb, ub = bounds                                    # The same box as the main fit (F-91②)
    dlam = _grad(lam)
    rng = np.random.Generator(np.random.PCG64(int(seed)))
    span = np.where(np.isfinite(ub) & np.isfinite(lb), ub - lb, 1.0)
    margin = 1e-9 * span
    side_idx = np.asarray(base['side_idx'], dtype=int)
    side_loc = np.searchsorted(idx_fit, side_idx)     # Full-length indices → local within the fitting region
    # Reuse the main baseline's σ-clipping active set (the P2 review, coaxial with the closed form): the closed form's base['coef']
    # was solved on the active rows; if the bootstrap replica re-solved with all sideband points, the two-method comparison (F-96⑦) would
    # mix in an "active set differs" convention gap. When active is missing (a foreign base) ⇒ fall back to all points.
    act = np.asarray(base.get('active',
                              np.ones(side_idx.size, dtype=bool)), dtype=bool)
    M_side = _cheb_design(_u_of(lam[side_idx], axis), base['order']) \
        / sigma[side_idx][:, None]
    w_out, s_out, d_out = [], [], []
    for _k in range(int(n_boot)):
        eps = rng.standard_normal(idx_fit.size)
        fstar = m_hat + sg * (L @ eps if L is not None else eps)
        fstar_full = np.asarray(flux, dtype=float).copy()
        fstar_full[idx_fit] = fstar                   # The replica is laid back to full length before taking the window
        # The replica's two-step convention (F-36): W*/line_flux* use the baseline refit from the replica's sideband (the same estimator and
        # active set as the closed form, so F-96⑦'s two-method comparison stays coaxial); depth* uses the joint
        # refit (a ratio quantity).
        coef_star, *_ = np.linalg.lstsq(
            M_side[act], fstar[side_loc[act]] / sigma[side_idx[act]],
            rcond=None)
        base_star = dict(base, coef=coef_star)
        res = least_squares(
            lambda xv: _whiten((_model(xv, base, u, win, shape_fn, n_comp,
                                       n_par) - fstar) / sg, L),
            np.clip(theta, lb + margin, ub - margin), bounds=(lb, ub),
            method='trf', x_scale='jac', diff_step=C_DIFF_STEP,
            max_nfev=C_NFEV_MAX, ftol=_FTOL, xtol=_FTOL)
        terms = _ew_terms(win, lam, fstar_full, sigma, base_star, dlam)
        w_out.append(abs(terms['W_signed']))
        if win['line_kind'] == 'emission':
            s_out.append(_flux_terms(win, lam, fstar_full, sigma, base_star,
                                     dlam)['line_flux'])
        else:
            d_out.append(_depth_of(res.x, base, shape_fn, n_comp, n_par))
    return {'ew': np.array(w_out), 'line_flux': np.array(s_out),
            'depth': np.array(d_out), 'n_used': len(w_out)}


# 7. snr_res (F-68: per-resolution-element S/N, not per-pixel, not the line peak)

def snr_res(win, lam, sigma, base, r_resolution=None):
    'SNR_res = C / (σ_C,pix/√n_pix_per_res). The resolution-element width takes the instrument FWHM (without R, the C_DLAM_OVER_FWHM_MAX equivalent ⇒ n_pix_per_res=C_DLAM_OVER_FWHM_MAX); σ_C,pix = the median of the per-pixel continuum noise within the line window (the σ column of §3.5). Echoes snr_def.'
    widx = np.flatnonzero(_window_mask(lam, win))
    sg_c = float(np.median(np.asarray(sigma, dtype=float)[widx]))
    u_w = _u_of(lam[widx], base['axis'])
    C = float(np.median(_cheb_design(u_w, base['order'])
                        @ np.asarray(base['coef'], dtype=float)))
    if r_resolution:
        fwhm_inst = float(win['center']) / float(r_resolution)
        n_res = max(1.0, fwhm_inst / float(np.median(_grad(lam[widx]))))
        src = 'instrument_fwhm'
    else:
        n_res = float(C_DLAM_OVER_FWHM_MAX)
        src = 'no_r_equivalent'
    snr = C / (sg_c / math.sqrt(n_res)) if sg_c > 0 else math.inf
    return {'snr_res': float(snr), 'n_pix_per_res': n_res, 'snr_def': src,
            'C_continuum': C, 'sigma_c_pix': sg_c}


# 7b. The sky-emission-line joint linear subtraction (F-86, U-31='subtract''s implementation path; P3c)

def sky_subtract(lam, flux, sigma, win):
    'F-86: treat the profile of the sky-emission segments hit within the line window (C_MASK_EMIS_TABLE, the three [O I] airglow lines) as known shapes, set the local continuum from the C_SKY_SIDE sidebands, and solve the continuum base + each sky line\'s amplitude together **in one** weighted linear least squares (the "grid × closed-form linear LS" paradigm, same as R-7: the shape parameters (peak/FWHM) are pinned by that spectrum\'s sky-line residuals measured — the same convention as F-69\'s sky_emission_fwhm "measuring the width from the same spectrum\'s sky emission lines"; only the amplitudes enter the linear solve; the linear layer lstsq(SVD), normal equations forbidden, F-62②), then subtract before the line integration. When the line region\'s residual RMS fails to drop below C_SKY_RESID_FLOOR times the pre-subtraction value ⇒ automatically fall back to the mask (win returned as-is) + reverted=True, with the caller raising CA-37 (never giving the illusion of "having subtracted"). Atmospheric absorption band segments are not on this path (always masked, F-72①); F-72③\' line-center-in-band refusal already took effect earlier in select_window and is unaffected by this function; using the subtraction result to back-derive the source\'s line flux is forbidden (the post-subtraction flux serves only this line\'s measurement pathway, with sky_subtraction counted into not_in_budget[], F-58/F-72②). Returns (flux_new, win_new, info); the input arrays are never modified (the RO discipline).'
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    emis_segs = [s for s in win['excluded'] if 'sky emission' in s['reason']]
    info = {'attempted': True, 'sky_subtracted': False, 'reverted': False,
            'n_sky_lines': 0, 'rms_before': None, 'rms_after': None,
            'rms_ratio': None, 'sky_lines': [], 'note': None}
    if not emis_segs:
        info['reverted'] = True
        info['note'] = ('No sky-emission segment hit within the line window: nothing to subtract; fall back to mask (F-86/CA-37)')
        return flux, win, info
    lo_e, hi_e = win['lo'] - C_SKY_SIDE, win['hi'] + C_SKY_SIDE
    mE = np.isfinite(lam) & np.isfinite(flux) & (lam >= lo_e) & (lam <= hi_e)
    # Pixels inside atmospheric absorption bands must not enter the design matrix (telluric absorption would contaminate the local continuum, F-72①)
    for a, b, _n in _segs_in(lo_e, hi_e, C_MASK_ABS_TABLE):
        mE &= ~((lam >= a) & (lam <= b))
    if int(np.count_nonzero(mE)) < 12:
        info['reverted'] = True
        info['note'] = 'Too few usable pixels in the extension region to determine the local continuum; fall back to mask'
        return flux, win, info
    lamE, fE, sE = lam[mE], flux[mE], sigma[mE]
    in_any = np.zeros(mE.sum(), dtype=bool)
    for seg in emis_segs:
        in_any |= (lamE >= seg['lo']) & (lamE <= seg['hi'])
    out_any = ~in_any
    if int(np.count_nonzero(out_any)) < 6:
        info['reverted'] = True
        info['note'] = 'No usable pixels in the side band to determine the local continuum; fall back to mask'
        return flux, win, info
    # The coarse continuum: the sideband pixels' linear least squares (for the initial peaks); σ clipping guards against sky-line wing leakage
    keep = out_any.copy()
    for _ in range(2):
        M = np.column_stack([np.ones(int(np.count_nonzero(keep))),
                             (lamE[keep] - float(np.mean(lamE[out_any])))
                             / max(C_SKY_SIDE, 1.0)])
        coef0, *_ = np.linalg.lstsq(M / sE[keep][:, None], fE[keep]
                                    / sE[keep], rcond=None)
        r_all = fE - (coef0[0] + coef0[1] * (lamE - float(np.mean(lamE[out_any])))
                      / max(C_SKY_SIDE, 1.0))
        med = float(np.median(r_all[keep]))
        s_n = max(C_MAD_SCALE * float(np.median(np.abs(r_all[keep] - med))),
                  1e-30)
        newly = keep & (np.abs(r_all - med) > C_CLIP_NSIGMA * s_n) & out_any
        if not bool(np.any(newly)):
            break
        keep &= ~newly
    # Candidate sky lines (implementation discretion, registered in docs/TECHNICAL.md): anchored at C_MASK_EMIS_TABLE's
    # nominal centers **(the table rows' midpoints; the three [O I] positions are known) refined within ±3 Å from the data — no all-domain
    # free-peak search, otherwise the science lines' own peaks would be mistaken for sky lines and absorbed into the subtraction model (using the
    # subtraction result to back-derive the source's line flux is forbidden, F-86's final sentence). Sky lines within <5 Å of a science line center are skipped (source/sky co-located
    # are inseparable; that segment conservatively keeps its mask). Each peak's FWHM is measured (half-maximum crossings, the same convention as F-69's
    # sky_emission_fwhm); segments without a significant peak (>4σ) are not subtracted and keep their mask.
    sig_n = max(C_MAD_SCALE * float(np.median(
        np.abs(r_all[out_any] - float(np.median(r_all[out_any]))))), 1e-30)
    d_lam = float(np.median(np.abs(np.diff(lamE))))
    shapes, segs_hit, segs_kept = [], [], []
    for a, b, name in _segs_in(lo_e, hi_e, C_MASK_EMIS_TABLE):
        cen0 = 0.5 * (a + b)
        seg_d = {'lo': a, 'hi': b, 'reason': 'Excluded due to sky emission: %s' % name}
        if abs(cen0 - win['center']) < 5.0:
            segs_kept.append(seg_d)                   # Source/sky co-located; a conservative mask
            continue
        m_c = (lamE >= cen0 - 3.0) & (lamE <= cen0 + 3.0)
        if int(np.count_nonzero(m_c)) < 5:
            segs_kept.append(seg_d)
            continue
        jj = np.flatnonzero(m_c)
        j = int(jj[np.argmax(r_all[jj])])
        if r_all[j] < 4.0 * sig_n or r_all[j] < r_all[j - 1]                 or r_all[j] < r_all[j + 1]:
            segs_kept.append(seg_d)                   # No significant peak: keep the mask
            continue
        den = r_all[j - 1] - 2.0 * r_all[j] + r_all[j + 1]
        frac = 0.5 * (r_all[j - 1] - r_all[j + 1]) / den if den < -1e-30 else 0.0
        cen = float(lamE[j] + max(min(frac, 1.0), -1.0)
                    * (lamE[j + 1] - lamE[j - 1]) / 2.0)
        half = r_all[j] / 2.0
        l = j
        while l > 0 and r_all[l] > half:
            l -= 1
        r_ = j
        while r_ < r_all.size - 1 and r_all[r_] > half:
            r_ += 1
        fwhm = float(min(max(lamE[r_] - lamE[l], 2.0 * d_lam), 30.0))
        shapes.append((cen, fwhm))
        segs_hit.append(seg_d)
    if not shapes:
        info['reverted'] = True
        info['note'] = ('No significant emission peak (>4σ) detected within the sky segment, or it coincides in position with the science line center: nothing to subtract; fall back to mask (F-86/CA-37)')
        return flux, win, info
    lc = float(np.mean(lamE[out_any]))
    M = np.column_stack(
        [np.ones(lamE.size), (lamE - lc) / max(C_SKY_SIDE, 1.0)]
        + [np.exp(-4.0 * math.log(2.0) * ((lamE - c) / fw) ** 2)
           for c, fw in shapes])
    coef, *_ = np.linalg.lstsq(M / sE[:, None], fE / sE, rcond=None)
    cont = coef[0] + coef[1] * (lamE - lc) / max(C_SKY_SIDE, 1.0)
    sky = np.zeros_like(cont)
    for k, (c, fw) in enumerate(shapes):
        sky += coef[2 + k] * np.exp(-4.0 * math.log(2.0) * ((lamE - c) / fw) ** 2)
    # CA-37's criterion: the subtracted segment's in-kernel residual RMS (after continuum subtraction) must drop below 0.7×
    core = np.zeros(lamE.size, dtype=bool)
    for seg in segs_hit:
        core |= (lamE >= seg['lo']) & (lamE <= seg['hi'])
    rms_b = float(np.sqrt(np.mean((fE[core] - cont[core]) ** 2))) \
        if bool(np.any(core)) else None
    rms_a = float(np.sqrt(np.mean((fE[core] - cont[core] - sky[core]) ** 2))) \
        if bool(np.any(core)) else None
    info['n_sky_lines'] = len(shapes)
    info['rms_before'], info['rms_after'] = rms_b, rms_a
    info['rms_ratio'] = (rms_a / rms_b) if (rms_b and rms_a is not None
                                            and rms_b > 0) else None
    info['sky_lines'] = [{'lambda_aa': c, 'fwhm_aa': fw,
                          'amp': float(coef[2 + k])}
                         for k, (c, fw) in enumerate(shapes)]
    if rms_b is None or rms_a is None or not rms_b > 0 \
            or rms_a > C_SKY_RESID_FLOOR * rms_b:
        info['reverted'] = True
        info['note'] = ('The residual RMS did not drop below %.2f× (ratio=%s); automatically falling back to mask (F-86/CA-37; it must not be described as "subtracted")'
                        % (C_SKY_RESID_FLOOR,
                           None if info['rms_ratio'] is None
                           else '%.3f' % info['rms_ratio']))
        return flux, win, info
    flux_new = np.array(flux, dtype=float)            # The read-only discipline: never modify the input arrays
    mE_full = np.flatnonzero(mE)
    flux_new[mE_full] = fE - sky
    hit_names = {s['reason'] for s in segs_hit}
    win_new = dict(win, excluded=[s for s in win['excluded']
                                  if s['reason'] not in hit_names])
    win_new['sky_segs_kept'] = segs_kept              # Unsubtracted segments stay in the mask (distinguishable)
    widx2 = np.flatnonzero(_window_mask(lam, win_new))
    win_new['n_pix_win'] = int(widx2.size)
    info['sky_subtracted'] = True
    info['note'] = ('Sky-emission lines were successfully subtracted using the line profile (n=%d, RMS %.3f→%.3f); sky_subtraction is already counted in not_in_budget (F-58/F-72②)'
                    % (len(shapes), rms_b, rms_a))
    return flux_new, win_new, info


# 8. The main entry measure_line (F-34…F-42 + §3.9.3's full landing in S3)

def measure_line(lam, flux, sigma, lam_center, line_kind, *, profile='gauss1',
                 baseline_order=1, half_width=C_LINE_WIN, z=0.0,
                 r_resolution=None, n_boot=C_BOOT_N, budget_left=None,
                 err_seed=None, spec_hash=None, mask_abs=None, mask_emis=None,
                 sky_handling='mask'):
    "The single line measurement's sole entry (the computation core of S3's three-step wizard; a pure function, read-only inputs). Returns §3.9.3.1's line-family row's §4 key subset: lambda_obs_vac_aa / fwhm_obs_aa / ew_obs_aa / ew_signed_aa / ew_rest_aa / line_flux (emission) / depth (absorption) / the error keys and ew_err_terms' three keys / err_source{} / err_scope{} / engine_status / snr_res / upper_limit_3sigma / warnings[]. The velocity-family keys are always null + the slot reason (M-6, P3c). n_boot/budget_left: the C_BOOT_N_BUDGET shared pool's request-side interface (the assembly layer passes the remaining allowance; over budget falls back + CA-44③ + boot_budget_applied). sky_handling (U-31/F-86): 'mask' (the default, sky-emission segments removed) | 'subtract' (P3c's C_SKY_SIDE sidebands + the joint linear subtraction, automatically falling back to mask + CA-37 on failure; atmospheric absorption bands are always only masked, F-72①)."
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    if lam.size != flux.size or lam.size != sigma.size:
        raise LineError('E-14', 'lam/flux/sigma lengths are inconsistent')
    if profile not in _PROFILES:
        raise LineError('E-14', 'profile ∈ %s (the U-26 vocabulary)' % (_PROFILES,))
    # F-39's gate (P3b): voigt opens only when the instrument resolution is available — the whole catalog has no R (the r_source='none'
    # in-catalog status quo, M-4 unfinished) ⇒ the refusal stands, and widths can only be reported as observed widths (TXT-8/CA-08).
    if profile == 'voigt' and not r_resolution:
        raise LineError('E-14', "No instrument resolution R in the whole library (r_source='none', M-4 not completed): voigt is disabled (F-39/U-26), and the width can only be reported as the observed width (TXT-8/CA-08)", {'reason': 'voigt_disabled_no_r'})
    if sky_handling not in ('mask', 'subtract'):
        raise LineError('E-14', "sky_handling ∈ {'mask', 'subtract'}（U-31）")
    if not 0 <= int(baseline_order) <= 7:
        raise LineError('E-14', 'baseline_order ∈ [0, C_POLY_ORDER_MAX]')
    warnings = []
    win = select_window(lam, lam_center, line_kind, half_width=half_width,
                        mask_abs=mask_abs, mask_emis=mask_emis)
    sky_info = None
    if sky_handling == 'subtract':
        # F-86 (P3c, a true unlock: depends only on the C_MASK_EMIS_TABLE constant and the spectrum data itself, not on
        # M-6's line-table frames/f values): atmospheric absorption band segments are not on this path (always masked, F-72①).
        flux, win, sky_info = sky_subtract(lam, flux, sigma, win)
        if sky_info['reverted']:
            warnings.append(_warn(
                'CA-37', 'Sky-line subtraction did not take effect (the residual RMS did not drop below C_SKY_RESID_FLOOR=%.2f times its pre-subtraction value); automatically falling back to mask: this band is still treated as removed and must not be described as "subtracted" (F-86/CA-37)' % C_SKY_RESID_FLOOR,
                reason='sky_subtract_reverted'))
    widx = np.flatnonzero(_window_mask(lam, win))
    side_idx = _sideband_idx(lam, win)
    idx_fit = np.unique(np.concatenate([side_idx, widx]))
    base = baseline_fit(lam, flux, sigma, side_idx, idx_fit, int(baseline_order))
    warnings.extend(base.get('ca20', []))             # F-62③' order reduction CA-20 (reachable on both paths)
    dlam = _grad(lam)

    # F-68's gate: SNR_res < C_LINE_SNR_MIN ⇒ no fitting, reporting only a 3σ upper limit (CA-44④)
    sn = snr_res(win, lam, sigma, base, r_resolution)
    if sn['snr_res'] < C_LINE_SNR_MIN:
        terms0 = _ew_terms(win, lam, flux, sigma, base, dlam)
        # §3.9.3.1's "3σ_W, with σ_W the total term of F-41/F-96": in the nodetect case the sideband baseline has already
        # been fitted and the continuum term is available ⇒ the upper limit = 3·√(photon² + continuum²), no longer the
        # photon term alone (the P1 review fix). This branch does not enter the AR(1) whitening path, so F-55's inflation
        # does not apply (ρ's convention is estimated along with whitening on the detection path).
        cont0 = terms0['continuum']
        ul = 3.0 * math.sqrt(terms0['photon'] ** 2
                             + (cont0 ** 2 if cont0 is not None else 0.0))
        warnings.append(_warn(
            'CA-44', 'snr_res=%.2f < C_LINE_SNR_MIN=%s: no fitting; only the non-detection and the 3σ upper limit are reported (F-68); the uncertainty keys are set to null per §3.9.3.1' % (sn['snr_res'],
                                                          C_LINE_SNR_MIN),
            reason='snr_res_below_gate'))
        return _assemble_nodetect(win, sn, ul, base, warnings)

    axis = base['axis']
    x0, bounds, names, shape_fn, mult = _bounds_and_x0(
        win, base, lam, flux, sigma, idx_fit, profile, axis)
    n_par = _NPAR_OF[profile]
    n_comp = 2 if profile == 'gauss2' else 1
    if n_comp > C_MAX_COMPONENTS:                     # F-37: the component-count cap
        raise LineError('E-14', 'The number of profile components %d exceeds C_MAX_COMPONENTS=%s'
                        % (n_comp, C_MAX_COMPONENTS))
    rho, rho_warn = _errs.rho_lag1(flux[idx_fit])
    if rho_warn:
        warnings.append(rho_warn)
    L, cov_method = _cov_path(flux[idx_fit], rho)
    best, fun, nfev, optimality = _fit_joint(
        lam, flux, sigma, idx_fit, base, x0, bounds, win, shape_fn, n_comp,
        axis, L, n_par)
    theta = best.x.copy()
    chi2 = 2.0 * best.cost                            # F-93① (no loss=, D-15)
    dof = int(idx_fit.size) - theta.size
    if best.status == 0 or optimality > C_OPTIMALITY_MAX:   # F-91⑦ + CA-44①
        warnings.append(_warn('CA-44', 'The line fit did not converge (status=%d or optimality exceeded); the uncertainties cannot be interpreted as 1σ' % best.status))
    # The covariance (F-93: all-or-nothing; boundary-hit/strongly correlated ⇒ that parameter's σ null + CA-44②)
    sigma0, cov_reason = _cov_from_jac(best.jac, dof)
    if cov_reason == 'rank_deficient':                # The collapsed-difference-step rescue (same as S2)
        s2, r2 = _cov_from_jac(_ct._hybrid_jac(fun, theta), dof)
        if r2 is None:
            sigma0, cov_reason = s2, None
    infl = _infl(chi2, dof)
    if cov_method == 'diag_infl':
        infl *= _errs.corr_inflation(rho)             # F-92③' downgrade-path inflation
    if sigma0 is None:
        warnings.append(_warn('CA-44', 'The line-parameter covariance is untrustworthy overall (%s); all per-parameter σ are set to null' % cov_reason))
    sig_raw = np.sqrt(np.diag(sigma0)) if sigma0 is not None \
        else np.full(theta.size, np.nan)
    sig = sig_raw * infl
    for i, nm in enumerate(names):                    # F-93③ boundary-hit ⇒ σ null
        if best.active_mask[i] != 0:
            sig[i] = np.nan
            warnings.append(_warn('CA-44', 'Parameter %s hits a boundary and its σ is judged untrustworthy; the reported value is downgraded to an upper/lower-limit statement (F-93③)' % nm))
    for i in range(theta.size):                       # F-93③ strongly correlated ⇒ σ null
        for j in range(i + 1, theta.size):
            if sigma0 is not None and sig_raw[i] > 0 and sig_raw[j] > 0 \
                    and abs(sigma0[i, j] / (sig_raw[i] * sig_raw[j])) \
                    > C_DEGEN_RHO:
                sig[i] = sig[j] = np.nan
                warnings.append(_warn('CA-44', 'Parameters %s/%s are strongly correlated (|ρ|>%s); the σ are judged untrustworthy (F-93③)'
                                      % (names[i], names[j], C_DEGEN_RHO)))

    # Derived quantities (λ/FWHM: solved in u space then multiplied by λ back to Å, F-70; the observed width TXT-8)
    nc = base['order'] + 1
    b_ax = axis[1]
    u0_1, w_1 = float(theta[nc + 1]), float(theta[nc + 2])
    lam0 = float(_lam_of_u(u0_1, axis))
    if n_par == 4:                                    # voigt：FWHM_u=O-L(w,g)
        fwhm_obs = lam0 * (b_ax / 2.0) * _voigt_fwhm_u(w_1, float(theta[nc + 3]))
    else:
        fwhm_obs = lam0 * (b_ax / 2.0) * mult * w_1   # FWHM_obs = λ·FWHM_u
    lam_err = fwhm_err = None
    if sigma0 is not None and np.isfinite(sig[nc + 1]):
        lam_err = lam0 * (b_ax / 2.0) * float(sig[nc + 1])   # σ_λ = λ·σ_u
        g_fw = np.zeros(theta.size)
        if n_par == 4:                                # ∂FWHM_u/∂w, ∂/∂g (the O-L analytic form)
            dFw, dFg = _voigt_fwhm_u_grad(w_1, float(theta[nc + 3]))
            g_fw[nc + 2] = lam0 * (b_ax / 2.0) * dFw
            g_fw[nc + 3] = lam0 * (b_ax / 2.0) * dFg
        else:
            g_fw[nc + 1] = fwhm_obs * b_ax / 2.0      # ∂/∂u0 (λ's Jacobian)
            g_fw[nc + 2] = fwhm_obs / w_1
        fwhm_err = math.sqrt(max(float(g_fw @ sigma0 @ g_fw), 0.0)) * infl
    if fwhm_err is not None and not math.isfinite(fwhm_err):
        # F-93③' conduction (P2a): a non-finite delta_method propagation result ⇒ null + CA-44②,
        # NaN is never let out the door (_assemble's isfinite filter does not sign; this adds the guard + warning).
        fwhm_err = None
        warnings.append(_warn('CA-44', 'The chained propagation result of fwhm_obs_err_aa is non-finite (σ NaN); set to null (F-93③)',
                              reason='derived_err_nonfinite'))

    # The EW closed form's three terms (F-41/F-96); a missing baseline term ⇒ the bootstrap fallback, still missing ⇒ E-15's class d)
    terms = _ew_terms(win, lam, flux, sigma, base, dlam)
    # F-41/F-55: adjacent-pixel correlation ⇒ the closed form's photon and total terms multiply √((1+ρ)/(1−ρ)) (F-41
    # states plainly "inflate per F-55 when adjacent pixels are correlated"; the convention matches F-55: no inflation when ρ is
    # unestimable or ρ ≤ C_RHO_MIN. The bootstrap path already carries the whitening L's correlation structure and is not inflated twice.)
    rho_infl = _errs.corr_inflation(rho)
    ew_err_note = None
    if rho_infl > 1.0:
        ew_err_note = ('Adjacent-pixel correlation (rho_lag1=%.2f > C_RHO_MIN): the photon and total terms of the closed-form EW/line-flux uncertainties have been inflated by ×%.3f per F-55 (F-41/F-55); the whitened replicates of the err_source=bootstrap branch carry their own correlation structure and are not inflated a second time' % (rho, rho_infl))
    cap = C_BOOT_N_BUDGET if budget_left is None else int(budget_left)
    want_boot = min(int(n_boot), C_BOOT_N, max(cap, 0))
    boot, n_boot_used, seed = None, 0, None
    if not terms['baseline_ok']:
        if want_boot < 2:
            raise LineError('E-15', 'The EW uncertainty lacks the continuum/baseline terms and bootstrap is unavailable (covariance null or budget exhausted) — the d) case of F-94③/F-96⑥',
                            {'reason': 'ew_err_baseline_term_missing'})
        seed = _resolve_seed(spec_hash, err_seed)
        boot = _bootstrap(win, lam, flux, sigma, idx_fit, base, theta,
                          shape_fn, n_comp, axis, L, want_boot, seed, bounds,
                          n_par)
        n_boot_used = boot['n_used']
        warnings.append(_warn('CA-44', 'The closed-form covariance is unavailable: the EW uncertainty falls back to bootstrap quantiles (F-95②/F-93③), err_source=bootstrap',
                              reason='closed_fallback_bootstrap'))
    elif want_boot >= 2:
        seed = _resolve_seed(spec_hash, err_seed)
        boot = _bootstrap(win, lam, flux, sigma, idx_fit, base, theta,
                          shape_fn, n_comp, axis, L, want_boot, seed, bounds,
                          n_par)
        n_boot_used = boot['n_used']
        if want_boot < int(n_boot):                   # F-95③: over budget falls back + CA-44③
            warnings.append(_warn('CA-44', 'The bootstrap requested %d evaluations, exceeding the shared-pool limit %d (C_BOOT_N/C_BOOT_N_BUDGET); falling back to %d'
                                  % (int(n_boot), want_boot, want_boot),
                                  reason='boot_budget'))

    ew_err = terms['continuum']
    ew_err_src = 'closed_form'
    ew_boot_lo = ew_boot_hi = None
    if boot is not None and boot['ew'].size >= 2:
        ew_boot_lo = float(np.percentile(boot['ew'], 16))
        ew_boot_hi = float(np.percentile(boot['ew'], 84))
    if terms['baseline_ok']:
        # F-55's inflation multiplies on the total term (the photon original value enters the sum of squares, with rho_infl multiplied at the outer layer —
        # the echoed terms['photon'] is inflated in sync before _assemble, see below)
        ew_err = rho_infl * math.sqrt(terms['photon'] ** 2
                                      + terms['continuum'] ** 2)
        # F-96③: coherent/continuum > 3× ⇒ CA-44⑤ (order/Δλ/W into the note, TXT-23)
        if terms['continuum'] and terms['continuum_coherent'] is not None \
                and terms['continuum_coherent'] > 3.0 * terms['continuum']:
            warnings.append(_warn(
                'CA-44', 'ew_err_terms.continuum_coherent/continuum = %.1f > 3: the baseline order %d or the window width (Δλ=%.1f Å, W=%.2f Å) dominates the overall placement term; the behavior is kept and documented (F-96③④/TXT-23); changing the formula or shrinking the window to eliminate it is forbidden'
                % (terms['continuum_coherent'] / terms['continuum'],
                   base['order'], terms['dl_tot'], terms['W_signed'])))
    elif boot is not None and boot['ew'].size >= 2:
        ew_err = 0.5 * (ew_boot_hi - ew_boot_lo)
        ew_err_src = 'bootstrap'
    if terms['baseline_ok'] and boot is not None and boot['ew'].size >= 2:
        msg = _closed_vs_boot(ew_err, ew_boot_lo, ew_boot_hi)
        if msg:                                       # F-96⑦: list both (T-65)
            warnings.append(_warn('CA-44', msg, reason='closed_vs_bootstrap'))

    W_signed = terms['W_signed']
    x_z = 1.0 + float(z or 0.0)
    is_em = line_kind == 'emission'
    # line_flux (emission, additive baseline) / depth (absorption, ratio type) — F-67's mutually exclusive empties
    line_flux = line_flux_err = None
    lf_terms = None
    depth = d_lo = d_hi = None
    depth_src = 'none'
    if is_em:
        lf_terms = _flux_terms(win, lam, flux, sigma, base, dlam)
        line_flux = lf_terms['line_flux']
        if terms['baseline_ok']:
            line_flux_err = rho_infl * math.sqrt(lf_terms['photon'] ** 2
                                                 + lf_terms['continuum'] ** 2)
        elif boot is not None and boot['line_flux'].size >= 2:
            line_flux_err = 0.5 * (float(np.percentile(boot['line_flux'], 84))
                                   - float(np.percentile(boot['line_flux'], 16)))
    else:
        depth = _depth_of(theta, base, shape_fn, n_comp, n_par)
        if sigma0 is not None:
            g_d = _depth_grad(theta, base, shape_fn, n_comp, n_par)
            s_d = math.sqrt(max(float(g_d @ sigma0 @ g_d), 0.0)) * infl
            # F-93③' conduction (P2a): a non-finite propagation result (σ NaN) ⇒ treated as unavailable, falling
            # into the depth_src=='none' branch below, set to null + CA-44②; NaN is never let out the door.
            if math.isfinite(s_d) and (s_d > C_REL_NONLIN * abs(depth)
                                       or depth == 0):
                # F-95②: the ratio type's super-linearity criterion ⇒ the bootstrap's 16/84 quantiles (symmetric forbidden)
                if boot is not None and boot['depth'].size >= 2:
                    depth_src = 'bootstrap'
                    d_lo = float(depth - np.percentile(boot['depth'], 16))
                    d_hi = float(np.percentile(boot['depth'], 84) - depth)
            elif math.isfinite(s_d):
                depth_src = 'delta_method'
                d_lo = d_hi = s_d
        if depth_src == 'none':
            warnings.append(_warn('CA-44', 'The depth uncertainty cannot be interpreted as 1σ (covariance null, propagation result non-finite, or bootstrap unavailable, F-95②/F-93③)',
                                  reason='depth_err_unavailable'))
    boot_budget_applied = any(w.get('reason') == 'boot_budget'
                              for w in warnings)
    if rho_infl > 1.0:                                # The echo convention is inflated in sync with the total term
        terms['photon'] = terms['photon'] * rho_infl
        if lf_terms is not None:
            lf_terms['photon'] = lf_terms['photon'] * rho_infl
    res = _assemble(win, sn, base, profile, names, theta, sig, sig_raw, infl,
                    chi2, dof, best, nfev, optimality, cov_method, rho,
                    terms, ew_err, ew_err_src, ew_boot_lo, ew_boot_hi,
                    n_boot_used, seed, lam0, lam_err, fwhm_obs, fwhm_err,
                    W_signed, x_z, line_flux, line_flux_err, lf_terms,
                    depth, d_lo, d_hi, depth_src, boot_budget_applied,
                    warnings)
    if ew_err_note is not None:
        # F-55's inflation noted in writing (TXT-23: the error-computation convention is discernible)
        res['ew_err_note'] = ew_err_note
    # F-95①: voigt's depth error gradient goes through finite differences (the analytic form unavailable), echoing the delta convention;
    # F-86: the sky-subtraction info block (None forever on the mask path; the bookkeeping container does not affect the numeric keys).
    res['depth_err_delta'] = 'fd' if n_par == 4 else 'analytic'
    res['sky_subtract'] = sky_info
    return res


# pylint: disable=too-many-arguments,too-many-locals,too-many-branches
def _assemble(win, sn, base, profile, names, theta, sig, sig_raw, infl, chi2,
              dof, best, nfev, optimality, cov_method, rho, terms, ew_err,
              ew_err_src, ew_boot_lo, ew_boot_hi, n_boot_used, seed, lam0,
              lam_err, fwhm_obs, fwhm_err, W_signed, x_z, line_flux,
              line_flux_err, lf_terms, depth, d_lo, d_hi, depth_src,
              boot_budget_applied, warnings):
    '§4 line-table key assembly (F-94: value keys and error keys appear in the same batch; F-67 mutually exclusive empties).'
    is_em = win['line_kind'] == 'emission'
    ew_obs = abs(W_signed)
    err_source = {
        'lambda_obs_vac_aa': 'covariance' if lam_err is not None else 'none',
        'fwhm_obs_aa': ('covariance' if fwhm_err is not None
                        and math.isfinite(fwhm_err) else 'none'),
        'ew_obs_aa': ew_err_src if ew_err is not None else 'none',
        'ew_signed_aa': ew_err_src if ew_err is not None else 'none',
        'ew_rest_aa': ew_err_src if ew_err is not None else 'none',
        'line_flux': ('bootstrap' if is_em and line_flux_err is not None
                      and ew_err_src == 'bootstrap'
                      else 'closed_form' if is_em and line_flux_err is not None
                      else 'none'),
        'depth': depth_src,
        'upper_limit_3sigma': 'count', 'snr_res': 'count',
        'n_win_pix': 'count', 'snr_def': 'metadata',
    }
    ew_err_terms = {'photon': terms['photon'],
                    'continuum': terms['continuum'],
                    'continuum_coherent': terms['continuum_coherent']}
    return {
        'detected': True,
        'line_kind': win['line_kind'], 'profile': profile,
        'lambda_center_input_aa': win['center'],
        'lambda_obs_vac_aa': lam0, 'lambda_err_aa': lam_err,
        'fwhm_obs_aa': fwhm_obs,
        'fwhm_obs_err_aa': (fwhm_err if fwhm_err is not None
                            and math.isfinite(fwhm_err) else None),
        'fwhm_intr_aa': None, 'vel_fwhm_kms': None, 'vel_shift_kms': None,
        'z_fit': None, 'velocity_family_note': _VEL_SLOT, 'width_note': _TXT8,
        'ew_obs_aa': ew_obs, 'ew_signed_aa': W_signed,
        'ew_rest_aa': W_signed / x_z,
        'ew_rest_err_aa': None if ew_err is None else ew_err / x_z,
        'ew_err_aa': ew_err, 'ew_err_form': 'two_term',
        'ew_err_terms': ew_err_terms,
        'ew_boot_lo_aa': ew_boot_lo, 'ew_boot_hi_aa': ew_boot_hi,
        'line_flux': line_flux if is_em else None,      # F-67: absorption always null
        'line_flux_err': line_flux_err if is_em else None,
        'line_flux_err_terms': None if not is_em else {
            'photon': lf_terms['photon'], 'continuum': lf_terms['continuum'],
            'continuum_coherent': lf_terms['continuum_coherent']},
        'depth': None if is_em else depth,              # F-67: emission always null
        'depth_err_lo': None if is_em else d_lo,
        'depth_err_hi': None if is_em else d_hi,
        'err_source': err_source,
        'err_scope': {k: 'stat' for k in err_source},
        'err_semantics': 'lower_bound',
        'baseline': {'order': base['order'], 'cond_2': base['cond_2'],
                     'poly_basis': base['poly_basis'], 'n_clip': base['n_clip'],
                     'axis': base['axis']},
        'n_win_pix': terms['n_win'], 'snr_res': sn['snr_res'],
        'n_pix_per_res': sn['n_pix_per_res'], 'snr_def': sn['snr_def'],
        'chi2': chi2, 'dof': dof, 'infl': infl,
        'engine': ENGINE,
        'engine_status': {'scipy_version': scipy.__version__, 'x_scale': 'jac',
                          'diff_step': C_DIFF_STEP, 'nfev': nfev,
                          'njev': int(best.njev), 'optimality': optimality,
                          'status': int(best.status),
                          'active_mask': [int(a) for a in best.active_mask],
                          'n_starts': 1},
        'cov_method': cov_method, 'rho_used': rho,
        'err_seed': seed, 'n_boot': n_boot_used,
        'rng_algo': 'pcg64' if n_boot_used else None,
        'boot_budget_applied': boot_budget_applied,
        'excluded_segments': win['excluded'],
        'params': {n: float(v) for n, v in zip(names, theta)},
        'sigma_theta': {n: (None if not np.isfinite(v) else float(v))
                        for n, v in zip(names, sig)},
        'sigma_theta_raw': {n: (None if not np.isfinite(v) else float(v))
                            for n, v in zip(names, sig_raw)},
        'warnings': warnings,
    }


def _assemble_nodetect(win, sn, upper_limit, base, warnings):
    "F-68's non-detection branch: no fitting; error keys null + CA-44④; upper limits go through the count's pairing-free rows."
    return {
        'detected': False, 'line_kind': win['line_kind'],
        'lambda_center_input_aa': win['center'],
        'lambda_obs_vac_aa': None, 'lambda_err_aa': None,
        'fwhm_obs_aa': None, 'fwhm_obs_err_aa': None,
        'fwhm_intr_aa': None, 'vel_fwhm_kms': None, 'vel_shift_kms': None,
        'z_fit': None, 'velocity_family_note': _VEL_SLOT, 'width_note': _TXT8,
        'ew_obs_aa': None, 'ew_signed_aa': None, 'ew_rest_aa': None,
        'ew_rest_err_aa': None, 'ew_err_aa': None, 'ew_err_form': 'two_term',
        'ew_err_terms': {'photon': None, 'continuum': None,
                         'continuum_coherent': None},
        'ew_boot_lo_aa': None, 'ew_boot_hi_aa': None,
        'line_flux': None, 'line_flux_err': None, 'line_flux_err_terms': None,
        'depth': None, 'depth_err_lo': None, 'depth_err_hi': None,
        'upper_limit_3sigma': float(upper_limit),
        'err_source': {'upper_limit_3sigma': 'count', 'snr_res': 'count',
                       'n_win_pix': 'count', 'snr_def': 'metadata',
                       'ew_obs_aa': 'none', 'line_flux': 'none',
                       'depth': 'none', 'lambda_obs_vac_aa': 'none',
                       'fwhm_obs_aa': 'none'},
        'err_scope': {k: 'stat' for k in ('ew_obs_aa', 'line_flux', 'depth')},
        'null_reason': ('snr_res=%.2f < C_LINE_SNR_MIN=%s: not detected; only the 3σ upper limit is reported (F-68/CA-44④)' % (sn['snr_res'], C_LINE_SNR_MIN)),
        'baseline': {'order': base['order'], 'cond_2': base['cond_2'],
                     'poly_basis': base['poly_basis'], 'n_clip': base['n_clip']},
        'snr_res': sn['snr_res'], 'n_pix_per_res': sn['n_pix_per_res'],
        'snr_def': sn['snr_def'], 'excluded_segments': win['excluded'],
        'engine': None, 'engine_status': None, 'warnings': warnings,
    }


# 9. The curve of growth (F-71: N in the linear domain; saturation ⇒ a lower limit + CA-27)

def growth_curve(lines, boot_ews=None):
    "F-71's column density (the linear growth domain): N = 1.1296e17·W[mÅ]/(λ0²·f) (the coefficient derived in place, see the N_COEF_CGS note; outputting derived quantities like velocity structure/metallicity is forbidden). lines: [{species, lambda0_rest_aa, f_osc, ew_obs_aa, ew_err_aa}] (EW in Å ⇒ mÅ=Å×1e3; a missing f ⇒ that line reports only EW, with the note giving the written reason). The saturation criterion (CA-27): the same ion's multiple lines' N mutual difference (max−min)/min > C_COG_TOL_RATIO ⇒ column_density=null, column_density_lower_bound=min N, the σ keys null, raising CA-27. In the linear domain σ_N/N = σ_W/W (delta_method); when boot_ews is given (bootstrap EW replicas, products of F-95③' same budget pool) ⇒ N's interval takes the bootstrap 16/84 quantiles (symmetric forbidden in the curved segment), with err_source='bootstrap'."
    from .constants import C_COG_TOL_RATIO
    per_line, warnings = [], []
    for ln in lines:
        f_osc = ln.get('f_osc')
        row = {'species': ln.get('species'),
               'lambda0_rest_aa': ln.get('lambda0_rest_aa'),
               'f_oscillator': f_osc, 'ew_obs_aa': ln.get('ew_obs_aa'),
               'column_density': None, 'sigma_n': None, 'note': None}
        if f_osc is None:
            row['note'] = 'No oscillator strengths in the library; only the EW is reported (F-71)'
            per_line.append(row)
            continue
        lam0 = float(ln['lambda0_rest_aa'])
        ew_v = ln.get('ew_obs_aa')
        # The EW=0/negative/non-finite guard (the P2 review): W=0 ⇒ N=0, which would carry 0 into the multi-line family —
        # the saturation criterion (max−min)/min divides by zero, as does the inverse variance 1/σ_N². That line does not enter the column-density family,
        # reporting only the EW with a written reason (F-94③'s none semantics: not 0, no passing off).
        if ew_v is None or not math.isfinite(float(ew_v)) \
                or not float(ew_v) > 0:
            row['note'] = 'The EW is non-positive or non-finite (not detected); it does not enter the column-density family (F-71)'
            per_line.append(row)
            continue
        n = N_COEF_CGS * float(ew_v) * 1e3 / (lam0 ** 2 * float(f_osc))
        s_rel = (float(ln['ew_err_aa']) / float(ln['ew_obs_aa'])
                 if ln.get('ew_err_aa') and ln.get('ew_obs_aa') else None)
        row['column_density'] = n
        row['sigma_n'] = None if s_rel is None else n * s_rel
        per_line.append(row)
    ns = [r['column_density'] for r in per_line
          if r['column_density'] is not None]
    out = {'per_line': per_line, 'column_density': None,
           'column_density_err': None, 'column_density_lower_bound': None,
           'saturated': False, 'err_source': 'none', 'err_scope': 'stat',
           'warnings': warnings, 'ca27': None}
    if not ns:
        return out
    if len(ns) >= 2 and (max(ns) - min(ns)) / min(ns) > C_COG_TOL_RATIO:
        out['saturated'] = True
        out['column_density_lower_bound'] = min(ns)
        msg = ('The column densities from multiple lines of the same ion differ by %.2f > C_COG_TOL_RATIO=%s: the curve of growth is saturated; column_density can only serve as a lower limit, and the σ keys are set to null (F-71/CA-27)'
               % ((max(ns) - min(ns)) / min(ns), C_COG_TOL_RATIO))
        out['ca27'] = msg
        warnings.append(_warn('CA-27', msg))
        return out
    w = [r for r in per_line if r['column_density'] is not None]
    if not all(r['sigma_n'] and r['sigma_n'] > 0 for r in w):
        out['column_density'] = float(np.mean(ns))    # σ missing ⇒ an equal-weight mean, with no σ established
        out['err_source'] = 'none'
        return out
    iv = [1.0 / r['sigma_n'] ** 2 for r in w]
    vals = np.array([r['column_density'] for r in w])
    out['column_density'] = float(np.sum(vals * iv) / sum(iv))   # The inverse-variance combination
    out['column_density_err'] = math.sqrt(1.0 / sum(iv))
    out['err_source'] = 'delta_method'
    if boot_ews is not None:                          # The curved segment: bootstrap quantiles (asymmetric)
        nb = [N_COEF_CGS * np.asarray(b) * 1e3
              / (float(r['lambda0_rest_aa']) ** 2 * float(r['f_oscillator']))
              for r, b in zip(w, boot_ews)
              if b is not None and r['f_oscillator']]
        if nb:
            lo = float(min(np.percentile(x, 16) for x in nb))
            hi = float(max(np.percentile(x, 84) for x in nb))
            out['column_density_err_lo'] = max(out['column_density'] - lo, 0.0)
            out['column_density_err_hi'] = max(hi - out['column_density'], 0.0)
            out['err_source'] = 'bootstrap'
    return out
