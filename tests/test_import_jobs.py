from types import SimpleNamespace

from fastapi.responses import JSONResponse

import delivery_state
import jobs
import target_admin


def test_enqueue_leaves_hashing_to_worker_and_unchanged_resume_reuses_digest(
    client, monkeypatch, tmp_path
):
    path = tmp_path / 'image.tar'
    path.write_bytes(b'archive')
    pending, hashed, completed = [], [], []
    monkeypatch.setattr(
        jobs,
        '_executor',
        SimpleNamespace(submit=lambda function, job: pending.append((function, job))),
    )
    digest = delivery_state.file_digest

    def record_hash(path, **kwargs):
        hashed.append(path)
        return digest(path, **kwargs)

    def import_delivery(body, *, checkpoint, reuse, input_keys):
        completed.append((reuse, input_keys))
        return JSONResponse(
            {
                'ok': True,
                'data': {
                    'pieces': {
                        'image': {'ok': True, 'state': 'done', 'input_key': input_keys['image']},
                        'services': {'ok': False, 'state': 'failed'},
                    }
                },
            }
        )

    monkeypatch.setattr(delivery_state, 'file_digest', record_hash)
    monkeypatch.setattr(target_admin, '_import_delivery', import_delivery)
    response = client.post('/jobs/import', json={'image_path': str(path)})
    assert response.status_code == 202 and response.json()['data']['status'] == 'queued'
    assert not hashed
    job = response.json()['data']['job_id']
    function, data = pending.pop()
    function(data)
    assert hashed == [str(path)]
    assert client.get('/jobs/' + job).json()['data']['status'] == 'partial'

    resumed = client.post('/jobs/' + job + '/resume', json={})
    assert resumed.status_code == 202
    function, data = pending.pop()
    function(data)
    assert hashed == [str(path)]
    assert completed[1][0]['image']['input_key'] == completed[1][1]['image']

    path.write_bytes(b'new archive')
    client.post('/jobs/' + job + '/resume', json={}).raise_for_status()
    function, data = pending.pop()
    function(data)
    assert hashed == [str(path), str(path)]
    assert completed[2][1]['image'] != completed[0][1]['image']


def test_repository_initialize_caches_per_db_file_and_reuses_transaction(monkeypatch, tmp_path):
    """预热后单次 repo.read 仅开 1 条 SQLite 连接；切新库自动重新建表；事务内调 platform_db 不自锁。"""
    import database
    import platform_db
    import repository as repo

    repo.read('manifests')  # 预热
    orig_connect = database.connect
    calls = {'n': 0}

    def count_connect(p):
        calls['n'] += 1
        return orig_connect(p)

    monkeypatch.setattr(database, 'connect', count_connect)
    repo.read('manifests')
    assert calls['n'] == 1, f'预期 1 条连接，实际 {calls["n"]}'

    # 同线程事务内调用 platform_db 读/写接口必须复用同一连接而不自锁
    drill = platform_db.issue_drill(5, identity='id-tx')
    with repo.transaction():
        assert platform_db.drill_status(drill) == 'active'
        assert platform_db.query_deploy_refs('none') == []
        platform_db.record_event(5, {'type': 'test'}, drill_id=drill)

    # 切到全新 DB 路径时自动重新初始化
    monkeypatch.setattr(platform_db, 'DB_PATH', str(tmp_path / 'second.db'))
    monkeypatch.setattr(platform_db, '_initialized', False)
    assert repo.read('manifests') == {}


def test_docker_inspect_runs_outside_sqlite_write_transaction(client, monkeypatch):
    """targets_edit_manifest 与 publications.publish 均在 SQLite BEGIN IMMEDIATE 写锁外执行 docker inspect。"""
    import database
    import platform_db
    import target_admin

    seen_in_tx = []

    def spy_docker(cmd, timeout=120):
        seen_in_tx.append((cmd, database.current(platform_db.DB_PATH) is not None))
        if cmd.startswith('image inspect --format {{.Id}}'):
            return 'sha256:abc123', 0
        return '', 0

    monkeypatch.setattr(target_admin, '_docker', spy_docker)
    manifest = {
        'name': 'demo-pkg',
        'image': {'name': 'target-demo', 'tag': 'v1'},
        'services': [{'name': 'imgmode-demo-v1', 'mode': 'vuln'}],
    }
    resp = client.post('/targets/manifest/demo-pkg', json={'manifest': manifest})
    assert resp.status_code == 200 and resp.json()['ok'] is True
    inspect_calls = [in_tx for cmd, in_tx in seen_in_tx if 'image inspect' in cmd]
    assert inspect_calls and all(in_tx is False for in_tx in inspect_calls), seen_in_tx


def test_platform_db_sampler_stops_cleanly(monkeypatch):
    """stop_sampler() 通过 Event 立即唤醒并结束采样线程，避免停机后继续调已关闭的 bridge。"""
    import time

    import platform_db

    ticks = {'n': 0}
    monkeypatch.setattr(platform_db, '_tick', lambda: ticks.__setitem__('n', ticks['n'] + 1))
    monkeypatch.setattr(platform_db, '_maybe_cleanup', lambda: None)
    platform_db.stop_sampler()
    platform_db.start_sampler()
    try:
        assert platform_db._sampler_thread is not None and platform_db._sampler_thread.is_alive()
        t0 = time.monotonic()
        platform_db.stop_sampler(timeout=2.0)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0
        assert platform_db._sampler_started is False
        assert platform_db._sampler_thread is None
    finally:
        platform_db.stop_sampler()
