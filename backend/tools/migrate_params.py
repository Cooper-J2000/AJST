#!/usr/bin/env python3
'The extra_data.derived → extra_data.params migration (the params data layer\'s first phase): - For each Transient, take each quantity from extra_data.derived.best into the flat extra_data.params, shaped {"v":…, "err":…, "src":…} (src follows what best recorded as its source catalog). - spec_class (a bare string in best) → {"v": str, "src": "liang2023"}. - derived.grb_type → params.grb_type = {"v":…, "src":…}. - Only keys with status=active in params_registry.json are migrated; out-of-registry keys print a warning and are not migrated. - catalog_data / derived untouched; idempotent and re-runnable; params_computed set to today\'s date on write. Usage: python3 migrate_params.py # dry-run, printing statistics only; python3 migrate_params.py --apply # write to the database; python3 migrate_params.py --purge # dry-run: count the sources whose catalog_data/derived would be deleted; python3 migrate_params.py --purge --apply # actually clear (refused when sources have derived but no params)'
import json
import os
import sys
from collections import defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import get_session
from models import Transient

REGISTRY_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'params_registry.json',
)

# The expected coverage baseline (the first-phase acceptance anchor; dry-run compares key by key)
EXPECTED_COV = {
    't90_rest': 571, 't90_obs': 528, 'alpha': 476, 'ep_rest': 425,
    'eiso': 412, 'epeak_obs': 399, 'lp_iso': 389, 'variability': 216,
    'spec_class': 112, 'tlag_rest': 55, 'e_gamma': 46,
}
EXPECTED_DERIVED_SOURCES = 603  # The total number of sources with derived in the catalog


def load_registry():
    with open(REGISTRY_PATH, encoding='utf-8') as f:
        return json.load(f)['params']


def migrate_one(derived, active, unknown_keys, dirty):
    'Generate the params namespace from the derived structure; returns None when nothing is migratable. unknown_keys/dirty accumulate out-of-registry keys and dirty data (value type mismatch) respectively.'
    params = {}
    for key, obj in (derived.get('best') or {}).items():
        meta = active.get(key)
        if meta is None:
            unknown_keys[key] += 1
            continue
        if meta['type'] == 'string':
            # String values in best are bare strings (spec_class); dict shapes compatible
            v = obj if isinstance(obj, str) else (
                obj.get('v') if isinstance(obj, dict) else None)
            if not isinstance(v, str):
                dirty.append((key, obj))
                continue
            src = obj.get('src') if isinstance(obj, dict) else None
            params[key] = {'v': v, 'src': src or 'liang2023'}
        else:
            if isinstance(obj, dict) and isinstance(obj.get('v'), (int, float)):
                params[key] = {'v': obj['v'], 'err': obj.get('err'),
                               'src': obj.get('src')}
            else:
                dirty.append((key, obj))

    gt = derived.get('grb_type')
    if 'grb_type' in active:
        if isinstance(gt, dict) and isinstance(gt.get('v'), str):
            params['grb_type'] = {'v': gt['v'], 'src': gt.get('src')}
        elif gt is not None:
            dirty.append(('grb_type', gt))
    return params or None


def main():
    apply = '--apply' in sys.argv

    if '--purge' in sys.argv:
        # purge mode: delete extra_data's catalog_data/derived keys (run after the params
        # migration has passed full-chain acceptance). dry-run by default; only --purge --apply writes.
        sess = get_session()
        targets = [t for t in sess.query(Transient).all()
                   if (t.extra_data or {}).get('catalog_data')
                   or (t.extra_data or {}).get('derived')]
        n_cd = sum(1 for t in targets if (t.extra_data or {}).get('catalog_data'))
        n_dv = sum(1 for t in targets if (t.extra_data or {}).get('derived'))
        # The safety gate: sources with derived but without params (migration stragglers) must be zero before --apply is allowed
        orphans = [t.id for t in targets
                   if (t.extra_data or {}).get('derived')
                   and not (t.extra_data or {}).get('params')]
        print(f"Sources whose catalog_data will be deleted: {n_cd}; sources whose derived will be deleted: {n_dv}")
        print(f'有 derived 但无 params 的漏网源: {len(orphans)}'
              + (f' {orphans[:10]}...' if len(orphans) > 10 else f' {orphans}' if orphans else ''))
        if not apply:
            print('(dry-run, nothing written to the database. Add --purge --apply to execute)')
            sess.close()
            return
        if orphans:
            print('Leftover sources exist; refusing to run. Run the migration first.')
            sess.close()
            return
        for t in targets:
            ed = dict(t.extra_data or {})
            ed.pop('catalog_data', None)
            ed.pop('derived', None)
            t.extra_data = ed
        sess.commit()
        sess.close()
        print(f"Cleaned: removed catalog_data/derived keys for {len(targets)} sources")
        return

    registry = load_registry()
    active = {k: v for k, v in registry.items() if v.get('status') == 'active'}

    sess = get_session()
    transients = sess.query(Transient).all()

    n_derived = 0       # The count of sources with derived
    n_done = 0          # The count of sources actually migrated (with migratable quantities)
    cov = defaultdict(int)
    unknown_keys = defaultdict(int)
    dirty = []
    gt_dist = defaultdict(int)
    params_map = {}
    samples = []        # The sampled before/after migration comparison
    for t in transients:
        derived = (t.extra_data or {}).get('derived')
        if not derived:
            continue
        n_derived += 1
        g = derived.get('grb_type')
        gt_dist[g['v'] if isinstance(g, dict) else 'unknown'] += 1
        params = migrate_one(derived, active, unknown_keys, dirty)
        if params is None:
            continue
        n_done += 1
        params_map[t.id] = params
        for key in params:
            cov[key] += 1
        if len(samples) < 3:
            samples.append((t.id, derived.get('best') or {}, params))

    print(f"Sources with derived: {n_derived}/{len(transients)} (expected {EXPECTED_DERIVED_SOURCES})")
    print(f"Sources migrated: {n_done}")
    print(f"grb_type distribution: {dict(gt_dist)}")

    print('Per-key coverage compared against the expected baseline:')
    for key in sorted(EXPECTED_COV, key=EXPECTED_COV.get, reverse=True):
        exp = EXPECTED_COV[key]
        got = cov.get(key, 0)
        flag = 'OK' if got == exp else f"!! difference {got - exp:+d}"
        print(f"{key:12s} {got:5d} / expected {exp:5d} {flag}")
    extra = sorted(set(cov) - set(EXPECTED_COV))
    for key in extra:  # Keys not in the baseline (e.g. grb_type) only print counts
        print(f"{key:12s} {cov[key]:5d} / (not in baseline)")

    if unknown_keys:
        print('Warning: keys outside the registry found in derived.best (not migrated):')
        for key, n in sorted(unknown_keys.items()):
            print(f"{key:12s} appears {n} times")
    if dirty:
        print(f"Warning: dirty data (value type mismatch, not migrated), {len(dirty)} entries in total:")
        for key, obj in dirty[:10]:
            print(f'  {key}: {obj!r}')

    print('Sample before/after migration comparison (3 sources):')
    for name, best, params in samples:
        print(f'  {name}:')
        print(f"Before, derived.best: {json.dumps(best, ensure_ascii=False)}")
        print(f"After, params: {json.dumps(params, ensure_ascii=False)}")

    if not apply:
        print('(dry-run, nothing written to the database. Add --apply to execute)')
        sess.close()
        return

    today = date.today().isoformat()
    for t in transients:
        if t.id not in params_map:
            continue
        ed = dict(t.extra_data or {})
        ed['params'] = params_map[t.id]
        ed['params_computed'] = today
        t.extra_data = ed
    sess.commit()
    sess.close()
    print(f"Written to the database: extra_data.params for {n_done} sources (params_computed={today})")


if __name__ == '__main__':
    main()
