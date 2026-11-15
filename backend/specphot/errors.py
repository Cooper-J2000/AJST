"specphot S1-e: the three-way error decomposition (σ_stat / σ_cal / σ_resp) and proxy errors (02 §3.5). Discipline: - The three components are output in separate columns; synthesizing a single total error into the database is forbidden (F-21); not_in_budget contains at least wavecal / aperture / flux_calibration / sky_subtraction (F-58). - The second-difference proxy must multiply the consistency factor (F-54): σ_px = C_SCALE_2ND_DIFF·median|2F_i − F_{i−j} − F_{i+j}|, with j = C_SIGMA_STRIDE = 2 (the DER_SNR original setting as restated by L-46 Eq.(1)); omitting the factor runs ~65% high (T-34). The mad_window branch must multiply C_MAD_SCALE; C_MAD_WIN is used only by that branch. - AR(1) inflation (F-55): with r > C_RHO_MIN the integration σ multiplies √((1+r)/(1−r)) and rho_lag1 with corr_infl are echoed; an unestimable r (fewer than 30 points) raises CA-21, never defaulting to r=0. - The order discipline (F-97①②): the proxy σ is de-biased by k_proxy(ρ, j) first (fixing the estimator itself), then enters F-55's integration inflation (fixing the propagation); the two factors never substitute for each other, nor is only one used. - σ_cal's cancellation rule (F-56): participating bands' delta_m variance multiplies (1 − h_i); non-participating ones add (2.5/ln10 · σ_κ/κ*)². One factor for all bands is forbidden. - σ_resp is a lower bound (F-57): default = the difference between the photon and energy weightings (resp_method='lower_bound')."
import math

import numpy as np

from .constants import (C_SCALE_2ND_DIFF, C_MAD_SCALE, C_MAD_WIN,
                        C_RHO_MIN, C_SIGMA_STRIDE)

MAG_PER_LN_FLUX = 2.5 / math.log(10.0)   # σ_m = MAG_PER_LN_FLUX · σ_f/f
NOT_IN_BUDGET = ['wavecal', 'aperture', 'flux_calibration',
                 'sky_subtraction']       # F-58's lower-bound set


def _warn(code, message):
    return {'code': code, 'message': message}


def usable_err_column(flux_err):
    'F-23: an all-zero / all-NaN / unparseable error column ⇒ treated as missing (proxy + CA-06).'
    if flux_err is None:
        return False
    e = np.asarray(flux_err, dtype=float)
    return bool(np.any(np.isfinite(e) & (e > 0.0)))


# σ_stat: the proxy per-pixel σ and its propagation

def sigma_second_diff(flux, j=C_SIGMA_STRIDE):
    "F-54's default branch (sigma_method='second_diff'). Fewer than 2j+1 points ⇒ None (the assembly layer raises CA-06)."
    f = np.asarray(flux, dtype=float)
    if f.size < 2 * j + 1:
        return None
    d = np.abs(2.0 * f[j:-j] - f[:-2 * j] - f[2 * j:])
    return float(C_SCALE_2ND_DIFF * np.median(d))


def sigma_second_diff_dual(flux):
    "F-97⑤'s dual-j cross-check: compute both σ̂ at j=1 and j=C_SIGMA_STRIDE from the same spectrum (raw estimates). Returns {'j1': …, 'j2': …}; when a j lacks enough points ⇒ that key is None, and the assembly layer sets the response's dual-j key to null (no passing off, TXT-23). Taking the larger one and the consistency verdict are decided at the assembly layer by |ρ| against C_RHO_MIN."
    return {'j1': sigma_second_diff(flux, j=1),
            'j2': sigma_second_diff(flux, j=C_SIGMA_STRIDE)}


def k_proxy(rho, j=C_SIGMA_STRIDE):
    "F-97①'s de-biasing factor: k_proxy(ρ,j) = √((6 − 8ρ^j + 2ρ^(2j))/6). The variance of the kernel [1,−2,1] applied to three points spaced j pixels apart with AR(1) coefficient ρ is σ²(6 − 8ρ^j + 2ρ^(2j)) (expanded in place: Σa_k² = 6, and the pairwise covariance terms 2[−2ρ^j − 2ρ^j + ρ^(2j)]). Treating σ̂ directly as the per-pixel σ is systematically too small; divide by this factor first to de-bias: σ_px = σ̂ / k_proxy(ρ, j_used). Anchors (the body of F-97①): k_proxy(0.5,1)=0.6455, k_proxy(0.5,2)=0.8292, k_proxy(0.9,1)=0.2646 (pinned by module-level asserts to 1e-3). When ρ cannot be estimated (None) ⇒ return 1.0 (no de-biasing, and no pretending it happened)."
    if rho is None:
        return 1.0
    return math.sqrt((6.0 - 8.0 * rho ** j + 2.0 * rho ** (2 * j)) / 6.0)


# F-97①' three in-text numeric anchors (tolerance 1e-3, guarding against slips that flip a formula's direction)
assert abs(k_proxy(0.5, 1) - 0.6455) < 1e-3
assert abs(k_proxy(0.5, 2) - 0.8292) < 1e-3
assert abs(k_proxy(0.9, 1) - 0.2646) < 1e-3


def sigma_mad_window(flux, win=C_MAD_WIN):
    "F-54's alternative branch (sigma_method='mad_window'): MAD of sliding-window residuals × C_MAD_SCALE. The residual = F − the window's **mean** (not the median): a normal minus the window mean is still normal, so MAD consistency holds, and the measured recovery bias is −0.7% (within T-34's 1% tolerance); subtracting the window median pushes the residual distribution away from normal (the median chases central samples), with a measured bias of −2.3% over tolerance, so it is not used."
    f = np.asarray(flux, dtype=float)
    win = int(win)
    if f.size < win or win < 3:
        return None
    half = win // 2
    windows = np.lib.stride_tricks.sliding_window_view(f, win)
    resid = f[half:f.size - (win - 1 - half)] - np.mean(windows, axis=1)
    return float(C_MAD_SCALE * np.median(np.abs(resid - np.median(resid))))


def rho_lag1(flux):
    "F-55's lag-1 autocorrelation estimate → (rho, warning). Estimator: the lag-1 correlation ρ_d of first differences; under AR(1), ρ_d = −(1−r)/2 ⇒ r = 1 + 2ρ_d (differencing also removes the slowly varying continuum trend; F-97's de-biasing and dual-j reporting refine with the preprocessed slice). Fewer than 30 points ⇒ (None, CA-21): defaulting to r=0 and passing silently is not allowed (T-35)."
    f = np.asarray(flux, dtype=float)
    if f.size < 30:
        return None, _warn('CA-21', 'Fewer than 30 points: the adjacent-pixel correlation cannot be estimated and no AR(1) inflation was applied (this does not mean r=0)')
    d = np.diff(f)
    if float(np.std(d[:-1])) == 0.0 or float(np.std(d[1:])) == 0.0:
        return 0.0, None
    rho_d = float(np.corrcoef(d[:-1], d[1:])[0, 1])
    return max(min(1.0 + 2.0 * rho_d, 0.999), -0.999), None


def corr_inflation(rho):
    'F-55: r > C_RHO_MIN ⇒ √((1+r)/(1−r)); otherwise 1.0 (no inflation when r=None).'
    if rho is None or rho <= C_RHO_MIN:
        return 1.0
    return math.sqrt((1.0 + rho) / (1.0 - rho))


def propagate_band_sigma(weights_val, sigma_px, rho=None):
    "Per-pixel σ (independence assumption) propagated to ⟨Fν⟩ through the integration weights, then inflated by F-55's AR(1) factor. weights_val = response.band_integrals' ∂⟨Fν⟩/∂F_p; sigma_px is a scalar or an array of the same length as the weights. Returns (σ_flux, corr_infl)."
    w = np.asarray(weights_val, dtype=float)
    s = np.broadcast_to(np.asarray(sigma_px, dtype=float), w.shape)
    infl = corr_inflation(rho)
    return float(np.sqrt(np.sum((w * s) ** 2))) * infl, infl


def cov_syn(weights_list, sigma_px):
    "F-50: band covariance C_syn,ij = Σ_p (∂f_i/∂F_p)(∂f_j/∂F_p) σ_p² (shared pixels ⇒ non-diagonal). weights_list = [(weights_idx, weights_val), …] (response.band_integrals' sparse weights)."
    n = len(weights_list)
    C = np.zeros((n, n), dtype=float)
    w_maps = [dict(zip(np.asarray(idx, dtype=int).tolist(),
                       np.asarray(val, dtype=float).tolist()))
              for idx, val in weights_list]
    s = np.asarray(sigma_px, dtype=float)
    for i in range(n):
        for j in range(i, n):
            shared = w_maps[i].keys() & w_maps[j].keys()
            acc = 0.0
            for p in shared:
                sp = s if s.ndim == 0 else s[p]
                acc += w_maps[i][p] * w_maps[j][p] * sp * sp
            C[i, j] = C[j, i] = acc
    return C


def mag_err_from_flux(flux, sigma_flux):
    'σ_m = (2.5/ln10)·σ_f/f (linear propagation, closed form).'
    return MAG_PER_LN_FLUX * float(sigma_flux) / float(flux)


# σ_cal: anchored's cancellation/propagation rules (F-56)

def delta_m_var_anchored(var_in, leverage_h):
    'Bands taking part in anchoring: the delta_m variance = var_in · (1 − h_i) (leverage shrinkage, 0<h_i<1).'
    return float(var_in) * (1.0 - float(leverage_h))


def mag_err_cal_nonparticipant(sigma_kappa, kappa):
    'Bands not taking part in anchoring: mag_err_cal = (2.5/ln10)·σ_κ/κ* (fully correlated, does not cancel).'
    return MAG_PER_LN_FLUX * float(sigma_kappa) / float(kappa)


# σ_resp: the lower bound of the response-convention systematic error (F-57)

def sigma_resp_lower_bound(mag_photon, mag_energy):
    "resp_method='lower_bound': the absolute value of the difference between the photon and energy weightings (a lower bound, not an interval)."
    return abs(float(mag_photon) - float(mag_energy))
