"""platform_db retention 清理与 VACUUM 回收（2026-12-28 梳理：删行不还空间，空闲页超阈值自动 VACUUM）"""

import sqlite3

import pytest

import platform_db


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_db, 'DB_PATH', str(tmp_path / 'platform.db'))
    monkeypatch.setattr(platform_db, '_initialized', False)
    return tmp_path / 'platform.db'


def _insert_fat_events(count, blob_kb=6):
    """插入带肥 detail 的旧 events——每行占多页,删掉后攒出足够多的空闲页"""
    c = sqlite3.connect(platform_db.DB_PATH)
    payload = 'x' * (blob_kb * 1024)
    c.executemany(
        'INSERT INTO events(ts, drill_id, core_sid, type, action, detail) VALUES(?,?,?,?,?,?)',
        [('2020-01-01 00:00:00', 'd-old', 1, 'node_event', 'test', payload) for _ in range(count)],
    )
    c.commit()
    c.close()


def _freelist():
    c = sqlite3.connect(platform_db.DB_PATH)
    n = c.execute('PRAGMA freelist_count').fetchone()[0]
    c.close()
    return n


def test_cleanup_old_vacuums_when_freelist_exceeds_threshold(fresh_db, monkeypatch):
    platform_db.init()
    _insert_fat_events(120)  # 120×6KB≈720KB>页数阈值放大后能攒出几十个空闲页
    monkeypatch.setattr(platform_db, 'VACUUM_FREELIST_PAGES', 8)  # 测试把阈值调小
    assert _freelist() <= 8, '前置:插入态不应已有空闲页'

    deleted = platform_db.cleanup_old(metrics_days=0, events_days=1, audit_days=0)

    assert deleted['events'] == 120
    assert _freelist() <= 8, '删行攒出的空闲页应被 VACUUM 回收到阈值以下'


def test_vacuum_skips_when_freelist_below_threshold(fresh_db):
    platform_db.init()  # 空库 freelist≈0
    assert platform_db._vacuum_if_bloated() is False
