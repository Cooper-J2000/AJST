"specphot's read side: S0 input loading (02 §3.11's F-73…F-80) and the read/upload validations (§4.1's V-1…V-20). Two entries, one product (F-73' LoadedSpectrum dict): load_catalog_spectrum(payload, source_record=None) — in-catalog spectra (V-1…V-17). The payload is the host GET /api/spectra/<id> response body ({'meta':..., 'data':...}): the host has already cleaned the string rows and converted the wavelength column to vacuum ⇒ this module never does air→vacuum again (F-79① / T-53). load_upload_text(text, ...) — uploads/pastes (V-18…V-20 + F-75's text syntax). Wavelength conversion always imports wavconvert (forbidden line 5); float() normalization precedes numeric judgment (V-3a; 97/113 catalog spectra are whole-spectrum string rows). Parsing produces only in-memory arrays: nothing written to disk, nothing into the database (RO-5 / F-75①)."
import hashlib
import io
import json
import math
import re
import statistics

import wavconvert

from .constants import (
    C_MAX_SPECPOINTS, C_MIN_UPLOAD_POINTS, C_MAX_UPLOAD_BYTES,
    C_GAP_FACTOR, C_FLUX_MEDIAN_MAX_CGS,
)

# λ's valid domain (Å), the same value as the host spectra.py:32's WL_MIN, WL_MAX (V-20 / T-44)
WL_MIN, WL_MAX = 100.0, 1e7

DEFAULT_FLUX_UNIT = 'erg/s/cm^2/Angstrom'


class SpecLoadError(Exception):
    'Read-side/computation-side rejection. code ∈ the §5.3 merged table (E-01…E-14); reason is the machine-readable subdivision.'

    def __init__(self, code, message, reason=None, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.status = status
        self.details = details or {}


def _warn(code, message):
    return {'code': code, 'message': message}


def _to_float(v):
    'V-3a type normalization: accepts int/float and strings (surrounding whitespace, scientific notation with uppercase E). On success returns a float (including NaN/Inf — finiteness is judged separately by V-11); on failure returns None.'
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


# F-80's canonical serialization and spec_hash

def _canon_value(v):
    "F-80 ①③④: the value's canonical serialization (the sole implementation of the hash carrier)."
    if v is None:
        return 'null'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return '"NaN"'
        if math.isinf(v):
            return '"Infinity"' if v > 0 else '"-Infinity"'
        # First round via %.12g to 12 significant digits, then repr's shortest round-trip output
        return repr(float('%.12g' % v))
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return '[' + ','.join(_canon_value(x) for x in v) + ']'
    raise TypeError(f"Non-serializable value type: {type(v).__name__}")


def canonical_bytes(values):
    'F-80 ①: a value sequence → UTF-8 no-BOM bytes (key names are not written; the key order is the semantics).'
    return _canon_value(list(values)).encode('utf-8')


def spec_hash(lam_aa, flux):
    "F-80 ⑤: sha256(canonical serialization [λ-ascending lam, same-order flux])[:12]. Spectrum points are first sorted ascending by λ (stable sort ⇒ equal λ keep their first-occurrence order); this module's lam is already unique and ascending after V-9 aggregation, and sorting again here is a fallback for T-43's out-of-order equivalence."
    pairs = sorted(zip(lam_aa, flux), key=lambda p: p[0])
    lam = [p[0] for p in pairs]
    flx = [p[1] for p in pairs]
    return hashlib.sha256(canonical_bytes([lam, flx])).hexdigest()[:12]


# F-75's upload-text syntax (the same lexer as the host's spectra.py:181-201)
#
# Differences from the host (pinned by the spec): ① returns in-memory arrays only, nothing written to disk or the database;
# ② duplicate λ aggregated (V-9) rather than overwritten, out-of-order refused (V-4) rather than re-sorted;
# ③ V-18 requires the column count consistent across the whole file (the host tolerates mixed 2/3 columns; this module refuses per V-18);
# ④ F-75's "header separator rows skipped": rows whose first token is non-numeric are skipped as headers and counted
# (the host errors outright on such rows — the two differ only on such rows, which the T-44 corpus avoids).

_HEADER_RE = re.compile(r'#+\s*([A-Za-z_ ]+)\s*[:=]\s*(.+)')
_SPLIT_RE = re.compile(r'[,\s]+')


def parse_text_spectrum(text):
    "Parse two/three-column text + # header keys. Returns (headers, rows, n_skipped_header). rows = [(lineno_1based, [lam, flux] or [lam, flux, err], n_tokens), ...], values already normalized by V-3a; n_tokens is the row's original column count (V-18 judges whole-file consistency by it). The lexer aligns item by item with the host's _parse_text_spectrum (F-75): lines starting with # are comments/header keys (key: value or key=value, keys lowercased, spaces to underscores); data rows are comma- or whitespace-separated; non-numeric λ/F ⇒ E-14 (same as the host)."
    headers, rows = {}, []
    n_skipped_header = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith('#'):
            m = _HEADER_RE.match(line)
            if m:
                headers[m.group(1).strip().lower().replace(' ', '_')] = m.group(2).strip()
            continue
        toks = _SPLIT_RE.split(line)
        if len(toks) < 2:
            raise SpecLoadError('E-14', f"Line {lineno} cannot be parsed (two or three columns required): {line[:60]}",
                                reason='bad_row', details={'line': lineno})
        vals = [_to_float(t) for t in toks[:3]]
        if vals[0] is None:
            # A non-numeric first token ⇒ F-75's header separator row (wavelength flux [flux_err] and the like), skipped
            n_skipped_header += 1
            continue
        if vals[1] is None:
            raise SpecLoadError('E-14', f"Line {lineno}: numbers cannot be parsed: {line[:60]}",
                                reason='bad_row', details={'line': lineno})
        row = [vals[0], vals[1]]
        if len(toks) >= 3 and vals[2] is not None:
            # A non-numeric third column is treated as no error column per the host's convention (the host's _to_float returning None means not stored)
            row.append(vals[2])
        rows.append((lineno, row, len(toks)))
    return headers, rows, n_skipped_header


def _check_uniform_width(rows):
    'V-18: whole-file column-count consistency (counted by token count, 2 or 3 columns). Inconsistent ⇒ E-14, listing the first 3 offending line numbers (no "truncate to the majority column count").'
    if not rows:
        return
    base = rows[0][2]
    bad = [ln for ln, _, ntok in rows if ntok != base or ntok not in (2, 3)]
    if not bad:
        return
    raise SpecLoadError(
        'E-14',
        f"The column count varies from row to row (the whole file must be uniformly 2 or 3 columns); first non-compliant row: {', '.join(map(str, bad[:3]))}",
        reason='ragged_columns', details={'bad_lines': bad[:3], 'first_bad_line': bad[0]})


# The common normalization core (V-4/V-5/V-6/V-8/V-9/V-10/V-11/V-17)

def _normalize_rows(rows, stats, warnings):
    'rows = [[lam, flux, err?], ...] (already floated by V-3a). Returns (lam, flux, err_or_None). Order of verdicts: V-11 non-finite values → V-5 point-count gate → V-4 monotonicity → V-9 duplicate-λ aggregation → V-8 row width → V-10 gaps → V-6 non-positive counts → V-17 magnitude band.'
    # V-11: non-finite values filtered value by value
    finite_rows = []
    for r in rows:
        if all(math.isfinite(v) for v in r):
            finite_rows.append(r)
        else:
            stats['n_nonfinite'] += 1
    if stats['n_nonfinite']:
        warnings.append(_warn('CA-10', f"Dropped {stats['n_nonfinite']} data points containing non-finite values (NaN/Inf)"))
    rows = finite_rows

    # V-5: the point-count gate (the same verdict for in-catalog spectra and uploads)
    if len(rows) > C_MAX_SPECPOINTS:
        raise SpecLoadError('E-07',
                            f"The number of points {len(rows)} exceeds the upper limit {C_MAX_SPECPOINTS}; please downsample explicitly in the frontend and retry",
                            reason='too_many_points')

    # V-4: strictly decreasing neighbors = true out-of-order ⇒ refuse (never re-sort); equal neighbors ⇒ V-9
    for i in range(len(rows) - 1):
        if rows[i + 1][0] < rows[i][0]:
            raise SpecLoadError('E-02',
                                f"The wavelength axis is not monotonic (points {i + 1}→{i + 2}: {rows[i][0]} → {rows[i + 1][0]} Å); please sort it yourself and retry",
                                reason='non_monotonic')

    # V-9: duplicate-λ aggregation (inverse-variance weighting when σ exists and the whole group's σ>0, otherwise equal weights; never refusing the whole spectrum)
    lam, flux, ferr = [], [], []
    spreads = []
    i = 0
    n = len(rows)
    while i < n:
        j = i + 1
        while j < n and rows[j][0] == rows[i][0]:
            j += 1
        group = rows[i:j]
        if j - i > 1:
            stats['n_dup_lam'] += j - i - 1
            fvals = [g[1] for g in group]
            denom = max(abs(f) for f in fvals)
            if denom > 0:
                spreads.append((max(fvals) - min(fvals)) / denom)
        if all(len(g) > 2 and g[2] is not None and g[2] > 0 for g in group):
            w = [1.0 / (g[2] ** 2) for g in group]
            sw = sum(w)
            lam.append(group[0][0])
            flux.append(sum(wi * g[1] for wi, g in zip(w, group)) / sw)
            ferr.append(math.sqrt(1.0 / sw))
        elif all(len(g) > 2 for g in group):
            # P1b (F-110/T-78②③): column values with σ≤0 are **kept** in ferr — the inverse-variance aggregation accepts only
            # σ>0 (the previous line), but "the column exists yet is untrustworthy" must be visible to errcol_verdict (the
            # all_zero/negative verdict domain), and V-8's row-width semantics (three columns = the column exists) also rests on this. σ≤0
            # pixels are still handled as missing σ by the σ path (usable_err_column/_sigma_px_array's
            # >0 gate unchanged). The group takes the first row's original value (possibly 0 / negative).
            lam.append(group[0][0])
            flux.append(sum(g[1] for g in group) / len(group))
            ferr.append(group[0][2])
        else:
            lam.append(group[0][0])
            flux.append(sum(g[1] for g in group) / len(group))
            ferr.append(None)
        i = j
    if stats['n_dup_lam']:
        stats['dup_lam_rel_spread'] = statistics.median(spreads) if spreads else None
        warnings.append(_warn('CA-10',
                              f"Duplicate wavelengths have been aggregated by λ ({stats['n_dup_lam']} extra rows; aggregation is a lossy operation)"))
    stats['n_points'] = len(lam)

    # V-8: has_err is judged row by row from this run's actual row width (never trusting extra_data.has_err)
    n_with_err = sum(1 for e in ferr if e is not None)
    stats['n_err_missing'] = len(ferr) - n_with_err
    if n_with_err == len(ferr) and ferr:
        stats['has_err'] = True
        stats['sigma_method'] = 'column'
        flux_err = ferr
    elif n_with_err == 0:
        stats['has_err'] = False
        stats['sigma_method'] = 'proxy'
        flux_err = None
    else:
        stats['has_err'] = False
        stats['sigma_method'] = 'mixed'
        flux_err = ferr

    # V-10: gaps (Δλ > C_GAP_FACTOR × this file's median Δλ)
    if len(lam) > 2:
        dlam = [lam[k + 1] - lam[k] for k in range(len(lam) - 1)]
        med = statistics.median(dlam)
        if med > 0:
            stats['gaps'] = [[lam[k], lam[k + 1]]
                             for k, d in enumerate(dlam) if d > C_GAP_FACTOR * med]
        else:
            stats['gaps'] = []
    else:
        stats['gaps'] = []
    stats['n_gaps'] = len(stats['gaps'])

    # V-6: non-positive-flux pixels are only counted and echoed (removal happens during in-passband integration, never a wholesale refusal)
    stats['n_nonpos'] = sum(1 for f in flux if f <= 0)
    stats['nonpos_frac'] = (stats['n_nonpos'] / len(flux)) if flux else 0.0
    if stats['n_nonpos']:
        warnings.append(_warn('CA-10',
                              f"{stats['n_nonpos']} pixels with non-positive flux ({stats['nonpos_frac']:.1%} of the total) will be removed locally during passband integration"))

    # V-17: the flux magnitude band (F-14's first gate's input)
    mags = [abs(f) for f in flux if f != 0]
    stats['flux_median_cgs'] = statistics.median(mags) if mags else None
    stats['flux_scale_high_cluster'] = bool(
        stats['flux_median_cgs'] is not None
        and stats['flux_median_cgs'] > C_FLUX_MEDIAN_MAX_CGS)
    if stats['flux_scale_high_cluster']:
        warnings.append(_warn('CA-03',
                              f"The median flux |F| = {stats['flux_median_cgs']:.3g} is outside the reasonable cgs range (> {C_FLUX_MEDIAN_MAX_CGS:.0e}): normalization or a different scale (e.g. mJy/Jy) is suspected; this module does not convert units automatically"))
    return lam, flux, flux_err


def _time_precision_d(raw):
    'V-15 + F-61: time precision has only two tiers — day-level 0.5 (integer MJD, 100/113 measured) and second-level 1e-5 (with decimals, 13/113 measured). Decimal places are no longer converted to 10^-n.'
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if _to_float(s) is None:
        return None
    if '.' not in s:
        return 0.5                       # F-61: day-level
    frac = s.split('.', 1)[1]
    if not frac.isdigit():
        return None
    return 1e-5                          # F-61: second-level


def _new_stats():
    return {'n_points': 0, 'n_dropped': 0, 'n_nonfinite': 0, 'n_dup_lam': 0,
            'dup_lam_rel_spread': None, 'n_nonpos': 0, 'nonpos_frac': 0.0,
            'gaps': [], 'n_gaps': 0, 'has_err': False, 'sigma_method': 'proxy',
            'n_err_missing': 0, 'flux_median_cgs': None,
            'flux_scale_high_cluster': False, 'n_skipped_header': 0}


def _assemble(source, spectrum_id, tid, lam, flux, flux_err, meta, provenance,
              stats, warnings, lambda_frame_converted, n_below_convert):
    return {
        'source': source,
        'spectrum_id': spectrum_id,
        'spec_hash': spec_hash(lam, flux),
        'tid': tid,
        'lam_aa': lam,
        'flux_flambda_cgs': flux,
        'flux_err': flux_err,
        'flux_median_cgs': stats['flux_median_cgs'],
        'meta': meta,
        'meta_provenance': provenance,
        'read_stats': stats,
        'warnings': warnings,
        'lambda_frame_converted': lambda_frame_converted,
        'n_below_convert': n_below_convert,
    }


# In-catalog spectrum loading (V-1…V-17 + F-74/F-79①)

def load_catalog_spectrum(payload, source_record=None):
    "Assemble a LoadedSpectrum from the host GET /api/spectra/<id> response body. The wavelength column of payload['data'] has already been converted to vacuum by the host (F-79①) ⇒ this function does zero wavelength conversion. source_record (optional) = the source record dict (ra / dec / redshift / category / tid); metadata priority: in-file header keys > source record > fallback defaults (F-74), each item recorded in meta_provenance."
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), dict) \
            or not payload['data']:
        raise SpecLoadError('E-01', 'The spectrum does not exist or the file is unreadable', status=404)
    data = payload['data']
    meta_rec = payload.get('meta') or {}
    warnings, stats = [], _new_stats()
    provenance = {}

    # V-2: one spectrum per file; with multiple objects only the first is processed
    names = list(data)
    if len(names) > 1:
        warnings.append(_warn('CA-10',
                              f"The file contains {len(names)} top-level objects; only the first ({names[0]}) is processed"))
    obj = data[names[0]]
    sp = obj.get('spectra') if isinstance(obj, dict) else None
    if not isinstance(sp, dict) or 'data' not in sp:
        raise SpecLoadError('E-01', 'The spectrum file is missing the spectra.data section', status=404)

    # V-3/V-3a: cleaning under the same convention as the host's _coerce_spec_data (floatified, failures counted and dropped)
    rows = []
    for d in sp['data']:
        try:
            lam = _to_float(d[0])
            flx = _to_float(d[1])
            if lam is None or flx is None:
                raise ValueError
            row = [lam, flx]
            if len(d) > 2 and d[2] not in (None, ''):
                err = _to_float(d[2])
                if err is None:
                    raise ValueError
                row.append(err)
            rows.append(row)
        except (TypeError, ValueError, IndexError, KeyError):
            stats['n_dropped'] += 1
    if stats['n_dropped']:
        warnings.append(_warn('CA-10', f"Dropped {stats['n_dropped']} non-numeric data rows"))
    if not rows:
        raise SpecLoadError('E-01', 'The spectrum file has no usable data rows', status=404)

    # V-14: the wavelength-unit key must be read and checked (measured 113/113 Angstrom); a missing key/non-Å ⇒ refuse
    u_wl = sp.get('u_wavelengths')
    if u_wl is None or 'angstrom' not in str(u_wl).strip().lower():
        raise SpecLoadError('E-14',
                            f"The wavelength unit cannot be confirmed (u_wavelengths={u_wl!r}); it will not be guessed as Å",
                            reason='bad_wavelength_unit')

    lam, flux, flux_err = _normalize_rows(rows, stats, warnings)

    # F-79①: the host already converted to vacuum ⇒ lambda_frame='vacuum', converted='host';
    # when wavelength_type is NULL that vacuum is the host's assumption ⇒ CA-34
    wavelength_type = meta_rec.get('wavelength_type')
    if wavelength_type in (None, ''):
        warnings.append(_warn('CA-34',
                              'wavelength_type is not declared: the vacuum wavelengths are a conversion result in which the host assumed air'))
        provenance['lambda_frame'] = 'default'
    else:
        provenance['lambda_frame'] = 'source'

    # V-16: an already-Galactic-extinction-corrected secondary spectrum must not be corrected twice (F-25/F-59's application skipped; downstream reads these two keys)
    gext_corr = bool(sp.get('gext_corr') or meta_rec.get('gext_corr'))
    mw_corrected_ebv = None
    parent_filename = None
    if gext_corr:
        mw_corrected_ebv = _to_float(sp.get('gext_ebv'))
        if mw_corrected_ebv is None:
            mw_corrected_ebv = _to_float(meta_rec.get('gext_ebv'))
        parent_filename = sp.get('parent_filename')
        warnings.append(_warn('CA-30',
                              'This spectrum has already been Galactic-extinction corrected '
                              '(gext_corr); the correction will not be applied twice'
                              + (f"; the parent spectrum {parent_filename} can be chosen instead" if parent_filename else '')))

    # V-15 + F-74: time / redshift / category, with file header keys > the source record > defaults
    src = source_record or {}
    mjd = _to_float(sp.get('time'))
    if mjd is not None:
        provenance['mjd'] = 'file'
        time_precision_d = _time_precision_d(sp.get('time'))
    else:
        mjd = _to_float(src.get('mjd'))
        if mjd is not None:
            provenance['mjd'] = 'source'
            time_precision_d = _time_precision_d(src.get('mjd'))
        else:
            # V-15: an unparseable/missing time ⇒ epoch-type comparisons degrade to no measured epoch comparable (not refused)
            mjd, time_precision_d = None, None
            provenance['mjd'] = 'default'

    z = _to_float(sp.get('redshift'))
    if z is not None:
        provenance['z'] = 'file'
    elif sp.get('redshift') not in (None, ''):
        warnings.append(_warn('CA-03', f"The file header redshift={sp.get('redshift')!r} cannot be converted to a number; ignored"))
        z = _to_float(src.get('redshift'))
        provenance['z'] = 'source' if z is not None else 'default'
    else:
        z = _to_float(src.get('redshift'))
        provenance['z'] = 'source' if z is not None else 'default'
    if z is None:
        z = 0.0  # F-77: a missing z takes 0 and is treated as observer-frame (not refused)

    ra = _to_float(sp.get('ra'))
    dec = _to_float(sp.get('dec'))
    if ra is not None and dec is not None:
        provenance['ra_deg'] = provenance['dec_deg'] = 'file'
    else:
        ra = _to_float(src.get('ra'))
        dec = _to_float(src.get('dec'))
        provenance['ra_deg'] = provenance['dec_deg'] = 'source' if ra is not None and dec is not None else 'default'
    if ra is None or dec is None:
        warnings.append(_warn('CA-23', 'Missing coordinates: the Galactic extinction can only be output uncorrected'))
        ra = dec = None

    category = src.get('category') or 'other'
    provenance['category'] = 'source' if src.get('category') else 'default'

    # M-3: the calibration verdict keys read only the file side (never extra_data — the host's two defaults would pollute it, T-54)
    meta = {
        'ra_deg': ra, 'dec_deg': dec, 'z': z,
        'category': category,
        'mjd': mjd, 'time_precision_d': time_precision_d,
        'm_obs_kind': 'timed' if mjd is not None else 'no_time',
        'lambda_frame': 'vacuum',
        'already_gext_corrected': gext_corr,
        'law_used': 'pei1992' if gext_corr else None,
        'flux_type': sp.get('flux_type'),
        'u_fluxes': sp.get('u_fluxes'),
        'instrument': sp.get('instrument'),
        'name': names[0],
        'flux_unit_assumed': False,
    }
    if gext_corr:
        meta['mw_already_corrected'] = True
        meta['mw_corrected_ebv'] = mw_corrected_ebv
        meta['parent_filename'] = parent_filename
        meta['parent_id'] = meta_rec.get('parent_id')   # W-22: the frontend's "↩ parent spectrum" link
    stats['wavelength_type'] = wavelength_type

    return _assemble('catalog', meta_rec.get('id'), meta_rec.get('transient_id'),
                     lam, flux, flux_err, meta, provenance, stats, warnings,
                     'host', 0)


# Upload/paste loading (V-18…V-20 + F-75/F-77/F-79②)

_LAMBDA_FRAMES = ('vacuum', 'air', 'unknown')


def _norm_lambda_frame(v):
    if not isinstance(v, str):
        return None
    s = v.strip().lower()
    return s if s in _LAMBDA_FRAMES else None


def _load_upload_content(content, what='Uploaded file'):
    "The empty-file/volume gate shared by the three carriers (F-76/Q-28: listed separately from the request body's 32 MB gate; exceeding it is 413). content: str (bytes counted as UTF-8) or bytes (raw FITS bytes)."
    if content is None:
        raise SpecLoadError('E-14', 'Content is empty', reason='empty')
    if isinstance(content, str):
        n_bytes = len(content.encode('utf-8'))
        if not content.strip():
            raise SpecLoadError('E-14', 'Content is empty', reason='empty')
    else:
        n_bytes = len(content)
        if n_bytes == 0:
            raise SpecLoadError('E-14', 'Content is empty', reason='empty')
    if n_bytes > C_MAX_UPLOAD_BYTES:
        raise SpecLoadError('E-07',
                            f"{what} {n_bytes} B exceeds the upper limit {C_MAX_UPLOAD_BYTES} B",
                            reason='body_too_big')
    return n_bytes


def load_upload_text(text, lambda_frame=None, source='upload'):
    "Upload/paste text → LoadedSpectrum (nothing written to disk or database, F-75① / RO-5). lambda_frame = the user's choice (U-39), with the header key lambda_frame taking priority over it (V-19). source ∈ {'upload', 'paste'}."
    if source not in ('upload', 'paste'):
        raise ValueError(f"source can only be 'upload'/'paste', got {source!r}")
    _load_upload_content(text, what='Uploaded text')
    if text.strip().startswith('{'):
        raise SpecLoadError('E-14', 'JSON carriers are not supported (only text grids/FITS/ECSV are accepted)',
                            reason='unsupported_format')

    headers, lineno_rows, n_skipped = parse_text_spectrum(text)
    warnings, stats = [], _new_stats()
    stats['n_skipped_header'] = n_skipped
    # V-18: the column count consistent across the whole file (2 or 3)
    _check_uniform_width(lineno_rows)
    rows = [r for _, r, _ in lineno_rows]
    return _finalize_upload(rows, headers, stats, warnings,
                            lambda_frame=lambda_frame, source=source)

def _finalize_upload(rows, headers, stats, warnings, lambda_frame=None,
                     source='upload', u_wavelength=None):
    "The normalization pipeline shared by the three carriers (text grid F-75 / FITS / ECSV, F-76). rows = [[lam, flux, err?], ...] (already floated, λ already in Å); headers = the header-key dict (keys lowercased, the same set as the text path's # key: value header). When u_wavelength is non-empty, that carrier's wavelength unit was already checked/converted to Å at load time (FITS TUNIT / ECSV col.unit), skipping the text path's wavelength_unit header-key gate (V-19), but V-20's λ valid domain is judged the same."
    provenance = {}

    # The minimum point count (= the host's MIN_POINTS, F-75; the same verdict for all three formats, Q-26)
    if len(rows) < C_MIN_UPLOAD_POINTS:
        raise SpecLoadError('E-14',
                            f"Too few data points ({len(rows)} < {C_MIN_UPLOAD_POINTS})",
                            reason='too_few_points')
    # V-20: λ's valid domain (the same value and convention as the host's spectra.py:32; out of range refused rather than silently clipped)
    for r in rows:
        if not (WL_MIN < r[0] < WL_MAX):
            raise SpecLoadError('E-14',
                                f"Wavelength {r[0]} Å is outside the reasonable range ({WL_MIN}-{WL_MAX} Å)",
                                reason='wavelength_out_of_range')

    # V-19: the unit and metadata header keys
    if u_wavelength is None:
        u_wl = headers.get('wavelength_unit') or headers.get('u_wavelengths')
        if u_wl is None:
            raise SpecLoadError('E-14', 'The wavelength_unit header key is missing; it will not be guessed as Å',
                                reason='bad_wavelength_unit')
        if u_wl.strip().lower().replace(' ', '') not in ('aa', 'angstrom'):
            raise SpecLoadError('E-14',
                                f"wavelength_unit={u_wl!r} is not supported (only AA/angstrom are accepted)",
                                reason='bad_wavelength_unit')
    flux_unit = headers.get('flux_unit') or headers.get('u_fluxes')
    flux_unit_assumed = flux_unit is None
    if flux_unit_assumed:
        flux_unit = DEFAULT_FLUX_UNIT

    def _num_header(*keys):
        'V-3a header-key numerification; on failure ⇒ ignore that key + CA-10 (not refusing the whole spectrum, V-19).'
        for k in keys:
            if k in headers:
                v = _to_float(headers[k])
                if v is None:
                    warnings.append(_warn('CA-10', f"The header key {k}={headers[k]!r} cannot be converted to a number; ignored"))
                    return None, False
                return v, True
        return None, False

    ra, ok_ra = _num_header('ra')
    dec, ok_dec = _num_header('dec')
    z, ok_z = _num_header('redshift')
    mjd, ok_mjd = _num_header('time', 'mjd')

    # F-79②: the lambda_frame header key > the user's choice > the default vacuum (assumed ⇒ CA-34)
    frame = _norm_lambda_frame(headers.get('lambda_frame'))
    if frame is not None:
        provenance['lambda_frame'] = 'file'
    elif headers.get('lambda_frame') is not None:
        warnings.append(_warn('CA-10',
                              f"lambda_frame={headers['lambda_frame']!r} is not recognized (values {list(_LAMBDA_FRAMES)}); ignored"))
        frame = _norm_lambda_frame(lambda_frame)
        provenance['lambda_frame'] = 'user' if frame else 'default'
    else:
        frame = _norm_lambda_frame(lambda_frame)
        provenance['lambda_frame'] = 'user' if frame else 'default'
    if frame is None:
        frame = 'vacuum'

    lam, flux, flux_err = _normalize_rows(rows, stats, warnings)

    # F-79②: air ⇒ converted to vacuum exactly once (points below CONVERT_MIN_A not converted, counted in n_below_convert)
    lambda_frame_converted = None
    n_below_convert = 0
    if frame == 'air':
        out = []
        for x in lam:
            if x >= wavconvert.CONVERT_MIN_A:
                out.append(wavconvert.air_to_vacuum(x))
            else:
                out.append(x)
                n_below_convert += 1
        lam = out
        lambda_frame_converted = 'air_to_vac'
        if n_below_convert:
            warnings.append(_warn('CA-34',
                                  f"{n_below_convert} points below {wavconvert.CONVERT_MIN_A:.0f} Å were not air→vacuum converted: this spectrum is a mixed frame"))
    elif frame == 'unknown':
        warnings.append(_warn('CA-34',
                              'lambda_frame=unknown: no frame assumption is made; velocity outputs (vel_* / z_fit) will be disabled'))
    elif provenance['lambda_frame'] == 'default':
        warnings.append(_warn('CA-34', 'lambda_frame is not declared: treated as vacuum (an assumed value)'))

    # F-77's default matrix (the feature remains, only this item emits nothing; refusing the whole spectrum is forbidden)
    if not (ok_ra and ok_dec):
        ra = dec = None
        warnings.append(_warn('CA-23', 'Missing coordinates: the Galactic extinction can only be output uncorrected'))
    provenance['ra_deg'] = provenance['dec_deg'] = 'file' if (ok_ra and ok_dec) else 'default'
    provenance['z'] = 'file' if ok_z else 'default'
    provenance['mjd'] = 'file' if ok_mjd else 'default'
    provenance['category'] = 'default'

    meta = {
        'ra_deg': ra, 'dec_deg': dec,
        'z': z if ok_z else 0.0,
        'category': 'other',
        'mjd': mjd if ok_mjd else None,
        'time_precision_d': _time_precision_d(headers.get('time') or headers.get('mjd')) if ok_mjd else None,
        'm_obs_kind': 'timed' if ok_mjd else 'no_time',
        'lambda_frame': 'vacuum' if frame == 'air' else frame,
        'already_gext_corrected': False,
        'law_used': None,
        'flux_type': None,
        'u_fluxes': flux_unit,
        'instrument': headers.get('instrument'),
        'name': headers.get('name'),
        'flux_unit_assumed': flux_unit_assumed,
    }

    return _assemble(source, None, None, lam, flux, flux_err, meta, provenance,
                     stats, warnings, lambda_frame_converted, n_below_convert)


# FITS / ECSV upload parsing (P2+, F-76 / T-81)
#
# F-76 discipline: multiple extensions / multiple columns / WCS present but not uniquely determinable ⇒ E-14 naming the extension and
# columns awaiting specification, never "guessing the best one"; λ unit conversion always through astropy.units (forbidden line 5, no hand-written
# formulas); astropy imported lazily (M-7 confirmed it is in the stack, but the text path does not pay its import latency).

_LAMBDA_NAME_HINTS = ('wave', 'lam', 'wl', 'disp')
_FLUX_NAME_HINTS = ('flux', 'flam', 'fnu', 'intens')
_ERR_NAME_HINTS = ('err', 'sigma', 'unc', 'noise', 'rms', 'dev')

# FITS/ECSV header-key aliases → the text path's header-key set (F-76: aligned with the text path's header-key set; only these two
# common FITS conventional aliases, a registered discretion), with all other keys looked up directly by their lowercased original names.
_HEADER_ALIASES = {'z': 'redshift', 'object': 'name'}


def _col_role(colname):
    "Assign roles by column name (err first — 'flux_err' hits both the flux and err hint words)."
    n = colname.lower()
    if any(h in n for h in _ERR_NAME_HINTS):
        return 'err'
    if any(h in n for h in _LAMBDA_NAME_HINTS):
        return 'lam'
    if any(h in n for h in _FLUX_NAME_HINTS):
        return 'flux'
    return None


def _unit_role(unit_str):
    "Assign roles by the unit's physical-quantity type; unparseable/missing ⇒ None (name hint words as fallback)."
    if not unit_str:
        return None
    import astropy.units as u
    try:
        unit = u.Unit(str(unit_str).strip(), parse_strict='silent')
    except Exception:
        return None
    if unit is None or unit == u.dimensionless_unscaled:
        return None
    try:
        ptype = unit.physical_type
    except Exception:
        return None
    if ptype == 'length':
        return 'lam'
    if ptype in ('spectral flux density', 'spectral flux density wav'):
        return 'flux'
    return None


def _lam_to_angstrom(values, unit_str, what='Wavelength column'):
    'λ → Å: always through astropy.units (forbidden line 5); unparseable/not a length dimension ⇒ E-14.'
    import astropy.units as u
    try:
        unit = u.Unit(str(unit_str).strip())
    except Exception:
        raise SpecLoadError('E-14',
                            f"{what} unit {unit_str!r} cannot be parsed; it will not be guessed as Å",
                            reason='bad_wavelength_unit')
    if not unit.is_equivalent(u.angstrom):
        raise SpecLoadError('E-14',
                            f"{what} unit {unit_str!r} is not a length dimension; it will not be guessed as Å",
                            reason='bad_wavelength_unit')
    try:
        out = unit.to(u.angstrom, list(values))
    except Exception as exc:
        raise SpecLoadError('E-14',
                            f"{what} unit {unit_str!r} → Å conversion failed: {exc}",
                            reason='bad_wavelength_unit')
    return [float(x) for x in out]


def _resolve_columns(colnames, units, col_lambda=None, col_flux=None, col_err=None):
    "Unique determination of the λ/flux/error columns (F-76: when unidentifiable ⇒ E-14 naming the columns, no guessing). col_* are the user's explicit specifications (the escape hatch of E-14); units: colname → TUNIT/col.unit strings. Returns (lam_name, flux_name, err_name_or_None)."
    avail = ', '.join(colnames)
    if col_lambda is not None:
        if col_lambda not in colnames:
            raise SpecLoadError('E-14',
                                f"The specified wavelength column {col_lambda!r} does not exist; available columns: {avail}",
                                reason='missing_column', details={'columns': colnames})
    if col_flux is not None:
        if col_flux not in colnames:
            raise SpecLoadError('E-14',
                                f"The specified flux column {col_flux!r} does not exist; available columns: {avail}",
                                reason='missing_column', details={'columns': colnames})
    if col_err is not None:
        if col_err not in colnames:
            raise SpecLoadError('E-14',
                                f"The specified uncertainty column {col_err!r} does not exist; available columns: {avail}",
                                reason='missing_column', details={'columns': colnames})

    lam_c, flux_c, err_c = [], [], []
    for name in colnames:
        role = _col_role(name)
        if role is None:
            role = _unit_role(units.get(name))
        {'lam': lam_c, 'flux': flux_c, 'err': err_c}.get(role, []).append(name)

    def _pick(cands, what, param, explicit):
        if explicit is not None:
            return explicit
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            raise SpecLoadError(
                'E-14',
                f"{what} has multiple candidates ({', '.join(cands)}); please specify {param}; available columns: {avail}",
                reason='ambiguous_columns', details={'columns': cands})
        raise SpecLoadError('E-14',
                            f"Cannot identify the {what}; available columns: {avail}",
                            reason='missing_column', details={'columns': colnames})

    lam_name = _pick(lam_c, 'Wavelength column', 'col_lambda', col_lambda)
    flux_name = _pick(flux_c, 'Flux column', 'col_flux', col_flux)
    # The error column may be absent (2 columns); multiple candidates still refuse (no guessing); a name that coincides with the flux column excludes itself
    err_c = [c for c in err_c if c not in (lam_name, flux_name)]
    if col_err is not None:
        err_name = col_err
    elif len(err_c) == 1:
        err_name = err_c[0]
    elif len(err_c) > 1:
        raise SpecLoadError('E-14',
                            f"The uncertainty column has multiple candidates ({', '.join(err_c)}); please specify col_err; available columns: {avail}",
                            reason='ambiguous_columns', details={'columns': err_c})
    else:
        err_name = None
    return lam_name, flux_name, err_name


def _headers_from_mapping(pairs):
    "FITS header / ECSV meta → the text path's same-set header-key dict (keys lowercased, scalars only)."
    out = {}
    for k, v in pairs:
        if k in (None, '', 'COMMENT', 'HISTORY'):
            continue
        if isinstance(v, (str, int, float, bool)):
            out[str(k).strip().lower()] = v
    for alias, canonical in _HEADER_ALIASES.items():
        if alias in out and canonical not in out:
            out[canonical] = out[alias]
    return out


def load_upload_fits(data, lambda_frame=None, source='upload', hdu=None,
                     col_lambda=None, col_flux=None, col_err=None):
    "FITS upload → LoadedSpectrum (P2+, F-76; parsing acceptance T-81). Two forms: ① tabular HDU (BINTABLE/TABLE) — column names/TUNIT identify the λ/flux/error columns, λ converted to Å from TUNIT via astropy.units; ② 1-D spectrum ImageHDU — a linear WCS (CTYPE1 wavelength type + CRVAL1/CRPIX1/CDELT1|CD1_1 + CUNIT1) generates the wavelength axis, λ converted to Å from CUNIT1; non-linear (LOG) or missing WCS ⇒ E-14. Multiple extensions / multiple columns / WCS not uniquely determinable ⇒ E-14 naming the extension and columns (hdu/col_lambda/col_flux/col_err are the user-specified escape hatches). Header-key mapping aligns with the text path's header-key set. Nothing written to disk: astropy reads the in-memory BytesIO only (memmap=False), RO-5."
    if source not in ('upload', 'paste'):
        raise ValueError(f"source can only be 'upload'/'paste', got {source!r}")
    _load_upload_content(data, what='FITS uploaded file')
    headers, rows = _parse_fits(data, hdu=hdu, col_lambda=col_lambda,
                                col_flux=col_flux, col_err=col_err)
    warnings, stats = [], _new_stats()
    return _finalize_upload(rows, headers, stats, warnings,
                            lambda_frame=lambda_frame, source=source,
                            u_wavelength='angstrom')


def load_upload_ecsv(text, lambda_frame=None, source='upload'):
    'ECSV upload → LoadedSpectrum (P2+, F-76; parsing acceptance T-81). ECSV is ASCII text (YAML header + delimited data), read via astropy.table.Table.read; the λ unit comes from the column unit (converted to Å via astropy.units), header keys from the YAML meta. The criteria are the same set as the FITS tabular form (_resolve_columns).'
    if source not in ('upload', 'paste'):
        raise ValueError(f"source can only be 'upload'/'paste', got {source!r}")
    _load_upload_content(text, what='ECSV uploaded file')
    headers, rows = _parse_ecsv(text)
    warnings, stats = [], _new_stats()
    return _finalize_upload(rows, headers, stats, warnings,
                            lambda_frame=lambda_frame, source=source,
                            u_wavelength='angstrom')


def _parse_fits(data, hdu=None, col_lambda=None, col_flux=None, col_err=None):
    "FITS bytes → (headers, rows); rows' λ already converted to Å."
    from astropy.io import fits
    try:
        hdul = fits.open(io.BytesIO(bytes(data)), memmap=False)
    except Exception as exc:
        raise SpecLoadError('E-14', f"FITS cannot be opened: {exc}", reason='bad_fits')
    try:
        data_hdus = [(i, h) for i, h in enumerate(hdul)
                     if h.data is not None and getattr(h.data, 'size', 0) > 0]
        if not data_hdus:
            raise SpecLoadError('E-14', 'FITS contains no HDU with data',
                                reason='no_data_hdu')
        if hdu is not None:
            hit = None
            for i, h in data_hdus:
                if (isinstance(hdu, int) and i == hdu) or \
                        (isinstance(hdu, str) and h.name.upper() == hdu.strip().upper()):
                    hit = (i, h)
                    break
            if hit is None:
                names = [h.name or str(i) for i, h in data_hdus]
                raise SpecLoadError('E-14',
                                    f"The specified extension {hdu!r} does not exist; extensions with data: {', '.join(names)}",
                                    reason='bad_hdu', details={'hdus': names})
            idx, hduobj = hit
        elif len(data_hdus) > 1:
            names = [h.name or str(i) for i, h in data_hdus]
            raise SpecLoadError('E-14',
                                f"FITS contains {len(data_hdus)} extensions with data ({', '.join(names)}); please specify the hdu parameter, no automatic selection",
                                reason='ambiguous_hdu', details={'hdus': names})
        else:
            idx, hduobj = data_hdus[0]

        header = _headers_from_mapping(
            (c.keyword, c.value) for c in hduobj.header.cards)

        arr = hduobj.data
        if getattr(arr, 'names', None):                      # ① The tabular HDU (FITS_rec)
            return _rows_from_fits_table(
                hduobj, arr, col_lambda=col_lambda, col_flux=col_flux,
                col_err=col_err)
        import numpy as _np
        if isinstance(arr, _np.ndarray) and arr.ndim == 1:   # ② The 1-D spectrum ImageHDU
            return _rows_from_fits_1d(hduobj, arr)
        raise SpecLoadError('E-14',
                            f"FITS data shape not supported (ndim={getattr(arr, 'ndim', '?')}; a table HDU or a 1D spectrum is required)",
                            reason='unsupported_fits_shape')
    finally:
        hdul.close()


def _rows_from_fits_table(hduobj, arr, col_lambda=None, col_flux=None, col_err=None):
    'Tabular HDU → the row array; λ converted to Å from TUNIT via astropy.units.'
    colnames = list(arr.names)
    tunits = {name: (col.unit or None) for name, col in zip(colnames, arr.columns)}
    lam_name, flux_name, err_name = _resolve_columns(
        colnames, tunits, col_lambda=col_lambda, col_flux=col_flux,
        col_err=col_err)
    header = _headers_from_mapping((c.keyword, c.value) for c in hduobj.header.cards)
    u_lam = tunits.get(lam_name)
    if not u_lam:
        raise SpecLoadError('E-14',
                            f"The wavelength column {lam_name} has no TUNIT; not guessed as Å (please specify the wavelength column with col_lambda or add a TUNIT)",
                            reason='bad_wavelength_unit')
    lam = _lam_to_angstrom(arr[lam_name], u_lam, what=f"Wavelength column {lam_name}")
    flux = [float(x) for x in arr[flux_name]]
    if tunits.get(flux_name) and 'flux_unit' not in header:
        header['flux_unit'] = str(tunits[flux_name])
    rows = [[lam[i], flux[i]] for i in range(len(lam))]
    if err_name is not None:
        errs = [float(x) for x in arr[err_name]]
        rows = [rows[i] + [errs[i]] for i in range(len(rows))]
    return header, rows


def _rows_from_fits_1d(hduobj, arr):
    '1-D spectrum ImageHDU → the row array; λ generated from the linear WCS (converted to Å via astropy.units).'
    header = _headers_from_mapping((c.keyword, c.value) for c in hduobj.header.cards)
    ctype = str(header.get('ctype1') or '').upper()
    if not ctype or 'WAVE' not in ctype:
        raise SpecLoadError('E-14',
                            'The 1D-spectrum FITS lacks a wavelength-type WCS (CTYPE1 is not of the WAVE/AWAV class); the wavelength axis cannot be determined; please switch to the table form (wavelength column + TUNIT)',
                            reason='no_lambda_axis')
    if 'LOG' in ctype:
        raise SpecLoadError('E-14',
                            f"The WCS is a logarithmic wavelength axis (CTYPE1={ctype}); the nonlinear axis cannot be linearized uniquely; please switch to the table form (wavelength column + TUNIT)",
                            reason='nonlinear_wcs')
    crval = _to_float(header.get('crval1'))
    if crval is None:
        raise SpecLoadError('E-14', 'WCS lacks CRVAL1; the wavelength axis cannot be determined',
                            reason='no_lambda_axis')
    cdelt = _to_float(header.get('cdelt1'))
    if cdelt is None:
        cdelt = _to_float(header.get('cd1_1'))
    if cdelt is None:
        raise SpecLoadError('E-14', 'WCS lacks CDELT1/CD1_1; the wavelength sampling cannot be determined',
                            reason='no_lambda_axis')
    crpix = _to_float(header.get('crpix1'))
    crpix = 1.0 if crpix is None else crpix
    cunit = header.get('cunit1')
    if not cunit:
        raise SpecLoadError('E-14', 'WCS lacks CUNIT1; the wavelength unit cannot be confirmed; not guessed as Å',
                            reason='bad_wavelength_unit')
    lam = _lam_to_angstrom(
        [crval + (i + 1 - crpix) * cdelt for i in range(arr.size)],
        cunit, what='CUNIT1')
    if header.get('bunit'):
        header['flux_unit'] = header['bunit']
    return header, [[lam[i], float(arr[i])] for i in range(arr.size)]


def _parse_ecsv(text):
    'ECSV text → (headers, rows); λ converted to Å from the column unit.'
    from astropy.table import Table
    try:
        tbl = Table.read(io.BytesIO(text.encode('utf-8')), format='ascii.ecsv')
    except Exception as exc:
        raise SpecLoadError('E-14', f"ECSV cannot be parsed: {exc}", reason='bad_ecsv')
    header = _headers_from_mapping((k, v) for k, v in (tbl.meta or {}).items())
    colnames = tbl.colnames
    units = {name: (str(tbl[name].unit) if tbl[name].unit is not None else None)
             for name in colnames}
    lam_name, flux_name, err_name = _resolve_columns(colnames, units)
    u_lam = units.get(lam_name)
    if not u_lam:
        raise SpecLoadError('E-14',
                            f"The wavelength column {lam_name} has no unit metadata; not guessed as Å",
                            reason='bad_wavelength_unit')
    lam = _lam_to_angstrom(tbl[lam_name].tolist(), u_lam, what=f"Wavelength column {lam_name}")
    flux = [float(x) for x in tbl[flux_name].tolist()]
    if units.get(flux_name):
        header.setdefault('flux_unit', units[flux_name])
    rows = [[lam[i], flux[i]] for i in range(len(lam))]
    if err_name is not None:
        errs = [float(x) for x in tbl[err_name].tolist()]
        rows = [rows[i] + [errs[i]] for i in range(len(rows))]
    return header, rows
