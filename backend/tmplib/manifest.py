"""The §3.3 DB→manifest mapping as executable code (M_ID…M_PROV) + Q-2/Q-10/Q-12.

`validate_build_request` runs entirely before the engine is touched (T-33 pins
zero engine calls on these failures); `build_manifest` turns the validated
declaration into the manifest dict; `write_manifest` serialises it and then
re-parses it with `TemplateSpec.from_yaml` -- the write is only accepted if the
engine's own strict loader agrees with it (self-check, M_SCHEMA).

Field rules (all §3.3): time.frame is always `observer` (the catalogue's `time`
is seconds since t0; declaring `rest` would divide by (1+z) twice);
epoch_zero = {kind: fixed, value: 0, unit: s} tied to the source's t0;
reddening.mw_removed == (rowset == "gext"), host_removed stays `unknown` with a
source note (M_RED); stretch.supported = false (M_STR); require_min_bands is
explicit (F-47: default 2, >2 needs a notes justification); the colour-term
cap is never overridden (F-47/M_MCT -- the field is refused outright).
"""

from __future__ import annotations

import math
import os
from pathlib import Path

import yaml

from . import engine, paths

#: Q-2: the declaration fields with no default -- missing any is E-02 with a
#: per-field echo.  (id/object_class/redshift{value,source}/distance{kind,…}/
#: rowset/null_system_policy.)
REQUIRED_FIELDS = ("id", "transient_id", "object_class",
                   "redshift.value", "redshift.source", "distance.kind",
                   "rowset", "null_system_policy")

DISTANCE_KINDS = ("cosmological", "measured", "measured-secondary",
                  "redshift-velocity-field")


class DeclError(Exception):
    """One declaration failure: E-02 shape, per-field echo (Q-2/Q-12)."""

    def __init__(self, message: str, missing: list[str] | None = None,
                 **context):
        super().__init__(message)
        self.missing = missing or []
        self.context = context


def _finite_opt(v, name):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise DeclError(f"{name} must be a finite number, got {v!r}")
    if not math.isfinite(f):
        raise DeclError(f"{name} must be a finite number, got {v!r}")
    return f


def validate_build_request(body: dict) -> dict:
    """Q-2/Q-10/Q-12/Q-3/Q-4 for API-5.  Returns a normalised declaration.

    Nothing here touches the DB or the engine (T-33); `engine.engine_enums()`
    is the only engine-adjacent read and it has a hardcoded fallback.
    """
    if not isinstance(body, dict):
        raise DeclError('The request body must be a JSON object')
    missing = []
    for f in REQUIRED_FIELDS:
        cur = body
        for part in f.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is None or (isinstance(cur, str) and not cur.strip()):
            missing.append(f)
    if missing:
        raise DeclError('The missing fields must be declared (Q-2, listed one by one; the library has no trustworthy defaults for these fields, and guessing would be misreporting)', missing=missing)

    tid = body["id"]
    if not isinstance(tid, str) or not paths.valid_id(tid):
        raise DeclError(f"id must match {paths.ID_RE.pattern}, got {tid!r}",
                        missing=["id"])
    red = body["redshift"] or {}
    z = _finite_opt(red.get("value"), "redshift.value")
    if z is None or z < 0:
        raise DeclError('redshift.value must be a finite number ≥ 0', missing=["redshift.value"])

    # Q-12: error/error_kind pairing, refused here with a better message than
    # the engine's load-time rejection -- and before any engine call.
    z_err = _finite_opt(red.get("error"), "redshift.error")
    z_kind = red.get("error_kind")
    kinds = engine.engine_enums()["z_error_kinds"]
    if z_err is not None and z_err <= 0:
        raise DeclError('redshift.error must be > 0', missing=["redshift.error"])
    if z_err is not None and not z_kind:
        raise DeclError('If redshift.error is filled in, error_kind must be chosen (TXT-19: the three are mutually non-equivalent, the engine would also reject it at load time, and this layer intercepts first)',
                        missing=["redshift.error_kind"], z_error_kinds=kinds)
    if z_kind and z_err is None:
        raise DeclError('error_kind is chosen but redshift.error is empty: a kind without an uncertainty value is a declaration without provenance', missing=["redshift.error"])
    if z_kind and z_kind not in kinds:
        raise DeclError(f"error_kind must be one of {kinds}, got {z_kind!r}",
                        missing=["redshift.error_kind"], z_error_kinds=kinds)

    dist = body["distance"] or {}
    dkind = dist.get("kind")
    if dkind not in DISTANCE_KINDS:
        raise DeclError(f"distance.kind must be one of the four {DISTANCE_KINDS}, got {dkind!r}; the library gext_distmod is a cache of Planck18.distmod(z), not an indicator measurement — labeling it measured is falsification (F-18/OUT-12)",
                        missing=["distance.kind"])
    mu = _finite_opt(dist.get("mu"), "distance.mu")
    d_l = _finite_opt(dist.get("d_L_Mpc"), "distance.d_L_Mpc")
    if dkind != "cosmological" and mu is None and d_l is None:
        raise DeclError('A non-cosmological distance requires mu or d_L_Mpc to be filled in (U-22)',
                        missing=["distance.mu|d_L_Mpc"])
    allow_low_z = bool(dist.get("allow_low_z"))
    if dkind == "cosmological" and z < engine.limits()["low_z"] and not allow_low_z:
        raise DeclError(f"When z={z:g} < {engine.limits()['low_z']:g}, choosing cosmological requires explicit allow_low_z=true (F-18/TXT-13: the peculiar-velocity term is larger than the cosmology itself)", missing=["distance.allow_low_z"])

    rowset = body["rowset"]
    if rowset not in ("raw", "gext"):
        raise DeclError('rowset must be one of raw|gext (F-11: only one is allowed per surface build)',
                        missing=["rowset"])
    from .extract import NULL_POLICIES
    policy = body["null_system_policy"]
    if policy not in NULL_POLICIES:
        raise DeclError(f"null_system_policy must be one of the four options {NULL_POLICIES} (F-10: zero guessing for the photometric system)", missing=["null_system_policy"])
    declarations = body.get("declarations") or []
    if policy == "declare":
        if not isinstance(declarations, list) or not declarations:
            raise DeclError('policy=declare requires declarations: [{band, system}]',
                            missing=["declarations"])
        systems = set(engine.engine_enums()["known_systems"])
        for d in declarations:
            if not isinstance(d, dict) or not d.get("band") \
                    or d.get("system") not in systems:
                raise DeclError(f"Each declarations item requires {{band, system}}, and system must be in the engine vocabulary {sorted(systems)}",
                                missing=["declarations"])

    # Q-10/F-47: build-tuning knobs are explicit; the colour-term cap is not
    # overridable at all (it changes which bands enter the surface).
    if body.get("max_colour_term_mag") is not None:
        raise DeclError('max_colour_term_mag is not open for override (F-47: the engine default is 0.15; it changes which bands enter the surface, i.e. it changes the curve itself)',
                        refused_field="max_colour_term_mag")
    rmb = body.get("require_min_bands")
    if not isinstance(rmb, int) or isinstance(rmb, bool) or rmb < 2:
        raise DeclError('require_min_bands must be given explicitly and be an integer ≥ 2 (F-47: 2 is the floor set by interpolation itself)', missing=["require_min_bands"])
    notes = (body.get("validity_notes") or "").strip()
    if rmb > 2 and not notes:
        raise DeclError('For require_min_bands>2, a reason must be written in validity_notes (F-47: 3/4 is a preference, not a requirement)',
                        missing=["validity_notes"])

    bands = body.get("bands")
    if bands is not None and (not isinstance(bands, list)
                              or not all(isinstance(b, str) for b in bands)):
        raise DeclError('bands must be an array of band-name strings', missing=["bands"])

    return {
        "id": tid, "transient_id": body["transient_id"],
        "label": (body.get("label") or "").strip() or None,
        "object_class": body["object_class"].strip(),
        "redshift": {"value": z, "source": red["source"],
                     "error": z_err, "error_kind": z_kind,
                     "use_position": bool(red.get("use_position", True))},
        "distance": {"kind": dkind, "mu": mu, "d_L_Mpc": d_l,
                     "allow_low_z": allow_low_z,
                     "source": (dist.get("source") or "").strip()},
        "rowset": rowset, "null_system_policy": policy,
        "declarations": declarations, "bands": bands,
        "require_min_bands": rmb, "validity_notes": notes or None,
        "citations": (body.get("citations") or "").strip() or None,
    }


def build_manifest(decl: dict, *, transient: dict, band_map: dict) -> dict:
    """The §3.3 mapping as one dict.  `transient` = extract.fetch_transient
    output; `band_map` = {table label: registry id} actually used in the CSV."""
    tid = decl["transient_id"]
    red = decl["redshift"]
    z_source = red["source"]
    if transient.get("redshift_ref"):
        z_source = f"{z_source} |library-side provenance (transients.redshift_ref): {transient['redshift_ref']}"          # F-15
    rs = {"value": red["value"], "frame": "heliocentric", "source": z_source}
    if red["error"] is not None:                            # F-16: never invented
        rs["error"], rs["error_kind"] = red["error"], red["error_kind"]
    if red["use_position"] and transient.get("ra") is not None \
            and transient.get("dec") is not None:           # F-17/M_POS
        rs["position"] = {
            "ra_deg": float(transient["ra"]),
            "dec_deg": float(transient["dec"]),
            "frame": "ICRS", "epoch": "J2000",
            "source": f"AJST library transients.ra/dec of {tid} (the author ticked it for use; measured consequences Δz≈1.0–1.4e-3, Δμ≤0.0026 mag, 01 §E.4)"}

    dist = {"kind": decl["distance"]["kind"]}
    if decl["distance"]["mu"] is not None:
        dist["mu"] = decl["distance"]["mu"]
    if decl["distance"]["d_L_Mpc"] is not None:
        dist["d_L_Mpc"] = decl["distance"]["d_L_Mpc"]
    if decl["distance"]["allow_low_z"]:
        dist["allow_low_z"] = True
    dist["source"] = decl["distance"]["source"] or (
        'Declared by the author via the template-creation wizard (U-22); the library gext_distmod serves only as a cross-check and is not entered into this field'
        if dist["kind"] != "cosmological" else
        'Declared cosmological by the author via the template-creation wizard; the cosmology is the engine default Planck18')

    validity = {"require_min_bands": decl["require_min_bands"]}
    note = decl.get("validity_notes") or (
        'require_min_bands=2 (F-47: two bands observed simultaneously determine the power law, the power law is the standard interpolation for unobserved bands, and 2 is the floor set by interpolation itself)')
    validity["notes"] = note

    return {
        "schema": "chromashift-template-1",                 # M_SCHEMA
        "id": decl["id"],                                   # M_ID
        "label": decl["label"] or f"{tid} (template built from rows in the AJST library)",
        "object_class": decl["object_class"],               # M_CLASS
        "redshift": rs,
        "distance": dist,                                   # M_DKIND/M_DVAL
        "photometry": {
            "file": f"{decl['id']}.csv",                    # M_FILE
            "layout": "long",                               # M_LAYOUT
            "time": {"column": "t_obs_s", "unit": "s",      # M_TIME
                     "frame": "observer",
                     "epoch_zero": {"kind": "fixed", "value": 0, "unit": "s",
                                    "source": f"The t0 reference epoch of {tid} in the library (=0; the AJST time column is observed seconds relative to t0)"}},
            "value": {"column": "mag", "error_column": "mag_err",
                      "unit": "mag", "system_column": "mag_system"},  # M_VAL/M_SYS
            "band": {"column": "band_label", "map": band_map},        # M_BAND
            "flags": {"upper_limit_column": "upperlimit",
                      "upper_limit_true_values": ["true"],
                      "discard_column": "discard",
                      "discard_true_values": ["true"],
                      "require_error": False},              # M_FLAGS
        },
        "validity": validity,                               # M_RMB (not covered by M_MCT)
        "reddening": {                                      # M_RED / bound to F-11
            "mw_removed": decl["rowset"] == "gext",
            "host_removed": "unknown",
            "source": ('rowset=gext ⇒ the in-table values are mag_gextcor (CSFD Galactic extinction already subtracted), mw_removed=true; host side: the library has no host-extinction subtraction record ⇒ unknown' if decl["rowset"] == "gext" else
                       'rowset=raw ⇒ Galactic extinction not subtracted, mw_removed=false; host side: the library has no host-extinction subtraction record ⇒ unknown')},
        "stretch": {"supported": False,                     # M_STR
                    "note": 'No verified measurement for this type of width-luminosity law (the engine default)'},
        "provenance": {"grade": "catalog-derived",          # M_PROV
                       "citations": ([f"AJST catalogue light-curve table (transient {tid}, rowset={decl['rowset']})"]
                                    + ([decl["citations"]]
                                       if decl.get("citations") else []))},
    }


def write_manifest(manifest: dict, root) -> Path:
    """Serialise + engine strict self-check (M_SCHEMA): the file only stays on
    disk if `TemplateSpec.from_yaml` accepts the bytes just written."""
    cs = engine.require()
    root = Path(root)
    path = paths.template_yaml(root, manifest["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp-{os.getpid()}")
    try:
        tmp.write_text(yaml.safe_dump(manifest, allow_unicode=True,
                                      sort_keys=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    cs.TemplateSpec.from_yaml(path)  # strict self-check; raises E_Cfg on drift
    return path
