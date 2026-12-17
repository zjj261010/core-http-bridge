"""/drills 列表的封顶口径：默认 200（保护列表接口），limit<=0 取全量（页面下拉用）。

2026-12-17 实测：现网 353 条演练时，监测页「历史指标」与审计页「演练」筛选没传 limit，只列得到最近 200 条。
"""

from __future__ import annotations

from conftest import client  # noqa: F401
from fastapi.testclient import TestClient

import platform_db as db


def _issue(count: int) -> list[str]:
    return [
        db.issue_drill(1000 + i, name='演练 %d' % i, identity='test-identity:%d' % i)
        for i in range(count)
    ]


def test_default_is_capped_at_200(client: TestClient):
    ids = _issue(205)
    rows = client.get('/drills').json()['data']
    assert len(rows) == 200
    assert rows[0]['drill_id'] == ids[-1]  # 新的在前


def test_limit_negative_returns_all_with_display_names(client: TestClient):
    ids = _issue(205)
    rows = client.get('/drills?display_names=true&limit=-1').json()['data']
    assert [row['drill_id'] for row in rows] == list(reversed(ids))
    assert all('display_name' in row for row in rows)


def test_limit_zero_also_means_all(client: TestClient):
    _issue(3)
    assert len(client.get('/drills?limit=0').json()['data']) >= 3
