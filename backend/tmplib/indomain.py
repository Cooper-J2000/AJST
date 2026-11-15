'F-45/F-45\': in-domain answerability of a template against its own table. Semantics follow the engine-side indomain.py word for word: a point is one (band, rest-frame epoch) pair from the *fit-entering* sample set -- i.e. `chromashift.build.load_samples(spec, bank, root, distance)`, the rows that survive the engine\'s clean_rows (upper limits, discards, unmapped labels, missing values, and sentinel rows are already gone) -- and the point is answered when `predict` returns a finite apparent magnitude for it; a ChromaShiftError (or a NaN) means unanswered. Per-band attribution (F-45\') classifies every failure into the closed vocabulary {not-on-surface, out-of-t_valid, below-min-active-bands, error:<code>} so the UI can say which band lost how many points and why (T-45: Σn == total, Σok == answered). Convention correction (review P1-2): this module originally re-read the CSV itself from the manifest, removing only upperlimit/discard/unmapped rows — the denominator therefore exceeded the engine\'s true fit-entering sample (nine templates 6565 vs the ledger\'s 5959). It now calls the engine\'s load_samples directly, word for word matching 01 §E.6\'s measured convention. This relaxes OUT-11\'s "public API only": load_samples is the formal entry of the engine\'s surface-build pipeline (the engine-side bypass script indomain.py uses exactly it), with behavior guarded by C_ENGINE_PIN\'s code fingerprint — once the engine code changes, this module\'s numbers expire and recompute with the surface, never drifting silently. Timing (02 §8.1): the full nine shipped templates are 5959 points ≈ 7.8 s, the worst single template 1.22 s -- computed once at build time and cached in library.json (IA-4), never on the list path.'

from __future__ import annotations

import math
from collections import Counter
from pathlib import Path

import numpy as np

from . import engine, paths

#: F-45' closed reason vocabulary (T-45 asserts membership of `reason`).
REASONS = ("not-on-surface", "out-of-t_valid", "below-min-active-bands")


def _classify(band, t_rest, surf, exc=None):
    """One unanswered point → its F-45' reason."""
    if band not in surf.bands:
        return "not-on-surface"
    lo, hi = float(surf.t_valid[0]), float(surf.t_valid[1])
    if not (lo - 1e-9 <= t_rest <= hi + 1e-9):
        # The same magnitude as the engine check_time_domain's rounding tolerance; load_samples' samples already
        # fall inside the window; this only defends the floating-point boundary.
        return "out-of-t_valid"
    if exc is not None:
        ctx = getattr(exc, "context", None) or {}
        if "valid_days" in ctx or "requested_days" in ctx:
            return "out-of-t_valid"
        if exc.code == "E_FILTER":
            return "not-on-surface"
    try:
        n_active = int(surf.min_active_bands_at(np.asarray([t_rest]))[0])
        if n_active < int(getattr(surf, "require_min_bands", 2)):
            return "below-min-active-bands"
    except Exception:
        pass
    return f"error:{exc.code}" if exc is not None else "error:nan"


def compute(template_id: str, root=None) -> dict:
    """{total, answered, by_band:{band:{n, ok, reason, reasons}}} for one
    template.  Engine calls only; no DB, no files beyond the library root."""
    cs = engine.require()
    base = Path(root) if root is not None else paths.library_root()
    spec = cs.TemplateSpec.from_yaml(paths.template_yaml(base, template_id))
    surf = engine.load_surface_cached(template_id, base)
    bank = engine.bank_cached(base)
    dist = spec.distance_obj()
    z = float(spec.z)
    one_plus = 1.0 + z

    # Word-for-word the same convention as the engine side's indomain.py: fitting samples = load_samples (after
    # clean_rows). Every rule by which table rows → samples are removed (upper limits/discard/sentinels/missing values/unmapped)
    # is the engine's responsibility; this layer no longer keeps a drifting copy of the convention.
    samples, _audit = cs.build.load_samples(spec, bank, root=base, distance=dist)

    per_band: dict[str, dict] = {}
    total = answered = 0
    for s in samples:
        band = s.band
        b = per_band.setdefault(band, {"n": 0, "ok": 0, "reasons": Counter()})
        for t_rest in np.asarray(s.t_rest, float):
            b["n"] += 1
            total += 1
            if band not in bank:                   # E_FILTER without the call
                b["reasons"]["not-on-surface"] += 1
                continue
            try:
                pred = cs.predict(surf, bank, dist, band, z=z,
                                  times_obs_days=[t_rest * one_plus], mode="band")
                mag = pred.mag[0]
                if mag is not None and math.isfinite(float(mag)):
                    b["ok"] += 1
                    answered += 1
                    continue
                reason = _classify(band, t_rest, surf)
            except cs.ChromaShiftError as exc:
                reason = _classify(band, t_rest, surf, exc=exc)
            b["reasons"][reason] += 1

    by_band = {}
    for band in sorted(per_band):
        b = per_band[band]
        reasons = dict(b["reasons"])
        by_band[band] = {
            "n": b["n"], "ok": b["ok"],
            "reason": (None if not reasons else
                       max(reasons, key=reasons.get)),
            "reasons": reasons,
        }
    return {"total": total, "answered": answered, "by_band": by_band}
