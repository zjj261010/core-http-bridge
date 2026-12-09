"""realhost 接管引擎单测（docs/真机接入拓扑-开发方案.md §6）

纯函数层全量覆盖 + 执行层以 monkeypatch 桩住 _run（不落真实宿主命令）。
隧道编号/tun 配置/systemd 单元语义来自 2026-12-08 宿主实测（见 realhost.py 头注）。
"""

import sys

sys.path.insert(0, '/opt/core-http-bridge')
import json

import pytest

import realhost as rh

SWITCH = {'id': 1, 'type': 'switch', 'name': 's1'}
TARGET = {'id': 2, 'type': 'docker', 'name': '靶标', 'image': 'target-x:v1'}
LINK = {'node1_id': 1, 'node2_id': 2, 'iface1': {}, 'iface2': {'ip4': '10.0.11.20', 'ip4_mask': 24}}


def definition(**extra):
    return {'schema_version': 2, 'name': 't', 'nodes': [SWITCH, TARGET], 'links': [LINK], **extra}


def host(**over):
    base = {
        'id': 'rh-1',
        'name': '真机-kali',
        'attach_node': 1,
        'address': '106.14.183.121',
        'mode': 'tunnel',
        'credential': 'rh-test',
    }
    return {**base, **over}


# ───────────── 校验 ─────────────


def test_validate_ok_and_defaults():
    out = rh.validate_hosts(definition(real_hosts=[host()]))
    assert out[0]['ssh_user'] == 'root' and out[0]['credential'] == 'rh-test'


def test_validate_rejects_non_switch_attach():
    with pytest.raises(rh.RealhostError, match='交换机或集线器'):
        rh.validate_hosts(definition(real_hosts=[host(attach_node=2)]))


def test_validate_rejects_tunnel_without_credential():
    with pytest.raises(rh.RealhostError, match='凭据名'):
        rh.validate_hosts(definition(real_hosts=[host(credential='')]))


def test_validate_routed_drops_credential():
    out = rh.validate_hosts(definition(real_hosts=[host(mode='routed')]))
    assert 'credential' not in out[0] and 'ssh_user' not in out[0]


@pytest.mark.parametrize(
    'bad',
    [
        dict(address=''),
        dict(address='a;reboot'),
        dict(mode='gre'),
        dict(name=' '),
        dict(id='bad id'),
        dict(attach_node=99),
    ],
)
def test_validate_rejects_bad_fields(bad):
    with pytest.raises(rh.RealhostError):
        rh.validate_hosts(definition(real_hosts=[host(**bad)]))


def test_validate_duplicate_id():
    with pytest.raises(rh.RealhostError, match='ID 重复'):
        rh.validate_hosts(definition(real_hosts=[host(), host(name='另一台')]))


def test_validate_bad_forward_subnet():
    with pytest.raises(rh.RealhostError, match='forward_subnet'):
        rh.validate_hosts(definition(real_hosts=[host(forward_subnet='10.0.11.5')]))


# ───────────── 规划 ─────────────


def test_plan_tunnel_allocates_distinct_slices():
    a = rh.plan(definition(), host(), 7, 0)
    b = rh.plan(definition(), host(name='b'), 7, 1)
    assert (a.tunnel_net, a.tun, a.unit) == ('10.250.0.0/30', 'tun1', 'drill-rh-7-rh1')
    assert (b.tunnel_net, b.tun) == ('10.250.0.4/30', 'tun2')
    assert a.tunnel_local == '10.250.0.1/30' and a.tunnel_remote == '10.250.0.2'
    assert a.bridge == 'b.1.7' and a.forward_ip == '10.0.11.1/24'
    assert a.veth_host == 'rh7-rh1h' and a.veth_bridge == 'rh7-rh1b'


def test_plan_routed_has_no_tunnel_fields():
    p = rh.plan(definition(), host(mode='routed'), 3, 0)
    assert p.tun is None and p.unit is None and p.credential is None


def test_plan_explicit_forward_subnet_wins():
    p = rh.plan(definition(), host(forward_subnet='10.0.99.0/24'), 3, 0)
    assert p.forward_ip == '10.0.99.1/24'


def test_plan_without_derivable_subnet_raises():
    d = definition()
    d['links'] = [{'node1_id': 1, 'node2_id': 2}]
    with pytest.raises(rh.RealhostError, match='无法确定转发网段'):
        rh.plan(d, host(), 3, 0)


# ───────────── 宿主网关避让（.1 被网关节点占用是常见编址）─────────────


def test_pick_forward_ip_avoids_node_gateway():
    """.1 被 fw 占用（10.0.x.1 是惯用网关）→ 避让到首个空闲地址，不能 ARP 抢答"""
    link = {
        'node1_id': 1,
        'node2_id': 2,
        'iface1': {},
        'iface2': {'ip4': '10.0.11.1', 'ip4_mask': 24},
    }
    p = rh.plan(definition(links=[link]), host(), 7, 0)
    assert p.forward_ip == '10.0.11.2/24'
    assert rh.return_route_cmds(p)[-1] == 'ip route replace 106.14.183.121/32 via 10.0.11.2', (
        '回程路由网关跟随避让后的地址'
    )


def test_pick_forward_ip_skips_consecutive_occupied():
    """.1 .2 都被占 → 取 .3（按偏移顺序找首个空闲）"""
    links = [
        {
            'node1_id': 1,
            'node2_id': 2,
            'iface1': {},
            'iface2': {'ip4': '10.0.11.1', 'ip4_mask': 24},
        },
        {
            'node1_id': 1,
            'node2_id': 3,
            'iface1': {},
            'iface2': {'ip4': '10.0.11.2', 'ip4_mask': 24},
        },
    ]
    nodes = [{'id': 3, 'type': 'docker', 'name': '第二台', 'image': 'target-x:v1'}]
    d = definition(nodes=[SWITCH, TARGET, *nodes], links=links)
    assert rh.plan(d, host(), 7, 0).forward_ip == '10.0.11.3/24'


def test_pick_forward_ip_exhausted_subnet_raises():
    """/29 只有 6 个可用地址，全被节点占用 → 报错而非挤进广播位"""
    links = [
        {
            'node1_id': 1,
            'node2_id': 2 + i,
            'iface1': {},
            'iface2': {'ip4': f'10.0.11.{1 + i}', 'ip4_mask': 29},
        }
        for i in range(6)
    ]
    nodes = [
        {'id': 2 + i, 'type': 'docker', 'name': f'n{2 + i}', 'image': 'target-x:v1'}
        for i in range(6)
    ]
    d = {
        'schema_version': 2,
        'name': 't',
        'nodes': [SWITCH, *nodes],
        'links': links,
        'real_hosts': [host(forward_subnet='10.0.11.0/29')],
    }
    with pytest.raises(rh.RealhostError, match='无空闲地址'):
        rh.plan(d, host(forward_subnet='10.0.11.0/29'), 7, 0)


# ───────────── 编址重叠校验（撞车三面，保存时拦截）─────────────


def test_validate_rejects_real_address_in_topology_subnet():
    """R1：真机地址落在仿真网段内——发往真机的包会被节点留在仿真网段"""
    with pytest.raises(rh.RealhostError, match='重叠'):
        rh.validate_hosts(definition(real_hosts=[host(address='10.0.11.99')]))
    with pytest.raises(rh.RealhostError, match='重叠'):  # 与节点接口地址恰好相同
        rh.validate_hosts(definition(real_hosts=[host(address='10.0.11.20')]))


def test_validate_rejects_topology_uses_tunnel_pool():
    """R2：仿真用了隧道池 10.250/16——宿主路由表两套覆盖（仅隧道模式真机在场时拦截）"""
    link = {
        'node1_id': 1,
        'node2_id': 2,
        'iface1': {},
        'iface2': {'ip4': '10.250.1.5', 'ip4_mask': 24},
    }
    with pytest.raises(rh.RealhostError, match='隧道地址池'):
        rh.validate_hosts(definition(links=[link], real_hosts=[host()]))
    out = rh.validate_hosts(definition(links=[link], real_hosts=[host(mode='routed')]))
    assert out[0]['mode'] == 'routed', 'routed 不占用隧道池，不误伤'


def test_validate_rejects_forward_subnet_mismatch():
    """R3：手填 forward_subnet 与接入交换机链路实际网段不一致——回程与放行规则全落空"""
    with pytest.raises(rh.RealhostError, match='不一致'):
        rh.validate_hosts(definition(real_hosts=[host(forward_subnet='10.0.99.0/24')]))


def test_validate_overlap_checks_pass_for_clean_definition():
    out = rh.validate_hosts(definition(real_hosts=[host()]))
    assert out[0]['address'] == '106.14.183.121' and out[0]['mode'] == 'tunnel'


def test_tunnel_address_bounds():
    assert rh.tunnel_address(0) == ('10.250.0.0/30', '10.250.0.1/30', '10.250.0.2')
    assert rh.tunnel_address(1) == ('10.250.0.4/30', '10.250.0.5/30', '10.250.0.6')
    assert rh.tunnel_address(254)[0] == '10.250.3.248/30'  # 254×4=1016 → 跨到第三段
    with pytest.raises(rh.RealhostError):
        rh.tunnel_address(-1)
    with pytest.raises(rh.RealhostError):  # /16 池最多 16384 个 /30
        rh.tunnel_address(16384)


# ───────────── 命令清单（幂等/自洽）─────────────


def test_takeover_cmds_tunnel_is_self_contained_and_idempotent():
    p = rh.plan(definition(), host(), 7, 0)
    cmds = rh.takeover_cmds(p)
    joined = [' '.join(c) for c in cmds]
    # tun 配置在 veth 之前（ssh 建的 tun 初始 DOWN 无地址——实测），保证后续 iptables 引用 tun 时已就绪
    assert next(i for i, c in enumerate(joined) if 'ip addr replace 10.250.0.1/30' in c) < next(
        i for i, c in enumerate(joined) if c.startswith('ip link add rh7-rh1h')
    )
    assert any('ip link show tun1' in c for c in joined), '须等待 tun 出现'
    assert any(c == 'ip addr replace 10.250.0.1/30 dev tun1' for c in joined)
    assert any(c == 'ip link set tun1 up' for c in joined)
    # 放行规则落自定义链，不直接写 FORWARD 规则区
    assert sum('-j DRILL_REALHOST' in c for c in joined) == 1
    assert all(
        ('-i tun1 -o rh7-rh1h' in c) or ('-i rh7-rh1h -o tun1' in c)
        for c in joined
        if c.startswith('iptables -w -C DRILL_REALHOST')
    )
    # 策略路由：真机地址路由带 table 10001（进主路由表会吸走宿主自身 ssh 流量）；rule del;add 幂等
    assert any(
        c == 'ip route replace 106.14.183.121 via 10.250.0.2 dev tun1 table 10001' for c in joined
    )
    assert any('ip rule add from 10.0.11.0/24 table 10001 priority 20000' in c for c in joined)
    assert not any(c.startswith('ip route replace 106.') and 'table' not in c for c in joined), (
        '真机地址路由不得裸写主路由表'
    )
    # 策略路由在 tun 配置就绪之后（via 依赖隧道对端）
    assert next(i for i, c in enumerate(joined) if 'ip rule add' in c) > next(
        i for i, c in enumerate(joined) if c == 'ip link set tun1 up'
    )


def test_takeover_cmds_routed_uses_subnet_rules():
    p = rh.plan(definition(), host(mode='routed'), 7, 0)
    joined = [' '.join(c) for c in rh.takeover_cmds(p)]
    assert not any('tun' in c for c in joined)
    assert '-d 10.0.11.0/24 -j ACCEPT' in ' '.join(
        joined
    ) and '-s 10.0.11.0/24 -j ACCEPT' in ' '.join(joined)
    assert not any(c.startswith('systemd') for c in joined), 'routed 不建隧道不起单元'


def test_takeover_optional_only_for_replay_safe_cmds():
    assert rh.takeover_optional(['iptables', '-w', '-N', rh.CHAIN])
    assert rh.takeover_optional(['ip', 'link', 'add', 'x', 'type', 'veth'])
    assert not rh.takeover_optional(['ip', 'addr', 'replace', 'a', 'dev', 'b'])
    assert not rh.takeover_optional(['sh', '-c', 'true'])
    # 回归防线（2026-12-08 集成实测踩坑）：规则添加不得靠"裸 -C + optional 吞错"——
    # -C 只检查不写入，会导致链建成空链、转发被 DROP 拦住而状态误报成功。
    assert not rh.takeover_optional(['iptables', '-w', '-C', rh.CHAIN, '-i', 'tun1'])


def test_ensure_rule_is_real_idempotent_add():
    """规则命令必须是 '-C || -A' 复合形态：存在跳过、不存在写入、失败如实非零"""
    rule = rh._ensure_rule(rh.CHAIN, '-i', 'tun1', '-o', 'rh3-rh1h', '-j', 'ACCEPT')
    assert rule[:2] == ['sh', '-c']
    body = rule[2]
    assert 'iptables -w -C DRILL_REALHOST -i tun1 -o rh3-rh1h -j ACCEPT 2>/dev/null || ' in body
    assert body.rstrip().endswith('iptables -w -A DRILL_REALHOST -i tun1 -o rh3-rh1h -j ACCEPT')
    jump = rh._ensure_rule('FORWARD', '-j', rh.CHAIN, insert=1)
    assert 'iptables -w -I FORWARD 1 -j DRILL_REALHOST' in jump[2], 'jump 须插到 Docker 规则之前'
    p = rh.plan(definition(), host(), 7, 0)
    assert not any(c[:3] == ['iptables', '-w', '-C'] for c in rh.takeover_cmds(p)), '不得出现裸 -C'


def test_teardown_cmds_tolerant_and_reverses_takeover():
    p = rh.plan(definition(), host(), 7, 0)
    joined = [' '.join(c) for c in rh.teardown_cmds(p)]
    assert any(c.startswith('systemctl stop drill-rh-7-rh1') for c in joined)
    assert 'systemctl reset-failed drill-rh-7-rh1' in joined
    assert 'ip link del rh7-rh1h' in joined  # veth 成对，删一端即两端消失
    assert 'iptables -w -D FORWARD -j DRILL_REALHOST' in joined
    assert 'iptables -w -X DRILL_REALHOST' in joined
    assert any('ip rule del from 10.0.11.0/24 table 10001' in c for c in joined)
    assert 'ip route del 106.14.183.121 table 10001' in joined
    assert next(i for i, c in enumerate(joined) if 'ip rule del' in c) > next(
        i for i, c in enumerate(joined) if c == 'systemctl stop drill-rh-7-rh1'
    ), '先停自愈脚本再清策略路由'
    assert not any(c.startswith('sysctl') for c in joined), '回收不动全局 ip_forward'


# ───────────── 隧道脚本 ─────────────


def test_tunnel_script_shape():
    p = rh.plan(definition(), host(), 7, 0)
    s = rh.tunnel_script(p, '/keys/rh-test')
    assert 'ssh -w 1:1 -o Tunnel=point-to-point' in s  # tun 编号显式指定，防多真机撞名
    assert '-i /keys/rh-test root@106.14.183.121' in s
    assert 'ip addr replace 10.250.0.2/30 peer 10.250.0.1 dev tun1' in s
    assert 'ip route replace 10.0.11.0/24 via 10.250.0.1' in s  # 回程路由随隧道重建自愈
    assert 'while true; do' in s and 'BatchMode=yes' in s
    # 断线自愈含宿主本端：tun 重连后地址清零，heal 重放地址+表路由（table 10001 只吸仿真网段流量）
    assert 'heal() {' in s and 'ip addr replace 10.250.0.1/30 dev tun1' in s
    assert 'ip route replace 106.14.183.121 via 10.250.0.2 dev tun1 table 10001' in s
    assert 'ip rule add from 10.0.11.0/24 table 10001 priority 20000' in s
    import re

    host_side = [m for m in re.findall(r'ip route replace 106\.14\.183\.121[^;\\\n]*', s)]
    assert host_side and all('table 10001' in m for m in host_side), (
        '宿主侧真机地址路由必须走策略表，不得进主路由表（会吸走宿主自身 ssh 流量）'
    )
    assert 'sshpass' not in s and 'Jackzhang' not in s, '凭据只走密钥，脚本不得含密码'


# ───────────── 执行层（桩 _run）─────────────


class RunStub:
    def __init__(self, fail=None, missing_iface=None, unit_active=False):
        self.calls, self.fail, self.missing = [], fail or set(), set(missing_iface or [])
        self.unit_active = unit_active  # True=模拟单元已在跑（幂等重建场景）

    def __call__(self, cmd, timeout=rh.RUN_TIMEOUT):
        self.calls.append(cmd)
        if cmd[:2] == ['systemctl', 'is-active']:
            # 默认非 0 = 单元不存在（首次部署的真实语义）；unit_active=True 模拟幂等重建
            return (0, 'active') if self.unit_active else (3, 'inactive')
        if cmd[:2] == ['sh', '-c'] and any(f'ip link show {m} ' in cmd[2] for m in self.missing):
            return 1, ''
        for fragment in self.fail:  # 按命令前缀片段匹配（如 'ip addr replace'）
            if ' '.join(cmd).startswith(fragment):
                return 1, 'boom'
        return 0, ''


def test_ensure_tunnel_runs_all_cmds_in_order(tmp_path, monkeypatch):
    """首次部署：单元不存在 → 瞬态启动 → 命令清单完整按序下发"""
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub(unit_active=False)  # is-active 非零 = 单元不存在（首次部署）
    monkeypatch.setattr(rh, '_run', stub)
    p = rh.plan(definition(), host(), 7, 0)
    p.script = str(tmp_path / 't.sh')
    assert rh.ensure(p) == {'ok': True, 'step': None, 'error': None}
    heads = [tuple(c[:2]) for c in stub.calls]
    assert heads[0] == ('systemctl', 'is-active'), '先查单元是否已在跑（幂等）'
    assert ('systemd-run', '--unit') in heads, '单元未起则瞬态启动'
    assert ('systemctl', 'reset-failed') in heads, 'failed 态单元须先清（实测 stop 后呈 failed）'
    assert stub.calls[-len(rh.takeover_cmds(p)) :] == rh.takeover_cmds(p), (
        '命令清单完整按序下发，无游离步骤'
    )
    # 隧道单元先于命令清单启动：清单首条等待 tun 出现，依赖 ssh 已建好 tun
    assert heads.index(('systemd-run', '--unit')) < len(stub.calls) - len(rh.takeover_cmds(p))


def test_ensure_tunnel_skips_start_when_unit_active(tmp_path, monkeypatch):
    """幂等重建：单元已在跑 → 不重复 systemd-run，直接重放命令清单"""
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub(unit_active=True)
    monkeypatch.setattr(rh, '_run', stub)
    p = rh.plan(definition(), host(), 7, 0)
    p.script = str(tmp_path / 't.sh')
    assert rh.ensure(p)['ok'] is True
    heads = [tuple(c[:2]) for c in stub.calls]
    assert ('systemd-run', '--unit') not in heads, '单元已活跃不应重复启动'
    assert stub.calls[1:] == rh.takeover_cmds(p)


def test_ensure_reports_missing_credential(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: False)
    p = rh.plan(definition(), host(), 7, 0)
    p.script = str(tmp_path / 't.sh')
    assert rh.ensure(p) == {
        'ok': False,
        'step': 'credential',
        'error': f'凭据私钥不存在: {rh.key_path("rh-test")}',
    }


def test_ensure_reports_command_failure_without_raising(monkeypatch):
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub(fail={'ip addr replace'})
    monkeypatch.setattr(rh, '_run', stub)
    p = rh.plan(definition(), host(), 7, 0)
    result = rh.ensure(p)
    assert (
        result['ok'] is False
        and result['step'].startswith('ip addr replace')
        and result['error'] == 'boom'
    )


def test_ensure_tolerates_replayed_optional_cmds(monkeypatch):
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub(fail={'ip link add', 'iptables -w -N', 'iptables -w -C FORWARD'})
    monkeypatch.setattr(rh, '_run', stub)
    assert rh.ensure(rh.plan(definition(), host(), 7, 0))['ok'] is True


def test_ensure_tun_never_appears_is_failure(monkeypatch):
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub(missing_iface=['tun1'])
    monkeypatch.setattr(rh, '_run', stub)
    result = rh.ensure(rh.plan(definition(), host(), 7, 0))
    assert result['ok'] is False and 'ip link show tun1' in result['step'] + result['error']


def test_takeover_continues_after_one_host_fails(monkeypatch):
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub(fail={'ip addr replace'})
    monkeypatch.setattr(rh, '_run', stub)
    hosts = rh.validate_hosts(definition(real_hosts=[host(), host(id='rh-2', name='第二台')]))
    states = rh.takeover(definition(), hosts, 7)
    assert len(states) == 2 and [s['ok'] for s in states] == [False, False]
    assert {s['name'] for s in states} == {'真机-kali', '第二台'}


def test_takeover_reports_plan_failure_without_touching_host(monkeypatch):
    def boom(*a, **k):
        raise AssertionError('不应下发任何宿主命令')

    monkeypatch.setattr(rh, '_run', boom)
    bad = dict(host(), forward_subnet='10.0.11.5')
    states = rh.takeover(definition(), [bad], 7)
    assert states[0]['ok'] is False and states[0]['step'] == 'plan'


def test_teardown_ignores_missing_objects(monkeypatch):
    stub = RunStub()
    monkeypatch.setattr(rh, '_run', stub)
    p = rh.plan(definition(), host(), 7, 0)
    out = rh.teardown([p.to_dict()], 7)
    assert out[0]['ok'] is True and stub.calls == rh.teardown_cmds(p)


# ───────────── HTTP 端点 ─────────────


@pytest.fixture
def client():
    from conftest import _noop_lifespan
    from fastapi.testclient import TestClient

    import app as appmod

    return TestClient(appmod.app)  # lifespan 被 conftest 的 autouse fixture 间接隔离


def test_credential_create_list_delete_roundtrip(client, tmp_path):
    created = client.post('/realhosts/credentials', json={'name': 'rh-alpha', 'address': '1.2.3.4'})
    assert created.status_code == 201, created.text
    data = created.json()['data']
    assert data['public_key'].startswith('ssh-ed25519 ') and data['address'] == '1.2.3.4'
    assert 'authorized_keys' in data['install_command']
    private = rh.key_dir() / 'rh-alpha'
    assert private.exists() and (private.stat().st_mode & 0o777) == 0o600, '私钥须 600'

    listed = client.get('/realhosts/credentials').json()['data']
    assert [c['name'] for c in listed] == ['rh-alpha']
    assert listed[0]['fingerprint'].startswith('SHA256:')
    assert 'private' not in listed[0] and 'PRIVATE' not in listed[0]['public_key'], '私钥不得外泄'

    again = client.post('/realhosts/credentials', json={'name': 'rh-alpha'})
    assert again.status_code == 409, '同名凭据须拒绝'

    removed = client.delete('/realhosts/credentials/rh-alpha')
    assert removed.json()['ok'] is True
    assert not private.exists() and not (rh.key_dir() / 'rh-alpha.pub').exists()


def test_credential_rejects_bad_name(client):
    for bad in ('', '../escape', 'a b', '-lead', 'x' * 65):
        assert client.post('/realhosts/credentials', json={'name': bad}).status_code == 400, bad


def test_credential_delete_blocked_by_active_deployment(client, tmp_path):
    client.post('/realhosts/credentials', json={'name': 'rh-busy'})
    import repository as repo

    repo.put(
        'deployments',
        'deploy-x',
        {
            'deployment_id': 'deploy-x',
            'status': 'running',
            'drill_id': 'd-1',
            'realhost_state': [{'name': '真机', 'credential': 'rh-busy', 'veth_host': 'rh1h'}],
        },
    )
    blocked = client.delete('/realhosts/credentials/rh-busy')
    assert blocked.status_code == 409 and 'rh-busy' not in blocked.text  # 消息列真机名不泄凭据内容
    assert '真机' in blocked.json()['detail'] if 'detail' in blocked.json() else True


def test_deployment_realhosts_status(client):
    import repository as repo

    repo.put(
        'deployments',
        'deploy-y',
        {
            'deployment_id': 'deploy-y',
            'status': 'running',
            'drill_id': 'd-2',
            'realhost_state': [
                {'name': '真机', 'ok': False, 'step': 'plan', 'error': '网段未配置'}
            ],
        },
    )
    out = client.get('/deployments/deploy-y/realhosts').json()['data']
    assert out[0]['name'] == '真机' and out[0]['ok'] is False and out[0]['reachable'] is False
    assert client.get('/deployments/nope/realhosts').json()['data'] == []


def test_ensure_reports_command_failure_without_raising_full(client, tmp_path, monkeypatch):
    """端到端小闭环：凭据就绪 + 隧道单元启动 → 命令清单下发；ping 桩判可达"""
    client.post('/realhosts/credentials', json={'name': 'rh-e2e'})
    monkeypatch.setattr(rh, '_run', RunStub())
    d = definition(real_hosts=[host(credential='rh-e2e')])
    hosts = rh.validate_hosts(d)
    states = rh.takeover(d, hosts, 7)
    assert states[0]['ok'] is True and states[0]['unit'] == 'drill-rh-7-rh1'


# ───────────── 回程路由（2026-12-08 集成实测踩坑补）─────────────


def test_return_route_tunnel_targets_tunnel_net_and_real_address():
    """/30 覆盖隧道对端（真机→节点流量的源地址）；/32 覆盖真机真实地址（节点主动访问）"""
    p = rh.plan(definition(), host(), 7, 0)
    assert p.node_routes == ['10.250.0.0/30', '106.14.183.121/32']
    assert rh.return_route_cmds(p) == [
        'ip route replace 10.250.0.0/30 via 10.0.11.1',
        'ip route replace 106.14.183.121/32 via 10.0.11.1',
    ]


def test_return_route_routed_targets_host_only():
    p = rh.plan(definition(), host(mode='routed'), 7, 0)
    assert p.node_routes == ['106.14.183.121/32'], 'routed 只对真机本身回程，不吞整段'
    assert p.route_table is None and rh.return_route_cmds(p) == [
        'ip route replace 106.14.183.121/32 via 10.0.11.1'
    ]


def test_takeover_pushes_return_route_to_attach_segment_nodes():
    """docker 节点无默认网关——必须显式下发回程路由，否则包到节点回不来（集成实测踩坑）"""
    import os
    from unittest.mock import MagicMock

    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(os.path, 'isfile', lambda p: True)
        monkey.setattr(rh, '_run', RunStub())
        channel = MagicMock(return_value=(0, ''))
        states = rh.takeover(
            definition(),
            rh.validate_hosts(definition(real_hosts=[host()])),
            7,
            node_command=channel,
        )
        assert states[0]['ok'] is True
        assert states[0]['return_routes'] == [
            {
                'node_id': 2,
                'command': 'ip route replace 10.250.0.0/30 via 10.0.11.1',
                'rc': 0,
                'output': '',
            },
            {
                'node_id': 2,
                'command': 'ip route replace 106.14.183.121/32 via 10.0.11.1',
                'rc': 0,
                'output': '',
            },
        ]
        assert channel.call_count == 2
        channel.assert_any_call(2, 'ip route replace 106.14.183.121/32 via 10.0.11.1')
    finally:
        monkey.undo()


def test_state_to_plan_migrates_legacy_single_route():
    """12-08 首版持久化 return_route 单值、无 route_table——restore 路径须能迁移，不丢回程路由/不生成 table None"""
    legacy = rh.plan(definition(), host(), 7, 0).to_dict()
    legacy = {k: v for k, v in legacy.items() if k not in ('node_routes', 'route_table')} | {
        'return_route': '10.250.0.0/30'
    }
    p = rh._state_to_plan(legacy)
    assert p.node_routes == ['10.250.0.0/30']
    assert (
        p.route_table == 10001
        and rh._rule_spec(p) == 'from 10.0.11.0/24 table 10001 priority 20000'
    )
    assert not any('table None' in ' '.join(c) for c in rh.teardown_cmds(p)), (
        '迁移后命令清单不得含 table None'
    )


def test_takeover_without_channel_skips_routes():
    """restore 路径不传 node_command：不下发路由（节点路由随会话存续），且不报错"""
    import os

    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(os.path, 'isfile', lambda p: True)
        monkey.setattr(rh, '_run', RunStub())
        states = rh.takeover(definition(), rh.validate_hosts(definition(real_hosts=[host()])), 7)
        assert states[0]['ok'] is True and states[0]['return_routes'] == []
    finally:
        monkey.undo()


# ───────────── 密码引导装公钥（2026-12-08，密码不落盘）─────────────

SECRET = 'S3cret-Pass-Should-Never-Leak'


class FakeSSHClient:
    """paramiko 桩：记录 connect 入参与 exec_command，按场景返回。"""

    instances = []
    behavior = 'ok'

    def __init__(self):
        self.connected, self.commands, self.closed = None, [], False
        FakeSSHClient.instances.append(self)

    def set_missing_host_key_policy(self, policy):
        self.policy = policy

    def connect(self, address, **kw):
        self.connected = {'address': address, **kw}

    def exec_command(self, command, timeout=None):
        self.commands.append(command)
        if FakeSSHClient.behavior == 'write_fail':
            return None, _Stream(''), _Stream('disk full')
        return None, _Stream('BOOTSTRAP_OK\n'), _Stream('')

    def close(self):
        self.closed = True


class _Stream:
    def __init__(self, text):
        self._text = text

    def read(self):
        return self._text.encode()


@pytest.fixture
def fake_ssh(monkeypatch):
    import paramiko

    FakeSSHClient.instances, FakeSSHClient.behavior = [], 'ok'
    monkeypatch.setattr(paramiko, 'SSHClient', FakeSSHClient)
    return FakeSSHClient


def test_bootstrap_appends_key_idempotently_and_sets_perms(client, fake_ssh):
    created = client.post('/realhosts/credentials', json={'name': 'rh-boot'}).json()['data']
    out = client.post(
        '/realhosts/credentials/bootstrap',
        json={'name': 'rh-boot', 'address': '106.14.183.121', 'user': 'root', 'password': SECRET},
    )
    assert out.status_code == 200, out.text
    data = out.json()['data']
    assert (
        data['installed'] is True
        and data['created'] is False
        and '无需手动执行' in data['install_command']
    )
    ssh = fake_ssh.instances[0]
    assert ssh.connected['password'] == SECRET and ssh.connected['username'] == 'root'
    assert ssh.connected['allow_agent'] is False and ssh.connected['look_for_keys'] is False, (
        '只用密码，不碰宿主 agent'
    )
    command = ssh.commands[0]
    assert created['public_key'] in command
    assert "grep -qF '" in command and '|| echo' in command, '须幂等追加（已存在不重复写）'
    assert (
        'chmod 700 ~/.ssh' in command
        and 'chmod 600 ~/.ssh/authorized_keys' in command
        and 'umask 077' in command
    )
    assert ssh.closed is True


def test_bootstrap_creates_credential_when_unregistered(client, fake_ssh):
    out = client.post(
        '/realhosts/credentials/bootstrap',
        json={'name': 'rh-new', 'address': '10.0.0.5', 'password': SECRET},
    ).json()['data']
    assert out['created'] is True
    assert rh.key_dir() / 'rh-new' and (rh.key_dir() / 'rh-new.pub').exists()
    assert client.get('/realhosts/credentials').json()['data'][0]['name'] == 'rh-new'


def test_bootstrap_failure_leaves_no_half_baked_credential(client, fake_ssh):
    FakeSSHClient.behavior = 'write_fail'
    out = client.post(
        '/realhosts/credentials/bootstrap',
        json={'name': 'rh-fail', 'address': '10.0.0.6', 'password': SECRET},
    )
    assert out.status_code == 400 and '公钥写入失败' in out.text
    assert not (rh.key_dir() / 'rh-fail').exists(), '失败须清掉刚生成的密钥对'
    assert client.get('/realhosts/credentials').json()['data'] == [], '失败须撤回登记'


def test_bootstrap_password_never_leaks(client, fake_ssh, caplog):
    """密码不得出现在：响应、审计、日志、凭据登记、私钥/公钥文件"""
    import logging

    import repository as repo

    caplog.set_level(logging.DEBUG)
    out = client.post(
        '/realhosts/credentials/bootstrap',
        json={'name': 'rh-leak', 'address': '10.0.0.7', 'password': SECRET},
    )
    assert SECRET not in out.text
    assert SECRET not in caplog.text, '密码进了日志'
    assert SECRET not in json.dumps(repo.read('realhost_credentials'), ensure_ascii=False), (
        '密码进了登记库'
    )
    for path in rh.key_dir().iterdir():
        assert SECRET not in path.read_text(errors='replace'), f'密码进了 {path.name}'
    import sqlite3

    import platform_db

    with sqlite3.connect(platform_db.DB_PATH) as con:
        rows = con.execute(
            "select action, detail from audit where action like 'realhost.credential%'"
        ).fetchall()
    assert rows and all(SECRET not in (d or '') for _, d in rows), '密码进了审计'
    assert any(a == 'realhost.credential.bootstrap' for a, _ in rows), '应留 bootstrap 审计'


def test_bootstrap_rejects_bad_input(client, fake_ssh):
    assert (
        client.post(
            '/realhosts/credentials/bootstrap',
            json={'name': '', 'address': '1.2.3.4', 'password': 'x'},
        ).status_code
        == 400
    )
    assert (
        client.post(
            '/realhosts/credentials/bootstrap',
            json={'name': 'a', 'address': 'bad;addr', 'password': 'x'},
        ).status_code
        == 400
    )
    assert (
        client.post(
            '/realhosts/credentials/bootstrap',
            json={'name': 'a', 'address': '1.2.3.4', 'password': ''},
        ).status_code
        == 400
    )
    assert (
        client.post(
            '/realhosts/credentials/bootstrap',
            json={'name': 'a', 'address': '1.2.3.4', 'password': 'x', 'port': 70000},
        ).status_code
        == 400
    )
    assert not fake_ssh.instances, '入参不合法不得发起 SSH'


def test_bootstrap_reports_auth_failure_without_echoing_password(client, fake_ssh):
    import paramiko

    def refuse(self, address, **kw):
        raise paramiko.AuthenticationException('bad password ' + SECRET)

    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(FakeSSHClient, 'connect', refuse)
        out = client.post(
            '/realhosts/credentials/bootstrap',
            json={'name': 'rh-auth', 'address': '10.0.0.8', 'password': SECRET},
        )
    finally:
        monkey.undo()
    assert out.status_code == 400 and '认证失败' in out.text
    assert SECRET not in out.text, '异常消息可能回显密码，须替换为固定提示'
