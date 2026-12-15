"""镜像类别（2026-12-10 用户定稿）：词表存平台侧、按 ref 单选归类、列表口径计数与删除守卫。"""

import json
from types import SimpleNamespace

import pytest

import platform_db
import repository as repo
import target_admin as ta

REFS = ['fixture-a:v1', 'fixture-b:v1']


@pytest.fixture
def images(client, monkeypatch):
    """两个已登记镜像（清单编目口径）。listed 可改 = docker 里还有哪些；down = docker 不可用"""
    state = SimpleNamespace(listed=list(REFS), down=False)

    def docker(command, timeout):
        if command.startswith('images '):
            if state.down:
                return 'Cannot connect to the Docker daemon', 1
            lines = [
                json.dumps({'Repository': r.rsplit(':', 1)[0], 'Tag': r.rsplit(':', 1)[1]})
                for r in state.listed
            ]
            return '\n'.join(lines), 0
        if command.startswith('image inspect '):
            return 'no such image', 1
        raise AssertionError(command)

    monkeypatch.setattr(ta, '_docker', docker)
    monkeypatch.setattr(
        ta,
        '_manifest_index',
        lambda: {
            r: {'name': r.replace(':', '-'), 'image': {'name': r.rsplit(':', 1)[0]}, 'services': []}
            for r in REFS
        },
    )
    return state


def _ids(client):
    return {
        c['name']: c['id'] for c in client.get('/targets/categories').json()['data']['categories']
    }


def _assign(client, refs, category_id):
    return client.post('/targets/image/category', json={'refs': refs, 'category_id': category_id})


def _rows(client):
    return {r['ref']: r['category'] for r in client.get('/targets').json()['data']['images']}


def test_categories_seed_once_in_order_and_never_resurrect(client, images):
    first = client.get('/targets/categories').json()['data']['categories']
    assert [c['name'] for c in first] == list(ta.CATEGORY_DEFAULTS), '默认四类按创建顺序'
    assert [c['count'] for c in first] == [0, 0, 0, 0]
    assert repo.read(ta.CATEGORY_FLAG_COLLECTION, 'seed')['names'] == list(ta.CATEGORY_DEFAULTS)
    for c in first:
        assert client.delete('/targets/categories/' + c['id']).status_code == 200
    client.get('/targets')
    client.get('/targets/categories')  # 两条读路径都不得让默认类别复活
    assert client.get('/targets/categories').json()['data']['categories'] == []


def test_category_create_and_duplicate(client, images):
    created = client.post('/targets/categories', json={'name': '  Web 靶标 '}).json()['data']
    assert created['name'] == 'Web 靶标' and created['count'] == 0
    assert created['id'].startswith('cat-')
    for name in ('Web 靶标', 'web 靶标'):  # 忽略大小写唯一
        response = client.post('/targets/categories', json={'name': name})
        assert response.status_code == 409
        assert response.json()['error']['code'] == 'CATEGORY_DUPLICATE'
    names = [c['name'] for c in client.get('/targets/categories').json()['data']['categories']]
    assert names == [*ta.CATEGORY_DEFAULTS, 'Web 靶标'], '新类别排在最后'


@pytest.mark.parametrize(
    'name', ['', '   ', 'x' * 41, 'a\tb', '未分类', '全部类别', '新增类别…', '管理类别…']
)
def test_category_name_validation(client, images, name):
    response = client.post('/targets/categories', json={'name': name})
    assert response.status_code == 400
    assert response.json()['error']['code'] == 'CATEGORY_NAME_INVALID'


def test_category_name_allows_forty_characters(client, images):
    assert client.post('/targets/categories', json={'name': '类' * 40}).status_code == 200


def test_category_rename_keeps_assignments(client, images):
    ids = _ids(client)
    _assign(client, ['fixture-a:v1'], ids['漏洞靶标'])
    assert (
        client.post('/targets/categories/' + ids['漏洞靶标'], json={'name': '靶标'}).status_code
        == 200
    )
    assert _rows(client)['fixture-a:v1'] == {'id': ids['漏洞靶标'], 'name': '靶标'}
    clash = client.post('/targets/categories/' + ids['漏洞靶标'], json={'name': '攻击机'})
    assert clash.status_code == 409 and clash.json()['error']['code'] == 'CATEGORY_DUPLICATE'
    missing = client.post('/targets/categories/cat-none', json={'name': '随便'})
    assert missing.status_code == 404 and missing.json()['error']['code'] == 'NOT_FOUND'
    own = client.post('/targets/categories/' + ids['漏洞靶标'], json={'name': '靶标'})
    assert own.status_code == 200


def test_assigned_category_cannot_be_deleted_until_cleared(client, images):
    ids = _ids(client)
    _assign(client, ['fixture-a:v1'], ids['漏洞靶标'])
    blocked = client.delete('/targets/categories/' + ids['漏洞靶标'])
    assert blocked.status_code == 409
    error = blocked.json()['error']
    assert error['code'] == 'CATEGORY_IN_USE' and error['refs'] == ['fixture-a:v1']
    assert 'fixture-a:v1' in error['message'] and '改派' in error['message']
    _assign(client, ['fixture-a:v1'], '')
    assert client.delete('/targets/categories/' + ids['漏洞靶标']).status_code == 200
    assert repo.read(ta.CATEGORY_COLLECTION, ids['漏洞靶标']) is None
    assert _rows(client)['fixture-a:v1'] is None


def test_category_delete_ignores_images_no_longer_listed(client, images):
    """平台删除镜像不清导入登记——归属里的"幽灵 ref"不得让类别永远删不掉（列表口径）"""
    ids = _ids(client)
    _assign(client, REFS, ids['漏洞靶标'])
    images.listed = []  # 两个镜像都已不在 docker 里，登记仍在
    payload = client.get('/targets/categories').json()['data']['categories']
    assert next(c for c in payload if c['id'] == ids['漏洞靶标'])['count'] == 0
    assert client.delete('/targets/categories/' + ids['漏洞靶标']).status_code == 200
    assert _assign(client, ['fixture-a:v1'], ids['攻击机']).status_code == 200


def test_category_delete_refuses_when_docker_unavailable(client, images):
    ids = _ids(client)
    _assign(client, ['fixture-a:v1'], ids['漏洞靶标'])
    images.down = True
    response = client.delete('/targets/categories/' + ids['漏洞靶标'])
    assert response.status_code == 503
    assert response.json()['error']['code'] == 'DOCKER_UNAVAILABLE'
    assert repo.read(ta.CATEGORY_COLLECTION, ids['漏洞靶标']) is not None
    counts = client.get('/targets/categories').json()['data']['categories']
    assert all(c['count'] is None for c in counts), '查不到不等于没有'
    assert client.delete('/targets/categories/' + ids['攻击机']).status_code == 200, (
        '没有归属的类别不需要 docker'
    )


def test_assign_is_single_select(client, images):
    ids = _ids(client)
    _assign(client, ['fixture-a:v1'], ids['漏洞靶标'])
    _assign(client, ['fixture-a:v1'], ids['攻击机'])
    counts = {c['name']: c['count'] for c in client.get('/targets').json()['data']['categories']}
    assert counts['漏洞靶标'] == 0 and counts['攻击机'] == 1
    owners = [
        cid
        for cid, doc in repo.read(ta.CATEGORY_COLLECTION).items()
        if 'fixture-a:v1' in doc['images']
    ]
    assert owners == [ids['攻击机']]
    assert _rows(client) == {
        'fixture-a:v1': {'id': ids['攻击机'], 'name': '攻击机'},
        'fixture-b:v1': None,
    }


def test_assign_batch_and_clear(client, images):
    ids = _ids(client)
    done = _assign(client, ['fixture-a:v1', 'fixture-b:v1', 'fixture-a:v1'], ids['网络设备'])
    assert done.status_code == 200
    assert done.json()['data'] == {
        'refs': REFS,  # 去重保序
        'category': {'id': ids['网络设备'], 'name': '网络设备'},
    }
    assert all(r['id'] == ids['网络设备'] for r in _rows(client).values())
    cleared = _assign(client, REFS, '')
    assert cleared.json()['data']['category'] is None
    assert all(r is None for r in _rows(client).values())


def test_assign_rejects_unknown_ref_and_category(client, images):
    ids = _ids(client)
    unknown = _assign(client, ['fixture-a:v1', 'ghost:v9'], ids['漏洞靶标'])
    assert unknown.status_code == 400
    assert unknown.json()['error']['code'] == 'REF_UNKNOWN'
    assert unknown.json()['error']['unknown'] == ['ghost:v9']
    assert _rows(client)['fixture-a:v1'] is None, '整个请求被拒，不得部分写入'
    assert _assign(client, ['fixture-a:v1'], 'cat-none').status_code == 404
    empty = client.post('/targets/image/category', json={'refs': [], 'category_id': 'x'})
    assert empty.status_code == 400 and empty.json()['error']['code'] == 'NO_REF'
    images.listed = []
    assert _assign(client, ['fixture-a:v1'], ids['漏洞靶标']).status_code == 200, (
        '归属可以先于镜像载入（按登记口径校验）'
    )


def test_targets_rows_carry_category_and_counts(client, images):
    ids = _ids(client)
    _assign(client, ['fixture-a:v1'], ids['漏洞靶标'])
    data = client.get('/targets').json()['data']
    assert [c['name'] for c in data['categories']] == list(ta.CATEGORY_DEFAULTS)
    assert [c['count'] for c in data['categories']] == [1, 0, 0, 0]
    assert _rows(client)['fixture-a:v1'] == {'id': ids['漏洞靶标'], 'name': '漏洞靶标'}
    assert set(data['images'][0]) >= {
        'ref',
        'size',
        'import_time',
        'created_at',
        'aliases',
        'pieces',
        'has_manifest',
        'category',
    }
    assert data['manifests'] == {}


def test_category_audits(client, images):
    created = client.post('/targets/categories', json={'name': '审计类别'}).json()['data']
    client.post('/targets/categories/' + created['id'], json={'name': '审计类别二'})
    _assign(client, ['fixture-a:v1'], created['id'])
    _assign(client, ['fixture-a:v1'], '')
    client.delete('/targets/categories/' + created['id'])
    rows = platform_db.query_audit(action='category.create')
    assert rows[0]['target'] == '审计类别' and rows[0]['detail'] == {'category_id': created['id']}
    rows = platform_db.query_audit(action='category.rename')
    assert rows[0]['target'] == '审计类别二'
    assert rows[0]['detail'] == {'category_id': created['id'], 'old': '审计类别'}
    rows = platform_db.query_audit(action='image.category.set', limit=10)
    assert rows[0]['target'] == 'fixture-a:v1'
    assert rows[0]['detail'] == {'count': 1, 'old': ['审计类别二'], 'new': None}
    assert rows[1]['detail'] == {'count': 1, 'old': None, 'new': '审计类别二'}
    rows = platform_db.query_audit(action='category.delete')
    assert rows[0]['target'] == '审计类别二'


def test_category_assign_touches_neither_catalogs_nor_revisions(client, images):
    """改类别是轻操作：不碰镜像服务目录、内容哈希与靶标修订"""
    repo.put(
        'image_catalogs',
        'image-fixture',
        {'catalog_id': 'image-fixture', 'image_ref': 'fixture-a:v1', 'revision': 3},
    )
    published = repo.publish('target', 'fixture-a', {'image_ref': 'fixture-a:v1'})
    catalogs_before = repo.read('image_catalogs')
    history_before = repo.history('target', 'fixture-a')
    ids = _ids(client)
    _assign(client, ['fixture-a:v1'], ids['漏洞靶标'])
    _assign(client, ['fixture-a:v1'], '')
    assert repo.read('image_catalogs') == catalogs_before
    assert repo.history('target', 'fixture-a') == history_before
    assert repo.revision('target', 'fixture-a')['version'] == published['version']


def test_import_time_helper_prefers_manifest_then_registration_then_docker_created():
    assert ta._import_time(
        '2026-12-10 08:00:00', '2026-12-09 08:00:00', '2026-12-01 10:00:00 +0800 CST'
    ) == (
        '2026-12-10 08:00:00',
        'imported',
    )
    assert ta._import_time(None, '2026-12-09 08:00:00', '2026-12-01 10:00:00 +0800 CST') == (
        '2026-12-09 08:00:00',
        'registered',
    )
    assert ta._import_time(None, None, '2026-12-01 10:00:00 +0800 CST') == (
        '2026-12-01 10:00',
        'created',
    )
    assert ta._import_time(None, None, 'not-a-docker-time') == ('not-a-docker-time', 'created')
    assert ta._import_time(None, None, None) == (None, 'unknown')


def test_targets_rows_use_registration_then_docker_created_for_import_time(
    client, images, monkeypatch
):
    """此前只读清单 imported_at：没清单的镜像一律「未记录」且排序退化；现按 登记 → docker 创建时间 兜底。"""
    rows = [
        (
            r,
            {
                'Repository': r.rsplit(':', 1)[0],
                'Tag': r.rsplit(':', 1)[1],
                'Size': '1MB',
                'CreatedAt': '2026-12-01 10:20:30 +0800 CST',
            },
        )
        for r in REFS
    ]
    monkeypatch.setattr(ta, '_docker_images', lambda: (rows, 0))
    imports = repo.read('image_imports')
    imports['fixture-b:v1'] = {'ref': 'fixture-b:v1', 'imported_at': '2026-12-05 09:00:00'}
    repo.replace_collection('image_imports', imports)
    listed = client.get('/targets').json()['data']['images']
    by_ref = {row['ref']: row for row in listed}
    assert by_ref['fixture-a:v1']['import_time'] == '2026-12-01 10:20'
    assert by_ref['fixture-a:v1']['import_time_kind'] == 'created'
    assert by_ref['fixture-b:v1']['import_time'] == '2026-12-05 09:00:00'
    assert by_ref['fixture-b:v1']['import_time_kind'] == 'registered'
    assert [row['ref'] for row in listed] == ['fixture-b:v1', 'fixture-a:v1'], (
        '有登记时间的应排在只有创建时间的前面'
    )
