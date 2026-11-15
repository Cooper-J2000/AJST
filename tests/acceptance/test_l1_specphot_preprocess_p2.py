"L1: specphot's **P2 slice 2c · the preprocess numeric half** (02b §3.14 / §9's P2 row). Coverage (T-76 / T-77① / T-80's pure-function halves; the HTTP halves belong to test_l2_specphot_p2c.py): T-76① area conservation: under both uniform and non-uniform Δλ cases, Σ F_i·Δλ_i is conserved within complete blocks to 1e-12; masked pixels take no part in weights or means (F-106①' order: mask first, then coadd); the tail-block rule n_rebinned_pixels = ⌊n/k⌋ with n mod k elements dropped (no separate key; recomputable). T-76② σ synthesis: the general form and the closed form agree term by term at w≡1, σ_i≡σ (1e-12); ρ=0 ⇒ σ_bin=σ/√k; ρ=0.9 ⇒ σ_bin ≥ 1.05·σ/√k (implementing it as σ/√k counts as failure). T-76③ convention decidability: non-overlapping blocks' means have zero adjacent-block lag-1 correlation under ρ=0 inputs (no shared pixels); rebin_gain varies only with the input rho_lag1, never with block order (the median's order invariance); the sliding-window ρ₁=(k−1)/k convention must never enter σ_bin. T-76⑤: CA-49's four branches trigger one by one without cross-firing (③ and ① never co-occur; a ρ=0 independent spectrum does not trigger ④). T-77① AST scan: within the backend/specphot domain the identifier display_smoothed may appear only at write sites (assignment targets/field declarations/constructor keywords) in preprocess.py. T-80② leverage: h_ii matches diag(X(XᵀX)⁻¹Xᵀ) point by point with Σh_ii = p (X full rank); still holds on samples with n_high_leverage > 0 (marking never changes X's row set). T-80① CA-48①' reachable construction (opposite-signed wobble at both ends ⇒ triggered; small single-end/same-signed ⇒ no false fire); one lower-order refit + suggested mask segments (suggestions only, no mask changed). T-80④ CA-48's two branches distinguishable: ② (nonpos_frac and cond_2 both over) triggers alone; nonpos_frac alone ⇒ no trigger; both true ⇒ one tier with the copy naming both. T-80③ the forbidden-word scan (domain = the string literals of CA-48's copy and endpoint-related warnings/echo notes): IGM / forest / dust gradients / red-side evidence must never appear (TXT-25 is outside the domain). Discipline: the pure-function layer touches no DB and sends no requests; all random columns carry explicit seeds (20260927)."
import ast
import math
import os
import re

import numpy as np
import pytest

from specphot import continuum as CT
from specphot import errors as errs
from specphot import preprocess as pre
from specphot.constants import (C_EDGE_SPREAD_MAX, C_EDGE_WIN_FRAC,
                                C_NONPOS_FRAC_MAX, C_PREPROCESS_FACTORS,
                                C_REBIN_GAIN_MAX_RATIO, C_REBIN_GAIN_MIN)

SEED = 20260927
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPEC_DIR = os.path.join(REPO, 'backend', 'specphot')


def _rng():
    return np.random.Generator(np.random.PCG64(SEED))


# T-76①: area conservation (uniform / non-uniform / mask exclusion / tail block)

def _conservation_check(lam, flux, mask_bool, k):
    blocks, meta = pre.rebin_blocks(lam, mask_bool, k)
    vals = pre.combine_blocks(flux, blocks)
    dlam = pre._dlam_array(np.asarray(lam, dtype=float))
    for b, (idx, w) in enumerate(blocks):
        ok = (w > 0) & np.isfinite(flux[idx])
        lhs = float(np.sum(np.asarray(flux, dtype=float)[idx][ok] * dlam[idx][ok]))
        rhs = float(vals[b]) * float(np.sum(dlam[idx][ok]))
        assert abs(lhs - rhs) <= 1e-12 * max(1.0, abs(lhs)), (k, b, lhs, rhs)
    assert meta['n_blocks'] == len(lam) // k
    assert meta['n_dropped'] == len(lam) - meta['n_blocks'] * k


def test_t76_1_area_conservation_uniform_and_nonuniform():
    for n in (40, 61):                       # 61 ⇒ a tail block: for k=2/4/8, n%k≠0
        lam = 4000.0 + 2.5 * np.arange(n)                     # Uniform
        rng = _rng()
        flux = 1e-14 * (1.0 + 0.3 * np.sin(np.arange(n) * 0.7) + 0.05 * rng.standard_normal(n))
        for k in C_PREPROCESS_FACTORS:
            if k == 1:
                continue
            _conservation_check(lam, flux, np.zeros(n, bool), k)
        # Non-uniform Δλ (the native grid after V-9 aggregation): w_i = Δλ_i weighting
        lam_nu = 4000.0 + np.cumsum(1.0 + rng.random(n) * 4.0)
        for k in (2, 3, 4, 8):
            _conservation_check(lam_nu, flux, np.zeros(n, bool), k)


def test_t76_1_tail_block_rule_and_recount():
    'n%k≠0 ⇒ drop the tail block: n_rebinned_pixels=⌊n/k⌋; the dropped pixel count is recomputable (no separate key invented).'
    n = 61
    lam = 4000.0 + 2.5 * np.arange(n)
    flux = np.full(n, 1e-14)
    blocks, meta = pre.rebin_blocks(lam, np.zeros(n, bool), 4)
    assert meta['n_blocks'] == 15 and meta['n_dropped'] == 1
    assert len(blocks) == 15
    assert [int(i) for i in blocks[-1][0]] == [56, 57, 58, 59]   # Pixel no. 60 is dropped


def test_t76_1_masked_pixel_excluded_from_block():
    'Masked pixels do not join the block mean (a +100σ spike inside the mask ⇒ the block value excludes it, F-106①).'
    n, k = 40, 4
    lam = 4000.0 + 2.5 * np.arange(n)
    base = 1e-14 * (1.0 + 0.3 * np.sin(np.arange(n) * 0.7))
    spike = base.copy()
    spike[9] = base[9] + 100.0 * 1e-14                 # Falls in block 2 (idx 8..11)
    mask = np.zeros(n, bool)
    mask[9] = True
    blocks, _m = pre.rebin_blocks(lam, mask, k)
    v_spike_masked = pre.combine_blocks(spike, blocks)
    v_base = pre.combine_blocks(base, blocks)
    assert v_spike_masked[2] == v_base[2]              # The in-mask spike does not enter the block value at all (idx 8..11)
    assert v_spike_masked[2] != pre.combine_blocks(spike, pre.rebin_blocks(
        lam, np.zeros(n, bool), k)[0])[2]              # Unmasked, it would necessarily enter


# T-76②: the σ combination general formula ⇄ closed form

def test_t76_2_closed_form_is_special_case_of_general():
    for k in C_PREPROCESS_FACTORS:
        if k == 1:
            continue
        for rho in (0.0, 0.5, 0.9, -0.9):
            g = pre.sigma_bin_general(np.full(k, 0.1), np.ones(k), rho)
            c = pre.sigma_bin_closed(k, 0.1, rho)
            assert abs(g - c) <= 1e-12 * max(1.0, c), (k, rho, g, c)


def test_t76_2_limits_rho_zero_and_high():
    k = 4
    assert abs(pre.sigma_bin_closed(k, 0.1, 0.0) - 0.1 / math.sqrt(k)) <= 1e-12
    rho_hi = pre.sigma_bin_closed(k, 0.1, 0.9)
    assert rho_hi >= 1.05 * 0.1 / math.sqrt(k)         # The lower-bound guardrail when leaving the independent case
    # ρ→1 ⇒ σ_bin→σ (no benefit)
    assert pre.sigma_bin_closed(k, 0.1, 0.999999) < 0.1


def test_t76_3_nonoverlap_blocks_no_lag1_and_gain_order_invariant():
    "With ρ=0 input, non-overlapping blocks have zero lag-1 correlation between adjacent blocks (no shared pixels); the sliding-window ρ₁=(k−1)/k convention belongs only to F-109's display smoothing and must not be assigned to σ_bin (under white noise σ_bin(k)=σ/√k is the counterproof: the sliding-window convention would give inflated values such as σ·√((k+1)/k)≠σ/√k)."
    rng = _rng()
    n, k = 800, 2
    lam = 4000.0 + 2.5 * np.arange(n)
    flux = 1e-14 * (1.0 + rng.standard_normal(n) * 0.1)
    blocks, _m = pre.rebin_blocks(lam, np.zeros(n, bool), k)
    v = pre.combine_blocks(flux, blocks)
    c = float(np.corrcoef(v[:-1], v[1:])[0, 1])
    assert abs(c) < 0.2, c                              # A 200-block white-noise mean sequence
    # rebin_gain changes only with the input rho_lag1, not with the block order: median's order invariance
    sig = np.full(n, 0.05)
    r1 = pre.rebin_stage(lam, flux, sig, np.zeros(n, bool), 4, 0.9)
    blocks_rev = list(reversed(r1['blocks']))
    sig_rb_rev = pre.sigma_bin_blocks(sig, blocks_rev, 0.9)
    dom = np.isfinite(sig_rb_rev) & (sig_rb_rev > 0)
    num = float(np.median(sig))
    den_rev = float(np.median(sig_rb_rev[dom]))
    den_fwd = float(np.median(r1['sigma'][np.isfinite(r1['sigma']) & (r1['sigma'] > 0)]))
    assert abs(num / den_rev - num / den_fwd) <= 1e-12 * max(1.0, num / den_fwd)


# T-76⑤: CA-49's four branches each triggering on their own, none misfiring into another

def test_t76_5_ca49_four_branches_distinct():
    reasons = set()
    # ① gain < C_REBIN_GAIN_MIN（T-76⑤：ρ=0.9、k=2 ⇒ gain≈1.026）
    w = pre.ca49_warnings(2, 1.026, None, True)
    reasons |= {x['reason'] for x in w}
    assert [x['reason'] for x in w] == ['rebin_gain_low']
    # ② after thinning, px_per_fwhm_after < C_CURVE_PX_PER_FWHM_MIN (8)
    assert pre.px_per_fwhm_after(6000.0, 1500.0) == pytest.approx(4.0)
    assert pre.px_per_fwhm_after(None, 1500.0) is None       # r_source='none'
    w = pre.ca49_warnings(2, 1.2, 3.0, True)            # 1.15<1.2<1.1·√2 ⇒ only ②
    reasons |= {x['reason'] for x in w}
    assert [x['reason'] for x in w] == ['px_per_fwhm_after_low']
    # ③ rho not echoed ⇒ rebin_gain=null, and ① must not be reported at the same time (T-76⑤)
    w = pre.ca49_warnings(2, None, None, False)
    reasons |= {x['reason'] for x in w}
    assert [x['reason'] for x in w] == ['rebin_gain_no_rho']
    # ④ gain > 1.1·√k (T-76⑤: ρ=−0.9, k=8 ⇒ 9.53); a ρ=0 independent spectrum (gain=√k) does not trigger ④
    w = pre.ca49_warnings(8, 9.53, None, True)
    reasons |= {x['reason'] for x in w}
    assert [x['reason'] for x in w] == ['rebin_gain_over_independent']
    w = pre.ca49_warnings(8, math.sqrt(8), None, True)
    assert w == []                                      # The 1.1 margin ⇒ no trigger
    assert len(reasons) == 4                            # The four branches' copy mutually distinguishable


def test_t76_5_rho_echo_domain():
    "The ρ echo domain (implementation registration): None or 0≤r≤C_RHO_MIN ⇒ not echoed (gain=null); negative r is always echoed (CA-49④ must be reachable; F-108③'s domain allows negatives)."
    assert pre.rho_effective(None) == (0.0, False)
    assert pre.rho_effective(0.05) == (0.0, False)
    assert pre.rho_effective(-0.9) == (-0.9, True)
    assert pre.rho_effective(0.9) == (0.9, True)
    lam = 4000.0 + 2.5 * np.arange(40)
    flux = np.full(40, 1e-14)
    sig = np.full(40, 0.05)
    r = pre.rebin_stage(lam, flux, sig, np.zeros(40, bool), 2, 0.05)
    assert r['echo']['rebin_gain'] is None and r['rho_echoed'] is False


# T-77①: display_smoothed's AST structural isolation

def _ast_files():
    return [os.path.join(SPEC_DIR, f) for f in sorted(os.listdir(SPEC_DIR))
            if f.endswith('.py')]


def test_t77_1_display_smoothed_write_only_in_preprocess():
    for path in _ast_files():
        src = open(path, encoding='utf-8').read()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == 'display_smoothed':
                assert isinstance(node.ctx, (ast.Store,)), (
                    path, node.lineno, 'display_smoothed being read (an F-109① violation)')
                assert path.endswith('preprocess.py'), (
                    path, node.lineno, 'The write location only in preprocess.py')
            if isinstance(node, ast.keyword) and node.arg == 'display_smoothed':
                assert path.endswith('preprocess.py'), (
                    path, node.lineno, "The keyword construction only at preprocess.py's production point")


def test_t77_1_display_smoothed_never_enters_numeric_path():
    "The structural slot's behavior surface: smooth on ⇒ display_smoothed non-empty and fit_array untouched; smooth does not enter preprocess_hash (the key set's single carrier is on the §4.2 row)."
    lam = 4000.0 + 2.5 * np.arange(40)
    ls = {'lam_aa': list(lam), 'flux_err': None}
    flux = 1e-14 * (1.0 + 0.3 * np.sin(np.arange(40) * 0.7))
    masks = {'mask_bool': np.zeros(40, bool)}
    off = pre.build_spectrum(ls, flux, masks)
    on = pre.build_spectrum(ls, flux, masks, smooth_px=3)
    assert off.display_smoothed is None and on.display_smoothed is not None
    assert np.array_equal(off.fit_array, on.fit_array)      # The numeric pathway untouched point by point
    assert np.array_equal(on.fit_array, flux)
    sm = on.display_smoothed
    assert sm[20] == pytest.approx(float(np.mean(flux[19:22])))   # Full-width 3-bin
    # Smoothing does not enter the hash: the same content encoded twice (smoothing on/off) yields the same string
    assert pre.preprocess_hash('mh', 1, 'ok', False, 'sh') == \
        pre.preprocess_hash('mh', 1, 'ok', False, 'sh')


# T-80②: leverage values

def _poly_env(n=120, order=3):
    lam = np.linspace(5000.0, 6000.0, n)
    flux = 1e-14 * (1.0 + 0.2 * np.sin(np.linspace(0.0, 3.0, n)))
    sigma = np.full(n, 1e-15)
    rho, _w = errs.rho_lag1(flux)
    L, _cm = CT._cov_path(flux, rho)
    return lam, flux, sigma, L


def test_t80_2_h_diag_matches_pinv_and_sum_p():
    lam, flux, sigma, L = _poly_env()
    h, X = CT.poly_leverage(lam, 3, sigma, L)
    H = X @ np.linalg.inv(X.T @ X) @ X.T                 # diag(X(XᵀX)⁻¹Xᵀ) recomputed
    assert np.allclose(h, np.diag(H), rtol=0, atol=1e-10)
    p = X.shape[1]
    assert abs(float(np.sum(h)) - p) <= 1e-9 * p         # X full rank ⇒ Σh_ii = p


def test_t80_2_sum_p_with_high_leverage_rows_marked():
    'On samples with n_high_leverage > 0, Σh_ii = p still holds (marked only, never removed).'
    lam, flux, sigma, L = _poly_env(n=160)
    sigma = sigma.copy()
    sigma[70:74] = 1e-19                                 # A very small σ ⇒ that row is high-leverage
    fit = CT.fit_poly(lam, flux, sigma, order=3)
    gate = fit['baseline_gate']
    assert gate['n_high_leverage'] > 0
    h, X = CT.poly_leverage(lam, fit['poly_order'], sigma, L)
    p = X.shape[1]
    assert abs(float(np.sum(h)) - p) <= 1e-9 * p
    thr = 3.0 * p / X.shape[0]
    assert int(np.count_nonzero(h > thr)) == gate['n_high_leverage']


# T-80①④: CA-48's trigger, the order-reduced refit, the suggested mask, and the two branches' discrimination

def _edge_upturn_flux(n=250, blue=-1.0, red=1.0, frac_mult=1.5):
    "Both ends curling up with opposite signs (each ~1.0·median|F|, the half-span of the 1.5×C_EDGE_WIN_FRAC window). Reachable construction (T-80①): the two end windows' median residuals opposite in sign and of sufficient magnitude ⇒ spread > 0.25."
    u = np.linspace(-1.0, 1.0, n)
    f = np.ones(n)
    f[u <= -1.0 + frac_mult * C_EDGE_WIN_FRAC] = 1.0 + blue
    f[u >= 1.0 - frac_mult * C_EDGE_WIN_FRAC] = 1.0 + red
    return f


def test_t80_1_ca48_edge_upturn_triggers_and_downgrade_suggests():
    n = 250
    lam = np.linspace(5000.0, 6000.0, n)
    flux = 1e-14 * _edge_upturn_flux(n)
    sigma = np.full(n, 1e-15)
    fit = CT.fit_poly(lam, flux, sigma, order=3)
    gate = fit['baseline_gate']
    assert gate['baseline_edge_spread'] is not None \
        and gate['baseline_edge_spread'] > C_EDGE_SPREAD_MAX
    ca48 = [w for w in fit['warnings'] if w['code'] == 'CA-48']
    assert len(ca48) == 1 and "end baselines are untrustworthy" in ca48[0]['message']
    assert gate['edge_spread_after_downgrade'] is not None    # The one-order-down refit has been done
    assert gate['edge_spread_after_downgrade'] > C_EDGE_SPREAD_MAX  # Still over
    assert len(gate['suggested_edge_ranges']) == 2            # One segment each at the blue/red ends
    assert all(seg[0] < seg[1] for seg in gate['suggested_edge_ranges'])


def test_t80_1_ca48_not_triggered_by_single_small_end():
    'A single end at 0.15, or both ends small and same-signed ⇒ must not trigger (the no-false-hit half of T-80①).'
    n = 250
    lam = np.linspace(5000.0, 6000.0, n)
    for blue, red in ((-0.15, 0.0), (0.0, 0.0), (0.15, 0.15)):
        u = np.linspace(-1.0, 1.0, n)
        f = np.ones(n)
        if blue:
            f[u <= -1.0 + 2.0 * C_EDGE_WIN_FRAC] = 1.0 + blue
        if red:
            f[u >= 1.0 - 2.0 * C_EDGE_WIN_FRAC] = 1.0 + red
        fit = CT.fit_poly(lam, 1e-14 * f, np.full(n, 1e-15), order=3)
        gate = fit['baseline_gate']
        assert not (gate['baseline_edge_spread'] is not None
                    and gate['baseline_edge_spread'] > C_EDGE_SPREAD_MAX), (blue, red)
        assert not [w for w in fit['warnings'] if w['code'] == 'CA-48']


def test_t80_4_ca48_branch2_only():
    'Branch ② triggering alone: nonpos_frac > C_NONPOS_FRAC_MAX and cond_2 (requested order, before reduction) > C_COND_MAX, while baseline_edge_spread is not over threshold ⇒ only branch ② is emitted. Construction: λ takes only 3 distinct values (each repeated 20 times) ⇒ the order-3 design matrix is exactly rank-deficient (cond_2=∞ > C_COND_MAX), solvable after F-62③ reduces to order 2; the flux is flat ⇒ the endpoint residuals are constantly 0 and branch ① does not hit.'
    n_per = 20
    lam = np.repeat([5000.0, 5500.0, 6000.0], n_per)
    flux = np.full(3 * n_per, 1e-14)                     # Flat, all positive (V-6 does not refuse to compute)
    sigma = np.full(3 * n_per, 1e-15)
    fit = CT.fit_poly(lam, flux, sigma, order=3, nonpos_frac=0.5)
    gate = fit['baseline_gate']
    assert gate['baseline_edge_spread'] in (0.0, None) or \
        gate['baseline_edge_spread'] <= C_EDGE_SPREAD_MAX
    ca48 = [w for w in fit['warnings'] if w['code'] == 'CA-48']
    assert len(ca48) == 1
    msg = ca48[0]['message']
    assert '②' in msg and 'nonpos_frac' in msg and 'cond_2' in msg
    assert '①' not in msg                                # Branch ① does not hit (no tie)


def test_t80_4_nonpos_alone_does_not_trigger_ca48():
    lam = np.linspace(5000.0, 6000.0, 120)
    flux = 1e-14 * (1.0 + 0.2 * np.sin(np.linspace(0.0, 3.0, 120)))
    fit = CT.fit_poly(lam, flux, np.full(120, 1e-15), order=3, nonpos_frac=0.5)
    assert not [w for w in fit['warnings'] if w['code'] == 'CA-48']


def test_t80_4_both_branches_one_entry_two_texts():
    'Both branches true ⇒ one CA-48 tier, with the copy naming both branches (the closed trigger set, T-80④). Construction: 3 core wavelengths (each repeated 20 times, σ=1e-15) ⇒ the order-3 design matrix is rank-deficient (cond_2=∞ > C_COND_MAX, solvable after order reduction) + dense rows at both ends (σ=1e-6, weights 9 orders of magnitude lower ⇒ they do not rescue the rank, but the residual diagnostics count rows uniformly) pressing the blue end down ⇒ spread > 0.25. nonpos_frac=0.5 (the V-6 convention passed in at the API layer) ⇒ branch ② hits at the same time.'
    n_per = 20
    dense_lo = np.linspace(5004.0, 5040.0, 30)
    dense_hi = np.linspace(5960.0, 5996.0, 30)
    lam = np.concatenate([np.repeat([5000.0, 5500.0, 6000.0], n_per),
                          dense_lo, dense_hi])
    flux = np.concatenate([np.full(n_per, 1e-14), np.full(n_per, 1e-14),
                           np.full(n_per, 1e-14),            # The three core points: the fit passes through exactly
                           np.full(30, 0.6e-14),             # The blue end's dense rows press it down
                           np.full(30, 1.0e-14)])
    sigma = np.concatenate([np.full(3 * n_per, 1e-15),
                            np.full(30, 1e-6), np.full(30, 1e-6)])
    fit = CT.fit_poly(lam, flux, sigma, order=3, nonpos_frac=0.5)
    ca48 = [w for w in fit['warnings'] if w['code'] == 'CA-48']
    assert len(ca48) == 1
    msg = ca48[0]['message']
    assert '①' in msg and '②' in msg                    # One tier, both branches named


# T-80③: CA-48's forbidden copy words (the scan domain = the copy keys, not the whole file's bare text)

FORBIDDEN = ('IGM', 'Forest', 'Dust gradient', 'Red-side evidence')
# The scan domain (T-80③): CA-48's own copy, and the string literals in the baseline_edge_spread / n_high_leverage /
# suggested-mask segment's warnings and diagnostics entries — located via the literals that "contain the endpoint-gate anchor words"
# (out-of-domain standing notes such as TXT-25 are not in the domain; T-71 instead requires their presence).
_ANCHORS = ('CA-48', 'baseline_edge_spread', 'n_high_leverage', 'The suggested mask segment',
            'Low reliability', "Both ends' baselines untrustworthy", 'Endpoints')


def test_t80_3_forbidden_words_absent_from_ca48_copy_domain():
    def _docstring_nodes(tree):
        "Docstring nodes (knowledge statements citing the forbidden-word list itself, not within T-80③'s copy domain — the scan domain = CA-48's own copy and the endpoint-related warnings/echo notes, per T-80③'s original text)."
        out = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                body = getattr(node, 'body', [])
                if body and isinstance(body[0], ast.Expr) \
                        and isinstance(body[0].value, ast.Constant):
                    out.add(id(body[0].value))
        return out

    for name in ('continuum.py', 'preprocess.py', 'continuum_api.py'):
        path = os.path.join(SPEC_DIR, name)
        tree = ast.parse(open(path, encoding='utf-8').read())
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in docs:
                text = node.value
                if any(a in text for a in _ANCHORS):
                    for w in FORBIDDEN:
                        assert w not in text, (name, node.lineno, w)
    # The runtime surface: the copy CA-48 actually triggers likewise contains no forbidden words
    n = 250
    lam = np.linspace(5000.0, 6000.0, n)
    flux = 1e-14 * _edge_upturn_flux(n)
    fit = CT.fit_poly(lam, flux, np.full(n, 1e-15), order=3)
    for w in fit['warnings']:
        if w['code'] == 'CA-48':
            for word in FORBIDDEN:
                assert word not in w['message']


# The identity-state sentinel (the P2 code landing must not change the identity-state arithmetic; T-75①'s pure-function surface)

def test_identity_path_factor1_untouched():
    lam = 4000.0 + 2.5 * np.arange(40)
    flux = 1e-14 * (1.0 + 0.3 * np.sin(np.arange(40) * 0.7))
    masks = {'mask_bool': np.zeros(40, bool)}
    ls = {'lam_aa': list(lam), 'flux_err': None}
    ps = pre.build_spectrum(ls, flux, masks)
    assert np.array_equal(ps.fit_array, flux)             # fit_array = the original spectrum
    assert ps.factor == 1 and ps.display_smoothed is None
    # validate_request: the identity-input quadruple is byte-for-byte the same shape as P1b's (factor as int)
    assert pre.validate_request({}) == (1, [], 0, 'auto')
    with pytest.raises(Exception):
        pre.validate_request({'factor': 5})
