"""API-8 orchestration (S3): up to 8 template curves + up to 8 sources under
the partial-success protocol (A-6 -- the request itself is only 400 when its
own shape/quota is invalid; any single curve/source failure marks that entry
`state: error` and leaves the rest alone).

Curve kinds (§4.2):
  * ``template-prediction`` -- delegated to P1's ``predict.predict_curve``
    verbatim (same staleness gates, same grading).
  * ``kcorrected-measured`` -- the S3 core (F-21'): for a source that has a
    template, every qualified catalogue row becomes
    ``M_meas = m_AB − μ_engine − K`` with K taken from the source's own
    surface at the same observed epoch and μ always the engine value (the
    catalogue gext_distmod only appears as the Δμ cross-check, POS-9).
    Rows are F-06'-cleaned: discards dropped and counted, upper limits
    listed separately, epochs outside t_valid clipped per point (same
    semantics as the template layer).  Vega-system rows are converted to AB
    server-side with the engine's ``SystemConverter`` (ST-9).
  * ``measured`` -- the same F-06' cleaning without any engine call, so the
    frontend can draw raw points under one protocol.

ST-1/A-8: this module never opens a DB session -- catalogue rows and source
metadata are fetched by the route layer inside one short, already-closed
session and passed in as plain data; engine calls happen afterwards.
T-29: nothing here changes the existing compare-page flux/absmag paths --
the cleaning applies only inside this new API.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path

import numpy as np

from . import engine, extract, guard, mudelta, paths, predict as tl_predict

log = logging.getLogger(__name__)   # ST-10: "recorded" must mean an actual record

MAX_CURVES = 8          # Q-8
MAX_SOURCES = 8         # Q-8

#: transient -> template resolution order: explicit request pair first, then
#: the library's own bindings (wizard entries carry transient_id; the four
#: catalog-derived shipped entries carry extract.transient_id; COUNTERPARTS
#: is the shipped-name fallback, F-19).
_SOURCE_TEMPLATE_CODES = {
    "no-template": "TL_NO_TEMPLATE_FOR_SOURCE",
    "unknown": "TL_TRANSIENT_UNKNOWN",
}


def validate_request(body) -> dict:
    """Q-8/A-6: shape + quota, before any DB or engine touch."""
    if not isinstance(body, dict):
        raise tl_predict.TLError("TL_INCONSISTENT_ARGS", 400,
                                 'The request body must be a JSON object')
    curves = body.get("curves") or []
    sources = body.get("sources") or []
    if not isinstance(curves, list) or not isinstance(sources, list):
        raise tl_predict.TLError("TL_INCONSISTENT_ARGS", 400,
                                 'curves/sources must be arrays')
    if len(curves) > MAX_CURVES:
        raise tl_predict.TLError(
            "TL_QUOTA", 400,
            f"{len(curves)} template curves exceeds the upper limit {MAX_CURVES} (not truncated, E-04)",
            limit=MAX_CURVES, got=len(curves))
    if len(sources) > MAX_SOURCES:
        raise tl_predict.TLError(
            "TL_QUOTA", 400,
            f"{len(sources)} sources exceeds the upper limit {MAX_SOURCES} (not truncated, E-04)",
            limit=MAX_SOURCES, got=len(sources))
    if not curves and not sources:
        raise tl_predict.TLError("TL_INCONSISTENT_ARGS", 400,
                                 'Give at least one of curves and sources')
    for i, c in enumerate(curves):
        if not isinstance(c, dict) or not c.get("template_id") or not c.get("band"):
            raise tl_predict.TLError(
                "TL_INCONSISTENT_ARGS", 400,
                f"curves[{i}] requires template_id and band")
    for i, s in enumerate(sources):
        if not isinstance(s, dict) or not s.get("transient_id"):
            raise tl_predict.TLError(
                "TL_INCONSISTENT_ARGS", 400,
                f"sources[{i}] requires transient_id")
    return {"curves": curves, "sources": sources,
            "include_measured": bool(body.get("include_measured", True))}


def _err_entry(kind, *, code, message, **ids):
    return {"kind": kind, "state": "error",
            "error": {"code": code, "message": message}, **ids}


def _engine_entry(kind, exc, **ids):
    "E-30: engine exceptions are dispatched by code into partial-success entries (review P1-1: previously everything was TL_INTERNAL, and E_DOMAIN/E_FILTER's code and context were both lost in API-8, so the frontend could not render a domain-verdict card). Unknown engine codes are logged per ST-10 and still given TL_INTERNAL."
    mapped = engine.ENGINE_CODE_MAP.get(exc.code)
    if mapped is None:
        log.error('tmplib compare unmapped engine error: %r', exc)
        return _err_entry(kind, code="TL_INTERNAL",
                          message='Internal engine error (logged)', **ids)
    entry = _err_entry(kind, code=mapped[0], message=exc.message, **ids)
    if getattr(exc, "context", None):
        entry["error"]["context"] = dict(exc.context)   # E-13: expanded key by key
    return entry


def _template_for_source(transient_id: str, lib: dict) -> str | None:
    """The source's own template id, or None (F-23: such sources cannot be
    K-corrected -- there is no surface to take K from)."""
    best = None
    for tid, entry in (lib.get("templates") or {}).items():
        if entry.get("deleted"):
            continue
        bound = entry.get("transient_id") \
            or (entry.get("extract") or {}).get("transient_id")
        if bound == transient_id and entry.get("origin") == "catalog":
            return tid                     # Wizard entries are the source's own surfaces and take priority
        if bound == transient_id:
            best = best or tid
    if best:
        return best
    for tid, cid in mudelta.COUNTERPARTS.items():
        if cid == transient_id and tid in (lib.get("templates") or {}):
            return tid
    return None


def _split_rows(csv_rows):
    """F-06': detections / upper limits / discard count out of the CSV rowset
    (upperlimit/discard rows are in the CSV but never enter a curve)."""
    det, ul = [], []
    n_discard = 0
    for r in csv_rows:
        if r[6]:
            n_discard += 1
        elif r[5]:
            ul.append(r)
        else:
            det.append(r)
    return det, ul, n_discard


def _stale_gate(tid, spec, root):
    """Same E-12 engine-inputs gate as the predict path (A-3: refuse, never
    rebuild).  Returns the stale list ([] = fresh)."""
    from chromashift import registry
    npz = root / "data" / "surfaces" / f"{tid}.npz"
    try:
        return list(registry.stale_reasons(npz, spec, root) or [])
    except Exception:
        return ["surface-unreadable"]


def kcorrected_measured(transient_id: str, template_id: str, *,
                        transient: dict, rows: list[dict], root: Path) -> dict:
    """F-21': M_meas = m_AB − μ_engine − K for every qualified row of the
    source, K from its own surface at the same observed epoch."""
    cs = engine.require()
    known = cs.manifests(root)
    if template_id not in known:
        raise tl_predict.TLError("TL_TEMPLATE_UNKNOWN", 404,
                                 f"Template {template_id!r} does not exist")
    spec = cs.TemplateSpec.from_yaml(known[template_id])   # ST-7
    stale = _stale_gate(template_id, spec, root)
    if stale:
        raise tl_predict.TLError(
            "TL_STALE", 409,
            f"The surface of template {template_id} is stale ({', '.join(stale)}); rebuild it first",
            stale_because={"engine_inputs": stale,
                           "catalog_rows": None, "filter_vendor": None})
    lib = paths.read_library(root) or {}
    entry = (lib.get("templates") or {}).get(template_id) or {}
    surf = engine.load_surface_cached(template_id, root)
    bank = engine.bank_cached(root)
    z = float(spec.z)
    one_plus = 1.0 + z
    t_lo, t_hi = float(surf.t_valid[0]), float(surf.t_valid[1])

    # R-1 (the author's 2026-10-05 ruling: shift compensation): row epochs are observer-frame seconds relative to the catalog's t0, while
    # the template surface's time axis is relative to the template's own epoch_zero. When the two disagree (the first_point
    # templates sn2002ap/sn2006aj, measured offsets ~1–2 d), both the epoch sent to the engine for K and the t_valid
    # window verdict must first be shifted into the template-zero frame: t_tpl = t_cat − offset
    # (offset = the template zero − the catalog t0, the same convention as predict.resolve_time_origin).
    # A non-zero offset ⇒ alerts/notes surface it (the CA-14 family: time-origin-not-event).
    tz = tl_predict.resolve_time_origin(spec, None, transient, root)
    zero_mjd, cat_mjd = tz.get("t_zero_mjd"), tz.get("catalog_t0_mjd")
    offset_days = (round(float(zero_mjd) - float(cat_mjd), 10)
                   if zero_mjd is not None and cat_mjd is not None else 0.0)

    # The extract recipe: entry-registered values first (F-52's same convention); explicit pairing without a recipe ⇒ raw+drop
    recipe = entry.get("extract") or {}
    try:
        csv_rows, ledger, _ = extract.build_rowset(
            rows,
            rowset=recipe.get("rowset", "raw"),
            null_system_policy=recipe.get("null_system_policy", "drop"),
            declarations={d["band"]: d["system"]
                          for d in recipe.get("declarations") or []},
            bands=recipe.get("bands"),
            registry_ids=frozenset(bank.names()))
    except extract.SourceRejected as e:
        raise tl_predict.TLError(
            "TL_DATA", 422,
            f"null_system_policy=drop-source: {e} ⇒ the whole source is discarded (F-10)")

    det_rows, ul_rows, n_discard = _split_rows(csv_rows)
    conv = cs.SystemConverter(bank)
    dist = spec.distance_obj()
    mu_engine = float(dist.distance_modulus)

    detections, upper_limits, clipped, failed = [], [], [], []
    by_band: dict[str, list] = {}
    for band, t_s, mag, err, system, _ul, _dc in det_rows:
        by_band.setdefault(band, []).append((t_s, mag, err, system))

    for band in sorted(by_band):
        rows_b = by_band[band]
        if band not in surf.bands:
            # Bands not on the surface (catalog rows having more bands than the shipped table is normal) ⇒ the same convention as indomain,
            # without calling the engine (otherwise the whole batch drowns in E_DOMAIN, swamping real edge cases)
            for r in rows_b:
                failed.append({"t_obs_s": r[0], "band": band,
                               "reason": "not-on-surface"})
            continue
        t_obs_days = np.asarray([r[0] / 86400.0 for r in rows_b], float)
        t_rest = (t_obs_days - offset_days) / one_plus      # R-1: the template-zero frame
        in_win = (t_rest >= t_lo) & (t_rest <= t_hi)
        for r, t_r, ok in zip(rows_b, t_rest, in_win):
            if not ok:                        # Marked point by point, not entered into the curve (the template layer's same convention)
                clipped.append({"t_obs_s": r[0], "band": band,
                                "reason": "out-of-t_valid"})
        idx = np.nonzero(in_win)[0]
        if idx.size == 0:
            continue
        # Vega/ST → AB (server-side, ST-9; E_Cfg's bands are recorded whole-band as failed)
        try:
            mags_ab = [float(conv.to_ab(np.asarray([rows_b[i][1]]),
                                        rows_b[i][3], band=band)[0])
                       for i in idx]
        except cs.ChromaShiftError as e:
            for i in idx:
                failed.append({"t_obs_s": rows_b[i][0], "band": band,
                               "reason": f"error:{e.code}"})
            continue
        try:
            pred = cs.predict(surf, bank, dist, band, z=z,
                              times_obs_days=t_obs_days[idx] - offset_days,
                              mode="auto")
        except cs.ChromaShiftError as e:
            for i in idx:
                failed.append({"t_obs_s": rows_b[i][0], "band": band,
                               "reason": f"error:{e.code}"})
            continue
        for j, i in enumerate(idx):
            k = pred.k_correction[j]
            m_ab = mags_ab[j]
            t_s, _mag, err, system = rows_b[i]
            if k is None or not math.isfinite(float(k)):
                failed.append({"t_obs_s": t_s, "band": band,
                               "reason": "k-unavailable(out-of-coverage)"})
                continue
            detections.append({
                "t_obs_s": t_s, "band": band,
                "m_AB": m_ab,
                "m_AB_err": (None if err is None else float(err)),
                "system_in": system,
                "K": float(k), "mode": pred.mode,
                "M_meas": float(m_ab - mu_engine - float(k)),   # F-21'
                "t_rest_s": float(t_rest[i] * 86400.0),
            })

    for band, t_s, mag, err, system, _ul, _dc in ul_rows:
        try:
            m_ab = float(conv.to_ab(np.asarray([mag]), system, band=band)[0])
        except cs.ChromaShiftError:
            m_ab = None
        upper_limits.append({"t_obs_s": t_s, "band": band, "m_AB": m_ab,
                             "system_in": system})

    notes, alerts = [], []
    if offset_days:
        # R-1's shift compensation made visible (the CA-14 family's time-origin-not-event; the same code as P1's domain tier)
        alerts.append("CA-14")
        notes.append(f"The template zeropoint ≠ the library t0 (epoch_zero=first_point, offset {offset_days:+.4g} d): K and the t_valid window are taken at the times after the shift compensation (the R-1 ruling convention, 2026-10-05); t_obs_s is still echoed relative to the library t0, and t_rest_s is in the template-zeropoint system")
    if not (spec.reddening or {}).get("mw_removed"):
        # Same family as P1's domain tier's absolute-mag-not-intrinsic (CA-05): the raw row set's
        # M_meas contains Galactic extinction and is not an intrinsic absolute magnitude
        alerts.append("CA-05")
        notes.append('This template table is not corrected for Galactic extinction (mw_removed=false): M_meas includes Galactic extinction and is not the intrinsic absolute magnitude (consistent with the methodology of the template curves of the same surface)')
    mu = None
    try:
        mu = mudelta.compute_mu(spec, transient, entry)   # The Δμ reference (POS-9)
    except Exception:
        mu = None

    return {
        "kind": "kcorrected-measured",
        "transient_id": transient_id, "template_id": template_id,
        "z": z, "rowset": recipe.get("rowset", "raw"),
        "distance_modulus_engine": mu_engine,
        "mu": mu,
        # R-1: K's evaluation epoch's shift relative to the catalog t0 (the template zero − the catalog t0, in days; 0 = the same zero)
        "k_time_offset_days": offset_days,
        "points": {"detections": detections, "upper_limits": upper_limits,
                   "clipped": clipped, "failed": failed},
        "counts": {
            "rows_total": ledger["total"],
            "detections": len(detections),
            "upper_limits": len(upper_limits),
            "discard": n_discard,
            "clipped": len(clipped),
            "failed": len(failed),
            "rejected": ledger["rejected"],
        },
        "systems_audit": conv.summary(),
        "alerts": alerts,
        "notes": notes,
    }


def measured_series(transient_id: str, *, rows: list[dict], root: Path) -> dict:
    """F-06'-cleaned raw points, no engine call (T-29: this cleaning lives
    only inside API-8).  m_AB conversion is server-side (ST-9)."""
    cs = engine.require()
    bank = engine.bank_cached(root)
    csv_rows, ledger, _ = extract.build_rowset(
        rows, rowset="raw", null_system_policy="drop",
        registry_ids=frozenset(bank.names()))
    det_rows, ul_rows, n_discard = _split_rows(csv_rows)
    conv = cs.SystemConverter(bank)

    def _ab(mag, system, band):
        try:
            return float(conv.to_ab(np.asarray([mag]), system, band=band)[0])
        except cs.ChromaShiftError:
            return None

    return {
        "kind": "measured",
        "transient_id": transient_id,
        "points": {
            "detections": [
                {"t_obs_s": t_s, "band": band, "mag": mag,
                 "mag_err": err, "system_in": system,
                 "m_AB": _ab(mag, system, band)}
                for band, t_s, mag, err, system, _u, _d in det_rows],
            "upper_limits": [
                {"t_obs_s": t_s, "band": band, "mag": mag,
                 "system_in": system, "m_AB": _ab(mag, system, band)}
                for band, t_s, mag, err, system, _u, _d in ul_rows],
        },
        "counts": {
            "rows_total": ledger["total"],
            "detections": len(det_rows),
            "upper_limits": len(ul_rows),
            "discard": n_discard,
            "rejected": ledger["rejected"],
        },
        "systems_audit": conv.summary(),
    }


def run(req: dict, *, source_data: dict, catalogs: dict, rows_hashes: dict,
        root=None) -> dict:
    """The partial-success fan-out.  `source_data` maps transient_id ->
    (transient_dict|None, rows) fetched by the route layer; `catalogs` /
    `rows_hashes` are the predict-path companions keyed by template_id."""
    base = Path(root) if root is not None else paths.library_root()
    cs = engine.require()   # Every branch needs the engine; unavailability is pre-gated by the route layer's available()
    try:
        lib = paths.read_library(base) or {}
    except ValueError:
        lib = {}
    # ST-15/E-20: vendor drift does not block, but every curve touching engine passbands must surface it (CA-01)
    try:
        vendor_ok = guard.vendor_axis(base).get("ok")
    except Exception:
        vendor_ok = None
    curves_out = []

    for item in req["curves"]:
        tid = item.get("template_id")
        try:
            res = tl_predict.predict_curve(
                item, catalog=catalogs.get(tid),
                root=base, rows_live_hash=rows_hashes.get(tid))
            curves_out.append(res["curve"])
        except tl_predict.TLError as e:
            curves_out.append(_err_entry(
                "template-prediction", code=e.code, message=e.message,
                template_id=tid, band=item.get("band")))
        except cs.ChromaShiftError as e:
            curves_out.append(_engine_entry(
                "template-prediction", e, template_id=tid,
                band=item.get("band")))
        except Exception as e:
            log.error('tmplib compare template-curve unknown exception: %r', e)   # ST-10
            curves_out.append(_err_entry(
                "template-prediction", code="TL_INTERNAL",
                message='Internal error (logged)',
                template_id=tid, band=item.get("band")))

    for item in req["sources"]:
        sid = item["transient_id"]
        transient, rows = source_data.get(sid, (None, []))
        if transient is None:
            curves_out.append(_err_entry(
                "measured", code=_SOURCE_TEMPLATE_CODES["unknown"],
                message=f"Source {sid!r} does not exist", transient_id=sid))
            continue
        if req["include_measured"]:
            try:
                curves_out.append(measured_series(sid, rows=rows, root=base))
            except tl_predict.TLError as e:
                curves_out.append(_err_entry(
                    "measured", code=e.code, message=e.message,
                    transient_id=sid))
            except cs.ChromaShiftError as e:
                curves_out.append(_engine_entry("measured", e, transient_id=sid))
            except Exception as e:
                log.error('tmplib compare observed-sequence unknown exception: %r', e)   # ST-10
                curves_out.append(_err_entry(
                    "measured", code="TL_INTERNAL",
                    message='Internal error (logged)', transient_id=sid))
        tid = item.get("template_id") or _template_for_source(sid, lib)
        if not tid:
            # F-23/W-24: template-less sources have no surface to take K from ⇒ marked ✕ row by row, not a request failure
            curves_out.append(_err_entry(
                "kcorrected-measured",
                code=_SOURCE_TEMPLATE_CODES["no-template"],
                message=f"Source {sid} has no template of its own in the template library: there is no surface from which to take K, and this source does not participate in the K-correction (measured points are still given)",
                transient_id=sid))
            continue
        try:
            curves_out.append(kcorrected_measured(
                sid, tid, transient=transient, rows=rows, root=base))
        except tl_predict.TLError as e:
            curves_out.append(_err_entry(
                "kcorrected-measured", code=e.code, message=e.message,
                transient_id=sid, template_id=tid))
        except cs.ChromaShiftError as e:
            curves_out.append(_engine_entry(
                "kcorrected-measured", e, transient_id=sid, template_id=tid))
        except Exception as e:
            log.error('tmplib compare K-correction sequence unknown exception: %r', e)   # ST-10
            curves_out.append(_err_entry(
                "kcorrected-measured", code="TL_INTERNAL",
                message='Internal error (logged)',
                transient_id=sid, template_id=tid))

    notes = ["Partial-success protocol (A-6): a single failure marks only that entry state=error and the rest proceed as usual; μ is always the engine value, and the library gext_distmod serves only as a Δμ cross-check (F-21')"]
    if vendor_ok is False:
        # ST-15/E-20/TXT-10: drift does not block; surfaced per curve + one overall note
        for c in curves_out:
            if c.get("state") != "error":
                c.setdefault("alerts", []).append("CA-01")
        notes.append("The engine's passband snapshot is taken from this library's filters.json, and its recorded sha does not match the current file (CA-01): the K-correction is computed from the snapshot; the remedy is to rerun the vendor script on the engine side, and this feature has no authority to modify engine data.")
    return {
        "code": "TL_OK",
        "curves": tl_predict._sanitize(curves_out),
        "provenance": {
            "engine_version": engine.version(),
            "engine_code_sha256": engine.code_sha256(),
            "cosmology": engine.cosmology(),
            "backend": "in-process",
            "host_max_curves": MAX_CURVES,
            "host_max_sources": MAX_SOURCES,
        },
        "notes": ["Partial-success protocol (A-6): a single failure marks only that entry state=error and the rest proceed as usual; μ is always the engine value, and the library gext_distmod serves only as a Δμ cross-check (F-21')"],
    }
