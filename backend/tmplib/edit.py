'API-14\'s edit face: whitelist field validation + direct manifest rewriting. Design discipline (the user\'s ruling, 2026-09-29): no comment-preserving "surgical rewriting", no per-edit backups — the template library goes into git with AJST-Data (catadata/tmplibrary/), version history is carried by git, and web editing is just an ordinary "load → change fields → canonical dump → engine self-validation → atomic replace". - ``validate_edit``: the whitelist + the merge validation under the same conventions as the template-making wizard (Q-2/Q-12/U-22/F-18/F-47), returning (sets, deletes, citation_appends, changed); - ``apply_to_dict``: applies sets/deletes/appends to safe_load\'s manifest dict; - ``write_manifest_checked``: the tmp file passes the engine\'s strict self-validation first (``TemplateSpec.from_yaml``, the same gate as M_SCHEMA) before ``os.replace`` — a failed self-validation leaves the original untouched.'

from __future__ import annotations

import math
import os

import yaml

from . import engine, paths
from .manifest import DISTANCE_KINDS, DeclError

# : the API-14 request's top-level key whitelist (everything else refused and listed)
TOP_KEYS = ("label", "object_class", "redshift", "distance", "validity",
            "epoch_zero", "citation_append", "rebuild")

_EZ_KINDS = ("fixed", "first_point", "column")
_EZ_UNITS = ("s", "day", "mjd")


# Validation: the merged complete declarations must pass the same-convention rules as the template-making wizard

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


def _merged(current: dict, body: dict) -> dict:
    "The merged view of current (safe_load's manifest) and body (only whitelist blocks are merged)."
    out = {
        "label": current.get("label"),
        "object_class": current.get("object_class"),
        "redshift": dict(current.get("redshift") or {}),
        "distance": dict(current.get("distance") or {}),
        "validity": dict(current.get("validity") or {}),
        "epoch_zero": dict(((current.get("photometry") or {}).get("time") or {})
                           .get("epoch_zero") or {}),
    }
    for key in ("label", "object_class"):
        if key in body:
            out[key] = body[key]
    for block in ("redshift", "distance", "validity", "epoch_zero"):
        if isinstance(body.get(block), dict):
            out[block].update(body[block])
    return out


def validate_edit(body: dict, current: dict):
    "API-14 request-body validation. Returns (sets, deletes, citation_appends, changed). sets/deletes' keys are path tuples in the manifest; changed is the human-readable label list for the response. Validation failure raises DeclError (the same form as Q-2)."
    if not isinstance(body, dict):
        raise DeclError('The request body must be a JSON object')
    unknown = sorted(set(body) - set(TOP_KEYS))
    if unknown:
        raise DeclError(
            f"Non-editable fields: {unknown} (the allowlist contains only {list(TOP_KEYS)}; the row-set methodology rowset/policy/bands/CSV is frozen data — to change it, delete and rebuild the surface)",
            refused_fields=unknown)

    m = _merged(current, body)

    label = m["label"]
    if label is not None and (not isinstance(label, str) or not label.strip()):
        raise DeclError('label must be a non-empty string', missing=["label"])
    oc = m["object_class"]
    if not isinstance(oc, str) or not oc.strip():
        raise DeclError('object_class is required and must be non-empty', missing=["object_class"])

    red = m["redshift"]
    z = _finite_opt(red.get("value"), "redshift.value")
    if z is None or z < 0:
        raise DeclError('redshift.value must be a finite number ≥ 0',
                        missing=["redshift.value"])
    if not isinstance(red.get("source"), str) or not red["source"].strip():
        raise DeclError('redshift.source is required (there is no trustworthy default; guessing would be misreporting)',
                        missing=["redshift.source"])
    z_err = _finite_opt(red.get("error"), "redshift.error")
    z_kind = red.get("error_kind")
    kinds = engine.engine_enums()["z_error_kinds"]
    if z_err is not None and z_err <= 0:
        raise DeclError('redshift.error must be > 0; to clear it, please set both error and error_kind to null together', missing=["redshift.error"])
    if (z_err is None) != (not z_kind):
        raise DeclError('redshift.error and error_kind must be present or absent together (Q-12: the three are mutually non-equivalent, and the engine also rejects it at load time)',
                        missing=["redshift.error", "redshift.error_kind"])
    if z_kind and z_kind not in kinds:
        raise DeclError(f"error_kind must be one of {kinds}, got {z_kind!r}",
                        missing=["redshift.error_kind"], z_error_kinds=kinds)

    dist = m["distance"]
    dkind = dist.get("kind")
    if dkind not in DISTANCE_KINDS:
        raise DeclError(f"distance.kind must be one of the four {DISTANCE_KINDS}, got {dkind!r}",
                        missing=["distance.kind"])
    mu = _finite_opt(dist.get("mu"), "distance.mu")
    d_l = _finite_opt(dist.get("d_L_Mpc"), "distance.d_L_Mpc")
    d_l_err = _finite_opt(dist.get("d_L_err_Mpc"), "distance.d_L_err_Mpc")
    if d_l_err is not None and d_l_err <= 0:
        raise DeclError('distance.d_L_err_Mpc must be > 0',
                        missing=["distance.d_L_err_Mpc"])
    if dkind != "cosmological" and mu is None and d_l is None:
        raise DeclError('A non-cosmological distance must have mu or d_L_Mpc (U-22)',
                        missing=["distance.mu|d_L_Mpc"])
    allow_low_z = bool(dist.get("allow_low_z"))
    if dkind == "cosmological" and z < engine.limits()["low_z"] \
            and not allow_low_z:
        raise DeclError(f"When z={z:g} < {engine.limits()['low_z']:g}, choosing cosmological requires explicit allow_low_z=true (F-18/TXT-13)",
                        missing=["distance.allow_low_z"])

    val = m["validity"]
    rmb = val.get("require_min_bands")
    if not isinstance(rmb, int) or isinstance(rmb, bool) or rmb < 2:
        raise DeclError('validity.require_min_bands must be an integer ≥ 2 (F-47)',
                        missing=["validity.require_min_bands"])
    notes = val.get("notes") or ""
    if rmb > 2 and not str(notes).strip():
        raise DeclError('When require_min_bands>2, validity.notes must state the reason (F-47)',
                        missing=["validity.notes"])

    ez = m["epoch_zero"]
    ez_kind = ez.get("kind")
    if ez_kind not in _EZ_KINDS:
        raise DeclError(f"epoch_zero.kind must be one of the three {_EZ_KINDS}, got {ez_kind!r}",
                        missing=["epoch_zero.kind"])
    if ez_kind == "column":
        raise DeclError('epoch_zero.kind=column is not reachable through the web edit form (edit the YAML directly if needed); fixed / first_point can go through this endpoint',
                        missing=["epoch_zero.kind"])
    ez_unit = ez.get("unit")
    if ez_unit is not None and ez_unit not in _EZ_UNITS:
        raise DeclError(f"epoch_zero.unit must be one of {_EZ_UNITS} (or omitted to inherit time.unit), got {ez_unit!r}",
                        missing=["epoch_zero.unit"])
    ez_value = _finite_opt(ez.get("value"), "epoch_zero.value")
    if ez_kind == "fixed" and ez_value is None:
        raise DeclError('epoch_zero.kind=fixed requires value (unit = epoch_zero.unit or time.unit)', missing=["epoch_zero.value"])

    cite = body.get("citation_append")
    if cite is not None and (not isinstance(cite, str) or not cite.strip()):
        raise DeclError('citation_append must be a non-empty string (appended to provenance.citations)', missing=["citation_append"])

    # Diffed against current to generate sets/deletes
    sets, deletes, changed = {}, [], []

    def _diff(path, new, old, tag):
        if new is None and old is not None:
            deletes.append(path)
            changed.append(tag)
        elif new is not None and new != old:
            sets[path] = new
            changed.append(tag)

    _diff(("label",), label.strip() if isinstance(label, str) else label,
          current.get("label"), "label")
    _diff(("object_class",), oc.strip(), current.get("object_class"),
          "object_class")

    cur_red = current.get("redshift") or {}
    _diff(("redshift", "value"), z, cur_red.get("value"), "redshift.value")
    if isinstance(body.get("redshift"), dict) and "source" in body["redshift"]:
        _diff(("redshift", "source"), red["source"].strip(),
              cur_red.get("source"), "redshift.source")
    _diff(("redshift", "error"), z_err, cur_red.get("error"), "redshift.error")
    _diff(("redshift", "error_kind"), z_kind or None,
          cur_red.get("error_kind"), "redshift.error_kind")

    cur_dist = current.get("distance") or {}
    _diff(("distance", "kind"), dkind, cur_dist.get("kind"), "distance.kind")
    _diff(("distance", "mu"), mu, cur_dist.get("mu"), "distance.mu")
    _diff(("distance", "d_L_Mpc"), d_l, cur_dist.get("d_L_Mpc"),
          "distance.d_L_Mpc")
    _diff(("distance", "d_L_err_Mpc"), d_l_err, cur_dist.get("d_L_err_Mpc"),
          "distance.d_L_err_Mpc")
    if isinstance(body.get("distance"), dict) and "allow_low_z" in body["distance"]:
        _diff(("distance", "allow_low_z"), allow_low_z or None,
              cur_dist.get("allow_low_z"), "distance.allow_low_z")
    if isinstance(body.get("distance"), dict) and "source" in body["distance"]:
        ds = (dist.get("source") or "").strip() or None
        _diff(("distance", "source"), ds, cur_dist.get("source"),
              "distance.source")

    cur_val = current.get("validity") or {}
    _diff(("validity", "require_min_bands"), rmb,
          cur_val.get("require_min_bands"), "require_min_bands")
    if isinstance(body.get("validity"), dict) and "notes" in body["validity"]:
        _diff(("validity", "notes"), str(notes).strip() or None,
              cur_val.get("notes"), "validity.notes")

    cur_ez = (((current.get("photometry") or {}).get("time") or {})
              .get("epoch_zero") or {})
    _diff(("photometry", "time", "epoch_zero", "kind"), ez_kind,
          cur_ez.get("kind"), "epoch_zero.kind")
    _diff(("photometry", "time", "epoch_zero", "value"), ez_value,
          cur_ez.get("value"), "epoch_zero.value")
    _diff(("photometry", "time", "epoch_zero", "unit"), ez_unit,
          cur_ez.get("unit"), "epoch_zero.unit")
    if isinstance(body.get("epoch_zero"), dict) and "source" in body["epoch_zero"]:
        ezs = (ez.get("source") or "").strip() or None
        _diff(("photometry", "time", "epoch_zero", "source"), ezs,
              cur_ez.get("source"), "epoch_zero.source")

    appends = [cite.strip()] if isinstance(cite, str) and cite.strip() else []
    if appends:
        changed.append("citation_append")
    return sets, deletes, appends, changed


# Direct rewrite: applied to the dict + self-validated, then written

def apply_to_dict(current: dict, sets, deletes, appends) -> dict:
    "Apply validate_edit's result to safe_load's manifest dict (returns a new dict)."
    import copy
    data = copy.deepcopy(current)
    for path, value in sets.items():
        cur = data
        for p in path[:-1]:
            nxt = cur.setdefault(p, {})
            if not isinstance(nxt, dict):
                raise DeclError(f"A mid-path segment is not a mapping: {'.'.join(map(str, path))}")
            cur = nxt
        cur[path[-1]] = value
    for path in deletes:
        cur = data
        for p in path[:-1]:
            cur = cur.get(p) if isinstance(cur, dict) else None
        if isinstance(cur, dict):
            cur.pop(path[-1], None)
    if appends:
        cites = data.setdefault("provenance", {}).setdefault("citations", [])
        cites.extend(appends)
    return data


def write_manifest_checked(root, template_id, manifest_dict):
    "Write to tmp → the engine's strict self-validation → os.replace (the original stays untouched if self-validation fails)."
    cs = engine.require()
    path = paths.template_yaml(root, template_id)
    tmp = path.with_suffix(f".yaml.tmp-{os.getpid()}")
    try:
        tmp.write_text(yaml.safe_dump(manifest_dict, allow_unicode=True,
                                      sort_keys=False), encoding="utf-8")
        cs.TemplateSpec.from_yaml(tmp)     # M_SCHEMA's same gate: validate first, then replace
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path
