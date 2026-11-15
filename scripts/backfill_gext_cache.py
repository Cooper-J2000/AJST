#!/usr/bin/env python3
"Backfill the derived cache columns (idempotent, safely re-runnable): filters.gext_coeff = A_λ/E(B-V) = Rv·P92(λ) (0 for P92-out-of-domain bands such as radio/mm); transients.gext_ebv = that coordinate's CSFD dust-map E(B-V); host_galaxies.gext_ebv = ditto (the host's own coordinates); transients.gext_distmod / host_galaxies.gext_distmod = the distance modulus μ for the redshift (Planck18). The write entry points (the filters/transients/hosts APIs, ETL import) already maintain these columns automatically; this script re-syncs legacy data or post-direct-DB-edit states. Usage (repository root): python3 scripts/backfill_gext_cache.py. The first four need dustmaps (skipped when unavailable, see below); μ depends only on astropy and is always backfilled."
import os
import sys
import time

# Allowed to run from the repository root: walk up to the directory containing backend/
d = os.path.abspath(os.path.dirname(__file__))
while d != os.path.dirname(d) and not os.path.isdir(os.path.join(d, 'backend')):
    d = os.path.dirname(d)
sys.path.insert(0, os.path.join(d, 'backend'))

import app  # noqa: E402
from models import FilterDef, Transient, HostGalaxy, refresh_distmod  # noqa: E402
import extinction  # noqa: E402


def main():
    sess = app.get_session()
    t0 = time.time()

    # The distance modulus μ: independent of dustmaps, done first (it completes even when dustmaps is unavailable below)
    for label, model in (('transients.gext_distmod', Transient),
                         ('hosts.gext_distmod     ', HostGalaxy)):
        rows = sess.query(model).all()
        n, t1 = 0, time.time()
        for r in rows:
            before = r.gext_distmod
            refresh_distmod(r)
            if r.gext_distmod != before:
                n += 1
        sess.commit()
        print('%s: %d/%d updated (%.2fs)'
              % (label, n, len(rows), time.time() - t1))

    # Extinction-related columns skipped when dustmaps is unavailable: dust_coeff returns None because the coefficient cannot be computed,
    # and continuing would NULL out the existing filters.gext_coeff (corrupting the cache)
    if not extinction._load():
        print('!! dustmaps dependency unavailable:', extinction._import_error)
        print('Skipping gext_coeff / gext_ebv backfill (to avoid corrupting the existing cache); distance modulus already completed')
        return

    # 1) filters → the extinction coefficient k
    n = 0
    for f in sess.query(FilterDef).all():
        c = extinction.dust_coeff(f.wavelength)
        if f.gext_coeff != c:
            f.gext_coeff = c
            n += 1
    sess.commit()
    print('filters.gext_coeff   : %d/%d updated (%.2fs)'
          % (n, sess.query(FilterDef).count(), time.time() - t0))

    # 2) Rows without coordinates clear their E(B-V) caches
    k = 0
    for model in (Transient, HostGalaxy):
        for col in (model.ra, model.dec):
            k += sess.query(model).filter(col.is_(None)).update(
                {model.gext_ebv: None}, synchronize_session=False)
    sess.commit()
    print('coordless NULLs      : %d rows' % k)

    # 3) The E(B-V) caches
    for label, model in (('transients.gext_ebv  ', Transient),
                         ('hosts.gext_ebv       ', HostGalaxy)):
        rows = sess.query(model).filter(
            model.ra.isnot(None), model.dec.isnot(None)).all()
        n, t1 = 0, time.time()
        for r in rows:
            before = r.gext_ebv
            extinction.refresh_ebv(r)
            if r.gext_ebv != before:
                n += 1
        sess.commit()
        print('%s: %d/%d updated (%.2fs)'
              % (label, n, len(rows), time.time() - t1))


if __name__ == '__main__':
    main()
