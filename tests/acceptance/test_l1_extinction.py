'L1: the P92 extinction convention (k_λ = Rv·P92(λ), Rv=3.1) and the optical-window guardrail. The convention (AGENTS.md §5\'s table + docs/ops-history/extinction-and-caches.md): Galactic extinction correction is uniformly CSFD E(B-V) + the Pei(1992) extinction law + Rv=3.1, with A_λ = Rv·P92(λ)·E(B-V). The engine computes rows with gext_corr not true and writes the products into the derived columns (gext_Alambda / mag_gextcor* / flux_density_gextcor*), **never touching gext_corr** — that flag only describes whether the ingested authoritative value was already corrected (the maintainer\'s 2026-11-06 ruling), with "computed by this catalog" reflected by the derived columns\' presence. The reference implementation: dust_extinction.shapes.P92 — production code calls exactly it, and here it is called once independently for cross-validation (guarding against changes like an altered RV, a wrong wavelength unit, or a cache key mix-up).'
import pytest

import astropy.units as u
from dust_extinction.shapes import P92

import extinction as ex

RV = 3.1


def _ref_coeff(wl_a):
    "Independent reference: calling dust_extinction's P92 shape function directly"
    return float(RV * P92()(wl_a * u.AA))


# ── k_λ = Rv·P92(λ) ────────────────────────────────────────────────────

def test_rv_is_3_1():
    assert ex.RV == RV


@pytest.mark.parametrize('wl', [1000.0, 3000.0, 5500.0, 6564.6, 12000.0, 22000.0])
def test_dust_coeff_matches_p92(wl):
    assert ex.dust_coeff(wl) == pytest.approx(_ref_coeff(wl), rel=1e-9)


def test_dust_coeff_is_cached_but_stable():
    'Cached by wavelength; repeated calls must return the same value'
    a = ex.dust_coeff(4400.0)
    b = ex.dust_coeff(4400.0)
    assert a == b


def test_p92_range_matches_the_model():
    lo, hi = ex.p92_wavelength_range()
    x = P92().x_range
    assert lo == pytest.approx(1e4 / float(x[1]))
    assert hi == pytest.approx(1e4 / float(x[0]))


def test_dust_coeff_zero_outside_p92_domain():
    'Outside the domain (radio/X-ray), dust extinction is negligible; coefficient 0 = no correction applied'
    _, hi = ex.p92_wavelength_range()
    assert ex.dust_coeff(hi * 1.0001) == 0.0     # Longer than the upper limit (radio)
    assert ex.dust_coeff(1e9) == 0.0
    assert ex.dust_coeff(1.0) == 0.0             # Shorter than the lower limit (X-ray)


@pytest.mark.parametrize('bad', [None, 0, -1.0, -5500.0, 'abc', '', []])
def test_dust_coeff_none_when_wavelength_unusable(bad):
    assert ex.dust_coeff(bad) is None


# ── A_λ = k·E(B-V) ─────────────────────────────────────────────────────

def test_compute_alambda_is_linear_in_ebv():
    ebv = 0.123
    k = ex.dust_coeff(5500.0)
    assert ex.compute_alambda(ebv, 5500.0) == pytest.approx(k * ebv, rel=1e-12)


def test_compute_alambda_prefers_persisted_coeff():
    'When a persisted filters.gext_coeff is given, P92 should not be evaluated again'
    assert ex.compute_alambda(0.2, None, coeff=3.0) == pytest.approx(0.6)
    assert ex.compute_alambda(0.2, 5500.0, coeff=3.0) == pytest.approx(0.6)


def test_compute_alambda_none_when_no_coeff():
    assert ex.compute_alambda(0.1, None) is None


# Optical-window guardrail (v2.20)

def test_optical_window_constants():
    assert ex.OPTICAL_WL_MIN_A == 1000.0
    assert ex.OPTICAL_WL_MAX_A == 1.0e7


def test_optical_window_guard_bounds():
    'Outside the window always None (an out-of-window band once caused a 500)'
    assert ex._optical_alambda(999.0, 0.1) is None
    assert ex._optical_alambda(1000.0, 0.1) is not None       # Endpoints included
    assert ex._optical_alambda(1.0e7, 0.1) is not None        # Endpoints included
    assert ex._optical_alambda(1.0001e7, 0.1) is None


@pytest.mark.parametrize('bad', [None, 0, -100.0, 'x'])
def test_optical_window_guard_rejects_invalid(bad):
    assert ex._optical_alambda(bad, 0.1) is None


def test_optical_alambda_agrees_with_compute_alambda_inside_window():
    assert ex._optical_alambda(5500.0, 0.07) == pytest.approx(ex.compute_alambda(0.07, 5500.0))


# Single-point correction convention

def test_correct_point_subtracts_alambda(mk_lc):
    lc = mk_lc(flux_density=20.0, flux_density_unit='magnitude', mag_system='ab')
    assert ex.correct_point(lc, alambda=0.5) is True
    assert lc.mag_gextcor == pytest.approx(19.5)


def test_correct_point_applies_vega_to_ab_only_for_vega(mk_lc):
    'Vega magnitudes first get vega2ab added to convert to AB, then A_λ subtracted; AB magnitudes are unaffected by vega2ab'
    vega = mk_lc(flux_density=20.0, flux_density_unit='magnitude', mag_system='vega')
    ex.correct_point(vega, alambda=0.5, vega2ab=0.3)
    assert vega.mag_gextcor == pytest.approx(20.0 + 0.3 - 0.5)

    ab = mk_lc(flux_density=20.0, flux_density_unit='magnitude', mag_system='ab')
    ex.correct_point(ab, alambda=0.5, vega2ab=0.3)
    assert ab.mag_gextcor == pytest.approx(19.5)


def test_correct_point_records_provenance(mk_lc):
    'correct_point writes only the derived columns (gext_Alambda/mag_gextcor*/flux_density_gextcor*), never touches gext_corr — the flag only describes whether the authoritative entered value has been corrected (2026-11-06 ruling); whether "this database has computed it" for an n row is expressed by the presence of the derived columns.'
    lc = mk_lc(flux_density=20.0, flux_density_unit='magnitude', gext_corr=False)
    ex.correct_point(lc, alambda=0.25)
    assert lc.gext_corr is False                     # The flag keeps its pre-call value, not set
    assert lc.gext_Alambda == pytest.approx(0.25)
    assert lc.mag_gextcor == pytest.approx(19.75)
    assert lc.flux_density_gextcor is not None
    assert lc.flux_density_gextcor_unit == 'mJy'
    # Rows with flag y (authoritative entered value already corrected) are likewise untouched (the engine would not be called on y rows anyway)
    lc_y = mk_lc(flux_density=20.0, flux_density_unit='magnitude', gext_corr=True)
    ex.correct_point(lc_y, alambda=0.25)
    assert lc_y.gext_corr is True


def test_correct_point_returns_false_when_unusable(mk_lc):
    assert ex.correct_point(mk_lc(flux_density=None), 0.1) is False
    assert ex.correct_point(mk_lc(flux_density=1.0, flux_density_unit='bogus'), 0.1) is False


def test_clear_point_resets_correction(mk_lc):
    'clear_point clears all derived columns, but gext_corr keeps its pre-call value untouched (the flag is not an engine product and does not change with the clearing action)'
    lc = mk_lc(flux_density=20.0, flux_density_unit='magnitude', gext_corr=False)
    ex.correct_point(lc, alambda=0.25)
    ex.clear_point(lc)
    assert lc.gext_corr is False
    assert lc.gext_Alambda is None
    assert lc.mag_gextcor is None
    assert lc.mag_gextcor_err is None
    assert lc.flux_density_gextcor is None
    assert lc.flux_density_gextcor_unit is None
