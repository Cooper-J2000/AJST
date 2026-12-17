"The fitting job system. - A single-worker thread pool executes serially (MCMC is heavy; queueing suffices). - Job records land in the fitting_results table: model_name = 'vegas_unified:<case>' (historical jobs 'vegas_fs:<jet>-<medium>'), parameters = the best parameters {name: {v, err}}, chi_squared = chi2 (not divided by dof), extra_data = {engine, config, status, error, runtime_s, dof, bic, aic, warnings, files: {h5, corner, lc_model}, created_by}, status ∈ pending | running | done | failed | interrupted. - Product files are stored under backend/fitting_store/<transient_id>/<job_id>/. - Job interruption (2026-09-13): create_job registers a threading.Event in _cancel_events; stop_job sets it and immediately writes the status as interrupted (no further computation, products kept); the worker checks the flag/row status once before starting and again after engine.run returns, and an interrupted job does not write done; the registry entry is popped when the job terminates."
import math
import os
import re
import shutil
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from app import get_session
from models import Transient, Lightcurve, FilterDef, FittingResult
from fitting.engines import get_engine
from fitting.vegas_unified.custom_mcmc import McmcInterrupted

_STORE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           'fitting_store')

# The single-worker serial queue
_pool = ThreadPoolExecutor(max_workers=1)

# The job-interrupt registry: job_id → threading.Event (registered by create_job, popped when the job terminates)
_cancel_events = {}
_cancel_lock = threading.Lock()

# The flux unit → mJy conversion factor (consistent with extinction.py)
_FLUX_UNIT_TO_MJY = {
    'mjy': 1.0, 'ujy': 1e-3, 'njy': 1e-6, 'jy': 1e3,
    'cgs': 1e26, 'erg/cm2/s/hz': 1e26, 'cgs(erg/cm2/s/hz)': 1e26,
    # F_E [erg/cm2/s/keV] = F_nu / h; h = 4.135667696e-18 keV s
    'erg/cm2/s/kev': 4.135667696e8,
}
# Time unit → s
_TIME_UNIT_TO_S = {'s': 1.0, 'min': 60.0, 'hr': 3600.0, 'h': 3600.0,
                   'd': 86400.0, 'day': 86400.0}
_C_AA_PER_S = 2.99792458e18  # The speed of light [Å/s], ν = c / λ(Å)
_LN10 = math.log(10)

# Frequency/energy labels in band names: '4.8GHz' / '250MHz' (radio frequency) or '10keV' (X-ray photon energy) → ν [Hz]
_FREQ_BAND_RE = re.compile(
    r'^\s*(\d+(?:\.\d+)?)\s*(Hz|kHz|MHz|GHz|THz|eV|keV|MeV|GeV)\s*$', re.IGNORECASE)
_FREQ_UNIT_TO_HZ = {'hz': 1.0, 'khz': 1e3, 'mhz': 1e6, 'ghz': 1e9, 'thz': 1e12}
# Photon energy → frequency: ν = E / h (h = 4.135667696e-15 eV·s)
_ENERGY_UNIT_TO_HZ = {'ev': 2.417989242e14, 'kev': 2.417989242e17,
                      'mev': 2.417989242e20, 'gev': 2.417989242e23}


def _parse_freq_band(band):
    "Parse frequency (Hz) from a band name: radio bands are frequency-labeled ('4.8GHz'), X-ray bands are photon-energy-labeled ('10keV', converted via ν = E/h); otherwise return None"
    if not band:
        return None
    m = _FREQ_BAND_RE.match(str(band))
    if not m:
        return None
    unit = m.group(2).lower()
    factor = _ENERGY_UNIT_TO_HZ.get(unit) or _FREQ_UNIT_TO_HZ[unit]
    return float(m.group(1)) * factor


# Data preparation

def prepare_data(transient_id, selection=None):
    "Fetch a source's fitting data from the Lightcurve table. Prefer engine-generated extinction products whenever present (flux_density_gextcor, then mag_gextcor), independently of gext_corr. That flag only declares whether the authoritative input was already corrected; in that case the raw column is used as corrected data. Other raw fluxes are converted to mJy (mag→mJy via the AB zeropoint 16.4; Vega magnitudes first add the Filter table's Vega2AB; mJy/uJy/nJy/Jy/cgs and erg/cm2/s/keV converted per unit). Upper-limit points follow the dataloader convention f=0, err=the upper-limit value; discard excluded; detected points with missing/zero errors skipped. selection (the optional user data selection): {'bands': [band names...], 'tmin': seconds|None, 'tmax': seconds|None, 'band_ranges': {波段: [tmin, tmax]} (fine time ranges, taking priority over the global tmin/tmax), 'exclude_ids': [lightcurve ids...], 't_ref_mjd': the reference epoch MJD|None (default = the source's T0; once set, all times take this epoch as zero, recomputed from the authoritative MJD column: t = (mjd − t_ref_mjd)×86400)}, default = unrestricted. Returns: {z, bands: [{band, nu, t[], f[], ferr[], weights[], is_ul[]}], warnings: [...], n_points}"
    from models import t0_to_mjd
    selection = selection or {}
    sel_bands = set(selection.get('bands') or []) or None
    sel_tmin, sel_tmax = selection.get('tmin'), selection.get('tmax')
    # Per-band fine time ranges: {'R': [tmin, tmax], ...}, with unset bands using the global sel_tmin/sel_tmax
    band_ranges = selection.get('band_ranges') or {}
    sel_excl = set(selection.get('exclude_ids') or [])
    # The custom reference epoch (MJD); default = the source's T0 (i.e. the catalog's cached time column)
    sel_tref = selection.get('t_ref_mjd')
    try:
        sel_tref = float(sel_tref) if sel_tref is not None else None
    except (TypeError, ValueError):
        sel_tref = None
    sess = get_session()
    try:
        t = sess.get(Transient, transient_id)
        if t is None:
            raise ValueError(f"Transient does not exist: {transient_id}")
        if t.redshift is None:
            raise ValueError(f"{transient_id} has no redshift; cannot fit")
        t0_mjd = t0_to_mjd(t.t0)
        if sel_tref is not None and t0_mjd is None:
            raise ValueError(f"{transient_id} has no T0; a custom reference epoch cannot be used")
        filters = {f.id: f for f in sess.query(FilterDef).all()}
        rows = (sess.query(Lightcurve)
                .filter_by(transient_id=transient_id, discard=False)
                .order_by(Lightcurve.time).all())

        warnings = []
        bands = {}  # band -> accumulated dict
        skip_no_filter, skip_bad_t, skip_bad_flux, skip_no_err = set(), 0, 0, 0
        skip_no_vega2ab = set()  # Vega-magnitude bands missing conversion coefficients
        n_gext, n_raw = 0, 0  # Corrected / uncorrected optical point counts
        n_sel_skip = 0        # Points excluded by the user's data selection

        for lc in rows:
            # User data selection: single-point exclusion / bands / time ranges
            if lc.id in sel_excl or (sel_bands is not None and lc.band not in sel_bands):
                n_sel_skip += 1
                continue
            filt = filters.get(lc.band)
            if filt is not None and filt.wavelength:
                nu = _C_AA_PER_S / filt.wavelength
            else:
                # No filters-table definition: try parsing the frequency from the band name (radio '4.8GHz' / X-ray '10keV')
                nu = _parse_freq_band(lc.band)
                if nu is None:
                    skip_no_filter.add(lc.band)
                    continue
            # Time → s, with the model requiring t > 0
            if sel_tref is not None:
                # Custom reference epoch: recomputed from the authoritative MJD column (falling back to T0+time computed on the fly when MJD is missing)
                mjd = lc.mjd
                if mjd is None and t0_mjd is not None and lc.time is not None:
                    mjd = t0_mjd + lc.time / 86400.0
                t_s = (mjd - sel_tref) * 86400.0 if mjd is not None else None
            else:
                factor = _TIME_UNIT_TO_S.get((lc.time_unit or 's').lower())
                t_s = (lc.time * factor
                       if (factor is not None and lc.time is not None) else None)
            if t_s is None or t_s <= 0:
                skip_bad_t += 1
                continue
            # Time ranges: the band's fine range first, otherwise the global range
            bmin, bmax = band_ranges.get(lc.band, (None, None))
            eff_tmin = bmin if bmin is not None else sel_tmin
            eff_tmax = bmax if bmax is not None else sel_tmax
            if (eff_tmin is not None and t_s < eff_tmin) or (eff_tmax is not None and t_s > eff_tmax):
                n_sel_skip += 1
                continue
            # Flux → mJy: engine correction products take precedence regardless of
            # gext_corr; that flag describes the authoritative input, not whether
            # this catalog has computed derived products.
            if lc.flux_density_gextcor is not None:
                f_mjy = lc.flux_density_gextcor
                ferr_mjy = lc.flux_density_gextcor_err
                n_gext += 1
            elif lc.mag_gextcor is not None:
                f_mjy = 10.0 ** ((16.4 - lc.mag_gextcor) / 2.5)
                ferr_mjy = ((_LN10 / 2.5) * f_mjy * lc.mag_gextcor_err
                            if lc.mag_gextcor_err and lc.mag_gextcor_err > 0 else None)
                n_gext += 1
            else:
                conv = _raw_to_mjy(lc, filt, skip_no_vega2ab)
                if conv is None:
                    skip_bad_flux += 1
                    continue
                f_mjy, ferr_mjy = conv
                if lc.gext_corr:
                    n_gext += 1
                else:
                    # Dust correction applies only to the optical/UV/IR window;
                    # radio and X-ray points are usable as-is and must not trigger
                    # a misleading "uncorrected" warning.
                    wavelength = (filt.wavelength if filt is not None else None)
                    if wavelength is None and nu:
                        wavelength = _C_AA_PER_S / nu
                    if wavelength is not None and 1000.0 <= wavelength <= 1.0e7:
                        n_raw += 1

            if lc.upperlimit:
                # Upper-limit points: f=0, err=the upper-limit flux itself
                if f_mjy is None or f_mjy <= 0:
                    skip_bad_flux += 1
                    continue
                f_mjy, ferr_mjy = 0.0, f_mjy
            else:
                if f_mjy is None or f_mjy <= 0:
                    skip_bad_flux += 1
                    continue
                if ferr_mjy is None or ferr_mjy <= 0:
                    skip_no_err += 1
                    continue

            b = bands.setdefault(lc.band, {
                'band': lc.band, 'nu': nu,
                't': [], 'f': [], 'ferr': [], 'weights': [], 'is_ul': []})
            b['t'].append(float(t_s))
            b['f'].append(float(f_mjy))
            b['ferr'].append(float(ferr_mjy))
            b['weights'].append(float(lc.weights if lc.weights is not None else 1.0))
            b['is_ul'].append(bool(lc.upperlimit))

        if skip_no_filter:
            warnings.append(f"No definitions in the filters table; bands skipped: {sorted(skip_no_filter)}")
        if sel_tref is not None:
            warnings.append(f"Time reference epoch: MJD {sel_tref} (t = (MJD − {sel_tref}) × 86400 s; not the source T0)")
        if n_sel_skip:
            parts = []
            if sel_bands is not None:
                parts.append(f"Bands {sorted(sel_bands)}")
            if sel_tmin is not None or sel_tmax is not None:
                parts.append(f"Global time range [{sel_tmin if sel_tmin is not None else '−∞'}, {sel_tmax if sel_tmax is not None else '+∞'}]s")
            if band_ranges:
                rng = ', '.join(f'{b}:[{r[0] if r[0] is not None else "−∞"},{r[1] if r[1] is not None else "+∞"}]'
                                for b, r in sorted(band_ranges.items()))
                parts.append(f"Per-band time ranges {rng}")
            if sel_excl:
                parts.append(f"Single-point exclusions: {len(sel_excl)}")
            warnings.append(f"Data selection ({'，'.join(parts)}): {n_sel_skip} points removed")
        if n_raw:
            warnings.append(
                f"{n_raw} points have not been corrected for Galactic extinction (raw flux is used; {n_gext} points already use Galactic extinction correction values). To correct all of them, please first run \"Galactic extinction correction\" on the detail page.")
        if skip_bad_t:
            warnings.append(f"{skip_bad_t} points have invalid times (t<=0 or unknown time unit); skipped")
        if skip_bad_flux:
            warnings.append(f"{skip_bad_flux} points have invalid flux or unsupported units; skipped")
        if skip_no_vega2ab:
            warnings.append(f"Vega magnitudes but the vega2ab conversion coefficients are missing; bands skipped: {sorted(skip_no_vega2ab)}")
        if skip_no_err:
            warnings.append(f"{skip_no_err} detection points have missing or zero uncertainties; skipped")

        band_list = [b for b in bands.values() if b['t']]
        n_points = sum(len(b['t']) for b in band_list)
        return {'z': float(t.redshift), 'bands': band_list,
                'warnings': warnings, 'n_points': n_points}
    finally:
        sess.close()


def _raw_to_mjy(lc, filt, vega_missing=None):
    'Raw (not Galactic-extinction-corrected) flux_density → (f_mjy, ferr_mjy); returns None if not convertible. vega_missing: an optional set; when a Vega magnitude lacks a vega2ab conversion coefficient, the band name is collected into it (no longer silently treated as AB).'
    unit = (lc.flux_density_unit or '').strip().lower()
    if unit in ('mag', 'magnitude'):
        mag = lc.flux_density
        if mag is None:
            return None
        if (lc.mag_system or '').strip().lower() == 'vega':
            v2ab = getattr(filt, 'vega2ab', None) if filt is not None else None
            if v2ab is None:  # Missing conversion coefficients (filters whose true value is 0.0 convert normally)
                if vega_missing is not None:
                    vega_missing.add(lc.band)
                return None
            mag = mag + v2ab  # Vega → AB
        f_mjy = 10.0 ** ((16.4 - mag) / 2.5)   # AB zeropoint 16.4
        ferr_mjy = None
        if lc.flux_density_err and lc.flux_density_err > 0:
            ferr_mjy = (_LN10 / 2.5) * f_mjy * lc.flux_density_err
        return f_mjy, ferr_mjy
    factor = _FLUX_UNIT_TO_MJY.get(unit)
    if factor is None or lc.flux_density is None:
        return None
    f_mjy = lc.flux_density * factor
    ferr_mjy = lc.flux_density_err * factor if lc.flux_density_err else None
    return f_mjy, ferr_mjy


# Job lifecycle

def job_dir(transient_id, job_id):
    return os.path.join(_STORE_ROOT, str(transient_id), str(job_id))


def _set_status(sess, row, status, **extra):
    'Update extra_data (JSONB needs full reassignment to be tracked)'
    ed = dict(row.extra_data or {})
    ed['status'] = status
    ed.update(extra)
    row.extra_data = ed
    sess.commit()


def create_job(transient_id, engine_name, config, warnings=None, created_by=None):
    'Create the job (pending) and enqueue it, returning the job id. The caller must have completed validation.'
    engine = get_engine(engine_name)
    model_name = engine.model_label(config) or \
        f"{engine_name}:{config.get('jet', 'tophat')}-{config.get('medium', 'ism')}"
    sess = get_session()
    try:
        row = FittingResult(
            transient_id=transient_id,
            model_name=model_name,
            parameters={},
            chi_squared=None,
            extra_data={
                'engine': engine_name,
                'config': config,
                'status': 'pending',
                'error': None,
                'runtime_s': None,
                'dof': None, 'bic': None, 'aic': None,
                'warnings': warnings or [],
                'files': {},
                'created_by': created_by,
            })
        sess.add(row)
        sess.commit()
        job_id = row.id
    finally:
        sess.close()
    with _cancel_lock:
        _cancel_events[job_id] = threading.Event()
    _pool.submit(_run_job, job_id)
    return job_id


def _pop_cancel_event(job_id):
    'Pop the interrupt registry entry after a job terminates'
    with _cancel_lock:
        _cancel_events.pop(job_id, None)


def stop_job(job_id):
    "User interrupt: if the row exists and its status is pending/running → set the interrupt flag and immediately write the status as interrupted (coroutine-style cancellation: the sampling loop exits on its own afterwards, no further computation, product files kept). Returns True if interrupted; returns False if the row does not exist or its status is not pending/running. Rows whose model_name contains no colon (sed_*/pcigale_host and other non-afterglow jobs) are always refused, to avoid mistakenly interrupting other subsystems' jobs. The row's read-modify-write is serialized with a FOR UPDATE row lock, mutually exclusive with the worker's done write (interrupted-then-done overwriting is impossible)."
    with _cancel_lock:
        ev = _cancel_events.get(job_id)
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id, with_for_update=True)
        if row is None:
            return False
        if ':' not in (row.model_name or ''):
            return False  # Non-afterglow fitting jobs (sed_*/pcigale_host), refused
        if (row.extra_data or {}).get('status') not in ('pending', 'running'):
            return False
        if ev is not None:
            ev.set()
        _set_status(sess, row, 'interrupted', error='interrupted by user')
        return True
    finally:
        sess.close()


def _update_status(job_id, status, **extra):
    'Update job status with a fresh session (short-session mode: no connection held during MCMC). Row-lock serialization (mutually exclusive with stop_job), avoiding a race between writing done and writing interrupted.'
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id, with_for_update=True)
        if row is not None:
            _set_status(sess, row, status, **extra)
    finally:
        sess.close()


def _fail_job(job_id, err):
    'Failure write-back: a fresh session writes failed; on failure again, fall back to writing interrupted'
    try:
        _update_status(job_id, 'failed', error=err)
        return
    except Exception:
        pass
    try:
        _update_status(job_id, 'interrupted',
                       error=err + '（failed 状态回写失败，按 interrupted 兜底）')
    except Exception:
        pass  # The database persistently unavailable; only service restart's mark_interrupted can clean up


def _run_job(job_id):
    'worker: pending → running → done/failed/interrupted. Short-session mode: read the configuration then close the session before running; no DB connection held during MCMC (it can last hours; holding it long gets cut by idle timeout/pool recycling, making the final result write fail and the job stuck in running forever); after finishing, open a new session to write results, with a double fallback for failure write-back. Interrupt: check cancel_event once before starting (a pending job may already have been interrupted in the queue); during engine.run the engine responds coroutine-style; after engine.run returns, check the flag and row status once more — if interrupted, do not write done and only merge the existing product files (keeping the interrupted status).'
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id)
        if row is None:
            _pop_cancel_event(job_id)
            return
        ed = dict(row.extra_data or {})
        transient_id = row.transient_id
    finally:
        sess.close()
    with _cancel_lock:
        ev = _cancel_events.get(job_id)
    engine = get_engine(ed.get('engine'))
    workdir = job_dir(transient_id, job_id)
    try:
        if engine is None:
            raise ValueError(f"Unknown engine: {ed.get('engine')}")
        if ev is not None and ev.is_set():
            # Already user-interrupted while queued (stop_job already wrote interrupted; confirmed here as a backstop)
            _update_status(job_id, 'interrupted', error='interrupted by user')
            return
        _update_status(job_id, 'running')
        data = prepare_data(transient_id, (ed.get('config') or {}).get('data_selection'))
        if data['n_points'] == 0:
            raise ValueError('No usable data points.')
        result = engine.run(ed.get('config') or {}, data, workdir, log=None,
                            cancel_event=ev)
        files = {}
        for kind, fname in (('h5', 'chain_record.h5'), ('corner', 'corner.png'),
                            ('lc_model', 'lc_model.json'),
                            ('lc_plot', 'lc_plot.png'),
                            ('lc_ratio', 'lc_ratio_plot.png'),
                            ('metrics', 'metrics.txt')):
            if os.path.exists(os.path.join(workdir, fname)):
                files[kind] = fname
        sess = get_session()
        try:
            # Row-lock serialization: mutually exclusive with stop_job's interrupted write-back,
            # making "interrupted overwritten later by done" impossible
            row = sess.get(FittingResult, job_id, with_for_update=True)
            if row is None:
                return
            # Check for interrupt again after engine.run returns: do not write done, only merge the existing product files
            # into extra_data.files (keeping the interrupted status; the user decides whether to delete the products)
            if (ev is not None and ev.is_set()) or \
                    (row.extra_data or {}).get('status') == 'interrupted':
                ed_now = dict(row.extra_data or {})
                merged = dict(ed_now.get('files') or {})
                merged.update(files)
                ed_now['files'] = merged
                row.extra_data = ed_now
                sess.commit()
                return
            row.parameters = result['params']
            row.chi_squared = result['chi2']
            _set_status(sess, row, 'done',
                        runtime_s=result['runtime_s'],
                        dof=result['dof'], bic=result['bic'], aic=result['aic'],
                        warnings=(data['warnings']
                                  + (result.get('warnings') or [])),
                        files=files, error=None)
        finally:
            sess.close()
    except McmcInterrupted as e:
        # User interrupt: no failure traceback appended; run.log gets a single line
        os.makedirs(workdir, exist_ok=True)
        with open(os.path.join(workdir, 'run.log'), 'a', encoding='utf-8') as lf:
            lf.write('\n===== 任务被用户中断 =====\n')
        _update_status(job_id, 'interrupted', error=str(e) or 'interrupted by user')
    except Exception as e:
        # Failure details also land in run.log
        os.makedirs(workdir, exist_ok=True)
        with open(os.path.join(workdir, 'run.log'), 'a', encoding='utf-8') as lf:
            lf.write('\n===== 任务失败 =====\n' + traceback.format_exc())
        _fail_job(job_id, str(e))
    finally:
        _pop_cancel_event(job_id)


def mark_interrupted():
    'Called at service startup: leftover running/pending afterglow fitting jobs are all marked interrupted. Only afterglow fitting jobs are handled (model_name shaped like engine:..., with a colon); sed_* jobs are handled by sedfit.jobs.mark_interrupted and pcigale host jobs by hostfit.jobs.mark_interrupted (distinguished by model_name, no overstepping).'
    sess = get_session()
    try:
        n = 0
        for row in (sess.query(FittingResult)
                    .filter(FittingResult.model_name.like('%:%')).all()):
            ed = row.extra_data or {}
            if ed.get('status') in ('running', 'pending'):
                ed = dict(ed)
                ed['status'] = 'interrupted'
                ed['error'] = ed.get('error') or 'Service restarted; job interrupted'
                row.extra_data = ed
                n += 1
        if n:
            sess.commit()
        return n
    finally:
        sess.close()


def delete_job(job_id):
    'Delete a job (only done/failed/interrupted afterglow fitting jobs). Rows whose model_name contains no colon (sed_*/pcigale_host etc.) are refused as "job not found", to avoid deleting other subsystems\' jobs and leaving orphan product directories. Returns (ok, message).'
    sess = get_session()
    try:
        row = sess.get(FittingResult, job_id, with_for_update=True)
        if row is None:
            return False, 'Job not found'
        if ':' not in (row.model_name or ''):
            return False, 'Job not found'
        status = (row.extra_data or {}).get('status')
        if status in ('pending', 'running'):
            return False, 'The job is queued/running and cannot be deleted'
        transient_id = row.transient_id
        sess.delete(row)
        sess.commit()
    finally:
        sess.close()
    d = job_dir(transient_id, job_id)
    shutil.rmtree(d, ignore_errors=True)
    parent = os.path.dirname(d)
    try:
        os.rmdir(parent)  # Clean up the source directory too when empty; skip when not
    except OSError:
        pass
    return True, 'Deleted.'
