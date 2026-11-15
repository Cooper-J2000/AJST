'L1: time ↔ MJD write coupling (routes/lightcurves.py::_sync_time_mjd). Contract: - if body has mjd: write mjd; if the source has T0, recompute time from mjd; without T0, time keeps its original value / stays empty - if body has only time: if the source has T0, recompute mjd from time; without T0, mjd = None - if neither is given and creating=True → ValueError; when creating=False, silently do nothing. Background (v2.27): mjd is the authoritative time column, time is the plotting cache column. Sources without T0 may record only mjd, with time left NULL (such points can only be plotted under a custom reference epoch). All 2794 sources currently in the database have T0; the "no T0" branch is defensive support.'
import pytest

from routes.lightcurves import _sync_time_mjd

T0 = 60000.0


def test_mjd_recomputes_time(mk_lc):
    lc = mk_lc()
    _sync_time_mjd(T0, lc, {'mjd': 60001.0})
    assert lc.mjd == pytest.approx(60001.0)
    assert lc.time == pytest.approx(86400.0)


def test_time_recomputes_mjd(mk_lc):
    "The caller has already written body['time'] into lc.time; this function back-computes mjd from it"
    lc = mk_lc(time=3600.0)
    _sync_time_mjd(T0, lc, {'time': 3600.0})
    assert lc.mjd == pytest.approx(T0 + 3600.0 / 86400.0)


def test_no_t0_mjd_only_leaves_time_null(mk_lc):
    'When the source has no T0, recording only mjd is allowed, with time left NULL'
    lc = mk_lc()
    _sync_time_mjd(None, lc, {'mjd': 60001.0})
    assert lc.mjd == pytest.approx(60001.0)
    assert lc.time is None


def test_no_t0_time_only_gives_null_mjd(mk_lc):
    lc = mk_lc(time=1234.0)
    _sync_time_mjd(None, lc, {'time': 1234.0})
    assert lc.mjd is None
    assert lc.time == pytest.approx(1234.0)      # time is not rewritten by this function


def test_no_t0_mjd_only_does_not_touch_existing_time(mk_lc):
    'When there is no T0 and only mjd is given, the existing time of a PUT stays unchanged (not recomputed)'
    lc = mk_lc(time=999.0)
    _sync_time_mjd(None, lc, {'mjd': 60001.0})
    assert lc.time == pytest.approx(999.0)


def test_explicit_null_mjd_clears_without_touching_time(mk_lc):
    lc = mk_lc(time=500.0, mjd=60000.5)
    _sync_time_mjd(T0, lc, {'mjd': None})
    assert lc.mjd is None
    assert lc.time == pytest.approx(500.0)


def test_empty_string_mjd_is_treated_as_null(mk_lc):
    lc = mk_lc(time=500.0)
    _sync_time_mjd(T0, lc, {'mjd': ''})
    assert lc.mjd is None


def test_creating_requires_at_least_one(mk_lc):
    with pytest.raises(ValueError, match='At least one of time and mjd'):
        _sync_time_mjd(T0, mk_lc(), {}, creating=True)


def test_creating_accepts_mjd_only(mk_lc):
    lc = mk_lc()
    _sync_time_mjd(None, lc, {'mjd': 60001.0}, creating=True)     # should not raise
    assert lc.mjd == pytest.approx(60001.0)


def test_creating_accepts_time_only(mk_lc):
    lc = mk_lc(time=600.0)
    _sync_time_mjd(T0, lc, {'time': 600.0}, creating=True)
    assert lc.mjd == pytest.approx(T0 + 600.0 / 86400.0)


def test_update_with_empty_body_is_a_noop(mk_lc):
    lc = mk_lc(time=500.0, mjd=60000.1)
    _sync_time_mjd(T0, lc, {})
    assert lc.time == pytest.approx(500.0)
    assert lc.mjd == pytest.approx(60000.1)


def test_round_trip_mjd_time_mjd(mk_lc):
    'Under the same T0, mjd → time → mjd must close'
    a = mk_lc()
    _sync_time_mjd(T0, a, {'mjd': 60123.456})
    b = mk_lc(time=a.time)
    _sync_time_mjd(T0, b, {'time': a.time})
    assert b.mjd == pytest.approx(60123.456, abs=1e-9)
