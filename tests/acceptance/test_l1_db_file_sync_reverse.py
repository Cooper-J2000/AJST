'L1: check_db_file_sync.py 的反向检查（库内有测光点、但 lc/<id>.csv 不存在）。背景（2026-12-14）：`etl.py --sync` 只按文件 upsert，某个源级处置 PR 把 CSV 删掉（行迁到另一个源，或判定为零测光）后，库内旧行不会消失，API 继续返回它们。该脚本原有三类检查（orphan 文件 / stale CSV / 逐源行数）都从「文件集合」出发，「库有行、无文件」这个象限永远访问不到——2026-12-14 的 270 PR 批次里 GRB220903 就有 3 行残留，而脚本仍打印 [OK]。本测试锁定：该形态必须被判为不一致（退出码 1）并指名到源；全部一致时退出码 0。'
import importlib.util
import os
import sys

import pytest

etl = pytest.importorskip('etl', reason='Requires backend on sys.path (see tests/conftest.py)')
app = pytest.importorskip('app', reason='Requires backend on sys.path (see tests/conftest.py)')

_HERE = os.path.dirname(os.path.abspath(__file__))
_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(_HERE)), 'scripts', 'check_db_file_sync.py')


def _load_script():
    spec = importlib.util.spec_from_file_location('check_db_file_sync', _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Q:
    def __init__(self, payload):
        self._payload = payload

    def all(self):
        return self._payload

    def group_by(self, *a, **kw):
        return self


class _FakeSession:
    'Stands in for a Session: one-column query returns source ids, two-column returns per-source counts.'

    def __init__(self, ids, counts):
        self._ids = list(ids)
        self._counts = dict(counts)

    def query(self, *cols):
        if len(cols) == 1:
            return _Q([(i,) for i in self._ids])
        return _Q([(sid, n) for sid, n in self._counts.items()])

    def close(self):
        pass


@pytest.fixture
def script_env(tmp_path, monkeypatch):
    'Point the script at a temp data dir, stub out the DB and the three file→DB checks.'

    (tmp_path / 'info').mkdir()
    (tmp_path / 'lc').mkdir()
    mod = _load_script()
    monkeypatch.setattr(etl, 'DATA_DIR', str(tmp_path), raising=False)
    monkeypatch.setattr(etl, 'find_orphan_files', lambda *a, **kw: ([], []))
    monkeypatch.setattr(etl, 'find_stale_lc_files', lambda *a, **kw: [])
    monkeypatch.setattr(sys, 'argv', ['check_db_file_sync.py'])

    def _install(ids, counts, lc_files):
        monkeypatch.setattr(app, 'get_session', lambda: _FakeSession(ids, counts))
        monkeypatch.setattr(etl, 'list_data_files', lambda *a, **kw: (
            {i: str(tmp_path / 'info' / f'{i}.json') for i in ids}, lc_files))
        return mod

    return _install


def test_database_only_rows_are_flagged(script_env, tmp_path, capsys):
    '库内有 3 个点、磁盘上没有 CSV → 必须报不一致并指名该源（修复前的脚本在此打印 [OK]）。'
    mod = script_env(['A', 'GRB220903'], {'A': 2, 'GRB220903': 3},
                     {'A': str(tmp_path / 'lc' / 'A.csv')})
    (tmp_path / 'lc' / 'A.csv').write_text('time,flux_density\n1,2\n2,3\n', encoding='utf-8')
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 1, out
    assert 'GRB220903' in out and 'database 3 points' in out
    assert 'database-only light curves' in out


def test_consistent_state_passes(script_env, tmp_path, capsys):
    '每个库内源都有行数匹配的 CSV → 退出码 0，且 OK 行明确包含反向检查。'
    mod = script_env(['A'], {'A': 2}, {'A': str(tmp_path / 'lc' / 'A.csv')})
    (tmp_path / 'lc' / 'A.csv').write_text('time,flux_density\n1,2\n2,3\n', encoding='utf-8')
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert 'no database-only light curves' in out


def test_zero_point_source_is_not_database_only(script_env, tmp_path, capsys):
    '库内 0 点、也没有 CSV（正常的零测光源）不算残留。'
    mod = script_env(['EMPTY'], {'EMPTY': 0}, {})
    (tmp_path / 'info' / 'EMPTY.json').write_text('{}', encoding='utf-8')
    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert 'EMPTY' not in out
