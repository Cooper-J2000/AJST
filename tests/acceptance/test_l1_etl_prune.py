'L1: ETL orphan-file identification and the prune safety gate (pure functions, no database connection). Background (2026-09-25): `etl.py --dump` only writes and never deletes, while the full rebuild/`--sync` uses "file exists" as its trigger condition (`needs_update()` returns True for a source absent from the database) — so the action of "deleting a source" is silently undone by the next rebuild/sync. Here the identification and the safety gate are extracted into pure functions with their behavior locked down. Criteria: - orphan = has info/lc files but the source is not in the database → the rebuild will create it again. - stale CSV = the source is in the database but has 0 light-curve points, while the CSV still has data rows → from_dump\'s `if lcs:` skips writing the file, the old content stays on disk, and the rebuild pours it back. - prune safety gate: with too many orphans, refuse automatic cleanup (to prevent sweeping the whole file library away while the database is in a half-empty state).'
from datetime import datetime

import pytest

etl = pytest.importorskip('etl', reason='Requires backend on sys.path (see tests/conftest.py)')


# 1. Orphan identification

def test_orphan_detection_basic():
    info = {'A': '/d/info/A.json', 'GHOST': '/d/info/GHOST.json'}
    lc = {'A': '/d/lc/A.csv', 'GONE': '/d/lc/GONE.csv'}
    oi, ol = etl.find_orphan_files({'A'}, info, lc)
    assert oi == ['/d/info/GHOST.json']
    assert ol == ['/d/lc/GONE.csv']


def test_orphan_detection_clean():
    info = {'A': '/d/info/A.json'}
    lc = {'A': '/d/lc/A.csv'}
    assert etl.find_orphan_files({'A'}, info, lc) == ([], [])


def test_orphan_detection_empty_db_is_all_orphans():
    'When the database is empty (half-empty state), all files count as orphans — exactly the scenario the safety gate is meant to block.'
    oi, ol = etl.find_orphan_files(set(), {'A': 'a', 'B': 'b'}, {'A': 'x'})
    assert len(oi) == 2 and len(ol) == 1


def test_list_data_files(tmp_path):
    (tmp_path / 'info').mkdir()
    (tmp_path / 'lc').mkdir()
    (tmp_path / 'info' / 'A.json').write_text('{}')
    (tmp_path / 'info' / 'notes.txt').write_text('x')      # Non-.json files are not recognized
    (tmp_path / 'lc' / 'A.csv').write_text('time\n1\n')
    info, lc = etl.list_data_files(str(tmp_path / 'info'), str(tmp_path / 'lc'))
    assert list(info) == ['A'] and list(lc) == ['A']
    assert etl.list_data_files(str(tmp_path / 'nope'), str(tmp_path / 'nope')) == ({}, {})


# 2. Stale CSV (0 points in the database, rows in the file)

def test_stale_lc_detected(tmp_path):
    p = tmp_path / 'A.csv'
    p.write_text('time,flux_density\n1,2\n2,3\n')
    assert etl.find_stale_lc_files({'A'}, {'A': str(p)}) == [str(p)]


def test_header_only_csv_is_not_stale(tmp_path):
    'Header only = genuinely 0 points, not stale (should not be cleaned).'
    p = tmp_path / 'A.csv'
    p.write_text('time,flux_density\n')
    assert etl.find_stale_lc_files({'A'}, {'A': str(p)}) == []


def test_no_lc_file_is_not_stale():
    '0 points in the database and no CSV — normal (the usual state for sources without light curves), not reported.'
    assert etl.find_stale_lc_files({'A'}, {}) == []


def test_stale_skips_unreadable(tmp_path):
    'An unreadable file does not crash it (the read-only check script runs on real data).'
    assert etl.find_stale_lc_files({'A'}, {'A': str(tmp_path / 'missing.csv')}) == []


# 3. The prune safety gate

def test_prune_allowed_small_batch():
    ok, why = etl.prune_allowed(3, 100)
    assert ok and why == ''


def test_prune_refused_when_over_absolute_limit():
    'Threshold = max(50, 20% × existing source count): with 50 sources the cap is 50.'
    ok, why = etl.prune_allowed(51, 50)
    assert not ok and '50' in why and '--prune-force' in why


def test_prune_allowed_at_absolute_limit():
    assert etl.prune_allowed(50, 50)[0] is True


def test_prune_refused_when_over_fractional_limit():
    'With many sources the 20% rule binds: 1000 sources cap at 200.'
    assert etl.prune_allowed(200, 1000)[0] is True
    assert etl.prune_allowed(201, 1000)[0] is False


def test_prune_force_overrides_guard():
    ok, why = etl.prune_allowed(9999, 10, force=True)
    assert ok and why == ''


def test_prune_guard_handles_empty_db():
    'With a half-empty database (0 sources), any orphan exceeds the threshold — refusal is mandatory.'
    ok, _ = etl.prune_allowed(1, 0)
    assert not ok


# 4. Backup directory naming (prune is reversible: moved to backups/dump_prune_<time>/)

def test_prune_backup_dir_name():
    d = etl.prune_backup_dir('/data', now=datetime(2026, 9, 25, 12, 0))
    assert d == '/data/backups/dump_prune_20260925_1200'
    assert 'backups' in etl.prune_backup_dir()
