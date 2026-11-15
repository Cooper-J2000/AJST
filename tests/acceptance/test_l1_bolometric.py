'L1: the constants and coefficient-table structure of the pseudo-bolometric light curve (sedfit/bolometric.py). ⚠ Scope note: the BC polynomial **coefficients have not been checked entry by entry against the original text** of Lyman, Bersier & James 2014 (arXiv:1311.1946) Eqs. 3–4 / Tables 2–4, so this file asserts no BC values and only locks: - the global AB zeropoint being consistent (16.4, same source as extinction / fitting) - the coefficient-table structure and the color-band correspondence (guarding against silent misalignment during transcription/key changes) - the citation still points to that paper; the re-verification of its BC values is an "enhancement item" — when needed, compare against the original entry by entry before adding assertions.'
import pytest

from sedfit import bolometric as b

SUBSAMPLES = ('all', 'se', 'ii', 'cooling')


def test_ab_zeropoint_matches_the_global_convention():
    assert b._AB_ZP_MJY == 16.4


def test_color_priority_unchanged():
    assert b._BC_COLOR_PRIORITY == ('B-I', 'B-V', 'g-r')


def test_reference_still_points_to_lyman_2014():
    assert 'Lyman' in b._BC_REF and '1311.1946' in b._BC_REF


def test_all_subsamples_present():
    assert set(b._BC_FITS) == set(SUBSAMPLES)


@pytest.mark.parametrize('sample', SUBSAMPLES)
def test_each_subsample_has_only_known_colors(sample):
    assert set(b._BC_FITS[sample]) <= set(b._BC_COLOR_PRIORITY)


@pytest.mark.parametrize('sample', SUBSAMPLES)
def test_each_entry_shape(sample):
    "Each entry: ('prerequisite band', c0, c1, c2, c3, color lower limit, color upper limit), the key is 'X-Y'"
    for color, entry in b._BC_FITS[sample].items():
        assert len(entry) == 7, f"{sample}/{color} tuple length {len(entry)} ≠ 7"
        band = entry[0]
        assert band == color.split('-')[0], \
            f"{sample}/{color}'s prerequisite band {band} does not match the color name"
        assert isinstance(band, str)
        for c in entry[1:5]:
            assert isinstance(c, float), f"{sample}/{color} coefficients are not floats: {c!r}"
        lo, hi = entry[5], entry[6]
        assert lo < hi, f"{sample}/{color} color range inverted: {lo} >= {hi}"


def test_color_range_bounds_are_sane():
    "Lyman+2014's fitting range is roughly [-0.5, 3.0] mag; an out-of-range value indicates an extraction error"
    for sample, entries in b._BC_FITS.items():
        for color, entry in entries.items():
            assert -0.5 <= entry[5] < entry[6] <= 3.0, f'{sample}/{color}: {entry[5]}..{entry[6]}'
