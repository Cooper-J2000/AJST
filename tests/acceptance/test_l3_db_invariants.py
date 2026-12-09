'L3: database invariants (**read-only**). These assertions check whether "the data itself is self-consistent" and are independent of specific row counts — row counts change, invariants must not. On connection failure the whole module skips (no false failures on machines without a database). The connection string comes from AJST_TEST_DATABASE_URL (preferred, for running against snapshots/copies) → DATABASE_URL (stripping SQLAlchemy\'s +psycopg2 dialect) → the production config\'s default (DB_URL in backend/config.py). Safety: the session is forced READ ONLY, and one test specifically verifies that "write statements are rejected" — this suite is structurally incapable of touching the data.'
import os
import re

import pytest

psycopg2 = pytest.importorskip('psycopg2')
from psycopg2.extras import RealDictCursor  # noqa: E402

from extinction import FLUX_UNIT_TO_MJY, MAG_UNITS  # noqa: E402

# MJD(1970-01-01) = 40587; transients.t0 is a timestamp (UTC); to convert to MJD use
# EXTRACT(EPOCH FROM t0)/86400 + 40587 (PG interprets a timestamp's epoch as UTC)
MJD_EPOCH_JD = 40587.0
TIME_TOL_S = 1.0
MJD_MIN, MJD_MAX = 40000.0, 70000.0

# known deviations: confirmed to be the current state, hence **not written as assertions** (writing them would leave the suite red long-term)
# 1. lightcurves.band holds free text like '10keV'/'15GHz' for X-ray/radio rows,
# not filters.id; only the 112,230 optical magnitude rows use filters.id. By design.
# 2. 20,552 magnitude rows have an empty mag_system (involving 2,134 sources) —
# correct_point treats NULL as AB; if the actual system were Vega the result would be off by ~0.3 mag.
# 3. 681 groups of fully duplicated light-curve rows (same source, band, epoch, flux). Possibly two references
# reporting the same photometric value (legitimate), possibly also duplicate inserts.
# 4. 56 sources in transients have no ra/dec (all recent EP/SVOM targets with positions not yet backfilled).
# 5. 12 tables have never been ANALYZEd (pg_stat_user_tables.last_analyze all NULL).
# 6. (resolved) The former "16 rows tagged '1keV' with gext_corr yet no correction value" was resolved with the 2026-11-06
# gext_corr semantics rework: y only means the entered authoritative value has been corrected; this database never computes,
# and the derived columns being always empty is by definition rather than a defect; the new invariants A/B (see the end of the file) pin that convention.
# the above fall under data quality/operations and need human judgment to handle; they are not "self-consistency" invariants.


def _dsn():
    "priority: AJST_TEST_DATABASE_URL (for running against snapshots/copies) → DATABASE_URL → the production config's default (DB_URL in backend/config.py) — no separate default connection string is written into the tests."
    for var in ('AJST_TEST_DATABASE_URL', 'DATABASE_URL'):
        v = os.environ.get(var)
        if v:
            return re.sub(r'^postgresql\+\w+://', 'postgresql://', v)
    from config import DB_URL
    return re.sub(r'^postgresql\+\w+://', 'postgresql://', DB_URL)


@pytest.fixture(scope='module')
def db():
    try:
        cn = psycopg2.connect(_dsn())
    except Exception as e:      # unreachable means skip, not failure
        pytest.skip(f"database unreachable ({type(e).__name__}: {e})")
    cn.set_session(readonly=True, autocommit=True)
    with cn.cursor() as c:
        c.execute("SET statement_timeout = '180s'")
    yield cn
    cn.close()


@pytest.fixture(scope='module')
def q(db):
    def _q(sql, args=None):
        with db.cursor(cursor_factory=RealDictCursor) as c:
            c.execute(sql, args)
            return c.fetchall()
    return _q


@pytest.fixture(scope='module')
def scalar(q):
    def _s(sql, args=None):
        rows = q(sql, args)
        assert len(rows) == 1, f"expected a single row, got {len(rows)}"
        return list(rows[0].values())[0]
    return _s


# Safety: this suite cannot touch the data

def test_connection_is_read_only(db):
    'the read-only session must really intercept write statements (WHERE false touches no rows; only the interception is verified)'
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        with db.cursor() as c:
            c.execute("UPDATE transients SET comment = comment WHERE false")


def test_read_only_flag_is_on(scalar):
    assert scalar("SHOW default_transaction_read_only") == 'on'


# the table non-empty (the "emptied" guardrail)

@pytest.mark.parametrize('table', ['transients', 'lightcurves', 'filters'])
def test_core_tables_are_not_empty(scalar, table):
    assert scalar(f'SELECT count(*) FROM {table}') > 0


# referential integrity

@pytest.mark.parametrize('child,parent_col', [
    ('lightcurves', 'transient_id'),
    ('host_galaxies', 'transient_id'),
])
def test_no_orphan_rows(scalar, child, parent_col):
    n = scalar(f'SELECT count(*) FROM {child} x '
               f'LEFT JOIN transients t ON t.id = x.{parent_col} '
               f'WHERE t.id IS NULL')
    assert n == 0, f"{child} has {n} rows pointing at nonexistent transients"


# the time convention: time ↔ mjd ↔ T0 must be self-consistent (the core invariant)

def test_time_agrees_with_mjd_and_t0(scalar):
    """|time − (mjd − MJD(t0))·86400| ≤ 1 s —— 验证 _sync_time_mjd 历史写入正确。

    这是整套 L3 里最有价值的一条：_sync_time_mjd 一旦回归（比如漏算 T0、
    单位写错、只更新一列），全库的 time 列就会与 mjd 脱钩，而绘图依赖 time。
    """
    n = scalar(f"""
        SELECT count(*) FROM lightcurves lc
        JOIN transients t ON t.id = lc.transient_id
        WHERE t.t0 IS NOT NULL AND lc.mjd IS NOT NULL
          AND abs(lc.time - (lc.mjd - (EXTRACT(EPOCH FROM t.t0)/86400.0 + {MJD_EPOCH_JD}))*86400.0)
              > {TIME_TOL_S}
    """)
    assert n == 0, f"{n} rows with time inconsistent with mjd/T0 (tolerance {TIME_TOL_S}s)"


def test_source_with_t0_always_has_mjd(scalar):
    n = scalar("""
        SELECT count(*) FROM lightcurves lc
        JOIN transients t ON t.id = lc.transient_id
        WHERE t.t0 IS NOT NULL AND lc.mjd IS NULL
    """)
    assert n == 0, f"{n} rows have T0 but no mjd"


def test_mjd_values_are_in_a_plausible_range(q):
    rows = q('SELECT min(mjd) lo, max(mjd) hi FROM lightcurves WHERE mjd IS NOT NULL')
    lo, hi = rows[0]['lo'], rows[0]['hi']
    assert lo is not None
    assert MJD_MIN <= lo and hi <= MJD_MAX, f"the mjd range [{lo}, {hi}] out of range"


def test_lightcurves_time_is_never_null(scalar):
    assert scalar('SELECT count(*) FROM lightcurves WHERE time IS NULL') == 0


# filters: wavelengths and extinction coefficients

def test_every_filter_has_wavelength_and_coeff(scalar):
    assert scalar('SELECT count(*) FROM filters WHERE wavelength IS NULL') == 0
    assert scalar('SELECT count(*) FROM filters WHERE gext_coeff IS NULL') == 0


def test_filter_wavelengths_are_positive(scalar):
    assert scalar('SELECT count(*) FROM filters WHERE wavelength <= 0') == 0


def test_gext_coeff_only_set_inside_the_optical_window(scalar):
    'filters with extinction coefficients must have wavelengths inside [1000, 1e7] Å (the EXTINCTION_ optical window)'
    n = scalar("""SELECT count(*) FROM filters
                  WHERE gext_coeff IS NOT NULL AND (wavelength < 1000 OR wavelength > 1e7)""")
    assert n == 0, f"{n} filter coefficients fall outside the optical window, contradicting the extinction guardrail"


# transients: coordinate ranges

def test_coordinates_are_within_range_when_present(scalar):
    'missing coordinates allowed (the 56 EP/SVOM sources not yet backfilled), but out-of-range values not'
    n = scalar("""SELECT count(*) FROM transients
                  WHERE (ra IS NOT NULL AND (ra < 0 OR ra >= 360))
                     OR (dec IS NOT NULL AND (dec < -90 OR dec > 90))""")
    assert n == 0, f"{n} sources with out-of-range coordinates"


@pytest.mark.parametrize('col,cond', [
    ('ra',  'ra < 0 OR ra >= 360'),
    ('dec', 'dec < -90 OR dec > 90'),
])
def test_host_galaxy_coordinates_within_range(scalar, col, cond):
    n = scalar(f'SELECT count(*) FROM host_galaxies WHERE {col} IS NOT NULL AND ({cond})')
    assert n == 0, f"host_galaxies.{col} has {n} rows out of range"


# the data ↔ code interface invariants

def test_every_flux_unit_in_the_db_is_convertible(q):
    "every flux unit appearing in the database must be handled by the code's conversion table; otherwise obs_mag silently returns None"
    known = {u.lower() for u in FLUX_UNIT_TO_MJY} | {u.lower() for u in MAG_UNITS}
    rows = q('SELECT DISTINCT lower(flux_density_unit) u FROM lightcurves')
    unknown = {r['u'] for r in rows} - known
    assert not unknown, f"the database contains units the code's conversion table does not know: {unknown} (obs_mag would return None)"


def test_mag_system_values_are_recognised(q):
    'a non-empty mag_system can only be ab / vega (case-insensitive); otherwise vega2ab would be missed'
    rows = q("SELECT DISTINCT lower(mag_system) m FROM lightcurves WHERE mag_system IS NOT NULL")
    bad = {r['m'] for r in rows} - {'ab', 'vega'}
    assert not bad, f"an unrecognized photometric system appears: {bad}"


def test_flux_density_is_finite(q):
    'NaN/Inf not allowed (they would silently break fitting and statistics)'
    rows = q("""SELECT count(*) FILTER (WHERE flux_density IN ('NaN'::float8, 'Infinity'::float8,
                                                             '-Infinity'::float8)) bad,
                       count(*) n FROM lightcurves""")
    assert rows[0]['bad'] == 0, f"{rows[0]['bad']} rows with NaN/Inf flux"


# the new gext_corr semantics (the maintainer's 2026-11-06 ruling)
# gext_corr only describes whether the **entered authoritative value** has already had the Galactic extinction correction applied:
# n/false = the entered value uncorrected; this database's engine may compute it and the products go into the derived columns (the flag stays n);
# y = the entered authoritative value has been corrected (corrected in the original/source); this database never computes, and the derived columns stay empty,
# and a reference or comment must be kept as evidence.
# whether this database has computed it is expressed by whether the derived columns (gext_Alambda / mag_gextcor* / flux_density_gextcor*)
# exist, not by the flag.

def test_gext_corr_true_rows_have_no_derived_values(scalar):
    'New invariant A: gext_corr=true (the entered authoritative value has been corrected) ⇒ all derived columns empty — y rows are never computed by this database; the engine/automatic recompute/single-point API all skip them'
    n = scalar("""SELECT count(*) FROM lightcurves
                  WHERE gext_corr IS TRUE
                    AND (mag_gextcor IS NOT NULL
                         OR flux_density_gextcor IS NOT NULL)""")
    assert n == 0, f"{n} rows tagged gext_corr=true yet carrying this database's derived correction values (y rows are never computed)"


def test_gext_corr_true_rows_have_provenance(scalar):
    'New invariant B: gext_corr=true ⇒ reference non-empty or comment non-empty (evidence kept)'
    n = scalar("""SELECT count(*) FROM lightcurves
                  WHERE gext_corr IS TRUE
                    AND (reference IS NULL OR btrim(reference) = '')
                    AND (comment   IS NULL OR btrim(comment)   = '')""")
    assert n == 0, f"{n} rows tagged gext_corr=true yet with no reference/comment kept as evidence"


def test_engine_derived_rows_are_complete(scalar):
    "New invariant C (engine product completeness): for rows inside the optical window (wavelength 1000–1e7 Å) with gext_corr not true and flux_density_gextcor non-empty, gext_Alambda and flux_density_gextcor_unit must also be non-empty (correct_point's trio written and cleared together)"
    n = scalar("""SELECT count(*) FROM lightcurves lc
                  JOIN filters f ON f.id = lc.band
                  WHERE lc.gext_corr IS NOT TRUE
                    AND lc.flux_density_gextcor IS NOT NULL
                    AND f.wavelength >= 1000 AND f.wavelength <= 1e7
                    AND (lc."gext_Alambda" IS NULL
                         OR lc.flux_density_gextcor_unit IS NULL)""")
    assert n == 0, f"{n} rows have engine-corrected flux but lack gext_Alambda/units (incomplete products)"


def test_gext_corr_true_row_count_snapshot(scalar):
    'Snapshot pin: 7012 rows have gext_corr=true (the entered authoritative value was already corrected). Re-verified on 2026-12-09 after the external-feedback repair: every row satisfies the reference/comment evidence invariant, and none has engine-derived mag_gextcor/flux_density_gextcor values. This flag is set only by reviewed data entry; engine recomputation never touches it. Re-verify these invariants by hand before updating the pin.'
    n = scalar('SELECT count(*) FROM lightcurves WHERE gext_corr IS TRUE')
    assert n == 7012, (f"the gext_corr=true row count moved from the snapshot value 7012 to {n}: this flag is decided by entry alone; any change needs a manual re-check of the convention")
