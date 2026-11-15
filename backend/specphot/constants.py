"The specphot constants table (spec 02 §7). Already landed in this module: §7.1 (zeropoints and unit conversions), §7.2 (passbands, curves, and the read side), §7.3 (the error budget), §7.4 (calibration and photometry pairing), and all of §7.7 (S0 input loading and fitting engines), plus §7.5's C_COND_MAX (F-50's pinv switch is needed by the fluxcal slice already) and §7.6's C_SPEC_PHOT_VERSION / C_CACHE_MAX / C_MAX_BANDS / C_ENDPOINT_TIMEOUT_S (the API-2 wiring completion; the heavy-tier timeout constant is consumed by the S2/S3/API-8 slices). §7.5's continuum lands with the continuum slice; the remaining subsections (§7.8 / §7.9's remainder) land with their own modules' slices. The air↔vacuum conversion has no numeric constant: always import wavconvert (02 §7.1's C_AIR2VAC row, forbidden line 5 — no hand-written formulas, no thresholds taken as expectations; the window lower bound uses wavconvert.CONVERT_MIN_A)."
import math as _math

# §7.1's zeropoints and unit conversions
C_AB_ZERO = 48.60                      # The AB zeropoint (the conventional value; writing m_AB(3631 Jy) == 0 is forbidden)
C_AB_MJY_ZERO = 16.4                   # The f_mjy ↔ m_AB zeropoint (the same value as the host's bands.js / extinction.py)
C_AB_LAM_ZERO = 2.4079482426801846     # 48.60 − 2.5·log10(c[Å/s]), AB's formulation in Fλ space (displays 2.408)
C_ST_ZERO = 21.10                      # The ST zeropoint, paired with ⟨Fλ⟩_ST and −5·log10(λ/5556 Å)
# The merged constant of the C_ST_ZERO row (the constant term of the −5·log10 λ_Å formulation, the full-precision carrier; displays 2.3762).
# Numerically it equals exactly 21.10 − 5·log10(5556) (the diff is 0.0 to machine precision, verified by measurement);
# §7.1 does not name it separately, and this name is an implementation-supplied one (T-52's asserted value).
C_ST_LAM_CONST = 2.376188814672112
C_AA_PER_S = 2.99792458e18             # c, Å/s (the SI's exact definition value)

# §7.2's passbands, curves, and the read side
C_MIN_PIXELS = 8                       # The minimum usable pixels within a passband (fewer ⇒ E-04 too_few_pixels)
C_OVERLAP_REJECT = 0.5                 # A passband-spectrum overlap ratio below this ⇒ E-04 no_overlap
C_OVERLAP_MIN = 0.95                   # An overlap ratio ∈ [REJECT, MIN) ⇒ keep + CA-05
C_CURVE_PX_PER_FWHM_MIN = 8            # The minimum nodes per FWHM of a curve (below ⇒ CA-01 px_per_fwhm_low)
C_DLAM_OVER_FWHM_MAX = 3.0             # After downsampling Δλ ≤ FWHM/this value; also the resolution-element factor when R is absent
C_MAX_SPECPOINTS = 20000               # The single-spectrum point-count gate (2e4; the catalog's measured maximum is 7,764)
C_MAX_UPLOAD_BYTES = 2_000_000         # The uploaded-text content gate (≈2 MB)
C_MAX_BODY_MB = 32                     # The request-body cap (the same source as the host's config.py; changing it to bypass is forbidden)
C_GAP_FACTOR = 5.0                     # Δλ greater than this value × this file's median Δλ ⇒ recorded into gaps[] (V-10)
C_FLUX_MEDIAN_MAX_CGS = 1e-13          # median(|F|)'s cgs plausibility upper bound (V-17 / F-14's first gate)
C_MAX_EXCLUDE = 32                     # The mask segment-count cap (Q-2 / V-13)
# Atmospheric absorption bands (can only be removed; interpolation forbidden; F-72①). The host's tell groups (frontend/js/spec_lines.js:53's
# [[6867,6884],[7594,7621]]) are fully covered by rows 1 and 3, so they are not registered again.
C_MASK_ABS_TABLE = [
    [6867.0, 6884.0, 'O2 B band'],
    [7550.0, 7700.0, 'O2 A band'],
    [7594.0, 7621.0, 'O2 A band fine structure'],
]
# Sky emission lines (the three [O I] airglow lines, center ±40 Å; F-72② / F-69)
C_MASK_EMIS_TABLE = [
    [5537.0, 5617.0, '[O I] 5577'],
    [6260.0, 6340.0, '[O I] 6300'],
    [6323.0, 6403.0, '[O I] 6363'],
]

# §7.7's S0 input loading, diagnostics enhancement, and fitting engines
C_MIN_UPLOAD_POINTS = 10               # The minimum data rows for uploads (= the host spectra.py's MIN_POINTS)
C_MAX_ANCHORS = 24                     # The manually added anchor-row cap (Q-25)
C_SESSION_INPUT_BUDGET_MB = 3          # The sessionStorage parameter budget (IA-11 / ST-12)
C_Z_TOL = 0.02                         # The tolerance between z_from_lines and the z in use (F-81 / CA-36)
C_LINE_MATCH_MIN = 3                   # The minimum matched-line count taking part in z_fit (F-81)
C_SHAPE_PERT_EPS = 0.05                 # The passband-shape perturbation's relative amplitude (RMS in ln λ, F-83)
C_SHAPE_PERT_P = 60                     # The passband-shape perturbation group count (F-83)
C_SKY_SIDE = 60.0                      # The sky-subtraction local-continuum sideband half-width (Å, F-86)
C_SKY_RESID_FLOOR = 0.7                # Only when the post-subtraction line-region residual RMS ≤ this value × the pre-subtraction RMS has it taken effect (CA-37)
C_FRAME_PROBE_MIN_SNR = 8              # The per-resolution-element S/N required by frame_probe (F-85)
C_DIFF_STEP = 1.4901161193847656e-08   # The numerical Jacobian's relative step (= √eps)
C_NFEV_MAX = 20000                     # max_nfev (the same value as the host's lightcurves.py)
C_MAX_STARTS = 4                       # The multi-start cap (the same number as the host's precedent, F-91⑤)
C_OPTIMALITY_MAX = 1e-6                # The first-order optimality post-hoc threshold (F-91⑦)
C_REL_NONLIN = 0.2                     # The non-linear gatekeeping dual thresholds (F-95②)
C_CHOLESKY_MAX = 20000                 # The AR(1) whitening point cap (beyond it switch to diag_infl, F-92③)
C_FD_REL = 1e-6                        # The derived-quantity finite-difference step (F-95①; never interchanged with C_DIFF_STEP)

# §7.3's error budget
C_SCALE_2ND_DIFF = 0.6052698             # The second-difference proxy consistency factor = C_MAD_SCALE/√6 (F-54)
C_MAD_SCALE = 1.4826022                  # The Gaussian MAD→σ consistency factor = 1/Φ⁻¹(0.75) (the mad_window branch)
C_MAD_WIN = 51                           # The mad_window branch's sliding-window point count (the second-difference branch uses no window)
C_RHO_MIN = 0.2                          # The AR(1) threshold: with r above it, integration errors multiply √((1+r)/(1−r)) (F-55)
C_SIGMA_STRIDE = 2                       # The second-difference stride j (the DER_SNR original setting as restated by L-46 Eq.(1))

# §7.4's calibration and photometry pairing
C_MAG_SANITY_LO = 12.0                   # m_syn's plausibility lower bound (out of range ⇒ CA-03 and the row yields no result)
C_MAG_SANITY_HI = 27.0                   # m_syn's plausibility upper bound
C_MAG_SANITY_WINDOW = 3.0                # direct's second gate: |Δm| beyond this ⇒ flux_scale_suspect
C_DT_TOL_TABLE = {                       # The measured-point pairing tolerance per source category (days, F-61)
    'grb_early': 1.0, 'grb_afterglow': 3.0, 'sn_platform': 10.0, 'other': 3.0,
}
C_DT_TOL_D = 0.5                         # The fallback when the category string is not found (not the other tier)
C_DT_INTERP_D = 15.0                     # The maximum interval (days) of measured points allowed to be compared via linear interpolation outside the tolerance
C_EXT_BANDAVG_EPS = 0.005                # The CA-23 threshold of the difference between band-averaged and monochromatic extinction (magnitudes)

# §7.5's continuum fitting (S2)
C_POLY_ORDER_MAX = 7                     # The Chebyshev order cap (F-62④ / Q-15)
C_COND_MAX = 1e8                         # Shared by two places: the poly design matrix's over-limit order reduction (F-62③; refusal at order 1 still over the limit is CA-20);
                                         # and F-50's band covariance C switching to pinv when over the limit
C_GRID_MAX_PER_AXIS = 120                # The grid's per-axis point cap (F-65 / ST-9)
C_GRID_EVAL_MAX = 20000                  # The per-model per-request evaluation cap (F-65 / ST-9)
C_DEGEN_RHO = 0.9                        # The parameter-correlation degeneracy threshold (F-64③ / F-93③ / T-15)
C_FTEST_ALPHA = 0.05                     # The nested F test's significance (F-29②)
C_BIC_MIN = 6                            # The non-nested ΔBIC "strong evidence" threshold (F-29④, an engineering value)
C_BB_BLUE_FRAC = 0.4                     # The blackbody blue-end extrapolation enablement ratio (F-31; consumed in the assembly slice)
C_MAX_MODELS = 6                         # S2's concurrent model count (Q-13)
C_BOOT_N = 200                           # The bootstrap default count (F-95②)
C_MAX_BOOT = 1000                        # The bootstrap's user-raisable cap (Q-15)
C_BOOT_N_BUDGET = 500                    # The per-request budget of all bootstrap/profile refits (Q-15 /
                                         # F-28 / F-95③; over budget falls back + boot_budget_applied + CA-44③)
C_HOST_EBV_MAX = 2.0                     # prescribe's allowed host E(B−V) cap (F-87/Q-32/CA-43)

# §7.6 (excerpt): the version stamp and cache
C_SPEC_PHOT_VERSION = '1.0.0'          # The convention version stamp (F-45; convention changes bump the version rather than writing compatibility code)
C_CACHE_MAX = 200                      # The result-cache entry cap (LRU, ST-3)

# §7.6: server-side gates (the API-2 wiring completion)
C_MAX_BANDS = 16                       # The per-request band-count cap (Q-1 / ST-7)
C_ENDPOINT_TIMEOUT_S = 2.0             # ST-5's light tier hard timeout: S1 (with 16 bands + anchored);
                                       # timeouts are always E-11 (§7.6: light 2 s / heavy 5 s; the heavy tier
                                       # enables at 5 s per §7.6's table values with the S2/S3/API-8 slices,
                                       # without inventing out-of-spec constant names)

# §7.9's preprocessing and robustness (§3.14; the two P1b read-side slices have landed; the rest enter with P2's consumers)
C_PREPROCESS_FACTORS = [1, 2, 3, 4, 6, 8]  # The coaddition factor's closed set (F-108①; the full set released since P2 slice 2c)
C_ERRCOL_BAD_FRAC = 0.5                # The non-finite σ point-fraction threshold ⇒ nonfinite (F-110① step 2)
C_ERRCOL_REL_SPREAD_TOL = 1e-3         # The relative-scatter tolerance (shared by F-110① steps 4/5, a single carrier)
C_CLIP_NSIGMA = 4.0                    # The σ clipping's outlier-candidate threshold (4 rather than 3: V-6's
                                       # "非正是常态"；F-111②）
C_CLIP_MAX_FRAC = 0.05                 # The candidate-removal fraction cap; beyond it ⇒ CA-47④ offers no removal
                                       # button (F-111③)
C_BASE_ITER = 2                        # The σ clipping's iteration count (§7.10's S3 table: the C_LINE_WIN /
                                       # C_BASE_SIDE / C_BASE_ITER rows; F-36/F-111②)
C_SMOOTH_BOX_MAX_PX = 7                # The plotting-smoothing kernel-length cap (for Q-33's form validation; the kernel length
                                       # C_SMOOTH_BOX_PX=3 belongs to a P2 consumer, landing with F-109)

# §7.9's P2 half (slice 2c: coaddition F-108 / plotting smooth F-109 / leverage endpoint F-112)
C_SMOOTH_BOX_PX = 3                    # The plotting-smoothing kernel length (full width, pixels) default (F-109①/U-51);
                                       # ⚠️ the scale precedent comes from L-52 Fig 3's display convention, not a recommended width
C_REBIN_TARGET_PER_FWHM = 2            # The target sampling = 2 points per resolution element (§7.9's only class-① item,
                                       # "two rebinned pixels per resolution element"，F-108④）
C_REBIN_GAIN_MIN = 1.15                # The rebin_gain lower gate (CA-49①: coaddition has essentially no benefit)
C_REBIN_GAIN_MAX_RATIO = 1.1           # The rebin_gain upper gate (CA-49④: gain > this × √k ⇒ negative ρ suspect)
C_LEVERAGE_K = 3.0                     # The leverage threshold: h_ii > K·p/n flags the "low-reliability end" (marked only, never removed;
                                       # Σh_ii=p always holds, F-112②/T-80②)
C_EDGE_SPREAD_MAX = 0.25               # baseline_edge_spread's warning threshold (CA-48①, F-112①④)
C_EDGE_WIN_FRAC = 0.08                 # The endpoint windows' share of the ln λ coverage (F-112①④)
C_NONPOS_FRAC_MAX = 0.10               # The non-positive flux fraction threshold, shared by two places (the main table's ⚑ and CA-48②'s
                                       # second branch; the same constant must not be split into two tellings, F-111⑤)

# §7.10's S3 line measurement (P3 slice 1, consumed by lines.py)
C_LINE_WIN = 40.0                       # The line region's default half-width in Å (before shifting, F-35)
C_BASE_SIDE = 25                        # Baseline points per side (F-36 / U-25)
C_LINE_SNR_MIN = 3.0                    # The per-"resolution element" S/N threshold (not per-pixel, not the line peak, F-68)
C_MAX_COMPONENTS = 3                    # A single line's maximum profile-component count (F-37)
C_COG_TOL_RATIO = 0.3                   # The column-density mutual-difference ratio of multiple lines of the same ion, beyond which the curve of growth is judged
                                        # Saturated ⇒ column_density downgraded to a lower limit (F-71/CA-27)

# §7.9's P3d damping wings and absorber systems (§3.13, 02b; consumed by diagnostics.py/lines_api.py)
# The classification's three thresholds (class-① items, literature-given: F-98③ hangs on L-52/L-53/L-54; mutually exclusive, seamless half-open intervals):
C_ABS_CLASS_DLA = 2e20                  # N ≥ 2e20 ⇒ dla
C_ABS_CLASS_SUBDLA = 1e19               # [1e19, 2e20) ⇒ sub_dla (the upper bound = the DLA threshold, seamless)
C_ABS_CLASS_LLS = 1.6e17                # [1.6e17, 1e19) ⇒ lls; below ⇒ class null
# The detection and AOD four thresholds (class-① validity conditions/conservative choices, not general gates: F-101①/T-71④):
C_ABS_DETECT_SIGMA = 5                  # The absorption feature's detection significance (σ, L-52②'s conservative 5σ for low-resolution grating spectra)
C_AOD_SNR_RES_MIN = 7                   # The per-resolution-element S/N for AOD's "overestimate <10%" to hold (L-55①);
                                        # ⚠️ must not be repurposed as the damping-wing gate (the wing uses C_WING_FIT_MIN_SNR)
C_AOD_SAMP_MIN = 2                      # The minimum samples per resolution element (L-55②)
C_AOD_F_CUT = 0.01                      # The Na(v) integration-kernel flux-ratio lower clamp (L-55③)
# The wing fitting and cross-linking eight items (class-③ engineering thresholds, 01 §5 — never invent literature for them, F-101①):
C_WING_B_KMS = 25.0                     # b's engineering default (F-99②'s third path; the literature's measured 21.5 belongs to that sightline and does not enter the constants)
C_WING_B_GRID_KMS = [10, 25, 50]        # b's sensitivity grid (display only, not into err_source, F-104④)
C_WING_Z_WIN_SIGMA = 3                  # z varying within the metal lines' ±3σ_z window (F-99①)
C_WING_RED_KMS = 3000.0                 # The wing window takes only Lyα's red side, 3000 km/s (F-99③: the blue side never enters residuals)
C_WING_FIT_MIN_SNR = 15.0               # The wing fitting's per-resolution-element S/N cap (F-99③)
C_WING_SPREAD_DEX = 0.15                # The dual-continuum families' log N difference warning threshold (CA-45, F-100③)
C_XLINK_MASK_MAX = 0.20                 # A single band's absorber-system-masked passband fraction cap (CA-46①)
C_SAT_DEPTH_FLOOR = 0.05                # The minimum line-center flux ratio for the saturation verdict (F-104①; τ₀=−ln0.05≈3 derivable in place)

# T-39's self-consistency is pinned once inside the module (tests assert again), guarding against slips:
assert C_OVERLAP_REJECT < C_OVERLAP_MIN
assert C_MIN_PIXELS <= C_MAX_SPECPOINTS
assert abs(C_DIFF_STEP - _math.sqrt(2.220446049250313e-16)) < 1e-16
assert C_DIFF_STEP < C_FD_REL
assert C_MAG_SANITY_LO < C_MAG_SANITY_HI
assert C_DT_TOL_D <= min(C_DT_TOL_TABLE.values())
assert abs(C_SCALE_2ND_DIFF - C_MAD_SCALE / _math.sqrt(6.0)) < 1e-7
assert C_SIGMA_STRIDE >= 2
assert abs(C_ST_LAM_CONST - (C_ST_ZERO - 5.0 * _math.log10(5556.0))) < 1e-12
# §7.5's S2 self-consistency (F-29④ / F-93③ / Q-15)
assert 0.0 < C_DEGEN_RHO < 1.0
assert 0.0 < C_FTEST_ALPHA < 1.0
assert C_BOOT_N <= C_BOOT_N_BUDGET <= C_MAX_BOOT * (C_MAX_MODELS - 1)
# §7.10's S3 self-consistency (F-35/F-36/F-68/F-71)
assert C_LINE_WIN > 0 and C_BASE_SIDE >= 2
assert C_LINE_SNR_MIN > 0 and C_MAX_COMPONENTS >= 1 and C_COG_TOL_RATIO > 0
# §7.9's absorber-family self-consistency (F-98③'s half-open intervals are seamless: LLS < SUBDLA < DLA; F-99/F-103)
assert 0 < C_ABS_CLASS_LLS < C_ABS_CLASS_SUBDLA < C_ABS_CLASS_DLA
assert C_ABS_DETECT_SIGMA > 0 and C_WING_FIT_MIN_SNR > 0
assert 0 < C_SAT_DEPTH_FLOOR < 1 and 0 < C_XLINK_MASK_MAX < 1
assert C_WING_B_KMS in C_WING_B_GRID_KMS and len(C_WING_B_GRID_KMS) == 3
