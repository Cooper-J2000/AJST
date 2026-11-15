#!/usr/bin/env python3
'One-shot migration (idempotent, safely re-runnable): 1. lightcurves.mjd: computed and backfilled from time (seconds relative to T0) + transients.t0 (MJD = T0_MJD + time/86400; sources without T0 leave MJD NULL). 2. tags index table: register all active primary/secondary tags of the transients table (existing ones untouched; newly registered entries get an empty description to be filled). Prerequisite: the backend service has been restarted once (init_db has added the new columns such as mjd / tags.kind). Usage (repository root): python3 scripts/migrate_lc_mjd.py'
import os
import sys

# Allowed to run from the repository root: walk up to the directory containing backend/
d = os.path.abspath(os.path.dirname(__file__))
while d != os.path.dirname(d) and not os.path.isdir(os.path.join(d, 'backend')):
    d = os.path.dirname(d)
sys.path.insert(0, os.path.join(d, 'backend'))

from sqlalchemy import text  # noqa: E402
import app  # noqa: E402
from etl import register_used_tags, ensure_default_tags  # noqa: E402


def main():
    sess = app.get_session()
    try:
        # 1. Backfill lightcurves.mjd (MJD = T0_MJD + time/86400)
        # MJD 0 = 1858-11-17 00:00:00 UTC; EXTRACT(EPOCH FROM the interval) gives seconds
        r = sess.execute(text(
            "UPDATE lightcurves lc SET mjd = "
            " EXTRACT(EPOCH FROM (t.t0 - TIMESTAMP '1858-11-17 00:00:00')) / 86400.0"
            " + lc.time / 86400.0"
            " FROM transients t"
            " WHERE lc.transient_id = t.id AND t.t0 IS NOT NULL"
            "   AND lc.mjd IS NULL"
        ))
        sess.commit()
        print(f"[OK] lightcurves.mjd backfilled {r.rowcount} rows")
        n_null = sess.execute(text(
            "SELECT count(*) FROM lightcurves WHERE mjd IS NULL")).scalar()
        n_no_t0 = sess.execute(text(
            "SELECT count(*) FROM lightcurves lc JOIN transients t"
            " ON lc.transient_id = t.id WHERE t.t0 IS NULL")).scalar()
        print(f"[INFO] Rows with mjd still NULL: {n_null} (of which rows whose source has no T0: {n_no_t0})")

        # 2. Register active tags into the index table
        ensure_default_tags(sess)
        register_used_tags(sess)
        n_tags = sess.execute(text('SELECT count(*) FROM tags')).scalar()
        print(f"[OK] tags index table now has {n_tags} entries (primary/secondary tags, including newly registered empty-description entries)")
    finally:
        sess.close()


if __name__ == '__main__':
    main()
