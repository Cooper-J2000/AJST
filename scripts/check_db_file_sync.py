#!/usr/bin/env python3
'A read-only check of database ↔ catadata/ file consistency (orphan files / stale CSVs). It answers one question: **will the next etl.py (full rebuild) or --sync pour already-deleted sources/points back into the database?** 1. Orphan files: `<id>.json` / `<id>.csv` exist in info/lc but the database has no such source → a full rebuild or --sync would re-import it as a "new source" (etl.needs_update returns True for sources absent from the database). 2. Stale CSVs: the source exists in the database but has 0 light-curve points, while the CSV still has data rows → etl.from_dump\'s `if lcs:` skips writing the file, leaving the old CSV on disk to be poured back on rebuild. 3. Database-only light curves: the source has light-curve points in the database but no `lc/<id>.csv` on disk → `--sync` only upserts from files, so a source-disposition PR that deletes a CSV (rows moved to another source, or judged to have zero photometry) leaves the old rows behind, and the API keeps serving them. This script is **read-only**: no database writes, no file changes. Cleanup uses `python3 backend/etl.py --dump --prune` (reversible). Usage: scripts/check_db_file_sync.py [--quiet]. Exit codes: 0 = consistent; 1 = differences found; 2 = environment problems (interpreter/library/data directory unavailable)'
import argparse
import csv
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
    # 部分陈旧：文件行数 ≠ 库内行数（只有 0 点源会被 find_stale_lc_files 看见，
    # 6 行 vs 5 行这种「--sync 中途失败 / 文件改过没同步」的形态以前一律漏掉）。
    mismatched = []
    # list_data_files() 返回 {源ID: 路径} 字典（不是路径列表）——按 .items() 遍历，
    # 否则迭代到的是源 ID 字符串、open() 全失败并被静默跳过（2026-12-11 实测踩过）。
    lc_items = lc_files.items() if isinstance(lc_files, dict) else [
        (os.path.splitext(os.path.basename(p))[0], p) for p in lc_files]
    for sid, p in lc_items:
        if sid not in db_ids:                 # 孤儿已单列，不重复报
            continue
        try:
            n_file = sum(1 for row in csv.DictReader(open(p, newline='', encoding='utf-8-sig'))
                         if any((v or '').strip() for v in row.values()))
        except (OSError, UnicodeDecodeError, csv.Error):
            continue                          # 读不了的文件由 find_stale_lc_files 报
        db_n = rows.get(sid, 0)
        if n_file != db_n:
            mismatched.append((sid, n_file, db_n))

    # 反向（2026-12-14 补）：库内有测光点、但 lc/<id>.csv 不存在。上面三类都从「文件集合」出发，
    # 「库有行、文件被删」永远不会被访问到；而 --sync 只按文件 upsert，源级处置 PR（例如把几行
    # 迁到另一个源后删掉 CSV）留下的旧行会一直留在库里、由 API 继续返回。
    lc_ids = {sid for sid, _ in lc_items}
    db_only = sorted((sid, n) for sid, n in rows.items() if n > 0 and sid not in lc_ids)

    n_orph = len(orphan_info) + len(orphan_lc)
    if n_orph == 0 and not stale_lc and not mismatched and not db_only:
        print(f"[OK] Database ↔ files consistent: {len(db_ids)} sources ({os.path.basename(data_dir)} has {len(info_files)} info / {len(lc_files)} lc), no orphans, no stale CSVs, no database-only light curves, per-source row counts match")
        return 0

    print(f"[WARN] Database ↔ files differ (a rebuild/--sync would pour these back into the database, or drop them from it):")
    print(f"Orphan info JSONs {len(orphan_info)} / orphan lc CSVs {len(orphan_lc)} / stale CSVs (0 points in the database but rows in the file) {len(stale_lc)} / database-only light curves (points in the database but no CSV) {len(db_only)}")
    if mismatched:
        print(f"Row-count mismatches (file rows ≠ database points): {len(mismatched)} source(s)")
        if not args.quiet:
            for sid, n_file, db_n in mismatched[:20]:
                print(f'         - {sid}: file {n_file} rows vs database {db_n} points')
            if len(mismatched) > 20:
                print(f'…and {len(mismatched) - 20} more')
        print('         fix: python3 backend/etl.py --sync --transient <source…>（先确认该源 CSV 已通过 validate.py）')
    if db_only:
        print(f"Database-only light curves (points in the database but no lc/<id>.csv on disk): {len(db_only)} source(s)")
        if not args.quiet:
            for sid, n in db_only[:20]:
                print(f'         - {sid}: database {n} points vs no lc/{sid}.csv')
            if len(db_only) > 20:
                print(f'…and {len(db_only) - 20} more')
        print('         fix: 先确认该源是否已被源级处置 PR 判为零测光 / 行已迁到另一个源；'
              '确认后 delete from lightcurves where transient_id=<id>; 再重跑本脚本')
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
