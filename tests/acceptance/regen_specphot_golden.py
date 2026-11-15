"The specphot golden baseline regeneration script (not a pytest-collected file; the filename does not start with test_). Purpose: at each phase's (P1b/P2/…) close, when the numeric conventions freeze, actually run the four golden requests against **the current phase's code** and rewrite tests/acceptance/golden_specphot_p1/*.json, as the comparison baseline for the next phase's identity criterion (T-75①' family). Usage (from the code repository root): cd <code repository root>; set -a && source ~/.config/ajst.env && set +a; AJST_PYTHON=<conda env>/bin/python tests/acceptance/regen_specphot_golden.py. Note: before regenerating, confirm all of the current phase's T-* are green; after regenerating, run run_all.sh -k specphot to verify the baseline tests' self-consistency. Read-only computation, no database writes, nothing written to disk (except the golden JSON)."
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, os.pardir, 'backend')))
from app import create_app  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'golden_specphot_p1')

CASES = ('upload_direct', 'cat83_anchored', 'cat112_anchored', 'cat116_anchored')


def _login(c):
    with c.session_transaction() as s:
        s['authenticated'] = True
        s['username'] = 'golden-regen'
        s['role'] = 'user'


def main():
    sys.path.insert(0, HERE)
    from test_l1_specphot_p1b_baseline import _golden_requests   # The ground truth for requests lives in the baseline tests
    app = create_app()
    app.config['TESTING'] = True
    c = app.test_client()
    _login(c)
    os.makedirs(OUT, exist_ok=True)
    bodies = {name: body for name, (body, _k, _s) in _golden_requests().items()}
    for name in CASES:
        r = c.post('/api/specphot/photometry', json=bodies[name])
        assert r.status_code == 200, f'{name}: {r.status_code} {r.get_data(as_text=True)[:200]}'
        with open(os.path.join(OUT, name + '.json'), 'w', encoding='utf-8') as f:
            json.dump(r.get_json(), f, ensure_ascii=False, sort_keys=True)
        print(f'regenerated {name}.json')
    print('done — remember to run run_all.sh -k specphot to verify baseline self-consistency')


if __name__ == '__main__':
    main()
