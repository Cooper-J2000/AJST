"Galactic extinction correction (optical bands). Data pipeline (for each light-curve data point, following catadata/galaxy_extinction.py's description): 1. The database's flux_density stores the **raw value**: magnitudes (flux_density_unit=mag) are used directly, while flux densities (mJy/uJy/nJy/Jy/cgs) are first converted to magnitudes via the AB zeropoint: mag = 16.4 - 2.5·log10(f_mJy) 2. If mag_system == 'Vega': AB magnitude = observed magnitude + vega2ab (the filter table) 3. Query the CSFD(2023) dust map for E(B-V), with Av = Rv·E(B-V) (Rv fixed at 3.1), and use the Pei (1992) extinction curve to compute the band's extinction A_λ = Av · P92(λ) 4. Corrected AB magnitude = AB magnitude − A_λ (written into mag_gextcor) 5. Convert the corrected AB magnitude to mJy: flux = 3.631 × 10^(6 - mag/2.5) (written into flux_density_gextcor for downstream features such as afterglow fitting to use uniformly) Error propagation: σ_mag = (2.5/ln10) · σ_flux / flux (adding a constant does not change the magnitude error) σ_flux = (ln10/2.5) · flux · σ_mag Dependencies (installed in the burst_advocate conda environment): astropy, dustmaps(CSFD), dust_extinction(P92). Before first use, the CSFD dust map needs dustmaps.csfd.fetch() (already done on this machine)."
import math

from sqlalchemy import select, or_

RV = 3.1                # The Milky Way's mean Rv, fixed at 3.1
LN10 = math.log(10)

# The flux unit → mJy conversion factor
FLUX_UNIT_TO_MJY = {
    'mjy': 1.0, 'ujy': 1e-3, 'njy': 1e-6, 'jy': 1e3,
    'cgs': 1e26, 'erg/cm2/s/hz': 1e26, 'cgs(erg/cm2/s/hz)': 1e26,
}
MAG_UNITS = ('mag', 'magnitude')

# Lazily loaded heavy dependencies
_csfd_query = None
_p92_model = None
_import_error = None


def _load():
    'Lazily load astropy / dustmaps / dust_extinction (only on first call)'
    global _csfd_query, _p92_model, _import_error
    if _csfd_query is not None or _import_error is not None:
        return _import_error is None
    try:
        from dustmaps.csfd import CSFDQuery
        from dust_extinction.shapes import P92
        _csfd_query = CSFDQuery()
        _p92_model = P92()
        return True
    except Exception as e:  # Missing packages / dust map not downloaded
        _import_error = str(e)
        _csfd_query = None
        return False


def status():
    'Return feature availability and description (for the API status query)'
    ok = _load()
    return {
        'available': ok,
        'error': None if ok else _import_error,
        'dust_map': 'CSFD (Liu et al. 2023)',
        'extinction_law': 'Pei (1992), Rv=3.1',
    }


# The E(B-V) in-process cache: the CSFD dust map is static data, so the same coordinates (bucketed at ~11 arcmin precision)
# need only one lookup for the whole catalog; shared by batch extinction correction and host statistics
_ebv_cache = {}


def get_ebv(ra, dec):
    'Query the CSFD dust map, return E(B-V) (mag); results cached by coordinates'
    key = (round(float(ra), 4), round(float(dec), 4))
    if key not in _ebv_cache:
        from astropy.coordinates import SkyCoord
        import astropy.units as u
        _load()
        coords = SkyCoord(ra, dec, unit=(u.deg, u.deg), frame='icrs')
        _ebv_cache[key] = float(_csfd_query(coords))
    return _ebv_cache[key]


# The extinction coefficient k_λ = A_λ/E(B-V) = Rv·P92(λ)
# P92 is only defined for 1/λ ∈ x_range (default [0.001, 1000] µm⁻¹, i.e. 10 Å – 1e7 Å);
# for out-of-domain bands (radio/X-ray) dust extinction is negligible and the coefficient is 0 (= no correction applied).
_coeff_cache = {}


def p92_wavelength_range():
    "P92 valid wavelength range (Å, endpoints included), converted from the model's x_range (µm⁻¹)."
    lo, hi = getattr(_p92_model, 'x_range', (0.001, 1000.0))
    return 1.0e4 / float(hi), 1.0e4 / float(lo)


def dust_coeff(wavelength_a):
    'Galactic dust extinction coefficient k = A_λ/E(B-V) (mag). Inside the P92 domain → Rv·P92(λ); outside it (radio/X-ray) → 0.0 (dust extinction negligible, i.e. no correction applied); missing/invalid wavelength → None (the caller should skip). Cached by wavelength (P92 numerical evaluation costs about 0.4 ms per call, while a full-coverage filter has only a few dozen wavelengths).'
    import astropy.units as u
    try:
        wl = float(wavelength_a)
    except (TypeError, ValueError):
        return None
    if not (wl > 0):
        return None
    key = round(wl, 6)
    if key not in _coeff_cache:
        lo, hi = p92_wavelength_range()
        if not (lo <= wl <= hi):
            _coeff_cache[key] = 0.0        # Out of domain: dust extinction negligible, no correction
        else:
            if _p92_model is None and not _load():
                return None                # Dependencies unavailable: do not cache, retry when computable
            _coeff_cache[key] = float(RV * _p92_model(wl * u.Angstrom))
    return _coeff_cache[key]


def compute_alambda(ebv, wavelength_a=None, coeff=None):
    'Extinction amount A_λ = k·E(B-V). k prefers the persisted filters.gext_coeff (avoiding P92 evaluation), otherwise computed on the fly from the wavelength (dust_coeff); when both yield None, return None (this point cannot be corrected).'
    if coeff is None:
        coeff = dust_coeff(wavelength_a)
    if coeff is None:
        return None
    return float(coeff) * float(ebv)


# The filter metadata's in-process cache
# correct_host_phot and other hot paths used to call sess.query(FilterDef).all() every time, decoding
# 129 rows of transmission JSONB (measured 76 ms per call, repeated 299 times in host statistics ≈ 31.8 s);
# this takes only the needed 4 columns with an in-process cache (with TTL, as a fallback for CLI/scripts changing the database).
_filter_meta_cache = None       # (timestamp, {band: {...}})
_FILTER_META_TTL = 60.0         # seconds


def filter_meta(sess, refresh=False):
    "{band: {'wavelength','vega2ab','gext_coeff'}} (only the needed columns; in-process cache)."
    global _filter_meta_cache
    import time as _time
    now = _time.time()
    if (refresh or _filter_meta_cache is None
            or now - _filter_meta_cache[0] > _FILTER_META_TTL):
        from models import FilterDef
        _filter_meta_cache = (now, {
            r.id: {'wavelength': r.wavelength, 'vega2ab': r.vega2ab,
                   'gext_coeff': r.gext_coeff}
            for r in sess.execute(
                select(FilterDef.id, FilterDef.wavelength,
                       FilterDef.vega2ab, FilterDef.gext_coeff)).all()
        })
    return _filter_meta_cache[1]


def invalidate_filter_meta():
    'Call after filter definitions (wavelength/Vega2AB/coefficients) change, to invalidate the in-process cache.'
    global _filter_meta_cache
    _filter_meta_cache = None


def refresh_ebv(row):
    'Refresh row.gext_ebv (E(B-V) cache) after coordinates are created/changed. No coordinates → set None; dust-map dependencies unavailable → keep the old value (never write bad data). Only assigns, does not commit; the caller is responsible.'
    ra = getattr(row, 'ra', None)
    dec = getattr(row, 'dec', None)
    if ra is None or dec is None:
        row.gext_ebv = None
        return None
    if not _load():
        return row.gext_ebv
    row.gext_ebv = get_ebv(ra, dec)
    return row.gext_ebv


# The optical/UV/IR wavelength window (Å): excludes radio and X-ray bands not covered by the P92 curve
OPTICAL_WL_MIN_A = 1000.0
OPTICAL_WL_MAX_A = 1.0e7


def _optical_alambda(wavelength, ebv, coeff=None):
    'Unified optical-window check + A_λ computation: missing/invalid wavelength or outside the optical window (1000 Å–1e7 Å) → return None; otherwise return A_λ (preferring the persisted filters.gext_coeff, avoiding P92 evaluation).'
    try:
        wl = float(wavelength)
    except (TypeError, ValueError):
        return None
    if wl <= 0 or not (OPTICAL_WL_MIN_A <= wl <= OPTICAL_WL_MAX_A):
        return None
    try:
        return compute_alambda(ebv, wl, coeff=coeff)
    except ValueError:
        return None


# Single-point correction

def obs_mag(lc):
    'Derive observed magnitude and error from the raw data. Magnitude data (mag/magnitude) → use the original value directly (the original magnitude system is recorded in mag_system). Flux data (mJy/uJy/nJy/Jy/cgs) → convert via the AB zeropoint: mag = 16.4 - 2.5·log10(f_mJy). Returns (mag, mag_err); returns None when unprocessable (unknown unit / non-positive flux).'
    if lc.flux_density is None:
        return None
    unit = (lc.flux_density_unit or '').lower().strip()
    if unit in MAG_UNITS:
        mag_err = lc.flux_density_err if lc.flux_density_err and lc.flux_density_err > 0 else None
        return lc.flux_density, mag_err
    factor = FLUX_UNIT_TO_MJY.get(unit)
    if factor is None:
        return None
    flux_mjy = lc.flux_density * factor
    if flux_mjy <= 0:
        return None
    mag = 16.4 - 2.5 * math.log10(flux_mjy)
    mag_err = None
    if lc.flux_density_err is not None and lc.flux_density_err > 0:
        mag_err = (2.5 / LN10) * lc.flux_density_err / lc.flux_density
    return mag, mag_err


def correct_point(lc, alambda, vega2ab=0.0):
    "Correct a single Lightcurve row and write back the derived columns (no commit). Returns True; returns False when data are insufficient/units unsupported. Writes only the derived columns (gext_Alambda / mag_gextcor* / flux_density_gextcor*), never touches gext_corr — that column only marks whether the ingested authoritative value is already corrected (maintainer ruling 2026-11-06): for n rows the engine's correction products are reflected by the presence of derived columns, and the flag stays n."
    om = obs_mag(lc)
    if om is None:
        return False
    mag_obs, mag_err = om
    # Vega → AB
    mag_ab = mag_obs + (vega2ab or 0.0) if (lc.mag_system or '').strip().lower() == 'vega' else mag_obs
    # Subtract the extinction amount
    mag_corr = mag_ab - alambda
    # Convert to mJy (the unified post-correction flux column)
    flux_corr = 3.631 * 10 ** (6 - mag_corr / 2.5)
    flux_corr_err = (LN10 / 2.5) * flux_corr * mag_err if mag_err is not None else None

    lc.gext_Alambda = alambda
    lc.mag_gextcor = mag_corr
    lc.mag_gextcor_err = mag_err
    lc.flux_density_gextcor = flux_corr
    lc.flux_density_gextcor_err = flux_corr_err
    lc.flux_density_gextcor_unit = 'mJy'
    return True


def clear_point(lc):
    "Clear a single point's correction products (no commit); gext_corr is left untouched."
    lc.gext_Alambda = None
    lc.mag_gextcor = None
    lc.mag_gextcor_err = None
    lc.flux_density_gextcor = None
    lc.flux_density_gextcor_err = None
    lc.flux_density_gextcor_unit = None


# Batch execution

def run(sess, transient_id=None, lightcurve_id=None):
    'Run Galactic extinction correction (the first-pass/recompute entry point triggered explicitly by the user). transient_id=None and lightcurve_id=None → all sources; transient_id given → all data points of that source; lightcurve_id given → a single data point. Only rows with gext_corr not true are processed (ingested authoritative value not corrected); n rows that already have correction products are recomputed and overwritten (maintainer ruling) with gext_corr kept n; rows with gext_corr=y (authoritative value already corrected) are always skipped. Returns a statistics dict (the caller commits).'
    from models import Transient, Lightcurve

    if not _load():
        return {'ok': False, 'error': f"Extinction computation dependencies unavailable: {_import_error}"}

    # Filter metadata (in-process cache, taking only id/wavelength/vega2ab/gext_coeff)
    filters = filter_meta(sess)

    q = sess.query(Lightcurve)
    if lightcurve_id is not None:
        q = q.filter(Lightcurve.id == lightcurve_id)
    elif transient_id is not None:
        q = q.filter(Lightcurve.transient_id == transient_id)
    rows = q.all()

    stats = {
        'ok': True,
        'total': len(rows),
        'corrected': 0,
        'skipped_already_corrected': 0,
        'skipped_no_coords': 0,
        'skipped_band': 0,
        'skipped_not_optical': 0,
        'skipped_flux': 0,
    }
    ebv_cache = {}   # transient_id → E(B-V)
    alam_cache = {}  # (transient_id, band) → A_λ

    # Prefetch the involved sources' coordinates and cached E(B-V) in one shot (only the needed columns, avoiding per-row queries)
    t_map = {r.id: r for r in sess.execute(
        select(Transient.id, Transient.ra, Transient.dec, Transient.gext_ebv)
        .where(Transient.id.in_({lc.transient_id for lc in rows}))).all()}

    for lc in rows:
        t = t_map.get(lc.transient_id)
        if t is None or t.ra is None or t.dec is None:
            stats['skipped_no_coords'] += 1
            continue
        if lc.gext_corr:
            # Rows whose ingested authoritative value is already corrected (the original/source was corrected): this catalog never computes corrections for them
            stats['skipped_already_corrected'] += 1
            continue
        meta = filters.get(lc.band)
        if meta is None or not meta['wavelength'] or meta['wavelength'] <= 0:
            stats['skipped_band'] += 1
            continue
        if obs_mag(lc) is None:
            stats['skipped_flux'] += 1
            continue

        key = (lc.transient_id, lc.band)
        if key not in alam_cache:
            if lc.transient_id not in ebv_cache:
                ebv_cache[lc.transient_id] = (t.gext_ebv if t.gext_ebv is not None
                                              else get_ebv(t.ra, t.dec))
            alam_cache[key] = _optical_alambda(meta['wavelength'],
                                               ebv_cache[lc.transient_id],
                                               coeff=meta['gext_coeff'])
        if alam_cache[key] is None:
            stats['skipped_not_optical'] += 1
            continue

        if correct_point(lc, alam_cache[key], meta['vega2ab']):
            stats['corrected'] += 1
        else:
            stats['skipped_flux'] += 1

    if transient_id is not None and transient_id in ebv_cache:
        stats['ebv'] = ebv_cache[transient_id]
    return stats


# Host-galaxy photometry correction (computes without writing)

def correct_host_phot(sess, ra, dec, phot_rows, ebv=None):
    "Galactic extinction correction computation for host-galaxy photometry rows (computes without writing). phot_rows: the JSONB rows of host_galaxies.photometry [{band, mag, gext_corr, ...}]. The correction direction matches the light-curve points: corrected magnitude = mag − A_λ (brighter; A_λ is additive in magnitudes and commutes with the Vega→AB / ST→flux conversions, so it is subtracted directly in the original magnitude system). ebv: the caller's pre-fetched E(B-V) (e.g. the row's gext_ebv cache); when None, queried from the CSFD dust map by (ra, dec). A_λ uses the persisted filters.gext_coeff (0 for out-of-domain bands such as radio), so with ebv + coefficients in hand this function no longer needs the dust-map/P92 dependencies. Returns {'ok', 'error', 'ebv', 'rows'}; rows is aligned with the input at equal length, each item: applied — True means the row was marked uncorrected (gext_corr not true) and the correction computed successfully. A_lambda — the band's Galactic extinction amount (mag; 0 for out-of-domain bands such as radio). mag_corr — the corrected magnitude (float(mag) − A_λ). reason — why it was not corrected (already_corrected / bad_mag / band_no_wavelength / not_optical (the wavelength falls outside the optical window or the P92 evaluation failed) / not_dict). With no coordinates or dependencies unavailable (the dust map missing etc.), ok=False overall, and the caller should fall back to the raw values with a note."
    def _fail(msg):
        return {'ok': False, 'error': msg, 'ebv': None,
                'rows': [{'applied': False, 'A_lambda': None, 'mag_corr': None,
                          'reason': 'unavailable'} for _ in (phot_rows or [])]}

    filters = filter_meta(sess)
    if ebv is None:
        if ra is None or dec is None:
            return _fail('Missing host/source coordinates; cannot query the dust map')
        if not _load():
            return _fail(f"Extinction computation dependencies unavailable: {_import_error}")
        ebv = get_ebv(ra, dec)

    alam_cache = {}   # band → A_λ
    rows = []
    for p in phot_rows or []:
        item = {'applied': False, 'A_lambda': None, 'mag_corr': None, 'reason': None}
        rows.append(item)
        if not isinstance(p, dict):
            item['reason'] = 'not_dict'
            continue
        if p.get('gext_corr', False):
            item['reason'] = 'already_corrected'   # Already-corrected data used as-is
            continue
        band = p.get('band')
        try:
            mag = float(p.get('mag'))
        except (TypeError, ValueError):
            item['reason'] = 'bad_mag'
            continue
        meta = filters.get(band)
        if meta is None or not meta['wavelength'] or meta['wavelength'] <= 0:
            item['reason'] = 'band_no_wavelength'
            continue
        if band not in alam_cache:
            alm = _optical_alambda(meta['wavelength'], ebv, coeff=meta['gext_coeff'])
            if alm is None and meta['gext_coeff'] is None \
                    and not _load():
                item['reason'] = 'unavailable'
                continue
            alam_cache[band] = alm
        if alam_cache[band] is None:
            item['reason'] = 'not_optical'
            continue
        item['A_lambda'] = alam_cache[band]
        item['mag_corr'] = mag - alam_cache[band]
        item['applied'] = True
    return {'ok': True, 'error': None, 'ebv': ebv, 'rows': rows}


# Automatic recompute on data changes (for other routes to call)

def recompute_point(sess, lc):
    'Called after a single data point changes: recompute only when the row is "gext_corr not true (ingested authoritative value not corrected) and already has correction products (computed before)"; if the conditions no longer hold (no coordinates/unsupported band/invalid flux), clear the correction products (clear_point, flag untouched). Rows with gext_corr=y (authoritative value already corrected) and n rows this catalog has never computed are both left untouched — the first pass is only triggered by the user explicitly clicking /api/extinction/run. The caller commits.'
    if lc.gext_corr or (lc.flux_density_gextcor is None
                        and lc.mag_gextcor is None):
        return
    from models import Transient, FilterDef
    t = sess.query(Transient).filter(Transient.id == lc.transient_id).first()
    filt = sess.query(FilterDef).filter(FilterDef.id == lc.band).first()
    if (t is None or t.ra is None or t.dec is None
            or obs_mag(lc) is None):
        clear_point(lc)
        return
    if not _load():
        return  # Old values kept when dependencies are unavailable, never corrupting data
    ebv = t.gext_ebv if t.gext_ebv is not None else get_ebv(t.ra, t.dec)
    alambda = _optical_alambda(filt.wavelength if filt is not None else None, ebv,
                               coeff=(filt.gext_coeff if filt is not None else None))
    if alambda is None:
        clear_point(lc)
        return
    correct_point(lc, alambda, filt.vega2ab)


def recompute_transient(sess, transient_id):
    'After a source\'s coordinates change: recompute that source\'s data points that are "n and already have correction products"; if the coordinates were cleared, clear the products.'
    from models import Transient, Lightcurve
    rows = sess.query(Lightcurve).filter(
        Lightcurve.transient_id == transient_id,
        Lightcurve.gext_corr.isnot(True),
        or_(Lightcurve.mag_gextcor.isnot(None),
            Lightcurve.flux_density_gextcor.isnot(None)),
    ).all()
    if not rows:
        return
    t = sess.query(Transient).filter(Transient.id == transient_id).first()
    if t is None or t.ra is None or t.dec is None:
        for lc in rows:
            clear_point(lc)
        return
    if not _load():
        return
    filters = filter_meta(sess)
    ebv = t.gext_ebv if t.gext_ebv is not None else get_ebv(t.ra, t.dec)
    alam_cache = {}
    for lc in rows:
        meta = filters.get(lc.band)
        if meta is None or obs_mag(lc) is None:
            clear_point(lc)
            continue
        if lc.band not in alam_cache:
            alam_cache[lc.band] = _optical_alambda(meta['wavelength'], ebv,
                                                   coeff=meta['gext_coeff'])
        if alam_cache[lc.band] is None:
            clear_point(lc)
            continue
        correct_point(lc, alam_cache[lc.band], meta['vega2ab'])


def recompute_band(sess, band):
    'After filter definitions (wavelength/Vega2AB) change: recompute that band\'s data points that are "n and already have correction products".'
    from models import Transient, Lightcurve
    rows = sess.query(Lightcurve).filter(
        Lightcurve.band == band,
        Lightcurve.gext_corr.isnot(True),
        or_(Lightcurve.mag_gextcor.isnot(None),
            Lightcurve.flux_density_gextcor.isnot(None)),
    ).all()
    if not rows:
        return
    # Force-refresh the filter metadata (triggered by filter changes, before the change is committed)
    meta = filter_meta(sess, refresh=True).get(band)
    if meta is None or not meta['wavelength'] or meta['wavelength'] <= 0:
        for lc in rows:
            clear_point(lc)
        return
    if not _load():
        return
    ebv_cache = {}
    # Prefetch the involved sources' coordinates and cached E(B-V) in one shot (only the needed columns, avoiding per-row queries)
    t_map = {r.id: r for r in sess.execute(
        select(Transient.id, Transient.ra, Transient.dec, Transient.gext_ebv)
        .where(Transient.id.in_({lc.transient_id for lc in rows}))).all()}
    for lc in rows:
        if obs_mag(lc) is None:
            clear_point(lc)
            continue
        t = t_map.get(lc.transient_id)
        if t is None or t.ra is None or t.dec is None:
            clear_point(lc)
            continue
        if lc.transient_id not in ebv_cache:
            ebv_cache[lc.transient_id] = (t.gext_ebv if t.gext_ebv is not None
                                          else get_ebv(t.ra, t.dec))
        alambda = _optical_alambda(meta['wavelength'], ebv_cache[lc.transient_id],
                                   coeff=meta['gext_coeff'])
        if alambda is None:
            clear_point(lc)
            continue
        correct_point(lc, alambda, meta['vega2ab'])


# Spectrum Galactic extinction correction (a secondary product)

class SpectrumGextError(ValueError):
    'Business errors of spectrum Galactic extinction correction (already-corrected spectrum / no coordinates / dependencies unavailable / data unavailable)'


def correct_spectrum(sess, spectrum_row):
    "Generate a Galactic-extinction-corrected spectrum for one original spectrum (a secondary product attached to the parent spectrum, idempotent and recomputable/overwritable). The correction convention matches the photometric points: CSFD dust map E(B-V) + the Pei(1992) curve + Rv=3.1; wavelengths are first unified to vacuum (converted when wavelength_type is 'air'/NULL, treated as air; 'vacuum' not converted; wavconvert), then corrected point by point on observer-frame vacuum wavelengths: f_corr = f_obs × 10^(+0.4·A_λ) (a multiplicative factor for f_λ/f_ν/normalized flux alike; the wavelength column keeps the parent's original values unchanged, with the error column multiplied by the same factor). The child file <parent filename>_gextcor.json copies the parent's structure, replacing only data and adding the gext_corr/parent_filename/gext_ebv/gext_rv/gext_at fields; the DB child row's parent_id points at the parent row, idempotently overwriting. spectrum_row: the parent (original) Spectrum ORM row; the caller commits. Returns {'child_row', 'warnings', 'ebv'}. Business errors raise SpectrumGextError; a missing file raises FileNotFoundError."
    import json, os
    from datetime import datetime, timezone
    import astropy.units as u
    from models import Transient, Spectrum
    import wavconvert

    if spectrum_row.parent_id is not None:
        raise SpectrumGextError('This spectrum is already a Galactic-extinction-corrected spectrum and cannot be corrected again (please run the correction on its original spectrum)')
    if not _load():
        raise SpectrumGextError(f"Extinction computation dependencies unavailable: {_import_error}")

    t = sess.query(Transient).filter(Transient.id == spectrum_row.transient_id).first()
    if t is None or t.ra is None or t.dec is None:
        raise SpectrumGextError('This transient is missing coordinates (RA/Dec); cannot query the dust map')
    ebv = get_ebv(t.ra, t.dec)

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parent_abs = os.path.normpath(os.path.join(project_root, spectrum_row.file_path))
    if not os.path.exists(parent_abs):
        raise FileNotFoundError(f"Spectrum file missing: {spectrum_row.file_path}")
    with open(parent_abs) as f:
        payload = json.load(f)
    obj_name, obj = next(iter(payload.items()))
    sp = obj.get('spectra', obj) if isinstance(obj, dict) else None
    if not isinstance(sp, dict) or 'data' not in sp:
        raise SpectrumGextError('The spectrum file is missing the spectra.data field')

    # Legacy file values may be strings; floatify uniformly
    points = []
    for d in sp['data']:
        try:
            row = [float(d[0]), float(d[1])]
            if len(d) > 2 and d[2] not in (None, ''):
                row.append(float(d[2]))
            points.append(row)
        except (TypeError, ValueError, IndexError):
            continue
    if not points:
        raise SpectrumGextError('The spectrum has no usable data points')

    wavs = [p[0] for p in points]
    # Convert to vacuum wavelength before entering P92: 'air'/unlabeled(NULL) are treated as air wavelengths and converted;
    # 'vacuum' as-is; sub-spectrum wavelength columns still store the parent's original values (the read path converts under the same convention)
    wavs_vac, _ = wavconvert.to_vacuum_wavelengths(
        wavs, spectrum_row.wavelength_type, sp.get('u_wavelengths'))
    # P92().extinguish(x, Av) returns the surviving flux fraction 10^(-0.4·A_λ)
    try:
        factors = _p92_model.extinguish(u.Quantity(wavs_vac, u.Angstrom), Av=RV * ebv)
    except ValueError:
        raise SpectrumGextError(
            f"The spectrum wavelength range ({min(wavs):.4g}–{max(wavs):.4g} Å) is outside the valid range of the P92 extinction law (10 Å–1 mm); Galactic extinction correction cannot be performed")
    corrected = []
    for p, fac in zip(points, factors):
        row = [p[0], p[1] / fac]
        if len(p) > 2:
            row.append(p[2] / fac)
        corrected.append(row)

    warnings = []
    uf = (sp.get('u_fluxes') or '').lower()
    if 'normalized' in uf or 'uncalibrated' in uf:
        warnings.append('The flux of this spectrum is normalized/uncalibrated; the correction only changes the spectral shape and does not represent absolute flux calibration')

    parent_fn = spectrum_row.filename
    child_fn = parent_fn + '_gextcor'
    child_rel = spectrum_row.file_path.rsplit('/', 1)[0] + '/' + child_fn + '.json'
    child_abs = os.path.join(os.path.dirname(parent_abs), child_fn + '.json')

    child_payload = json.loads(json.dumps(payload))   # Deep-copy the parent file structure
    cobj = child_payload[obj_name]
    csp = cobj.get('spectra', cobj) if isinstance(cobj, dict) else cobj
    csp['data'] = corrected
    csp['filename'] = child_fn
    csp['gext_corr'] = True
    csp['parent_filename'] = parent_fn
    csp['gext_ebv'] = ebv
    csp['gext_rv'] = str(RV)
    csp['gext_at'] = datetime.now(timezone.utc).isoformat()

    extra = dict(spectrum_row.extra_data or {})
    extra.update({'gext_corr': True, 'gext_ebv': ebv, 'gext_rv': str(RV),
                  'parent_filename': parent_fn, 'n_points': len(corrected),
                  'source': 'gext_correction'})

    child = sess.query(Spectrum).filter(Spectrum.parent_id == spectrum_row.id).first()
    if child is None:
        child = Spectrum(transient_id=spectrum_row.transient_id,
                         parent_id=spectrum_row.id, file_type='json')
        sess.add(child)
    # Metadata follows the parent row (refreshed on idempotent overwrite too)
    child.filename = child_fn
    child.wavelength_min = min(wavs)
    child.wavelength_max = max(wavs)
    child.instrument = spectrum_row.instrument
    child.observation_date = spectrum_row.observation_date
    child.file_path = child_rel
    child.spec_type = spectrum_row.spec_type
    # The sub-spectrum's wavelength column shares the parent's original values and inherits the parent's wavelength type (conversion conventions consistent)
    child.wavelength_type = spectrum_row.wavelength_type
    child.extra_data = extra

    with open(child_abs, 'w') as f:
        json.dump(child_payload, f)
    return {'child_row': child, 'warnings': warnings, 'ebv': ebv}
