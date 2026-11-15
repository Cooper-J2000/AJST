"GCN circular archive browsing and online update. GET /api/gcn/ids — all circular ids (numeric ascending, cached). GET /api/gcn/<cid> — a single circular's JSON content. GET /api/gcn/<cid>/related — light-curve records in the catalog related to that GCN (reference exact + burst-name fuzzy). GET /api/gcn/status — archive overview + update job status. POST /api/gcn/update — download the latest full package from NASA GCN and replace the archive (login required, background thread)"
import json
import os
import re
import shutil
import tarfile
import threading
import urllib.request
from datetime import datetime, timezone

from flask import Blueprint, jsonify
from sqlalchemy import cast, String, or_

from app import get_session, require_auth
from config import GCN_ARCHIVE_DIR
from models import Lightcurve, Transient

gcn_bp = Blueprint('gcn', __name__)

GCN_ARCHIVE_URL = 'https://gcn.nasa.gov/circulars/archive.json.tar.gz'

# The id-list cache (directory mtime + entry count as the invalidation signature)
_ids_cache = {'ids': [], 'signature': None}


def _scan_ids():
    try:
        entries = os.listdir(GCN_ARCHIVE_DIR)
        sig = (os.path.getmtime(GCN_ARCHIVE_DIR), len(entries))
    except OSError:
        _ids_cache.update(ids=[], signature=None)
        return []
    if _ids_cache['signature'] == sig:
        return _ids_cache['ids']
    ids = []
    for fn in entries:
        if fn.endswith('.json'):
            try:
                ids.append(int(fn[:-5]))
            except ValueError:
                continue
    ids.sort()
    _ids_cache.update(ids=ids, signature=sig)
    return ids


def _invalidate_cache():
    _ids_cache['signature'] = None


@gcn_bp.route('/ids')
def list_ids():
    return jsonify({'ids': _scan_ids()})


@gcn_bp.route('/<int:cid>')
def get_circular(cid):
    path = os.path.join(GCN_ARCHIVE_DIR, f'{cid}.json')
    if not os.path.isfile(path):
        return {'error': 'Not found'}, 404
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        return {'error': f"Failed to read: {e}"}, 500
    return jsonify(data)


# Related light-curve records
# Burst-name token extraction (the regex kept in sync with the frontend's gcn_tool.js / tools/gcn_index.py)
_GRB_RE = re.compile(r'\bGRB\s?(\d{6})([A-Z])?\b', re.I)
_EP_RE = re.compile(r'\bEP\s?(2\d{5}[a-z])\b', re.I)

# High-energy bands (X-ray/gamma, e.g. 10keV, 0.3-10keV): usually not reported in GCNs; not shown in the related panel
_HE_BAND_SQL = r'\d+(\.\d+)?\s*(kev|mev|gev)\M|^(kev|mev|gev)$'


def _extract_name_tokens(data):
    text = (data.get('subject') or '') + '\n' + (data.get('body') or '')
    tokens = set()
    for m in _GRB_RE.finditer(text):
        tokens.add(('GRB' + m.group(1) + (m.group(2) or '')).upper())
    for m in _EP_RE.finditer(text):
        tokens.add('EP' + m.group(1).lower())
    return sorted(tokens)


@gcn_bp.route('/<int:cid>/related')
def related_lightcurves(cid):
    'Light-curve records in the catalog related to that GCN, for cross-checking in the reader tool. exact: reference explicitly contains GCN<cid> (the row-level extra_data column was retired in v2.40 and no longer participates in matching). fuzzy: burst names appearing in the body match sources in the catalog (id or aliases); all their light-curve records are returned.'
    path = os.path.join(GCN_ARCHIVE_DIR, f'{cid}.json')
    if not os.path.isfile(path):
        return {'error': 'Not found'}, 404
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        return {'error': f"Failed to read: {e}"}, 500

    sess = get_session()
    try:
        # 1) reference exact hits: notations like 'GCN44171' / 'GCN 44171' / '...(GCN11024)',
        # with no further digits allowed around the circular number, avoiding GCN11024 falsely matching 1102
        pattern = rf'gcn\s*#?\s*{cid}(?![0-9])'
        exact = (sess.query(Lightcurve)
                 .filter(Lightcurve.reference.op('~*')(pattern))
                 .filter(~Lightcurve.band.op('~*')(_HE_BAND_SQL))
                 .order_by(Lightcurve.transient_id, Lightcurve.time)
                 .all())
        exact_ids = {lc.id for lc in exact}

        # 2) burst-name fuzzy matching: token → source (id prefix / alias substring, including the "GRB 250610B" spaced variant)
        tokens = _extract_name_tokens(data)
        conds = []
        for tok in tokens[:20]:
            variants = {tok}
            m = re.match(r'([A-Za-z]+)(\d.*)', tok)
            if m:
                variants.add(f'{m.group(1)} {m.group(2)}')
            for v in variants:
                conds.append(Transient.id.ilike(v))
                conds.append(Transient.id.ilike(v + '%'))
                conds.append(cast(Transient.aliases, String).ilike(f'%{v}%'))
        fuzzy = []
        matched_transients = {}
        if conds:
            transients = (sess.query(Transient).filter(or_(*conds))
                          .order_by(Transient.id).limit(10).all())
            tids = [t.id for t in transients]
            for t in transients:
                low_id = t.id.lower()
                hits = [tok for tok in tokens
                        if low_id.startswith(tok.lower().replace(' ', ''))
                        or any(tok.lower().replace(' ', '') in
                               str(a).lower().replace(' ', '') for a in (t.aliases or []))]
                matched_transients[t.id] = hits
            if tids:
                fuzzy = [lc for lc in (sess.query(Lightcurve)
                         .filter(Lightcurve.transient_id.in_(tids))
                         .filter(~Lightcurve.band.op('~*')(_HE_BAND_SQL))
                         .order_by(Lightcurve.transient_id, Lightcurve.time)
                         .limit(400).all())
                         if lc.id not in exact_ids]

        return jsonify({
            'circular_id': cid,
            'tokens': tokens,
            'matched_transients': matched_transients,
            'exact': [lc.to_dict() for lc in exact],
            'fuzzy': [lc.to_dict() for lc in fuzzy],
        })
    finally:
        sess.close()


# Online update (a background thread + status polling)
_update_status = {
    'state': 'idle',      # idle / downloading / extracting / done / error
    'message': '',
    'started_at': None,
    'finished_at': None,
}
_update_lock = threading.Lock()
_update_thread = None   # The current update thread handle (read/written only under the lock)
_update_gen = 0         # The job generation: the old thread verifies on teardown, and with a mismatched generation writes no status/touches no directory


def _utcnow_iso():
    return datetime.now(timezone.utc).isoformat()


def _set_update(state, message=''):
    _update_status.update(state=state, message=message)
    if state in ('done', 'error'):
        _update_status['finished_at'] = _utcnow_iso()


def _is_current(gen):
    with _update_lock:
        return gen == _update_gen


def _run_update(gen):
    def _set(state, message=''):
        if _is_current(gen):
            _set_update(state, message)
    base = os.path.dirname(GCN_ARCHIVE_DIR)          # catadata/gcn
    tar_path = os.path.join(base, 'archive.json.tar.gz')
    extract_tmp = os.path.join(base, '_gcn_extract_tmp')
    backup_dir = os.path.join(base, 'archive.backup')
    try:
        # 1. Download (a 60s timeout per socket operation, preventing a hung connection from leaving the status stuck at downloading forever)
        _set('downloading', f"Downloading {GCN_ARCHIVE_URL} ...")
        req = urllib.request.Request(GCN_ARCHIVE_URL,
                                     headers={'User-Agent': 'ajst-catalog/1.0'})
        with urllib.request.urlopen(req, timeout=60) as r, open(tar_path, 'wb') as f:
            shutil.copyfileobj(r, f)

        # 2. Extract to a temporary directory (the package contains the archive.json/ top-level directory)
        _set('extracting', 'Download complete; unpacking...')
        if os.path.exists(extract_tmp):
            shutil.rmtree(extract_tmp)
        os.makedirs(extract_tmp)
        with tarfile.open(tar_path, 'r:gz') as tar:
            # filter='data' rejects absolute paths/path-traversal members (3.12+; fall back on older patch versions without the parameter)
            try:
                tar.extractall(path=extract_tmp, filter='data')
            except TypeError:
                tar.extractall(path=extract_tmp)
        new_archive = os.path.join(extract_tmp, 'archive.json')
        if not os.path.isdir(new_archive) or not any(
                fn.endswith('.json') for fn in os.listdir(new_archive)):
            raise RuntimeError('Invalid unpacked result: archive.json/ not found, or it contains no JSON files')

        # 3. Replace (the old directory is renamed as a backup first, rollback possible on failure)
        if os.path.exists(backup_dir):
            shutil.rmtree(backup_dir)
        if os.path.isdir(GCN_ARCHIVE_DIR):
            os.rename(GCN_ARCHIVE_DIR, backup_dir)
        try:
            os.rename(new_archive, GCN_ARCHIVE_DIR)
        except Exception:
            if os.path.isdir(backup_dir):
                os.rename(backup_dir, GCN_ARCHIVE_DIR)
            raise

        # 4. Cleanup (a generation mismatch means a newer job has taken over the shared directory; the old thread no longer touches the directory/status)
        if _is_current(gen):
            shutil.rmtree(extract_tmp, ignore_errors=True)
            shutil.rmtree(backup_dir, ignore_errors=True)
            if os.path.exists(tar_path):
                os.unlink(tar_path)
            _invalidate_cache()
            _set_update('done', f"Archive updated; {len(_scan_ids())} issues in total")
    except Exception as e:
        if _is_current(gen):
            # Rollback: restore the backup when the new directory does not exist and the backup is still there
            if not os.path.isdir(GCN_ARCHIVE_DIR) and os.path.isdir(backup_dir):
                os.rename(backup_dir, GCN_ARCHIVE_DIR)
            shutil.rmtree(extract_tmp, ignore_errors=True)
            if os.path.exists(tar_path):
                os.unlink(tar_path)
            _invalidate_cache()
            _set_update('error', f"Failed to update: {e}")


@gcn_bp.route('/status')
def archive_status():
    ids = _scan_ids()
    try:
        mtime = datetime.fromtimestamp(
            os.path.getmtime(GCN_ARCHIVE_DIR), timezone.utc).isoformat()
    except OSError:
        mtime = None
    return jsonify({
        'count': len(ids),
        'latest_id': ids[-1] if ids else None,
        'archive_mtime': mtime,
        'update': dict(_update_status),
    })


@gcn_bp.route('/update', methods=['POST'])
@require_auth
def update_archive():
    global _update_thread, _update_gen
    with _update_lock:
        if _update_status['state'] in ('downloading', 'extracting'):
            # Self-healing: reset the status and retry only when the old thread is genuinely dead (it exited exceptionally before writing the status) and more than 30 minutes have passed;
            # if the thread is still alive, treat it as a normally slow job and return 409 directly,
            # avoiding old/new threads concurrently writing the same tar_path/extract_tmp and overwriting each other's status
            alive = _update_thread is not None and _update_thread.is_alive()
            stale = False
            if not alive:
                try:
                    started = datetime.fromisoformat(_update_status['started_at'] or '')
                    stale = (datetime.now(timezone.utc) - started).total_seconds() > 1800
                except (TypeError, ValueError):
                    stale = True
            if not stale:
                return {'error': 'An update job is already running.',
                        'state': _update_status['state']}, 409
            _set_update('error', 'The previous update timed out or hung; the state has been reset')
        _update_gen += 1
        _update_status.update(state='downloading', message='Starting download...',
                              started_at=_utcnow_iso(), finished_at=None)
        _update_thread = threading.Thread(target=_run_update,
                                          args=(_update_gen,), daemon=True)
        _update_thread.start()
    return {'status': 'started'}
