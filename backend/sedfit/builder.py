"M1: the SED builder (pure computation, called synchronously). Flow (design spec §3-M1): 1. Data fetch: skip discard, with frequency parsing following fitting/jobs.py's convention (the filters table's effective wavelength λ→ν=c/λ; off-table parsed from the band name as '4.8GHz'/'10keV'). 2. Flux normalization: with use_gext=True prefer the flux_density_gextcor column (mJy, already extinction-corrected), otherwise _raw_to_mjy (the AB zeropoint 16.4; Vega + vega2ab). 3. Synchronization: mode='window' (default) takes points directly within t_sel±dt without interpolation (the afterglow convention); mode='interp' interpolates each band at t_sel with a hand-written RBF-kernel GP regression (fitting log F in log t; interpolating only within the data's coverage, extrapolation forbidden; bands with <3 points degrade to the nearest point and are flagged). 4. Upper-limit points: 'exclude' (removed by default) / 'include' (kept and flagged is_ul, a one-sided penalty in fitting). 5. The K-correction (optional, when z is available): the power-law approximation, outputting a rest-frame SED copy in points_rest. Time units: t_sel/dt inputs are in days (relative to Transient.t0); internally and on the fitting side, seconds."
import bisect
import math

import numpy as np

from models import Transient, Lightcurve, FilterDef

_C_AA_PER_S = 2.99792458e18  # The speed of light [Å/s]
_DAY_S = 86400.0
_LN10 = math.log(10)


def _fj():
    'Lazily import fitting.jobs (its engine stack depends on the optional VegasAfterglow/emcee; laziness keeps this module usable for the build/epochs synchronous endpoints even in environments without fitting dependencies)'
    from fitting import jobs as fj
    return fj


def _lc_time_days(lc):
    'Lightcurve row → days relative to t0; returns None when time/units invalid'
    factor = _fj()._TIME_UNIT_TO_S.get((lc.time_unit or 's').lower())
    if factor is None or lc.time is None:
        return None
    return lc.time * factor / _DAY_S


def _flux_mjy(lc, filt, use_gext, vega_missing):
    'A single point → (f_mjy, ferr_mjy, gext_used); returns (None, None, False) when not convertible'
    if use_gext and lc.gext_corr and lc.flux_density_gextcor is not None:
        unit = (lc.flux_density_gextcor_unit or 'mjy').strip().lower()
        factor = _fj()._FLUX_UNIT_TO_MJY.get(unit, 1.0)
        ferr = lc.flux_density_gextcor_err
        return (lc.flux_density_gextcor * factor,
                ferr * factor if ferr else None, True)
    conv = _fj()._raw_to_mjy(lc, filt, vega_missing)
    if conv is None:
        return None, None, False
    return conv[0], conv[1], False


def _gp_predict(ts, fs, ferrs, t0):
    "Hand-written RBF-kernel GP regression: fit log F in log t space, interpolate at t0. Returns (f_mjy, ferr_mjy). The error = GP prediction variance + the fitted photometric noise term. Should only be called within the data's time coverage (extrapolation is forbidden by the caller)."
    import scipy.linalg as sla
    from scipy.optimize import minimize

    x = np.log10(np.asarray(ts, dtype=float))
    y = np.log10(np.asarray(fs, dtype=float))
    ye = np.asarray(ferrs, dtype=float) / (np.asarray(fs, dtype=float) * _LN10)
    # Large-sample bands take at most 60 points near t0 (GP is O(N³); far points contribute nothing to local interpolation)
    if len(x) > 60:
        idx = np.sort(np.argsort(np.abs(x - math.log10(t0)))[:60])
        x, y, ye = x[idx], y[idx], ye[idx]
    x0 = math.log10(t0)

    def _kernel(x1, x2, l, sf):
        d2 = ((x1[:, None] - x2[None, :]) / l) ** 2
        return sf * sf * np.exp(-0.5 * d2)

    def nll(theta):
        l, sf, sn = 10.0 ** theta
        K = _kernel(x, x, l, sf) + np.diag(ye * ye + sn * sn)
        try:
            c, low = sla.cho_factor(K)
        except Exception:
            return np.inf
        logdet = 2.0 * np.sum(np.log(np.diag(c)))
        alpha = sla.cho_solve((c, low), y)
        return 0.5 * y @ alpha + 0.5 * logdet + 0.5 * len(x) * np.log(2 * np.pi)

    theta0 = np.array([math.log10(0.3),
                       math.log10(max(float(np.std(y)), 0.1)),
                       math.log10(max(float(np.median(ye)), 0.01))])
    bounds = [(-2.0, 2.0), (-3.0, 2.0), (-4.0, 1.0)]
    try:
        res = minimize(nll, theta0, method='L-BFGS-B', bounds=bounds)
        theta = res.x if np.isfinite(res.fun) else theta0
    except Exception:
        theta = theta0
    l, sf, sn = 10.0 ** theta
    K = _kernel(x, x, l, sf) + np.diag(ye * ye + sn * sn)
    # cho_factor non-positive-definite fallback: retry with stepwise diagonal jitter; if still ill-conditioned, degrade to the nearest point
    c = low = None
    for jitter in (0.0, 1e-8, 1e-6, 1e-4):
        try:
            c, low = sla.cho_factor(
                K + (jitter * sf * sf) * np.eye(len(x)) if jitter else K)
            break
        except Exception:
            continue
    if c is None:
        # An ill-conditioned covariance matrix (theoretically diag contains noise terms and should be positive definite; a defensive fallback):
        # degrade to the nearest point, with the error from that point's photometric error
        i_near = int(np.argmin(np.abs(x - x0)))
        fs_arr = np.asarray(fs, dtype=float)
        fe_arr = np.asarray(ferrs, dtype=float)
        return float(fs_arr[i_near]), float(fe_arr[i_near])
    alpha = sla.cho_solve((c, low), y)
    kstar = sf * sf * np.exp(-0.5 * ((x - x0) / l) ** 2)
    mu = float(kstar @ alpha)
    var_lat = max(float(sf * sf - kstar @ sla.cho_solve((c, low), kstar)), 1e-10)
    var = var_lat + sn * sn  # The GP variance + the photometric noise level
    f = 10.0 ** mu
    return f, f * _LN10 * math.sqrt(var)


def build_sed(sess, transient_id, t_sel, dt=None, mode='window', bands=None,
              use_gext=True, upperlimits='exclude', k_correct=False,
              z_override=None, k_beta=1.0):
    'Build a single-epoch SED. t_sel/dt in days (relative to t0). Returns a dict: {t_sel, dt, z, z_source, k_corrected, points: [{band, nu_hz, f_mjy, ferr_mjy, is_ul, interp, t_actual_days, wavelength_a, weights}], points_rest: [...] (only when k_correct and z are available), meta: {n_bands, n_points, lambda_min_a, lambda_max_a, has_uv, has_ir, mode, gext_used, warnings}}'
    t_sel = float(t_sel)
    if t_sel <= 0:
        raise ValueError('t_sel must be > 0 (days, relative to t0)')
    if mode not in ('window', 'interp'):
        raise ValueError(f"mode must be 'window' or 'interp', got {mode!r}")
    if upperlimits not in ('exclude', 'include'):
        raise ValueError(f"upperlimits must be 'exclude' or 'include', got {upperlimits!r}")
    if dt is None:
        dt = 0.1 * t_sel
    dt = float(dt)
    if dt <= 0:
        raise ValueError('dt must be > 0 (days)')

    t = sess.get(Transient, transient_id)
    if t is None:
        raise ValueError(f"Transient does not exist: {transient_id}")
    if z_override is not None:
        z, z_source = float(z_override), 'override'
    elif t.redshift:
        z, z_source = float(t.redshift), 'catalog'
    else:
        z, z_source = None, None

    filters = {f.id: f for f in sess.query(FilterDef).all()}
    rows = (sess.query(Lightcurve)
            .filter_by(transient_id=transient_id, discard=False)
            .order_by(Lightcurve.time).all())
    # bands explicitly checks None: an empty list = the user selected no bands (zero bands, an empty SED),
    # semantically different from the default None (unrestricted bands); they must not be conflated by truthiness
    band_sel = set(bands) if bands is not None else None

    warnings_out = []
    if bands is not None and not band_sel:
        warnings_out.append('No bands selected: the SED is empty (0 bands, 0 points)')
    skip_no_filter, skip_bad_t, skip_bad_flux, skip_no_err = set(), 0, 0, 0
    vega_missing = set()
    n_gext = 0
    per_band = {}  # band -> {'nu','wl','det':[...], 'ul':[...]}

    for lc in rows:
        if band_sel is not None and lc.band not in band_sel:
            continue
        filt = filters.get(lc.band)
        if filt is not None and filt.wavelength:
            nu = _C_AA_PER_S / filt.wavelength
            wl_a = float(filt.wavelength)
        else:
            nu = _fj()._parse_freq_band(lc.band)
            if nu is None:
                skip_no_filter.add(lc.band)
                continue
            wl_a = _C_AA_PER_S / nu
        t_days = _lc_time_days(lc)
        if t_days is None or t_days <= 0:
            skip_bad_t += 1
            continue
        f_mjy, ferr_mjy, gext = _flux_mjy(lc, filt, use_gext, vega_missing)
        if f_mjy is None or f_mjy <= 0:
            skip_bad_flux += 1
            continue
        if gext:
            n_gext += 1
        b = per_band.setdefault(lc.band, {'nu': nu, 'wl': wl_a, 'det': [], 'ul': []})
        entry = {'t_days': t_days, 'f_mjy': float(f_mjy),
                 'ferr_mjy': float(ferr_mjy) if ferr_mjy else None,
                 'weights': float(lc.weights if lc.weights is not None else 1.0)}
        if lc.upperlimit:
            b['ul'].append(entry)
        else:
            if not ferr_mjy or ferr_mjy <= 0:
                skip_no_err += 1
                continue
            b['det'].append(entry)

    points = []
    lo, hi = t_sel - dt, t_sel + dt
    for band, b in sorted(per_band.items(), key=lambda kv: kv[1]['nu']):
        # The table is sorted by raw time; with mixed time units t_days is not necessarily ordered, so re-sort uniformly
        b['det'].sort(key=lambda e: e['t_days'])
        b['ul'].sort(key=lambda e: e['t_days'])
        det, ul = b['det'], b['ul']
        common = {'band': band, 'nu_hz': b['nu'], 'wavelength_a': b['wl']}
        if mode == 'window':
            sel = [e for e in det if lo <= e['t_days'] <= hi]
            for e in sel:
                points.append({**common, 'f_mjy': e['f_mjy'],
                               'ferr_mjy': e['ferr_mjy'], 'is_ul': False,
                               'interp': False, 't_actual_days': e['t_days'],
                               'weights': e['weights']})
        else:  # interp
            if (len(det) >= 3
                    and det[0]['t_days'] <= t_sel <= det[-1]['t_days']):
                f, ferr = _gp_predict(
                    [e['t_days'] for e in det], [e['f_mjy'] for e in det],
                    [e['ferr_mjy'] for e in det], t_sel)
                points.append({**common, 'f_mjy': f, 'ferr_mjy': ferr,
                               'is_ul': False, 'interp': True,
                               't_actual_days': t_sel,
                               'weights': 1.0})
            elif det:
                # Fewer than 3 points or t_sel outside coverage: degrade to the nearest point and mark it
                near = min(det, key=lambda e: abs(e['t_days'] - t_sel))
                points.append({**common, 'f_mjy': near['f_mjy'],
                               'ferr_mjy': near['ferr_mjy'], 'is_ul': False,
                               'interp': False, 't_actual_days': near['t_days'],
                               'weights': near['weights']})
                warnings_out.append(
                    f"Band {band} has only {len(det)} points or t_sel is outside the coverage range; falls back to the nearest point (no extrapolation)")
        if upperlimits == 'include':
            for e in ul:
                if lo <= e['t_days'] <= hi:
                    # Upper-limit points: f_mjy is the upper-limit value itself (the fitting side encodes f=0/err=UL)
                    points.append({**common, 'f_mjy': e['f_mjy'],
                                   'ferr_mjy': e['f_mjy'], 'is_ul': True,
                                   'interp': False, 't_actual_days': e['t_days'],
                                   'weights': e['weights']})

    if skip_no_filter:
        warnings_out.append(f"No definitions in the filters table and the band names could not be resolved to frequencies; skipped: {sorted(skip_no_filter)}")
    if skip_bad_t:
        warnings_out.append(f"{skip_bad_t} points have invalid times (t<=0 or unknown time unit); skipped")
    if skip_bad_flux:
        warnings_out.append(f"{skip_bad_flux} points have invalid flux or unsupported units; skipped")
    if skip_no_err:
        warnings_out.append(f"{skip_no_err} detection points have missing or zero uncertainties; skipped")
    if vega_missing:
        warnings_out.append(f"Vega magnitudes but the vega2ab conversion coefficients are missing; bands skipped: {sorted(vega_missing)}")
    if z is None:
        warnings_out.append('No redshift: the host extinction law is not redshifted (observer-frame equivalent values only), the K-correction is unavailable, and the blackbody R/L are uncomputable')

    wls = [p['wavelength_a'] for p in points]
    meta = {
        'n_bands': len({p['band'] for p in points}),
        'n_points': len(points),
        'lambda_min_a': min(wls) if wls else None,
        'lambda_max_a': max(wls) if wls else None,
        'has_uv': any(w < 3000 for w in wls),
        'has_ir': any(w > 1e4 for w in wls),
        'mode': mode,
        'gext_used': bool(use_gext and n_gext > 0),
        'warnings': warnings_out,
    }
    result = {'t_sel': t_sel, 'dt': dt, 'z': z, 'z_source': z_source,
              'k_corrected': False, 'points': points, 'meta': meta}

    if k_correct:
        if z:
            # The power-law-approximate K-correction: ν→(1+z)ν, Fν→Fν·(1+z)^(β−1) (β=k_beta, default 1)
            factor = (1.0 + z) ** (k_beta - 1.0)
            result['points_rest'] = [
                {**p, 'nu_hz': p['nu_hz'] * (1.0 + z),
                 'f_mjy': p['f_mjy'] * factor,
                 'ferr_mjy': p['ferr_mjy'] * factor}
                for p in points]
            result['k_corrected'] = True
            meta['k_beta'] = k_beta
        else:
            warnings_out.append('k_correct=True but no redshift; the K-correction was skipped')
    return result


def suggest_epochs(sess, transient_id, min_bands=3, dt_frac=0.1, max_epochs=20):
    'Scan all photometric points, aggregate within a t±dt_frac·t window, and return epoch suggestions meeting min_bands. Returns [{t_days, n_bands, n_points, bands}], truncated to max_epochs descending by n_points. Overlapping neighboring-window candidates keep only the one with the most points.'
    dt_frac = float(dt_frac)
    if dt_frac <= 0:
        raise ValueError('dt_frac must be > 0')
    rows = (sess.query(Lightcurve)
            .filter_by(transient_id=transient_id, discard=False)
            .order_by(Lightcurve.time).all())
    det_times, all_times = {}, {}  # band -> sorted [t_days]
    for lc in rows:
        t_days = _lc_time_days(lc)
        if t_days is None or t_days <= 0:
            continue
        all_times.setdefault(lc.band, []).append(t_days)
        if not lc.upperlimit:
            det_times.setdefault(lc.band, []).append(t_days)
    for d in (det_times, all_times):
        for band in d:
            d[band] = sorted(d[band])

    candidates = []  # (n_bands, n_points, t_days, bands)
    bands_all = sorted(all_times)
    for band, ts in det_times.items():
        for t in ts:
            lo, hi = t * (1 - dt_frac), t * (1 + dt_frac)
            nb, np_, hit = 0, 0, []
            for b in bands_all:
                arr = all_times[b]
                i0 = bisect.bisect_left(arr, lo)
                i1 = bisect.bisect_right(arr, hi)
                if i1 > i0:
                    np_ += i1 - i0
                    d = det_times.get(b)
                    if d and bisect.bisect_right(d, hi) > bisect.bisect_left(d, lo):
                        nb += 1
                        hit.append(b)
            if nb >= min_bands:
                candidates.append((nb, np_, t, hit))

    # Greedy de-overlap: descending by (band count, point count), skipping epochs whose windows overlap already-selected ones
    candidates.sort(key=lambda c: (-c[0], -c[1]))
    picked = []
    for nb, np_, t, hit in candidates:
        lo, hi = t * (1 - dt_frac), t * (1 + dt_frac)
        if any(not (hi < p['t_days'] * (1 - dt_frac)
                    or lo > p['t_days'] * (1 + dt_frac)) for p in picked):
            continue
        picked.append({'t_days': t, 'n_bands': nb, 'n_points': np_,
                       'bands': sorted(hit)})
        if len(picked) >= max_epochs:
            break
    picked.sort(key=lambda e: -e['n_points'])
    return picked


def sed_to_csv(result):
    'SED table CSV serialization (csv module QUOTE_MINIMAL: band names etc. containing commas/quotes/newlines are quoted and escaped automatically; metadata attached as # comment lines, per the §4.4 reproducibility requirement)'
    import csv
    import io

    meta = result.get('meta') or {}
    buf = io.StringIO()
    buf.write('# AJST SED 表\n')
    buf.write(f"# t_sel_days={result.get('t_sel')} dt_days={result.get('dt')} "
              f"z={result.get('z')} z_source={result.get('z_source')} "
              f"mode={meta.get('mode')} k_corrected={result.get('k_corrected')}\n")
    buf.write(f"# lambda_range_a=[{meta.get('lambda_min_a')}, "
              f"{meta.get('lambda_max_a')}] "
              f"has_uv={meta.get('has_uv')} has_ir={meta.get('has_ir')} "
              f"gext_used={meta.get('gext_used')}\n")
    w = csv.writer(buf, lineterminator='\n')
    header = ['band', 'nu_hz', 'wavelength_a', 't_actual_days', 'f_mjy',
              'ferr_mjy', 'is_ul', 'interp']
    w.writerow(header)
    for p in result.get('points') or []:
        w.writerow([p['band'], f"{p['nu_hz']:.6e}", f"{p['wavelength_a']:.6e}",
                    f"{p['t_actual_days']:.6f}", f"{p['f_mjy']:.6e}",
                    f"{p['ferr_mjy']:.6e}", p['is_ul'], p['interp']])
    if result.get('k_corrected'):
        buf.write('# --- 静止系副本（k 改正，幂律近似）---\n')
        w.writerow(header)
        for p in result.get('points_rest') or []:
            w.writerow([p['band'], f"{p['nu_hz']:.6e}", f"{p['wavelength_a']:.6e}",
                        f"{p['t_actual_days']:.6f}", f"{p['f_mjy']:.6e}",
                        f"{p['ferr_mjy']:.6e}", p['is_ul'], p['interp']])
    return buf.getvalue()
