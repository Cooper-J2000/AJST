'Template library × K-correction: the P0+P1+P2 endpoints (design doc 02 §5). GET /api/tmplib/config — API-1\'s engine self-check (public, always 200). GET /api/tmplib/guards — API-13\'s three-axis stale independent report (public, always 200). GET /api/tmplib/templates — API-2\'s template list + status (public; no rows_sha256/mu, IA-4). GET /api/tmplib/templates/<id> — API-3\'s manifest summary + full QC + the μ decomposition (public). POST /api/tmplib/predict — API-6\'s single-template-curve prediction (public, synchronous). GET /api/tmplib/preview?transient_id= — API-4\'s template-making preflight (login; the row ledger + band mapping + CA-12 + the in-domain estimate). POST /api/tmplib/templates — API-5\'s wizard surface build (login; writes tmplibrary/). POST /api/tmplib/templates/<id>/rebuild — API-7\'s surface rebuild + fingerprint recompute (login). PATCH /api/tmplib/templates/<id> — API-14\'s metadata editing (admins; whitelisted fields, validated then rewritten wholesale). DELETE /api/tmplib/templates/<id> — API-11\'s soft/hard delete (admins; hard delete needs a second password check). GET /api/tmplib/in_domain/<id> — API-12\'s cached in-domain answerable fraction (public, F-45). GET /api/tmplib/export.csv|.json — API-9\'s file form of API-8\'s parameters (public, F-56 computed once, rendered twice). POST /api/tmplib/budget — API-10\'s single-item error budget (public; Q-7\'s n_draws, default 32, see budget.py). Conventions (A-2/A-3/E-30/T-30/ST-10): - the host has no 501/504 handlers, so "temporarily unavailable" is always 200 + an explicit code (TL_ENGINE_UNAVAILABLE, E-21\'s 200 form at this endpoint); - errors are always jsonify\'d with a stable code, and the frontend branches only on code; - engine exceptions\' message/context uniformly pass through _scrub(), so responses never leak absolute paths; - unknown exceptions are repr-logged to the server log, never leaking a traceback. - ST-1: any DB read completes and closes its session before the engine is called; - A-3: only API-5/7/11/14 write to disk, and only into tmplibrary/; read paths never rebuild.'
import logging
import re
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, session

from app import get_session, require_auth, require_admin
from models import Transient, User
from tmplib import engine, extract, guard, indomain, mudelta, paths, \
    budget as tl_budget, compare as tl_compare, export as tl_export, \
    predict as tl_predict, surfaces
from tmplib import edit as tl_edit
from tmplib import manifest as tl_manifest

log = logging.getLogger(__name__)

tmplib_bp = Blueprint('tmplib', __name__)

# API-2's epoch_zero summary cache (review P3-4): key = (path, mtime_ns, size),
# naturally invalidated when the manifest is written (API-5/7/14 all change the mtime).
_EZ_CACHE: dict = {}

# P4's capability surface: comparison (P3) + export/budget (P4) fully on
_CAPABILITIES = {
    'endpoints': ['/api/tmplib/config', '/api/tmplib/guards',
                  '/api/tmplib/templates', '/api/tmplib/templates/<id>',
                  '/api/tmplib/predict', '/api/tmplib/preview',
                  '/api/tmplib/compare', '/api/tmplib/export.csv',
                  '/api/tmplib/export.json', '/api/tmplib/budget',
                  '/api/tmplib/templates/<id>/rebuild', '/api/tmplib/in_domain/<id>',
                  '/api/tmplib/templates/<id> [PATCH]'],
    'predict': True,
    'compare': True,
    'export': True,
    'budget': True,
    'build': True,
    'library_admin': True,
}

# ST-4: surface building and prediction share one non-blocking semaphore; 429 immediately when unavailable, no queueing.
# The name keeps _PREDICT_SEM (T-31 references it directly).
_PREDICT_SEM = surfaces.BUILD_SEM

# Engine error codes → (AJST code, HTTP) (E-16's mapping table; T-16/T-32: never borrowed from each other).
# Formally defined in tmplib.engine.ENGINE_CODE_MAP (shared by compare.run's partial-success protocol,
# fixed in review P1-1); the alias is kept here to preserve existing references.
_ENGINE_CODE_MAP = engine.ENGINE_CODE_MAP


def _scrub(text):
    'Strip absolute paths (T-30): known roots are replaced with placeholders, and a fallback regex eats residual /home/... shapes'
    if not text:
        return text
    out = str(text)
    for base, token in _scrub_bases():
        out = out.replace(str(base), token)
    return re.sub(r'/home/\S+', '<path>', out)


def _scrub_bases():
    bases = []
    try:
        bases.append((paths.library_root(), '<tmplib>'))
        bases.append((paths.default_root().parents[1], '<repo>'))
        cs = engine._import()
        if cs is not None:
            import pathlib
            bases.append((pathlib.Path(cs.__file__).resolve().parent, '<engine>'))
    except Exception:
        pass
    return bases


def _walk(obj):
    'Pass every string in the nested structure through _scrub (engine/QC text may contain absolute paths)'
    if isinstance(obj, str):
        return _scrub(obj)
    if isinstance(obj, dict):
        return {k: _walk(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_walk(v) for v in obj]
    return obj


def _err(code, message, http=400, **extra):
    body = {'error': _scrub(message), 'code': code}
    body.update(_walk(extra))
    return jsonify(body), http


def _tl_error(e: tl_predict.TLError):
    return _err(e.code, e.message, e.http, **e.context)


def _engine_error(e):
    'ChromaShiftError → stable-code response (E-30: the context key is passed through as-is)'
    ctx = dict(e.context or {})
    if e.code == 'E_DATA' and 'stale_reasons' in ctx:  # A stale surface is E-12, not E-16
        return _err('TL_STALE', e.message, 409,
                    stale_because={'engine_inputs': ctx.get('stale_reasons'),
                                   'catalog_rows': None, 'filter_vendor': None})
    code, http = _ENGINE_CODE_MAP.get(e.code, ('TL_INTERNAL', 500))
    if code == 'TL_INTERNAL':
        log.error('tmplib unmapped engine error: %r', e)  # ST-10: repr goes into logs, never leaked
        return _err(code, 'Internal engine error (logged)', 500)
    return _err(code, e.message, http, context=ctx)


def _library_entry(template_id, root=None):
    "The template's entry in library.json (unreadable index/no entry ⇒ {})."
    try:
        lib = paths.read_library(root) or {}
    except ValueError:
        return {}
    return (lib.get('templates') or {}).get(template_id) or {}


def _fetch_counterpart(template_id, entry=None):
    "The corresponding source row in the catalog (ST-1/A-8: short session, closed right after reading; no connection held during engine calls). Shipped templates look up COUNTERPARTS; for wizard templates (origin=catalog) the corresponding source is its own transient_id (F-19). Returns None = no counterpart configured; {'lookup_error': True} = the catalog is temporarily unreachable."
    cid = mudelta.counterpart_of(template_id, entry)
    if cid is None:
        return None
    try:
        sess = get_session()
        try:
            row = sess.get(Transient, cid)
        finally:
            sess.close()
    except Exception as e:
        log.warning('tmplib: query for corresponding source %s failed: %r', cid, e)
        return {'id': cid, 'lookup_error': True}
    if row is None:
        return {'id': cid, 'redshift': None, 'gext_distmod': None, 't0': None}
    return {'id': cid, 'redshift': row.redshift,
            'gext_distmod': row.gext_distmod, 't0': row.t0}


def _live_rows_hash(template_id, entry, root=None):
    'Live-database recompute of fingerprint item 7 (F-52; ST-1: carries its own short session, closed before returning). Re-runs the data-fetch pipeline on the live catalog using the extract recipe registered in the entry; returns sha256 or None (no catalog binding/catalog unreachable ⇒ the caller treats it as "unverified", not as "consistent").'
    recipe = entry.get('extract') or {}
    src = recipe.get('transient_id') or entry.get('transient_id')
    if not src:
        return None
    try:
        sess = get_session()
        try:
            rows = extract.fetch_rows(sess, src)
        finally:
            sess.close()
    except Exception as e:
        log.warning('tmplib: fetching for %s row-set recompute failed: %r', template_id, e)
        return None
    try:
        bank = engine.bank_cached(root or paths.library_root())
        decls = {d['band']: d['system']
                 for d in (recipe.get('declarations') or [])}
        csv_rows, _, _ = extract.build_rowset(
            rows, rowset=recipe.get('rowset', 'raw'),
            null_system_policy=recipe.get('null_system_policy', 'drop'),
            declarations=decls, bands=recipe.get('bands'),
            registry_ids=frozenset(bank.names()))
        return extract.rows_hash(csv_rows)
    except Exception as e:
        log.warning('tmplib: %s row-set recompute failed: %r', template_id, e)
        return None


# P0: self-check and guards

@tmplib_bp.route('/config', methods=['GET'])
def config():
    'API-1: engine self-check and capability declaration. Engine unavailable ⇒ 200 + TL_ENGINE_UNAVAILABLE'
    avail = engine.available()
    body = {
        'code': 'TL_OK' if avail['ok'] else 'TL_ENGINE_UNAVAILABLE',
        'available': avail['ok'],
        'unavailable_reasons': [
            {'code': r['code'], 'detail': _scrub(r['detail'])}
            for r in avail['reasons']],
        'backend': 'in-process',
        'engine': None,
        'deps': engine.deps(),
        'enums': engine.engine_enums(),
        'limits': engine.limits(),
        'vendor': guard.vendor_axis(),
        'library': None,
        'warm': engine.warm_status(),          # ST-6: warm failures surface here
        'quota': paths.quota_check(),          # ST-12: the catalog quota's current state
        'capabilities': dict(_CAPABILITIES),
    }
    if avail['ok']:
        body['engine'] = {
            'name': 'chromashift',
            'version': engine.version(),
            'code_sha256': engine.code_sha256(),  # C_ENGINE_PIN
            'cosmology': engine.cosmology(),
        }
        # The filter-library list: prediction is not limited to the template's measured node bands — any catalog band
        # whose static frequency falls within the surface coverage is computable; the frontend offers an "other bands" optgroup from this (with mode/trust/pivot).
        try:
            body['bank_bands'] = engine.bank_cached().summary()
        except Exception:
            body['bank_bands'] = None
    try:
        lib = paths.read_library()
        if lib is not None:
            body['library'] = {
                'schema': lib.get('schema'),
                'templates_registered': len(lib.get('templates') or {}),
            }
    except ValueError as e:
        body['library'] = {'error': _scrub(str(e))}
    return jsonify(body)


@tmplib_bp.route('/guards', methods=['GET'])
def guards():
    "API-13: three-axis stale reported independently (IA-13: a single axis's failure does not drag down the other two)"
    rep = guard.report()
    return jsonify({
        'code': 'TL_OK',
        'ok': rep['ok'],
        'axes': _walk(rep['axes']),
    })


# P1: the library list and details

@tmplib_bp.route('/templates', methods=['GET'])
def templates():
    "API-2: list + state + three-axis stale summary + bands/modes/t_valid/z/distance kind. No rows_sha256 on-the-fly computation, no mu (IA-4); the stale criteria come from the engine status()'s measured rows (R-11), and the catalog_rows/filter_vendor axes take the values registered in library.json."
    avail = engine.available()
    if not avail['ok']:
        return _err('TL_ENGINE_UNAVAILABLE',
                    'K 改正引擎当前不可用（' + '; '.join(
                        r['detail'] for r in avail['reasons']) + '）', 200,
                    available=False,
                    reasons=[r['code'] for r in avail['reasons']])
    cs = engine.require()
    root = paths.library_root()
    try:
        lib = paths.read_library() or {}
    except ValueError as e:
        return _err('TL_DATA', str(e), 500)
    entries = lib.get('templates') or {}
    try:
        rows = cs.status(root)
    except Exception as e:
        log.error('tmplib status() failed: %r', e)
        return _err('TL_INTERNAL', 'Failed to read the template library state (logged)', 500)
    out = []
    for row in rows:
        entry = entries.get(row['id'], {})
        sb = dict(entry.get('stale_because') or {})
        # Engine axes follow the measured values (status()'s stale_reasons); the other two axes take the registered values
        sb['engine_inputs'] = row.get('stale_because') or []
        sb.setdefault('catalog_rows', None)
        sb.setdefault('filter_vendor', None)
        if row.get('stale'):
            state = 'stale'
        elif not row.get('surface'):
            state = 'never-built'
        else:
            state = entry.get('state') or 'fresh'
        in_domain = entry.get('in_domain')
        out.append({
            'id': row['id'],
            'label': entry.get('label'),
            'origin': entry.get('origin', 'shipped'),
            'z': row.get('z'),
            'distance_kind': row.get('distance'),
            'bands': row.get('bands'),
            'modes': row.get('modes'),
            't_valid_days': row.get('t_valid_days'),
            'n_time_nodes': row.get('n_time_nodes'),
            'state': state,
            'stale_because': sb,
            'error': row.get('error'),
            'in_domain': ({'total': in_domain.get('total'),
                           'answered': in_domain.get('answered')}
                          if isinstance(in_domain, dict) else None),
        })

    # The T0 convention (U-11's list column): a summary of the manifest's epoch_zero declaration + the corresponding source's in-catalog
    # t0 (ST-1: a single short query, closed right after reading; when the catalog is temporarily unreachable ⇒ the column degrades to null without dragging down the list)
    # Review P3-4: the in-process cache keyed by mtime+size — status() already parsed the YAML once,
    # so the list path no longer safe_loads each template a second time (a pure stat read on cache hits).
    import yaml as _yaml
    ez_map = {}
    for row in out:
        ypath = paths.template_yaml(root, row['id'])
        try:
            st = ypath.stat()
            key = (str(ypath), st.st_mtime_ns, st.st_size)
            hit = _EZ_CACHE.get(ypath)
            if hit and hit[0] == key:
                ez_map[row['id']] = hit[1]
                continue
            man = _yaml.safe_load(ypath.read_text(encoding='utf-8')) or {}
            ez = (((man.get('photometry') or {}).get('time') or {})
                  .get('epoch_zero') or {})
            summary = {'kind': ez.get('kind'), 'unit': ez.get('unit'),
                       'value': ez.get('value'),
                       'source': str(ez.get('source') or '')[:200]}
            _EZ_CACHE[ypath] = (key, summary)
            ez_map[row['id']] = summary
        except Exception:
            ez_map[row['id']] = None
    cids = {mudelta.counterpart_of(t['id'], entries.get(t['id']) or {})
            for t in out}
    cids.discard(None)
    t0_map = {}
    if cids:
        try:
            sess = get_session()
            try:
                for r in sess.query(Transient.id, Transient.t0) \
                        .filter(Transient.id.in_(sorted(cids))):
                    t0_map[r.id] = r.t0.isoformat() if r.t0 else None
            finally:
                sess.close()
        except Exception as e:
            log.warning('tmplib list t0 query failed: %r', e)
    for row in out:
        cid = mudelta.counterpart_of(row['id'], entries.get(row['id']) or {})
        row['epoch_zero'] = ez_map.get(row['id'])
        row['counterpart'] = cid
        row['catalog_t0'] = t0_map.get(cid)
    return jsonify({'code': 'TL_OK', 'templates': _walk(out)})


@tmplib_bp.route('/templates/<template_id>', methods=['GET'])
def template_detail(template_id):
    'API-3: manifest summary + full QC + μ decomposition + per-band details + in_domain. IA-1: stale templates can still be inspected for QC — this endpoint does not refuse because of staleness, only reports the state faithfully.'
    if not paths.valid_id(template_id):
        return _err('TL_TEMPLATE_UNKNOWN', f"Invalid template id: {template_id!r}", 404)
    avail = engine.available()
    if not avail['ok']:
        return _err('TL_ENGINE_UNAVAILABLE', 'The K-correction engine is currently unavailable', 200,
                    available=False)
    cs = engine.require()
    root = paths.library_root()
    known = cs.manifests(root)
    if template_id not in known:
        return _err('TL_TEMPLATE_UNKNOWN',
                    f"Template {template_id!r} does not exist (available: {', '.join(sorted(known))})",
                    404, available=sorted(known))
    try:
        spec = cs.TemplateSpec.from_yaml(known[template_id])  # ST-7
    except Exception as e:
        return _err('TL_DATA', f"manifest is unreadable: {e}", 422)

    # The full QC text (the sidecar's original; viewable even when stale, IA-1)
    import json as _json
    qc_path = root / 'data' / 'surfaces' / f'{template_id}.qc.json'
    qc = None
    if qc_path.is_file():
        try:
            qc = _json.loads(qc_path.read_text(encoding='utf-8'))
        except ValueError:
            qc = {'error': 'qc sidecar cannot be parsed'}

    # The status (measured on the engine axis; degraded to sidecar info when the surface is unreadable)
    from chromashift import registry
    npz = root / 'data' / 'surfaces' / f'{template_id}.npz'
    stale = registry.stale_reasons(npz, spec, root)
    surf = None
    if not stale and npz.is_file():
        try:
            surf = engine.load_surface_cached(template_id, root)
        except Exception as e:
            log.warning('tmplib: readability check for footprint %s failed: %r', template_id, e)

    per_band = None
    if surf is not None:
        try:
            bank = engine.bank_cached(root)
            per_band = {}
            modes = dict(surf.mode_by_band)
            for b in surf.bands:
                try:
                    trust = bank.get(b).trust
                except Exception:
                    trust = None
                per_band[b] = {'mode': modes.get(b), 'trust': trust}
        except Exception as e:
            log.warning('tmplib: per-band details failed %s: %r', template_id, e)

    ez = (spec.photometry.get('time') or {}).get('epoch_zero') or {}
    from chromashift.template import SCHEMA as MANIFEST_SCHEMA
    entry = _library_entry(template_id, root)
    catalog = _fetch_counterpart(template_id, entry)  # A short session, read then closed (ST-1)
    mu = mudelta.compute_mu(spec, catalog, entry)

    # The item-7 fingerprint's live-catalog comparison (F-52: recomputed before API-3; IA-1 only reports, never refuses)
    rows_live = None
    catalog_rows_state = None
    if entry.get('rows_sha256') and entry.get('extract'):
        rows_live = _live_rows_hash(template_id, entry, root)
        if rows_live is not None:
            if rows_live == entry['rows_sha256']:
                catalog_rows_state = []      # Consistent; probe entries additionally note F-19's convention
            else:
                catalog_rows_state = ['rows-drifted']   # CA-11
                stale = list(stale)  # stale only on the engine axis; status synthesis below

    body = {
        'code': 'TL_OK',
        'id': template_id,
        'label': spec.label,
        'origin': entry.get('origin', 'shipped'),
        'manifest': {
            'object_class': spec.object_class,
            'schema': MANIFEST_SCHEMA,
            'z': spec.z,
            'redshift': spec.redshift,
            'distance': spec.distance,
            'time': {
                'column': (spec.photometry.get('time') or {}).get('column'),
                'unit': (spec.photometry.get('time') or {}).get('unit'),
                'frame': (spec.photometry.get('time') or {}).get('frame'),
                'epoch_zero': dict(ez),
            },
            'validity': spec.validity,
            'reddening': spec.reddening,
            'stretch': spec.stretch,
        },
        'state': ('stale' if (stale or catalog_rows_state) else
                  (entry.get('state') or 'fresh')),
        'stale_because': {'engine_inputs': stale,
                          'catalog_rows': catalog_rows_state
                          if catalog_rows_state is not None else
                          (entry.get('stale_because') or {}).get('catalog_rows'),
                          'filter_vendor': (entry.get('stale_because') or {})
                          .get('filter_vendor')},
        'rows_sha256': entry.get('rows_sha256'),  # The registered value (the fingerprint of the row set frozen at surface build)
        'rows_sha256_live': rows_live,            # Recomputed against the live catalog; None = unverified
        'rows_note': ('Same origin as this library, differences to be verified (a drift probe, not proof of consistency)'
                      if entry.get('origin') == 'catalog-derived'
                      and catalog_rows_state == [] else None),
        'in_domain': entry.get('in_domain'),      # Computed at surface build (F-45); null when absent
        'mu': mu,
        'time_origin_defaults': tl_predict.resolve_time_origin(spec, None, catalog, root),
        'surface': None,
        'per_band': per_band,
        'qc': qc,
    }
    if surf is not None:
        body['surface'] = {
            'bands': list(surf.bands),
            'mode_by_band': dict(surf.mode_by_band),
            't_valid_days': [float(v) for v in surf.t_valid],
            'n_time_nodes': int(surf.time_rest.size),
            'nu_valid_Hz': [float(v) for v in surf.nu_valid],
        }
    return jsonify(_walk(tl_predict._sanitize(body)))


# P1: prediction

@tmplib_bp.route('/predict', methods=['POST'])
def predict():
    'API-6: a single template curve. ST-4: if the semaphore cannot be acquired, return 429 immediately instead of queueing'
    if not _PREDICT_SEM.acquire(blocking=False):
        return _err('TL_BUSY', 'The engine is busy with another prediction/surface build; please try again later (no automatic retry)', 429)
    try:
        payload = request.get_json(force=True, silent=True)
        if not isinstance(payload, dict):
            return _err('TL_INCONSISTENT_ARGS', 'The request body must be a JSON object', 400)
        # ST-1: take the in-catalog counterpart first (short session, closed right after reading), then enter the engine
        catalog = None
        rows_live = None
        tid = payload.get('template_id')
        if isinstance(tid, str) and paths.valid_id(tid):
            entry = _library_entry(tid)
            catalog = _fetch_counterpart(tid, entry)
            # F-52: templates with a registered fingerprint + extract recipe get a pre-prediction live-catalog comparison (the same gate as E-12)
            if entry.get('rows_sha256') and entry.get('extract'):
                rows_live = _live_rows_hash(tid, entry)
        result = tl_predict.predict_curve(payload, catalog=catalog,
                                          rows_live_hash=rows_live)
        return jsonify(_walk(result))
    except tl_predict.TLError as e:
        return _tl_error(e)
    except Exception as e:
        import chromashift
        if isinstance(e, chromashift.ChromaShiftError):
            return _engine_error(e)
        log.error('tmplib predict unknown exception: %r', e)  # ST-10
        return _err('TL_INTERNAL', 'Internal error in prediction (logged)', 500)
    finally:
        _PREDICT_SEM.release()


# P3: comparison (template curves + K-corrected measured points + measured points; the partial-success protocol)

def _fetch_compare_inputs(req):
    'The data-fetch segment shared by compare/export (ST-1/A-8: all DB reads happen inside a short session and are closed; no connection is held after returning; engine orchestration happens afterwards in the caller). Returns (source_data, catalogs, rows_hashes); raises TLError(TL_DATA) when the catalog is unreachable.'
    source_data = {}
    try:
        sess = get_session()
        try:
            for item in req['sources']:
                sid = item['transient_id']
                if sid in source_data:
                    continue
                tr = extract.fetch_transient(sess, sid)
                rows = extract.fetch_rows(sess, sid) if tr else []
                source_data[sid] = (tr, rows)
        finally:
            sess.close()
    except Exception as e:
        log.warning('tmplib compare/export fetch failed: %r', e)
        raise tl_predict.TLError('TL_DATA', 500, 'Database query failed (logged)')

    # The template curves' μ reference and the item-7 fingerprint (each its own short session, likewise taken then closed)
    catalogs, rows_hashes = {}, {}
    for item in req['curves']:
        tid = item.get('template_id')
        if not isinstance(tid, str) or not paths.valid_id(tid) or tid in catalogs:
            continue
        entry = _library_entry(tid)
        catalogs[tid] = _fetch_counterpart(tid, entry)
        if entry.get('rows_sha256') and entry.get('extract'):
            rows_hashes[tid] = _live_rows_hash(tid, entry)
    return source_data, catalogs, rows_hashes


@tmplib_bp.route('/compare', methods=['POST'])
def compare():
    'API-8: ≤8 template curves + ≤8 sources (beyond Q-8 the whole request is 400); A-6 always 200 partial success — a single failure only marks that entry state=error. ST-1: all catalog reads complete before the engine call.'
    payload = request.get_json(force=True, silent=True)
    try:
        req = tl_compare.validate_request(payload)
    except tl_predict.TLError as e:
        return _tl_error(e)
    avail = engine.available()
    if not avail['ok']:
        return _engine_unavailable_response(avail, http=200)

    try:
        source_data, catalogs, rows_hashes = _fetch_compare_inputs(req)
    except tl_predict.TLError as e:
        return _tl_error(e)

    try:
        result = tl_compare.run(req, source_data=source_data,
                                catalogs=catalogs, rows_hashes=rows_hashes)
        return jsonify(_walk(result))
    except Exception as e:
        log.error('tmplib compare unknown exception: %r', e)   # ST-10
        return _err('TL_INTERNAL', 'Internal error in comparison (logged)', 500)


# P4: export (API-9) and the error budget (API-10)

@tmplib_bp.route('/export.csv', methods=['GET'])
@tmplib_bp.route('/export.json', methods=['GET'])
def export_file():
    'API-9: the file form of API-8 (same parameters, GET query encoding per tl_export.parse_query / docs/TECHNICAL.md). F-56: compare.run is called only once, and the two paths only serialize; A-3 zero disk writes (rendered in memory). Only quota/structure errors give 4xx; curve-level failures go into the comment header per A-6 (state=error rows), same protocol as API-8.'
    fmt = 'csv' if request.path.endswith('.csv') else 'json'
    try:
        req = tl_export.parse_query(request.args)
    except tl_predict.TLError as e:
        return _tl_error(e)
    avail = engine.available()
    if not avail['ok']:
        return _engine_unavailable_response(avail, http=200)
    try:
        source_data, catalogs, rows_hashes = _fetch_compare_inputs(req)
    except tl_predict.TLError as e:
        return _tl_error(e)

    # F-57': a source curve's time origin = that source directory's t0 (independent per source; data from the already-closed session)
    source_origins = {}
    for sid, (tr, _rows) in source_data.items():
        if tr is None:
            continue
        t0_mjd = tl_predict.catalog_t0_mjd(tr)
        source_origins[sid] = {'value_mjd': t0_mjd,
                               'kind': 'event-t0' if t0_mjd is not None else None}

    try:
        table = tl_export.run_export(req, source_data=source_data,
                                     catalogs=catalogs, rows_hashes=rows_hashes,
                                     source_origins=source_origins)
    except Exception as e:
        log.error('tmplib export unknown exception: %r', e)   # ST-10
        return _err('TL_INTERNAL', 'Internal error in export (logged)', 500)
    if fmt == 'json':
        return jsonify(_walk(tl_export.render_json(table)))
    from flask import Response
    return Response(tl_export.render_csv(table), mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition':
                             'attachment; filename="tmplib_export.csv"'})


@tmplib_bp.route('/budget', methods=['POST'])
def budget():
    'API-10: single-item error budget (public, synchronous). ST-4: the same non-blocking semaphore as prediction/surface building; if it cannot be acquired, return 429 immediately without queueing.'
    if not _PREDICT_SEM.acquire(blocking=False):
        return _err('TL_BUSY', 'The engine is busy with another prediction/surface build/budget; please try again later (no automatic retry)', 429)
    try:
        payload = request.get_json(force=True, silent=True)
        try:
            req = tl_budget.validate_request(payload)
        except tl_predict.TLError as e:
            return _tl_error(e)
        try:
            result = tl_budget.run(req)
            return jsonify(_walk(tl_predict._sanitize(result)))
        except tl_predict.TLError as e:
            return _tl_error(e)
        except Exception as e:
            import chromashift
            if isinstance(e, chromashift.ChromaShiftError):
                return _engine_error(e)
            log.error('tmplib budget unknown exception: %r', e)  # ST-10
            return _err('TL_INTERNAL', 'Internal error in budget (logged)', 500)
    finally:
        _PREDICT_SEM.release()


# P2: the template-making wizard (S2)

def _now_utc():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _fresh_library(root):
    'Skeleton when library.json does not exist (schema keys isomorphic to the shipped index).'
    vendor = {}
    try:
        vendor = guard.vendor_axis(root)
    except Exception:
        pass
    return {
        'schema': paths.SCHEMA_LIB,
        'engine': {'version': engine.version(),
                   'code_sha256': engine.code_sha256(),
                   'cosmology': engine.cosmology()},
        'filters': {'source_sha256': vendor.get('recorded_source_sha256'),
                    'checked_utc': _now_utc()},
        'templates': {}}


def _engine_unavailable_response(avail, http=200):
    return _err('TL_ENGINE_UNAVAILABLE',
                'K 改正引擎当前不可用（' + '; '.join(
                    r['detail'] for r in avail['reasons']) + '）', http,
                available=False,
                reasons=[r['code'] for r in avail['reasons']])


def startup_warm():
    'ST-6: one-shot warm-up (FilterBank + all shipped surfaces), pure disk reads, zero write side effects. Called by app.create_app in a background thread (the thread is not placed in this file / the tmplib package, which is within the guard scope of the T-43 ③ "no background surface building" static assertion — warm only reads and never builds, but the assertion scans the source for the word "thread"). Failures are recorded in engine.warm_status() and surfaced by API-1.'
    try:
        st = engine.warm()
        (log.info if st.get('ok') else log.warning)('tmplib warm: %s', st)
    except Exception as e:                                  # noqa: BLE001
        log.warning('tmplib warm exception: %r', e)


@tmplib_bp.route('/preview', methods=['GET'])
@require_auth
def preview():
    'API-4: template-making preflight (read-only, A-3). Row ledger + strict same-name band mapping (F-08) + system/gext coverage + z conflict hints (D-6) + CA-12 same-event multiple records + U-19 in-domain estimate.'
    src = request.args.get('transient_id', '')
    if not src:
        return _err('TL_INCONSISTENT_ARGS', 'transient_id is required', 400)
    # U-13: re-ticking/re-tiering must recompute the ledger — the sole authority on the convention is the server, and preview recomputes with parameters
    # (still read-only, A-3). bands is comma-separated; declare looks like "B:ab,R:vega".
    rowset = request.args.get('rowset', 'raw')
    policy = request.args.get('null_system_policy', 'drop')
    if rowset not in extract.ROWSETS:
        return _err('TL_INCONSISTENT_ARGS', 'rowset must be one of raw|gext (F-11)', 400)
    if policy not in extract.NULL_POLICIES:
        return _err('TL_INCONSISTENT_ARGS',
                    f"null_system_policy must be one of the four options {extract.NULL_POLICIES} (F-10)", 400)
    bands_arg = request.args.get('bands')
    bands = [b for b in bands_arg.split(',') if b] if bands_arg else None
    declarations = {}
    for tok in (request.args.get('declare') or '').split(','):
        if not tok:
            continue
        band, _, sysname = tok.partition(':')
        if sysname in ('ab', 'vega'):
            declarations[band] = sysname
    if policy == 'declare' and not declarations:
        return _err('TL_DECLARE_MISSING',
                    'policy=declare requires the declare=band:system parameter (Q-2/E-02)',
                    400, missing=['declare'])
    avail = engine.available()
    if not avail['ok']:
        return _engine_unavailable_response(avail)
    root = paths.library_root()
    # ST-1/A-8: all catalog reads complete and close within one short session; no connection held afterwards
    try:
        sess = get_session()
        try:
            tr = extract.fetch_transient(sess, src)
            rows = extract.fetch_rows(sess, src) if tr else []
            records = extract.fetch_transient_summaries(sess) if tr else []
        finally:
            sess.close()
    except Exception as e:
        log.warning('tmplib preview fetch failed: %r', e)
        return _err('TL_DATA', 'Database query failed (logged)', 500)
    if tr is None:
        return _err('TL_TRANSIENT_UNKNOWN', f"Source {src!r} does not exist", 404)

    cs = engine.require()
    bank = engine.bank_cached(root)
    registry_ids = frozenset(bank.names())
    # The main ledger per the request's convention; the gext tier's counts are given alongside (U-16)
    try:
        _, ledger, band_table = extract.build_rowset(
            rows, rowset=rowset, null_system_policy=policy,
            declarations=declarations, bands=bands, registry_ids=registry_ids)
    except extract.SourceRejected as e:
        # drop-source with NULL rows ⇒ the whole source is void (F-10); the pre-check reports faithfully without blocking reads
        _, ledger, band_table = extract.build_rowset(
            rows, rowset=rowset, null_system_policy='drop',
            bands=bands, registry_ids=registry_ids)
        ledger = dict(ledger, kept=0, csv_rows=0, source_rejected=True,
                      null_system_rows=e.n_missing)
    _, ledger_gext, _ = extract.build_rowset(
        rows, rowset='gext', null_system_policy='drop', registry_ids=registry_ids)

    bands_out = []
    for band in sorted(band_table):
        b = band_table[band]
        trust = None
        if b['in_registry']:
            try:
                trust = bank.get(band).trust
            except Exception:
                pass
        bands_out.append({'band': band, 'trust': trust, **b})

    # D-6: the source already has a shipped/wizard template of the same event with a different z ⇒ report the difference (without blocking)
    z_conflicts = []
    try:
        known = cs.manifests(root)
        for tid_, cid in mudelta.COUNTERPARTS.items():
            if cid != tr['id'] or tid_ not in known or tr['redshift'] is None:
                continue
            spec = cs.TemplateSpec.from_yaml(known[tid_])   # ST-7
            if abs(float(spec.z) - tr['redshift']) > 1e-6:  # C_SAME_Z_TOL
                d1 = mudelta._planck18_distmod(float(spec.z))
                d2 = mudelta._planck18_distmod(tr['redshift'])
                z_conflicts.append({
                    'template_id': tid_, 'template_z': float(spec.z),
                    'catalog_z': tr['redshift'],
                    'delta_mu': (None if d1 is None or d2 is None
                                 else round(d2 - d1, 4)),
                    'note': 'The library z differs from the existing template z (CA-10 family); verify which one to use before creating a new template'})
    except Exception as e:
        log.warning('tmplib preview z conflict check failed: %r', e)

    candidates = extract.same_event_candidates(tr, records)
    ca12 = extract.ca12_alert(tr, candidates)

    suggested = re.sub(r'[^a-z0-9._-]', '', tr['id'].lower())[:48] or 'template'
    if suggested in (cs.manifests(root) or {}):
        suggested = (suggested + '-ajst')[:48]

    tr_out = dict(tr)
    tr_out['t0'] = tr['t0'].isoformat() if tr.get('t0') else None
    return jsonify(_walk({
        'code': 'TL_OK',
        'transient': tr_out,
        'suggested_id': suggested,                       # M_ID's default
        'query': {'rowset': rowset, 'null_system_policy': policy,
                  'bands': bands, 'declare': declarations},   # The convention echo (U-13)
        'ledger': ledger,                                # The ledger per the request's convention
        'rowsets': {
            'raw': {'kept': ledger['kept'],
                    'rejected': ledger['rejected']},
            'gext': {'kept': ledger_gext['kept'],
                     'rejected': ledger_gext['rejected'],
                     'rows_with_gextcor': sum(b['gext_with_value']
                                              for b in band_table.values()),
                     'gext_missing': sum(b['gext_missing']
                                         for b in band_table.values()),
                     # TXT-12's third paragraph: entered the surface but has no error column (excluded from the error budget's photometric item)
                     'kept_missing_err': ledger_gext.get('kept_missing_err'),
                     # Review P3-9: the count of gext rows booked as AB while the original rows claim Vega (booked only, values unchanged)
                     'gext_system_overrides': ledger_gext.get('gext_system_overrides')},
        },
        'bands': bands_out,                              # Both cases exist side by side (F-08)
        'same_event': ca12,                              # CA-12 or null
        'z_conflicts': z_conflicts,
        'indomain_estimate': extract.estimate_indomain(ledger, band_table, bank),
    }))


def _recorded_declarations(decl, rows):
    'The persisted form of declarations (§4.1): each entry with affected row count, operator, and time.'
    out = []
    if decl['null_system_policy'] == 'declare':
        for d in decl['declarations']:
            n = sum(1 for r in rows
                    if r['flux_density_unit'] == extract.MAG_UNIT
                    and r['mag_system'] is None and r['band'] == d['band'])
            out.append({'field': 'mag_system', 'band': d['band'], 'rows': n,
                        'declared': d['system'],
                        'by': session.get('username'), 'at': _now_utc()})
    return out


def _new_entry(decl, tr, *, ledger, csv_sha, rows_sha, inputs_sha, in_domain,
               mu, state, extra_rejected=None):
    return {
        'origin': 'catalog',
        'transient_id': decl['transient_id'],
        'label': decl.get('label') or f"{decl['transient_id']} (template built from rows in the AJST library)",
        'created_at': _now_utc(), 'created_by': session.get('username'),
        'rowset': decl['rowset'],
        'declarations': _recorded_declarations(decl, extra_rejected or []),
        'csv_sha256': csv_sha, 'inputs_sha256': inputs_sha,
        'rows_sha256': rows_sha,
        'row_ledger': ledger,
        'in_domain': in_domain,
        'mu': mu,
        'state': state,
        'stale_because': {'engine_inputs': [], 'catalog_rows': None,
                          'filter_vendor': None},
        'deleted': None,
        'extract': {                       # The live-catalog recompute recipe (F-52; the row ledger is reproducible)
            'transient_id': decl['transient_id'],
            'rowset': decl['rowset'],
            'null_system_policy': decl['null_system_policy'],
            'declarations': decl['declarations'],
            'bands': decl['bands'],
        },
    }


@tmplib_bp.route('/templates', methods=['POST'])
@require_auth
def create_template():
    'API-5: mandatory declaration validation (Q-2/Q-10/Q-12, zero engine calls) → data fetch → CSV+manifest → surface building (ST-4/ST-5) → measured in_domain (F-45) → write library.json.'
    payload = request.get_json(force=True, silent=True)
    try:
        decl = tl_manifest.validate_build_request(payload or {})
    except tl_manifest.DeclError as e:
        return _err('TL_DECLARE_MISSING', str(e), 400,
                    missing=e.missing, **e.context)
    avail = engine.available()
    if not avail['ok']:
        return _engine_unavailable_response(avail, http=409)
    cs = engine.require()
    root = paths.library_root()
    tid = decl['id']
    if tid in cs.manifests(root):
        return _err('TL_TEMPLATE_CONFLICT',
                    f"Template id {tid!r} already exists (a duplicate id is an error, not an overwrite, F-01)", 409)
    try:
        lib = paths.read_library(root) or _fresh_library(root)
    except ValueError as e:
        return _err('TL_DATA', str(e), 500)
    existing = (lib.get('templates') or {}).get(tid)
    if existing and not existing.get('deleted'):
        return _err('TL_TEMPLATE_CONFLICT', f"Template id {tid!r} is already in the index", 409)

    # ST-12: the catalog quota (C_LIB_QUOTA) — derived data over the limit refuses new builds, never silently allowed
    quota = paths.quota_check(root)
    if not quota.get('ok', True):
        return _err('TL_QUOTA',
                    f"The template library has reached its quota limit (now {quota['usage_bytes'] / 1048576:.1f} MB / {quota['limit_bytes'] / 1048576:.0f} MB, ST-12); clean up or raise {paths.QUOTA_ENV} and retry", 400,
                    **{k: v for k, v in quota.items()})

    # ST-1: the data fetch completes and closes within a short session
    try:
        sess = get_session()
        try:
            tr = extract.fetch_transient(sess, decl['transient_id'])
            rows = extract.fetch_rows(sess, decl['transient_id']) if tr else []
        finally:
            sess.close()
    except Exception as e:
        log.warning('tmplib build fetch failed: %r', e)
        return _err('TL_DATA', 'Database query failed (logged)', 500)
    if tr is None:
        return _err('TL_TRANSIENT_UNKNOWN',
                    f"Source {decl['transient_id']!r} does not exist", 404)

    bank = engine.bank_cached(root)
    decls = {d['band']: d['system'] for d in decl['declarations']}
    try:
        csv_rows, ledger, _ = extract.build_rowset(
            rows, rowset=decl['rowset'],
            null_system_policy=decl['null_system_policy'],
            declarations=decls, bands=decl['bands'],
            registry_ids=frozenset(bank.names()))
    except extract.SourceRejected as e:
        return _err('TL_DATA',
                    f"null_system_policy=drop-source: {e} ⇒ the whole source is discarded (F-10)",
                    422, null_system_rows=e.n_missing)
    if not csv_rows:
        return _err('TL_DATA', 'No rows qualify for surface inclusion under the current declaration (see the preview for the row ledger)', 422)

    band_map = {b: b for b in sorted({r[0] for r in csv_rows})}   # F-08's strict same-name rule
    manifest_dict = tl_manifest.build_manifest(decl, transient=tr,
                                               band_map=band_map)

    # ST-4: 429 immediately when the semaphore is unavailable — at this moment nothing is written to disk yet (T-31: 429 has no half-way side effects)
    if not surfaces.BUILD_SEM.acquire(blocking=False):
        return _err('TL_BUSY', 'The engine is busy with another prediction/surface build; please try again later (no automatic retry)', 429)
    csv_path = root / 'data' / 'raw' / f'{tid}.csv'
    try:
        extract.write_csv(csv_rows, csv_path)
        try:
            tl_manifest.write_manifest(manifest_dict, root)  # Post-write engine self-validation
        except Exception as e:
            # Self-validation failure = our manifest generation has a bug; clear the half-finished product so the id can be retried
            csv_path.unlink(missing_ok=True)
            paths.template_yaml(root, tid).unlink(missing_ok=True)
            import chromashift
            if isinstance(e, chromashift.ChromaShiftError):
                return _engine_error(e)
            raise
        rows_sha = extract.rows_hash(csv_rows)
        try:
            surf, qc, _ = surfaces.build_surface(tid, root)
        except surfaces.SingleFlight as e:
            return _err('TL_BUILD_IN_PROGRESS', str(e), 409)
        except Exception as e:
            import chromashift
            if isinstance(e, chromashift.ChromaShiftError):
                # Surface build refused: the manifest+CSV and the refused entry are kept (retryable via API-7)
                entry = _new_entry(decl, tr, ledger=ledger,
                                   csv_sha=extract.csv_sha256(csv_path),
                                   rows_sha=rows_sha, inputs_sha=None,
                                   in_domain=None, mu=None, state='refused',
                                   extra_rejected=rows)
                lib['templates'][tid] = entry
                paths.write_library(lib, root)
                return _engine_error(e)
            raise

        in_domain = None
        mu = None
        try:
            in_domain = indomain.compute(tid, root)              # F-45's measured value
            spec = cs.TemplateSpec.from_yaml(paths.template_yaml(root, tid))
            mu = mudelta.compute_mu(spec, tr, {'transient_id': decl['transient_id']})
            entry = _new_entry(decl, tr, ledger=ledger,
                               csv_sha=extract.csv_sha256(csv_path),
                               rows_sha=rows_sha,
                               inputs_sha=qc.get('inputs_sha256'),
                               in_domain=in_domain, mu=mu, state='fresh',
                               extra_rejected=rows)
            lib['templates'][tid] = entry
            paths.write_library(lib, root)
        except Exception as e:
            # Review P2-1: any failure before index registration clears all half-finished products (CSV/manifest/
            # surface/QC); otherwise a retried build 409s and rebuild/DELETE 404 — the id deadlock would only be hand-resolvable.
            # engine.reset_caches() also evicts half-finished surfaces from the caches.
            for f in (csv_path, paths.template_yaml(root, tid),
                      paths.surface_npz(root, tid),
                      root / 'data' / 'surfaces' / f'{tid}.qc.json'):
                f.unlink(missing_ok=True)
            engine.reset_caches()
            import chromashift
            if isinstance(e, chromashift.ChromaShiftError):
                return _engine_error(e)
            raise
        return jsonify(_walk(tl_predict._sanitize({
            'code': 'TL_OK', 'id': tid, 'state': 'fresh',
            'row_ledger': ledger,
            'in_domain': in_domain,
            'mu': mu,
            'qc': qc,          # U-18: the full QC text (including the whole band_admission block)
            'surface': {'bands': list(surf.bands),
                        't_valid_days': [float(v) for v in surf.t_valid],
                        'n_time_nodes': int(surf.time_rest.size)},
        })))
    finally:
        surfaces.BUILD_SEM.release()


def _post_build_entry(lib, entry, template_id, root, cs, qc):
    'Entry refresh after a successful surface build/rebuild (shared by API-5/7/14): measured in_domain, μ recompute, three-axis stale synthesis. Returns (in_domain, mu).'
    in_domain = indomain.compute(template_id, root)
    spec = cs.TemplateSpec.from_yaml(paths.template_yaml(root, template_id))
    catalog = _fetch_counterpart(template_id, entry)
    mu = mudelta.compute_mu(spec, catalog, entry)

    catalog_rows = None
    if entry.get('rows_sha256') and entry.get('extract'):
        live = _live_rows_hash(template_id, entry, root)
        if live is not None and live != entry['rows_sha256']:
            if entry.get('origin') == 'catalog-derived':
                entry['rows_sha256'] = live
            else:
                catalog_rows = ['rows-drifted']   # CA-11: only drift is registered; consistency stays None
            # Catalog-derived shadow templates cannot be deleted and rebuilt through the wizard.
            # An explicit API-7 rebuild therefore re-baselines their live-catalog drift probe.
            # ([] is a runtime probe annotation (F-19's convention); the persistence contract matches the build path: consistent = None)
    from chromashift import registry
    npz = root / 'data' / 'surfaces' / f'{template_id}.npz'
    eng_stale = registry.stale_reasons(npz, spec, root)
    entry['inputs_sha256'] = qc.get('inputs_sha256')
    entry['in_domain'] = in_domain
    entry['mu'] = mu
    entry['stale_because'] = {'engine_inputs': eng_stale,
                              'catalog_rows': catalog_rows,
                              'filter_vendor': None}
    entry['state'] = 'stale' if (eng_stale or catalog_rows) else 'fresh'
    return in_domain, mu


@tmplib_bp.route('/templates/<template_id>/rebuild', methods=['POST'])
@require_auth
def rebuild_template(template_id):
    'API-7: rebuild the surface and recompute in_domain and the three-axis stale state. Wizard entries keep their frozen rows_sha256; catalog-derived shadow entries re-baseline the live-catalog probe because they cannot use the delete-and-rebuild wizard path.'
    if not paths.valid_id(template_id):
        return _err('TL_TEMPLATE_UNKNOWN', f"Invalid template id: {template_id!r}", 404)
    avail = engine.available()
    if not avail['ok']:
        return _engine_unavailable_response(avail, http=409)
    cs = engine.require()
    root = paths.library_root()
    if template_id not in cs.manifests(root):
        return _err('TL_TEMPLATE_UNKNOWN',
                    f"Template {template_id!r} does not exist (or has been deleted)", 404)
    try:
        lib = paths.read_library(root) or _fresh_library(root)
    except ValueError as e:
        return _err('TL_DATA', str(e), 500)
    entry = (lib.get('templates') or {}).get(template_id)
    if entry is None:
        return _err('TL_TEMPLATE_UNKNOWN', f"Template {template_id!r} is not in the index", 404)
    if entry.get('deleted'):
        return _err('TL_TEMPLATE_DELETED',
                    f"Template {template_id} has been deleted (soft delete) and cannot be rebuilt", 409)

    if not surfaces.BUILD_SEM.acquire(blocking=False):
        return _err('TL_BUSY', 'The engine is busy with another prediction/surface build; please try again later (no automatic retry)', 429)
    try:
        try:
            surf, qc, _ = surfaces.build_surface(template_id, root)
        except surfaces.SingleFlight as e:
            return _err('TL_BUILD_IN_PROGRESS', str(e), 409)
        except Exception as e:
            import chromashift
            if isinstance(e, chromashift.ChromaShiftError):
                return _engine_error(e)
            raise
        in_domain, mu = _post_build_entry(lib, entry, template_id, root, cs, qc)
        lib['templates'][template_id] = entry
        paths.write_library(lib, root)
        return jsonify(_walk(tl_predict._sanitize({
            'code': 'TL_OK', 'id': template_id, 'state': entry['state'],
            'stale_because': entry['stale_because'],
            'in_domain': in_domain, 'mu': mu, 'qc': qc,
        })))
    finally:
        surfaces.BUILD_SEM.release()


@tmplib_bp.route('/templates/<template_id>', methods=['PATCH'])
@require_admin
def edit_template(template_id):
    'API-14: admin edits template metadata (whitelisted fields; by default the surface is rebuilt right after saving). The fourth entry into writing the disk surface (A-3 extended to API-5/7/11/14): the manifest is rewritten directly (load → change fields → canonical dump → replace only after the engine self-validation passes, the same gate as M_SCHEMA); the template library goes into git with AJST-Data, and version history is carried by git, so this layer keeps no extra backups. library.json only syncs label and status. The row-set conventions (rowset/policy/bands/CSV) are frozen data and not on the whitelist: changing them requires deleting and rebuilding the surface. A rebuild request acquires the semaphore before writing to disk (429 leaves no half-way side effects, T-31).'
    if not paths.valid_id(template_id):
        return _err('TL_TEMPLATE_UNKNOWN', f"Invalid template id: {template_id!r}", 404)
    avail = engine.available()
    if not avail['ok']:
        return _engine_unavailable_response(avail, http=409)
    cs = engine.require()
    root = paths.library_root()
    if template_id not in cs.manifests(root):
        return _err('TL_TEMPLATE_UNKNOWN',
                    f"Template {template_id!r} does not exist (or has been deleted)", 404)
    try:
        lib = paths.read_library(root) or _fresh_library(root)
    except ValueError as e:
        return _err('TL_DATA', str(e), 500)
    entry = (lib.get('templates') or {}).get(template_id)
    if entry is None:
        return _err('TL_TEMPLATE_UNKNOWN', f"Template {template_id!r} is not in the index", 404)
    if entry.get('deleted'):
        return _err('TL_TEMPLATE_DELETED',
                    f"Template {template_id} has been deleted (soft delete) and cannot be edited", 409)

    body = request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        return _err('TL_INCONSISTENT_ARGS', 'The request body must be a JSON object', 400)
    body = dict(body)
    rebuild = bool(body.pop('rebuild', True))
    import yaml as _yaml
    yaml_path = paths.template_yaml(root, template_id)
    try:
        current = _yaml.safe_load(yaml_path.read_text(encoding='utf-8'))
    except Exception as e:
        return _err('TL_DATA', f"manifest is unreadable: {e}", 422)
    try:
        sets, deletes, appends, changed = tl_edit.validate_edit(body, current)
    except tl_manifest.DeclError as e:
        return _err('TL_DECLARE_MISSING', str(e), 400,
                    missing=e.missing, **e.context)
    if not changed:
        return _err('TL_INCONSISTENT_ARGS',
                    'No fields changed (the given values are identical to the current state)', 400)
    new_manifest = tl_edit.apply_to_dict(current, sets, deletes, appends)

    acquired = False          # None | 'sem' | 'lock': finally releases whichever was actually held
    if rebuild:
        # Acquire the semaphore before writing to disk: on 429 not a single byte of the edit is written (T-31)
        if not surfaces.BUILD_SEM.acquire(blocking=False):
            return _err('TL_BUSY',
                        'The engine is busy with another prediction/surface build; please try again later (the edit has not yet been written to disk)', 429)
        acquired = 'sem'
    else:
        # Review P3-7: rebuild=False direct rewrites also pass the per-template single-flight lock —
        # mutually exclusive with an in-progress build/rebuild, so two concurrent PATCHes are no longer last-write-wins.
        if not surfaces._lock_for(template_id).acquire(blocking=False):
            return _err('TL_BUILD_IN_PROGRESS',
                        f"Template {template_id} is undergoing a surface build/rebuild; the edit has not been written to disk", 409)
        acquired = 'lock'
    try:
        tl_edit.write_manifest_checked(root, template_id, new_manifest)
        if ('label',) in sets:
            entry['label'] = sets[('label',)]
        engine.reset_caches()
        if not rebuild:
            sb = entry.get('stale_because') or {}
            entry['stale_because'] = {
                'engine_inputs': ['manifest'],
                'catalog_rows': sb.get('catalog_rows'),
                'filter_vendor': sb.get('filter_vendor')}
            entry['state'] = 'stale'
            lib['templates'][template_id] = entry
            paths.write_library(lib, root)
            return jsonify(_walk({
                'code': 'TL_OK', 'id': template_id, 'state': 'stale',
                'changed': changed, 'rebuilt': False}))
        # The edit is written but the surface is stale: first record stale faithfully, then attempt a rebuild
        entry['stale_because'] = {'engine_inputs': ['manifest'],
                                  'catalog_rows': None, 'filter_vendor': None}
        entry['state'] = 'stale'
        try:
            surf, qc, _ = surfaces.build_surface(template_id, root)
        except surfaces.SingleFlight as e:
            return _err('TL_BUILD_IN_PROGRESS', str(e), 409)
        except Exception as e:
            lib['templates'][template_id] = entry
            paths.write_library(lib, root)
            import chromashift
            if isinstance(e, chromashift.ChromaShiftError):
                return _engine_error(e)
            raise
        in_domain, mu = _post_build_entry(lib, entry, template_id, root, cs, qc)
        lib['templates'][template_id] = entry
        paths.write_library(lib, root)
        return jsonify(_walk(tl_predict._sanitize({
            'code': 'TL_OK', 'id': template_id, 'state': entry['state'],
            'changed': changed, 'rebuilt': True,
            'stale_because': entry['stale_because'],
            'in_domain': in_domain, 'mu': mu, 'qc': qc,
        })))
    finally:
        if acquired == 'sem':
            surfaces.BUILD_SEM.release()
        elif acquired == 'lock':
            surfaces._lock_for(template_id).release()


@tmplib_bp.route('/templates/<template_id>', methods=['DELETE'])
@require_admin
def delete_template(template_id):
    'API-11 (F-51): soft delete by default (deleted marker + file moved to data/.trash/<id>-<utc>/); hard=true requires a second check with the admin password (the same precedent as filter deletion, wrong password 403). Shipped templates (shipped/catalog-derived) are shadow entries and cannot be deleted (F-19).'
    if not paths.valid_id(template_id):
        return _err('TL_TEMPLATE_UNKNOWN', f"Invalid template id: {template_id!r}", 404)
    root = paths.library_root()
    try:
        lib = paths.read_library(root)
    except ValueError as e:
        return _err('TL_DATA', str(e), 500)
    entry = ((lib or {}).get('templates') or {}).get(template_id)
    if entry is None:
        return _err('TL_TEMPLATE_UNKNOWN', f"Template {template_id!r} does not exist", 404)
    body = request.get_json(silent=True) or {}
    hard = request.args.get('hard') == 'true' or bool(body.get('hard'))
    if entry.get('deleted') and not hard:
        return _err('TL_ALREADY_DELETED', f"Template {template_id} has been soft-deleted", 409)
    if entry.get('origin') != 'catalog':
        return _err('TL_ORIGIN_PROTECTED',
                    f"{template_id} is a factory template (origin={entry.get('origin')}); shadow entries cannot be deleted (F-19); only rebuild is allowed", 409)

    if hard:
        # The same double safeguard as routes/filters.py's deletion: a second check with the current admin's password
        password = body.get('password')
        if not password:
            return _err('TL_FORBIDDEN', 'Hard delete requires providing the admin password', 403)
        sess = get_session()
        try:
            user = sess.query(User).filter(
                User.username == session.get('username')).first()
        finally:
            sess.close()
        if not user or user.role != 'admin' or not user.check_password(password):
            return _err('TL_FORBIDDEN', 'Admin password incorrect; deletion not performed.', 403)

    files = [paths.template_yaml(root, template_id),
             root / 'data' / 'raw' / f'{template_id}.csv',
             paths.surface_npz(root, template_id),
             root / 'data' / 'surfaces' / f'{template_id}.qc.json']
    if hard:
        for f in files:
            f.unlink(missing_ok=True)
        for d in paths.trash_dir(root).glob(f'{template_id}-*'):
            import shutil as _sh
            _sh.rmtree(d, ignore_errors=True)
        del lib['templates'][template_id]
        paths.write_library(lib, root)
        engine.reset_caches()
        return jsonify({'code': 'TL_OK', 'id': template_id, 'mode': 'hard'})

    trash = paths.trash_target(template_id, root)
    trash.mkdir(parents=True, exist_ok=False)
    import shutil as _sh
    moved = []
    for f in files:
        if f.is_file():
            _sh.move(str(f), str(trash / f.name))
            moved.append(f.name)
    entry['deleted'] = {'at': _now_utc(), 'by': session.get('username'),
                        'mode': 'soft'}
    entry['state'] = 'deleted'
    lib['templates'][template_id] = entry
    paths.write_library(lib, root)
    engine.reset_caches()
    return jsonify({'code': 'TL_OK', 'id': template_id, 'mode': 'soft',
                    'moved': moved, 'trash': trash.name})


@tmplib_bp.route('/in_domain/<template_id>', methods=['GET'])
def in_domain_detail(template_id):
    'API-12: cached value of the in-domain answerable fraction (measured at surface build time, F-45; public read-only).'
    if not paths.valid_id(template_id):
        return _err('TL_TEMPLATE_UNKNOWN', f"Invalid template id: {template_id!r}", 404)
    entry = _library_entry(template_id)
    if not entry or entry.get('deleted'):
        return _err('TL_TEMPLATE_UNKNOWN', f"Template {template_id!r} does not exist", 404)
    idom = entry.get('in_domain')
    return jsonify(_walk({
        'code': 'TL_OK', 'id': template_id,
        'in_domain': idom,
        'note': None if idom else 'This template has no measured in-domain rate yet (computed at the next surface build/rebuild)',
        'definition': 'One point = one (band, rest-frame epoch) pair in the table used for the surface build; it counts as a hit when predict returns a finite magnitude (F-45)',
    }))
