'L1: coordinate parsing (decimal degrees ↔ hours-minutes-seconds). Contract (backend/coords.py module header): - pure numbers (int/float/numeric strings) are always taken as decimal degrees - strings with h/m/s or separated by colons/spaces are taken as hours-minutes-seconds; RA in hour angle, Dec in degrees - RA normalized to [0, 360); Dec limited to [-90, 90] - empty → None; invalid → ValueError (the route layer converts to 400) Pitfall (what this file watches for): the same "12:34:56.7" is hour angle under RA (×15) but degrees under Dec — unit confusion gives a 15× discrepancy.'
import pytest

from coords import parse_dec, parse_ra


# ── RA ────────────────────────────────────────────────────────────────

def test_ra_sexagesimal_is_hour_angle():
    """12h34m56.7s = 12.5824h × 15 = 188.73625°"""
    assert parse_ra('12:34:56.7') == pytest.approx(188.73625, abs=1e-6)
    assert parse_ra('12h34m56.7s') == pytest.approx(188.73625, abs=1e-6)
    assert parse_ra('12 34 56.7') == pytest.approx(188.73625, abs=1e-6)


def test_ra_plain_number_is_degrees():
    assert parse_ra(188.73625) == pytest.approx(188.73625)
    assert parse_ra('188.73625') == pytest.approx(188.73625)
    assert parse_ra(0.0) == 0.0


def test_ra_is_normalised_into_0_360():
    assert parse_ra(-10.0) == pytest.approx(350.0)
    assert parse_ra(370.0) == pytest.approx(10.0)
    assert parse_ra(720.0) == pytest.approx(0.0)


# ── Dec ───────────────────────────────────────────────────────────────

def test_dec_sexagesimal_is_degrees():
    '+41:16:09 = 41.2691667° (not hour angle)'
    assert parse_dec('+41:16:09') == pytest.approx(41.2691667, abs=1e-6)
    assert parse_dec('12 34 56.7') == pytest.approx(12.5824167, abs=1e-6)


def test_dec_negative():
    assert parse_dec('-05:23:28') == pytest.approx(-5.3911111, abs=1e-6)


def test_dec_limits_are_inclusive():
    assert parse_dec(90) == pytest.approx(90.0)
    assert parse_dec(-90) == pytest.approx(-90.0)
    assert parse_dec(0.0) == 0.0


@pytest.mark.parametrize('bad', [90.0001, -90.0001, 91, -180, '12h34m'])
def test_dec_out_of_range_raises(bad):
    'A string with hours parsed as degrees gives a value >90, caught by the range check (a range error is reported)'
    with pytest.raises(ValueError):
        parse_dec(bad)


# Empty values and invalid input

@pytest.mark.parametrize('empty', [None, '', '   '])
def test_empty_returns_none(empty):
    assert parse_ra(empty) is None
    assert parse_dec(empty) is None


@pytest.mark.parametrize('bad', ['abc', '12:xx:34', '--5'])
def test_unparsable_raises(bad):
    with pytest.raises(ValueError):
        parse_ra(bad)
    with pytest.raises(ValueError):
        parse_dec(bad)
