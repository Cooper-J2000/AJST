#!/usr/bin/env python3
"relations API smoke verification (Flask test_client, no server started): - GET /api/relations returns 200, with definitions and source statistics complete - each relation's source=best point count is reasonable, amati prints its first 2 points for manual inspection - an unknown relation name returns 404. Usage: python3 check_relations_api.py"
import json, os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import create_app

app = create_app()
c = app.test_client()

r = c.get('/api/relations')
assert r.status_code == 200, r.status_code
body = r.get_json()
defs = body['relations']
sources = body['sources']
print(f"GET /api/relations → 200, {len(defs)} relations")
for d in defs:
    print(f"{d['name']:10s} available sources: {sources[d['name']]}")

print('Point counts per relation with source=best:')
for d in defs:
    r = c.get(f"/api/relations/{d['name']}/data?source=best")
    assert r.status_code == 200, (d['name'], r.status_code)
    pts = r.get_json()['points']
    print(f"  {d['name']:10s} {len(pts)}")

r = c.get('/api/relations/amati/data?source=best')
pts = r.get_json()['points']
print('amati best first 2 points:')
print(json.dumps(pts[:2], indent=1, ensure_ascii=False))

r = c.get('/api/relations/amati/data?source=konus_wind')
print(f"amati source=konus_wind point count: {len(r.get_json()['points'])}")

r = c.get('/api/relations/nonexistent/data')
print(f"Unknown relation → {r.status_code} (expected 404)")
assert r.status_code == 404
print('\nOK')
