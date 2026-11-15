'Spectrum data. GET /api/spectra?transient_id=X — a source\'s spectrum metadata list (including corrected sub-spectra\'s parent_id/gext_corr). GET /api/spectra/<id> — one spectrum\'s complete data (the wavelength-flux arrays). GET /api/spectra/<id>/download — download as two/three-column text (with # header metadata). POST /api/spectra/upload — upload a spectrum (login required), supporting two formats: 1) two/three-column text: wavelength(Å) flux [flux error], with # comment lines possibly carrying key=value headers; 2) OpenSNSpectra-style JSON: {"<name>": {"spectra": {..., "data": [[wl, flux], ...]}}}. POST /api/spectra/<id>/gext_correct — generate/overwrite this original spectrum\'s Galactic-extinction-corrected spectrum (logged-in users). After server-side validation everything is normalized uniformly into JSON storage (wavelength in Å, flux in erg/s/cm^2/Å). The corrected spectrum is a secondary product attached to the original (parent_id), deleted in cascade when the original is deleted.'
import json, os, re
from datetime import datetime, timedelta
from urllib.parse import quote
from flask import Blueprint, jsonify, request, Response
from app import get_session, require_auth, require_admin
from models import Spectrum, Transient
import extinction
import wavconvert

spectra_bp = Blueprint('spectra', __name__)

# The project root (backend's parent)
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPECTRA_DIR = os.path.join(PROJECT_ROOT, 'catadata', 'spectra')
# The path-traversal guard's prefix: with the separator, so same-prefix directories like catadata/spectra-evil cannot pass
SPECTRA_DIR_PREFIX = SPECTRA_DIR + os.sep
MJD_EPOCH = datetime(1858, 11, 17)

MIN_POINTS = 10
WL_MIN, WL_MAX = 100.0, 1e7  # Å, the plausible wavelength range


@spectra_bp.route('', methods=['GET'])
def list_spectra():
    sess = get_session()
    try:
        q = sess.query(Spectrum)
        tid = request.args.get('transient_id')
        if tid:
            q = q.filter(Spectrum.transient_id == tid)
        rows = q.order_by(Spectrum.observation_date).all()
        return jsonify([r.to_dict() for r in rows])
    finally:
        sess.close()


@spectra_bp.route('/<int:spec_id>', methods=['GET'])
def get_spectrum(spec_id):
    sess = get_session()
    try:
        r = sess.query(Spectrum).filter(Spectrum.id == spec_id).first()
        if not r:
            return {'error': 'Not found'}, 404
        path = os.path.normpath(os.path.join(PROJECT_ROOT, r.file_path))
        # Path-traversal guard: only catadata/spectra is allowed
        if not path.startswith(SPECTRA_DIR_PREFIX):
            return {'error': 'invalid path'}, 400
        if not os.path.exists(path):
            return {'error': 'spectrum file missing', 'file_path': r.file_path}, 404
        with open(path) as f:
            data = json.load(f)
        _coerce_spec_data(data)
        # Before returning, unify the wavelength column to vacuum: when wavelength_type is 'air' or NULL (blank),
        # treat as air wavelength and convert (only ≥2000 Å, unit Å); 'vacuum' is not converted.
        # The stored file and the download endpoint keep the original wavelengths untouched; conversion happens only on the read/processing path.
        converted = False
        for obj in data.values():
            sp = obj.get('spectra') if isinstance(obj, dict) else None
            if sp and sp.get('data'):
                sp['data'], c = wavconvert.to_vacuum_points(
                    sp['data'], r.wavelength_type, sp.get('u_wavelengths'))
                converted = converted or c
        meta = r.to_dict()
        meta['wavelength_converted'] = converted
        return jsonify({'meta': meta, 'data': data})
    finally:
        sess.close()


def _coerce_spec_data(data):
    "Some sources' JSONs carry numeric values as strings (e.g. OpenSNSpectra); convert to numeric types uniformly"
    for obj in data.values():
        sp = obj.get('spectra') if isinstance(obj, dict) else None
        if not sp or 'data' not in sp:
            continue
        coerced = []
        for d in sp['data']:
            try:
                row = [float(d[0]), float(d[1])]
                if len(d) > 2 and d[2] not in (None, ''):
                    row.append(float(d[2]))
                coerced.append(row)
            except (TypeError, ValueError, IndexError):
                continue
        sp['data'] = coerced


@spectra_bp.route('/<int:spec_id>/download', methods=['GET'])
def download_spectrum(spec_id):
    'Export as plain text: # comment-line metadata + two/three columns (wavelength Å, flux [error])'
    sess = get_session()
    try:
        r = sess.query(Spectrum).filter(Spectrum.id == spec_id).first()
        if not r:
            return {'error': 'Not found'}, 404
        path = os.path.normpath(os.path.join(PROJECT_ROOT, r.file_path))
        if not path.startswith(SPECTRA_DIR_PREFIX):
            return {'error': 'invalid path'}, 400
        if not os.path.exists(path):
            return {'error': 'Spectrum file missing.', 'file_path': r.file_path}, 404
        with open(path) as f:
            data = json.load(f)
        _coerce_spec_data(data)
        obj_name, obj = next(iter(data.items()))
        sp = obj.get('spectra', obj) if isinstance(obj, dict) else {}

        meta = [
            ('source', 'AJST Transient Catalog'),
            ('transient', r.transient_id),
            ('filename', r.filename),
            ('instrument', sp.get('instrument') or r.instrument),
            ('MJD', sp.get('time')),
            ('observer', sp.get('observer')),
            ('reducer', sp.get('reducer')),
            ('u_fluxes', sp.get('u_fluxes')),
            ('u_wavelengths', sp.get('u_wavelengths') or 'Angstrom'),
            ('spec_type', r.spec_type),
            # The download keeps the originally stored wavelengths, only annotating the wavelength type here for downstream judgment
            ('wavelength_type', r.wavelength_type or 'null (treated as air wavelengths)'),
        ]
        if sp.get('gext_corr'):
            meta.append(('gext_corr',
                         f"true (parent={sp.get('parent_filename')}, "
                         f"E(B-V)={sp.get('gext_ebv')}, Rv={sp.get('gext_rv', '3.1')}, "
                         f"CSFD dust map + Pei1992, at={sp.get('gext_at')})"))
        lines = [f'# {k}: {v}' for k, v in meta if v not in (None, '')]
        lines.append('# columns: wavelength(Angstrom) flux [flux_err]')
        for d in sp.get('data') or []:
            line = f'{d[0]:.6g} {d[1]:.8e}'
            if len(d) > 2:
                line += f' {d[2]:.8e}'
            lines.append(line)

        dl_name = r.filename + '.txt'
        resp = Response('\n'.join(lines) + '\n', mimetype='text/plain; charset=utf-8')
        resp.headers['Content-Disposition'] = (
            f"attachment; filename=\"{dl_name}\"; "
            f"filename*=UTF-8''{quote(dl_name)}")
        return resp
    finally:
        sess.close()


# Upload

class UploadError(ValueError):
    pass


def _sanitize_filename(fn):
    fn = os.path.basename(fn.strip())
    if not re.match(r'^[A-Za-z0-9._\-]+$', fn):
        raise UploadError('File names allow only letters, digits, dots, underscores, and hyphens')
    return fn


def _to_float(tok):
    try:
        v = float(tok)
        return v if v == v and abs(v) != float('inf') else None
    except (TypeError, ValueError):
        return None


def _mjd_to_dt(mjd):
    return MJD_EPOCH + timedelta(days=float(mjd))


def _parse_text_spectrum(content):
    'Parse two/three-column text + # header (key=value); with three columns the third is the flux error'
    meta, points = {}, []
    for raw in content.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith('#'):
            m = re.match(r'#+\s*([A-Za-z_ ]+)\s*[:=]\s*(.+)', line)
            if m:
                meta[m.group(1).strip().lower().replace(' ', '_')] = m.group(2).strip()
            continue
        toks = re.split(r'[,\s]+', line)
        if len(toks) < 2:
            raise UploadError(f"Unparseable line (two or three columns required): {line[:60]}")
        wl, fl = _to_float(toks[0]), _to_float(toks[1])
        if wl is None or fl is None:
            raise UploadError(f"Numbers cannot be parsed: {line[:60]}")
        err = _to_float(toks[2]) if len(toks) >= 3 else None
        points.append((wl, fl, err))
    return meta, points


def _validate_points(points):
    if len(points) < MIN_POINTS:
        raise UploadError(f"Too few data points ({len(points)} < {MIN_POINTS})")
    points = sorted(points)
    for p in points:
        if not (WL_MIN < p[0] < WL_MAX):
            raise UploadError(f"Wavelength {p[0]} Å is outside the reasonable range ({WL_MIN}-{WL_MAX} Å)")
    dedup = []
    for p in points:
        if dedup and p[0] == dedup[-1][0]:
            dedup[-1] = p
        else:
            dedup.append(p)
    # Unify to [wl, flux] or [wl, flux, err]
    return [[p[0], p[1]] + ([p[2]] if p[2] is not None else []) for p in dedup]


def _parse_upload(content):
    'Returns (sp_dict, obj_name); sp_dict is the normalized spectra structure'
    text = content.strip()
    if text.startswith('{'):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise UploadError(f"JSON parsing failed: {e}")
        if not isinstance(data, dict) or not data:
            raise UploadError('The JSON top level should be {"<name>": {"spectra": {...}}}')
        obj_name, obj = next(iter(data.items()))
        sp = obj.get('spectra') if isinstance(obj, dict) else None
        if not sp or 'data' not in sp:
            raise UploadError('The JSON is missing the <name>.spectra.data field')
        points = []
        for d in sp['data']:
            if not isinstance(d, (list, tuple)) or len(d) < 2:
                raise UploadError('each data element must be a [wavelength, flux] or [wavelength, flux, flux uncertainty] array')
            wl, fl = _to_float(d[0]), _to_float(d[1])
            if wl is None or fl is None:
                raise UploadError(f"data contains non-numeric elements: {d}")
            err = _to_float(d[2]) if len(d) >= 3 else None
            points.append((wl, fl, err))
        points = _validate_points(points)
        sp_out = dict(sp)
        sp_out['data'] = points
        return sp_out, obj_name
    else:
        meta, points = _parse_text_spectrum(text)
        points = _validate_points(points)
        sp = {
            'time': meta.get('mjd') or meta.get('time'),
            'instrument': meta.get('instrument'),
            'observer': meta.get('observer'),
            'reducer': meta.get('reducer'),
            'u_fluxes': meta.get('u_fluxes', 'erg/s/cm^2/Angstrom'),
            'u_wavelengths': meta.get('u_wavelengths', 'Angstrom'),
            'u_time': 'MJD',
            'data': points,
        }
        return sp, None


@spectra_bp.route('/upload', methods=['POST'])
@require_auth
def upload_spectrum():
    body = request.get_json(force=True)
    tid = (body.get('transient_id') or '').strip()
    content = body.get('content') or ''
    if not tid or not content.strip():
        return {'error': 'transient_id and content are required.'}, 400

    sess = get_session()
    try:
        t = sess.query(Transient).filter(Transient.id == tid).first()
        if not t:
            return {'error': f"Transient {tid} does not exist"}, 404
        try:
            filename = _sanitize_filename(body.get('filename') or 'upload.dat')
            sp, obj_name = _parse_upload(content)
        except UploadError as e:
            return {'error': str(e)}, 400

        if not filename.endswith('.dat') and not filename.endswith('.txt'):
            filename += '.dat'
        if sess.query(Spectrum).filter(
                Spectrum.transient_id == tid, Spectrum.filename == filename).first():
            return {'error': f"A spectrum named {filename} already exists under this source"}, 409

        # Form fields take priority over in-file metadata
        instrument = body.get('instrument') or sp.get('instrument')
        observer = body.get('observer') or sp.get('observer')
        reducer = body.get('reducer') or sp.get('reducer')
        mjd = body.get('mjd') or sp.get('time')
        # Flux type: absolute (absolute flux) / normalized (normalized flux)
        flux_type = body.get('flux_type') or 'absolute'
        if flux_type not in ('absolute', 'normalized'):
            return {'error': "flux_type can only be 'absolute' or 'normalized'"}, 400
        # Spectrum type: transient (transient) / host (host) / mix (mixed), must not be empty
        spec_type = (body.get('spec_type') or 'transient').strip().lower()
        if spec_type not in ('transient', 'host', 'mix'):
            return {'error': "spec_type can only be 'transient', 'host', or 'mix'"}, 400
        # Wavelength type: vacuum (vacuum) / air (air) / null (blank, downstream treats as air)
        wavelength_type = body.get('wavelength_type') or sp.get('wavelength_type')
        if wavelength_type is not None:
            wavelength_type = str(wavelength_type).strip().lower()
            if wavelength_type not in ('vacuum', 'air'):
                return {'error': "wavelength_type can only be 'vacuum', 'air', or null"}, 400
        u_fluxes = sp.get('u_fluxes') or (
            'erg/s/cm^2/Angstrom' if flux_type == 'absolute' else 'normalized')
        obs_date = None
        if mjd not in (None, ''):
            try:
                obs_date = _mjd_to_dt(float(mjd))
            except (TypeError, ValueError):
                return {'error': f"Cannot parse MJD: {mjd}"}, 400
        obj = obj_name or t.id
        wavs = [p[0] for p in sp['data']]
        has_err = any(len(p) > 2 for p in sp['data'])
        store_rel = f'catadata/spectra/{tid}/{filename}.json'
        store_abs = os.path.join(PROJECT_ROOT, store_rel)
        os.makedirs(os.path.dirname(store_abs), exist_ok=True)
        sp_out = {
            'time': str(mjd) if mjd not in (None, '') else None,
            'filename': filename,
            'instrument': instrument,
            'observer': observer,
            'reducer': reducer,
            'flux_type': flux_type,
            'spec_type': spec_type,
            'u_fluxes': u_fluxes,
            'u_wavelengths': sp.get('u_wavelengths') or 'Angstrom (observer frame)',
            'u_time': 'MJD',
            'data': sp['data'],
        }
        if wavelength_type is not None:
            sp_out['wavelength_type'] = wavelength_type   # The key is not written when null
        with open(store_abs, 'w') as f:
            json.dump({obj: {'spectra': sp_out}}, f)

        rec = Spectrum(
            transient_id=tid, filename=filename,
            wavelength_min=min(wavs), wavelength_max=max(wavs),
            instrument=instrument, observation_date=obs_date,
            file_path=store_rel, file_type='json', spec_type=spec_type,
            wavelength_type=wavelength_type,
            extra_data={'observer': observer, 'reducer': reducer,
                        'u_fluxes': sp_out['u_fluxes'], 'u_wavelengths': sp_out['u_wavelengths'],
                        'mjd': sp_out['time'], 'sn_name': obj, 'flux_type': flux_type,
                        'has_err': has_err,
                        'source': 'user_upload', 'n_points': len(sp['data'])},
        )
        sess.add(rec)
        try:
            sess.commit()
        except Exception:
            sess.rollback()
            # Not yet ingested into the DB; delete the already-written file to avoid leaving an orphan JSON
            if os.path.exists(store_abs):
                os.unlink(store_abs)
            raise
        return jsonify({'ok': True, 'id': rec.id, 'filename': filename,
                        'n_points': len(sp['data'])}), 201
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 500
    finally:
        sess.close()


@spectra_bp.route('/<int:spec_id>', methods=['PUT'])
@require_admin
def update_spectrum(spec_id):
    "Modify spectrum metadata (spec_type / wavelength_type, at least one given): the DB record and the stored file are written in sync; changes to an original spectrum propagate to all its corrected sub-spectra. Valid wavelength_type values are 'vacuum' / 'air' / null (explicit null or '' = clear, and the corresponding key is removed from the file's JSON too)"
    body = request.get_json(force=True) or {}
    if 'spec_type' not in body and 'wavelength_type' not in body:
        return {'error': 'Provide at least one of spec_type and wavelength_type'}, 400
    spec_type = None
    if 'spec_type' in body:
        spec_type = (body.get('spec_type') or '').strip().lower()
        if spec_type not in ('transient', 'host', 'mix'):
            return {'error': "spec_type can only be 'transient', 'host', or 'mix'"}, 400
    has_wtype = 'wavelength_type' in body
    wavelength_type = None
    if has_wtype:
        raw = body.get('wavelength_type')
        if raw not in (None, ''):
            wavelength_type = str(raw).strip().lower()
            if wavelength_type not in ('vacuum', 'air'):
                return {'error': "wavelength_type can only be 'vacuum', 'air', or null"}, 400
    sess = get_session()
    try:
        r = sess.query(Spectrum).filter(Spectrum.id == spec_id).first()
        if not r:
            return {'error': 'Not found'}, 404
        rows = [r]
        if r.parent_id is None:
            rows += sess.query(Spectrum).filter(Spectrum.parent_id == r.id).all()
        paths = []
        for row in rows:
            path = os.path.normpath(os.path.join(PROJECT_ROOT, row.file_path))
            if not path.startswith(SPECTRA_DIR_PREFIX):
                return {'error': 'invalid path'}, 400
            if spec_type is not None:
                row.spec_type = spec_type
            if has_wtype:
                row.wavelength_type = wavelength_type
            paths.append(path)
        sess.commit()
        # Write back the stored file's JSON so a full rebuild (import_spectra trusts the files) loses nothing
        for path in paths:
            if os.path.exists(path):
                with open(path) as f:
                    data = json.load(f)
                for obj in data.values():
                    sp = obj.get('spectra') if isinstance(obj, dict) else None
                    if sp is not None:
                        if spec_type is not None:
                            sp['spec_type'] = spec_type
                        if has_wtype:
                            if wavelength_type is not None:
                                sp['wavelength_type'] = wavelength_type
                            else:
                                sp.pop('wavelength_type', None)
                with open(path, 'w') as f:
                    json.dump(data, f)
        return jsonify(r.to_dict())
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 500
    finally:
        sess.close()


@spectra_bp.route('/<int:spec_id>/gext_correct', methods=['POST'])
@require_auth
def gext_correct_spectrum(spec_id):
    'Generate/regenerate (overwriting) the Galactic-extinction-corrected spectrum of this original spectrum (CSFD + P92 + Rv=3.1)'
    sess = get_session()
    try:
        r = sess.query(Spectrum).filter(Spectrum.id == spec_id).first()
        if not r:
            return {'error': 'Not found'}, 404
        result = extinction.correct_spectrum(sess, r)
        sess.commit()
        return jsonify({'spectrum': result['child_row'].to_dict(),
                        'ebv': result['ebv'], 'warnings': result['warnings']})
    except extinction.SpectrumGextError as e:
        sess.rollback()
        return {'error': str(e)}, 400
    except FileNotFoundError as e:
        sess.rollback()
        return {'error': str(e)}, 404
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 500
    finally:
        sess.close()


@spectra_bp.route('/<int:spec_id>', methods=['DELETE'])
@require_admin
def delete_spectrum(spec_id):
    'Delete a spectrum: DB record + file; deleting an original spectrum also deletes its corrected sub-spectra (DB rows via FK ON DELETE CASCADE, files deleted one by one)'
    sess = get_session()
    try:
        r = sess.query(Spectrum).filter(Spectrum.id == spec_id).first()
        if not r:
            return {'error': 'Not found'}, 404
        paths = [os.path.normpath(os.path.join(PROJECT_ROOT, r.file_path))]
        if r.parent_id is None:
            for c in sess.query(Spectrum).filter(Spectrum.parent_id == r.id).all():
                paths.append(os.path.normpath(os.path.join(PROJECT_ROOT, c.file_path)))
        sess.delete(r)
        sess.commit()
        for path in paths:
            if path.startswith(SPECTRA_DIR_PREFIX) and os.path.exists(path):
                os.remove(path)
        return {'status': 'deleted', 'id': spec_id,
                'deleted_children': len(paths) - 1}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 500
    finally:
        sess.close()

