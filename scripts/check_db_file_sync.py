#!/usr/bin/env python3
'A read-only check of database ↔ catadata/ file consistency (orphan files / stale CSVs). It answers one question: **will the next etl.py (full rebuild) or --sync pour already-deleted sources/points back into the database?** 1. Orphan files: `<id>.json` / `<id>.csv` exist in info/lc but the database has no such source → a full rebuild or --sync would re-import it as a "new source" (etl.needs_update returns True for sources absent from the database). 2. Stale CSVs: the source exists in the database but has 0 light-curve points, while the CSV still has data rows → etl.from_dump\'s `if lcs:` skips writing the file, leaving the old CSV on disk to be poured back on rebuild. This script is **read-only**: no database writes, no file changes. Cleanup uses `python3 backend/etl.py --dump --prune` (reversible). Usage: scripts/check_db_file_sync.py [--quiet]. Exit codes: 0 = consistent; 1 = differences found; 2 = environment problems (interpreter/library/data directory unavailable)'
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)
BACKEND = os.path.join(PROJECT_ROOT, 'backend')
sys.path.insert(0, BACKEND)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--quiet', action='store_true', help='Output only the summary line.')
    args = ap.parse_args()

    try:
        import etl
        from app import get_session
        from models import Transient, Lightcurve
        from sqlalchemy import func
    except Exception as e:                      # noqa: BLE001
        print(f"[ERROR] Cannot import backend modules: {type(e).__name__}: {e}")
        return 2

    data_dir = etl.DATA_DIR
    if not os.path.isdir(data_dir):
        print(f"[ERROR] Data directory does not exist: {data_dir} (set it via AJST_DATA_DIR)")
        return 2

    sess = get_session()
    try:
        try:
            db_ids = {tid for (tid,) in sess.query(Transient.id).all()}
            rows = dict(sess.query(Lightcurve.transient_id, func.count(Lightcurve.id))
                        .group_by(Lightcurve.transient_id).all())
        except Exception as e:                  # noqa: BLE001
            print(f"[ERROR] Database query failed: {type(e).__name__}: {e}")
            return 2
    finally:
        sess.close()

    empty_ids = {tid for tid in db_ids if rows.get(tid, 0) == 0}
    info_files, lc_files = etl.list_data_files()
    orphan_info, orphan_lc = etl.find_orphan_files(db_ids, info_files, lc_files)
    stale_lc = etl.find_stale_lc_files(empty_ids, lc_files)

    n_orph = len(orphan_info) + len(orphan_lc)
    if n_orph == 0 and not stale_lc:
        print(f"[OK] Database ↔ files consistent: {len(db_ids)} sources ({os.path.basename(data_dir)} has {len(info_files)} info / {len(lc_files)} lc), no orphans, no stale CSVs")
        return 0

    print(f"[WARN] Database ↔ files differ (a rebuild/--sync would pour them back into the database):")
    print(f"Orphan info JSONs {len(orphan_info)} / orphan lc CSVs {len(orphan_lc)} / stale CSVs (0 points in the database but rows in the file) {len(stale_lc)}")
    if not args.quiet:
        for p in (orphan_info + orphan_lc + stale_lc)[:20]:
            print('         -', os.path.relpath(p, data_dir))
        extra = n_orph + len(stale_lc) - 20
        if extra > 0:
            print(f"…and {extra} more")
    print('Cleanup: python3 backend/etl.py --dump --prune (moved to backups/dump_prune_<time>/, reversible)')
    return 1


if __name__ == '__main__':
    sys.exit(main())
