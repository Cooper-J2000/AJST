"The VegasAfterglow custom MCMC wrapper (the AJST vendored edition) ==================================================== Derived from the author's modified fitting workspace ``Astro_Script/Fit/VegasAfterglow/vegas_custom_mcmc.py``, distributed with the AJST code repository (backend/fitting/vegas_unified/). Differences from the original: - the ``vegas_dataloader`` dependency is removed (data are supplied directly by the AJST backend's prepare_data() from the database, assembled by the engine layer into this module's agreed DataFrame); - ``run_mcmc`` gains an ``n_workers`` parameter (an explicit thread count, taking priority over the VEGAS_MCMC_WORKERS environment variable and the automatic 80%-of-cores value), so the web side can throttle per job; - ``run_mcmc`` gains a ``cancel_event`` parameter (threading.Event, 2026-09-13): when not None, generator-based stepwise sampling is used instead, checking once per step and raising ``McmcInterrupted`` when set (a coroutine-style interrupt, without writing chain_record.h5); when None the behavior is identical to the original. Model combinations the built-in ``Fitter`` cannot handle (e.g. combined models where the forward-reverse shock pair + a standalone forward shock share the ambient density n_ism, or two-component jets with joint prior constraints) are handled by this module calling ``VegasAfterglow.Model`` directly for each component's flux, building the likelihood itself and driving emcee. Physics/statistics conventions ------------- - Likelihood: chi2 = sum_i w_i * (F_model(t_i, nu_i) - F_obs_i)^2 / err_i^2, logL = -chi2 / 2; upper-limit points are encoded as flux=0 / err=the upper limit (consistent with the built-in Fitter's data convention), but this wrapper switches upper-limit points to a one-sided penalty w*max(0, F_model-UL)^2/UL^2 (a deliberate departure from VegasAfterglow 2.0.6's built-in Fitter's symmetric encoding: the symmetric penalty systematically pushes the model flux toward 0, contaminating fits of bands containing upper limits). - Priors: each free parameter uniform within [lower, upper]; Scale.log parameters sampled in log10 space. - xi_e fixed at 1 (Radiation's constructor default), on-axis (theta_obs=0, can be opened in JSON). - The ambient medium (ISM/wind), jet structure (top-hat/gaussian/...), and host-galaxy extinction (Pei92 smc/lmc/mw + A_V) are chosen by make_flux_functions' jet/medium/extinction arguments, with the registries in JET_TYPES / MEDIUM_TYPES / EXTINCTION_LAWS. The input-data DataFrame convention (assembled by the engine layer) --------------------------------------- Columns: t_sec, nu_hz, band_label, f_nu_cgs, f_nu_err_cgs, weights, upperlimit; must be ascending in t_sec (the C++ paired-evaluation requirement), and t<=0 points must be removed. Outputs (per fit directory) --------------------- - ``chain_record.h5`` : the complete MCMC chain (sampling space), log_prob, data, and all configuration, reproducible - ``corner_plot.png`` : the posterior corner plot - ``lc_plot.png`` : the best fit + 68% credible-interval light curve - ``metrics.txt`` : chi2 / dof / reduced-chi2 / BIC / AIC and the parameter estimates"

import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import emcee
import h5py
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import corner
import numpy as np

from VegasAfterglow import (
    GaussianJet, ISM, Magnetar, Model, Observer, ParamDef, PowerLawJet,
    PowerLawWing, Radiation, Scale, StepPowerLawJet, TophatJet,
    TwoComponentJet, Wind,
)
from VegasAfterglow.extinction import BUILTIN_LAWS
from VegasAfterglow.units import mJy

__all__ = ["clean_dataframe", "load_chain_h5", "run_mcmc", "compute_metrics",
           "save_products", "plot_corner", "plot_lightcurve",
           "plot_lightcurve_with_ratio", "make_flux_functions",
           "required_params", "CONSTRAINTS", "JET_TYPES", "MEDIUM_TYPES",
           "EXTINCTION_LAWS", "McmcInterrupted"]


class McmcInterrupted(Exception):
    'User-interrupted MCMC sampling (raised by run_mcmc when cancel_event is set)'


# Model construction (the single implementation shared by the script and notebooks)

RESOLUTIONS = None   # Use Model's mode-aware defaults, exactly as the built-in Fitter does
COMP_CASES = ("fs_rs", "frs_plus_fs")   # Supports the case where component dashed-line splitting applies

_C_CGS = 2.99792458e10                  # The speed of light [cm/s]
_LN10_OVER_2P5 = 0.4 * math.log(10.0)   # A_V * k(λ) → optical depth (consistent with the built-in Fitter)
_MAX_INIT_RESAMPLE = 10000              # The resampling cap for constraint-satisfying initial positions (dead-loop prevention)

# The jet-structure registry (consistent with the core package's VegasAfterglow.fitting.config.JETS):
# jet type -> (constructor, parameter names read from the dict, fixed kwargs, whether magnetar injection is supported)
JET_TYPES = {
    "tophat":        (TophatJet,       ("theta_c", "E_iso", "Gamma0"), {}, True),
    "gaussian":      (GaussianJet,     ("theta_c", "E_iso", "Gamma0"), {}, True),
    "powerlaw":      (PowerLawJet,     ("theta_c", "E_iso", "Gamma0", "k_e", "k_g"),
                      {}, True),
    "two_component": (TwoComponentJet, ("theta_c", "E_iso", "Gamma0", "theta_w",
                                        "E_iso_w", "Gamma0_w"), {}, True),
    "step_powerlaw": (StepPowerLawJet, ("theta_c", "E_iso", "Gamma0", "E_iso_w",
                                        "Gamma0_w", "k_e", "k_g"), {}, True),
    "powerlaw_wing": (PowerLawWing,    ("theta_c", "E_iso_w", "Gamma0_w", "k_e", "k_g"),
                      {}, False),
    "uniform":       (TophatJet,       ("E_iso", "Gamma0"),
                      {"theta_c": math.pi / 2}, True),
}

# The ambient-medium registry: medium type -> parameter names read from the dict
# ism : constant-density ISM (n_ism [cm^-3])
# wind : Wind(A_star) (rho = 5e11 * A_star * r^-2 g/cm^3, k_m=2 by default)
MEDIUM_TYPES = {
    "ism":  ("n_ism",),
    "wind": ("A_star",),
}

# Host-galaxy extinction laws (Pei 1992, built into the core package's VegasAfterglow.extinction;
# Galactic foreground extinction must be subtracted from the data beforehand)
EXTINCTION_LAWS = tuple(BUILTIN_LAWS)   # ("smc", "lmc", "mw")


def required_params(case, jet="tophat", medium="ism", extinction=None):
    'Return the set of physical parameter names required by this model combination (for validating the prior JSON\'s params). theta_v is an optional parameter (defaults to 0, on-axis) and is not counted in the required set. In the "two_comp_fs" case the jet structure is TwoComponentJet and jet parameters are ignored.'
    if case == "two_comp_fs":
        jet = "two_component"
    if jet not in JET_TYPES:
        raise ValueError(f"Unknown jet structure: {jet} (options: {sorted(JET_TYPES)})")
    if medium not in MEDIUM_TYPES:
        raise ValueError(f"Unknown ambient medium: {medium} (options: {sorted(MEDIUM_TYPES)})")
    if extinction is not None and extinction not in EXTINCTION_LAWS:
        raise ValueError(f"Unknown extinction law: {extinction} (options: {list(EXTINCTION_LAWS)})")

    names = set(JET_TYPES[jet][1])            # Jet-structure parameters
    names.update(MEDIUM_TYPES[medium])        # Medium parameters
    names.update(("eps_e", "eps_B", "p"))     # Forward-shock microphysics
    if case in ("fs_rs", "frs_plus_fs"):
        names.add("tau")                      # The engine duration (the RS shell thickness)
        names.update(("eps_e_r", "eps_B_r", "p_r"))
    if case == "fs_inject":
        names.update(("L0", "t0", "q"))       # Magnetar injection
    if case == "frs_plus_fs":                 # A standalone FS component (suffix "2"), sharing the medium
        names.update(f"{k}2" for k in JET_TYPES[jet][1])
        names.update(("eps_e2", "eps_B2", "p2"))
    if extinction is not None:
        names.add("A_V")                      # The host galaxy's V-band extinction [mag]
    return names

# Physical constraints (optional, enabled per case): case -> (callable(physical parameter dict)->bool, description)
# The built-in Fitter's emcee path has per-parameter independent priors and cannot express joint constraints,
# so constrained cases must go through the custom MCMC wrapper instead (physics and priors unchanged).
CONSTRAINTS = {
    # The forward-reverse shock pair's components must be faster than the standalone FS component, so the FS+RS pair appears earlier
    "frs_plus_fs": (lambda p: p["Gamma0"] > p["Gamma02"],
                    "Gamma0 > Gamma02"),
    # The narrow core must be narrower and faster than the wide wing
    "two_comp_fs": (lambda p: (p["theta_c"] < p["theta_w"])
                    and (p["Gamma0"] > p["Gamma0_w"]),
                    'theta_c < theta_w and Gamma0 > Gamma0_w'),
    # Ditto, matched by jet-structure name (any custom combination with jet="two_component" applies)
    "two_component": (lambda p: (p["theta_c"] < p["theta_w"])
                      and (p["Gamma0"] > p["Gamma0_w"]),
                      'theta_c < theta_w and Gamma0 > Gamma0_w'),
}


def make_flux_functions(case, lumi_dist, z, jet="tophat", medium="ism",
                        extinction=None):
    'Build the flux functions per model case, returning (model_flux, component_flux_fn): - ``model_flux(p, t, nu)`` -> the total flux density at each (t, nu) point [erg/cm^2/s/Hz] - ``component_flux_fn(p, t, nu)`` -> {成分名: 流量数组}; None in the single-component case. p is the physical-parameter dict; theta_v defaults to 0 (on-axis). ``case`` is the component topology: "fs" / "fs_rs" / "fs_inject" / "frs_plus_fs" ("two_comp_fs" is the compatibility alias, equivalent to "fs" + jet="two_component"). The three physical axes are chosen by arguments (registries in JET_TYPES / MEDIUM_TYPES / EXTINCTION_LAWS, consistent with the core package\'s built-in Fitter\'s jet/medium/extinction options): - ``jet`` : the jet structure, default "tophat"; fixed to "two_component" in the "two_comp_fs" case (this argument ignored). - ``medium`` : the ambient medium "ism" (n_ism) or "wind" (A_star), default "ism". - ``extinction`` : the host-galaxy extinction law None / "smc" / "lmc" / "mw" (Pei 1992); when enabled the parameter A_V [mag] is required, attenuating per frequency at rest-frame wavelengths (F *= exp(-A_V * 0.4*ln10 * k(λ_rest)), consistent with the built-in Fitter). xi_e=1 (Radiation\'s default) unchanged; frs_plus_fs\'s two components share the medium parameters.'
    if case == "two_comp_fs":
        jet = "two_component"
    required_params(case, jet, medium, extinction)   # Validate the three axes' values
    ext_law = BUILTIN_LAWS[extinction] if extinction else None

    def make_observer(p):
        return Observer(lumi_dist=lumi_dist, z=z, theta_obs=p.get("theta_v", 0.0))

    def build_jet(p, name="", duration=None, magnetar=None):
        'Build the jet by type; when name="2", read the parameters with the suffix 2 (the standalone component of frs_plus_fs).'
        ctor, keys, fixed_kw, supports_magnetar = JET_TYPES[jet]
        kwargs = {k: p[f"{k}{name}"] for k in keys}
        kwargs.update(fixed_kw)
        if duration is not None:
            kwargs["duration"] = duration
        if magnetar is not None:
            if not supports_magnetar:
                raise ValueError(f"Jet structure {jet} does not support magnetar injection")
            kwargs["magnetar"] = magnetar
        return ctor(**kwargs)

    def build_medium(p):
        "frs_plus_fs's two components share the same set of medium parameters."
        if medium == "ism":
            return ISM(p["n_ism"])
        return Wind(p["A_star"])

    def extinction_factor(p, nu):
        'Host-galaxy extinction attenuation factor (per frequency); 1 when disabled or A_V=0.'
        if ext_law is None:
            return 1.0
        a_v = p.get("A_V", 0.0)
        if a_v == 0.0:
            return 1.0
        lam_rest = (_C_CGS / np.asarray(nu, dtype=float)) / (1.0 + z)
        return np.exp(-a_v * _LN10_OVER_2P5 * ext_law(lam_rest))

    def build_fs(p, name=""):
        'Single-component forward shock; when name="2", the standalone component of frs_plus_fs.'
        g = lambda k: p[f"{k}{name}"]
        return Model(jet=build_jet(p, name=name), medium=build_medium(p),
                     observer=make_observer(p),
                     fwd_rad=Radiation(g("eps_e"), g("eps_B"), g("p")),
                     resolutions=RESOLUTIONS)

    def build_frs(p):
        'Forward-reverse shock pair (tau = engine duration [s], determining the RS shell thickness).'
        return Model(jet=build_jet(p, duration=p["tau"]), medium=build_medium(p),
                     observer=make_observer(p),
                     fwd_rad=Radiation(p["eps_e"], p["eps_B"], p["p"]),
                     rvs_rad=Radiation(p["eps_e_r"], p["eps_B_r"], p["p_r"]),
                     resolutions=RESOLUTIONS)

    def build_model(p):
        if case in ("fs", "two_comp_fs"):
            return build_fs(p)
        if case == "fs_rs":
            return build_frs(p)
        if case == "fs_inject":
            return Model(jet=build_jet(p, magnetar=Magnetar(p["L0"], p["t0"], p["q"])),
                         medium=build_medium(p), observer=make_observer(p),
                         fwd_rad=Radiation(p["eps_e"], p["eps_B"], p["p"]),
                         resolutions=RESOLUTIONS)
        if case == "frs_plus_fs":
            return build_frs(p), build_fs(p, name="2")   # Share the medium parameters, summing the fluxes
        raise ValueError(f"Unknown model case: {case}")

    def model_flux(p, t, nu):
        m = build_model(p)
        if isinstance(m, tuple):
            total = (np.asarray(m[0].flux_density(t, nu).total)
                     + np.asarray(m[1].flux_density(t, nu).total))
        else:
            total = np.asarray(m.flux_density(t, nu).total)
        return total * extinction_factor(p, nu)

    def comp_flux(p, t, nu):
        ext = extinction_factor(p, nu)
        if case == "fs_rs":
            r = build_model(p).flux_density(t, nu)
            return {"FS": np.asarray(r.fwd.sync) * ext,
                    "RS": np.asarray(r.rvs.sync) * ext}
        if case == "frs_plus_fs":
            m1, m2 = build_model(p)
            r1 = m1.flux_density(t, nu)
            return {"FS (paired)": np.asarray(r1.fwd.sync) * ext,
                    "RS (paired)": np.asarray(r1.rvs.sync) * ext,
                    "FS (standalone)": np.asarray(m2.flux_density(t, nu).total) * ext}
        return None

    return model_flux, (comp_flux if case in COMP_CASES else None)


# Data

def clean_dataframe(df, t_max=None):
    'Clean the data DataFrame: drop points with invalid flux/error/time, optionally keep only t_sec < t_max, finally sort ascending in time (required by C++ paired evaluation).'
    mask = df["f_nu_cgs"].notna() & df["f_nu_err_cgs"].notna() & (df["t_sec"] > 0)
    df = df[mask]
    if t_max is not None:
        df = df[df["t_sec"] < t_max]
    return df.sort_values("t_sec").reset_index(drop=True)


def load_chain_h5(h5_path):
    "Read the fit chain record, auto-detecting two formats: - the format saved by this module's run_mcmc (full chain/log_prob + config_json) - the bilby format saved by the built-in Fitter.save (posterior/* samples) Returns (flat, flat_logp, defs, names, meta): flat is the sampling-space sample after burn-in removal (nsamples, ndim); defs is the ParamDef list."
    with h5py.File(h5_path, "r") as f:
        if "chain" in f:                       # The custom wrapper's format
            meta = json.loads(f.attrs["config_json"])
            chain = f["chain"][()]             # (nsteps, nwalkers, ndim)
            logp = f["log_prob"][()]
            nburn = meta["nburn"]
            flat = chain[nburn:].reshape(-1, chain.shape[-1])
            defs = [ParamDef(n, lo, hi, getattr(Scale, s)) for n, s, lo, hi in
                    zip(meta["param_names"], meta["scales"],
                        meta["lower"], meta["upper"])]
            return flat, logp[nburn:].ravel(), defs, list(meta["param_names"]), meta
        # The built-in Fitter (bilby) format: posterior samples, with log parameters carrying the log10_ prefix
        keys = [k.decode() if isinstance(k, bytes) else str(k)
                for k in f["search_parameter_keys"][()]]
        flat = np.column_stack([f[f"posterior/{k}"][()] for k in keys])
        flat_logp = f["posterior/log_likelihood"][()]
        try:
            meta = json.loads(f["meta_data/vegasafterglow/param_defs_json"][()])
        except Exception:
            meta = {}
    defs = [ParamDef(k[len("log10_"):] if k.startswith("log10_") else k,
                     1e-30, 1e30,    # Dumb bounds (log parameters require lower bounds > 0), unused when redrawing
                     Scale.log if k.startswith("log10_") else Scale.linear)
            for k in keys]
    return flat, flat_logp, defs, [d.name for d in defs], meta


# The MCMC driver

def _sample_space_bounds(defs):
    "Convert a ParamDef's physical-space bounds to sampling space (log parameters take log10)."
    lo = np.array([np.log10(d.lower) if d.scale == Scale.log else d.lower for d in defs])
    hi = np.array([np.log10(d.upper) if d.scale == Scale.log else d.upper for d in defs])
    return lo, hi


def _to_physical(theta, defs):
    'Sampling-space vector -> {参数名: 物理值}.'
    return {
        d.name: (10.0 ** v if d.scale == Scale.log else v)
        for d, v in zip(defs, theta)
    }


def run_mcmc(model_flux_fn, defs, data, outdir, nsteps=20000, nburn=6000,
             nwalkers=None, seed=42, config=None, constraint=None,
             n_workers=None, cancel_event=None):
    "Run the MCMC with emcee. model_flux_fn : callable(params: dict, t: ndarray, nu: ndarray) -> ndarray, returning the model flux density at each data point [erg/cm^2/s/Hz]; raise on anomaly. defs : the ParamDef list (all free parameters). data : the DataFrame conforming to the module header's convention. constraint : optional, callable(params: dict) -> bool, a hard constraint over the physical-parameter space (e.g. Gamma0 > Gamma02); when unsatisfied the prior is 0 (logp = -inf), and initial walker positions are also resampled until the constraints hold. n_workers : optional, the likelihood's parallel thread count; by default reads the VEGAS_MCMC_WORKERS environment variable, then defaults to 80% of the available cores. cancel_event : optional, threading.Event; when not None, generator-based stepwise sampling is used instead, checking once per step and raising McmcInterrupted when set (without writing chain_record.h5; the job is abandoned). When None the behavior is identical to the original."
    os.makedirs(outdir, exist_ok=True)
    names = [d.name for d in defs]
    ndim = len(defs)
    lo, hi = _sample_space_bounds(defs)

    t_data = data["t_sec"].values
    nu_data = data["nu_hz"].values
    f_obs = data["f_nu_cgs"].values
    f_err = data["f_nu_err_cgs"].values
    weights = data["weights"].values
    is_ul = data["upperlimit"].values.astype(bool)

    n_ll_exc = 0  # Likelihood exception counting (log-throttled, preventing flooding)

    def log_likelihood(theta):
        nonlocal n_ll_exc
        try:
            f_mod = model_flux_fn(_to_physical(theta, defs), t_data, nu_data)
            f_mod = np.asarray(f_mod, dtype=float)
            if f_mod.shape != f_obs.shape or not np.all(np.isfinite(f_mod)):
                return -np.inf
            # Upper-limit points (f_obs=0, f_err=UL) one-sided penalty: penalize only the part of the model exceeding the limit;
            # detected points use a symmetric Gaussian. The deviation from the built-in Fitter's symmetric encoding is in the module header comment.
            diff = np.where(is_ul, np.maximum(0.0, f_mod - f_err),
                            f_mod - f_obs)
            chi2 = np.sum(weights * diff ** 2 / f_err**2)
            return -0.5 * chi2 if np.isfinite(chi2) else -np.inf
        except Exception as e:
            if n_ll_exc < 5:
                n_ll_exc += 1
                print(f"[log_likelihood] exception (treated as -inf): {type(e).__name__}: {e}")
            return -np.inf

    # Thread count: the explicit parameter first, then the VEGAS_MCMC_WORKERS environment variable (manual throttling for batch concurrent runs),
    # otherwise defaulting to 80% of the current process's available cores, automatically leaving headroom.
    # Uses sched_getaffinity rather than os.cpu_count, correctly reflecting taskset/cgroup limits.
    if n_workers is None:
        n_workers = int(os.environ.get("VEGAS_MCMC_WORKERS", 0))
    if n_workers <= 0:
        n_cores = (len(os.sched_getaffinity(0))
                   if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1))
        n_workers = max(1, int(n_cores * 0.8))
    pool = ThreadPoolExecutor(max_workers=n_workers)

    try:
        def log_prob_batch(X):
            'emcee vectorize=True batch interface: hard-bound priors + constraints + thread-pool parallel likelihood.'
            X = np.atleast_2d(X)
            logp = np.full(X.shape[0], -np.inf)
            ok = np.all((X >= lo) & (X <= hi), axis=1)
            if constraint is not None:
                for i in np.where(ok)[0]:
                    if not constraint(_to_physical(X[i], defs)):
                        ok[i] = False
            idx = np.where(ok)[0]
            if len(idx):
                logp[idx] = list(pool.map(log_likelihood, [X[i] for i in idx]))
            return logp

        if nwalkers is None:
            nwalkers = max(4 * ndim, 2 * (ndim + 1))
            nwalkers += nwalkers % 2  # Round to even
        rng = np.random.default_rng(seed)
        pos0 = rng.uniform(lo, hi, size=(nwalkers, ndim))
        if constraint is not None:   # Resample initial positions until constraints are satisfied, avoiding walkers stuck at -inf
            for i in range(nwalkers):
                for _ in range(_MAX_INIT_RESAMPLE):
                    if constraint(_to_physical(pos0[i], defs)):
                        break
                    pos0[i] = rng.uniform(lo, hi)
                else:
                    raise ValueError(
                        f"Initial positions were resampled {_MAX_INIT_RESAMPLE} times and still do not satisfy the joint constraint: the prior ranges and the constraint may have no intersection; please check the prior boundaries of the relevant parameters")

        # Batch trial of initial positions: all -inf means the model failed to evaluate for every in-prior parameter combination
        # (or the constraints are unsatisfiable); continuing would only produce a full -inf chain pretending to succeed
        init_logp = log_prob_batch(pos0)
        if not np.any(np.isfinite(init_logp)):
            raise RuntimeError(
                f"The likelihood is -inf for all {nwalkers} initial walkers: the model cannot be evaluated under the current priors/constraints; please check the configuration and the data")

        sampler = emcee.EnsembleSampler(
            nwalkers, ndim, log_prob_batch, vectorize=True,
            moves=[(emcee.moves.DEMove(), 0.7), (emcee.moves.DESnookerMove(), 0.3)],
        )
        print(f"[{datetime.now():%H:%M:%S}] emcee started: ndim={ndim}, nwalkers={nwalkers}, nsteps={nsteps}, nburn={nburn}")
        if cancel_event is None:
            sampler.run_mcmc(pos0, nsteps, progress=True)
        else:
            # Coroutine-style interruption: the generator advances step by step, checking the cancel flag each step;
            # when set, raise McmcInterrupted without writing chain_record.h5 (the job is abandoned)
            for _ in sampler.sample(pos0, iterations=nsteps, progress=True):
                if cancel_event.is_set():
                    raise McmcInterrupted('interrupted by user')
    finally:
        pool.shutdown(wait=True)

    accept = float(np.mean(sampler.acceptance_fraction))
    print(f"[{datetime.now():%H:%M:%S}] finished, mean acceptance rate = {accept:.3f}")
    if accept < 0.1 or accept > 0.9:
        print(f"Warning: mean acceptance rate {accept:.3f} is outside the plausible range [0.1, 0.9]; the chain likely did not converge, interpret the results with care")

    # Save the complete chain (sampling space) + data + configuration for reproducibility
    # get_chain/get_log_prob copy fully on every call; take them once and use slice views afterwards
    chain = sampler.get_chain()             # (nsteps, nwalkers, ndim)
    logp_full = sampler.get_log_prob()      # (nsteps, nwalkers)
    h5_path = os.path.join(outdir, "chain_record.h5")
    with h5py.File(h5_path, "w") as f:
        f.create_dataset("chain", data=chain)
        f.create_dataset("log_prob", data=logp_full)
        f.create_dataset("data/t_sec", data=t_data)
        f.create_dataset("data/nu_hz", data=nu_data)
        f.create_dataset("data/f_nu_cgs", data=f_obs)
        f.create_dataset("data/f_nu_err_cgs", data=f_err)
        f.create_dataset("data/weights", data=weights)
        f.create_dataset("data/band_label",
                         data=np.array(data["band_label"].astype(str), dtype="S"))
        f.create_dataset("data/upperlimit",
                         data=np.array(data["upperlimit"].astype(str), dtype="S"))
        meta = dict(config or {})
        meta.update(
            param_names=names,
            scales=[str(d.scale).split(".")[-1] for d in defs],
            lower=[d.lower for d in defs], upper=[d.upper for d in defs],
            ndim=ndim, nwalkers=nwalkers, nsteps=nsteps, nburn=nburn,
            seed=seed, sampler="emcee", moves="0.7*DEMove + 0.3*DESnookerMove",
            acceptance_fraction=accept, n_data=len(data),
            logp_max_full=float(np.max(logp_full)),
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        f.attrs["config_json"] = json.dumps(meta)
    print(f"Chain data saved: {h5_path}")

    # .copy() copies out the post-burn-in samples (ascontiguousarray does not really copy contiguous slice views),
    # then del to release the full-chain buffer
    flat = chain[nburn:].reshape(-1, ndim).copy()  # (nsamples, ndim)
    flat_logp = logp_full[nburn:].ravel().copy()
    del chain, logp_full
    return sampler, flat, flat_logp, names, defs


# Post-processing: metrics / corner / light curve

def compute_metrics(flat_logp, n_data, n_free, logp_max=None):
    'Compute evaluation metrics from the maximum log likelihood (under uniform priors, logp_max = -chi2_min/2). flat_logp is usually the post-burn-in sample; logp_max may be passed explicitly as the full-chain maximum logp (a higher logp can occur within burn-in; only the full-chain maximum corresponds to the true MAP).'
    if logp_max is None:
        logp_max = float(np.max(flat_logp))
    chi2_min = -2.0 * float(logp_max)
    dof = n_data - n_free
    return {
        "chi2_min": chi2_min,
        "n_data": n_data,
        "n_free_params": n_free,
        "dof": dof,
        "reduced_chi2": chi2_min / dof if dof > 0 else np.nan,
        "BIC": chi2_min + n_free * np.log(n_data),
        "AIC": chi2_min + 2.0 * n_free,
    }


def plot_corner(flat, defs, names, outpath):
    labels = [rf"$\log_{{10}}$ {n}" if d.scale == Scale.log else n
              for d, n in zip(defs, names)]
    ranges = []
    for i in range(flat.shape[1]):
        lo_i, hi_i = np.percentile(flat[:, i], 0.5), np.percentile(flat[:, i], 99.5)
        if hi_i <= lo_i:  # Prevent corner errors when the posterior degenerates
            lo_i, hi_i = lo_i - 1e-6 * abs(lo_i) - 1e-12, hi_i + 1e-6 * abs(hi_i) + 1e-12
        ranges.append((lo_i, hi_i))
    fig = corner.corner(
        flat, labels=labels, show_titles=True, title_fmt=".3f",
        quantiles=[0.16, 0.5, 0.84], range=ranges,
    )
    fig.savefig(outpath, dpi=150, bbox_inches="tight")
    plt.close(fig)


def _band_offsets(nus, offset_base=None):
    'Compute per-band plotting offsets (nus already ascending in frequency). Frequencies are split into radio / optical / X-ray segments by 1e12 Hz / 1e15 Hz; within a segment, multiply by 10^0, 10^1, 10^2, ... in ascending frequency; each segment\'s baseline is given by offset_base: a dict like offset_base = {"radio": 1e0, "optical": 1e2, "xray": 1e3}. When None or a segment key is missing, that segment takes: first segment 1, later segments = one decade above the previous segment\'s highest band (i.e. the default behavior equals the old global 10^j stagger).'
    REGIME_EDGES = (1e12, 1e15)   # Hz: radio < 1e12 <= optical < 1e15 <= X-ray
    offset_base = offset_base or {}
    regimes = {"radio": nus[nus < REGIME_EDGES[0]],
               "optical": nus[(nus >= REGIME_EDGES[0]) & (nus < REGIME_EDGES[1])],
               "xray": nus[nus >= REGIME_EDGES[1]]}
    offsets = {}
    next_base = 1.0
    for name in ("radio", "optical", "xray"):
        group = regimes[name]
        if len(group) == 0:
            continue
        base = offset_base.get(name, next_base)
        for k, nu in enumerate(group):      # Within a segment, frequencies ascending are raised one decade at a time
            offsets[nu] = base * 10.0 ** k
        next_base = base * 10.0 ** len(group)
    return np.array([offsets[nu] for nu in nus])


def _offset_label(band, offset):
    'Legend labels: annotate the offset after the band name, e.g. g ×10^3 (no annotation when the offset is 1).'
    if offset == 1.0:
        return band
    exp = np.log10(offset)
    if abs(exp - round(exp)) < 1e-9:
        return rf"{band} $\times 10^{{{int(round(exp))}}}$"
    return rf"{band} $\times {offset:g}$"


def _draw_lightcurve(ax, model_flux_fn, flat, flat_logp, defs, data,
                     component_flux_fn=None, n_cred=100, seed=0, xlabel=True,
                     offset_base=None):
    'Draw the main light-curve body on a given ax (staggered per band + credible band + component dashed lines). Returns (best_theta, nus, band_colors) for reuse by ratio subplots etc.'
    rng = np.random.default_rng(seed)
    t_min, t_max = data["t_sec"].min(), data["t_sec"].max()
    t_grid = np.logspace(np.log10(t_min / 3), np.log10(t_max * 3), 200)
    nus = np.sort(data["nu_hz"].unique())

    def grid_flux(theta):
        p = _to_physical(theta, defs)
        return np.array([model_flux_fn(p, t_grid, np.full_like(t_grid, nu))
                         for nu in nus])

    best_theta = flat[np.argmax(flat_logp)]
    best_curve = grid_flux(best_theta)
    idx = rng.choice(len(flat), size=min(n_cred, len(flat)), replace=False)
    sample_curves = np.array([grid_flux(flat[i]) for i in idx])
    lo_band = np.percentile(sample_curves, 16, axis=0)
    hi_band = np.percentile(sample_curves, 84, axis=0)

    # Each component's light curve at the best-fit parameters (one set per frequency)
    comp_curves = {}
    if component_flux_fn is not None:
        p_best = _to_physical(best_theta, defs)
        labels = list(component_flux_fn(p_best, t_grid[:1], np.full(1, nus[0])).keys())
        comp_curves = {lab: np.empty((len(nus), len(t_grid))) for lab in labels}
        for j, nu in enumerate(nus):
            for lab, arr in component_flux_fn(
                    p_best, t_grid, np.full_like(t_grid, nu)).items():
                comp_curves[lab][j] = arr

    comp_styles = ["--", "-.", ":"]

    # Band colors: the ascending-frequency index uniformly normalized to 0-1 and mapped onto the Spectral colormap
    # (Spectral's low end = red, high end = blue-violet, i.e. low frequency redder, high frequency bluer)
    cmap = matplotlib.colormaps["Spectral"]
    band_colors = [cmap(j / max(len(nus) - 1, 1)) for j in range(len(nus))]
    offsets = _band_offsets(nus, offset_base)      # Segment baselines + sequential ×10 within a segment
    y_floor = np.inf   # Used to set the y-axis lower bound (looking only at total flux and data, ignoring tiny component tails)
    for j, nu in enumerate(nus):
        color = band_colors[j]
        sub = data[data["nu_hz"] == nu]
        label = _offset_label(str(sub["band_label"].iloc[0]), offsets[j])
        det = sub[sub["f_nu_cgs"] > 0]
        ul = sub[sub["f_nu_cgs"] == 0]
        ax.errorbar(det["t_sec"], det["f_nu_cgs"] / mJy * offsets[j],
                    yerr=det["f_nu_err_cgs"] / mJy * offsets[j],
                    fmt="o", ms=4, color=color, label=label, zorder=3)
        if len(ul):
            ax.errorbar(ul["t_sec"], ul["f_nu_err_cgs"] / mJy * offsets[j],
                        yerr=0.3 * ul["f_nu_err_cgs"] / mJy * offsets[j],
                        fmt="v", color=color, uplims=True, zorder=3)
        ax.fill_between(t_grid, lo_band[j] / mJy * offsets[j],
                        hi_band[j] / mJy * offsets[j], color=color, alpha=0.25)
        ax.plot(t_grid, best_curve[j] / mJy * offsets[j], color=color, lw=1.2)
        for k, (lab, curves) in enumerate(comp_curves.items()):
            ax.plot(t_grid, curves[j] / mJy * offsets[j], color=color, lw=0.9,
                    ls=comp_styles[k % len(comp_styles)], alpha=0.8)
        band_tot = best_curve[j] / mJy * offsets[j]
        band_pos = band_tot[band_tot > 0]
        if len(band_pos):   # Skip when the band's model flux is all <= 0, avoiding min() on an empty array
            y_floor = min(y_floor, band_pos.min(),
                          (det["f_nu_cgs"].min() / mJy * offsets[j])
                          if len(det) else np.inf)
    if np.isfinite(y_floor):
        ax.set_ylim(bottom=y_floor * 0.3)   # Trim the insignificant small-value tails of component curves
    ax.set_xscale("log")
    ax.set_yscale("log")
    if xlabel:
        ax.set_xlabel("t [s]")
    ax.set_ylabel(r"$F_\nu$ [mJy] (offset by $10^j$)")
    band_legend = ax.legend(fontsize=8, ncol=2, loc="lower left")
    ax.add_artist(band_legend)
    # Line-style legend: solid = total flux, dashed = each component
    from matplotlib.lines import Line2D
    style_handles = [Line2D([], [], color="k", lw=1.2, ls="-", label="total")]
    style_handles += [
        Line2D([], [], color="k", lw=0.9, ls=comp_styles[k % len(comp_styles)],
               label=lab)
        for k, lab in enumerate(comp_curves)
    ]
    if comp_curves:
        ax.legend(handles=style_handles, fontsize=8, loc="upper right",
                  title="best-fit components", title_fontsize=8)
    return best_theta, nus, band_colors


def plot_lightcurve(model_flux_fn, flat, flat_logp, defs, data, outpath,
                    component_flux_fn=None, n_cred=100, seed=0, offset_base=None):
    'Plot the light curve grouped by frequency (staggered per-band style): solid line = best-fit total flux (highest posterior), shading = posterior 68% credible interval, arrows = upper limits; when component_flux_fn is given, overlay each component of the best fit with different dash styles (e.g. forward/reverse shock); component curves share the band color and are distinguished by line style. Offsets: offset_base may specify the baselines of {"radio","optical","xray"} separately (see _band_offsets). model_flux_fn(params, t, nu) -> total flux array; component_flux_fn(params, t, nu) -> {成分名: 流量数组}, both with the same definition as at fitting time.'
    fig, ax = plt.subplots(figsize=(9, 6.5))
    _draw_lightcurve(ax, model_flux_fn, flat, flat_logp, defs, data,
                     component_flux_fn=component_flux_fn, n_cred=n_cred, seed=seed,
                     offset_base=offset_base)
    fig.savefig(outpath, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_lightcurve_with_ratio(model_flux_fn, flat, flat_logp, defs, data, outpath,
                               component_flux_fn=None, n_cred=100, seed=0,
                               offset_base=None):
    'Two-subplot version: the top plot = the same light-curve plot as plot_lightcurve; the bottom plot = a narrow strip sharing the x-axis, showing the (data / best-fit model) ratio of each band\'s detected points, with a horizontal line at ratio=1 as the "perfect match" reference. Upper-limit points (flux=0) do not take part in the ratio.'
    fig, (ax, ax_r) = plt.subplots(
        2, 1, figsize=(9, 8), sharex=True,
        gridspec_kw=dict(height_ratios=[3, 1.2], hspace=0.06))
    best_theta, nus, band_colors = _draw_lightcurve(
        ax, model_flux_fn, flat, flat_logp, defs, data,
        component_flux_fn=component_flux_fn, n_cred=n_cred, seed=seed,
        xlabel=False, offset_base=offset_base)
    plt.setp(ax.get_xticklabels(), visible=False)

    # The best-fit model's flux at each data point (paired evaluation requires ascending time; the data are already time-sorted)
    p_best = _to_physical(best_theta, defs)
    f_mod = np.asarray(model_flux_fn(p_best, data["t_sec"].values,
                                     data["nu_hz"].values), dtype=float)
    nu_index = {nu: j for j, nu in enumerate(nus)}
    det = (data["f_nu_cgs"].values > 0) & np.isfinite(f_mod) & (f_mod > 0)
    ratio = data["f_nu_cgs"].values[det] / f_mod[det]
    ratio_err = data["f_nu_err_cgs"].values[det] / f_mod[det]
    colors = [band_colors[nu_index[nu]] for nu in data["nu_hz"].values[det]]
    ax_r.axhline(1.0, color="k", lw=1.0, zorder=1)
    for x, y, ye, c in zip(data["t_sec"].values[det], ratio, ratio_err, colors):
        ax_r.errorbar(x, y, yerr=ye, fmt="o", ms=3.5, color=c, zorder=2)
    ax_r.set_yscale("log")
    if len(ratio):
        lo, hi = np.percentile(ratio, [1, 99])
        ax_r.set_ylim(min(0.5, lo / 2), max(2.0, hi * 2))  # Always include ratio=1
    ax_r.set_ylabel("data / model")
    ax_r.set_xlabel("t [s]")
    fig.savefig(outpath, dpi=150, bbox_inches="tight")
    plt.close(fig)


def save_products(outdir, flat, flat_logp, defs, names, data, model_flux_fn,
                  header_lines=(), component_flux_fn=None, with_ratio=True,
                  offset_base=None, logp_max=None, warning_list=None):
    'Generate metrics.txt, corner_plot.png, and one light-curve image. with_ratio=True selects lc_ratio_plot.png (light curve + data/model ratio); otherwise lc_plot.png is written. Plotting failures are isolated and appended to warning_list so they do not discard a completed fit or suppress the other products. offset_base may specify the offset baselines of radio/optical/xray bands separately (see _band_offsets). logp_max may be given the full-chain maximum logp (used for chi2_min; defaults to the maximum of the post-burn-in samples).'
    phys = np.column_stack([
        10.0 ** flat[:, i] if d.scale == Scale.log else flat[:, i]
        for i, d in enumerate(defs)
    ])
    best = phys[np.argmax(flat_logp)]
    med = np.percentile(phys, 50, axis=0)
    lo68 = np.percentile(phys, 16, axis=0)
    hi68 = np.percentile(phys, 84, axis=0)
    metrics = compute_metrics(flat_logp, len(data), len(defs), logp_max=logp_max)

    lines = list(header_lines)
    lines += [
        "",
        "======== 评价指标 ========",
        f"chi2_min     = {metrics['chi2_min']:.2f}",
        f"n_data       = {metrics['n_data']}",
        f"n_free_param = {metrics['n_free_params']}",
        f"dof          = {metrics['dof']}",
        f"reduced chi2 = {metrics['reduced_chi2']:.3f}",
        f"BIC          = {metrics['BIC']:.2f}",
        f"AIC          = {metrics['AIC']:.2f}",
        "",
        "======== 参数估计 (median +1σ/-1σ, 以及最佳拟合) ========",
    ]
    for n, b, m, lo, hi in zip(names, best, med, lo68, hi68):
        lines.append(f"{n:>12s} = {m:.4g} (+{hi-m:.3g} / -{m-lo:.3g})   best = {b:.4g}")
    txt = "\n".join(lines) + "\n"
    with open(os.path.join(outdir, "metrics.txt"), "w") as f:
        f.write(txt)
    print(txt)

    def generate(label, fn):
        try:
            fn()
        except Exception as exc:
            if warning_list is not None:
                warning_list.append(f"{label} generation failed: {exc}")

    generate("Corner plot", lambda: plot_corner(
        flat, defs, names, os.path.join(outdir, "corner_plot.png")))
    if with_ratio:
        generate("Light-curve ratio plot", lambda: plot_lightcurve_with_ratio(
            model_flux_fn, flat, flat_logp, defs, data,
            os.path.join(outdir, "lc_ratio_plot.png"),
            component_flux_fn=component_flux_fn, offset_base=offset_base))
    else:
        generate("Light-curve plot", lambda: plot_lightcurve(
            model_flux_fn, flat, flat_logp, defs, data,
            os.path.join(outdir, "lc_plot.png"),
            component_flux_fn=component_flux_fn, offset_base=offset_base))
    return metrics
