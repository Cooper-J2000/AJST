"specphot.upload — API-7 (POST /parse)'s thin shell. The parsing core lives entirely in the reader (F-75's text syntax / F-76's FITS and ECSV branches; V-18…V-20, F-79②, and spec_hash share one pipeline across the three formats). This file only does: request-body shape and format-probe dispatch (F-76: magic bytes / ECSV header verdict, no guessing), the format_hint closed-set gate, the computation gate (ST-12: uploads and computation endpoints share ST-1's semaphore), and the LoadedSpectrum → API-7 response-shape assembly. Nothing written to disk, nothing into the database, no spectrum arrays cached (RO-5/ST-12: arrays held only within the request's lifetime). The transport form (a P2+ discretion, registered): FITS is binary ⇒ the request body carries `content_b64` (base64, the standard alphabet, tolerant of embedded newlines/whitespace); ECSV is already ASCII text ⇒ it takes the `text` field like txt. T-81①' cross-format invariant (the three spec_hash strings identical) is unaffected: spec_hash consumes only the normalized numeric arrays."
import base64
import binascii
import re

from flask import jsonify, request


from . import (specphot_bp, SPEC_PHOT_VERSION, _compute_gate, _err,
               _load_error_response)
from .preprocess import errcol_verdict
from .reader import (load_upload_text, load_upload_fits, load_upload_ecsv,
                     SpecLoadError)

_FORMATS = ('txt', 'fits', 'ecsv')     # P2+ opens fits/ecsv (F-76)
_ECSV_MAGIC_RE = re.compile(r'^#\s*%ECSV\b')
_B64_WS_RE = re.compile(r'\s+')


def _detect_text_format(text):
    'Format probing of the text payload: an ECSV header line `# %ECSV` ⇒ ecsv, otherwise txt (F-75 syntax).'
    return 'ecsv' if _ECSV_MAGIC_RE.match(text.lstrip()) else 'txt'


def _decode_fits_payload(body):
    'content_b64 → FITS bytes; missing field/bad base64/non-FITS magic ⇒ the E-14 closed set.'
    b64 = body.get('content_b64')
    if not isinstance(b64, str) or not b64.strip():
        raise SpecLoadError('E-14', "format_hint='fits' requires the content_b64 (base64) field",
                            reason='missing_content_b64')
    try:
        data = base64.b64decode(_B64_WS_RE.sub('', b64), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SpecLoadError('E-14', f"content_b64 is not valid base64: {exc}",
                            reason='bad_base64')
    if not data.startswith(b'SIMPLE'):
        raise SpecLoadError('E-14', 'The decoded content lacks the FITS magic (SIMPLE=); it is not a FITS file',
                            reason='unsupported_format')
    return data


@specphot_bp.route('/parse', methods=['POST'])
def parse():
    if not _compute_gate.acquire(blocking=False):
        return _err('server_busy', 'A computation is already running; please try again later',
                    429, reason='busy', retry_after_s=2)
    try:
        body = request.get_json(force=True, silent=True)
        if not isinstance(body, dict):
            return _err('bad_request_state', 'The request body should be a JSON object',
                        400, reason='upload_unparseable')
        raw_hint = body.get('format_hint')
        if raw_hint is None or (isinstance(raw_hint, str) and not raw_hint.strip()):
            fmt = None                          # Default ⇒ probe the content for the format (F-76)
        else:
            fmt = str(raw_hint).strip().lower()
            if fmt not in _FORMATS:
                return _err('bad_request_state',
                            f"format_hint accepts only {'/'.join(_FORMATS)}; got {fmt!r}",
                            400, reason='upload_format_unsupported')

        try:
            if fmt is None and isinstance(body.get('content_b64'), str) \
                    and body['content_b64'].strip():
                fmt = 'fits'                    # Probing: a base64 payload ⇒ take the FITS path (verified by magic below)
            if fmt == 'fits':
                data = _decode_fits_payload(body)
                detected = 'fits'
            else:
                text = body.get('text')
                if not isinstance(text, str) or not text.strip():
                    # Q-28: an empty string or all comments counts as insufficient columns
                    return _err('bad_request_state', 'text is empty or has no data rows',
                                400, reason='upload_unparseable')
                detected = _detect_text_format(text)
                if fmt is None:
                    fmt = detected              # The probing authority (fits never reaches here)
            if fmt != detected:
                return _err('bad_request_state',
                            f"format_hint={fmt!r} does not match the content detection result {detected!r}",
                            400, reason='upload_format_unsupported')

            source = body.get('source')
            source = source if source in ('upload', 'paste') else 'upload'
            lambda_frame = body.get('lambda_frame')
            lambda_frame = lambda_frame if isinstance(lambda_frame, str) else None
            try:
                if fmt == 'fits':
                    ls = load_upload_fits(
                        data, lambda_frame=lambda_frame, source=source,
                        hdu=body.get('hdu'),
                        col_lambda=body.get('col_lambda'),
                        col_flux=body.get('col_flux'),
                        col_err=body.get('col_err'))
                elif fmt == 'ecsv':
                    ls = load_upload_ecsv(text, lambda_frame=lambda_frame,
                                          source=source)
                else:
                    ls = load_upload_text(text, lambda_frame=lambda_frame,
                                          source=source)
            except SpecLoadError as e:
                return _load_error_response(e)
        except SpecLoadError as e:
            return _load_error_response(e)

        st = ls['read_stats']
        # P1b (V-22/W-37): parsing echoes errcol_verdict immediately ⇒ the frontend U-53's either/or must be
        # given before computation (missing that confirmation ⇒ "Calculate" disabled and listed in the missing-items checklist, IA-16).
        # The verdict uses the raw loaded flux (parse does no extinction; the convention matches F-110①' V-3a domain).
        ev = errcol_verdict(ls['flux_flambda_cgs'], ls['flux_err'])
        return jsonify({
            'ok': True,
            'spec_phot_version': SPEC_PHOT_VERSION,
            'format': fmt,
            'warnings': ls['warnings'],
            'errcol_verdict': ev['verdict'],
            'spec_hash': ls['spec_hash'],
            'n_points': st['n_points'],
            'lam_aa': ls['lam_aa'],
            'flux': ls['flux_flambda_cgs'],
            'flux_err': ls['flux_err'],
            'columns': 3 if st['sigma_method'] == 'column' else 2,
            'flux_unit': ls['meta']['u_fluxes'],
            'flux_unit_assumed': ls['meta']['flux_unit_assumed'],
            'meta': ls['meta'],
            'meta_provenance': ls['meta_provenance'],
            'read_stats': st,
            'flux_median_cgs': ls['flux_median_cgs'],
            'lambda_frame_converted': ls['lambda_frame_converted'],
            'n_below_convert': ls['n_below_convert'],
        })
    finally:
        _compute_gate.release()
