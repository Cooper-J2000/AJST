#!/usr/bin/env python3
'ETL: import the CSV + JSON data under catadata/ into PostgreSQL. Usage: python3 etl.py # full rebuild (wipe all data and re-ingest) python3 etl.py --sync # incremental sync: only update new or changed sources python3 etl.py --transient EPXXX # only update the specified sources (multiple allowed) python3 etl.py --dump # database → files (pure export, touches no files) python3 etl.py --dump --prune # after export, move orphan files/stale CSVs to backups/dump_prune_<time>/'
import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from app import get_engine, get_session
from models import (Base, Transient, Lightcurve, FilterDef, Tag, Spectrum,
                    Article, HostGalaxy, utcnow, t0_to_mjd)
from models import refresh_distmod
from routes.tags import register_tags
import extinction

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get('AJST_DATA_DIR', os.path.join(PROJECT_ROOT, 'catadata'))
LC_DIR = os.path.join(DATA_DIR, 'lc')
INFO_DIR = os.path.join(DATA_DIR, 'info')
FILTERS_FILE = os.path.join(DATA_DIR, 'filters.json')
TAGS_FILE = os.path.join(DATA_DIR, 'tags.json')
SPECTRA_DIR = os.path.join(DATA_DIR, 'spectra')
DENIED_TSV = os.path.join(DATA_DIR, 'audit', 'denied.tsv')
MJD_EPOCH = datetime(1858, 11, 17)

# Refuted-source protection (2026-10-30)
# Background: after a maintainer rules a source deleted, its `info/` and `lc/` files are git rm'd and its database record is deleted,
# but etl's trigger condition is "the file exists" — if the files are ever accidentally restored (re-import, wrong checkout,
# fished out of an old backup, see Issue #183), both the full rebuild and --sync would pour it back as a new source,
# it would resurface on the web, and nobody would know it had already been refuted.
# `audit/denied.tsv` is therefore a hard gate: sources on the list are never ingested, files present or not.
_DENIED_CACHE = None


def denied_ids(refresh=False):
    'Read the source_id set of audit/denied.tsv (module-level cache).'
    global _DENIED_CACHE
    if _DENIED_CACHE is not None and not refresh:
        return _DENIED_CACHE
    out = set()
    if os.path.exists(DENIED_TSV):
        with open(DENIED_TSV, encoding='utf-8') as fh:
            for ln in fh:
                if not ln.strip() or ln.lstrip().startswith('#'):
                    continue
                sid = ln.split('\t')[0].strip()
                if sid and sid != 'source_id':
                    out.add(sid)
    _DENIED_CACHE = out
    return out

# The mapping from CSV column names to model fields
CSV_FIELD_MAP = {
    'time': 'time', 'time_err': 'time_err', 'time_unit': 'time_unit',
    'mjd': 'mjd',
    'band': 'band', 'flux_density': 'flux_density',
    'flux_density_err': 'flux_density_err', 'flux_density_unit': 'flux_density_unit',
    'mag_system': 'mag_system', 'Gext_corr': 'gext_corr', 'upperlimit': 'upperlimit',
    'Gext_Alambda': 'gext_Alambda',
    'mag_Gextcor': 'mag_gextcor', 'mag_Gextcor_err': 'mag_gextcor_err',
    'flux_density_Gextcor': 'flux_density_gextcor',
    'flux_density_Gextcor_err': 'flux_density_gextcor_err',
    'flux_density_Gextcor_unit': 'flux_density_gextcor_unit',
    'weights': 'weights', 'discard': 'discard', 'telescope': 'telescope',
    'instrument': 'instrument', 'reference': 'reference', 'comment': 'comment',
    'source': 'source',
}
BOOL_FIELDS = {'gext_corr', 'upperlimit', 'discard'}
FLOAT_FIELDS = {'time', 'time_err', 'mjd', 'flux_density', 'flux_density_err',
                'gext_Alambda', 'mag_gextcor', 'mag_gextcor_err',
                'flux_density_gextcor', 'flux_density_gextcor_err', 'weights'}
# Consistency check / orphan cleanup (2026-09-25)
# Why it is needed: --dump only writes and never deletes, while the full rebuild/--sync trigger on "the file exists"
# (needs_update() returns True for sources absent from the database; from_dump skips writing the CSV for 0-point sources).
# So "delete a source / delete all of a source's points" would be quietly undone by the next rebuild or sync. Identification and the
# safety gate are both pure functions (easy to test, no database), and cleanup is reversible (moved to backups/, not deleted).
PRUNE_MAX_ABS = 50        # The orphan absolute-count cap
PRUNE_MAX_FRAC = 0.20     # or this fraction of the "existing source count", taking the larger as the threshold


def list_data_files(info_dir=None, lc_dir=None):
    'Scan the data directory, return (info file dict: id->path, lc file dict: id->path).'
    info_dir = info_dir or INFO_DIR
    lc_dir = lc_dir or LC_DIR

    def scan(d, ext):
        out = {}
        if os.path.isdir(d):
            for fn in os.listdir(d):
                if fn.endswith(ext):
                    out[fn[:-len(ext)]] = os.path.join(d, fn)
        return out

    return scan(info_dir, '.json'), scan(lc_dir, '.csv')


def find_orphan_files(db_ids, info_files, lc_files):
    'Orphans = info/lc files exist but the database has no such source → a rebuild/--sync would recreate them as new sources.'
    oi = sorted(pth for tid, pth in info_files.items() if tid not in db_ids)
    ol = sorted(pth for tid, pth in lc_files.items() if tid not in db_ids)
    return oi, ol


def find_stale_lc_files(empty_ids, lc_files):
    'Stale CSVs = the source exists in the database but has 0 light-curve points, while the file still has data rows (unreadable files are skipped).'
    stale = []
    for tid in sorted(empty_ids):
        pth = lc_files.get(tid)
        if not pth:
            continue
        try:
            with open(pth, newline='') as f:
                rows = sum(1 for _ in csv.reader(f)) - 1     # Subtract the header
        except OSError:
            continue
        if rows > 0:
            stale.append(pth)
    return stale


def prune_allowed(n_orphans, n_db, force=False):
    'Safety gate: refuse pruning when there are too many orphans (prevents moving the whole file library away while the database is half-empty). Two criteria: 0 sources in the database (typical "import interrupted after a wipe") → always refuse; otherwise the orphan count must not exceed max(50, 0.2 × existing sources). To override, explicitly add --prune-force.'
    if force:
        return True, ''
    if n_db == 0:
        return False, (f"The database has 0 sources (half-empty state) but {n_orphans} orphan files: suspected unfinished import after a database wipe, refusing to prune. Add --prune-force once you have confirmed everything is correct.")
    frac = int(n_db * PRUNE_MAX_FRAC)
    limit = max(PRUNE_MAX_ABS, frac)
    if n_orphans > limit:
        return False, (f"{n_orphans} orphans > threshold {limit} (= max({PRUNE_MAX_ABS}, {PRUNE_MAX_FRAC:.0%} × {n_db} existing sources)): automatic prune refused. Add --prune-force once you have confirmed the database is not in a half-empty state.")
    return True, ''


def prune_backup_dir(data_dir=None, now=None):
    'prune is relocation, not deletion: all files are moved to <data>/backups/dump_prune_<YYYYmmdd_HHMM>/.'
    stamp = (now or datetime.now()).strftime('%Y%m%d_%H%M')
    return os.path.join(data_dir or DATA_DIR, 'backups', f'dump_prune_{stamp}')



def parse_bool(val):
    if val is None or val == '':
        return False
    return val.strip().lower() in ('y', 'yes', 'true', '1')


def canon_nested(obj):
    'Nested-container key-order normalization (extra_data/host_galaxy etc.): PostgreSQL jsonb stores by key length + byte order, and the read-back order drifts as the key set changes; on dump, output uniformly in alphabetical order so that later single-row edits no longer trigger whole-block key-order diff noise.'
    if isinstance(obj, dict):
        return {k: canon_nested(obj[k]) for k in sorted(obj)}
    if isinstance(obj, list):
        return [canon_nested(x) for x in obj]
    return obj


def parse_float(val):
    if val is None or val == '':
        return None
    try:
        number = float(val)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def get_file_mtime(path):
    "Get the file's last-modified timestamp"
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


# Time unit → seconds (for import_one_lightcurve's inline conversion)
TIME_UNIT_MAP = {
    's': 1, 'sec': 1, 'second': 1, 'seconds': 1,
    'min': 60, 'm': 60, 'minute': 60, 'minutes': 60,
    'h': 3600, 'hour': 3600, 'hours': 3600,
    'd': 86400, 'day': 86400, 'days': 86400,
}


def list_available_tids():
    'Scan the info/ and lc/ directories, find all available transient IDs'
    tids = set()
    if os.path.isdir(INFO_DIR):
        for f in os.listdir(INFO_DIR):
            if f.endswith('.json'):
                tids.add(f.replace('.json', ''))
    if os.path.isdir(LC_DIR):
        for f in os.listdir(LC_DIR):
            if f.endswith('.csv'):
                tids.add(f.replace('.csv', ''))
    return sorted(tids)


def needs_update(tid):
    'Check whether a source needs updating (file newer than the DB, or the source absent from the DB)'
    info_file = os.path.join(INFO_DIR, f'{tid}.json')
    lc_file = os.path.join(LC_DIR, f'{tid}.csv')
    info_mtime = get_file_mtime(info_file)
    lc_mtime = get_file_mtime(lc_file)
    latest_file_mtime = max(info_mtime, lc_mtime)

    sess = get_session()
    try:
        t = sess.query(Transient).filter(Transient.id == tid).first()
        if t is None:
            return True  # Absent from the DB, needs creating
        # updated_at is naive UTC; the epoch is computed in UTC and compared with the file's mtime
        db_updated = t.updated_at.replace(tzinfo=timezone.utc).timestamp() if t.updated_at else 0
        return latest_file_mtime > db_updated + 1  # A 1-second tolerance
    finally:
        sess.close()


# Import functions

def import_filters(sess, force=False):
    'Import filter definitions (idempotent upsert)'
    if not os.path.exists(FILTERS_FILE):
        print('[SKIP] filters.json not found')
        return
    with open(FILTERS_FILE) as f:
        raw = json.load(f)
    count = 0
    for fid, info in raw.items():
        existing = sess.query(FilterDef).filter(FilterDef.id == fid).first()
        if existing and not force:
            continue
        if existing:
            existing.wavelength = info.get('wavelength', 0)
            existing.filter_type = info.get('type')
            existing.vega2ab = info.get('Vega2AB', 0.0)
            existing.description = info.get('description')
            existing.extra_data = info.get('extra_data') or {}
            existing.gext_coeff = extinction.dust_coeff(existing.wavelength)
        else:
            sess.add(FilterDef(
                id=fid, wavelength=info.get('wavelength', 0),
                filter_type=info.get('type'), vega2ab=info.get('Vega2AB', 0.0),
                gext_coeff=extinction.dust_coeff(info.get('wavelength', 0)),
                description=info.get('description'),
                extra_data=info.get('extra_data') or {},
            ))
        count += 1
    sess.commit()
    print(f'  [OK] Filters: {count} checked/updated')


def import_one_transient(sess, tid):
    "Import a single transient's info JSON"
    if tid in denied_ids():
        print(f"[SKIP] {tid}: in audit/denied.tsv (refuted sources must not be rebuilt into the database)")
        return False
    info_file = os.path.join(INFO_DIR, f'{tid}.json')
    if not os.path.exists(info_file):
        return False

    with open(info_file) as f:
        data = json.load(f)

    # Parse T0 (always stored as UTC verbatim: even with a timezone marker only the time literal is taken, no conversion)
    t0 = None
    if data.get('T0'):
        try:
            t0 = datetime.fromisoformat(data['T0'].replace('Z', '+00:00'))
            if t0.tzinfo is not None:
                t0 = t0.replace(tzinfo=None)
        except (ValueError, TypeError):
            t0 = None

    # upsert
    t = sess.query(Transient).filter(Transient.id == tid).first()
    if t:
        t.ra = parse_float(data.get('ra'))
        t.dec = parse_float(data.get('dec'))
        t.t0 = t0
        t.t0_ref = data.get('T0_ref')
        t.t0_offset = parse_float(data.get('T0_offset'))
        t.t0_offset_ref = data.get('T0_offset_ref')
        t.trigger_instrument = data.get('Trigger_Instrument')
        t.redshift = parse_float(data.get('redshift'))
        t.redshift_type = data.get('redshift_type')
        t.redshift_ref = data.get('redshift_ref')
        t.pos_error = parse_float(data.get('pos_error'))
        t.pos_error_unit = data.get('pos_error_unit') or 'arcsec'
        t.pos_error_confidence = data.get('pos_error_confidence')
        t.pos_ref = data.get('pos_ref')
        t.tags = data.get('tag') or []
        t.aliases = data.get('alias') or []
        t.comment = data.get('comment')
        t.sub_tag = data.get('sub_tag') or []
        # Act only when the key exists: a dict replaces, null clears; a missing key means an old-format file, keep the original value
        if 'extra_data' in data:
            t.extra_data = data['extra_data'] if isinstance(data['extra_data'], dict) else {}
        t.updated_at = utcnow()
        extinction.refresh_ebv(t)      # Coordinates created/changed → refresh the E(B-V) cache
        refresh_distmod(t)             # Redshift created/changed → refresh the distance-modulus cache
    else:
        t = Transient(
            id=tid, ra=parse_float(data.get('ra')), dec=parse_float(data.get('dec')),
            t0=t0, t0_ref=data.get('T0_ref'),
            t0_offset=parse_float(data.get('T0_offset')),
            t0_offset_ref=data.get('T0_offset_ref'),
            trigger_instrument=data.get('Trigger_Instrument'),
            redshift=parse_float(data.get('redshift')),
            redshift_type=data.get('redshift_type'), redshift_ref=data.get('redshift_ref'),
            pos_error=parse_float(data.get('pos_error')),
            pos_error_unit=data.get('pos_error_unit') or 'arcsec',
            pos_error_confidence=data.get('pos_error_confidence'),
            pos_ref=data.get('pos_ref'), tags=data.get('tag') or [],
            aliases=data.get('alias') or [], comment=data.get('comment'),
            sub_tag=data.get('sub_tag') or [],
            extra_data=data.get('extra_data') if isinstance(data.get('extra_data'), dict) else {},
        )
        sess.add(t)
        extinction.refresh_ebv(t)      # Coordinates created → compute the E(B-V) cache
        refresh_distmod(t)             # Redshift → the distance-modulus cache
    sess.flush()

    # Register the source's primary/secondary tags into the index table (idempotent; missing descriptions left empty)
    register_tags(sess, t.tags, 'main')
    register_tags(sess, t.sub_tag, 'sub')

    # Research articles: when the info JSON carries an articles field, do a full replacement for this source (same as the light curve;
    # a missing field means an old-format file, leaving the database's existing entries untouched)
    if 'articles' in data:
        sess.query(Article).filter(Article.transient_id == tid).delete()
        for item in data.get('articles') or []:
            name = (item.get('name') or '').strip()
            url = (item.get('url') or '').strip()
            if not name or not url:
                continue
            src = item.get('source')
            # Source normalization: literature-mining / arxiv are always written as bot (a unified display convention)
            if str(src or '').strip().lower() in ('literature-mining', 'arxiv'):
                src = 'bot'
            sess.add(Article(
                transient_id=tid, name=name, url=url,
                title=item.get('title'), bibtex=item.get('bibtex'),
                source=src,
            ))
        sess.flush()

    # Host galaxy: upsert when the info JSON carries a host_galaxy field (null = delete the source's host record)
    if 'host_galaxy' in data:
        hg = data['host_galaxy']
        sess.query(HostGalaxy).filter(HostGalaxy.transient_id == tid).delete()
        if hg:
            host = HostGalaxy(
                transient_id=tid,
                ra=parse_float(hg.get('ra')), dec=parse_float(hg.get('dec')),
                redshift=parse_float(hg.get('redshift')),
                redshift_err=parse_float(hg.get('redshift_err')),
                redshift_type=hg.get('redshift_type'),
                photometry=hg.get('photometry') or [],
                derived=hg.get('derived') or {},
                comment=hg.get('comment'), source=hg.get('source'),
            )
            sess.add(host)
            extinction.refresh_ebv(host)   # Coordinates created → compute the E(B-V) cache
            refresh_distmod(host)          # Redshift → the distance-modulus cache
        sess.flush()
    return True


def import_one_lightcurve(sess, tid):
    "Import a single transient's light-curve CSV"
    if tid in denied_ids():
        print(f"[SKIP] {tid}: in audit/denied.tsv (refuted sources must not be rebuilt into the database)")
        return 0, 0
    lc_file = os.path.join(LC_DIR, f'{tid}.csv')
    if not os.path.exists(lc_file):
        return 0, 0

    # Ensure the transient exists
    t = sess.query(Transient).filter(Transient.id == tid).first()
    if not t:
        print(f'  [WARN] {tid}: LC file exists but no info JSON, creating stub')
        t = Transient(id=tid)
        sess.add(t)
        extinction.refresh_ebv(t)      # No coordinates → set None
        sess.flush()

    # Delete the old light-curve data (a full replacement for this source)
    sess.query(Lightcurve).filter(Lightcurve.transient_id == tid).delete()
    sess.flush()

    t0_mjd = t0_to_mjd(t.t0)   # When T0 exists, backfill MJD row by row (the authoritative time column)
    count = 0
    errors = 0
    with open(lc_file, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                lc = Lightcurve(transient_id=tid)
                for csv_col, model_field in CSV_FIELD_MAP.items():
                    val = row.get(csv_col, '').strip()
                    if val == '':
                        continue
                    if model_field in BOOL_FIELDS:
                        setattr(lc, model_field, parse_bool(val))
                    elif model_field in FLOAT_FIELDS:
                        setattr(lc, model_field, parse_float(val))
                    else:
                        setattr(lc, model_field, val)
                # Time units uniformly converted to seconds
                if lc.time_unit and lc.time_unit.lower().strip() != 's':
                    factor = TIME_UNIT_MAP.get(lc.time_unit.lower().strip())
                    if factor is None:
                        # Unknown units: no conversion, keep the original unit label (never misreport as 's',
                        # which would silently change the time's order of magnitude); downstream skips unknown units
                        print(f'  [WARN] {tid}: unknown time_unit '
                              f'{lc.time_unit!r}, time values kept unconverted')
                    else:
                        if factor != 1:
                            if lc.time is not None: lc.time *= factor
                            if lc.time_err is not None: lc.time_err *= factor
                        lc.time_unit = 's'
                # Flux/magnitudes keep their original values and units (mag/uJy/nJy/Jy/cgs/mJy ingested as-is);
                # mJy is uniformly written into the flux_density_gextcor column after Galactic extinction correction
                # The authoritative MJD time column: when the CSV has no mjd column, backfill from time + T0 (blank without T0)
                if lc.mjd is None and t0_mjd is not None and lc.time is not None:
                    lc.mjd = t0_mjd + lc.time / 86400.0
                sess.add(lc)
                count += 1
            except Exception as e:
                errors += 1
                if errors <= 3:
                    print(f'  [ERROR] {tid} row: {e}')
    sess.flush()
    return count, errors


def import_spectra(sess):
    'After a full rebuild: scan catadata/spectra/ and rebuild the spectra table index. Spectrum files are the authoritative storage (maintained in sync with database records on upload/delete); this step only rebuilds the file→database index; directories whose transient does not exist are skipped. Galactic-extinction-corrected spectra (gext_corr=true inside the file) are secondary products attached to an original spectrum: two passes — create parent rows first, then attach parent_id by parent_filename.'
    if not os.path.isdir(SPECTRA_DIR):
        print('  [SKIP] spectra dir not found')
        return
    count, child_count, errors, skipped, orphan = 0, 0, 0, 0, 0

    def _mk_row(tid, fname, obj_name, sp, parent_id=None):
        data = sp.get('data') or []
        wavs = [float(p[0]) for p in data if p]
        obs_date = None
        mjd = sp.get('time')
        if mjd not in (None, ''):
            try:
                obs_date = MJD_EPOCH + timedelta(days=float(mjd))
            except (TypeError, ValueError):
                obs_date = None
        extra = {
            'observer': sp.get('observer'), 'reducer': sp.get('reducer'),
            'u_fluxes': sp.get('u_fluxes'),
            'u_wavelengths': sp.get('u_wavelengths'),
            'mjd': sp.get('time'), 'sn_name': obj_name,
            'flux_type': sp.get('flux_type', 'absolute'),
            'has_err': any(len(p) > 2 for p in data),
            'source': 'file_scan', 'n_points': len(data),
        }
        if sp.get('gext_corr'):
            extra.update({'gext_corr': True, 'gext_ebv': sp.get('gext_ebv'),
                          'gext_rv': sp.get('gext_rv'),
                          'parent_filename': sp.get('parent_filename')})
        return Spectrum(
            transient_id=tid,
            filename=sp.get('filename') or fname[:-5],
            wavelength_min=min(wavs) if wavs else None,
            wavelength_max=max(wavs) if wavs else None,
            instrument=sp.get('instrument'),
            observation_date=obs_date,
            file_path=f'catadata/spectra/{tid}/{fname}',
            file_type='json',
            spec_type=(sp.get('spec_type') or 'transient')
                      if sp.get('spec_type') in ('transient', 'host', 'mix')
                      else 'transient',
            # Wavelength type: vacuum/air; missing/invalid → NULL (blank treated as air wavelength)
            wavelength_type=(sp.get('wavelength_type')
                             if sp.get('wavelength_type') in ('vacuum', 'air')
                             else None),
            parent_id=parent_id,
            extra_data=extra,
        )

    for tid in sorted(os.listdir(SPECTRA_DIR)):
        tdir = os.path.join(SPECTRA_DIR, tid)
        if not os.path.isdir(tdir):
            continue
        if not sess.query(Transient).filter(Transient.id == tid).first():
            print(f'  [WARN] spectra/{tid}: transient not in DB, skipped')
            skipped += 1
            continue
        parsed = []
        for fname in sorted(os.listdir(tdir)):
            if not fname.endswith('.json'):
                continue
            try:
                with open(os.path.join(tdir, fname)) as f:
                    payload = json.load(f)
                obj_name, obj = next(iter(payload.items()))
                sp = obj.get('spectra', obj) if isinstance(obj, dict) else {}
                parsed.append((fname, obj_name, sp))
            except Exception as e:
                errors += 1
                if errors <= 3:
                    print(f'  [ERROR] spectra {tid}/{fname}: {e}')
        # First pass: non-corrected files create parent rows
        id_by_filename = {}
        for fname, obj_name, sp in parsed:
            if sp.get('gext_corr'):
                continue
            try:
                row = _mk_row(tid, fname, obj_name, sp)
                sess.add(row)
                sess.flush()
                id_by_filename[row.filename] = row.id
                count += 1
            except Exception as e:
                errors += 1
                if errors <= 3:
                    print(f'  [ERROR] spectra {tid}/{fname}: {e}')
        # Second pass: corrected files re-read parent_filename to attach to parents
        for fname, obj_name, sp in parsed:
            if not sp.get('gext_corr'):
                continue
            parent_id = id_by_filename.get(sp.get('parent_filename'))
            if parent_id is None:
                print(f'  [WARN] spectra {tid}/{fname}: parent '
                      f"{sp.get('parent_filename')} not found, skipped")
                orphan += 1
                continue
            try:
                sess.add(_mk_row(tid, fname, obj_name, sp, parent_id=parent_id))
                child_count += 1
            except Exception as e:
                errors += 1
                if errors <= 3:
                    print(f'  [ERROR] spectra {tid}/{fname}: {e}')
    sess.flush()
    print(f'  [OK] Spectra index rebuilt: {count} files + {child_count} corrected'
          f' ({errors} errors, {orphan} orphans, {skipped} dirs skipped)')


def ensure_default_tags(sess):
    "Create the default tags (idempotent). Primary tag layer (kind='main')."
    default_tags = [
        ('fxt', 'EP/FXT fast X-ray transient', '#e74c3c'),
        ('grb', 'Gamma-ray burst', '#3498db'),
        ('sn', 'Supernova', '#2ecc71'),
        ('tde', 'Tidal disruption event', '#9b59b6'),
    ]
    for name, desc, color in default_tags:
        existing = sess.query(Tag).filter(Tag.name == name, Tag.kind == 'main').first()
        if not existing:
            sess.add(Tag(name=name, kind='main', description=desc, color=color))
    sess.commit()


def import_tags(sess, force=False):
    'Import the tag index from catadata/tags.json (idempotent upsert; with force, description/color follow the file)'
    if not os.path.exists(TAGS_FILE):
        print('[SKIP] tags.json not found')
        return
    with open(TAGS_FILE) as f:
        raw = json.load(f)
    items = raw if isinstance(raw, list) else raw.get('tags', [])
    count = 0
    for item in items:
        name = (item.get('name') or '').strip()
        kind = item.get('kind') if item.get('kind') in ('main', 'sub') else 'main'
        if not name:
            continue
        existing = sess.query(Tag).filter(Tag.name == name, Tag.kind == kind).first()
        if existing:
            if force:
                existing.description = item.get('description')
                existing.color = item.get('color')
                count += 1
            continue
        sess.add(Tag(name=name, kind=kind,
                     description=item.get('description'),
                     color=item.get('color')))
        count += 1
    sess.commit()
    print(f'  [OK] Tags: {count} imported/updated')


def register_used_tags(sess):
    'Register all active primary/secondary tags of the transients table into the index table (missing descriptions left empty, idempotent)'
    main_rows = sess.execute(text(
        "SELECT DISTINCT elem FROM transients, LATERAL "
        "jsonb_array_elements_text(tags) elem "
        "WHERE jsonb_typeof(tags) = 'array'")).fetchall()
    sub_rows = sess.execute(text(
        "SELECT DISTINCT elem FROM transients, LATERAL "
        "jsonb_array_elements_text(sub_tag) elem "
        "WHERE jsonb_typeof(sub_tag) = 'array'")).fetchall()
    register_tags(sess, [r[0] for r in main_rows], 'main')
    register_tags(sess, [r[0] for r in sub_rows], 'sub')
    sess.commit()


def dump_tags(sess):
    'Write the tag index table back to catadata/tags.json (part of --dump; full overwrite)'
    rows = sess.query(Tag).order_by(Tag.kind, Tag.name).all()
    out = [{'name': r.name, 'kind': r.kind, 'description': r.description,
            'color': r.color} for r in rows]
    with open(TAGS_FILE, 'w') as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write('\n')
    print(f'  [OK] Tags dumped: {len(out)} entries')


def dump_filters(sess):
    "Write the database's current filter definitions back to filters.json (part of --dump). The order of pre-existing entries in the file is preserved; new entries are appended sorted by id."
    rows = {r.id: r for r in sess.query(FilterDef).all()}
    old = {}
    if os.path.exists(FILTERS_FILE):
        with open(FILTERS_FILE) as f:
            old = json.load(f)
    out = {}
    for fid in old:
        if fid in rows:
            r = rows[fid]
            out[fid] = {'wavelength': r.wavelength, 'type': r.filter_type,
                        'Vega2AB': r.vega2ab, 'description': r.description}
            if r.extra_data:
                out[fid]['extra_data'] = r.extra_data
    for fid in sorted(set(rows) - set(old)):
        r = rows[fid]
        out[fid] = {'wavelength': r.wavelength, 'type': r.filter_type,
                    'Vega2AB': r.vega2ab, 'description': r.description}
        if r.extra_data:
            out[fid]['extra_data'] = r.extra_data
    with open(FILTERS_FILE, 'w') as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        # Note: filters.json historically has no trailing newline, and the tmplibrary engine pins this file by sha256
        # (the filter_vendor guard CA-01), so **never** append a newline — keep it byte-identical
    print(f'  [OK] Filters dumped: {len(out)} entries')


def from_dump(sess, prune=False, prune_force=False, transient_ids=None):
    "Export the database's current content back to catadata/ files. After export, run a consistency check: report orphan files (source no longer in the database) and stale CSVs (0 points in the database but rows in the file). With prune=True, move them to backups/dump_prune_<time>/ (reversible); when the orphan count exceeds the safety threshold and prune_force was not given, refuse to prune and exit with code 2."
    import csv as csv_mod
    import io

    os.makedirs(INFO_DIR, exist_ok=True)
    os.makedirs(LC_DIR, exist_ok=True)

    if not transient_ids:
        dump_filters(sess)
        dump_tags(sess)

    transients_query = sess.query(Transient).order_by(Transient.id)
    if transient_ids:
        transients_query = transients_query.filter(Transient.id.in_(transient_ids))
    transients = transients_query.all()
    n_info = 0
    n_lc = 0
    empty_ids = set()

    for t in transients:
        # Write the info JSON
        # Since v2.30: canonical field keys are always present, with empty values written explicitly as null (external validation/enrichment never guesses key existence;
        # the import side treats null = clear/unset, round-trip semantics unchanged)
        info = {
            'transient_id': t.id,
            'alias': t.aliases or [],
            'ra': t.ra,
            'dec': t.dec,
            'T0': (t.t0.isoformat() + 'Z' if t.t0 else None),
            'T0_ref': t.t0_ref,
            'T0_offset': t.t0_offset,
            'T0_offset_ref': t.t0_offset_ref,
            'Trigger_Instrument': t.trigger_instrument,
            'redshift': t.redshift,
            'tag': t.tags or [],
            'pos_error': t.pos_error,
            'pos_ref': t.pos_ref,
            'redshift_type': t.redshift_type,
            'redshift_ref': t.redshift_ref,
            'comment': t.comment,
            'sub_tag': t.sub_tag or [],
            'pos_error_unit': t.pos_error_unit or 'arcsec',
            'pos_error_confidence': t.pos_error_confidence,
            'extra_data': t.extra_data or None,
        }
        # Research articles are written to disk too (the articles field is always written; an empty list means the source has no articles,
        # and the import side does a full replacement on this field, so a full rebuild never loses article data)
        arts = sess.query(Article).filter(
            Article.transient_id == t.id).order_by(Article.id).all()
        info['articles'] = [
            {k: v for k, v in {
                'name': a.name, 'title': a.title, 'url': a.url,
                'bibtex': a.bibtex, 'source': a.source,
            }.items() if v is not None}
            for a in arts
        ]
        # Host galaxy written to disk: the key is always present, explicitly null without a host (the import side treats null = delete the source's host record)
        hg = sess.query(HostGalaxy).filter(HostGalaxy.transient_id == t.id).first()
        info['host_galaxy'] = None
        if hg:
            info['host_galaxy'] = {k: v for k, v in {
                'ra': hg.ra, 'dec': hg.dec,
                'redshift': hg.redshift, 'redshift_err': hg.redshift_err,
                'redshift_type': hg.redshift_type,
                'photometry': hg.photometry or [],
                'derived': hg.derived or {},
                'comment': hg.comment, 'source': hg.source,
            }.items() if v is not None and v != {} and v != []}
        for k in ('extra_data', 'host_galaxy', 'articles'):
            if info.get(k):
                info[k] = canon_nested(info[k])
        with open(os.path.join(INFO_DIR, f'{t.id}.json'), 'w') as f:
            json.dump(info, f, indent=2, ensure_ascii=False)
            f.write('\n')   # Historical files all carry a trailing newline; keep it to avoid whole-file diff noise
        n_info += 1

        # Write the lc CSV
        lcs = sess.query(Lightcurve).filter(
            Lightcurve.transient_id == t.id
        ).order_by(Lightcurve.time, Lightcurve.id).all()

        if lcs:
            fields = [
                'time', 'time_err', 'time_unit', 'mjd', 'band',
                'flux_density', 'flux_density_err', 'flux_density_unit',
                'mag_system', 'Gext_corr', 'upperlimit',
                'Gext_Alambda', 'mag_Gextcor', 'mag_Gextcor_err',
                'flux_density_Gextcor', 'flux_density_Gextcor_err',
                'flux_density_Gextcor_unit', 'weights', 'discard',
                'telescope', 'instrument', 'reference', 'comment',
                'source',
            ]
            lc_path = os.path.join(LC_DIR, f'{t.id}.csv')
            lineterminator = '\n'
            if os.path.exists(lc_path):
                with open(lc_path, 'rb') as old_file:
                    if b'\r\n' in old_file.read(65536):
                        lineterminator = '\r\n'
            with open(lc_path, 'w', newline='') as f:
                writer = csv_mod.writer(f, lineterminator=lineterminator)
                writer.writerow(fields)
                for lc in lcs:
                    row = []
                    for col in fields:
                        val = getattr(lc, CSV_FIELD_MAP.get(col, col), '')
                        if isinstance(val, bool):
                            val = 'y' if val else 'n'
                        elif val is None:
                            val = ''
                        row.append(val)
                    writer.writerow(row)
            n_lc += len(lcs)
        else:
            # 0 light-curve points for this source: no CSV is written here (the original semantics kept), and the old file remains a "stale CSV"
            empty_ids.add(t.id)


    # Consistency check (always reported; cleanup requires explicit --prune)
    db_ids = {r[0] for r in sess.query(Transient.id).all()}
    info_files, lc_files = list_data_files()
    orphan_info, orphan_lc = find_orphan_files(db_ids, info_files, lc_files)
    stale_lc = find_stale_lc_files(empty_ids, lc_files)
    n_orph = len(orphan_info) + len(orphan_lc)
    pending = orphan_info + orphan_lc + stale_lc

    print(f'\n{"=" * 50}')
    print(f'Dump complete: {n_info} info files, {n_lc} LC points')
    print(f'{"=" * 50}')

    if not pending:
        print('[OK] Consistency: files and database match one-to-one (no orphans, no stale CSVs)')
        return

    print(f"[WARN] {n_orph} orphan files (info {len(orphan_info)} / lc {len(orphan_lc)}), {len(stale_lc)} stale CSVs")
    for pth in pending[:10]:
        print('   -', os.path.relpath(pth, DATA_DIR))
    if len(pending) > 10:
        print(f"…and {len(pending) - 10} more")
    print('Impact: the next full rebuild or --sync will pour them back into the database as "new sources/old points".')
    if not prune:
        print('Cleanup: add --prune (moved to backups/dump_prune_<time>/, reversible)')
        return

    ok, why = prune_allowed(n_orph, len(db_ids), force=prune_force)
    if not ok:
        print(f'[REFUSE] {why}')
        sys.exit(2)

    dest = prune_backup_dir()
    os.makedirs(os.path.join(dest, 'info'), exist_ok=True)
    os.makedirs(os.path.join(dest, 'lc'), exist_ok=True)
    moved = 0
    for pth in orphan_info:
        os.replace(pth, os.path.join(dest, 'info', os.path.basename(pth)))
        moved += 1
    for pth in orphan_lc + stale_lc:
        os.replace(pth, os.path.join(dest, 'lc', os.path.basename(pth)))
        moved += 1
    print(f"[OK] Moved {moved} files -> {os.path.relpath(dest, DATA_DIR)}/ (to restore: copy the files in info/ lc/ back to their original locations)")


# The main entry

def main():
    parser = argparse.ArgumentParser(description='AJST Catalog ETL')
    parser.add_argument('--sync', action='store_true',
                        help='Incremental sync: only update sources whose files changed.')
    parser.add_argument('--transient', nargs='+',
                        help='Update only the specified transient IDs (multiple allowed).')
    parser.add_argument('--transients', nargs='+', dest='transient',
                        help='(same as --transient)')
    parser.add_argument('--filters', action='store_true',
                        help='Force-refresh the filter definitions.')
    parser.add_argument('--dump', action='store_true',
                        help='Export the current database contents back to the catadata/ files (info JSON + lc CSV + filters.json).')
    parser.add_argument('--prune', action='store_true',
                        help='Use with --dump: move orphan files and stale CSVs to backups/dump_prune_<time>/ (report only by default, no cleanup; files are moved to the backup directory, reversible).')
    parser.add_argument('--prune-force', action='store_true',
                        help='Run --prune even when the orphan count exceeds the safety threshold (max(50, number of existing sources × 0.2)).')
    args = parser.parse_args()

    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text('SELECT 1'))
    print('[OK] PostgreSQL connection')
    Base.metadata.create_all(engine)

    # Decide which transient IDs to process
    if args.transient:
        tids = args.transient
        mode = 'Specified sources'
    elif args.sync:
        all_tids = list_available_tids()
        denied = denied_ids()
        restored = sorted(set(all_tids) & denied)
        if restored:
            more = '' if len(restored) <= 5 else f"and {len(restored)} in total"
            print(f"[!!] info/lc files still exist although the source is in audit/denied.tsv (accidental restore?): {restored[:5]}{more}")
            print("They will not be ingested. Check whether the source's files should be deleted, or revoke the record in denied.tsv (Issue #183 process).")
        tids = [tid for tid in all_tids if tid not in denied and needs_update(tid)]
        mode = 'Incremental sync'
        print(f"[INFO] Scanned {len(all_tids)} available sources; needing update: {len(tids)}")
    else:
        tids = None  # Full
        mode = 'Full rebuild'

    print(f'=== ETL: {mode} ===')

    sess = get_session()
    try:
        # dump is a pure export: it must be handled and returned first, never running import first (otherwise the
        # older file content would overwrite newer data in the database, e.g. filter extra_data)
        if args.dump:
            from_dump(sess, prune=args.prune, prune_force=args.prune_force,
                      transient_ids=args.transient)
            return

        # Filters (in incremental mode, check whether the DB has them; import from the file only if absent)
        if args.filters or not args.sync:
            print('\n--- Filters ---')
            import_filters(sess, force=args.filters or not args.sync)
        else:
            # In incremental mode, check whether the DB already has the filter
            existing_count = sess.query(FilterDef).count()
            if existing_count == 0 and os.path.exists(FILTERS_FILE):
                print('\n--- Filters (needed) ---')
                import_filters(sess, force=True)

        # Tags (incremental mode; full mode must rebuild after TRUNCATE, see below)
        if args.sync:
            ensure_default_tags(sess)
            import_tags(sess)   # Fill in entries missing from tags.json (without overwriting existing descriptions)

        # Full mode: wipe and rebuild
        if tids is None:
            print('\n--- Clearing old data ---')
            with engine.connect() as conn:
                conn.execute(text('TRUNCATE TABLE lightcurves, transient_tags, '
                                  'transients, filters, tags, extinction_corrections, '
                                  'spectra, images, fitting_results, host_galaxies '
                                  'RESTART IDENTITY CASCADE'))
                conn.commit()
            print('[OK] Cleared')

            # Re-import filters (they were truncated)
            with engine.connect() as conn:
                conn.execute(text('SELECT 1'))
            import_filters(sess, force=True)

            # Default tags are also wiped by TRUNCATE and must be rebuilt after the wipe;
            # tags.json (the tag index table's on-disk form) is then poured in with the file as authoritative
            ensure_default_tags(sess)
            import_tags(sess, force=True)

            tids = list_available_tids()
            print(f'\n--- Importing {len(tids)} transients ---')
            for tid in tids:
                import_one_transient(sess, tid)
            sess.commit()
            print(f'  [OK] {len(tids)} transients')

            # All primary/secondary tags appearing in the data are registered into the index table (tags.json-uncovered ones get empty-description rows)
            register_used_tags(sess)

            print(f'\n--- Importing lightcurves ---')
            total_lc = 0
            total_err = 0
            for tid in tids:
                c, e = import_one_lightcurve(sess, tid)
                total_lc += c
                total_err += e
            sess.commit()
            print(f'  [OK] {total_lc} points ({total_err} errors)')

            # The spectra table is also wiped by TRUNCATE; rebuild the index from the files
            print(f'\n--- Rebuilding spectra index ---')
            import_spectra(sess)
            sess.commit()

            print(f'\n{"=" * 50}')
            print(f'Full rebuild: {len(tids)} transients, {total_lc} LC points')
            print(f'{"=" * 50}')

        # Incremental / specified-source mode
        else:
            if not tids:
                print('[OK] All sources are up to date; no update needed')
                return

            total_lc = 0
            total_err = 0
            for tid in tids:
                print(f'\n--- {tid} ---')
                ok = import_one_transient(sess, tid)
                if ok:
                    print(f'  [OK] Info updated')
                c, e = import_one_lightcurve(sess, tid)
                total_lc += c
                total_err += e
                print(f'  [OK] LC: {c} points ({e} errors)')
            sess.commit()

            print(f'\n{"=" * 50}')
            print(f'{mode}: {len(tids)} transients, {total_lc} LC points')
            print(f'{"=" * 50}')

    finally:
        sess.close()


if __name__ == '__main__':
    main()
