'specphot.preprocess — §3.14\'s preprocessing and robustness (the two P1b read-side slices + P2\'s numeric half, slice 2c). Design authorities: `Workplace_Agent/AJST-enrich/spec_x_filter_fuction_design_review/02b_optional-features-spec.md` (F-106…F-113, T-75/76/77/78/79/80, W-36/37/38) and `02_精简版_核心规格.md`\'s §4.2 preprocess{} row (the sole carrier of the key set and order), §5.2\'s Q-33/Q-34, §4.1\'s V-21/V-22, F-72, §7.9\'s constants table, §9\'s P1b/P2 rows. P1b\'s scope (as circumscribed by §9\'s P1b row): - Mask merging (F-107①): the four sources union into one boolean flag array before mask_hash is computed. Three kinds actually take effect: the atmospheric absorption table C_MASK_ABS_TABLE (F-72①, removable only), the sky emission table C_MASK_EMIS_TABLE (F-72②, removed by default), and user numeric segments (U-13\'s box selection + U-50\'s hand entry, the same user class). The absorber class (F-103①) belongs to P3d and this class stays an empty-array slot. - The error-column degradation verdict (F-110①/V-22): the six-value closed set errcol_verdict, a unique verdict order, stopping on first hit, echoing one value only; with n_err<30 the two relative-scatter steps are skipped and the final ok still raises CA-21. - Outliers (F-111②③/T-79③): C_BASE_ITER rounds of σ clipping only **find candidates** and echo n_outlier_flagged, never removing automatically; a candidate fraction > C_CLIP_MAX_FRAC ⇒ CA-47④ with no removal button offered. - F-80①–④\' canonical serialization\'s **sole carrier** is this file (F-113⑤\' single-carrier discipline; migrated from photometry.py, behavior byte-identical). P2\'s half (slice 2c, §9\'s P2 row / F-113⑥: F-108①②③⑤\' coaddition arithmetic and the three-key echo, F-109\'s plotting smooth, F-112\'s leverage-endpoint gate): - Coaddition (F-108): the factor closed set C_PREPROCESS_FACTORS (off-table ⇒ E-14 rebin_factor); within-block means (Δλ weighting = area conservation T-76①, degenerating to equal weights when a uniform grid\'s Δλ are all equal); the tail-block rule (n%k≠0 drops the tail block, n_rebinned_pixels=⌊n/k⌋); σ_bin\'s general form (w_i²σ_i² + 2Σw_iw_jσ_iσ_jρ^|j−i|)/(Σw)², with the closed form kept only as the w≡1, σ_i≡σ special-case self-check (T-76②, 1e-12); rebin_gain=σ/σ_bin a spectrum-level scalar, null + CA-49③ when ρ is not echoed. - The plotting smooth (F-109): the boxcar produces only display_smoothed (a structural bit side by side with the numeric arrays); the numeric path receives only fit_array; it enters no hash and never turns stale (byte-identical responses, T-77②③). - F-112\'s leverage-endpoint gate lives on the S2 poly side (continuum.py); this file carries only preprocess{}\'s S2 four-key echo slots; S1/API-2 has no F-62 baseline ⇒ that path does not apply (null). Implementation registrations (where the spec does not pin items, restated verbatim in slice 2c\'s report): - F-111②\' candidate search: S1 has no continuum baseline (F-36 belongs to S3), so P1b runs C_BASE_ITER rounds of iterative clipping on F-54\'s second-difference residuals (threshold C_CLIP_NSIGMA, robust scale = C_MAD_SCALE × median|r−median(r)|; triples spanning V-10 gaps do not participate, the F-97④ family\'s prerequisite). After S2/S3 land, this re-hangs on F-36\'s baseline residuals with the candidate semantics unchanged. - F-110③\' fallback branch\'s sigma_method takes _proxy_sigma\'s actual result per F-54\'s vocabulary (second_diff/mad_window); the original\'s parenthetical "mixed when some rows have the column" is read under V-8\'s ragged semantics, and this implementation\'s fallback abandons the whole column (a non-ok verdict ⇒ the column is untrustworthy; there is no "partial keeping"). - Q-33\'s errcol_choice vocabulary follows the original {auto, proxy, as_provided}; receiving as_provided when verdict=ok ⇒ E-14 (reason=errcol_choice, Q-33\'s "allowed only when the verdict is not ok"); receiving proxy when verdict=ok is synonymous with err_policy=\'force_proxy\' (no CA-47②; CA-47②\' trigger domain is verdict≠ok). - V-21\'s "verdict after resampling" lands with P2\'s coaddition arithmetic: per-band E-04 (no_overlap/too_few_pixels) after coaddition is still refused at row level in the integration layer; the under-resolution gate is at F-108④/CA-49②. - F-108③\' "not echoed" domain for ρ (implementation discretion): rho_lag1=None (unestimable, CA-21) or 0 ≤ r ≤ C_RHO_MIN (the positive side below the AR(1) threshold ⇒ F-55\'s white-noise exemption domain) ⇒ rebin_gain=null + CA-49③; **a negative r is always echoed** (F-108③\' "the domain may be negative" and CA-49④\' negative-ρ branch must stay reachable, T-76⑤\' ρ=−0.9 case). When ρ is not echoed, σ_bin\'s **propagation synthesis** takes ρ=0 (the same convention as F-55\'s existing white-noise exemption not inflating corr_infl over that domain), but the benefit claim (rebin_gain) stays null — what F-108③\' "never take the ρ=0 fallback" forbids is passing 0 off as a correlation estimate to claim a benefit, not forbidding downstream propagation from having numbers. - F-108②\' weights: w_i = Δλ_i (masked pixels get weight 0, F-106①\' order: mask first, then coadd); a block\'s representative wavelength = the unmasked pixels\' Δλ-weighted mean (discretion: the spec pins no representative-element rule). dlam_after_aa = the median Δλ of the complete blocks\' representative λ sequence ("describes complete blocks only"). - F-108③\' rebin_gain denominator: the spectrum-level scalar takes the median of all blocks\' σ_bin (the counterpart of the numerator\'s median(σ_i); the spec pins only "the denominator takes the general form\'s within-block synthesized value", with the cross-block median a discretion). - F-109\' response echo discretion: preprocess.smooth_px is always 0 in the response — smoothing is pure frontend drawing (F-109⑤), and the server does only Q-33\'s form validation (out of range E-14) and the display_smoothed structural bit; echoing the request value would make the smoothing-on/off responses (including the JSON export\'s raw text) differ, conflicting with T-77②③. - F-112\' CA-48② (nonpos_frac and cond_2 both over) is assembled by continuum.fit_poly (nonpos_frac passed in by API-3\'s fitting region); S1/API-2 has no F-62 baseline ⇒ the S2 four keys are always null/[].'
import hashlib
import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .constants import (C_MASK_ABS_TABLE, C_MASK_EMIS_TABLE, C_MAX_EXCLUDE,
                        C_PREPROCESS_FACTORS, C_ERRCOL_BAD_FRAC,
                        C_ERRCOL_REL_SPREAD_TOL, C_CLIP_NSIGMA, C_CLIP_MAX_FRAC,
                        C_BASE_ITER, C_SIGMA_STRIDE, C_MAD_SCALE,
                        C_SMOOTH_BOX_MAX_PX, C_GAP_FACTOR, C_SPEC_PHOT_VERSION,
                        C_REBIN_GAIN_MIN,
                        C_REBIN_GAIN_MAX_RATIO, C_CURVE_PX_PER_FWHM_MIN,
                        C_RHO_MIN)
from .reader import SpecLoadError

# F-110①' six-value closed set (the verdict order is this tuple's order; stop on first hit, echo one value only)
ERRCOL_VERDICTS = ('ok', 'all_zero', 'constant', 'nonfinite', 'negative',
                   'flat_relative')
# Q-33's vocabulary (the original closed set; U-53's either/or = proxy / as_provided, with auto the unconfirmed default)
ERRCOL_CHOICES = ('auto', 'proxy', 'as_provided')


# F-80①–④' canonical serialization (the sole carrier in the whole text; migrated from photometry.py, behavior byte-identical)

def f80_val(v):
    if v is None:
        return 'null'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return '"NaN"'
        if math.isinf(v):
            return '"Infinity"' if v > 0 else '"-Infinity"'
        return repr(float('%.12g' % v))
    if isinstance(v, str):
        return '"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"'
    if isinstance(v, dict):
        # F-80①: dicts serialize as "sorted (key, value) pairs" (applied recursively) — otherwise
        # a dict falls into the list branch yielding only key names, and the cache key would be insensitive to changes in
        # anchor_rows/custom_curves' values, hitting the wrong cache (ST-3).
        return '{' + ','.join(f80_val(k) + ':' + f80_val(v[k])
                              for k in sorted(v, key=str)) + '}'
    return '[' + ','.join(f80_val(x) for x in v) + ']'


def f80_hash(seq, n=12):
    return hashlib.sha256(('[' + ','.join(f80_val(v) for v in seq) + ']')
                          .encode('utf-8')).hexdigest()[:n]


# F-107①: the four mask kinds normalized (mask_hash computed only after unioning into a boolean flag array)

def _dedupe(segs):
    "Order-preserving deduplication (exactly identical segments; floats are the request's original values, compared after V-13 filtering)."
    out = []
    for s in segs:
        if s not in out:
            out.append(s)
    return out


def _v13_filter(segs, lam_min, lam_max):
    'V-13: each segment must have lo<hi and overlap the spectral coverage at least partially; degenerate/invalid segments are ignored and echoed (they do not enter the hash). Returns (the valid segments [[lo,hi],… ascending by (lo,hi)], the ignore count).'
    out, ignored = [], 0
    for seg in segs:
        try:
            lo, hi = float(seg[0]), float(seg[1])
        except (TypeError, ValueError, IndexError):
            ignored += 1
            continue
        if lo < hi and hi > lam_min and lo < lam_max:
            out.append([lo, hi])
        else:
            ignored += 1
    out.sort(key=lambda s: (s[0], s[1]))
    return out, ignored


def merge_masks(lam, user_ranges, absorber_ranges=None):
    "The five-kind union (F-107①). Returns a dict: abs / emis / user / absorber — each kind's V-13-filtered segment arrays (hash slots 1–4, with exactly duplicated segments deduplicated: the same segment declared twice via U-13 and U-50 does not change the mask or the hash, W-36); merged — the five kinds' union (the 5th slot; sorted and deduplicated without merging overlaps, with overlap dedup done naturally by the boolean array, n_masked_pixels counting pixels not segments); mask_bool — the bool[n] flag array (F-106③: no truncation, no interpolation, spectrum-length); n_masked — the total masked pixel count; n_ignored — the count of ignored user segments (echoed by CA-10). P1b's actually effective three kinds: abs/emis come from the constants table, removed by default per F-72①② (on spectra where they have no coverage overlap after V-13 filtering they are empty arrays ⇒ byte-identical to P1's empty slots, T-75① unbroken); absorber belongs to P3d (F-103①: the absorber-system mask's fifth kind — when U-48 is on and prerequisites hold, the identification path supplies the blue-side IGM segments; the in-catalog status quo lacks the prerequisites ⇒ always empty, every slot byte-identical to the P3c baseline, T-72① unbroken)."
    lam = np.asarray(lam, dtype=float)
    lam_min, lam_max = float(lam[0]), float(lam[-1])
    abs_segs, _ig1 = _v13_filter([[s[0], s[1]] for s in C_MASK_ABS_TABLE],
                                 lam_min, lam_max)
    emis_segs, _ig2 = _v13_filter([[s[0], s[1]] for s in C_MASK_EMIS_TABLE],
                                  lam_min, lam_max)
    user_segs, n_ignored = _v13_filter(user_ranges, lam_min, lam_max)
    user_segs = _dedupe(user_segs)                        # W-36: the same segment is never double-counted
    absorber_segs, _ig3 = _v13_filter([[s[0], s[1]] for s in
                                       list(absorber_ranges or [])],
                                      lam_min, lam_max)
    absorber_segs = _dedupe(absorber_segs)
    merged = _dedupe(sorted(abs_segs + emis_segs + user_segs + absorber_segs,
                            key=lambda s: (s[0], s[1])))
    if len(merged) > C_MAX_EXCLUDE:                       # F-107⑤: still bounded by this after the union
        raise SpecLoadError('E-07', f"After the union of the five mask classes, the number of segments {len(merged)} exceeds the upper limit {C_MAX_EXCLUDE}", reason='too_many_masks')
    mask_bool = np.zeros(lam.size, dtype=bool)
    for lo, hi in merged:
        mask_bool |= (lam >= lo) & (lam <= hi)
    return {'abs': abs_segs, 'emis': emis_segs, 'user': user_segs,
            'absorber': absorber_segs, 'merged': merged, 'mask_bool': mask_bool,
            'n_masked': int(np.count_nonzero(mask_bool)), 'n_ignored': n_ignored}


def mask_hash(masks, lam, spec_hash):
    "§4.2's mask_hash key order (the implementation carrier; the value domain = the segment arrays after V-13 filtering + the valid-pixel RLE). The four kinds of segment arrays (F-107① order: atmospheric/sky/user/absorber systems) → union → run-length encoding of the valid-pixel boolean array (the first run is always a false count) → spec_hash. P1 behavior is byte-compatible: when only the user kind is non-empty and the automatic tables hit zero, every slot matches P1."
    lam = np.asarray(lam, dtype=float)
    valid = ~np.asarray(masks['mask_bool'], dtype=bool)
    rle, cur, n = [], False, 0
    for v in valid:
        if bool(v) == cur:
            n += 1
        else:
            rle.append(n)
            cur, n = bool(v), 1
    rle.append(n)
    return f80_hash([masks['abs'], masks['emis'], masks['user'], masks['absorber'],
                     masks['merged'], rle, spec_hash])


def preprocess_hash(mask_hash_, factor, errcol_verdict_, errcol_accepted,
                    spec_hash, version=C_SPEC_PHOT_VERSION):
    "§4.2's preprocess_hash row (the sole carrier of the input set is that row): keys in order = {factor, mask_hash, errcol_verdict, errcol_accepted, spec_hash, 版本戳本身}; encoding details per F-80①–④. smooth_px is deliberately not in the key set (F-109⑤: smoothing does not enter the hash)."
    return f80_hash([factor, mask_hash_, errcol_verdict_, errcol_accepted,
                     spec_hash, version])


# F-110①: the error-column degradation verdict (a six-value closed set, a unique verdict order, stopping on first hit)

def errcol_verdict(flux, flux_err):
    "F-110①/V-22. The statistics domain = the **finite-σ rows** after V-3a's normalization, counted as n_err. The verdict order (unique, stopping on first hit, echoing one value only): 1 negative — any σ<0 (judged without counting). 2 nonfinite — the non-finite σ fraction > C_ERRCOL_BAD_FRAC (before 3–6: causes that make the whole column untrustworthy). 3 all_zero — median(|σ|)=0 (taken over finite rows). 4 constant — n_err≥30 and std(σ)/median(|σ|) < C_ERRCOL_REL_SPREAD_TOL. 5 flat_relative — evaluated only when median(|F|)>0 (the relative scatter of r_i=σ_i/|F_i| over the finite rows with |F_i|≥median(|F|); median(|F|)≤0 ⇒ this step cannot hit). 6 ok — none of the first five hit. With n_err<30 (the same number and convention as CA-21) ⇒ steps 4/5 are skipped; a final ok can still be written but must also raise CA-21 (ca21=True). No error column (flux_err=None) ⇒ 'ok', n_err=0 (F-110⑤: the proxy is the default pathway anyway; this verdict judges whether a present column is trustworthy). The extinction correction acts on wavelengths arriving at Earth (F-106①' order), so this verdict is invoked with flux_corr after extinction; a constant extinction factor leaves r_i's relative scatter unchanged and the verdict domain unaffected."
    if flux_err is None:
        return {'verdict': 'ok', 'n_err': 0, 'ca21': False}
    s = np.asarray([np.nan if e is None else float(e) for e in flux_err],
                   dtype=float)
    f = np.asarray(flux, dtype=float)
    n_total = s.size
    if n_total == 0:
        return {'verdict': 'ok', 'n_err': 0, 'ca21': False}
    fin = np.isfinite(s)
    n_err = int(np.count_nonzero(fin))

    def _out(v):
        return {'verdict': v, 'n_err': n_err, 'ca21': False}

    if bool(np.any(s[fin] < 0)):                          # Step 1
        return _out('negative')
    if (n_total - n_err) / n_total > C_ERRCOL_BAD_FRAC:   # Step 2
        return _out('nonfinite')
    if n_err == 0:                                        # All-non-finite was already caught by step 2
        return _out('nonfinite')
    sv = s[fin]
    med_abs = float(np.median(np.abs(sv)))
    if med_abs == 0.0:                                    # Step 3
        return _out('all_zero')
    if n_err >= 30:                                       # The sample-size rule: steps 4/5's decidable domain
        if float(np.std(sv)) / med_abs < C_ERRCOL_REL_SPREAD_TOL:
            return _out('constant')                       # Step 4 (conservative first)
        abs_f = np.abs(f[:n_total][fin])
        med_f = float(np.median(abs_f))
        if med_f > 0:
            sel = abs_f >= med_f
            r = sv[sel] / abs_f[sel]
            med_r = float(np.median(r))
            if med_r > 0 and float(np.std(r)) / med_r < C_ERRCOL_REL_SPREAD_TOL:
                return _out('flat_relative')              # Step 5
    ca21 = n_err < 30                                     # The final ok + the sample-size rule
    return {'verdict': 'ok', 'n_err': n_err, 'ca21': ca21}


# F-111②③: σ clipping only finds candidates (T-79③: the mask is unchanged before U-52's confirmation)

def outlier_candidates(lam, flux):
    "C_BASE_ITER rounds of σ clipping to find outlier candidates (marking only, never removing). S1 has no baseline (F-36 belongs to S3), so candidates are sought on F-54's second-difference residuals (registered in the module docstring): r_i = 2F_i − F_{i−j} − F_{i+j} (j=C_SIGMA_STRIDE), robust scale s = C_MAD_SCALE × median|r − median(r)| (≈ r's per-pixel σ), with |r−median(r)| > C_CLIP_NSIGMA × s judging a candidate; iterating C_BASE_ITER times (marked points exit the scale re-estimation). Triples spanning V-10 gaps do not participate (F-97④: the kernel-variance premise breaks on non-uniform grids). Fewer than 30 in-coverage points ⇒ undecidable (the same number and convention as CA-21), returning all zeros. Returns (n_flagged, segments, over_frac): segments — continuously marked pixels merged into [lo,hi] segments (the carrier of U-52's segment-by-segment confirmation, echoed in the CA-10/outlier_flagged warnings); over_frac — the pending-removal count > C_CLIP_MAX_FRAC × the in-coverage count (F-111③ ⇒ CA-47④, no removal button offered)."
    lam = np.asarray(lam, dtype=float)
    f = np.asarray(flux, dtype=float)
    n = f.size
    j = C_SIGMA_STRIDE
    if n < 2 * j + 1 or n < 30:
        return 0, [], False
    active = np.ones(n, dtype=bool)
    dlam = np.diff(lam)
    med_dlam = float(np.median(dlam)) if dlam.size else 0.0
    span = lam[2 * j:] - lam[:-2 * j]
    span_ok = np.zeros(n, dtype=bool)
    if med_dlam > 0:
        span_ok[j:-j] = span <= C_GAP_FACTOR * med_dlam
    flagged = np.zeros(n, dtype=bool)
    for _ in range(C_BASE_ITER):
        r = np.full(n, np.nan)
        r[j:-j] = 2.0 * f[j:-j] - f[:-2 * j] - f[2 * j:]
        r[~span_ok] = np.nan
        r[~active] = np.nan
        fin = np.isfinite(r)
        if int(np.count_nonzero(fin)) < 30:
            return 0, [], False
        med_r = float(np.median(r[fin]))
        s = C_MAD_SCALE * float(np.median(np.abs(r[fin] - med_r)))
        if s <= 0:
            break
        newly = fin & (np.abs(r - med_r) > C_CLIP_NSIGMA * s)
        if not bool(np.any(newly)):
            break
        flagged |= newly
        active &= ~newly
    n_flagged = int(np.count_nonzero(flagged))
    segments = []
    if n_flagged:
        idx = np.flatnonzero(flagged)
        start = prev = int(idx[0])
        for i in idx[1:]:
            i = int(i)
            if i == prev + 1:
                prev = i
                continue
            segments.append([float(lam[start]), float(lam[prev])])
            start = prev = i
        segments.append([float(lam[start]), float(lam[prev])])
    return n_flagged, segments, bool(n_flagged > C_CLIP_MAX_FRAC * n)


# F-108: the coaddition arithmetic (P2 slice 2c: within-block means/area conservation/the σ general form/rebin_gain/CA-49)

def _dlam_array(lam):
    'Per-pixel Δλ (internally the adjacent-midpoint form (λ_{i+1}−λ_{i−1})/2, one-sided at the ends), computed on the native grid after V-9 aggregation for non-uniform grids (F-108②: non-uniform is Δλ-weighted; uniform grids have identical Δλ ⇒ automatically degenerate to equal weights, both cases sharing the same arithmetic).'
    lam = np.asarray(lam, dtype=float)
    d = np.empty(lam.size, dtype=float)
    if lam.size == 1:
        d[0] = 1.0
        return d
    d[1:-1] = (lam[2:] - lam[:-2]) / 2.0
    d[0] = lam[1] - lam[0]
    d[-1] = lam[-1] - lam[-2]
    return d


def sigma_bin_general(sigma_i, w_i, rho):
    "F-108③'s **general form** (the only definition site in the whole text): σ_bin² = [Σ w_i²σ_i² + 2·Σ_{i<j} w_i w_j σ_i σ_j ρ^{j−i}] / (Σ w_i)², where w_i are the within-block weights (Δλ-weighted or equal), σ_i the per-pixel proxy σ (the F-54/F-97 path), and ρ = F-55's rho_lag1 estimated on the raw pixels (AR(1), domain (−1,1), may be negative)."
    s = np.asarray(sigma_i, dtype=float)
    w = np.asarray(w_i, dtype=float)
    sw = float(np.sum(w))
    if s.size == 0 or sw <= 0:
        return math.nan
    ws = w * s
    var = float(np.sum(ws ** 2))
    if rho and s.size > 1:
        ii, jj = np.triu_indices(s.size, k=1)
        var += 2.0 * float(np.sum(ws[ii] * ws[jj] * (float(rho) ** (jj - ii))))
    return math.sqrt(max(var, 0.0)) / sw


def sigma_bin_closed(k, sigma, rho):
    "F-108③'s closed form (the **special case** w≡1, σ_i≡σ, for self-checking only, asserted by T-76② to 1e-12): σ_bin² = σ²·[k + 2·Σ_{d=1}^{k−1}(k−d)·ρ^d] / k². ρ=0 ⇒ σ/√k; ρ→1 ⇒ σ_bin→σ (no benefit). Prohibition: rebin_gain must not be implemented as σ/√k."
    k = int(k)
    if k < 1:
        return math.nan
    s2 = float(sigma) ** 2 * (k + 2.0 * sum((k - d) * float(rho) ** d
                                            for d in range(1, k))) / (k * k)
    return math.sqrt(max(s2, 0.0))


def rebin_blocks(lam, mask_bool, factor):
    "F-108②'s blocking: the complete block list [(idx, w), …] + metadata. Tail-block rule (unique in the whole text): when n % k ≠ 0, **discard** the last tail block shorter than k ⇒ n_rebinned_pixels = ⌊n/k⌋; the number of dropped pixels gets no separate key (both n and k are echoed ⇒ recomputable), stated in the TXT-27 summary line. Masked pixels get weight 0 (F-106① ordering: mask first, then coadd ⇒ masked pixels do not enter block means, otherwise already-removed spikes would leak into the result with 1/k weight). w_i = Δλ_i (uniform grids automatically degenerate to equal weights; T-76①'s two area-conservation cases share the same source)."
    lam = np.asarray(lam, dtype=float)
    valid = ~np.asarray(mask_bool, dtype=bool)
    dlam = _dlam_array(lam)
    k, n = int(factor), lam.size
    n_blocks = n // k
    blocks = []
    for b in range(n_blocks):
        idx = np.arange(b * k, (b + 1) * k)
        w = dlam[idx] * valid[idx]
        blocks.append((idx, w))
    meta = {'k': k, 'n': int(n), 'n_blocks': n_blocks,
            'n_dropped': int(n - n_blocks * k), 'dlam': dlam}
    return blocks, meta


def combine_blocks(values, blocks):
    "Weighted average per rebin_blocks' blocks (F: within-block mean; λ: the block's representative wavelength). No valid contribution (all masked/all non-finite) ⇒ NaN; non-finite values exit the weights together with masked pixels and the weights renormalize (the area-conservation assertion domain = complete blocks unmasked and finite, T-76①)."
    v = np.asarray(values, dtype=float)
    out = np.full(len(blocks), np.nan)
    for b, (idx, w) in enumerate(blocks):
        ok = (w > 0) & np.isfinite(v[idx])
        if not bool(np.any(ok)):
            continue
        out[b] = float(np.sum(v[idx][ok] * w[ok]) / float(np.sum(w[ok])))
    return out


def sigma_bin_blocks(sigma_px, blocks, rho):
    "Per-block σ_bin (F-108③'s general form substituted per block; masked/non-finite-σ pixels take no part in the weights)."
    s = np.asarray(sigma_px, dtype=float)
    out = np.full(len(blocks), np.nan)
    for b, (idx, w) in enumerate(blocks):
        ok = (w > 0) & np.isfinite(s[idx])
        if not bool(np.any(ok)):
            continue
        if not bool(np.all(ok)):
            # F-108③: keep the original within-block indices passing w=0 (non-finite-σ pixels set w=0), with the ρ^{j−i} exponents
            # computed on the original indices, never compressing the order (compression would change the correlation terms' j−i)
            w = np.where(ok, w, 0.0)
            sv = np.where(np.isfinite(s[idx]), s[idx], 0.0)
            out[b] = sigma_bin_general(sv, w, rho)
        else:
            out[b] = sigma_bin_general(s[idx], w, rho)
    return out


def rho_effective(rho):
    "F-108③'s valid-domain adjudication of ρ (the implementation registration is in the module docstring): when rho_lag1 is not echoed (None, or the positive-side white-noise exemption domain 0 ≤ r ≤ C_RHO_MIN) ⇒ propagation synthesis takes 0.0 and the benefit cannot be claimed; negative r is always echoed (CA-49④ must be reachable). Returns (rho_eff, rho_echoed)."
    if rho is None or (0.0 <= float(rho) <= C_RHO_MIN):
        return 0.0, False
    return float(rho), True


def px_per_fwhm_after(fwhm_aa, dlam_after_aa):
    "The effective samples per resolution element after resampling (the verdict quantity of F-108④'s lower-bound gate). When the instrument FWHM is unavailable (r_source='none', the current whole-catalog state of F-69) ⇒ None ⇒ the gate cannot be evaluated ⇒ coadding remains usable but must carry CA-47③; with fwhm known = FWHM/Δλ_after (the dual statement of Δλ ≤ FWHM/C_DLAM_OVER_FWHM_MAX)."
    if fwhm_aa is None or not dlam_after_aa or dlam_after_aa <= 0:
        return None
    return float(fwhm_aa) / float(dlam_after_aa)


def rebin_stage(lam, flux, sigma_px, mask_bool, factor, rho):
    "F-108②③⑤' coaddition main path (one entry for API-2/API-3), returning a dict: lam / flux / sigma / mask_bool — the post-resample grid (PreprocessedSpectrum's new form); n_rebinned_pixels / n_dropped / dlam_after_aa / rebin_gain — §4.2's echo keys; rho_eff / rho_echoed — ρ's valid-domain adjudication (the discretion registered in the docstring); blocks — the block table (the same weights can be applied to other arrays, e.g. the uncorrected flux's delta_a comparison); echo — response_block's rebin four keys. rebin_gain = median(σ_i)/median(σ_bin): the numerator takes the median(σ_i) over in-coverage finite unmasked rows (conservative, not the max σ_i), the denominator the median of all blocks' σ_bin (a spectrum-level scalar); ρ not echoed ⇒ null (the key present, F-108③). factor=1 never enters this function (the identity-state short-circuit is at the caller)."
    blocks, meta = rebin_blocks(lam, mask_bool, factor)
    lam_rb = combine_blocks(np.asarray(lam, dtype=float), blocks)
    flux_rb = combine_blocks(flux, blocks)
    rho_eff, rho_echoed = rho_effective(rho)
    sig_rb = sigma_bin_blocks(sigma_px, blocks, rho_eff)
    mb = np.asarray(mask_bool, dtype=bool)
    mask_rb = np.array([bool(np.all(mb[idx])) for idx, _w in blocks], dtype=bool)
    # dlam_after_aa: the median Δλ of the complete blocks' representative λ sequence ("describes complete blocks only", F-108②)
    dlam_after = (float(np.median(np.diff(lam_rb[np.isfinite(lam_rb)])))
                  if np.count_nonzero(np.isfinite(lam_rb)) > 1
                  else float(np.median(meta['dlam']) * factor))
    # rebin_gain: a spectrum-level scalar (F-108③' sole definition site; ρ not echoed ⇒ null)
    s_all = np.asarray(sigma_px, dtype=float)
    dom = np.zeros(s_all.size, dtype=bool)
    for idx, w in blocks:
        dom[idx[w > 0]] = True
    dom &= np.isfinite(s_all)
    num = float(np.median(s_all[dom])) if bool(np.any(dom)) else None
    fin = sig_rb[np.isfinite(sig_rb) & (sig_rb > 0)]
    den = float(np.median(fin)) if fin.size else None
    gain = None
    if rho_echoed and num is not None and num > 0 and den is not None and den > 0:
        gain = num / den
    echo = {'n_rebinned_pixels': int(meta['n_blocks']),
            'n_dropped': int(meta['n_dropped']),
            'dlam_after_aa': dlam_after,
            'rebin_gain': gain, 'px_per_fwhm_after': None}
    return {'lam': lam_rb, 'flux': flux_rb, 'sigma': sig_rb, 'mask_bool': mask_rb,
            'blocks': blocks, 'rho_eff': rho_eff, 'rho_echoed': rho_echoed,
            'echo': echo, 'k': int(factor)}


def ca49_warnings(factor, rebin_gain, px_per_fwhm_after, rho_echoed):
    'CA-49\'s closure trigger set (the §5.4 table: four branches, any holding when factor>1), with each branch\'s wording distinguishable (③④ must not also be written as "essentially no benefit"). ③ (ρ not echoed ⇒ rebin_gain=null) and ① never co-occur: with null, ① cannot be judged (T-76⑤). Side-by-side comparison on the same screen requires the same preprocess_hash (F-107③/F-29①).'
    k = int(factor)
    out = []
    tail = ('Echoed on screen together with curve_nodes and px_per_fwhm_after; comparing the two factors side by side requires the same preprocess_hash (F-107③/F-29①)')
    if not rho_echoed:
        out.append({'code': 'CA-49', 'reason': 'rebin_gain_no_rho',
                    'message': f"Benefit cannot be claimed (CA-49③): no correlation estimate (rho_lag1 not echoed back) ⇒ rebin_gain=null; coadding remains usable but no benefit claim is made (F-108③); {tail}"})
        return out
    if rebin_gain is not None and rebin_gain < C_REBIN_GAIN_MIN:
        out.append({'code': 'CA-49', 'reason': 'rebin_gain_low',
                    'message': f"This coaddition has essentially no benefit (CA-49①): rebin_gain={rebin_gain:.3g} < C_REBIN_GAIN_MIN={C_REBIN_GAIN_MIN}; the reduction in random error does not offset the coarsening of passband sampling (F-108⑤); {tail}"})
    if px_per_fwhm_after is not None and px_per_fwhm_after < C_CURVE_PX_PER_FWHM_MIN:
        out.append({'code': 'CA-49', 'reason': 'px_per_fwhm_after_low',
                    'message': f"Already coarsened to under-resolution (CA-49②): after resampling px_per_fwhm_after={px_per_fwhm_after:.3g} < C_CURVE_PX_PER_FWHM_MIN={C_CURVE_PX_PER_FWHM_MIN}; the difference from factor=1 may mainly come from the sampling methodology (F-108④); {tail}"})
    if rebin_gain is not None \
            and rebin_gain > C_REBIN_GAIN_MAX_RATIO * math.sqrt(k):
        out.append({'code': 'CA-49', 'reason': 'rebin_gain_over_independent',
                    'message': f"Benefit exceeds the independent case ⇒ the correlation estimate is suspect (CA-49④): rebin_gain={rebin_gain:.3g} > C_REBIN_GAIN_MAX_RATIO·√k={C_REBIN_GAIN_MAX_RATIO * math.sqrt(k):.3g}; negative ρ makes σ_bin < σ/√k (F-108③); {tail}"})
    return out


# F-109: the plotting smooth (structural isolation: it produces only display_smoothed; the numeric path receives only fit_array)

def _boxcar_display(flux, px):
    "F-109①'s box-smoothing arithmetic (full-width px elements, the mean of finite values within a per-point window). The result is only a display_smoothed structural bit (within T-77①'s AST scan domain it appears in this file only at its write site), never into any hash, export, or numeric path."
    f = np.asarray(flux, dtype=float)
    h = max(int(px) // 2, 0)
    out = np.full(f.size, np.nan)
    for i in range(f.size):
        seg = f[max(0, i - h):min(f.size, i + h + 1)]
        ok = np.isfinite(seg)
        if bool(np.any(ok)):
            out[i] = float(np.mean(seg[ok]))
    return out


# Q-33: preprocess{}'s request-form validation + the P1b phase gate (A-3/E-13)

def validate_request(pp):
    "Q-33's form validation, returning (factor, ranges, smooth_px, errcol_choice). factor ∈ C_PREPROCESS_FACTORS (off-table ⇒ E-14 rebin_factor; the full set released since P2 slice 2c, with the closed set guaranteeing sigma_bin's correlation kernel, preprocess_hash, and k in one-to-one correspondence, F-108①). ranges: each segment lo<hi and finite (E-14 preprocess_range), per class ≤ C_MAX_EXCLUDE (E-07 too_many_masks, Q-2). smooth ∈ {false} ∪ [1, the cap] (Q-33): a JSON true is not in the set ⇒ E-14; enabled values get only form validation and the display_smoothed structural bit (F-109), consumed by neither the numeric path nor the hash (byte-identical responses, T-77②③). errcol_choice ∈ ERRCOL_CHOICES."
    factor_raw = pp.get('factor', 1)
    try:
        factor = float(factor_raw)
    except (TypeError, ValueError):
        factor = None
    factor_k = None
    if factor is not None and math.isfinite(factor):
        for k in C_PREPROCESS_FACTORS:
            if factor == k:
                factor_k = int(k)
                break
    if factor_k is None:
        raise SpecLoadError('E-14', f"The coaddition factor {factor_raw!r} is not in the closed set {list(C_PREPROCESS_FACTORS)} (F-108①)",
                            reason='rebin_factor')
    ranges = pp.get('ranges') or []
    if not isinstance(ranges, list):
        raise SpecLoadError('E-14', 'preprocess.ranges must be an array (Q-33)',
                            reason='preprocess_range')
    if len(ranges) > C_MAX_EXCLUDE:
        raise SpecLoadError('E-07', f"The number of preprocess.ranges segments exceeds the upper limit {C_MAX_EXCLUDE} (the per-class constraints of Q-2)",
                            reason='too_many_masks')
    norm_ranges = []
    for seg in ranges:
        try:
            lo, hi = float(seg[0]), float(seg[1])
        except (TypeError, ValueError, IndexError):
            raise SpecLoadError('E-14', f"The preprocess.ranges segment {seg!r} must be [lo, hi] with lo<hi (Q-33)",
                                reason='preprocess_range')
        if not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
            raise SpecLoadError('E-14', f"The preprocess.ranges segment [{lo}, {hi}] is invalid: it must be finite with lo<hi (Q-33)",
                                reason='preprocess_range')
        norm_ranges.append([lo, hi])
    smooth = pp.get('smooth', False)
    smooth_px = 0
    if smooth is not False and smooth is not None:
        if isinstance(smooth, bool):
            raise SpecLoadError('E-14', f"preprocess.smooth={smooth!r} invalid: it must be false or an integer within [1, C_SMOOTH_BOX_MAX_PX] (the closed set of Q-33 does not include the boolean true)",
                                reason='bad_enum')
        try:
            smooth_num = float(smooth)
        except (TypeError, ValueError):
            smooth_num = None
        if smooth_num is None or smooth_num != int(smooth_num) \
                or not (1 <= smooth_num <= C_SMOOTH_BOX_MAX_PX):
            raise SpecLoadError('E-14', f"preprocess.smooth={smooth!r} invalid: it must be false or an integer within [1, {C_SMOOTH_BOX_MAX_PX}] (Q-33)", reason='bad_enum')
        smooth_px = int(smooth_num)
    choice = pp.get('errcol_choice', 'auto')
    if choice not in ERRCOL_CHOICES:
        raise SpecLoadError('E-14', f"preprocess.errcol_choice={choice!r} invalid: the closed set of values is {list(ERRCOL_CHOICES)} (Q-33)",
                            reason='bad_enum')
    return factor_k, norm_ranges, smooth_px, choice


# F-106④: PreprocessedSpectrum (the sole data entry of S1/S2/S3)

@dataclass
class PreprocessedSpectrum:
    "F-106④' field set. The mask is a boolean flag array (③: no truncation, no interpolation, equal length); with factor>1 this structure holds the **post-resample grid** (lam_aa/flux/flux_err/mask_bool/fit_array all being the complete blocks' coaddition products, with flux_err=the per-block σ_bin), and with factor=1 it is point-identical to LoadedSpectrum (the identity state, T-75①). fit_array is the numeric path's sole entry (S1/S2/S3's function signatures accept only it); display_smoothed is F-109's structural bit: the box smoothing is written only, never read (within T-77①' AST scan domain it appears in this file only at its write site), never into any hash or export. The convention declarations (curve_kind/mag_system/weighting/lambda_frame/the extinction convention) do not enter this structure — passed through as LoadedSpectrum carries them (F-106⑤: preprocessing is not a second convention path)."
    lam_aa: np.ndarray
    flux: np.ndarray
    flux_err: Optional[list]
    mask_bool: np.ndarray
    factor: int
    fit_array: np.ndarray
    display_smoothed: Optional[np.ndarray] = None
    hashes: dict = field(default_factory=dict)


def build_spectrum(ls, flux_corr, masks, factor=1, rebin=None, smooth_px=0):
    "LoadedSpectrum + extinction-corrected flux + the mask union → PreprocessedSpectrum. When factor>1, rebin is replaced by rebin_stage(...)'s product on this structure's grid (S1/S2/S3 only see the resampled data, F-106④'s sole entry); with smooth_px>0, display_smoothed is additionally produced (F-109①, side by side with the numeric array, never flowing back into fit_array)."
    lam = np.asarray(ls['lam_aa'], dtype=float)
    fc = np.asarray(flux_corr, dtype=float)
    if rebin is not None and factor > 1:
        lam_a = rebin['lam']
        flux_a = rebin['flux']
        err = [None if not math.isfinite(v) else float(v) for v in rebin['sigma']]
        mask_a = rebin['mask_bool']
        fit_a = rebin['flux']
    else:
        lam_a, flux_a, fit_a = lam, fc, fc
        err = ls['flux_err']
        mask_a = masks['mask_bool']
    disp = _boxcar_display(flux_a, int(smooth_px)) if smooth_px else None
    return PreprocessedSpectrum(
        lam_aa=lam_a,
        flux=flux_a,
        flux_err=err,
        mask_bool=mask_a,
        factor=int(factor),
        fit_array=fit_a,
        display_smoothed=disp,
        hashes={},
    )


def response_block(masks, mask_h, pp_h, factor, identity, verdict, accepted,
                   n_outlier, outlier_over, rebin=None, s2=None):
    "§4.2's preprocess{} 18 keys (the sole carrier of the key set and key order is that row; in the identity state each key takes its default and omitting keys is forbidden). rebin = rebin_stage's echo (given when factor>1) covers the four coaddition keys; s2=dict(n_high_leverage, baseline_edge_spread, edge_spread_after_downgrade, suggested_edge_ranges) is given only on API-3 requests with a poly fit (F-112 belongs to the S2 poly path), while S1/API-2 and API-3 without poly take null/[] (the path does not apply: S1 has no F-62 baseline, the §4.2 row's original text). smooth_px is always 0 (F-109⑤ pure frontend drawing; the response is byte-identical with smoothing on or off, T-77②③)."
    reb = rebin or {}
    factor = int(factor)
    s2 = s2 or {}
    return {
        'factor': factor,
        'n_rebinned_pixels': int(reb.get('n_rebinned_pixels', 0)),
        'rebin_gain': (1 if factor == 1 else
                       (None if not reb else reb.get('rebin_gain'))),
        'dlam_after_aa': reb.get('dlam_after_aa'),
        'px_per_fwhm_after': reb.get('px_per_fwhm_after'),
        'mask_ranges': masks['merged'],
        'n_masked_pixels': masks['n_masked'],
        'mask_hash': mask_h,
        'preprocess_hash': pp_h,
        'identity': bool(identity),
        'errcol_verdict': verdict,
        'errcol_accepted': bool(accepted),
        'smooth_px': 0,
        'n_outlier_flagged': int(n_outlier),
        'n_high_leverage': (None if not s2 else s2.get('n_high_leverage')),
        'baseline_edge_spread': (None if not s2 else s2.get('baseline_edge_spread')),
        'edge_spread_after_downgrade': (None if not s2 else
                                        s2.get('edge_spread_after_downgrade')),
        'suggested_edge_ranges': (list(s2['suggested_edge_ranges'])
                                  if s2.get('suggested_edge_ranges') else []),
    }
