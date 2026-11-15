'specphot.diagnostics — the diagnostics enhancement (02b §3.12, U-44\'s switch group, all off by default). P2c lands the S1/S2 side\'s first three: beta_matrix (F-82) / resp_perturb (F-83) / anchor_reinsert (F-84). The last three (z_from_lines / frame_probe / sky_subtract, F-81/F-85/F-86) belong to P3c, refused by photometry.py with 501 phase=\'P3c\' when requested (E-15 + a tooltip pointing to the phase, A-3); this file contains none of their implementation. The shared discipline (02b §3.12\'s head + F-105①\' same family): ① one explicit switch per item; when off, this module **never enters any computation path** ⇒ the response is byte-identical to not containing this implementation (T-48①; diagnostics{} always present, an empty object when disabled, outside the comparison domain). ② Output always goes into the diagnostics{} sub-object, never into the main result table\'s required columns; the resp_method / m_syn_local columns are §4.3\'s appended column slots (always present, lower_bound / null when disabled). ③ Computation cost is capped by ST-9/ST-10: resp_perturb downscales and echoes perturb_n when hitting the cap (Q-27), rather than timing out. Implementation conventions (discretion where the spec does not pin items, registered in P2c\'s closing report): - F-82\' β_ij convention: the two evaluations of the numerator "(f_i/f_j)_2 / (…)_1" = the same band pair computed once with the **measured** anchor color and once with the **synthetic** color ("compute with the synthetic and the measured each"); a cell forms only when each branch\'s |Δt| ≤ dt_tol_eff (F-61\' effective tolerance, against the spectrum\'s epoch); β_ij = (ΔC_obs − ΔC_syn) / log10(ν_i/ν_j), with the cell\'s dt_d = |mjd_i − mjd_j| (the two anchors\' epoch difference, each side already within tolerance). Pure power law + no contamination ⇒ all cells β≈0; an outlier anchor ⇒ that cell\'s |β| exceeds 3σ_β. - F-82\' σ_β: delta_method, Var(ΔC) = δm_err_i² + δm_err_j² + resp_i² + resp_j² + cross, with cross tiered by whether the two rows take part in the anchored GLS (the first-order exact form of the error mapping table\'s "−2Cov for the same band pair", diagonal C, Monte-Carlo measured): both rows participate ⇒ +2·Var(κ)_mag (GLS residuals are anti-correlated, Cov(dm_i,dm_j) = −Var(κ)_mag; the correction direction is to inflate σ_β — a participating row\'s delta_m_err² = var_in·(1−h_i) is already shrunk per F-56 and excludes Var(κ)_mag); exactly one row participating ⇒ 0 (the non-participating row\'s κ* error cancels exactly against the participating row\'s post-GLS-absorbed residual component, Cov = 0); neither row participates ⇒ −2·Var(κ)_mag (each row\'s delta_m_err contains +Var(κ)_mag (F-56\' non-participating branch), Cov = +Var(κ)_mag, and −2 cancels exactly). Var(κ)_mag = (2.5/ln10·σ_κ/κ*)², 0 when not anchored. - F-82\' color_err_cal (§3.9.3.1\'s color row): the same κ*\'s calibration offset cancels **exactly** in a color (the two rows\' difference) ⇒ when both rows\' mag_err_cal are present (anchored), the cell value = 0.0 (a closed-form result, never a missing-value stand-in; §3.9.3.1 states plainly that the two single-band σ must never be quadratured directly — under full correlation, same-direction offsets should cancel, not add); when either row\'s mag_err_cal = null (σ_cal unevaluable: not anchored/model etc.) ⇒ null, with TXT-23\'s written reason into the block note. The resp term still enters color_err_stat (F-82 states it plainly). - F-83\' smoothing scale σ_lnl = that band\'s passband\'s own √Var_p(ln λ) (F-2\'s definition, band_integrals\' echoed sigma2_lnl), i.e. the perturbation\'s correlation length in ln λ is the passband\'s own width ⇒ a low-frequency multiplicative shape error; the amplitude is normalized per C_SHAPE_PERT_EPS (the in-support RMS). - F-83\' random stream: the default_rng seed derived from (spec_hash, band, group number) ⇒ the same input is byte-for-byte reproducible (the F-93⑤ family; the seed-derivation formula registered in docs/TECHNICAL.md). - F-84\' local correction = L-5\'s "construct S·10^{0.4m} from the measured flux, then convolve": within that band\'s support multiply the constant a_i = g_i/(κ*·f_i) (the residual g_i − κ*f_i inserted exactly as a whole by the integral\'s linearity), recompute the passband integral for m_syn_local ⇒ the integral is linear ⇒ m_syn_local = AB(g_i) (its ≈0 difference from the measurement is a constructive conclusion, echoed as the pathway self-check delta_m_local); the diagnostic value lies in the difference between m_syn_local (≡ locally optimal) and the main mag column (a single global κ*) exposing individual bands\' systematic drift.'
import math
import time
import zlib

import numpy as np

from .constants import C_SHAPE_PERT_EPS, C_SHAPE_PERT_P
from .response import ab_mag_from_fnu, band_integrals
from .reader import SpecLoadError

# The response group budget: the perturbation-group loop reserves this many seconds before ST-5's light-tier hard timeout
# (C_ENDPOINT_TIMEOUT_S) for assembly and the return trip; on hitting the cap it stops and echoes the actual group count (Q-27's downscaling, no timeout). Spec §7
# gives no such reserve ⇒ the implementation supplies and registers the name (a missing value is a registration obligation).
_C_SHAPE_PERT_RESERVE_S = 0.25

_DIAG_ONLY = ("This matrix/column is only for discovering inconsistencies (causal_use='diagnostic_only'): it uses synthetic photometry, whose systematic color-offset term (F-17) and the σ_resp floor would contaminate the grid values; it must not be reported as a physical β (standing disclaimer of F-82/F-84)")


def _beta_note():
    return _DIAG_ONLY


# F-83's resp_perturb: passband-shape perturbations ⇒ a real σ_resp

def _smooth_lnlnoise(cl, t, sigma_lnl, rng, eps=C_SHAPE_PERT_EPS):
    "A low-frequency multiplicative shape perturbation δ on a set of ln λ: white noise → Gaussian-kernel smoothing with σ_lnl → RMS within the support normalized to C_SHAPE_PERT_EPS. Returns a δ array of the same length as cl (used by T' = T·(1+δ))."
    x = np.log(np.asarray(cl, dtype=float))
    z = rng.standard_normal(x.size)
    dx = float(np.median(np.diff(x))) if x.size > 1 else 1e-3
    s = max(float(sigma_lnl), dx, 1e-3)
    # The Gaussian kernel radius takes 3σ (in nodes, tails truncated); a kernel longer than half the curve's node count ⇒ low frequency cannot be
    # discussed, degrading to unsmoothed white noise (amplitude-normalized as usual; very short curves' convention is covered by T-49's magnitude asserts)
    half = min(max(1, int(math.ceil(3.0 * s / max(dx, 1e-6)))),
               max((x.size - 1) // 2, 0))
    if half < 1:
        d = z
    else:
        k = np.exp(-0.5 * (np.arange(-half, half + 1) * (dx / s)) ** 2)
        k /= k.sum()
        d = np.convolve(z, k, mode='same')
    sup = np.asarray(t, dtype=float) > 0.0
    rms = float(np.sqrt(np.mean(d[sup] ** 2))) if sup.any() \
        else float(np.sqrt(np.mean(d ** 2)))
    if rms <= 0.0:
        return np.zeros_like(d)
    return d * (eps / rms)


def resp_perturb(lam, flux, band_defs, bands, *, weighting, mask_ranges,
                 sigma_lnl, seed_base, deadline, p_req=C_SHAPE_PERT_P):
    "F-83: the C_SHAPE_PERT_P passband-shape perturbation groups ⇒ per-band magnitude sample scatter (the new σ_resp convention). band_defs: {band: {'lam','t'}} (the participating bands' passband curves); sigma_lnl: {band: σ²_lnl} (the echo of the main integral's sigma2_lnl). Per group and per band, the passband average is recomputed with the perturbed curves (only the already-vectorized weighted integral is run once; no spectrum refitting, the §5.4 budget line); stops and reduces the group count when the deadline minus reserve is hit (Q-27). Returns ({band: 散布 std 或 None}, info)."
    mags = {b: [] for b in bands}
    n_done = 0
    for g in range(int(p_req)):
        for b in bands:
            d = band_defs.get(b)
            if d is None or not d.get('lam'):
                continue
            rng = np.random.default_rng([seed_base & 0xFFFFFFFF,
                                         zlib.crc32(b.encode()) & 0xFFFFFFFF, g])
            delta = _smooth_lnlnoise(d['lam'], d['t'],
                                     math.sqrt(max(sigma_lnl.get(b) or 0.0, 0.0)),
                                     rng)
            t_p = np.clip(np.asarray(d['t'], dtype=float) * (1.0 + delta), 0.0, None)
            try:
                integ = band_integrals(lam, flux, d['lam'], t_p.tolist(),
                                       weighting=weighting,
                                       mask_ranges=mask_ranges)
            except SpecLoadError:
                continue                      # The perturbation implementation should not raise E-04; skip that group conservatively
            if integ['fnu_cgs'] > 0:
                mags[b].append(ab_mag_from_fnu(integ['fnu_cgs']))
        n_done = g + 1
        if time.monotonic() > deadline - _C_SHAPE_PERT_RESERVE_S:
            break                             # ST-9/ST-10: downscale on hitting the cap and echo it
    out = {}
    for b, arr in mags.items():
        out[b] = (float(np.std(np.asarray(arr), ddof=1))
                  if len(arr) >= 2 else None)
    info = {'perturb_n': n_done, 'perturb_n_requested': int(p_req),
            'downscaled': n_done < int(p_req), 'eps': C_SHAPE_PERT_EPS,
            'resp_method': 'perturbation'}
    return out, info


# F-82's beta_matrix: the pairwise color-time evolution matrix

def beta_matrix(rows, spec_mjd, dt_tol_eff, var_kappa_mag=0.0):
    "F-82: the upper-triangle cell set + each cell's dt_d / σ_β; CA-40's verdict (cells' β mutual differences significant). rows: one row per band {band, pivot_aa, mag, m_obs, m_obs_mjd, mag_err_stat, mag_err_cal, mag_err_resp, delta_m_err, participating} (null components counted as 0; participating = the row takes part in the anchored GLS, passed by photometry through the h_map's same channel; TXT-23's written reasons are carried by the block note). Both color branches require the anchor epochs to satisfy |Δt| ≤ dt_tol_eff against the spectrum's epoch. σ_β's κ* covariance term is tiered by participation, with the derivation in the file header (both participate +2Var(κ)_mag / exactly one 0 / neither −2Var(κ)_mag). Returns (block, ca40_cells): block = {'cells': […], 'causal_use', 'note'}."
    elig = [r for r in rows
            if r.get('m_obs') is not None and r.get('m_obs_mjd') is not None
            and spec_mjd is not None
            and abs(float(r['m_obs_mjd']) - float(spec_mjd)) <= float(dt_tol_eff)]
    cells = []
    for i in range(len(elig)):
        for j in range(i + 1, len(elig)):
            a, b = elig[i], elig[j]
            if not a.get('pivot_aa') or not b.get('pivot_aa'):
                continue
            lg = math.log10(float(b['pivot_aa']) / float(a['pivot_aa']))
            if lg == 0.0:
                continue
            g = lambda r, k: (float(r[k]) if r.get(k) is not None else 0.0)
            d_c = (float(a['m_obs']) - float(b['m_obs'])) \
                - (float(a['mag']) - float(b['mag']))
            pa, pb = bool(a.get('participating')), bool(b.get('participating'))
            cross = (2.0 if pa and pb else 0.0 if pa or pb else -2.0) \
                * float(var_kappa_mag)
            var = (g(a, 'delta_m_err') ** 2 + g(b, 'delta_m_err') ** 2
                   + g(a, 'mag_err_resp') ** 2 + g(b, 'mag_err_resp') ** 2
                   + cross)
            cal_ok = a.get('mag_err_cal') is not None \
                and b.get('mag_err_cal') is not None
            cells.append({
                'band_i': a['band'], 'band_j': b['band'],
                'beta': d_c / lg,
                'sigma_beta': math.sqrt(max(var, 0.0)) / abs(lg),
                'color': float(a['mag']) - float(b['mag']),
                'color_err_stat': math.sqrt(g(a, 'mag_err_stat') ** 2
                                            + g(b, 'mag_err_stat') ** 2
                                            + g(a, 'mag_err_resp') ** 2
                                            + g(b, 'mag_err_resp') ** 2),
                # §3.9.3.1's color row/F-56's leverage form: the same κ*'s calibration offset cancels exactly in the two rows' difference
                # ⇒ 0.0 is a closed-form result; when unevaluable (either row null) ⇒ null +
                # a block-note written reason (TXT-23), never passing off 0
                'color_err_cal': 0.0 if cal_ok else None,
                'dt_d': abs(float(a['m_obs_mjd']) - float(b['m_obs_mjd']))})
    ca40 = []
    for x in range(len(cells)):
        for y in range(x + 1, len(cells)):
            c1, c2 = cells[x], cells[y]
            if c1['sigma_beta'] is None or c2['sigma_beta'] is None:
                continue
            if abs(c1['beta'] - c2['beta']) > 3.0 * math.sqrt(
                    c1['sigma_beta'] ** 2 + c2['sigma_beta'] ** 2):
                ca40.append((c1, c2))
    note = _DIAG_ONLY + (
        '|color_err_cal methodology (§3.9.3.1 color rows/F-56 lever form): '
        'the calibration offsets of the same κ* cancel exactly in the color '
        '(the difference between the two rows); when mag_err_cal is present '
        'for both rows, a grid value of 0.0 is a closed-form result, not a '
        'missing value passed off as measured'
        + ('; cells with color_err_cal=null: at least one row of the pair has mag_err_cal=null (σ_cal cannot be evaluated: not anchored/model, or mag outside the sane range) ⇒ return null with this written reason attached, not 0 passed off as a value (TXT-23)'
           if any(c['color_err_cal'] is None for c in cells) else ''))
    block = {'cells': cells, 'causal_use': 'diagnostic_only', 'note': note}
    return block, ca40


# F-84's anchor_reinsert: anchor residuals re-inserted

def anchor_reinsert_mag(lam, flux, curve_lam, curve_tr, factor, *, weighting,
                        mask_ranges, allow_mono=False, mono_lam_ref=None):
    "F-84: insert the band's residual g_i − κ*·f_i back into the spectrum alone (L-5: after S·10^{0.4m}, convolve — multiplying the κ*·F spectrum by g_i/(κ*·f_i) within its support; on the raw spectrum this function receives it is just multiplying by factor = g_i/f_i, the common κ* mode cancels; the integral is linear ⇒ the residual is inserted exactly as a whole), and recompute the passband integral, returning the locally corrected m_syn (AB). When re-integration is unavailable (E-04) ⇒ None."
    lam_a = np.asarray(lam, dtype=float)
    plo, phi = float(curve_lam[0]), float(curve_lam[-1])
    sup = (lam_a >= plo) & (lam_a <= phi)
    flux_c = np.where(sup, np.asarray(flux, dtype=float) * float(factor),
                      np.asarray(flux, dtype=float))
    try:
        integ = band_integrals(lam_a.tolist(), flux_c.tolist(), curve_lam,
                               curve_tr, weighting=weighting,
                               mask_ranges=mask_ranges, allow_mono=allow_mono,
                               mono_lam_ref=mono_lam_ref)
    except SpecLoadError:
        return None
    return ab_mag_from_fnu(integ['fnu_cgs']) if integ['fnu_cgs'] > 0 else None


def anchor_reinsert_block(cells, note=None):
    "The assembly of F-84's diagnostics.anchor_reinsert: cells = [{band, m_syn_local, delta_m_local, shrink_1_minus_h, reason?}]; m_syn_local must not displace the main mag column (the single global scale factor of F-11 must not be bypassed); causal_use='diagnostic_only' is permanent."
    out = {'cells': cells, 'causal_use': 'diagnostic_only', 'note': _DIAG_ONLY}
    if note:
        out['note'] = f'{_DIAG_ONLY}｜{note}'
    return out


# P3c · line-side diagnostics enhancement (02b §3.12: F-81's z_from_lines / F-85's frame_probe)
# Delivery form (§9's P3c row + §12's M-6): the implementation is fully in place but **behind the gate** — both items' criteria hang on
# M-6's re-verified line/feature tables (registry.M6_LINE_TABLE / M6_FRAME_FEATURES,
# currently None ⇒ unsatisfied for the whole catalog), so production requests always emit gate blocks of "null + written reason"
# (keys always present, F-94③'s none semantics: not 0, no passing off). The numeric paths are driven only by in-test synthetic fixtures
# (monkeypatching the registry's two keys) simulating the "M-6 verified" state — the fixtures are in-test synthetics,
# not forged catalog line tables.
#
# The shared prerequisite (T-51): lambda_frame='unknown' ⇒ E-14 (reason='lambda_frame_unknown',
# refused by the assembly layer); insufficient per-resolution-element S/N ⇒ inconclusive / null, never silently defaulted.
# The user's z (U-37) or lambda_frame (U-39) is never rewritten automatically; CA-36/CA-37 only write warnings.

_GATE_NOTE = ('M-6 line-table review not completed (registry.M6_LINE_TABLE/M6_FRAME_FEATURES empty): the 29 fixed line tables of the host have rest-frame wavelengths that are all integer Å and carry no air/vacuum frame marking, and the air→vacuum offset is 0.92–2.20 Å ≡ 82–87 km/s (F-38), so z_from_lines/frame_probe has no criterion; the output is null plus this written reason (F-94③/T-51)')


def z_from_lines_gate_block():
    "F-81's M-6 gate block: the §4.2 key set z_from_lines{z_fit, sigma_z, n_lines_used, lines[], verdict} is always present, value keys all null + a written reason (the substance of T-51's skip reason)."
    return {'z_fit': None, 'sigma_z': None, 'n_lines_used': None, 'lines': [],
            'verdict': 'disabled_line_frame_unverified', 'reason': _GATE_NOTE,
            'ca36': None}


def frame_probe_gate_block():
    "F-85's M-6 gate block: frame_probe{frame_suggestion, n_support, log_lik_ratio} always present + a written reason (staying silently 'vacuum' is forbidden, T-51)."
    return {'frame_suggestion': 'inconclusive', 'n_support': None,
            'log_lik_ratio': None, 'features': [], 'reason': _GATE_NOTE,
            'note': 'M-6 not reviewed ⇒ the criterion is missing; inconclusive is a gate value, not a default'}


def _ln_grid(lam, flux, sigma, ok):
    'Whitened-residual input on an evenly spaced ln λ grid over the spectrum (returns grid, step, f_g, s_g).'
    lg = np.log(np.asarray(lam, dtype=float)[ok])
    fg = np.asarray(flux, dtype=float)[ok]
    sg = np.asarray(sigma, dtype=float)[ok]
    n = lg.size
    step = float((lg[-1] - lg[0]) / max(n - 1, 1))
    grid = np.linspace(lg[0], lg[-1], n)
    order = np.argsort(lg)
    f_g = np.interp(grid, lg[order], fg[order])
    s_g = np.interp(grid, lg[order], sg[order])
    return grid, max(step, 1e-8), f_g, s_g


def _running_median(x, win):
    'A 1-D sliding median (odd window, reflected padding) — the local continuum estimate for baseline-removed residuals.'
    n = x.size
    w = int(min(max(win, 3), n if n % 2 else n - 1) // 2 * 2 + 1)
    pad = np.pad(x, w // 2, mode='reflect')
    idx = np.arange(w) + np.arange(n)[:, None]
    return np.median(pad[idx], axis=1)


def z_from_lines(lam, flux, sigma, *, z_used, line_table, ok=None,
                 z_min=0.0, z_max=1.5, template_w=None):
    "F-81: infer the redshift from line positions (one cross-correlation + peak fitting, an evenly spaced ln λ grid + FFT cross-correlation, no iteration, §5.4 budget ≤300 ms). line_table: M-6's re-verified line table (the runtime value of registry.M6_LINE_TABLE; tests pass synthetic fixtures) — [{lambda0_rest_aa, line_frame, species?}]; air entries are converted to vacuum exactly once via the host's wavconvert (F-38③). ① Report candidates only: a |z_fit − z_used| difference > C_Z_TOL ⇒ verdict='ca36_mismatch' + the ca36 copy (the caller puts it into warnings[]), **never rewriting z automatically** (CA-36/U-37); accepted/rejected lines are listed one by one in lines[] (status ∈ accepted/rejected). ② Fewer matched lines than C_LINE_MATCH_MIN ⇒ z_fit=null (verdict='too_few_lines'). ③ σ_z is estimated from the cross-correlation peak's second-order curvature and the whitened-residual noise (σ_z=(1+z_fit)·σ_τ; implementation discretion: σ_τ=√2·σ_CC/√k, with k the peak's parabolic curvature and σ_CC the cross-correlation noise floor — registered in docs/TECHNICAL.md). Returns §4.2's key-set block; a pure function, read-only inputs."
    import wavconvert
    from .constants import C_LINE_MATCH_MIN, C_Z_TOL
    lam = np.asarray(lam, dtype=float)
    ok = (np.isfinite(lam) & np.isfinite(flux) & np.isfinite(sigma)
          & (np.asarray(sigma, dtype=float) > 0)) if ok is None else ok
    if not bool(np.any(ok)):
        return {'z_fit': None, 'sigma_z': None, 'n_lines_used': 0, 'lines': [],
                'verdict': 'no_data', 'ca36': None}
    grid, step, f_g, s_g = _ln_grid(lam, flux, sigma, ok)
    cont = _running_median(f_g, max(31, int(round(0.02 / step)) | 1))
    resid = (f_g - cont) / s_g                       # Whitened residuals
    sig_r = max(1.4826 * float(np.median(np.abs(resid
               - np.median(resid)))), 1e-12)
    # The rest-frame candidate line table (the M-6 verified state): air ⇒ converted to vacuum exactly once
    lam0_vac = np.array([
        (wavconvert.air_to_vacuum(float(e['lambda0_rest_aa']))
         if e.get('line_frame') == 'air'
         else float(e['lambda0_rest_aa'])) for e in line_table])
    lam0_vac = lam0_vac[np.isfinite(lam0_vac) & (lam0_vac > 0)]
    w_t = float(template_w) if template_w else max(2.0 * step, 2e-4)
    span = grid[-1] - grid[0]
    pad = int(2 ** math.ceil(math.log2(grid.size + grid.size)))
    T0 = np.zeros(pad)
    u0s = np.log(lam0_vac)
    inb = (u0s > grid[0] - 0.05) & (u0s < grid[-1] + 0.05 + math.log(1 + z_max))
    if not bool(np.any(inb)) or lam0_vac.size == 0:
        return {'z_fit': None, 'sigma_z': None, 'n_lines_used': 0, 'lines': [],
                'verdict': 'no_lines_in_band', 'ca36': None}
    for u0 in u0s[inb]:
        j0 = int(round((u0 - grid[0]) / step))
        if 0 <= j0 < pad:
            T0[j0] += 1.0
    R0 = np.zeros(pad)
    R0[:grid.size] = resid
    cc = np.fft.irfft(np.fft.rfft(R0) * np.conj(np.fft.rfft(T0)), pad)
    # The τ search domain: z ∈ [z_min, z_max] ⇒ the positive shift τ = ln(1+z) (only the positive-lag branch is searched; z<0 is
    # not in this entry's search domain — F-81 is a redshift inversion, not a period search)
    lo_i = int(round(math.log(1.0 + z_min) / step))
    hi_i = min(int(round(math.log(1.0 + z_max) / step)), pad // 2)
    if hi_i - lo_i < 8:
        return {'z_fit': None, 'sigma_z': None, 'n_lines_used': 0, 'lines': [],
                'verdict': 'no_lines_in_band', 'ca36': None}
    seg = cc[lo_i:hi_i + 1]
    k_peak = lo_i + int(np.argmax(seg))

    def _c_at(kk):
        return float(cc[kk % pad])

    c_m, c_0, c_p = _c_at(k_peak - 1), _c_at(k_peak), _c_at(k_peak + 1)
    denom = c_m - 2.0 * c_0 + c_p
    frac = 0.5 * (c_m - c_p) / denom if abs(denom) > 1e-30 else 0.0
    tau_hat = (k_peak + max(min(frac, 1.0), -1.0)) * step
    z_fit = math.exp(tau_hat) - 1.0
    # σ_z: the peak curvature k (negative second difference/step²) against the cross-correlation noise floor — the floor takes the MAD outside the peak ±50 bins
    # within the positive-lag region [0, grid.size) (the zero-padded region excluded, otherwise underestimated)
    guard = min(max(int(round(50.0)), 5), grid.size // 4)
    lags = np.arange(0, min(grid.size, pad))
    mask_n = np.ones(lags.size, dtype=bool)
    kp = k_peak % pad
    mask_n &= (np.abs(lags - kp) > guard) | (lags > pad)  # The peak neighborhood excluded
    cc_n = cc[lags[mask_n]]
    cc_n = cc_n if cc_n.size >= 8 else cc[lags]
    s_cc = max(1.4826 * float(np.median(np.abs(cc_n - np.median(cc_n)))),
               1e-30)
    k_curv = max(-denom / step ** 2, 1e-30)          # −C''(τ*)
    sigma_tau = math.sqrt(2.0) * s_cc / math.sqrt(k_curv)
    sigma_z = (1.0 + max(z_fit, 0.0)) * sigma_tau
    # Line-by-line acceptance/rejection: a local peak in the whitened residuals at the predicted observed wavelength (a ±3×template_w window)
    rows, n_hit = [], 0
    for e, l0 in zip(line_table, lam0_vac):
        lam_pred = l0 * (1.0 + z_fit)
        u_p = math.log(lam_pred)
        j = int(round((u_p - grid[0]) / step))
        hit, z_line = False, None
        if 2 <= j < grid.size - 2:
            w_loc = max(int(round(3.0 * w_t / step)), 2)
            j_hit = max(0, j - w_loc) + int(np.argmax(
                resid[max(0, j - w_loc): j + w_loc + 1]))
            if resid[j_hit] > 3.0 * sig_r:
                hit = True
                z_line = math.exp(grid[j_hit]) / l0 - 1.0   # λ_obs/λ0 − 1
        accepted = hit and z_line is not None \
            and abs(z_line - z_fit) <= max(3.0 * sigma_tau, C_Z_TOL)
        n_hit += 1 if accepted else 0
        rows.append({'species': e.get('species'),
                     'lambda0_rest_aa': float(e['lambda0_rest_aa']),
                     'line_frame': e.get('line_frame'),
                     'lambda_obs_pred_aa': float(lam_pred),
                     'z_line': None if z_line is None else float(z_line),
                     'status': 'accepted' if accepted
                     else ('rejected' if hit else 'no_match')})
    ca36 = None
    if n_hit < C_LINE_MATCH_MIN:
        verdict = 'too_few_lines'
        z_fit = None
        sigma_z = None
    else:
        verdict = 'ok'
        if z_used is not None and abs(z_fit - float(z_used)) > C_Z_TOL:
            verdict = 'ca36_mismatch'
            ca36 = ('For z_from_lines, z_fit=%.5f differs from the adopted z=%.5f by %.5f > C_Z_TOL=%s: the line positions contradict the adopted redshift, so the rest-frame results are questionable; see lines[] for the lines accepted/rejected; z is not rewritten automatically (F-81/CA-36)'
                    % (z_fit, float(z_used), abs(z_fit - float(z_used)),
                       C_Z_TOL))
    return {'z_fit': (float(z_fit) if z_fit is not None else None),
            'sigma_z': (float(sigma_z) if sigma_z is not None else None),
            'n_lines_used': int(n_hit), 'lines': rows, 'verdict': verdict,
            'ca36': ca36}


def frame_probe(lam, flux, sigma, *, features, ok=None):
    "F-85: the upload's wavelength-frame counter-evidence — check whether the dips/convex centers of the atmospheric absorption bands (C_MASK_ABS_TABLE's O₂ B/A bands) and the sky emission lines (C_MASK_EMIS_TABLE) land on vacuum or air wavelengths (the two differ by 0.92–2.20 Å = C_AIR2VAC; always call the host's wavconvert). features: M-6's re-verified reference-feature table (the runtime value of registry.M6_FRAME_FEATURES; tests pass synthetic fixtures) — [{name, kind ∈ {abs, emis}, lambda_vac_aa}]. Output frame_probe{frame_suggestion ∈ {vacuum, air, inconclusive}, n_support, log_lik_ratio, features[]}, **into diagnostics{} only**, never rewriting U-39 automatically (F-79②/F-85). Per-resolution-element S/N (no R ⇒ the C_DLAM_OVER_FWHM_MAX equivalent convention, the same agreement as lines.snr_res) below C_FRAME_PROBE_MIN_SNR, or no data in the band ⇒ that feature is inconclusive; all unusable ⇒ frame_suggestion='inconclusive' (staying silently 'vacuum' is forbidden, T-51). The criteria (implementation discretion, registered in docs/TECHNICAL.md): each feature takes a ±3 Å segment with a local linear continuum (the 25% of pixels at each segment end), and the parabolic-interpolation center λ_obs of the dip (abs) / convexity (emis); λ_air = wavconvert.vacuum_to_air(λ_vac); the center's uncertainty σ_λ propagates from the peak curvature and the pixel noise; log_lik_ratio = Σ (Δ_air²−Δ_vac²)/(2σ_λ²) (positive ⇒ favors vacuum); n_support = the count of features judged significant (|Δ_vac−Δ_air| > σ_λ) and same-direction."
    import wavconvert
    from .constants import C_DLAM_OVER_FWHM_MAX, C_FRAME_PROBE_MIN_SNR
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    ok = (np.isfinite(lam) & np.isfinite(flux) & np.isfinite(sigma)
          & (sigma > 0)) if ok is None else ok
    rows, llr, n_support, votes = [], 0.0, 0, []
    for ft in features:
        lv = float(ft['lambda_vac_aa'])
        la = float(wavconvert.vacuum_to_air(lv))
        row = {'name': ft.get('name'), 'kind': ft.get('kind'),
               'lambda_vac_aa': lv, 'lambda_air_aa': la,
               'lambda_obs_aa': None, 'sigma_lambda_aa': None,
               'vote': None, 'significant': False, 'usable': False}
        m = ok & (lam >= lv - 3.0) & (lam <= lv + 3.0)
        n_pix = int(np.count_nonzero(m))
        if n_pix < 9:
            row['vote'] = 'inconclusive'
            row['note'] = 'No data within the band or too few pixels'
            rows.append(row)
            continue
        lamF, fF, sF = lam[m], flux[m], sigma[m]
        # Per-resolution-element S/N (the no-R equivalent convention, the same agreement as lines.snr_res)
        snr_res = float(np.median(fF / sF)) * math.sqrt(C_DLAM_OVER_FWHM_MAX)
        if snr_res < C_FRAME_PROBE_MIN_SNR:
            row['vote'] = 'inconclusive'
            row['note'] = 'Signal-to-noise per resolution element %.1f < C_FRAME_PROBE_MIN_SNR=%s' % (
                snr_res, C_FRAME_PROBE_MIN_SNR)
            rows.append(row)
            continue
        # A local linear continuum: the 25% of pixels at each segment end
        o = np.argsort(lamF)
        nq = max(int(0.25 * n_pix), 2)
        edge = np.zeros(n_pix, dtype=bool)
        edge[o[:nq]] = True
        edge[o[-nq:]] = True
        Mc = np.column_stack([np.ones(int(np.count_nonzero(edge))),
                              lamF[edge] - float(np.mean(lamF))])
        coef, *_ = np.linalg.lstsq(Mc, fF[edge], rcond=None)
        cont = coef[0] + coef[1] * (lamF - float(np.mean(lamF)))
        d = (fF - cont) * (-1.0 if ft.get('kind') == 'abs' else 1.0)
        j = int(np.argmax(d))
        if j <= 0 or j >= n_pix - 1:
            row['vote'] = 'inconclusive'
            row['note'] = 'The feature center sits on the segment edge; cannot interpolate'
            rows.append(row)
            continue
        d_m, d_0, d_p = d[j - 1], d[j], d[j + 1]
        den = d_m - 2.0 * d_0 + d_p
        if den >= 0:                                  # Not a convex peak (the convexity criterion den<0)
            row['vote'] = 'inconclusive'
            row['note'] = 'No significant %s feature within the segment' % ('dip' if ft.get('kind') == 'abs' else 'upward-convex')
            rows.append(row)
            continue
        frac = 0.5 * (d_m - d_p) / den
        lam_obs = float(lamF[j] + max(min(frac, 1.0), -1.0)
                        * (lamF[j + 1] - lamF[j - 1]) / 2.0)
        s_n = max(1.4826 * float(np.median(np.abs(
            (fF[edge] - cont[edge]) - np.median(fF[edge] - cont[edge])))), 1e-30)
        k_curv = max(-den / max((lamF[j + 1] - lamF[j - 1]) / 2.0, 1e-9) ** 2,
                     1e-30)
        sigma_lam = math.sqrt(2.0) * s_n / math.sqrt(k_curv)
        dv, da = abs(lam_obs - lv), abs(lam_obs - la)
        vote = 'vacuum' if dv <= da else 'air'
        significant = abs(da - dv) > max(sigma_lam, 1e-6)
        llr += (da * da - dv * dv) / (2.0 * sigma_lam ** 2)
        row.update({'lambda_obs_aa': lam_obs, 'sigma_lambda_aa': sigma_lam,
                    'vote': vote, 'significant': significant, 'usable': True})
        if significant:
            n_support += 1
            votes.append(vote)
        rows.append(row)
    if n_support >= 1 and votes and all(v == votes[0] for v in votes):
        suggestion = votes[0]
    else:
        suggestion = 'inconclusive'
    return {'frame_suggestion': suggestion, 'n_support': n_support,
            'log_lik_ratio': float(llr), 'features': rows,
            'note': ('Goes only into diagnostics{}; whether to change U-39 is up to the user; automatically rewriting lambda_frame is forbidden (F-85/F-79②)')}


# P3d · damping wings and absorber systems (02b §3.13: F-98…F-105, U-48's three switches, all off by default)
# Delivery form (§9's P3d row + §12's M-4/M-6): the implementation is fully in place but **behind the gate** — M-4 (R) and
# M-6 (the line table's frames and f values) are both unsatisfied in the catalog; F-98① states plainly "the rest-frame Lyα vacuum wavelength comes from the line table;
# this module keeps no separate Lyα constant" ⇒ production requests' identification/wing fitting always emit gate blocks of "null + written reason"
# (keys always present, F-94③/T-72②); the numeric paths are driven only by in-test synthetic fixtures.
# The F-102 closed-set empty outputs and the F-103/F-104 bookkeeping half-branches that do not depend on prerequisites are **real implementations**. Implementation discretions
# (the in-place τ profile export, the dual-continuum-family construction, the detection significance, the intervening_or_host criterion,
# the Δχ²=1 profile algorithm and budget) are registered one by one in docs/TECHNICAL.md's P3d section.

_ABS_GATE_NOTE = (
    'M-6 line-table review not completed (registry.M6_LINE_TABLE empty): there is no input source for the rest-frame Lyα vacuum wavelength or for the metal-line rest wavelengths/f values (F-98① — this module does not define its own Lyα constant), so the metal-line route of z_abs is missing ⇒ identification/wing fitting return null plus this written reason (F-94③/F-105①)')

_C_GAMMA_LYA = 6.2649e8   # Γ(Lyα) s⁻¹ (the sum of A values; for the profile shape only — λ/f come from the line table)
import scipy
import scipy.constants as _sc
from .constants import (C_ABS_CLASS_DLA, C_ABS_CLASS_LLS, C_ABS_CLASS_SUBDLA,
                        C_ABS_DETECT_SIGMA, C_WING_B_GRID_KMS, C_WING_B_KMS,
                        C_WING_FIT_MIN_SNR, C_WING_RED_KMS,
                        C_WING_Z_WIN_SIGMA)

_SIGMA_INT_CGS = math.pi * (_sc.e * 2.99792458e9) ** 2 / ((_sc.m_e * 1e3)
                                                          * (_sc.c * 1e2))  # πe²/(m_e c)≈0.02654

C_C_KMS = 299792.458


def lya_entry(m6):
    "The Lyα entry of the M-6 line table (species contains 'ly'; air entries are converted to vacuum exactly once, F-38③). F-98①: this module keeps no separate Lyα constant ⇒ a missing entry trips the gate (None). (Migrated from lines_api in the P3d review: API-2's CA-46① wiring and API-4 share the same route.)"
    if not m6:
        return None
    for e in m6:
        if 'ly' not in str(e.get('species', '')).lower():
            continue
        lam0 = float(e['lambda0_rest_aa'])
        if e.get('line_frame') == 'air':
            import wavconvert
            lam0 = wavconvert.air_to_vacuum(lam0)
        f_osc = e.get('f_osc')
        return (lam0, float(f_osc) if f_osc is not None else None, e)
    return None


def absorber_mask_segs(lam, z_eff, m6=None):
    "F-103①/④: the Lyα blue-side IGM mask segments of already-placed systems (the fifth kind, merged in **before** measurement/integration). Missing prerequisites (no Lyα entry in M-6) or z not given explicitly/≤0 ⇒ empty segments (the T-72① identity is preserved). API-4 (lines_api) and API-2 (photometry's CA-46① wiring) share this function ⇒ the same z_eff verdict and the same mask_hash slot-4 path (F-107①). (Migrated from lines_api._absorber_mask_segs in the P3d review, logic verbatim unchanged.)"
    lya = lya_entry(m6)
    if lya is None or not z_eff or float(z_eff) <= 0:
        return []
    lam_a = lya[0] * (1.0 + float(z_eff))
    lo = lam_a * (1.0 - C_WING_RED_KMS / C_C_KMS)
    lo, hi = max(lo, float(np.min(lam))), lam_a
    return [[lo, hi]] if hi > lo and hi >= float(np.min(lam)) else []


def forest_stats_reasons(r_source):
    'F-102①②: the **complete set of applicable reasons** for forest_stats being always null (a closed set of four; must not grow or shrink).'
    rs = ['single_sightline', 'continuum_unknown', 'lls_stochastic']
    if r_source == 'none':                       # F-69: resolution unknowable ⇒ this branch holds
        rs.append('resolution_below_gate')
    return rs


def class_thresholds_dex():
    'F-98③: the three log values used for this tiering verdict (the log10 of C_ABS_CLASS_*, echoed to the export).'
    return {'dla': math.log10(C_ABS_CLASS_DLA),
            'sub_dla': math.log10(C_ABS_CLASS_SUBDLA),
            'lls': math.log10(C_ABS_CLASS_LLS)}


def classify_logn(logn_val):
    "F-98③'s three half-open tiers (the only carrier of this partition is spec F-98③; this function only consumes it). Below the LLS threshold ⇒ None (an empty value; strings like 'none'/'other' are forbidden, T-70)."
    if logn_val is None:
        return None
    n = 10.0 ** float(logn_val)
    if n >= C_ABS_CLASS_DLA:
        return 'dla'
    if n >= C_ABS_CLASS_SUBDLA:
        return 'sub_dla'
    if n >= C_ABS_CLASS_LLS:
        return 'lls'
    return None


def b_pin(b_metal_cog=None, r_res=None):
    'F-99②: the three-way priority with b pinned (metal_cog > resolution_element > engineering_default), b_source echoed; a given b value only ever takes one error path (F-103③).'
    if b_metal_cog is not None and math.isfinite(float(b_metal_cog)) \
            and float(b_metal_cog) > 0:
        return float(b_metal_cog), 'metal_cog'
    if r_res is not None and math.isfinite(float(r_res)) and float(r_res) > 0:
        return C_C_KMS / float(r_res), 'resolution_element'
    return float(C_WING_B_KMS), 'engineering_default'


def _voigt_tau(lam, lam0_vac, z_abs, b_kms, logn, f_osc):
    'The optical-depth profile τ(v) of the Lyα damping wing (z/b pinned, logN linear scaling; forbidden line 19: z/b never appears in the free-parameter table). v = c·(λ/λ_a − 1) km/s, λ_a = λ0(1+z).'
    lam = np.asarray(lam, dtype=float)
    lam_a = float(lam0_vac) * (1.0 + float(z_abs))
    lam_cm = lam_a * 1e-8
    v = C_C_KMS * (lam / lam_a - 1.0)
    sig_v = float(b_kms) / math.sqrt(2.0)
    gam_v = _C_GAMMA_LYA / (4.0 * math.pi) * lam_cm / 1e5
    phi = scipy.special.voigt_profile(v, sig_v, gam_v)
    k = _SIGMA_INT_CGS * float(f_osc) * lam_cm * 1e-5
    return (10.0 ** float(logn)) * k * phi


def _wing_windows(lam, ok, lam0_vac, z_abs):
    "The wing window (the Lyα red side, C_WING_RED_KMS) and family A's red-side extension band (width = half the window). The blue side (the IGM/forest suppression zone) never enters any fitting residual (F-99③ hard constraint)."
    lam = np.asarray(lam, dtype=float)
    lam_a = float(lam0_vac) * (1.0 + float(z_abs))
    fac = C_WING_RED_KMS / C_C_KMS
    w = ok & (lam >= lam_a) & (lam <= lam_a * (1.0 + fac))
    m = ok & (lam > lam_a * (1.0 + fac)) & (lam <= lam_a * (1.0 + 1.5 * fac))
    return w, m, lam_a


def _wing_snr(lam, flux, sigma, wmask, cont_a, r_res):
    "wing_snr_res (the same convention as F-68: C/(σ_med/√n_res); without R ⇒ C_DLAM_OVER_FWHM_MAX equivalent resolution elements, the same agreement as lines.snr_res). cont_a = family A's continuum array over the window."
    from .constants import C_DLAM_OVER_FWHM_MAX
    if not np.any(wmask):
        return None, 0
    lam_w = np.asarray(lam)[wmask]
    c_med = float(np.median(np.asarray(cont_a))) if cont_a is not None \
        else float(np.median(np.asarray(flux)[wmask]))
    s_med = float(np.median(np.asarray(sigma)[wmask]))
    n_res = (float(C_C_KMS) / float(r_res) / max(float(np.median(
        np.abs(np.diff(lam_w)))), 1e-9)
        if r_res else float(C_DLAM_OVER_FWHM_MAX))
    snr = c_med / (s_med / math.sqrt(n_res)) if s_med > 0 and c_med > 0 \
        else math.inf
    return float(snr), int(np.count_nonzero(wmask))


def _cont_fixed(marg_lam, marg_f, marg_s, win_lam, order):
    "Family A: Cheb(order) (F-62 basis) fitted once on the red-side extension band of the wing window and then **fixed** — the proper implementation of L-51② 'for a fixed continuum fit'. Returns the C(u) array over the window or None."
    if marg_lam.size < max(order + 2, 4):
        return None
    a, b = float(np.log(marg_lam).min()), float(np.log(marg_lam).max()
                                                - np.log(marg_lam).min())
    if b <= 0:
        return None
    u = (2.0 * (np.log(marg_lam) - a) / b - 1.0)
    M = np.polynomial.chebyshev.chebvander(u, order) / marg_s[:, None]
    coef, *_ = np.linalg.lstsq(M, marg_f / marg_s, rcond=None)   # F-62② forbids the normal equations
    uw = (2.0 * (np.log(win_lam) - a) / b - 1.0)
    return np.polynomial.chebyshev.chebvander(uw, order) @ coef


def _golden_min(chi2_fn, lo, hi, iters=45):
    'Golden-section refinement of the χ²(logN) minimum (a 0.1 dex grid quantization is too coarse for the spread threshold).'
    gr = (math.sqrt(5.0) - 1.0) / 2.0
    a, b_ = float(lo), float(hi)
    c = b_ - gr * (b_ - a)
    d = a + gr * (b_ - a)
    fc, fd = chi2_fn(c), chi2_fn(d)
    for _ in range(iters):
        if fc < fd:
            b_, fd = d, fc
            d = c
            c = b_ - gr * (b_ - a)
            fc = chi2_fn(c)
        else:
            a, fc = c, fd
            c = d
            d = a + gr * (b_ - a)
            fd = chi2_fn(d)
    xm = 0.5 * (a + b_)
    return xm, chi2_fn(xm)


def _profile_errs(chi2_fn, log0, chi2min, span=1.0):
    'The Δχ²=1 profile (the same criterion as F-99③/F-28): step-doubling to bracket + bisection to χ²min+1; if ±span finds no crossing ⇒ None on that side (interval wording downgraded, F-104③). Returns (lo, hi, n_evals).'
    target = chi2min + 1.0
    n_evals = 0

    def cross(direction):
        nonlocal n_evals
        step = 0.02
        prev = log0
        while step <= span:
            cur = log0 + direction * step
            c = chi2_fn(cur)
            n_evals += 1
            if c >= target:
                a_, b_ = (prev, cur) if direction > 0 else (cur, prev)
                ca = chi2_fn(a_)
                n_evals += 1
                mid = cur
                for _ in range(60):
                    mid = 0.5 * (a_ + b_)
                    cm = chi2_fn(mid)
                    n_evals += 1
                    if abs(cm - target) < 1e-4:
                        return abs(mid - log0)
                    if (cm - target) * (ca - target) <= 0:
                        b_ = mid
                    else:
                        a_, ca = mid, cm
                return abs(mid - log0)
            prev = cur
            step *= 2.0
        return None
    e_lo, e_hi = cross(-1.0), cross(+1.0)
    return e_lo, e_hi, n_evals


def _adopted_logn(lam_f, f_f, s_f, lam0, z_abs, b_kms, f_osc, order):
    "Family A's self-fit half: Cheb·lnλ same order + logN joint initial fit, then the continuum is frozen. Returns (logn_refined, coef, D); shared by wing_logn_two_families and b_envelope."
    ln = np.log(lam_f)
    u = 2.0 * (ln - ln.min()) / max(ln.max() - ln.min(), 1e-12) - 1.0
    D = np.polynomial.chebyshev.chebvander(u, order)
    grid = np.arange(17.0, 22.5001, 0.1)

    def solve(lg):
        et = np.exp(-_voigt_tau(lam_f, lam0, z_abs, b_kms, lg, f_osc))
        coef, *_ = np.linalg.lstsq(D * et[:, None], f_f / s_f, rcond=None)
        r = f_f / s_f - (D * et[:, None]) @ coef        # Whitened residuals
        return float(np.sum(r * r)), coef
    chi2 = np.array([solve(float(lg))[0] for lg in grid])
    j = int(np.argmin(chi2))
    lg, _c = _golden_min(lambda x: solve(float(x))[0],
                         grid[max(j - 1, 0)], grid[min(j + 1, grid.size - 1)])
    _chi, coef = solve(float(lg))
    return float(lg), coef, D


def wing_logn_two_families(lam, flux, sigma, *, z_abs, b_kms,
                           lambda_rest_lya_vac_aa, f_osc, cont_order=1,
                           ok=None, budget_left=None, cont_a_override=None):
    "F-99/F-100: with the same wing data and the same pinned z/b, fit once for each of the two continuum families. Family A = the currently selected continuum model (supplied by cont_a_override; default = self-fitted once over the fitting domain [wing window ∪ red-side extension band] then frozen — L-51② 'fixed continuum fit'), with only logN free; family B = a same-order Cheb poly in lnλ, with the continuum jointly refit at every profile point. z/b never in the free-parameter table (forbidden line 19); the blue side does not enter residuals (F-99③); spread > C_WING_SPREAD_DEX ⇒ CA-45; profile evaluations are charged to the shared C_BOOT_N_BUDGET pool (fall back + echo when over the pool, F-95③)."
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    ok = (np.isfinite(lam) & np.isfinite(flux) & np.isfinite(sigma)
          & (sigma > 0)) if ok is None else np.asarray(ok, dtype=bool)
    w, m, lam_a = _wing_windows(lam, ok, lambda_rest_lya_vac_aa, z_abs)
    out = {'cont_family_a': 'selected_fixed',
           'cont_family_b': 'poly_lnlambda_refit',
           'wing_logn': None, 'wing_logn_err_lo': None,
           'wing_logn_err_hi': None, 'wing_logn_alt': None,
           'wing_logn_alt_err_lo': None, 'wing_logn_alt_err_hi': None,
           'wing_spread_dex': None, 'free_params_a': ['logN'],
           'free_params_b': ['c%d' % i for i in range(cont_order + 1)]
                           + ['logN'],
           'n_par_a': 1, 'n_par_b': cont_order + 2, 'n_profile_evals': 0,
           'boot_budget_applied': False, 'ca44': None, 'verdict': 'ok'}
    if int(np.count_nonzero(w)) < 12 or int(np.count_nonzero(m)) < max(
            cont_order + 2, 4):
        out['verdict'] = 'wing_window_insufficient'
        out['reason'] = ('Too few usable pixels in the wing windows or their red-side extensions (the blue side does not enter the residuals, F-99③); all four endpoints of the two families are null plus this written reason (F-94③)')
        return out
    fit = w | m                                     # The wing window + the red-side extension band
    lam_f, f_f, s_f = lam[fit], flux[fit], sigma[fit]
    ln = np.log(lam_f)
    u_b = 2.0 * (ln - ln.min()) / max(ln.max() - ln.min(), 1e-12) - 1.0
    D_b = np.polynomial.chebyshev.chebvander(u_b, cont_order)
    grid = np.arange(17.0, 22.5001, 0.1)
    need = 400                    # The dual-family profile evaluations measured ~400 (a 0.1 dex grid + golden-section refinement)
    if budget_left is not None and budget_left < need:
        out['verdict'] = 'profile_budget_exhausted'
        out['reason'] = ('The profile evaluation budget (the shared C_BOOT_N_BUDGET pool) is insufficient to complete the two-family Δχ²=1 profiles: all four endpoints of the two families are null plus this written reason (F-95③)')
        out['boot_budget_applied'] = True
        return out
    out['n_profile_evals'] += int(grid.size)

    def _solve(lg, D):
        # The model F = C(u)·exp(−τ): with τ given, linear in the continuum coefficients (whitened-residual lstsq, F-62②)
        et = np.exp(-_voigt_tau(lam_f, lambda_rest_lya_vac_aa, z_abs, b_kms,
                                lg, f_osc))
        coef, *_ = np.linalg.lstsq(D * et[:, None], f_f / s_f, rcond=None)
        return float(np.sum((f_f / s_f - (D * et[:, None]) @ coef) ** 2))

    # Family A: the currently selected model (supplied or self-fitted then frozen; the profile scans logN only); family B: the lnλ
    # poly profile jointly refits the continuum at every point. Both families take the same three steps "grid argmin → golden-section refinement →
    # the Δχ²=1 bisection profile" (the same criterion as F-99③/F-28).
    if cont_a_override is not None:
        cont_a = np.asarray(cont_a_override, dtype=float)
        if cont_a.shape != lam_f.shape:
            out['verdict'] = 'wing_window_insufficient'
            out['reason'] = 'The shape of cont_a_override does not match the fitting domain'
            return out
    else:
        _lg0, coef_a, D_a = _adopted_logn(lam_f, f_f, s_f,
                                          lambda_rest_lya_vac_aa, z_abs,
                                          b_kms, f_osc, cont_order)
        cont_a = (D_a @ coef_a) * s_f               # Frozen (in flux units, fixed continuum)

    def _family(D, cont_fixed, tag):
        if cont_fixed is None:
            fn = lambda lg: _solve(float(lg), D)
        else:
            fn = lambda lg: float(np.sum(((f_f - cont_fixed * np.exp(
                -_voigt_tau(lam_f, lambda_rest_lya_vac_aa, z_abs, b_kms, lg,
                            f_osc))) / s_f) ** 2))
        chi2 = np.array([fn(float(lg)) for lg in grid])
        j = int(np.argmin(chi2))
        lg, cmin = _golden_min(fn, grid[max(j - 1, 0)],
                               grid[min(j + 1, grid.size - 1)])
        e_lo, e_hi, n_e = _profile_errs(fn, lg, cmin)
        out['n_profile_evals'] += int(grid.size) + n_e + 50
        out['wing_logn' + tag] = lg
        out['wing_logn%s_err_lo' % tag] = e_lo
        out['wing_logn%s_err_hi' % tag] = e_hi
        out['chi2min' + tag] = cmin
        return lg
    lg_a = _family(D_b, cont_a, '')
    lg_b = _family(D_b, None, '_alt')
    out['wing_spread_dex'] = abs(lg_a - lg_b)
    # F-101③: an interval endpoint of exactly 0 = an overfitting sentinel ⇒ CA-44, never treated as "no error"
    for k in ('wing_logn_err_lo', 'wing_logn_err_hi', 'wing_logn_alt_err_lo',
              'wing_logn_alt_err_hi'):
        if out[k] is not None and out[k] <= 1e-9:
            out['ca44'] = ('%s is exactly 0: a sign of overfitting (the fit will not converge properly and uncertainties of zero are returned, L-59①/F-101③); it must never be treated as no uncertainty' % k)
    return out


def absorber_ident_numeric(lam, flux, sigma, *, z_abs, lambda_rest_lya_vac_aa,
                           f_osc, b_kms, r_res=None, cont_order=1, ok=None,
                           do_fit=True, budget_left=None):
    "F-98①②④ + F-99③'s gates and three tiers: detection significance, wing_snr_res, intervening_or_host, and the written reason of the no-fit branch. Returns a dict (detection/SNR/red-side verdict + wing_logn_two_families's result or no-fit reason). With do_fit=False (U-48 turns on only absorber_ident) ⇒ identification still runs, wing fitting is skipped."
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    ok = (np.isfinite(lam) & np.isfinite(flux) & np.isfinite(sigma)
          & (sigma > 0)) if ok is None else np.asarray(ok, dtype=bool)
    w, m, lam_a = _wing_windows(lam, ok, lambda_rest_lya_vac_aa, z_abs)
    out = {'detected': None, 'detect_sigma': None, 'wing_snr_res': None,
           'wing_n_pixels': 0, 'intervening_or_host': 'undetermined',
           'wing_fit': None, 'verdict': 'ok'}
    if int(np.count_nonzero(w)) < 12:
        out['verdict'] = 'lya_out_of_coverage'
        out['reason'] = ('The red-side wing window of Lyα(1+z)=%.2f Å is not within the coverage of this spectrum (%d usable pixels < 12)' % (lam_a, int(np.count_nonzero(w))))
        return out
    marg = _cont_fixed(lam[m], flux[m], sigma[m], lam[w], cont_order)
    snr, npix = _wing_snr(lam, flux, sigma, w, marg, r_res)
    out['wing_snr_res'], out['wing_n_pixels'] = snr, npix
    # F-98②: the detection significance (answering only "is it detected")
    if marg is not None:
        d = (marg - flux[w]) / marg
        s_sig = math.sqrt(float(np.sum((sigma[w] / marg) ** 2))
                          / max(np.count_nonzero(w), 1))
        dsig = float(np.mean(d)) / s_sig if s_sig > 0 else 0.0
        out['detect_sigma'] = dsig
        out['detected'] = bool(dsig >= C_ABS_DETECT_SIGMA)
    # F-98④: whether the red side has forest lines (a count of **narrow** dips in [window end, +2e4 km/s) beyond the wing window —
    # the second-difference criterion: a damping wing is smooth on tens-of-pixels scales (second difference ≲1σ), while a narrow line (~3 px)
    # dip gives |second difference| ≫ √6·σ; threshold −10 (≈4.1σ, the expected false positives on 2400 px ≪1).
    lam_a2 = lam_a * (1.0 + 1.5 * C_WING_RED_KMS / C_C_KMS)
    lam_a3 = lam_a * (1.0 + 20000.0 / C_C_KMS)
    r = ok & (lam >= lam_a2) & (lam <= lam_a3)
    if int(np.count_nonzero(r)) >= 30:
        fg = flux[r]
        sg = sigma[r]
        d2 = (fg[:-2] - 2.0 * fg[1:-1] + fg[2:]) / sg[1:-1]
        dips = int(np.sum(d2 < -10.0))
        out['intervening_or_host'] = 'intervening' if dips else 'host'
    # F-99③: wing_snr_res < C_WING_FIT_MIN_SNR ⇒ no fitting (both families' four endpoints empty +
    # a written reason, extrapolation forbidden, T-70's last branch)
    if snr is not None and snr < C_WING_FIT_MIN_SNR:
        out['verdict'] = 'wing_snr_below_gate'
        out['reason'] = ('wing_snr_res=%.1f < C_WING_FIT_MIN_SNR=%s: no fitting; the two wing_logn families and all four interval endpoints are null plus this written reason, and extrapolation is forbidden (F-99③/TXT-23)' % (snr, C_WING_FIT_MIN_SNR))
        return out
    out['wing_fit'] = wing_logn_two_families(
        lam, flux, sigma, z_abs=z_abs, b_kms=b_kms,
        lambda_rest_lya_vac_aa=lambda_rest_lya_vac_aa, f_osc=f_osc,
        cont_order=cont_order, ok=ok,
        budget_left=budget_left) if do_fit else None
    return out


def cross_link_band_fracs(lam, mask_bool, band_defs):
    "F-103①: absorber_system_masked converted to each band's masked passband fraction. The verdict quantity **reuses S1's arithmetic convention** (the same formula as band_integrals' sel/keep): frac = n_masked/(n_masked+n_used). band_defs = [(band, curve_lam, curve_tr)]."
    lam = np.asarray(lam, dtype=float)
    mask_bool = np.asarray(mask_bool, dtype=bool)
    out = []
    for band, cl, ct in band_defs:
        plo, phi = float(cl[0]), float(cl[-1])
        sel = (lam >= plo) & (lam <= phi)
        n_band = int(np.count_nonzero(sel))
        keep = ~mask_bool[sel]
        n_used = int(np.count_nonzero(keep))
        n_masked = n_band - n_used
        out.append({'band': band, 'bands_masked_frac':
                    (n_masked / n_band if n_band else 0.0),
                    'n_masked_pixels': n_masked, 'n_used_pixels': n_used})
    return out


def b_envelope(lam, flux, sigma, *, z_abs, lambda_rest_lya_vac_aa, f_osc,
               cont_order=1, ok=None, budget_left=None):
    "F-104④: run one fixed-b refit per point of the C_WING_B_GRID_KMS grid (the same estimator as family A: _adopted_logn joint initial fit + golden-section refinement); the log N envelope width varies monotonically with b (a smaller b means a shallower wing ⇒ the same depth needs a larger N). **Sensitivity display only**: it does not enter err_source and is not an error term (the same discipline as the §3.9.3.1 wing_spread_dex row). The three refits are charged together to the same C_BOOT_N_BUDGET pool (F-95③): when the budget is insufficient ⇒ no fallback + a written reason (T-74⑤). Returns (rows, reason); rows = [{'b_kms', 'wing_logn'}]."
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    ok = (np.isfinite(lam) & np.isfinite(flux) & np.isfinite(sigma)
          & (sigma > 0)) if ok is None else np.asarray(ok, dtype=bool)
    w, m, lam_a = _wing_windows(lam, ok, lambda_rest_lya_vac_aa, z_abs)
    if int(np.count_nonzero(w)) < 12 or int(np.count_nonzero(m)) < max(
            cont_order + 2, 4):
        return [], 'Too few pixels in the wing windows/extension bands; the b envelope is not produced (no extrapolation)'
    need = 3 * 110                   # Per b: a 0.1 dex grid + golden section (~102 evaluations measured)
    if budget_left is not None and budget_left < need:
        return [], ('Evaluating the b envelope profile takes about %d evaluations, exceeding the remaining capacity %d of the shared C_BOOT_N_BUDGET pool: per F-95③, fall back to not produced and echo this reason (F-104④/T-74⑤)'
                    % (need, budget_left))
    lam_f, f_f, s_f = lam[w | m], flux[w | m], sigma[w | m]
    rows = []
    for b_kms in C_WING_B_GRID_KMS:
        lg, _coef, _D = _adopted_logn(lam_f, f_f, s_f, lambda_rest_lya_vac_aa,
                                      z_abs, float(b_kms), f_osc, cont_order)
        rows.append({'b_kms': float(b_kms), 'wing_logn': lg})
    return rows, None


def z_envelope(lam, flux, sigma, *, z_abs, z_err, lambda_rest_lya_vac_aa,
               f_osc, b_kms, cont_order=1, ok=None, budget_left=None):
    "F-99①'s z-window sensitivity echo (the minimal implementation of the P3d review): take three points for z within the window z_abs ± C_WING_Z_WIN_SIGMA·σ_z measured from the metal lines (lower end/pinned value/upper end, the lower end clamped to 0) and refit logN once each — the same estimator as family A (_adopted_logn joint initial fit + golden-section refinement), with spread = max−min echoed as logn_spread_over_z. **Sensitivity display only**: it does not enter err_source and is not an error of z (z_err goes through covariance separately, F-103③); the three refits are charged together to the same C_BOOT_N_BUDGET pool (F-95③): when the budget is insufficient ⇒ no fallback + a written reason. Returns (rows, reason); rows = [{'z_abs', 'wing_logn'}] (z ascending)."
    if z_err is None or not (math.isfinite(float(z_err))
                             and float(z_err) > 0):
        return [], ('z_err is unavailable (the user_z route or the metal-line rows lack a λ uncertainty): the ±C_WING_Z_WIN_SIGMA·σ_z window has no width, and the z-window sensitivity is not produced (F-99①)')
    lam = np.asarray(lam, dtype=float)
    flux = np.asarray(flux, dtype=float)
    sigma = np.asarray(sigma, dtype=float)
    ok = (np.isfinite(lam) & np.isfinite(flux) & np.isfinite(sigma)
          & (sigma > 0)) if ok is None else np.asarray(ok, dtype=bool)
    w, m, lam_a = _wing_windows(lam, ok, lambda_rest_lya_vac_aa, z_abs)
    if int(np.count_nonzero(w)) < 12 or int(np.count_nonzero(m)) < max(
            cont_order + 2, 4):
        return [], 'Too few pixels in the wing windows/extension bands; the z-window sensitivity is not produced (no extrapolation)'
    need = 3 * 110                   # Per z: a 0.1 dex grid + golden section (~102 evaluations measured)
    if budget_left is not None and budget_left < need:
        return [], ('Evaluating the z-window profile takes about %d evaluations, exceeding the remaining capacity %d of the shared C_BOOT_N_BUDGET pool: per F-95③, fall back to not produced and echo this reason (F-99①)'
                    % (need, budget_left))
    lam_f, f_f, s_f = lam[w | m], flux[w | m], sigma[w | m]
    dz = C_WING_Z_WIN_SIGMA * float(z_err)
    rows = []
    for z in (max(float(z_abs) - dz, 0.0), float(z_abs), float(z_abs) + dz):
        lg, _coef, _D = _adopted_logn(lam_f, f_f, s_f, lambda_rest_lya_vac_aa,
                                      z, float(b_kms), f_osc, cont_order)
        rows.append({'z_abs': float(z), 'wing_logn': lg})
    return rows, None


def absorber_gate_entry(**over):
    "F-98/F-105①'s system-grid assembly: the §4.2 key set always present, value keys default null/empty sets (F-94③'s none semantics; the T-72① discipline), and the caller overwrites by state."
    e = dict.fromkeys((
        'system_id', 'z_abs', 'z_err', 'z_source', 'class',
        'class_thresholds_dex', 'intervening_or_host', 'lambda_rest_lya_vac_aa',
        'wing_logn', 'wing_logn_err_lo', 'wing_logn_err_hi', 'wing_logn_alt',
        'wing_logn_alt_err_lo', 'wing_logn_alt_err_hi', 'wing_spread_dex',
        'wing_b_assumption_kms', 'b_source', 'cont_family_a', 'cont_family_b',
        'wing_snr_res', 'wing_n_pixels', 'blue_side_igm_masked',
        'n_lines_in_masked_absorbers', 'sat_flag', 'detect_sigma', 'reason',
        # logn_spread_over_z: F-99①' z-window sensitivity echo (an appended key, sensitivity display only;
        # the key is always present and null when not computed — F-94④'s key-set discipline, registered in docs/TECHNICAL.md)
        'logn_spread_over_z'))
    e.update({'metal_line_ids': [], 'metal_sat_flags': [], 'masked_ranges': [],
              'notes': [], 'err_source': {}, 'err_scope': {}, 'warnings': []})
    e.update(over)
    return e
