"Light-curve CRUD. GET /api/lightcurves?transient_id=X — list (filterable). POST /api/lightcurves/fit_model — light-curve temporal-model fitting (login required). POST /api/lightcurves — batch add. PUT /api/lightcurves/<id> — update one. DELETE /api/lightcurves/<id> — delete one. DELETE /api/lightcurves?transient_id=X — delete all of a source's light curves"
from flask import Blueprint, request, jsonify, session
from app import get_session, require_auth, require_admin, current_username
from models import Lightcurve, Transient, t0_to_mjd
import math
import extinction

lightcurves_bp = Blueprint('lightcurves', __name__)

# Sortable columns (a whitelist)
LC_SORTABLE = {'id', 'time', 'mjd', 'time_err', 'band', 'flux_density', 'flux_density_err',
               'telescope', 'instrument', 'created_at', 'updated_at'}


def _lc_exact_key(lc):
    key = []
    for field in (
            'transient_id', 'time', 'time_err', 'time_unit', 'mjd', 'band',
            'flux_density', 'flux_density_err', 'flux_density_unit', 'mag_system',
            'gext_corr', 'upperlimit', 'host_subtracted', 'weights', 'discard',
            'telescope', 'instrument', 'reference'):
        value = getattr(lc, field, None)
        if field in ('gext_corr', 'upperlimit', 'host_subtracted', 'discard') and value is None:
            value = False
        elif field == 'weights' and value is None:
            value = 1.0
        elif field == 'time_unit' and value is None:
            value = 's'
        key.append(value)
    return tuple(key)


def _t0_mjd_of(sess, tid, cache):
    "The source's T0 → MJD (None means no T0). cache is a request-level dict provided by the caller (avoids per-row queries in batch writes; must not be cached across requests, T0 may change)."
    if tid not in cache:
        t = sess.query(Transient).filter(Transient.id == tid).first()
        cache[tid] = t0_to_mjd(t.t0) if t else None
    return cache[tid]


def _finite_float(value, field):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f'{field} must be a finite number') from None
    if not math.isfinite(number):
        raise ValueError(f'{field} must be a finite number')
    return number


def _sync_time_mjd(t0_mjd, lc, body, creating=False):
    'Write linkage between time (seconds relative to T0, cached column) and mjd (authoritative time): - mjd given explicitly: record it; if the source has T0, recompute time from mjd, otherwise time keeps its original value/stays empty (allowing mjd-only ingestion with time left NULL — such points can only be plotted under a custom reference epoch). - only time given: if the source has T0, recompute mjd from time; otherwise set mjd to None. - neither given (new rows only): error.'
    if 'mjd' in body:
        v = body.get('mjd')
        lc.mjd = None if v in (None, '') else _finite_float(v, 'mjd')
        if lc.mjd is not None and t0_mjd is not None:
            lc.time = (lc.mjd - t0_mjd) * 86400.0
    elif 'time' in body and lc.time is not None:
        lc.mjd = (t0_mjd + lc.time / 86400.0) if t0_mjd is not None else None
    if creating and lc.time is None and lc.mjd is None:
        raise ValueError('At least one of time and mjd must be provided (time is seconds relative to T0; if the source has no T0, mjd alone may be given with time left empty)')


# Each empirical model's free-parameter count (minimum points = parameter count; N == parameter count is a degenerate fit: parameters only, no errors)
LC_FIT_NPAR = {'pl': 2, 'bpl': 4, 'sbpl': 5, 'fred': 4}


def fit_lightcurve_model(model, t, f, sig, req_bounds=None):
    "Light-curve temporal-model fitting core (pure function, no Flask dependency, testable standalone). Inputs t/f/sig are equal-length 1-D arrays (t>0, f>0, sig>0); req_bounds may carry {'tb': [lo, hi]}. Multi-start least_squares picks the minimum cost; when non-degenerate (N > parameter count), emcee MCMC further estimates the posterior (param_errors from the sample 16/84 quantile half-widths, param_cov from the sample covariance, samples the output-parameter posterior thinned to ~200); when emcee is unavailable/fails, fall back to the Jacobian SVD covariance, noted as fallback in sampler. Failure returns a dict with an 'error' key."
    import numpy as np
    from scipy.optimize import least_squares

    if model not in LC_FIT_NPAR:
        return {'error': 'model must be "pl", "bpl", "sbpl" or "fred"'}
    t = np.asarray(t, dtype=float)
    f = np.asarray(f, dtype=float)
    sig = np.asarray(sig, dtype=float)
    npar = LC_FIT_NPAR[model]
    if len(t) < npar:
        return {'error': 'insufficient'}

    # The breakpoint tb's preset range (optional), intersected with the data range
    tb_lo, tb_hi = float(t.min()), float(t.max())
    if model in ('bpl', 'sbpl') and isinstance(req_bounds, dict):
        tb_rng = req_bounds.get('tb')
        if isinstance(tb_rng, (list, tuple)) and len(tb_rng) == 2:
            try:
                lo, hi = float(tb_rng[0]), float(tb_rng[1])
                if np.isfinite(lo) and np.isfinite(hi) and lo < hi:
                    tb_lo, tb_hi = max(tb_lo, lo), min(tb_hi, hi)
            except (TypeError, ValueError):
                pass

    # Reparameterization anchored at the breakpoint/reference epoch (avoiding the ill-conditioning from A=F(t=1s)'s and tb's huge dynamic ranges):
    # pl : F = Fref * (t/tref)^(-alpha) — Fref is the flux at tref
    # bpl: F = Fb * (t/tb)^(-a1) (t<=tb); Fb * (t/tb)^(-a2) (t>tb) — Fb is the breakpoint flux
    # sbpl: F = Fb * [(t/tb)^(n*a1) + (t/tb)^(n*a2)]^(-1/n), with the log-space sum for numerical stability
    # Mathematically equivalent to the A·t^(-a) form returned to the frontend; convert back to A at the end
    tref = float(np.sqrt(t.min() * t.max()))  # The geometric midpoint

    def pl_flux_r(p, x):
        Fref, alpha = p
        return Fref * np.power(x / tref, -alpha)

    def bpl_flux_r(p, x):
        Fb, a1, a2, tb = p
        r = np.empty_like(x)
        m1 = x <= tb
        r[m1] = Fb * np.power(x[m1] / tb, -a1)
        r[~m1] = Fb * np.power(x[~m1] / tb, -a2)
        return r

    def sbpl_flux_r(p, x):
        Fb, a1, a2, tb, n = p
        lnx = np.log(x / tb)
        # log( e^(n*a1*lnx) + e^(n*a2*lnx) ) = logaddexp, avoiding power-operation overflow
        return Fb * np.exp(-np.logaddexp(n * a1 * lnx, n * a2 * lnx) / n)

    # fred: with μ=(τ1/τ2)^(1/2), the exp(2μ) normalization makes A the peak intensity (Norris 2005 eq.1),
    # with the exponents merged into one term for evaluation; the domain is u=x+μ-x1>0, taking 0 outside
    def fred_flux_r(p, x):
        A, t1, t2, x1 = p
        mu = np.sqrt(t1 / t2)
        u = x + mu - x1
        r = np.zeros_like(x)
        m = u > 0
        r[m] = A * np.exp(2.0 * mu - t1 / u[m] - u[m] / t2)
        return r

    flux_func = {'pl': pl_flux_r, 'bpl': bpl_flux_r, 'sbpl': sbpl_flux_r, 'fred': fred_flux_r}[model]

    def resid(p):
        with np.errstate(over='ignore', invalid='ignore'):
            r = (flux_func(p, t) - f) / sig
        # inf/nan residuals arising during exploration are replaced with large finite values and clamped, avoiding solver stalls/covariance overflow
        return np.clip(np.where(np.isfinite(r), r, 1e60), -1e60, 1e60)

    def to_output(p):
        # Internal reparameterization → the frontend-agreed output-parameter basis: F = A * t^(-alpha);
        # bpl/sbpl give A = Fb * tb^a1; fred needs no conversion
        if model == 'pl':
            Fref, alpha = p
            return [Fref * tref ** alpha, alpha]
        if model == 'bpl':
            Fb, a1, a2, tb = p
            return [Fb * tb ** a1, a1, a2, tb]
        if model == 'sbpl':
            Fb, a1, a2, tb, n = p
            return [Fb * tb ** a1, a1, a2, tb, n]
        return list(p)

    order = np.argsort(t)
    lnt_sorted = np.log(t[order])
    f_sorted = f[order]

    def flux_at(tq):
        return max(float(np.interp(np.log(tq), lnt_sorted, f_sorted)), 1e-300)

    if model == 'pl':
        starts = [[flux_at(tref), 1.0]]
        bounds = ([1e-300, -30.0], [np.inf, 30.0])
        keys = ('A', 'alpha')
    elif model in ('bpl', 'sbpl'):
        ipeak = int(np.argmax(f))
        # Multi-start: tb0 takes the peak epoch and the data's log-time 25/50/75% quantiles (near-duplicates deduplicated)
        cand = [float(t[ipeak])] + [float(v) for v in np.exp(np.quantile(lnt_sorted, [0.25, 0.5, 0.75]))]
        tb0s = []
        for tb0 in cand:
            tb0 = min(max(tb0, tb_lo), tb_hi)
            if all(abs(np.log(tb0 / v)) > 1e-3 for v in tb0s):
                tb0s.append(tb0)
        starts = []
        for tb0 in tb0s:
            x0 = [flux_at(tb0), -1.0, 1.0, tb0]
            if model == 'sbpl':
                x0.append(3.0)
            starts.append(x0)
        if model == 'bpl':
            bounds = ([1e-300, -30.0, -30.0, tb_lo],
                      [np.inf, 30.0, 30.0, tb_hi])
            keys = ('A', 'alpha1', 'alpha2', 'tb')
        else:
            bounds = ([1e-300, -30.0, -30.0, tb_lo, 0.05],
                      [np.inf, 30.0, 30.0, tb_hi, 100.0])
            keys = ('A', 'alpha1', 'alpha2', 'tb', 'n')
    else:
        # fred multi-start: A≈the maximum flux (A is the peak intensity), x1 putting the peak at the largest-flux point;
        # beyond the pre-peak/post-peak span heuristics, τ1/τ2 also take symmetric/fast-rise/slow-rise ratio combinations
        span = max(float(t.max() - t.min()), 1e-6)
        tau_hi = max(100.0 * span, 10.0)
        ipeak = int(np.argmax(f))
        tpeak = float(t[ipeak])
        tau1_h = min(max((tpeak - float(t.min())) / 2.0, 1e-6), tau_hi)
        tau2_h = min(max((float(t.max()) - tpeak) / 2.0, 1e-6), tau_hi)
        pairs = [(tau1_h, tau2_h), (span / 4.0, span / 4.0),
                 (span / 8.0, span / 2.0), (span / 2.0, span / 8.0)]
        starts = []
        for tau1_0, tau2_0 in pairs:
            tau1_0 = min(max(tau1_0, 1e-6), tau_hi)
            tau2_0 = min(max(tau2_0, 1e-6), tau_hi)
            # The peak sits at x = x1 + (τ1τ2)^(1/2) − (τ1/τ2)^(1/2); solve x1 backwards so the peak = t_peak
            x1_0 = tpeak - (float(np.sqrt(tau1_0 * tau2_0)) - float(np.sqrt(tau1_0 / tau2_0)))
            starts.append([float(f[ipeak]), tau1_0, tau2_0, x1_0])
        bounds = ([1e-300, 1e-6, 1e-6, float(t.min()) - 10.0 * span],
                  [np.inf, tau_hi, tau_hi, float(t.max())])
        keys = ('A', 'tau1', 'tau2', 'x1')

    best, last_err = None, 'all starts failed'
    for x0 in starts:
        try:
            r = least_squares(resid, x0, bounds=bounds, max_nfev=20000, x_scale='jac')
        except Exception as e:
            last_err = str(e)
            continue
        if not r.success:
            last_err = str(r.message)
            continue
        if best is None or r.cost < best.cost:
            best = r
    if best is None:
        return {'error': f'fit failed: {last_err}'}

    conv = to_output(best.x)
    params = dict(zip(keys, (float(v) for v in conv)))

    # Degenerate fit (N == parameter count): least_squares only; errors cannot be estimated
    if len(t) == npar:
        return {'params': params, 'param_errors': None, 'param_cov': None,
                'samples': None, 'sampler': None, 'degenerate': True,
                'note': 'Only enough points to determine the parameters; uncertainties cannot be estimated', 'N': int(len(t))}

    # The Jacobian-approximate covariance (the fallback when emcee is unavailable/fails): cov = (J^T J)^-1 * chi2/dof,
    # then transformed to the output-parameter basis via the chain rule
    def svd_cov():
        J = np.atleast_2d(best.jac)
        _, svals, VT = np.linalg.svd(J, full_matrices=False)
        if not (svals.size and svals[0] > 0):
            return None, None
        threshold = np.finfo(float).eps * max(J.shape) * svals[0]
        if not (svals > threshold).all():
            return None, None
        cov = np.dot(VT.T / svals ** 2, VT)
        dof = max(1, len(best.fun) - len(best.x))
        cov = cov * (2.0 * best.cost / dof)
        # The Jacobian G of the internal-parameter → output-parameter transform: cov_out = G·cov·Gᵀ
        if model == 'pl':
            A_out = conv[0]
            alpha = best.x[1]
            G = np.array([[tref ** alpha, A_out * np.log(tref)],
                          [0.0, 1.0]])
        elif model == 'bpl':
            Fb = best.x[0]
            A_out, a1_, a2_, tb_ = conv
            G = np.array([[tb_ ** a1_, A_out * np.log(tb_), 0.0, Fb * a1_ * tb_ ** (a1_ - 1.0)],
                          [0.0, 1.0, 0.0, 0.0],
                          [0.0, 0.0, 1.0, 0.0],
                          [0.0, 0.0, 0.0, 1.0]])
        elif model == 'sbpl':
            Fb = best.x[0]
            A_out, a1_, a2_, tb_, n_ = conv
            G = np.array([[tb_ ** a1_, A_out * np.log(tb_), 0.0, Fb * a1_ * tb_ ** (a1_ - 1.0), 0.0],
                          [0.0, 1.0, 0.0, 0.0, 0.0],
                          [0.0, 0.0, 1.0, 0.0, 0.0],
                          [0.0, 0.0, 0.0, 1.0, 0.0],
                          [0.0, 0.0, 0.0, 0.0, 1.0]])
        else:
            G = np.eye(4)  # fred: no reparameterization
        cov_out = G @ cov @ G.T
        errs_out = cov_dict = None
        if np.isfinite(cov_out).all():
            cov_dict = {'keys': list(keys), 'matrix': cov_out.tolist()}
        errs = np.sqrt(np.diag(cov_out))
        if np.isfinite(errs).all():
            errs_out = dict(zip(keys, (float(v) for v in errs)))
        return errs_out, cov_dict

    # The MCMC second stage: log-prior = uniform within bounds, log-likelihood = -χ²/2 (reusing the resid guard)
    errors = param_cov = samples = sampler_info = None
    try:
        import emcee
        rng = np.random.default_rng(20260918)
        blo = np.asarray(bounds[0], dtype=float)
        bhi = np.asarray(bounds[1], dtype=float)

        def log_prob(p):
            p = np.asarray(p, dtype=float)
            if not np.all(np.isfinite(p)) or np.any(p < blo) or np.any(p > bhi):
                return -np.inf
            r = resid(p)
            return -0.5 * float(np.dot(r, r))

        ndim = len(best.x)
        nwalkers, nburn, nsteps = 16, 400, 600
        # Initialization from a small Gaussian ball around the optimum (the scale the larger of |parameter|×1e-3 and the finite bound width ×1e-6)
        width = np.where(np.isfinite(bhi - blo), bhi - blo, np.abs(best.x) + 1.0)
        step = np.maximum(np.abs(best.x) * 1e-3, width * 1e-6)
        p0 = np.clip(best.x + step * rng.standard_normal((nwalkers, ndim)), blo, bhi)
        sampler = emcee.EnsembleSampler(nwalkers, ndim, log_prob)
        sampler.random_state = np.random.RandomState(20260918)  # A fixed seed for reproducibility
        sampler.run_mcmc(p0, nburn + nsteps, progress=False)
        chain = sampler.get_chain(discard=nburn, flat=True)
        out_chain = np.array([to_output(row) for row in chain])
        if len(out_chain) < 50 or not np.isfinite(out_chain).all():
            raise RuntimeError('mcmc chain invalid')
        q16, q84 = np.percentile(out_chain, [16, 84], axis=0)
        errors = dict(zip(keys, (float(v) for v in 0.5 * (q84 - q16))))
        cov_out = np.atleast_2d(np.cov(out_chain.T))
        if np.isfinite(cov_out).all():
            param_cov = {'keys': list(keys), 'matrix': cov_out.tolist()}
        thin = np.linspace(0, len(out_chain) - 1, min(200, len(out_chain))).astype(int)
        samples = [dict(zip(keys, (float(v) for v in out_chain[i]))) for i in thin]
        sampler_info = {'engine': 'emcee', 'nwalkers': nwalkers, 'nburn': nburn,
                        'nsteps': nsteps,
                        'accept_frac': float(np.mean(sampler.acceptance_fraction))}
    except Exception as e:
        errors = param_cov = samples = None
        try:
            errors, param_cov = svd_cov()
        except Exception:
            errors = param_cov = None
        sampler_info = {'engine': 'svd', 'fallback': True, 'reason': str(e)}
    return {'params': params, 'param_errors': errors, 'param_cov': param_cov,
            'samples': samples, 'sampler': sampler_info, 'degenerate': False,
            'N': int(len(t))}


@lightcurves_bp.route('/fit_model', methods=['POST'])
@require_auth
def fit_model():
    'Light-curve temporal-model fitting (multi-start weighted least squares + an emcee MCMC posterior, in linear mJy space). Request body: {"model": "pl"|"bpl"|"sbpl"|"fred", "points": [{"t":.., "f":.., "ferr":..|null}, ...], "bounds": {"tb": [lo, hi]} — optional, the bpl/sbpl breakpoint preset range (seconds, intersected with the data range)}. pl : F(t) = A * t^(-alpha) (≥2 points). bpl: F(t) = A * t^(-alpha1) (t <= tb), A * tb^(alpha2-alpha1) * t^(-alpha2) (t > tb), continuous at tb (≥4 points). sbpl: F(t) = Fb * [ (t/tb)^(n*alpha1) + (t/tb)^(n*alpha2) ]^(-1/n), a smoothly broken power law with n>0 the smoothness factor (larger = sharper; n→∞ degenerates to bpl), with A = Fb * tb^alpha1 matching bpl\'s normalization convention (≥5 points). fred: F(x) = A * exp(2μ) * exp(-τ1/(x+μ-x1) - (x+μ-x1)/τ2), μ=(τ1/τ2)^(1/2), the Norris et al. 2005 pulse shape (A is the peak intensity; the peak sits at x = x1+(τ1τ2)^(1/2)-μ); the domain is x+μ-x1>0, taking 0 outside; τ1/τ2 are the rise/decay timescales and x1 the start time (seconds) (≥4 points). Returns: {"params": {...}, "param_errors": {...}|null, "param_cov": {"keys": [...], "matrix": [[...]]}|null, "samples": [{...}, ...]|null, "sampler": {...}|null, "degenerate": bool, "note": str (degenerate cases only), "N": n}. param_errors are the MCMC posterior\'s 16/84-quantile half-widths; param_cov is the posterior samples\' covariance (on the output-parameter basis, key order per keys), for the frontend to propagate the credible band; samples are the output-parameter-basis posterior samples thinned to ~200; when N == the parameter count (degenerate), errors/covariance/samples are all null with a Chinese note attached; when emcee is unavailable/fails, fall back to the Jacobian SVD covariance, noted as fallback in sampler.'
    import numpy as np

    body = request.get_json(force=True) or {}
    raw_points = body.get('points') or []
    t, f, sig = [], [], []
    for p in raw_points:
        try:
            ti = float(p.get('t'))
            fi = float(p.get('f'))
        except (TypeError, ValueError, AttributeError):
            continue
        if not (np.isfinite(ti) and np.isfinite(fi)) or ti <= 0 or fi <= 0:
            continue
        fe = p.get('ferr')
        try:
            fe = float(fe) if fe is not None else None
        except (TypeError, ValueError):
            fe = None
        t.append(ti)
        f.append(fi)
        # Points with ferr weighted by 1/ferr; points without ferr use sigma=1 (unweighted)
        sig.append(fe if (fe is not None and np.isfinite(fe) and fe > 0) else 1.0)

    result = fit_lightcurve_model(model=body.get('model'), t=t, f=f, sig=sig,
                                  req_bounds=body.get('bounds'))
    if 'error' in result:
        return result, 400
    return jsonify(result)


@lightcurves_bp.route('', methods=['GET'])
def list_lightcurves():
    sess = get_session()
    try:
        q = sess.query(Lightcurve)
        tid = request.args.get('transient_id')
        if tid:
            q = q.filter(Lightcurve.transient_id == tid)
        band = request.args.get('band')
        if band:
            q = q.filter(Lightcurve.band == band)
        telescope = request.args.get('telescope')
        if telescope:
            q = q.filter(Lightcurve.telescope.ilike(f'%{telescope}%'))
        # Sorting (whitelisted columns, preventing getattr from picking up relations and other non-column attributes causing 500s)
        sort = request.args.get('sort', 'time')
        if sort not in LC_SORTABLE:
            sort = 'time'
        order = request.args.get('order', 'asc')
        col = getattr(Lightcurve, sort)
        q = q.order_by(col.desc() if order == 'desc' else col)
        # Pagination (invalid values fall back to defaults; the per_page cap matches the transients list)
        try:
            page = max(1, int(request.args.get('page', 1)))
            per_page = min(10000, max(1, int(request.args.get('per_page', 500))))
        except ValueError:
            page, per_page = 1, 500
        total = q.count()
        items = q.offset((page - 1) * per_page).limit(per_page).all()
        return jsonify({
            'total': total,
            'page': page,
            'per_page': per_page,
            'items': [r.to_dict() for r in items],
        })
    finally:
        sess.close()


@lightcurves_bp.route('/batch', methods=['POST'])
@require_auth
def batch_create():
    'Batch-add light-curve data; source auto-recorded as the currently logged-in account'
    body = request.get_json(force=True)
    if not isinstance(body, list):
        body = [body]
    sess = get_session()
    try:
        records = []
        skipped = 0
        t0_cache = {}
        existing_cache = {}
        for item in body:
            if 'transient_id' not in item:
                return {'error': 'transient_id is required for each item'}, 400
            tid = item['transient_id']
            if tid not in existing_cache:
                existing_cache[tid] = sess.query(Lightcurve).filter(
                    Lightcurve.transient_id == tid).all()
            lc = Lightcurve(transient_id=tid)
            _apply_lc_fields(lc, item)
            # The time/mjd linkage (MJD is the authoritative time; time is recomputed from T0 or triggers an mjd recompute)
            _sync_time_mjd(_t0_mjd_of(sess, tid, t0_cache),
                           lc, item, creating=True)
            if any(_lc_exact_key(old) == _lc_exact_key(lc) for old in existing_cache[tid]):
                skipped += 1
                continue
            lc.source = current_username()  # Web entry: the submitting account is auto-recorded
            sess.add(lc)
            existing_cache[tid].append(lc)
            records.append(lc)
        sess.commit()
        return jsonify({'created': len(records), 'skipped_duplicates': skipped,
                        'items': [r.to_dict() for r in records]}), 201
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@lightcurves_bp.route('/<int:lc_id>', methods=['PUT'])
@require_auth
def update_lightcurve(lc_id):
    sess = get_session()
    body = request.get_json(force=True)
    try:
        lc = sess.query(Lightcurve).filter(Lightcurve.id == lc_id).first()
        if not lc:
            return {'error': 'Not found'}, 404
        # Permissions: admins can edit any record; regular users only records they entered (source = this account),
        # and for other users' records can only toggle discard (a point deduction)
        if session.get('role') != 'admin':
            own = lc.source is not None and lc.source == current_username()
            if not own and set(body.keys()) - {'discard'}:
                return {'error': "Regular users can only modify records they entered themselves; other users' records can only be switched to discard (point deduction)"}, 403
        _apply_lc_fields(lc, body)
        # Setting Gext_corr to y inline = declaring "the ingested authoritative value is already corrected": this catalog stops computing
        # that row's correction; if the row already has engine correction products, clear them too, avoiding y coexisting with derived values
        if lc.gext_corr and (lc.mag_gextcor is not None
                             or lc.flux_density_gextcor is not None):
            extinction.clear_point(lc)
        # The time/mjd linkage (MJD is the authoritative time; changing mjd recomputes the time cache, changing time recomputes mjd)
        _sync_time_mjd(_t0_mjd_of(sess, lc.transient_id, {}), lc, body)
        # Data points the engine corrected (n rows with derived products) recompute automatically on change (products cleared when conditions no longer hold);
        # y rows and never-computed n rows are untouched
        extinction.recompute_point(sess, lc)
        sess.commit()
        return jsonify(lc.to_dict())
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@lightcurves_bp.route('/<int:lc_id>', methods=['DELETE'])
@require_admin
def delete_lightcurve(lc_id):
    sess = get_session()
    try:
        lc = sess.query(Lightcurve).filter(Lightcurve.id == lc_id).first()
        if not lc:
            return {'error': 'Not found'}, 404
        sess.delete(lc)
        sess.commit()
        return {'status': 'deleted', 'id': lc_id}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


@lightcurves_bp.route('', methods=['DELETE'])
@require_admin
def delete_by_transient():
    'Delete all light-curve data via transient_id'
    tid = request.args.get('transient_id')
    if not tid:
        return {'error': 'transient_id required'}, 400
    sess = get_session()
    try:
        deleted = sess.query(Lightcurve).filter(Lightcurve.transient_id == tid).delete()
        sess.commit()
        return {'status': 'deleted', 'transient_id': tid, 'count': deleted}
    except Exception as e:
        sess.rollback()
        return {'error': str(e)}, 400
    finally:
        sess.close()


# Required fields (database NOT NULL) cannot be cleared; other fields clear on null/empty string
LC_REQUIRED_FLOATS = ('time', 'flux_density')
LC_NULLABLE_FLOATS = ('mjd', 'time_err', 'flux_density_err', 'gext_Alambda',
                      'mag_gextcor', 'mag_gextcor_err',
                      'flux_density_gextcor', 'flux_density_gextcor_err', 'weights')
LC_REQUIRED_STRS = ('band', 'flux_density_unit')
LC_NULLABLE_STRS = ('time_unit', 'mag_system', 'flux_density_gextcor_unit',
                    'telescope', 'instrument', 'reference', 'comment')


def _apply_lc_fields(lc, body):
    'Convention: passing null or an empty string = clear (nullable fields only); omitting = keep unchanged.'
    for field in LC_REQUIRED_FLOATS + LC_NULLABLE_FLOATS:
        if field in body:
            v = body[field]
            if v in (None, ''):
                if field in LC_NULLABLE_FLOATS:
                    setattr(lc, field, None)
            else:
                setattr(lc, field, _finite_float(v, field))
    for field in LC_REQUIRED_STRS + LC_NULLABLE_STRS:
        if field in body:
            v = body[field]
            if v in (None, ''):
                if field in LC_NULLABLE_STRS:
                    setattr(lc, field, None)
            else:
                setattr(lc, field, str(v))
    for bool_field in ('gext_corr', 'upperlimit', 'discard', 'host_subtracted'):
        if bool_field in body:
            v = body[bool_field]
            # host_subtracted accepts null meaning "unknown"; other boolean columns with null = keep unchanged
            if v is None:
                if bool_field == 'host_subtracted':
                    lc.host_subtracted = None
            else:
                setattr(lc, bool_field, bool(v))
