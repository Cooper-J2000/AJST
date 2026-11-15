#!/usr/bin/env python3
'Two-way database ↔ file sync: report differences, execute the sync; source deletion must first be registered in audit/denied.tsv. Why it exists: `backend/etl.py` has only the "files → database" direction, triggered on **file existence**. So there are two situations it can neither see nor fix: 1. Sources deleted from the repository (review-refuted → git rm) — if the database still holds them, the web keeps showing them; 2. Review data merged into the repository but never ingested — measured 2026-10-30: 143 sources still sat at the bot\'s original 1-row import while the files already held 56–116 rows (including the 30 rows of GRB240229A merged in #527). Usage: python3 scripts/db_file_sync.py # a read-only report (default); python3 scripts/db_file_sync.py --id GRB240229A # only the specified source; python3 scripts/db_file_sync.py --apply # execute the sync; python3 scripts/db_file_sync.py --apply --force # relax the deletion threshold. Three difference kinds: DB_ONLY — in the database but not in the files → should be deleted from the database. **Must already be registered in audit/denied.tsv**, otherwise report only without deleting: source deletion is a maintainer ruling, and the denied.tsv row is that ruling\'s credential. FILE_ONLY — in the files but not in the database → should be built into the database. If that source is in denied.tsv (the files were accidentally restored, see Issue #183) → skip and alert, never rebuild. DRIFT — in both but with different content (info key fields / lc row content) → rebuild that source from the files. Safety gates: * every deletion requires a denied.tsv entry; * more than 20 deletions or >1% of in-catalog sources refuses execution unless --force is given explicitly; * --apply first exports the to-be-deleted/rewritten sources\' database content to backups/sync_<time>/ (rollback possible); * denied is re-checked before building a source (guarding against the list changing mid-sync). Exit codes: 0 = consistent, or the sync succeeded; 1 = differences exist (report mode); 2 = environment problems / a safety-gate interception'
import argparse
import csv
import json
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)
BACKEND = os.path.join(PROJECT_ROOT, 'backend')
sys.path.insert(0, BACKEND)

try:                                    # Backend modules: the database connection + models + ETL functions
    import etl                                            # noqa: E402
    from app import get_session                            # noqa: E402
    from models import Lightcurve, Transient               # noqa: E402
    _IMPORT_ERR = None
except Exception as _e:                                    # noqa: BLE001
    _IMPORT_ERR = _e

# The lc columns used for comparison (values + context, excluding derived extinction columns and the long comment text)
LC_KEYS = ('time', 'time_err', 'mjd', 'band', 'flux_density',
           'flux_density_err', 'flux_density_unit', 'upperlimit', 'telescope',
           'instrument', 'reference', 'discard')
# The info fields used for comparison (file keys → model attributes)
INFO_KEYS = (('ra', 'ra'), ('dec', 'dec'), ('T0', 't0'), ('T0_ref', 't0_ref'),
             ('Trigger_Instrument', 'trigger_instrument'),
             ('pos_error', 'pos_error'), ('pos_error_confidence', 'pos_error_confidence'),
             ('pos_ref', 'pos_ref'), ('redshift', 'redshift'), ('tag', 'tags'),
             ('sub_tag', 'sub_tag'), ('alias', 'aliases'), ('comment', 'comment'))


def norm_num(v):
    'Numeric column normalization: the file has strings, the catalog floats; normalized uniformly to 6 decimals (≈0.09 ms/0.09 s depending on dimension).'
    if v is None or isinstance(v, bool):
        return ''
    if isinstance(v, (int, float)):
        return f'{float(v):.6f}'
    s = str(v).strip()
    if not s or s.lower() in ('null', 'none'):
        return ''
    try:
        return f'{float(s):.6f}'
    except ValueError:
        return s


def norm_flag(v):
    'The y/n boolean columns (upperlimit / discard). Empty is equivalent to n — False in the catalog and blank in the file both mean "unset".'
    if v is None or isinstance(v, bool):
        return 'y' if v is True else 'n'
    s = str(v).strip().lower()
    if s in ('y', 'true', '1', 't'):
        return 'y'
    if s in ('n', 'false', '0', 'f', '', 'null', 'none'):
        return 'n'
    return s


def norm_text(v):
    if v is None:
        return ''
    s = str(v).strip()
    return '' if s.lower() in ('null', 'none') else s


def norm_t0_iso(v):
    'T0 in info is an ISO string, in the catalog a naive datetime (UTC); unified to one form.'
    if not v:
        return ''
    s = str(v).strip().replace('Z', '')
    try:
        return datetime.fromisoformat(s).strftime('%Y-%m-%dT%H:%M:%S.%f')
    except ValueError:
        return s


def norm_list(v):
    if not v:
        return ''
    return '|'.join(sorted(str(x).strip() for x in v))


LC_NUM = {'mjd', 'flux_density', 'flux_density_err'}     # High-precision numeric columns
LC_FLAG = {'upperlimit', 'discard'}                       # y/n boolean columns
LC_TIME = {'time', 'time_err'}                            # Compared by physical duration (seconds) with a tolerance
# ETL converts time uniformly into seconds at ingestion (time_unit='s'), while files keep the original units (commonly d).
# Comparison must be by physical duration, otherwise "-1.297 d" and "-112061 s" would be read as drift.
UNIT_SEC = {'s': 1.0, 'sec': 1.0, 'secs': 1.0, 'second': 1.0, 'seconds': 1.0,
            'min': 60.0, 'mins': 60.0, 'minute': 60.0, 'minutes': 60.0, 'm': 60.0,
            'h': 3600.0, 'hr': 3600.0, 'hrs': 3600.0, 'hour': 3600.0, 'hours': 3600.0,
            'd': 86400.0, 'day': 86400.0, 'days': 86400.0}
# When the original gives epochs in "days" it rounds to 6–7 decimals, leaving 1–50 ms of noise after conversion to seconds (43 ms measured max);
# the tolerance of 0.15 s both suppresses the noise and still detects real re-anchors of ≥1 s.
TIME_TOL = 0.15


def _to_sec(v, unit):
    'The time column → seconds (float); returns None when empty.'
    txt = norm_text(v)
    if not txt:
        return None
    try:
        f = float(txt)
    except ValueError:
        return None
    return f * UNIT_SEC.get(norm_text(unit).lower(), 1.0)


def _row(row):
    'CSV row / model object → (identity key, time seconds, time_err seconds). The identity key = the normalized values of all comparison columns except time/time_err, used to sort-align the two sides; time alone is compared with a numeric tolerance, so that d↔s conversion noise is not misread as drift.'
    unit = row.get('time_unit')
    rest = []
    for k in LC_KEYS:
        if k in LC_TIME:
            continue
        v = row.get(k)
        if k in LC_FLAG:
            rest.append(norm_flag(v))
        elif k in LC_NUM:
            rest.append(norm_num(v))
        else:
            rest.append(norm_text(v))
    return (tuple(rest), _to_sec(row.get('time'), unit), _to_sec(row.get('time_err'), unit))


def lc_rows_csv(path):
    with open(path, encoding='utf-8', newline='') as fh:
        return [_row(r) for r in csv.DictReader(fh)]


def lc_rows_db(sess, tid):
    rows = []
    for lc in sess.query(Lightcurve).filter(Lightcurve.transient_id == tid).all():
        d = {k: getattr(lc, k, None) for k in LC_KEYS}
        d['time_unit'] = getattr(lc, 'time_unit', None)
        rows.append(_row(d))
    return rows


def _sort_key(r):
    return (r[0], r[1] if r[1] is not None else 0.0)


def lc_diff(file_rows, db_rows, tol=TIME_TOL):
    '→ None means consistent; otherwise one sentence describing the difference.'
    if len(file_rows) != len(db_rows):
        return f"Row count: file {len(file_rows)} / library {len(db_rows)}"
    for i, (x, y) in enumerate(zip(sorted(file_rows, key=_sort_key),
                                   sorted(db_rows, key=_sort_key)), 1):
        if x[0] != y[0]:
            return f"Row {i}: a non-time column differs"
        for name, u, v in (('time', x[1], y[1]), ('time_err', x[2], y[2])):
            if (u is None) != (v is None):
                return f"Row {i}: {name} is empty on one side"
            if u is not None and abs(u - v) > tol:
                return f"Row {i}: {name} differs by {abs(u - v):.2f} s"
    return None


def info_fp_file(path):
    with open(path, encoding='utf-8') as fh:
        d = json.load(fh)
    out = {}
    for fk, _ in INFO_KEYS:
        v = d.get(fk)
        if fk == 'T0':
            out[fk] = norm_t0_iso(v)
        elif fk in ('tag', 'sub_tag', 'alias'):
            out[fk] = norm_list(v)
        elif fk in ('ra', 'dec', 'pos_error', 'redshift'):
            out[fk] = norm_num(v)
        else:
            out[fk] = norm_text(v)
    return out


def info_fp_db(t):
    out = {}
    for fk, attr in INFO_KEYS:
        v = getattr(t, attr, None)
        if fk == 'T0':
            out[fk] = norm_t0_iso(v.isoformat() if isinstance(v, datetime) else v)
        elif fk in ('tag', 'sub_tag', 'alias'):
            out[fk] = norm_list(v)
        elif fk in ('ra', 'dec', 'pos_error', 'redshift'):
            out[fk] = norm_num(v)
        else:
            out[fk] = norm_text(v)
    return out


def info_field_diffs(a, b):
    'Returns the list of differing field names (a=file, b=catalog).'
    return [k for k in a if a[k] != b.get(k)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--apply', action='store_true', help='Perform the sync (report only by default).')
    ap.add_argument('--force', action='store_true', help='Relax the deletion-count threshold.')
    ap.add_argument('--id', nargs='+', metavar='TID', help='Process only the specified sources.')
    ap.add_argument('--max-delete', type=int, default=20, help='Upper limit on the number of sources deletable in a single run (default 20).')
    ap.add_argument('--quiet', action='store_true', help='Output only the summary.')
    args = ap.parse_args()

    if _IMPORT_ERR is not None:
        print(f"[ERROR] Cannot import backend modules: {type(_IMPORT_ERR).__name__}: {_IMPORT_ERR}")
        return 2

    data_dir = etl.DATA_DIR
    if not os.path.isdir(data_dir):
        print(f"[ERROR] Data directory does not exist: {data_dir} (set it via AJST_DATA_DIR)")
        return 2

    info_dir, lc_dir = os.path.join(data_dir, 'info'), os.path.join(data_dir, 'lc')
    denied = etl.denied_ids(refresh=True)

    file_ids = set()
    for d, ext in ((info_dir, '.json'), (lc_dir, '.csv')):
        if os.path.isdir(d):
            file_ids |= {f[:-len(ext)] for f in os.listdir(d) if f.endswith(ext)}
    if args.id:
        file_ids &= set(args.id)

    sess = get_session()
    try:
        db_transients = {t.id: t for t in sess.query(Transient).all()}
        db_ids = set(db_transients)
        if args.id:
            db_ids &= set(args.id)

        db_only = sorted(db_ids - file_ids)
        file_only = sorted(file_ids - db_ids)
        drift = []
        for tid in sorted(db_ids & file_ids):
            d = {}
            ip = os.path.join(info_dir, f'{tid}.json')
            if os.path.exists(ip):
                f = info_field_diffs(info_fp_file(ip), info_fp_db(db_transients[tid]))
                if f:
                    d['info'] = f
            lp = os.path.join(lc_dir, f'{tid}.csv')
            if os.path.exists(lp):
                why = lc_diff(lc_rows_csv(lp), lc_rows_db(sess, tid))
                if why:
                    d['lc'] = why
            if d:
                drift.append((tid, d))

        # The report
        print(f'=== 库 ↔ 文件 一致性（{datetime.now():%Y-%m-%d %H:%M}）===')
        print(f"File sources {len(file_ids)} / database sources {len(db_ids)} / denied {len(denied)}")
        print(f"[DB_ONLY ] in the database but not in the files: {len(db_only)}")
        for tid in db_only:
            why = 'denied ✓ deletable' if tid in denied else '**未登记 denied，不删**'
            print(f'    {tid}  ({why})')
        print(f"[FILE_ONLY] in the files but not in the database: {len(file_only)}")
        for tid in file_only:
            why = '**在 denied 里，拒绝重建**' if tid in denied else 'Can be built'
            print(f'    {tid}  ({why})')
        print(f"[DRIFT ] in both but with different content: {len(drift)}")
        for tid, d in drift:
            bits = []
            if 'info' in d:
                bits.append('info: ' + ','.join(d['info'][:6]) + ('' if len(d['info']) <= 6 else '…'))
            if 'lc' in d:
                bits.append('lc: ' + d['lc'])
            print(f'    {tid}  ' + '; '.join(bits))

        n_del = sum(1 for t in db_only if t in denied)
        blocked = [t for t in db_only if t not in denied]
        print(f"Summary: deletable {n_del} (registered denied) / pending ruling {len(blocked)} / buildable {len([t for t in file_only if t not in denied])} / rebuild refused {len([t for t in file_only if t in denied])} / needs update {len(drift)}")

        if not args.apply:
            any_diff = db_only or file_only or drift
            return 1 if any_diff else 0

        # The safety gate
        if n_del > args.max_delete or n_del > max(1, int(0.01 * len(db_ids))):
            if not args.force:
                print(f"[BLOCK] This run would delete {n_del} sources, above the threshold (--max-delete {args.max_delete} or 1% of sources in the database); verify and re-run with --force.")
                return 2

        # The backup
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        bdir = os.path.join(data_dir, 'backups', f'sync_{stamp}')
        os.makedirs(bdir, exist_ok=True)
        touched = sorted({t for t in db_only if t in denied} |
                         {t for t, _ in drift} |
                         {t for t in file_only if t not in denied})
        for tid in touched:
            t = db_transients.get(tid)
            rec = {'id': tid}
            if t is not None:
                rec.update(info_fp_db(t))
                rec['t0'] = t.t0.isoformat() if t.t0 else None
                rec['aliases'] = t.aliases
                rec['tags'] = t.tags
                rec['sub_tags'] = t.sub_tag
                rec['comment'] = t.comment
            rec['lc'] = [dict(zip(LC_KEYS, row)) for row in lc_fp_db(sess, tid)]
            with open(os.path.join(bdir, f'{tid}.json'), 'w', encoding='utf-8') as fh:
                json.dump(rec, fh, ensure_ascii=False, indent=1)
        print(f"[OK] The {len(touched)} sources about to be modified in the database have been exported to {bdir}")

        # Execution
        deleted = built = updated = 0
        for tid in [t for t in db_only if t in denied]:
            t = db_transients[tid]
            sess.query(Lightcurve).filter(Lightcurve.transient_id == tid).delete()
            sess.delete(t)
            deleted += 1
            print(f"[DEL ] {tid} (registered in denied.tsv)")

        sess.commit()

        for tid in file_only:
            if tid in denied:
                print(f"[SKIP] {tid}: in denied.tsv (the files look like an accidental restore; rebuild refused)")
                continue
            etl.import_one_transient(sess, tid)
            etl.import_one_lightcurve(sess, tid)
            built += 1
            print(f'  [NEW ] {tid}')

        for tid, _ in drift:
            if tid in denied:
                print(f"[SKIP] {tid}: in denied.tsv (rebuild refused)")
                continue
            etl.import_one_transient(sess, tid)
            etl.import_one_lightcurve(sess, tid)
            updated += 1
            print(f'  [UPD ] {tid}')

        sess.commit()
        print(f"Sync finished: deleted {deleted} / built {built} / updated {updated}; see backups in {bdir}")
        if blocked:
            print(f"[!] {len(blocked)} sources are still \"in the database but not in the files\" without a denied registration; left unprocessed: {blocked[:5]}{' …' if len(blocked) > 5 else ''}")
            print('First run the source-deletion process of the Data Review Prompt §3.10 (three places changed together), then re-run this script.')
        return 0
    finally:
        sess.close()


if __name__ == '__main__':
    sys.exit(main())
