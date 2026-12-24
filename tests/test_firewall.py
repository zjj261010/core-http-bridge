"""防火墙节点 P1 单测（防火墙节点设计-20261224 §8）。

bridge.node_command 以 mock 桩住（不落真实宿主命令）；部署记录落临时仓库，绑定/来源两种身份口径都测。
"""

import sys

sys.path.insert(0, '/opt/core-http-bridge')

import pytest

import firewall as fw

S_IN = '-A DRILL_FW_IN -p tcp -m tcp --dport 22 -m comment --comment "drill:1:1" -j DROP'
S_OUT = '-A DRILL_FW_OUT -p udp -m udp --dport 53 -m comment --comment "drill:1:2" -j ACCEPT'
S_FWD_UNMARKED = '-A DRILL_FW_FWD -p tcp -m tcp --dport 8080 -j DROP'
S_OTHER_SESSION = '-A DRILL_FW_FWD -m comment --comment "drill:2:9" -j ACCEPT'
LIST_SAMPLE = '\n'.join(
    [S_IN, S_OUT, S_FWD_UNMARKED, S_OTHER_SESSION, 'iptables: No chain/target/match by that name.']
)


def deployment(drill_id, bindings=None, source_nodes=None):
    return {
        'deployment_id': 'dep-fw',
        'core_sid': 1,
        'drill_id': drill_id,
        'status': 'running',
        'bindings': bindings or {},
        'source': {'nodes': source_nodes or []},
    }


@pytest.fixture
def fw_setup(client, mock_bridge):
    """运行中会话 + 部署记录(节点 2 = 防火墙,节点 3 = 普通)——setup 型夹具,HTTP 走 client、mock 走 mock_bridge。"""
    import platform_db
    import repository as repo

    drill = platform_db.ensure_drill(1)
    repo.put(
        'deployments', 'dep-fw', deployment(drill, bindings={'2': {'firewall': True}, '3': {}})
    )
    state = type('State', (), {'value': 4})()
    mock_bridge.get_session.return_value = type('Session', (), {'state': state})()


def test_is_firewall_node_bindings_and_source_fallback():
    assert fw.is_firewall_node({'bindings': {'2': {'firewall': True}}}, 2)
    assert fw.is_firewall_node({'source': {'nodes': [{'id': 5, 'firewall': True}]}}, '5')
    assert not fw.is_firewall_node({'bindings': {'2': {}}, 'source': {'nodes': [{'id': 2}]}}, 2)
    assert not fw.is_firewall_node({}, 2)


def test_add_rejects_bad_params(client, mock_bridge, fw_setup):
    for body in (
        {'action': 'drop', 'direction': 'forward', 'proto': 'tcp', 'port': 80},
        {'action': 'block', 'direction': 'sideways', 'proto': 'tcp', 'port': 80},
        {'action': 'block', 'direction': 'forward', 'proto': 'gre', 'port': 80},
        {'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 0},
        {'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': '80'},
        {'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 80, 'iface': 'a;b'},
    ):
        r = client.post('/api/sessions/1/nodes/2/firewall', json=body)
        assert r.status_code == 400, body
        assert 'firewall.rule' not in str(mock_bridge.mock_calls)


def test_add_rejects_non_firewall_node(client, mock_bridge, fw_setup):
    r = client.post(
        '/api/sessions/1/nodes/3/firewall',
        json={'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 80},
    )
    assert r.status_code == 400 and '不是防火墙节点' in r.text


def test_add_requires_runtime(client, mock_bridge):
    import platform_db
    import repository as repo

    drill = platform_db.ensure_drill(7)
    repo.put('deployments', 'dep-fw7', deployment(drill, bindings={'2': {'firewall': True}}))
    mock_bridge.get_session.return_value = type(
        'Session', (), {'state': type('S', (), {'value': 2})()}
    )()
    r = client.post(
        '/api/sessions/7/nodes/2/firewall',
        json={'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 80},
    )
    assert r.status_code == 409 and '会话未运行' in r.text
    mock_bridge.get_session.side_effect = RuntimeError('gone')
    r = client.post(
        '/api/sessions/7/nodes/2/firewall',
        json={'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 80},
    )
    assert r.status_code == 404


def test_add_block_forward_happy_path(client, mock_bridge, monkeypatch, fw_setup):
    audited = []
    monkeypatch.setattr(
        platform_db := __import__('platform_db'),
        'write_audit',
        lambda *a, **k: audited.append((a[0], k)),
    )
    calls = []
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        calls.append(cmd) or (0, '')
    )
    r = client.post(
        '/api/sessions/1/nodes/2/firewall',
        json={'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 8080},
    )
    assert r.status_code == 200, r.text
    data = r.json()['data']
    assert data['seq'] == 1 and data['mark'] == 'drill:1:1'
    assert len(calls) == 2, '先 LIST 分配序号,再下发一条: %r' % (calls,)
    assert calls[0].startswith('iptables -S DRILL_FW_IN')
    assert calls[1] == (
        'iptables -I DRILL_FW_FWD -p tcp --dport 8080 -m comment --comment drill:1:1 -j DROP'
    )
    assert any(
        a == 'firewall.rule'
        and k.get('detail', {}).get('ok')
        and k.get('detail', {}).get('seq') == 1
        for a, k in audited
    )


def test_add_proto_any_expands_two_rules_same_mark(client, mock_bridge, fw_setup):
    calls = []
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        calls.append(cmd) or (0, '')
    )
    r = client.post(
        '/api/sessions/1/nodes/2/firewall',
        json={'action': 'allow', 'direction': 'in', 'proto': 'any', 'port': 53, 'iface': 'eth0'},
    )
    assert r.status_code == 200
    assert [c for c in calls if c.startswith('iptables -I')] == [
        'iptables -I DRILL_FW_IN -i eth0 -p tcp --dport 53 -m comment --comment drill:1:1 -j ACCEPT',
        'iptables -I DRILL_FW_IN -i eth0 -p udp --dport 53 -m comment --comment drill:1:1 -j ACCEPT',
    ]


def test_add_iface_direction_forms(client, mock_bridge, fw_setup):
    calls = []
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        calls.append(cmd) or (0, '')
    )
    client.post(
        '/api/sessions/1/nodes/2/firewall',
        json={'action': 'block', 'direction': 'out', 'proto': 'udp', 'port': 123, 'iface': 'eth1'},
    )
    assert '-o eth1' in calls[-1] and '-i eth1' not in calls[-1]


def test_add_seq_continues_from_existing_marks(client, mock_bridge, fw_setup):
    calls = []
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        calls.append(cmd) or (0, LIST_SAMPLE)
        if cmd.startswith('iptables -S')
        else calls.append(cmd) or (0, '')
    )
    r = client.post(
        '/api/sessions/1/nodes/2/firewall',
        json={'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 443},
    )
    assert r.json()['data']['seq'] == 3, '已有标记 1/2,新规则取 3'


def test_add_failure_reports_502(client, mock_bridge, fw_setup):
    calls = []
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        (0, LIST_SAMPLE) if cmd.startswith('iptables -S') else (1, 'iptables: Permission denied')
    )
    r = client.post(
        '/api/sessions/1/nodes/2/firewall',
        json={'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 443},
    )
    assert r.status_code == 502 and 'Permission denied' in r.text


def test_list_parses_marks_and_skips_noise(client, mock_bridge, fw_setup):
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        0,
        LIST_SAMPLE,
    )
    r = client.get('/api/sessions/1/nodes/2/firewall')
    assert r.status_code == 200
    rules = r.json()['data']['rules']
    assert rules == [
        {
            'direction': 'in',
            'seq': 1,
            'mark': 'drill:1:1',
            'raw': S_IN,
            'proto': 'tcp',
            'port': 22,
            'action': 'block',
        },
        {
            'direction': 'out',
            'seq': 2,
            'mark': 'drill:1:2',
            'raw': S_OUT,
            'proto': 'udp',
            'port': 53,
            'action': 'allow',
        },
    ], rules
    assert r.json()['data']['next_seq'] == 3


def test_list_requires_running_and_firewall(client, mock_bridge, fw_setup):
    mock_bridge.get_session.return_value = type(
        'Session', (), {'state': type('S', (), {'value': 0})()}
    )()
    assert client.get('/api/sessions/1/nodes/2/firewall').status_code == 409
    mock_bridge.get_session.return_value = type(
        'Session', (), {'state': type('S', (), {'value': 4})()}
    )()
    assert client.get('/api/sessions/1/nodes/3/firewall').status_code == 400


def test_delete_by_mark_unquoted(client, mock_bridge, monkeypatch, fw_setup):
    audited = []
    monkeypatch.setattr(
        __import__('platform_db'), 'write_audit', lambda *a, **k: audited.append((a[0], k))
    )
    deletes = []
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        (0, LIST_SAMPLE) if cmd.startswith('iptables -S') else deletes.append(cmd) or (0, '')
    )
    r = client.request('DELETE', '/api/sessions/1/nodes/2/firewall', json={'seq': 1})
    assert r.status_code == 200 and r.json()['data']['removed'] == 1
    assert deletes == [
        'iptables -D DRILL_FW_IN -p tcp -m tcp --dport 22 -m comment --comment drill:1:1 -j DROP'
    ], deletes
    assert any(
        a == 'firewall.rule' and k.get('detail', {}).get('action') == 'delete' for a, k in audited
    )
    r = client.request('DELETE', '/api/sessions/1/nodes/2/firewall', json={'seq': 99})
    assert r.status_code == 404
    r = client.request('DELETE', '/api/sessions/1/nodes/2/firewall', json={'seq': 0})
    assert r.status_code == 400


def test_modify_replaces_rule_keeping_seq(client, mock_bridge, monkeypatch, fw_setup):
    """PATCH = 撤旧 + 同序号重下发;改方向落到新链,标记不变。"""
    audited = []
    monkeypatch.setattr(
        __import__('platform_db'), 'write_audit', lambda *a, **k: audited.append((a[0], k))
    )
    calls = []

    def fake(sid, nid, cmd, wait=True, shell=True):
        calls.append(cmd)
        return (0, LIST_SAMPLE) if cmd.startswith('iptables -S') else (0, '')

    mock_bridge.node_command.side_effect = fake
    r = client.request(
        'PATCH',
        '/api/sessions/1/nodes/2/firewall',
        json={'seq': 1, 'action': 'allow', 'direction': 'forward', 'proto': 'udp', 'port': 9999},
    )
    assert r.status_code == 200, r.text
    data = r.json()['data']
    assert data['seq'] == 1 and data['mark'] == 'drill:1:1', '序号/标记保持不变'
    assert calls[0].startswith('iptables -S DRILL_FW_IN')
    assert calls[1] == (
        'iptables -D DRILL_FW_IN -p tcp -m tcp --dport 22 -m comment --comment drill:1:1 -j DROP'
    ), calls[1]
    assert calls[2] == (
        'iptables -I DRILL_FW_FWD -p udp --dport 9999 -m comment --comment drill:1:1 -j ACCEPT'
    ), calls[2]
    entry = next(
        k for a, k in audited if a == 'firewall.rule' and k.get('detail', {}).get('updated')
    )
    assert entry['detail']['ok'] and entry['detail']['seq'] == 1 and entry['detail']['port'] == 9999


def test_modify_proto_any_expands_two_rules_same_mark(client, mock_bridge, fw_setup):
    calls = []
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        calls.append(cmd) or (0, LIST_SAMPLE)
        if cmd.startswith('iptables -S')
        else calls.append(cmd) or (0, '')
    )
    r = client.request(
        'PATCH',
        '/api/sessions/1/nodes/2/firewall',
        json={'seq': 1, 'action': 'block', 'direction': 'out', 'proto': 'any', 'port': 53},
    )
    assert r.status_code == 200
    adds = [c for c in calls if c.startswith('iptables -I')]
    assert adds == [
        'iptables -I DRILL_FW_OUT -p tcp --dport 53 -m comment --comment drill:1:1 -j DROP',
        'iptables -I DRILL_FW_OUT -p udp --dport 53 -m comment --comment drill:1:1 -j DROP',
    ], adds
    assert len([c for c in calls if c.startswith('iptables -D')]) == 1, '旧单条只撤一条'


def test_modify_rejects_bad_seq_params_and_non_firewall(client, mock_bridge, fw_setup):
    base = {'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 80}
    for body in (
        {**base, 'seq': 0},
        {**base, 'seq': '1'},
        {**base, 'seq': 1, 'action': 'drop'},
        {**base, 'seq': 1, 'proto': 'gre'},
        {**base, 'seq': 1, 'port': 70000},
        {**base, 'seq': 1, 'iface': 'a;b'},
    ):
        r = client.request('PATCH', '/api/sessions/1/nodes/2/firewall', json=body)
        assert r.status_code == 400, body
    r = client.request('PATCH', '/api/sessions/1/nodes/3/firewall', json={**base, 'seq': 1})
    assert r.status_code == 400 and '不是防火墙节点' in r.text


def test_modify_missing_seq_404(client, mock_bridge, fw_setup):
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        0,
        LIST_SAMPLE,
    )
    r = client.request(
        'PATCH',
        '/api/sessions/1/nodes/2/firewall',
        json={'seq': 99, 'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 80},
    )
    assert r.status_code == 404 and '可能已被撤除' in r.text


def test_modify_failure_reports_502(client, mock_bridge, fw_setup):
    mock_bridge.node_command.side_effect = lambda sid, nid, cmd, wait=True, shell=True: (
        (0, LIST_SAMPLE)
        if cmd.startswith('iptables -S')
        else (1, 'iptables: Permission denied')
        if cmd.startswith('iptables -I')
        else (0, '')
    )
    r = client.request(
        'PATCH',
        '/api/sessions/1/nodes/2/firewall',
        json={'seq': 1, 'action': 'block', 'direction': 'forward', 'proto': 'tcp', 'port': 443},
    )
    assert r.status_code == 502 and '规则修改失败' in r.text and 'Permission denied' in r.text


def test_apply_baseline_runs_and_audits(monkeypatch):
    audited = []
    monkeypatch.setattr(
        __import__('platform_db'), 'write_audit', lambda *a, **k: audited.append((a[0], k))
    )
    calls = []
    monkeypatch.setattr(
        fw,
        '_bridge',
        lambda: type(
            'B',
            (),
            {
                'node_command': staticmethod(
                    lambda sid, nid, cmd, wait=True, shell=True: calls.append((nid, cmd)) or (0, '')
                )
            },
        )(),
    )
    out = fw.apply_baseline(9, [3, 4])
    assert all(e['ok'] and e['node_id'] in (3, 4) for e in out) and len(calls) == 2
    cmd = calls[0][1]
    for token in (
        'DRILL_FW_IN',
        'DRILL_FW_OUT',
        'DRILL_FW_FWD',
        'ip_forward=1',
        'rp_filter=0',
        'iptables -F DRILL_FW_IN',
    ):
        assert token in cmd, token
    assert 'drill:' not in cmd, '基线命令不带规则标记(启动即清链=回基线)'


def test_apply_baseline_failure_does_not_raise(monkeypatch):
    monkeypatch.setattr(
        fw,
        '_bridge',
        lambda: type(
            'B',
            (),
            {
                'node_command': staticmethod(
                    lambda sid, nid, cmd, wait=True, shell=True: (1, 'iptables: unknown')
                )
            },
        )(),
    )
    out = fw.apply_baseline(9, [3])
    assert out == [{'node_id': 3, 'ok': False, 'rc': 1, 'error': 'iptables: unknown'}]

    def broken(sid, nid, cmd, wait=True, shell=True):
        raise RuntimeError('通道断')

    monkeypatch.setattr(
        fw, '_bridge', lambda: type('B', (), {'node_command': staticmethod(broken)})()
    )
    out = fw.apply_baseline(9, [3])
    assert not out[0]['ok'] and '通道断' in out[0]['error']
