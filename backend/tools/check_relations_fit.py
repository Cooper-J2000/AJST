#!/usr/bin/env python3
'POST /api/relations/<name>/fit verification (Flask test_client, no server started): 1. Real data: GET amati/data?source=best for points → POST fit, printing the I/II group results (expected Type II slope about 0.3–0.6, σ_int about 0.1–0.3 dex). 2. Synthetic data: known slope 0.5 + intrinsic scatter 0.2 dex + measurement noise, verifying parameter recovery. 3. sigma_int=false, unknown relation 404, and the N<4 insufficient boundary checks. Usage: python3 check_relations_fit.py'
import json, os, sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import create_app

app = create_app()
c = app.test_client()

# 1. Real Amati data
r = c.get('/api/relations/amati/data?source=best')
assert r.status_code == 200, r.status_code
pts = r.get_json()['points']
print(f"amati best point count: {len(pts)}")

r = c.post('/api/relations/amati/fit',
           json={'points': pts, 'sigma_int': True})
assert r.status_code == 200, (r.status_code, r.get_data(as_text=True)[:300])
body = r.get_json()
print(f"x_log = {body['x_log']}")
for g, res in body['groups'].items():
    if 'error' in res:
        print(f"Group {g}: insufficient, N={res['N']}")
        continue
    print(f"Group {g}: N={res['N']} slope={res['slope']:.4f}±{res['slope_err']:.4f} intercept={res['intercept']:.4f}±{res['intercept_err']:.4f} cov_ab={res['cov_ab']:.4f} sigma_int={res['sigma_int']:.4f}")

# 2. Synthetic-data recovery tests
rng = np.random.default_rng(42)
N_SYN = 80
TRUE_A, TRUE_B, TRUE_S = 0.5, -23.4, 0.2   # logEp = 0.5·logEiso - 23.4, σ_int=0.2 dex
logEiso = rng.uniform(50.0, 54.0, N_SYN)
logEp_true = TRUE_A * logEiso + TRUE_B + rng.normal(0, TRUE_S, N_SYN)
sx = rng.uniform(0.02, 0.08, N_SYN)        # Measurement errors in log space
sy = rng.uniform(0.02, 0.08, N_SYN)
logEiso_obs = logEiso + rng.normal(0, sx)
logEp_obs = logEp_true + rng.normal(0, sy)
syn = []
for i in range(N_SYN):
    eiso, ep = 10 ** logEiso_obs[i], 10 ** logEp_obs[i]
    syn.append({
        'x': eiso, 'y': ep,
        # Symmetric errors in linear space (approximately symmetric after the log conversion)
        'xerr': eiso * np.log(10) * sx[i],
        'yerr': [ep * np.log(10) * sy[i] * 1.2, ep * np.log(10) * sy[i] * 0.8],
        'grb_type': 'II',
    })
r = c.post('/api/relations/amati/fit', json={'points': syn, 'sigma_int': True})
assert r.status_code == 200, (r.status_code, r.get_data(as_text=True)[:300])
res = r.get_json()['groups']['II']
print(f"Synthetic data (ground truth a={TRUE_A}, b={TRUE_B}, σ_int={TRUE_S}):")
print(f"Recovered: slope={res['slope']:.4f}±{res['slope_err']:.4f} intercept={res['intercept']:.4f}±{res['intercept_err']:.4f} sigma_int={res['sigma_int']:.4f} N={res['N']}")
assert abs(res['slope'] - TRUE_A) < 0.05, 'Slope recovery deviation too large'
assert abs(res['intercept'] - TRUE_B) < 1.0, 'Intercept recovery deviation too large'
assert abs(res['sigma_int'] - TRUE_S) < 0.05, 'σ_int recovery deviation too large'
print('Parameter recovery OK')

# sigma_int=false
r = c.post('/api/relations/amati/fit', json={'points': syn, 'sigma_int': False})
res0 = r.get_json()['groups']['II']
print(f"\nsigma_int=false: slope={res0['slope']:.4f}  intercept={res0['intercept']:.4f}"
      f"  sigma_int={res0['sigma_int']}")
assert res0['sigma_int'] == 0.0

# 3. Boundary checks
r = c.post('/api/relations/nonexistent/fit', json={'points': syn})
print(f"Unknown relation → {r.status_code} (expected 404)")
assert r.status_code == 404

r = c.post('/api/relations/amati/fit', json={'points': syn[:3]})
print(f"N=3 → {json.dumps(r.get_json()['groups'], ensure_ascii=False)}")
assert all(g.get('error') == 'insufficient' for g in r.get_json()['groups'].values())

r = c.post('/api/relations/amati/fit', json={'points': [{'x': 1, 'y': 1}] * 5001})
print(f"5001 points → {r.status_code} (expected 400)")
assert r.status_code == 400

# ep_alpha (a linear x-axis) smoke test
r = c.get('/api/relations/ep_alpha/data?source=best')
pts_ea = r.get_json()['points']
r = c.post('/api/relations/ep_alpha/fit', json={'points': pts_ea, 'sigma_int': True})
b = r.get_json()
print(f"\nep_alpha (x_log={b['x_log']}): "
      f"{json.dumps(b['groups']['all'], ensure_ascii=False)}")

print('\nOK')
