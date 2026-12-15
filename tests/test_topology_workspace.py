"""Workspace behavior across saved configurations, live identities and retained history."""

from types import SimpleNamespace

import pytest

import platform_db as db
import repository as repo


def summary(sid=41, state=4):
    return SimpleNamespace(id=sid, state=state, nodes=2, file='', dir='/test/session')


def definition():
    return {
        'name': '原生拓扑',
        'nodes': [
            {'id': 1, 'name': 'a', 'type': 'default', 'model': 'bare', 'services': []},
            {'id': 2, 'name': 'b', 'type': 'default', 'model': 'bare', 'services': []},
        ],
        'links': [
            {
                'node1_id': 1,
                'node2_id': 2,
                'iface1': {'id': 0, 'ip4': '10.90.0.1', 'ip4_mask': 24},
                'iface2': {'id': 0, 'ip4': '10.90.0.2', 'ip4_mask': 24},
            }
        ],
        'extension': {'keep': 'unchanged'},
    }


def test_local_import_checks_name_and_template_without_saving(client):
    stored = definition()
    client.post('/topologies', json={'definition': stored}).raise_for_status()
    response = client.post('/topologies/import-check', json={'definition': stored})
    assert response.json()['data'] == {'same_name': True}
    stored['nodes'][0].update(instance='deleted-template', instance_version=3)
    response = client.post('/topologies/import-check', json={'definition': stored})
    assert response.status_code == 400 and 'deleted-template / 3' in response.text
    assert len(repo.read('topologies')) == 1
    assert not repo.read('deployments')


def test_history_pages_return_summaries_and_fetch_complete_record_separately(client, mock_bridge):
    mock_bridge.get_sessions.return_value = []
    saved = client.post('/topologies', json={'definition': definition()}).json()['data']
    for index in range(4):
        run = {
            'deployment_id': f'run-{index}',
            'drill_id': f'drill-{index}',
            'created_at': f'2026-11-18 10:00:0{index}',
            'status': 'closed',
            'source': definition(),
            'topology_id': saved['topology_id'] if index < 3 else None,
        }
        repo.put('deployments', run['deployment_id'], run)
    first = client.get(
        '/deployment-history', params={'limit': 2, 'topology_id': saved['topology_id']}
    ).json()['data']
    second = client.get(
        '/deployment-history', params={'limit': 2, 'offset': 2, 'topology_id': saved['topology_id']}
    ).json()['data']
    assert [row['deployment_id'] for row in first['items']] == ['run-2', 'run-1']
    assert first['has_more'] and not second['has_more']
    assert [row['deployment_id'] for row in second['items']] == ['run-0']
    assert 'source' not in first['items'][0] and first['items'][0]['node_count'] == 2
    assert client.get('/deployments/run-2').json()['data']['source'] == definition()
    archive = client.get('/topology-workspace', params={'summary': True}).json()['data'][
        'deployments'
    ]
    assert [row['deployment_id'] for row in archive] == ['run-3']
    assert 'source' in client.get('/topology-workspace').json()['data']['deployments'][0]


def test_workspace_shows_unbound_live_session_without_creating_saved_topology(client, mock_bridge):
    mock_bridge.get_sessions.return_value = [summary()]
    result = client.get('/topology-workspace').json()['data']
    assert result['topologies'] == []
    assert result['sessions'][0]['state'] == 4
    assert result['sessions'][0]['drill_id'] is None
    assert result['sessions'][0]['identity'] == 'test-identity:41'
    assert repo.read('topologies') == {}
    assert repo.read('deployments') == {}


def test_workspace_uses_actual_state_and_never_matches_reused_session_number(client, mock_bridge):
    db.issue_drill(41, identity='old-entity')
    old = db.get_active_drill(41)
    db.close_drill(41)
    current = db.issue_drill(41, identity='test-identity:41')
    repo.put(
        'deployments',
        'old',
        {'deployment_id': 'old', 'core_sid': 41, 'drill_id': old, 'status': 'running'},
    )
    repo.put(
        'deployments',
        'new',
        {'deployment_id': 'new', 'core_sid': 41, 'drill_id': current, 'status': 'running'},
    )
    mock_bridge.get_sessions.return_value = [summary(state=1)]
    result = client.get('/topology-workspace').json()['data']
    runs = {r['deployment_id']: r for r in result['deployments']}
    assert runs['old']['live'] is False
    assert runs['old']['current_status'] == '历史记录'
    assert runs['new']['live'] is True
    assert runs['new']['current_state'] == 1
    assert runs['new']['current_status'] == '未启动'
    assert (
        repo.read('deployments', 'old')['status'] == 'running'
    )  # Historical facts are not rewritten by a GET.


def test_workspace_does_not_trust_stale_database_identity(client, mock_bridge):
    drill = db.issue_drill(41, identity='old-entity')
    repo.put(
        'deployments',
        'stale',
        {'deployment_id': 'stale', 'core_sid': 41, 'drill_id': drill, 'status': 'running'},
    )
    mock_bridge.get_sessions.return_value = [summary()]
    result = client.get('/topology-workspace').json()['data']
    assert not result['deployments'][0]['live']
    assert result['sessions'][0]['drill_id'] is None


def test_saved_topologies_and_history_remain_available_when_core_is_offline(client, mock_bridge):
    saved = client.post('/topologies', json={'definition': definition()}).json()['data']
    repo.put('deployments', 'past', {'deployment_id': 'past', 'status': 'running', 'core_sid': 41})
    mock_bridge.get_sessions.side_effect = ConnectionError('offline')
    result = client.get('/topology-workspace').json()['data']
    assert result['topologies'][0]['topology_id'] == saved['topology_id']
    assert result['runtime_error']
    assert result['deployments'][0]['current_status'] == '状态待确认'
    assert result['sessions'] == []


@pytest.mark.parametrize('action', ['stop', 'delete', 'connectivity', 'capture'])
def test_obsolete_view_cannot_operate_on_reused_session(client, mock_bridge, action):
    result = client.post(
        '/topology-workspace/sessions/41/' + action,
        json={'identity': 'old-entity', 'definition': definition()},
    )
    assert result.status_code == 409
    mock_bridge.get_session.assert_not_called()
    mock_bridge.stop_session.assert_not_called()
    mock_bridge.delete_session.assert_not_called()
    assert repo.read('topologies') == {}


def test_capture_links_running_session_to_saved_configuration_without_changing_execution(
    client, mock_bridge
):
    drill = db.issue_drill(41, identity='test-identity:41')
    frozen = definition()
    repo.put(
        'deployments',
        'live',
        {
            'deployment_id': 'live',
            'core_sid': 41,
            'drill_id': drill,
            'status': 'running',
            'execution_definition': frozen,
        },
    )
    mock_bridge.get_session.return_value = summary()
    mock_bridge.get_sessions.return_value = [summary()]
    edited = definition()
    edited['name'] = '另存拓扑'
    response = client.post(
        '/topology-workspace/sessions/41/capture',
        json={'identity': 'test-identity:41', 'definition': edited},
    )
    assert response.status_code == 200, response.text
    saved = response.json()['data']
    run = repo.read('deployments', 'live')
    assert run['execution_definition'] == frozen
    assert not run.get('topology_id')
    assert run['captured_topology_id'] == saved['topology_id']
    workspace = client.get('/topology-workspace').json()['data']
    assert workspace['deployments'][0]['saved_topology_id'] == saved['topology_id']
    assert workspace['deployments'][0]['live']


@pytest.mark.parametrize(
    'iface,options',
    [
        ({'ip4': 'bad-address'}, {}),
        ({'ip4': '::1'}, {}),
        ({'ip4_mask': 33}, {}),
        ({'ip6_mask': 129}, {}),
        ({'id': -1}, {}),
        ({'mtu': 10}, {}),
        ({}, {'delay': -5}),
        ({}, {'loss': 101}),
        ({}, {'dup': -1}),
    ],
)
def test_invalid_link_settings_rejected_before_saving(client, iface, options):
    topo = definition()
    topo['links'][0]['iface1'] = iface
    topo['links'][0]['options'] = options
    response = client.post('/topologies', json={'definition': topo})
    assert response.status_code == 400, response.text
    assert repo.read('topologies') == {}


def test_link_edit_round_trip_retains_extensions_and_zero_mask(client):
    topo = definition()
    topo['nodes'][0]['type'] = 'PC'
    topo['links'][0]['iface1']['ip4_mask'] = 0
    topo['links'][0]['extension'] = {'vendor': 'keep'}
    topo['links'][0]['options'] = {'delay': 100, 'loss': 0.5, 'unidirectional': True}
    created = client.post('/topologies', json={'definition': topo})
    assert created.status_code == 201, created.text
    record = created.json()['data']
    loaded = client.get('/topologies/' + record['topology_id']).json()['data']['definition']
    assert loaded['extension'] == topo['extension']
    assert loaded['links'][0]['extension'] == {'vendor': 'keep'}
    assert loaded['links'][0]['iface1']['ip4_mask'] == 0
    assert loaded['links'][0]['options']['unidirectional'] is True


def test_workspace_summary_includes_accurate_history_counts(client, mock_bridge):
    mock_bridge.get_sessions.return_value = [summary(sid=11, state=4)]
    topo_a = client.post('/topologies', json={'definition': definition()}).json()['data']
    topo_b_def = definition()
    topo_b_def['name'] = '拓扑B'
    topo_b = client.post('/topologies', json={'definition': topo_b_def}).json()['data']
    active_drill = db.issue_drill(11, identity='test-identity:11')
    # 1 条活跃部署（不应计入已结束历史），2 条 topo_a 已结束历史，1 条 captured topo_b 历史
    repo.put(
        'deployments',
        'dep-live',
        {
            'deployment_id': 'dep-live',
            'topology_id': topo_a['topology_id'],
            'core_sid': 11,
            'drill_id': active_drill,
            'status': 'running',
            'created_at': '2026-12-14 10:00:00',
        },
    )
    for i in range(2):
        repo.put(
            'deployments',
            f'dep-a-{i}',
            {
                'deployment_id': f'dep-a-{i}',
                'topology_id': topo_a['topology_id'],
                'drill_id': f'd-closed-a-{i}',
                'status': 'closed',
                'created_at': f'2026-12-14 09:00:0{i}',
            },
        )
    repo.put(
        'deployments',
        'dep-b-cap',
        {
            'deployment_id': 'dep-b-cap',
            'captured_topology_id': topo_b['topology_id'],
            'drill_id': 'd-closed-b',
            'status': 'closed',
            'created_at': '2026-12-14 08:00:00',
        },
    )
    ws = client.get('/topology-workspace', params={'summary': True}).json()['data']
    assert ws['history_counts'][topo_a['topology_id']] == 2
    assert ws['history_counts'][topo_b['topology_id']] == 1


def test_prune_deployments_supports_topology_id_scope(client):
    for dep_id, tid in [('d1', 'topo-a'), ('d2', 'topo-a'), ('d3', 'topo-b'), ('d4', None)]:
        repo.put(
            'deployments',
            dep_id,
            {
                'deployment_id': dep_id,
                'topology_id': tid,
                'drill_id': f'drill-{dep_id}',
                'status': 'closed',
                'created_at': '2026-12-14 10:00:00',
            },
        )
    scoped = client.post('/deployments/prune', json={'topology_id': 'topo-a'}).json()['data']
    assert set(scoped['removed']) == {'d1', 'd2'}
    assert scoped['kept'] == 2
    assert set(repo.read('deployments').keys()) == {'d3', 'd4'}

    global_res = client.post('/deployments/prune').json()['data']
    assert set(global_res['removed']) == {'d3', 'd4'}
    assert global_res['kept'] == 0


def test_delete_topology_optional_history_cleanup_and_realhost_guard(client, monkeypatch):
    import realhost as rh

    topo_a = client.post('/topologies', json={'definition': definition()}).json()['data']
    topo_b_def = definition()
    topo_b_def['name'] = '保留拓扑B'
    topo_b = client.post('/topologies', json={'definition': topo_b_def}).json()['data']
    repo.put(
        'deployments',
        'dep-a-ok',
        {
            'deployment_id': 'dep-a-ok',
            'topology_id': topo_a['topology_id'],
            'drill_id': 'd-a-ok',
            'status': 'closed',
        },
    )
    repo.put(
        'deployments',
        'dep-a-stuck',
        {
            'deployment_id': 'dep-a-stuck',
            'topology_id': topo_a['topology_id'],
            'core_sid': 5,
            'drill_id': 'd-a-stuck',
            'status': 'closed',
            'realhost_state': [{'name': 'rh1', 'veth_host': 'veth_rh1', 'released': False}],
        },
    )
    repo.put(
        'deployments',
        'dep-b-keep',
        {
            'deployment_id': 'dep-b-keep',
            'topology_id': topo_b['topology_id'],
            'drill_id': 'd-b-keep',
            'status': 'closed',
        },
    )

    # 默认不传参数：向后兼容，保留历史
    default_topo_def = definition()
    default_topo_def['name'] = '默认删配置'
    topo_c = client.post('/topologies', json={'definition': default_topo_def}).json()['data']
    repo.put(
        'deployments',
        'dep-c-keep',
        {
            'deployment_id': 'dep-c-keep',
            'topology_id': topo_c['topology_id'],
            'drill_id': 'd-c-keep',
            'status': 'closed',
        },
    )
    res_default = client.delete('/topologies/' + topo_c['topology_id']).json()['data']
    assert res_default['removed_history'] == []
    assert repo.read('deployments', 'dep-c-keep') is not None

    # delete_history=true：清理 topo_a 终态历史，真机回收失败项保留在 kept_history，不动 topo_b
    monkeypatch.setattr(
        rh, 'teardown', lambda states, sid=None: [{'name': 'rh1', 'ok': False, 'errors': ['busy']}]
    )
    res = client.delete(
        '/topologies/' + topo_a['topology_id'], params={'delete_history': 'true'}
    ).json()['data']
    assert res['removed_history'] == ['dep-a-ok']
    assert res['kept_history'] == ['dep-a-stuck']
    assert repo.read('topologies', topo_a['topology_id']) is None
    assert repo.read('deployments', 'dep-a-ok') is None
    assert repo.read('deployments', 'dep-a-stuck') is not None
    assert repo.read('deployments', 'dep-b-keep') is not None
    audits = db.query_audit(action='topology.delete', limit=10)
    assert any(a['target'] == '原生拓扑' for a in audits)


def test_delete_topology_stop_sessions_and_delete_history_cleans_all(client, mock_bridge):
    topo = client.post('/topologies', json={'definition': definition()}).json()['data']
    drill_id = db.issue_drill(15, identity='test-identity:15')
    tpl = repo.publish('template', 'tpl-demo', {'runtime_type': 'netns', 'services': []})
    db.register_deploy_ref(drill_id, 15, 1, 'tpl-demo', tpl['version'])
    repo.put(
        'deployments',
        'dep-live-15',
        {
            'deployment_id': 'dep-live-15',
            'topology_id': topo['topology_id'],
            'core_sid': 15,
            'drill_id': drill_id,
            'status': 'running',
        },
    )
    mock_bridge.get_sessions.return_value = [summary(sid=15, state=4)]
    mock_bridge.get_session.side_effect = [
        SimpleNamespace(state=4),
        SimpleNamespace(state=1),
    ]
    mock_bridge.stop_session.return_value = True
    mock_bridge.delete_session.return_value = True

    resp = client.delete(
        '/topologies/' + topo['topology_id'],
        params={'stop_sessions': 'true', 'delete_history': 'true'},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()['data']
    assert payload['stopped_sessions'] == [15]
    assert payload['removed_history'] == ['dep-live-15']
    assert payload['kept_history'] == []
    assert repo.read('topologies', topo['topology_id']) is None
    assert repo.read('deployments', 'dep-live-15') is None
    assert db.drill_status(drill_id) == 'closed'
    assert db.query_deploy_refs('tpl-demo') == []


def test_delete_topology_stop_session_failure_preserves_topology(client, mock_bridge):
    topo = client.post('/topologies', json={'definition': definition()}).json()['data']
    drill_id = db.issue_drill(16, identity='test-identity:16')
    repo.put(
        'deployments',
        'dep-live-16',
        {
            'deployment_id': 'dep-live-16',
            'topology_id': topo['topology_id'],
            'core_sid': 16,
            'drill_id': drill_id,
            'status': 'running',
        },
    )
    mock_bridge.get_sessions.return_value = [summary(sid=16, state=4)]
    mock_bridge.get_session.return_value = SimpleNamespace(state=1)
    mock_bridge.delete_session.return_value = False

    resp = client.delete(
        '/topologies/' + topo['topology_id'],
        params={'stop_sessions': 'true', 'delete_history': 'true'},
    )
    assert resp.status_code == 502
    assert '已保留拓扑配置' in resp.text
    assert repo.read('topologies', topo['topology_id']) is not None
    assert repo.read('deployments', 'dep-live-16') is not None
