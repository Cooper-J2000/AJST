'L2: the T0 write-permission contract (a forged session, no DB writes). Convention (locked since v2.30): - modifying the T0 (and every event field) of a source already in the database = PUT /api/transients/<tid>, admin only; regular users get 403, the unauthenticated get 401. - when POST /api/transients creates a new source, a logged-in regular user may set T0 — this is "creation", not "modifying an existing T0", and stays open; but a duplicate id is always 409, so regular users have no bypass through the create path to overwrite an existing source (and thereby rewrite its T0). Every case is stopped at the authentication gate/conflict check or passed through to 404/400; not a single one actually writes to the database (the admin PUT uses a nonexistent id to verify "reachability behind the gate").'
import json
import os
import sys

import pytest

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_REPO, 'backend'))

from app import create_app  # noqa: E402


@pytest.fixture(scope='module')
def client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _login(client, role):
    with client.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'contract-tester'
        s['role'] = role


def _logout(client):
    with client.session_transaction() as s:
        s.clear()


def _real_tid(client):
    body = json.loads(client.get('/api/transients?per_page=1').get_data(as_text=True))
    return body['items'][0]['id']


def test_unauthenticated_put_t0_is_401(client):
    tid = _real_tid(client)
    resp = client.put(f'/api/transients/{tid}', json={'t0': '2020-01-01T00:00:00'})
    assert resp.status_code == 401


def test_unauthenticated_post_is_401(client):
    resp = client.post('/api/transients', json={'id': 'ZZnope1', 't0': '2020-01-01T00:00:00'})
    assert resp.status_code == 401


def test_normal_user_put_t0_is_403(client):
    'regular users cannot modify a T0 that already exists in the database (the core contract locked since v2.30)'
    _login(client, 'user')
    try:
        tid = _real_tid(client)
        resp = client.put(f'/api/transients/{tid}', json={'t0': '2020-01-01T00:00:00'})
        assert resp.status_code == 403
    finally:
        _logout(client)


def test_normal_user_cannot_overwrite_existing_via_post(client):
    "POST on a duplicate id must be 409 — otherwise regular users could rewrite an existing source's T0 via the create path"
    _login(client, 'user')
    try:
        tid = _real_tid(client)
        resp = client.post('/api/transients', json={'id': tid, 't0': '2020-01-01T00:00:00'})
        assert resp.status_code == 409, f"creating on a duplicate id should be 409, actually {resp.status_code}"
    finally:
        _logout(client)


def test_normal_user_post_passes_auth_gate(client):
    'a logged-in regular user is allowed onto the create path (the authentication gate passes them): a bad request body should get 400, not 401/403'
    _login(client, 'user')
    try:
        resp = client.post('/api/transients', json={'t0': '2020-01-01T00:00:00'})  # missing id
        assert resp.status_code == 400
        assert 'error' in json.loads(resp.get_data(as_text=True))
    finally:
        _logout(client)


def test_admin_put_passes_auth_gate(client):
    'the admin PUT channel for changing T0 exists: a nonexistent id should get 404 (behind the gate), not 401/403'
    _login(client, 'admin')
    try:
        resp = client.put('/api/transients/__NO_SUCH_TRANSIENT__',
                          json={'t0': '2020-01-01T00:00:00'})
        assert resp.status_code == 404
    finally:
        _logout(client)
