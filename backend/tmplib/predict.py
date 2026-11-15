"""API-6 orchestration: one template curve, validated, graded, disclosed.

Pipeline (design doc 02 §3.4, §5):

1. Q-1/Q-3/Q-4/Q-5/Q-6/Q-9/Q-11 validation -- everything finite, closed
   vocabularies, sizes capped *before* the engine is touched (ST-2).
2. Staleness gate: the engine-input axis must be clean or the read refuses
   (E-12; A-3 -- a read never rebuilds).
3. F-24: relocation below the engine's low-z floor needs an explicit mu /
   d_L_Mpc or allow_low_z (E-11); a caller-supplied mu becomes the distance.
4. F-27: explicit epochs are clipped to the surface's rest window instead of
   refused whole; the overlap is evaluated by the engine untouched (T-08).
5. F-05'/IA-14: time_origin is resolved and provenance-labelled here, server
   side (ST-17: suggestions carry their source and are never auto-applied).
6. The response carries the engine's meta verbatim (F-54), NaN -> null at the
   boundary with a domain reason (F-55), and the Δμ disclosure (POS-9/F-46).

ST-1: no DB session is held anywhere in this module -- the catalogue
counterpart row arrives as a plain dict (`catalog`), fetched and closed by the
caller before we run.
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

import numpy as np

from . import domain, engine, guard, mudelta, paths

#: host-side caps (§7); engine thresholds are read live via engine.limits()
MAX_POINTS = 512          # C_MAX_POINTS: requested epoch list
POINTS_MAX = 1200         # C_POINTS_MAX: n_times clamp (F-44)
SAME_Z_TOL = 1e-6         # C_SAME_Z_TOL


class TLError(Exception):
    """One API error: stable code + HTTP status + Chinese message + context."""

    def __init__(self, code: str, http: int, message: str, **context):
        super().__init__(message)
        self.code, self.http, self.message, self.context = code, http, message, context


# ── validation helpers (Q-3: one finite-float parser at the boundary) ────────

def _finite(value, name: str) -> float:
    # bool explicitly refused (review P3-5): float(True)==1.0, otherwise z=true would pass as z=1
    if isinstance(value, bool):
        raise TLError("TL_PARAM_NOT_FINITE", 400,
                      f"{name} must be a finite number, got the boolean {value!r}")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise TLError("TL_PARAM_NOT_FINITE", 400,
                      f"{name} must be a finite number, got {value!r}") from None
    if not math.isfinite(v):
        raise TLError("TL_PARAM_NOT_FINITE", 400,
                      f"{name} must be a finite number, got {value!r}")
    return v


def _opt_finite(value, name: str):
    return None if value is None else _finite(value, name)


def _epoch_list(value, name: str) -> list[float] | None:
    """Q-5: non-empty, finite, <= MAX_POINTS, ascending-deduplicated."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value:
        raise TLError("TL_PARAM_NOT_FINITE", 400, f"{name} must be a non-empty numeric list")
    out = sorted({_finite(v, name) for v in value})
    if len(out) > MAX_POINTS:
        raise TLError("TL_QUOTA", 400,
                      f"The length of {name} ({len(out)}) exceeds the upper limit {MAX_POINTS} (not truncated)",
                      limit=MAX_POINTS, got=len(out))
    return out


def _reddening(body: dict):
    """Q-9: build the engine Reddening from the request's reddening block."""
    spec = body.get("reddening")
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise TLError("TL_INCONSISTENT_ARGS", 400, 'reddening must be an object')
    cs = engine.require()
    law_name = spec.get("law", "grey")
    if law_name == "grey":
        law = cs.GreyLaw()
    elif law_name == "ccm89":
        law = cs.Ccm89Law()
    elif law_name == "powerlaw":
        beta = spec.get("beta")
        if beta is None:
            raise TLError("TL_DECLARE_MISSING", 400,
                          'reddening.law=powerlaw requires beta (this law has no reference-ledger entry; β is provided by the caller, who must justify it)')
        law = cs.PowerLawLaw(_finite(beta, "reddening.beta"))
    else:
        raise TLError("TL_INCONSISTENT_ARGS", 400,
                      f"reddening.law must be grey/ccm89/powerlaw, got {law_name!r}")
    r_v = _opt_finite(spec.get("r_v"), "reddening.r_v")
    if r_v is not None and r_v <= 0:
        raise TLError("TL_PARAM_NOT_FINITE", 400, 'reddening.r_v must be > 0')
    mw = _opt_finite(spec.get("mw_ebv"), "reddening.mw_ebv") or 0.0
    host = _opt_finite(spec.get("host_ebv"), "reddening.host_ebv") or 0.0
    if mw < 0 or host < 0:
        raise TLError("TL_PARAM_NOT_FINITE", 400, 'The E(B-V) of reddening must be ≥ 0')
    return cs.Reddening(mw_E_B_V=mw, host_E_B_V=host,
                        r_v_mw=r_v or 3.1, r_v_host=r_v or 3.1, law=law)


# ── time origin (F-05' / IA-14 / ST-17 / Q-11) ───────────────────────────────

def _epoch_zero(spec) -> dict:
    return (spec.photometry.get("time") or {}).get("epoch_zero") or {}


def _effective_ez_unit(spec) -> str | None:
    ez = _epoch_zero(spec)
    return ez.get("unit") or (spec.photometry.get("time") or {}).get("unit")


def _first_point_mjd(spec, root: Path) -> float | None:
    """For epoch_zero.kind=first_point: the table's minimum time as an MJD.

    Only readable when the time column is already MJD (both shipped
    first_point templates are); otherwise the absolute zero is unknowable
    here and reported as null rather than guessed (ST-17).
    """
    if (_effective_ez_unit(spec)) != "mjd":
        return None
    import pandas as pd
    candidates = spec.photometry_paths(root)
    csv = next((c for c in candidates if c.is_file()), None)
    if csv is None:
        return None
    col = (spec.photometry.get("time") or {}).get("column", "time")
    try:
        return float(pd.read_csv(csv, usecols=[col])[col].min())
    except Exception:
        return None


def catalog_t0_mjd(catalog: dict | None) -> float | None:
    """The counterpart's transients.t0 as MJD (DB column is a naive UTC datetime)."""
    if not catalog:
        return None
    t0 = catalog.get("t0")
    if t0 is None:
        return None
    if isinstance(t0, datetime):
        return (t0 - datetime(1858, 11, 17)).total_seconds() / 86400.0
    if isinstance(t0, (int, float)):
        return float(t0)
    return None


def resolve_time_origin(spec, user_mjd, catalog, root: Path) -> dict:
    """The §4.2 `time_origin` block.  Six kinds (IA-14):

    user-supplied (the caller's MJD) / epoch-zero-value (manifest declares an
    absolute MJD zero) / epoch-zero-source (zero is relative; absolute date
    lives only in source prose) / table-first-row (first_point manifest) /
    catalog-t0 (zero taken from the catalogue counterpart's t0) / event-t0
    (catalogue sources' default -- never produced for a template curve).

    Suggestions are labelled with their provenance and never auto-applied
    (ST-17).  `first_point` + blank input answers 200 with the offset, it does
    not refuse (Q-11); refusal needs an explicit event-t0 demand (E-24, in
    predict_curve).
    """
    ez = _epoch_zero(spec)
    ez_kind = ez.get("kind")
    ez_source = ez.get("source", "")
    cat_mjd = catalog_t0_mjd(catalog)
    cat_id = (catalog or {}).get("id")

    out = {"value_mjd": user_mjd, "kind": None, "source": ez_source,
           "suggested_mjd": None, "suggested_source": None, "t_zero_mjd": None}

    if ez_kind == "first_point":
        out["kind"] = "table-first-row"
        zero = _first_point_mjd(spec, root)
        out["t_zero_mjd"] = zero
        if cat_mjd is not None:
            out["suggested_mjd"] = cat_mjd
            out["suggested_source"] = (f"transients.t0 of {cat_id} (looked up from the library; the template declares no absolute date)")
            if zero is not None:
                out["offset_vs_catalog_t0_days"] = round(zero - cat_mjd, 4)
    elif ez_kind == "fixed" and _effective_ez_unit(spec) == "mjd":
        out["kind"] = "epoch-zero-value"
        out["t_zero_mjd"] = float(ez.get("value"))
        out["suggested_mjd"] = float(ez.get("value"))
        out["suggested_source"] = 'epoch_zero.value declaration'
    else:  # fixed with a relative unit (day/s): the zero is relative
        out["kind"] = "epoch-zero-source"
        if cat_mjd is not None:
            out["t_zero_mjd"] = cat_mjd
            out["suggested_mjd"] = cat_mjd
            out["suggested_source"] = (f"transients.t0 of {cat_id} (looked up from the library; the template declares no absolute date)")
    if cat_mjd is not None:
        out["catalog_t0_mjd"] = cat_mjd

    if user_mjd is not None:
        out["kind"] = "user-supplied"
        out["source"] = f"User-entered reference epoch MJD {user_mjd}"
    return out


# ── the curve ────────────────────────────────────────────────────────────────

def _sanitize(obj):
    """F-55: NaN/Inf -> None at the boundary; numpy -> plain python."""
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [_sanitize(v) for v in obj.tolist()]
    if isinstance(obj, (np.floating, np.integer)):
        obj = obj.item()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def predict_curve(body: dict, *, catalog: dict | None = None,
                  root: str | Path | None = None,
                  rows_live_hash: str | None = None) -> dict:
    """Validate -> gate -> predict -> grade.  Raises TLError on refusal.

    `rows_live_hash`: the 7th fingerprint recomputed by the route layer from a
    short, already-closed DB session (F-52/ST-1); None = unverifiable, noted
    not refused."""
    base = Path(root) if root is not None else paths.library_root()
    avail = engine.available(base)
    if not avail["ok"]:
        raise TLError("TL_ENGINE_UNAVAILABLE", 409,
                      "K 改正引擎当前不可用（"
                      + "; ".join(r["detail"] for r in avail["reasons"]) + "）",
                      reasons=[r["code"] for r in avail["reasons"]])
    cs = engine.require()

    # Q-1: id shape and existence.
    tid = body.get("template_id")
    if not isinstance(tid, str) or not paths.valid_id(tid):
        raise TLError("TL_TEMPLATE_UNKNOWN", 404, f"Invalid template id: {tid!r}")
    known = cs.manifests(base)
    if tid not in known:
        raise TLError("TL_TEMPLATE_UNKNOWN", 404,
                      f"Template {tid!r} does not exist (available: {', '.join(sorted(known))})",
                      available=sorted(known))
    spec = cs.TemplateSpec.from_yaml(known[tid])  # ST-7: directed read

    band = body.get("band")
    if not isinstance(band, str) or not band:
        raise TLError("TL_PARAM_NOT_FINITE", 400, 'band is required and must be non-empty (case-sensitive)')

    z = _opt_finite(body.get("z"), "z")
    if z is None:
        z = float(spec.z)
    if z < 0:
        raise TLError("TL_PARAM_NOT_FINITE", 400, f"z must be ≥ 0, got {z}")

    mode = body.get("mode", "auto")
    if mode not in ("auto", "band", "mono"):
        raise TLError("TL_INCONSISTENT_ARGS", 400,
                      f"mode must be auto/band/mono, got {mode!r}")

    # time_origin: null (= the template's own T0) or a finite positive MJD (Q-4).
    time_origin_raw = body.get("time_origin")
    user_mjd = None
    if time_origin_raw is not None:
        user_mjd = _finite(time_origin_raw, "time_origin")
        if user_mjd <= 0:
            raise TLError("TL_PARAM_NOT_FINITE", 400,
                          'time_origin must be a positive MJD or null')

    # Q-11: only an explicit event-t0 demand on a first_point template refuses.
    if (body.get("require_time_origin_kind") == "event-t0"
            and _epoch_zero(spec).get("kind") == "first_point"):
        alts = sorted(t for t, p in known.items()
                      if (_epoch_zero_safe(cs, p).get("kind")) != "first_point")
        raise TLError("TL_TIME_ORIGIN_UNAVAILABLE", 409,
                      f"The zeropoint of template {tid} is the earliest row in the table, not the event time; it can be left empty (compare by shape) or another template can be used instead",
                      epoch_zero_kind="first_point",
                      suggested_mjd=catalog_t0_mjd(catalog),
                      alternatives=alts)

    # F-24: below the low-z floor the distance must be declared, not defaulted.
    lim = engine.limits()
    allow_low_z = bool(body.get("allow_low_z"))
    mu_in = _opt_finite(body.get("mu"), "mu")
    d_l_in = _opt_finite(body.get("d_l_mpc"), "d_l_mpc")
    relocated = abs(z - spec.z) > SAME_Z_TOL
    declared = spec.distance or {}
    declared_low_ok = (not relocated and declared.get("kind") != "cosmological") \
        or (not relocated and bool(declared.get("allow_low_z")))
    if z < lim["low_z"] and not declared_low_ok:
        if mu_in is None and d_l_in is None and not allow_low_z:
            raise TLError("TL_LOW_Z_DISTANCE", 409,
                          f"z={z:g} < {lim['low_z']:g}: the distance uncertainty from the peculiar velocity is larger than the cosmology itself, so the cosmological d_L is not a measurement here. Please give mu / d_l_mpc, or set allow_low_z=true explicitly (TXT-13)",
                          z=z, low_z=lim["low_z"])

    # Q-6: extrapolation is opt-in and acknowledged.
    extrapolation = body.get("extrapolation", "reject")
    if extrapolation not in ("reject", "linear"):
        raise TLError("TL_INCONSISTENT_ARGS", 400,
                      f"extrapolation must be reject/linear, got {extrapolation!r}")
    if extrapolation == "linear" and not body.get("advanced_ack"):
        raise TLError("TL_INCONSISTENT_ARGS", 400,
                      'extrapolation=linear requires advanced_ack=true (extrapolation is not open by default, F-28)')

    # Q-5 + F-44: epoch list cap (no silent truncation); n_times clamp is echoed.
    times_rest = _epoch_list(body.get("times_rest_days"), "times_rest_days")
    times_obs = _epoch_list(body.get("times_obs_days"), "times_obs_days")
    if times_rest is not None and times_obs is not None:
        raise TLError("TL_INCONSISTENT_ARGS", 400,
                      'Only one of times_rest_days and times_obs_days can be given')
    n_times_req = body.get("n_times", 300)
    if not isinstance(n_times_req, (int, float)) or isinstance(n_times_req, bool) \
            or not math.isfinite(n_times_req) or int(n_times_req) < 1:
        raise TLError("TL_PARAM_NOT_FINITE", 400, 'n_times must be a positive integer')
    n_times = min(int(n_times_req), POINTS_MAX)
    n_times_clamped = n_times != int(n_times_req)

    reddening = _reddening(body)

    # Staleness gate (E-12): a read refuses a stale surface, never rebuilds (A-3).
    from chromashift import registry
    npz = base / "data" / "surfaces" / f"{tid}.npz"
    stale = registry.stale_reasons(npz, spec, base)
    if stale:
        raise TLError("TL_STALE", 409,
                      f"The surface of template {tid} is stale ({', '.join(stale)}); rebuild it first",
                      stale_because={"engine_inputs": stale,
                                     "catalog_rows": None, "filter_vendor": None})

    # The item-7 fingerprint (F-52): catalog-row drift ⇒ the same E-12 refusal. The route layer already
    # computed the live hash with a short session and passed it in (ST-1); not passed = unbound/catalog temporarily unreachable, noted without refusing.
    lib = None
    try:
        lib = paths.read_library(base)
    except ValueError:
        pass
    entry = (lib or {}).get("templates", {}).get(tid) or {}
    recorded_rows = entry.get("rows_sha256")
    notes = []
    if recorded_rows and entry.get("extract"):
        if rows_live_hash is None:
            notes.append('Fingerprint item 7 (catalog rows) was not verified this time: no library binding, or the library is temporarily unreachable')
        elif rows_live_hash != recorded_rows:
            raise TLError("TL_STALE", 409,
                          f"The frozen row set of template {tid} does not match the library's current data (rows_sha256 drift, CA-11): re-fetch the data and re-declare (wizard rebuild)",
                          stale_because={"engine_inputs": [],
                                         "catalog_rows": ["rows-drifted"],
                                         "filter_vendor": None})

    # The surface is needed for the F-27 clip; the cached load is sha-guarded.
    surf = engine.load_surface_cached(tid, base)
    one_plus = 1.0 + z
    clipped: list[float] = []
    if times_rest is not None:
        times_obs_days = np.asarray(times_rest, float) * one_plus  # T-06
    elif times_obs is not None:
        times_obs_days = np.asarray(times_obs, float)
    else:
        times_obs_days = None
    if times_obs_days is not None:
        kept, dropped = domain.clip_to_window(times_obs_days, surf.t_valid, one_plus)
        clipped = [float(v) for v in dropped]
        if kept.size == 0:
            raise TLError("TL_OUT_OF_DOMAIN", 409,
                          f"All requested times fall outside the template's validity window t∈[{surf.t_valid[0]:g}, {surf.t_valid[1]:g}] days (rest frame)",
                          t_valid_days=[float(surf.t_valid[0]), float(surf.t_valid[1])],
                          clipped_epochs=clipped)
        times_obs_days = kept

    distance = None
    if mu_in is not None:
        distance = cs.Distance.from_distance_modulus(mu_in, z, source="api caller mu")
    elif d_l_in is not None:
        distance = cs.Distance(d_L_Mpc=d_l_in, kind="measured", z=z,
                               source="api caller d_L_Mpc")
    elif allow_low_z and z < lim["low_z"] and not declared_low_ok:
        # F-24's release must enter the engine with the distance object: the engine builds distances itself for relocated / declared-cosmological
        # templates without allow_low_z (template.py); without constructing it explicitly here,
        # the host-side validation above is a dead switch.
        distance = cs.Distance.cosmological_at(z, allow_low_z=True)

    pred = cs.predict_template(tid, band, z=z, root=base,
                               times_obs_days=times_obs_days,
                               n_times=n_times, mode=mode, reddening=reddening,
                               distance=distance,
                               extrapolation=extrapolation)

    # ST-15/E-20: vendor drift does not block (the engine's snapshot-based numbers stay self-consistent), but it must surface with each curve
    # (review P3-3: previously only API-1/13 saw it; prediction/export responses never saw CA-01).
    vendor_note = None
    try:
        vendor = guard.vendor_axis(base)
    except Exception:
        vendor = {"ok": None}
    vendor_alert = []
    if vendor.get("ok") is False:
        vendor_alert.append("CA-01")
        vendor_note = vendor.get("message") or 'The filter vendor snapshot does not match the current file'

    t_origin = resolve_time_origin(spec, user_mjd, catalog, base)
    dom = domain.judge(pred, requested_mode=mode, clipped_epochs=clipped,
                       time_origin_kind=t_origin["kind"], spec=spec,
                       t_valid=surf.t_valid)
    if dom["absolute_mag_reference"] == "out-of-coverage":
        # F-55: the NaN columns must be explained at the boundary.
        if "out-of-coverage" not in dom["reasons"]:
            dom["reasons"].append("out-of-coverage")

    points = {
        "time_obs_days": pred.time_obs_days,
        "time_obs_s": pred.time_obs_days * 86400.0,
        "mag_AB": pred.mag,
        "M_abs_AB": pred.absolute_mag,
        "K_mag": pred.k_correction,
        "mag_AB_err": None,
        "stretch": None,
    }
    # ST-9: the reference-epoch shift is server arithmetic.  rel seconds need
    # the template zero's absolute MJD; absent that, the key is omitted.
    if user_mjd is not None and t_origin.get("t_zero_mjd") is not None:
        points["time_rel_s"] = ((pred.time_obs_days
                                 - (user_mjd - t_origin["t_zero_mjd"])) * 86400.0)

    mu = None
    try:
        mu = mudelta.compute_mu(spec, catalog, entry)
    except Exception:
        mu = None  # A μ disclosure failure does not drag down the curve itself (IA-3's spirit)

    curve = {
        "kind": "template-prediction",
        "template_id": tid,
        "transient_id": mudelta.counterpart_of(tid, entry),
        "band": band, "mode": pred.mode, "z": z,
        "relocated": bool(pred.meta.get("relocated")),
        "time_origin": t_origin,
        "domain": dom,
        "mu": mu,
        "distance_modulus": float(pred.distance_modulus),
        "points": points,
        "meta": dict(pred.meta),          # F-54: verbatim 21-key passthrough
        "warnings": list(pred.warnings),
        "alerts": dom["alerts"] + vendor_alert,
    }
    if vendor_note:
        notes.append(vendor_note)
    if n_times_clamped:
        notes.append(f"n_times has been clamped to {POINTS_MAX} (requested {int(n_times_req)}, F-44)")
    return {
        "code": "TL_OK",
        "curve": _sanitize(curve),
        "provenance": {
            "engine_version": engine.version(),
            "engine_code_sha256": engine.code_sha256(),
            "cosmology": engine.cosmology(),
            "backend": "in-process",
            "host_n_times_applied": n_times,
            "host_max_points": MAX_POINTS,
        },
        "notes": notes,
    }


def _epoch_zero_safe(cs, yaml_path) -> dict:
    try:
        return _epoch_zero(cs.TemplateSpec.from_yaml(yaml_path))
    except Exception:
        return {}
