"""realhost 接管引擎单测（docs/真机接入拓扑-开发方案.md §6）

纯函数层全量覆盖 + 执行层以 monkeypatch 桩住 _run（不落真实宿主命令）。
隧道编号/tun 配置/systemd 单元语义来自 2026-12-08 宿主实测（见 realhost.py 头注）。
"""

import sys

sys.path.insert(0, '/opt/core-http-bridge')
import ipaddress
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
    # 策略路由：真机地址路由带 table 10001（进主路由表会吸走宿主自身 ssh 流量）；rule del;add 幂等。
    # 规则钉在本部署的网关 veth 上（iif）；加 iif 之前的旧形态先删，升级不留残留
    assert any(
        c == 'ip route replace 106.14.183.121 via 10.250.0.2 dev tun1 table 10001' for c in joined
    )
    rule = next(c for c in joined if 'ip rule add' in c)
    assert rule.endswith('ip rule add from 10.0.11.0/24 iif rh7-rh1h table 10001 priority 20000')
    assert (
        rule.index('ip rule del from 10.0.11.0/24 table 10001')
        < rule.index('ip rule del from 10.0.11.0/24 iif rh7-rh1h')
        < rule.index('ip rule add')
    )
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
    release = joined[-1]  # 收尾：链空才摘入口并删链（判空分支见 test_release_chain_*）
    assert release.endswith(
        '|| { iptables -w -D FORWARD -j DRILL_REALHOST; iptables -w -X DRILL_REALHOST; }; true'
    )
    assert (
        'iptables -w -S DRILL_REALHOST 2>/dev/null | grep -qv "^-N DRILL_REALHOST" ' in release
    ), '不再无条件摘共用入口'
    rule = next(c for c in joined if 'ip rule del' in c)
    assert 'ip rule del from 10.0.11.0/24 table 10001' in rule, '旧形态规则（无 iif）一并清'
    assert 'ip rule del from 10.0.11.0/24 iif rh7-rh1h table 10001' in rule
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
    assert (
        'ip rule add from 10.0.11.0/24 iif rh7-rh1h table 10001 priority 20000' in s
        and 'ip rule del from 10.0.11.0/24 table 10001 priority 20000 2>/dev/null' in s
    ), '规则钉在网关 veth 上，加 iif 之前的旧形态先删'
    # 共用入口被摘时 heal 补回（升级前版本的回收会无条件摘），位置仍在 Docker 规则之前
    assert (
        'iptables -w -C FORWARD -j DRILL_REALHOST 2>/dev/null '
        '|| iptables -w -I FORWARD 1 -j DRILL_REALHOST' in s
    )
    import re

    host_side = [m for m in re.findall(r'ip route replace 106\.14\.183\.121[^;\\\n]*', s)]
    assert host_side and all('table 10001' in m for m in host_side), (
        '宿主侧真机地址路由必须走策略表，不得进主路由表（会吸走宿主自身 ssh 流量）'
    )
    assert 'sshpass' not in s and 'Jackzhang' not in s, '凭据只走密钥，脚本不得含密码'


# ───────────── 执行层（桩 _run）─────────────


class RunStub:
    def __init__(
        self,
        fail=None,
        missing_iface=None,
        unit_active=False,
        macs=None,
        links='',
        addr4='',
        route_get=None,
        remote=None,
    ):
        self.calls, self.fail, self.missing = [], fail or set(), set(missing_iface or [])
        self.unit_active = unit_active  # True=模拟单元已在跑（幂等重建场景）
        self.macs = dict(
            macs or {}
        )  # 设备名→MAC：命中 `ip -o link show dev <设备>` 时回一行真实形态的输出
        self.links = links  # `ip -o link show` 的输出：宿主上已有的 tunN 设备
        self.addr4 = addr4  # `ip -o -4 addr show` 的输出：宿主自身的地址
        self.route_get = dict(route_get or {})  # 目标地址 → `ip route get` 首行；没给的按"不可达"回
        self.remote = remote  # 真机侧探测（ssh）的输出；None 模拟探测失败

    def __call__(self, cmd, timeout=rh.RUN_TIMEOUT):
        self.calls.append(cmd)
        if cmd[:2] == ['systemctl', 'is-active']:
            # 默认非 0 = 单元不存在（首次部署的真实语义）；unit_active=True 模拟幂等重建
            return (0, 'active') if self.unit_active else (3, 'inactive')
        if cmd == ['ip', '-o', 'link', 'show']:
            return 0, self.links
        if cmd == ['ip', '-o', '-4', 'addr', 'show']:
            return 0, self.addr4
        if cmd[:3] == ['ip', 'route', 'get']:
            line = self.route_get.get(cmd[3], '')
            return (0, line) if line else (2, 'RTNETLINK answers: Network is unreachable')
        if cmd[0] == 'ssh':
            return (0, self.remote) if self.remote is not None else (255, 'ssh: connect timed out')
        if cmd[:4] == ['ip', '-o', 'link', 'show'] and cmd[5] in self.macs:
            return (
                0,
                f'1717: {cmd[5]}@peer: <UP,LOWER_UP> mtu 1500 \\    link/ether {self.macs[cmd[5]]} brd ff:ff:ff:ff:ff:ff',
            )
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
    # 面板原样显示这段：要给得出结论的原因与排查命令，不是裸 `exit 1`
    assert result['ok'] is False and result['step'] == 'tunnel'
    assert '隧道未建立' in result['error'] and 'journalctl -u drill-rh-7-rh1' in result['error']


def test_takeover_continues_after_one_host_fails(monkeypatch):
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub(fail={'ip addr replace'})
    monkeypatch.setattr(rh, '_run', stub)
    hosts = rh.validate_hosts(
        definition(real_hosts=[host(), host(id='rh-2', name='第二台', address='106.14.183.122')])
    )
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


@pytest.fixture(autouse=True)
def tunnel_scripts_in_tmp(tmp_path, monkeypatch):
    """隧道脚本重定向到用例临时目录——takeover/restore 用例不再往宿主 /tmp 落 drill-rh-*.sh。

    生产路径的脚本路径由 plan() 定在 /tmp（systemd 单元入口）；单测没有 teardown 兜底，
    不重定向就会在 /tmp 留下残留文件（2026-12-11 实测发现）。
    """
    real_plan = rh.plan

    def plan(*args, **kwargs):
        p = real_plan(*args, **kwargs)
        if p.script:
            p.script = str(tmp_path / p.script.rsplit('/', 1)[-1])
        return p

    monkeypatch.setattr(rh, 'plan', plan)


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


def test_credential_delete_allowed_after_stop_released_and_blocked_while_taking_over(client):
    """停止并回收（released）后凭据可删；接管占位期（taking_over）凭据仍被锁住。"""
    import repository as repo

    client.post('/realhosts/credentials', json={'name': 'rh-stopped'})
    repo.put(
        'deployments',
        'deploy-stopped',
        {
            'deployment_id': 'deploy-stopped',
            'status': 'stopped',
            'drill_id': 'd-2',
            'realhost_state': [
                {
                    'name': '真机A',
                    'credential': 'rh-stopped',
                    'veth_host': 'rh1h',
                    'ok': False,
                    'released': True,
                }
            ],
        },
    )
    assert client.delete('/realhosts/credentials/rh-stopped').status_code == 200

    client.post('/realhosts/credentials', json={'name': 'rh-taking'})
    placeholder = rh.takeover_placeholders(
        {'nodes': [{'id': 1, 'type': 'switch'}], 'links': []},
        [
            {
                'id': 'rh-1',
                'name': '真机B',
                'mode': 'tunnel',
                'address': '106.14.183.121',
                'attach_node': 1,
                'credential': 'rh-taking',
            }
        ],
    )[0]
    assert placeholder['credential'] == 'rh-taking', '占位须带凭据名，接管期间才能锁住凭据'
    repo.put(
        'deployments',
        'deploy-taking',
        {
            'deployment_id': 'deploy-taking',
            'status': 'running',
            'drill_id': 'd-3',
            'realhost_state': [placeholder],
        },
    )
    blocked = client.delete('/realhosts/credentials/rh-taking')
    assert blocked.status_code == 409 and '真机B' in blocked.json()['detail']


def test_forward_subnet_normalized_and_rejected_inside_tunnel_pool():
    """forward_subnet 前后空格规范化写回（不再 500）；手填网段落在隧道地址池内被 R2 拒绝。"""
    padded = definition(
        real_hosts=[host(mode='routed', forward_subnet=' 10.0.11.0/24 ')],
    )
    out = rh.validate_hosts(padded)
    assert out[0]['forward_subnet'] == '10.0.11.0/24'
    rh.plan(padded, out[0], 7, 0)  # 规范化后可正常生成计划

    blank = definition(real_hosts=[host(mode='routed', forward_subnet='   ')])
    assert 'forward_subnet' not in rh.validate_hosts(blank)[0], '空白 forward_subnet 应视同留空'

    pool_hit = definition(
        links=[],
        real_hosts=[
            host(
                mode='tunnel',
                forward_subnet='10.250.0.0/24',  # 隧道池 10.250.0.0/16 内，链路又没配 IP
            )
        ],
    )
    with pytest.raises(rh.RealhostError, match='与隧道地址池'):
        rh.validate_hosts(pool_hit)


def test_snapshot_session_passes_taking_over_and_teardown_error(monkeypatch):
    """RUNTIME 回读把占位标记 taking_over 与回收失败原因 teardown_error 一并带给前端。"""
    import types

    from core.api.grpc import wrappers

    import app
    import core_adapter
    import platform_db
    import repository as repo
    import topologies

    platform_db.init()
    monkeypatch.setattr(core_adapter, 'identities', lambda b: {'21': 'id-snap-21'})
    session = types.SimpleNamespace(
        id=21,
        nodes={
            1: wrappers.Node(
                id=1, name='s1', type=wrappers.NodeType.SWITCH, position=wrappers.Position(x=1, y=1)
            )
        },
        links=[],
        options={},
    )
    monkeypatch.setattr(app, 'bridge', types.SimpleNamespace(get_session=lambda sid: session))
    drill = platform_db.issue_drill(21, identity='id-snap-21')
    repo.put(
        'deployments',
        'deploy-snap',
        {
            'deployment_id': 'deploy-snap',
            'core_sid': 21,
            'drill_id': drill,
            'status': 'running',
            'realhost_state': [
                {
                    'name': '真机-kali',
                    'taking_over': True,
                    'ok': False,
                    'released': False,
                    'teardown_error': 'systemctl stop timeout',
                }
            ],
            'source': {
                'schema_version': 2,
                'name': 'snap',
                'nodes': [],
                'links': [],
                'options': {},
                'real_hosts': [host(mode='routed')],
            },
        },
    )
    snapshot = topologies.snapshot_session(21)
    takeover = snapshot['real_hosts'][0]['takeover']
    assert takeover['taking_over'] is True
    assert takeover['teardown_error'] == 'systemctl stop timeout'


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
        and rh._rule_spec(p) == 'from 10.0.11.0/24 iif rh7-rh1h table 10001 priority 20000'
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


# ───────────── 网关邻居项（2026-12-11 ARP 多应答实测踩坑补）─────────────

GW_MAC = 'ea:aa:6c:84:fe:cc'
NEIGHBOR = f'ip neigh replace 10.0.11.1 lladdr {GW_MAC} dev eth0 nud permanent'
LINK_SHOW = (  # `ip -o link show dev <veth>` 的真实输出形态（截关键字段）
    '1717: rh7-rh1h@rh7-rh1b: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP '
    'group default qlen 1000\\    link/ether ea:aa:6c:84:fe:cc brd ff:ff:ff:ff:ff:ff promiscuity 0'
)


def test_node_iface_name_follows_core_rule():
    """节点内接口名与 CORE adopt_iface 一致：显式起名用其名，否则 eth<接口id>（缺省 0）"""
    assert rh.node_iface_name({'name': 'eth0'}) == 'eth0'
    assert rh.node_iface_name({'id': 1}) == 'eth1'
    assert rh.node_iface_name({}) == 'eth0'


def test_node_iface_name_treats_core_temp_name_as_unnamed():
    """启动前快照里的接口名是 CORE 自动起的临时名（veth<节点>.<接口>.<会话短号>）——按"没起名"处理。

    2026-12-11 集成实测踩坑：首版直接用了快照里的名字，下发成 `dev veth2.0.1`，而节点里
    根本没有这个设备（启动时已改名 eth0）——邻居项全部 rc=1，单测夹具的接口没名字所以没拦住。
    """
    assert rh.node_iface_name({'id': 0, 'name': 'veth2.0.1'}) == 'eth0'
    assert rh.node_iface_name({'id': 3, 'name': 'veth12.3.88'}) == 'eth3'
    assert rh.node_iface_name({'id': 0, 'name': 'lan0'}) == 'lan0', '用户显式起名不误伤'


def test_live_links_reads_names_after_session_start(monkeypatch):
    """live_links 回读启动后的链路（字典形态同想定 links）；回读失败返回 None，退回定义里的名字"""
    from types import SimpleNamespace

    import app

    class FakeBridge:
        def __init__(self, error=None):
            self.error = error

        def get_session(self, sid):
            if self.error:
                raise self.error
            return SimpleNamespace(links=[SimpleNamespace(marker=sid)])

    monkeypatch.setattr(app, 'bridge', FakeBridge())
    monkeypatch.setattr(
        app, '_link_to_dict', lambda link: {'node1_id': 1, 'node2_id': 2, 'marker': link.marker}
    )
    assert rh.live_links(7) == [{'node1_id': 1, 'node2_id': 2, 'marker': 7}]
    monkeypatch.setattr(app, 'bridge', FakeBridge(error=RuntimeError('session not found')))
    assert rh.live_links(7) is None, '回读失败不得向上抛（否则中断启动）'


def test_takeover_locates_iface_by_live_links(monkeypatch):
    """下发对象以启动后的实时链路为准：定义里只有临时名，实时链路里才是节点内的最终名"""
    import os
    from unittest.mock import MagicMock

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(macs={'rh7-rh1h': GW_MAC}))
    temp = definition(
        links=[
            {
                'node1_id': 1,
                'node2_id': 2,
                'iface1': {'name': 'veth1.0.7'},
                'iface2': {'id': 0, 'name': 'veth2.0.7', 'ip4': '10.0.11.20', 'ip4_mask': 24},
            }
        ]
    )
    hosts = rh.validate_hosts(temp | {'real_hosts': [host()]})
    channel = MagicMock(return_value=(0, ''))
    rh.takeover(temp, hosts, 7, node_command=channel)
    assert channel.call_args_list[0].args[1] == NEIGHBOR, (
        '回读不到时按 eth<接口id> 兜底，不得用临时名'
    )

    live = [
        {
            'node1_id': 1,
            'node2_id': 2,
            'iface1': {'id': 0, 'name': ''},
            'iface2': {'id': 0, 'name': 'lan0', 'ip4': '10.0.11.20', 'ip4_mask': 24},
        }
    ]
    channel.reset_mock()
    rh.takeover(temp, hosts, 7, node_command=channel, live=live)
    assert channel.call_args_list[0].args[1] == NEIGHBOR.replace('dev eth0', 'dev lan0'), (
        '实时链路里的最终名优先'
    )


def test_attach_peers_picks_far_end_iface():
    """接入交换机各链路取"对端节点 + 对端接口"；链路的两个方向都要认，不接在该交换机的不取"""
    assert rh._attach_peers(definition(), 1) == [(2, LINK['iface2'])]
    reversed_link = definition(
        links=[{'node1_id': 2, 'node2_id': 1, 'iface1': {'id': 3}, 'iface2': {}}]
    )
    assert rh._attach_peers(reversed_link, 1) == [(2, {'id': 3})]


def test_gateway_neighbor_cmd_text():
    """永久邻居项命令：网关地址去掩码、绑节点侧接口、nud permanent；MAC 未知不下发"""
    p = rh.plan(definition(), host(), 7, 0)
    p.forward_mac = GW_MAC
    assert rh.gateway_neighbor_cmds(p, {'id': 0}) == [NEIGHBOR]
    assert rh.gateway_neighbor_cmds(p, {'name': 'lan0'}) == [
        f'ip neigh replace 10.0.11.1 lladdr {GW_MAC} dev lan0 nud permanent'
    ]
    p.forward_mac = None
    assert rh.gateway_neighbor_cmds(p, {'id': 0}) == [], (
        'MAC 未知不下发，不得生成缺 lladdr 的坏命令'
    )
    routed = rh.plan(definition(), host(mode='routed'), 7, 0)
    routed.forward_mac = GW_MAC
    assert rh.gateway_neighbor_cmds(routed, {'id': 0}) == [NEIGHBOR], (
        'routed 模式的网关同样会被多应答'
    )


def test_iface_mac_parses_link_show(monkeypatch):
    """MAC 读自 `ip -o link show dev <veth>`；设备不在/命令失败/命令异常一律返回 None，不向上抛"""
    import re

    assert (
        re.search(r'link/ether\s+([0-9a-f]{2}(?::[0-9a-f]{2}){5})', LINK_SHOW).group(1) == GW_MAC
    ), '桩输出形态须与真实命令一致'
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=rh.RUN_TIMEOUT: (0, LINK_SHOW))
    assert rh._iface_mac('rh7-rh1h') == GW_MAC
    monkeypatch.setattr(
        rh, '_run', lambda cmd, timeout=rh.RUN_TIMEOUT: (0, 'Device "x" does not exist')
    )
    assert rh._iface_mac('x') is None
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=rh.RUN_TIMEOUT: (1, 'boom'))
    assert rh._iface_mac('x') is None

    def boom(cmd, timeout=rh.RUN_TIMEOUT):
        raise rh.subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(rh, '_run', boom)
    assert rh._iface_mac('x') is None, '宿主命令异常不得冲掉整批接管状态'


def test_takeover_pushes_gateway_neighbor_before_routes(monkeypatch):
    """接管：读网关 veth 的 MAC → 先下永久邻居项、再下回程路由（2026-12-11 ARP 多应答踩坑补）"""
    import os
    from unittest.mock import MagicMock

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(macs={'rh7-rh1h': GW_MAC}))
    channel = MagicMock(return_value=(0, ''))
    states = rh.takeover(
        definition(),
        rh.validate_hosts(definition(real_hosts=[host()])),
        7,
        node_command=channel,
    )
    assert states[0]['ok'] is True and states[0]['forward_mac'] == GW_MAC
    assert [(c.args[0], c.args[1]) for c in channel.call_args_list] == [
        (2, NEIGHBOR),
        (2, 'ip route replace 10.250.0.0/30 via 10.0.11.1'),
        (2, 'ip route replace 106.14.183.121/32 via 10.0.11.1'),
    ], '先邻居项后路由，全部发给接入网段的对端节点'
    assert states[0]['node_neighbors'] == [
        {'node_id': 2, 'command': NEIGHBOR, 'rc': 0, 'output': ''}
    ]


def test_takeover_without_mac_skips_neighbor(monkeypatch):
    """读不到网关 MAC：不下发邻居项、不判接管失败，回程路由照下"""
    import os
    from unittest.mock import MagicMock

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub())
    channel = MagicMock(return_value=(0, ''))
    states = rh.takeover(
        definition(),
        rh.validate_hosts(definition(real_hosts=[host()])),
        7,
        node_command=channel,
    )
    assert states[0]['ok'] is True and states[0]['forward_mac'] is None
    assert states[0]['node_neighbors'] == [] and len(states[0]['return_routes']) == 2
    assert channel.call_count == 2


def test_takeover_records_node_push_failures_without_raising(monkeypatch):
    """节点侧下发失败只记录、不判接管失败、不向上抛——一条异常不得把整批接管状态冲成单条 exception"""
    import os
    from unittest.mock import MagicMock

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(macs={'rh7-rh1h': GW_MAC}))
    channel = MagicMock(side_effect=[RuntimeError('session not found'), (127, ''), (0, '')])
    states = rh.takeover(
        definition(),
        rh.validate_hosts(definition(real_hosts=[host()])),
        7,
        node_command=channel,
    )
    assert states[0]['ok'] is True, '节点侧失败不是接管失败'
    assert 'veth_host' in states[0], '宿主侧状态不得因节点侧异常丢失'
    neighbors, routes = states[0]['node_neighbors'], states[0]['return_routes']
    assert neighbors[0]['rc'] == -1 and 'session not found' in neighbors[0]['output']
    assert [r['rc'] for r in routes] == [127, 0], '一条失败不影响后续命令继续下发'


def test_takeover_neighbor_per_iface_on_multilink(monkeypatch):
    """同一节点对交换机两条链路：每个节点侧接口各下一条邻居项（dev 不同）"""
    import os
    from unittest.mock import MagicMock

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(macs={'rh7-rh1h': GW_MAC}))
    two = definition(
        links=[
            {
                'node1_id': 1,
                'node2_id': 2,
                'iface1': {},
                'iface2': {'id': 0, 'ip4': '10.0.11.20', 'ip4_mask': 24},
            },
            {
                'node1_id': 2,
                'node2_id': 1,
                'iface1': {'id': 1, 'ip4': '10.0.11.21', 'ip4_mask': 24},
                'iface2': {},
            },
        ]
    )
    channel = MagicMock(return_value=(0, ''))
    states = rh.takeover(
        two, rh.validate_hosts(two | {'real_hosts': [host()]}), 7, node_command=channel
    )
    assert [c.args[1] for c in channel.call_args_list if 'neigh' in c.args[1]] == [
        NEIGHBOR,
        f'ip neigh replace 10.0.11.1 lladdr {GW_MAC} dev eth1 nud permanent',
    ]
    assert len(states[0]['return_routes']) == 4, '回程路由同样逐链路下发'


def _legacy_state():
    """早于本修复的持久化状态：有计划与回程路由结果，没有 forward_mac / node_neighbors"""
    state = rh.plan(definition(), host(), 7, 0).to_dict()
    state.pop('forward_mac')
    return state | {'ok': True, 'step': None, 'error': None, 'return_routes': []}


def _deployment_record(deployment_id, status, state):
    import repository as repo

    record = {
        'deployment_id': deployment_id,
        'drill_id': 'd-' + deployment_id,
        'core_sid': 7,
        'status': status,
        'realhost_state': [state],
        'source': definition(real_hosts=[host()]),
        'execution_definition': definition(real_hosts=[host()]),
    }
    repo.put('deployments', deployment_id, record)
    return record


def test_state_without_forward_mac_still_builds_plan():
    """旧状态没有 forward_mac 键：重建计划取缺省 None，不生成坏命令"""
    p = rh._state_to_plan(_legacy_state())
    assert p.forward_mac is None and rh.gateway_neighbor_cmds(p, {'id': 0}) == []


def test_restore_pushes_node_config_for_running_deployments(monkeypatch):
    """bridge 重启补推：running 部署重放网关邻居项 + 回程路由并写回记录（旧部署重启即修复）；
    stopped 的会话节点已销毁，只重建宿主侧"""
    import os
    from unittest.mock import MagicMock

    import platform_db
    import repository as repo

    platform_db.init()
    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(macs={'rh7-rh1h': GW_MAC}, unit_active=True))
    _deployment_record('deploy-run', 'running', _legacy_state())
    _deployment_record('deploy-stop', 'stopped', _legacy_state())
    channel = MagicMock(return_value=(0, ''))
    restored = rh.restore(channel_for=lambda sid: channel)

    assert sorted((r['deployment_id'], r['ok']) for r in restored) == [
        ('deploy-run', True),
        ('deploy-stop', True),
    ]
    assert [c.args[0] for c in channel.call_args_list] == [2, 2, 2], (
        '只有 running 的部署下发（节点 2 共 3 条）'
    )
    saved = repo.read('deployments', 'deploy-run')['realhost_state'][0]
    assert saved['forward_mac'] == GW_MAC
    assert [r['rc'] for r in saved['node_neighbors']] == [0] and len(saved['return_routes']) == 2
    stopped = repo.read('deployments', 'deploy-stop')['realhost_state'][0]
    assert 'forward_mac' not in stopped and 'node_neighbors' not in stopped


def test_restore_without_channel_keeps_legacy_behavior(monkeypatch):
    """不传通道：只重建宿主侧，不下发、不写回（与补推之前的行为一致）"""
    import os

    import platform_db
    import repository as repo

    platform_db.init()
    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(unit_active=True))
    _deployment_record('deploy-x', 'running', _legacy_state())
    before = repo.read('deployments', 'deploy-x')
    assert [r['ok'] for r in rh.restore()] == [True]
    assert repo.read('deployments', 'deploy-x') == before, '未下发则部署记录逐字节不变'


def test_restore_tolerates_missing_session(monkeypatch):
    """记录是 running 但会话其实没了（daemon 也重启过）：通道抛异常不中断启动，如实记 rc=-1"""
    import os
    from unittest.mock import MagicMock

    import platform_db
    import repository as repo

    platform_db.init()
    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(macs={'rh7-rh1h': GW_MAC}, unit_active=True))
    _deployment_record('deploy-x', 'running', _legacy_state())
    channel = MagicMock(side_effect=RuntimeError('session not found'))
    restored = rh.restore(channel_for=lambda sid: channel)
    assert restored[0]['ok'] is True and restored[0]['node_config'] == {'total': 3, 'failed': 3}
    saved = repo.read('deployments', 'deploy-x')['realhost_state'][0]
    assert saved['forward_mac'] == GW_MAC
    assert [r['rc'] for r in saved['node_neighbors']] == [-1]


def test_restore_locates_iface_by_live_links(monkeypatch):
    """重启补推同样以实时链路定位接口——部署记录的定义里留着临时名也不会下发错设备"""
    import os
    from unittest.mock import MagicMock

    import platform_db
    import repository as repo

    platform_db.init()
    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    monkeypatch.setattr(rh, '_run', RunStub(macs={'rh7-rh1h': GW_MAC}, unit_active=True))
    record = _deployment_record('deploy-x', 'running', _legacy_state())
    record['execution_definition']['links'][0]['iface2']['name'] = 'veth2.0.7'
    repo.put('deployments', 'deploy-x', record)
    live = [{'node1_id': 1, 'node2_id': 2, 'iface1': {}, 'iface2': {'id': 0, 'name': 'lan0'}}]
    monkeypatch.setattr(rh, 'live_links', lambda sid: live)
    channel = MagicMock(return_value=(0, ''))
    rh.restore(channel_for=lambda sid: channel)
    assert channel.call_args_list[0].args[1] == NEIGHBOR.replace('dev eth0', 'dev lan0')


# ───────────── 地址池设置与重叠检查（2026-12-11 第四轮）─────────────

OTHER_DEF = definition(
    links=[
        {
            'node1_id': 1,
            'node2_id': 2,
            'iface1': {},
            'iface2': {'ip4': '10.0.12.20', 'ip4_mask': 24},
        }
    ]
)
TWO_HOSTS = [
    host(),
    host(id='rh-2', name='第二台', address='106.14.183.122'),
]  # 同一交换机的两台真机
OTHER_MACHINE = '106.14.183.99'  # 别的会话里接入的那台真机（与本用例的真机不是同一台）


def _active(deployment_id, core_sid, state, status='running'):
    """一条活跃的真机部署记录：占着接入网段，隧道模式还占着隧道序号"""
    import repository as repo

    record = {
        'deployment_id': deployment_id,
        'drill_id': 'd-' + deployment_id,
        'core_sid': core_sid,
        'status': status,
        'realhost_state': [state],
    }
    repo.put('deployments', deployment_id, record)
    return record


def _ready(monkeypatch):
    """让 takeover 在桩环境里走通：私钥"存在"、单元不在跑、宿主命令全部成功"""
    import os

    monkeypatch.setattr(os.path, 'isfile', lambda p: True)
    stub = RunStub()
    monkeypatch.setattr(rh, '_run', stub)
    return stub


@pytest.mark.parametrize(
    'bad',
    ['fd00::1', '127.0.0.1', '0.0.0.0', '169.254.1.1', '224.0.0.1', '240.0.0.1', '255.255.255.255'],
)
def test_validate_rejects_unroutable_realhost_address(bad):
    with pytest.raises(rh.RealhostError, match='真机地址'):
        rh.validate_hosts(definition(real_hosts=[host(address=bad)]))


def test_validate_rejects_realhost_address_inside_pool():
    """R4：真机自身地址占了池内地址——真机上同一地址会同时出现在网卡与隧道两端"""
    with pytest.raises(rh.RealhostError, match='落在隧道地址池 10.250.0.0/16'):
        rh.validate_hosts(definition(real_hosts=[host(address='10.250.3.9')]))
    assert (
        len(rh.validate_hosts(definition(real_hosts=[host(address='10.250.3.9', mode='routed')])))
        == 1
    )
    assert (
        len(rh.validate_hosts(definition(real_hosts=[host(address='10.250.3.9')]), '10.251.0.0/16'))
        == 1
    ), '换了池按新池判'


def test_validate_pool_rules():
    assert rh.validate_pool(' 10.251.0.0/16 ') == '10.251.0.0/16'
    assert rh.validate_pool('10.0.0.0/8') == '10.0.0.0/8'
    for bad, word in (
        ('10.250.0.1/16', '网段地址'),
        ('10.0.0.0/31', '过小'),
        ('fd00::/16', 'IPv4'),
        ('', '不能为空'),
        ('abc', '网段地址'),
        (None, '不能为空'),
    ):
        with pytest.raises(rh.RealhostError, match=word):
            rh.validate_pool(bad)


def test_plan_follows_pool_and_avoids_taken_gateway():
    taken = {ipaddress.ip_address('10.0.11.1')}
    first = rh.plan(definition(), host(), 7, 0, '10.251.0.0/16')
    second = rh.plan(definition(), host(id='rh-2', name='B'), 7, 5, '10.251.0.0/16', taken)
    assert (first.tunnel_net, first.tunnel_remote, first.tun) == (
        '10.251.0.0/30',
        '10.251.0.2',
        'tun1',
    )
    assert (second.tunnel_net, second.tunnel_remote, second.tun, second.route_table) == (
        '10.251.0.20/30',
        '10.251.0.22',
        'tun6',
        10006,
    )
    assert (first.forward_ip, second.forward_ip) == ('10.0.11.1/24', '10.0.11.2/24')


def test_tunnel_index_is_host_wide(monkeypatch):
    """序号全宿主范围分配：别的活跃部署占了 tun1、宿主上另有孤儿 tun3 → 新部署取 tun2、tun4。
    2026-12-11 实测踩坑：按部署内下标分配时，两个会话都在宿主上抢 tun1。"""
    _active(
        'deploy-other',
        3,
        rh.plan(definition(), host(address=OTHER_MACHINE, name='别的真机'), 3, 0).to_dict(),
    )
    stub = _ready(monkeypatch)
    stub.links = '5: tun3: <POINTOPOINT,NOARP,UP,LOWER_UP> mtu 1500 qdisc fq\n'
    hosts = rh.validate_hosts(OTHER_DEF | {'real_hosts': TWO_HOSTS})
    states = rh.takeover(OTHER_DEF, hosts, 7)
    assert [s['ok'] for s in states] == [True, True]
    assert [(s['tun'], s['tunnel_net'], s['route_table']) for s in states] == [
        ('tun2', '10.250.0.4/30', 10002),
        ('tun4', '10.250.0.12/30', 10004),
    ]
    assert [s['forward_ip'] for s in states] == ['10.0.12.1/24', '10.0.12.2/24'], (
        '同一台交换机两台真机：网关地址依次顺延，不再都拿 .1'
    )


def test_released_or_routed_deployments_do_not_hold_index(monkeypatch):
    """已回收的部署不再占序号；路由模式真机不消耗隧道序号；tun0 留给人工排障不挡 tun1"""
    _active(
        'deploy-old',
        3,
        rh.plan(definition(), host(), 3, 0).to_dict() | {'released': True},
        status='stopped',
    )
    stub = _ready(monkeypatch)
    stub.links = '5: tun0: <UP> mtu 1500\n'
    hosts = rh.validate_hosts(
        OTHER_DEF
        | {
            'real_hosts': [
                host(id='rh-r', name='内网真机', mode='routed', address='198.18.0.2'),
                host(),
            ]
        }
    )
    states = rh.takeover(OTHER_DEF, hosts, 7)
    assert [s['mode'] for s in states] == ['routed', 'tunnel']
    assert (states[1]['tun'], states[1]['tunnel_net']) == ('tun1', '10.250.0.0/30')


def test_preflight_rejects_host_owning_tunnel_remote(monkeypatch):
    """2026-12-11 实测：宿主自己占着隧道对端地址时状态全绿、节点连到的却是宿主——接管前就得拒"""
    stub = _ready(monkeypatch)
    stub.route_get['10.250.0.2'] = 'local 10.250.0.2 dev lo table local src 10.250.0.2 uid 0'
    state = rh.takeover(definition(), rh.validate_hosts(definition(real_hosts=[host()])), 7)[0]
    assert state['ok'] is False and state['step'] == 'preflight'
    assert '宿主自身占用隧道对端地址 10.250.0.2' in state['error']
    assert '修改隧道地址池' in state['error']
    assert 'veth_host' not in state, '没动过宿主的失败状态不得带 veth_host（否则会被重建/回收）'
    assert not any(
        c[0] in ('systemd-run', 'iptables') or c[:2] == ['ip', 'link'] for c in stub.calls
    ), '预检不过：不碰宿主'


def test_preflight_warns_when_remote_address_is_on_host_lan(monkeypatch):
    stub = _ready(monkeypatch)
    stub.route_get['10.250.0.2'] = '10.250.0.2 dev rhmx-host src 10.250.0.9 uid 0'
    state = rh.takeover(definition(), rh.validate_hosts(definition(real_hosts=[host()])), 7)[0]
    assert state['ok'] is True and len(state['warnings']) == 1
    assert '宿主直连网络 rhmx-host' in state['warnings'][0]


def test_preflight_rejects_remote_network_overlap(monkeypatch):
    """真机自己的网段与接入网段或隧道 /30 重叠：接管的路由会顶掉它的直连网段"""
    stub = _ready(monkeypatch)
    for line in (
        '2: eth0    inet 10.0.11.9/24 scope global eth0',
        '4: eth1    inet 10.250.0.9/24 scope global eth1',
    ):
        stub.remote = line + '\n'
        state = rh.takeover(definition(), rh.validate_hosts(definition(real_hosts=[host()])), 7)[0]
        assert state['step'] == 'preflight' and line.split('inet ')[1].split()[0] in state['error']
        assert '顶掉真机自己的直连路由' in state['error']


def test_preflight_ignores_unreachable_remote_probe(monkeypatch):
    """真机侧探测失败不判失败：那是后续隧道流程的事（那边有明确报错）"""
    stub = _ready(monkeypatch)
    hosts = rh.validate_hosts(definition(real_hosts=[host()]))
    stub.remote = None  # ssh 连不上
    state = rh.takeover(definition(), hosts, 7)[0]
    assert state['ok'] is True and 'warnings' not in state
    stub.remote = ''  # 探测成功但真机没有 IPv4 地址
    assert rh.takeover(definition(), hosts, 7)[0]['ok'] is True


def test_subnet_holders_ignore_self_and_released():
    mine = rh.plan(definition(), host(), 7, 0).to_dict()
    _active('deploy-self', 7, mine)
    assert rh.subnet_holders('10.0.11.0/24') == ['会话 7（真机-kali，10.0.11.0/24）']
    assert rh.subnet_holders('10.0.11.0/24', exclude_sid=7) == []
    assert rh.subnet_holders('10.0.99.0/24') == []
    import repository as repo

    record = repo.read('deployments', 'deploy-self')
    record['realhost_state'][0]['released'] = True
    repo.put('deployments', 'deploy-self', record)
    assert rh.subnet_holders('10.0.11.0/24') == [], '已回收的部署不再占网段'


def test_preflight_blocks_subnet_held_by_other_active_deployment(monkeypatch):
    """stop→start 不经过建会话前的检查：接入网段被别的活跃部署占着，在预检里兜住"""
    _active(
        'deploy-other',
        3,
        rh.plan(definition(), host(address=OTHER_MACHINE, name='别的真机'), 3, 0).to_dict(),
    )
    stub = _ready(monkeypatch)
    state = rh.takeover(definition(), rh.validate_hosts(definition(real_hosts=[host()])), 7)[0]
    assert state['step'] == 'preflight' and '会话 3' in state['error']
    assert '10.0.11.0/24' in state['error']
    assert not any(c[0] in ('systemd-run', 'iptables') for c in stub.calls)


def test_check_deploy_conflicts():
    with_host = definition(real_hosts=[host()])
    rh.check_deploy_conflicts(definition())  # 没有真机：不查
    rh.check_deploy_conflicts(with_host)  # 没有别的活跃部署：放行
    _active(
        'deploy-other',
        3,
        rh.plan(definition(), host(address=OTHER_MACHINE, name='别的真机'), 3, 0).to_dict(),
    )
    with pytest.raises(rh.RealhostError, match='会话 3'):
        rh.check_deploy_conflicts(with_host)
    wider = with_host | {
        'links': [
            {
                'node1_id': 1,
                'node2_id': 2,
                'iface1': {},
                'iface2': {'ip4': '10.0.99.20', 'ip4_mask': 8},
            }
        ]
    }
    with pytest.raises(rh.RealhostError, match='已被其它真机部署占用'):
        rh.check_deploy_conflicts(wider), '网段重叠（前缀不同）也算占着'
    with pytest.raises(rh.RealhostError, match='会话 3'):
        rh.check_deploy_conflicts(with_host | {'real_hosts': [host(forward_subnet='10.0.11.0/24')]})


def test_deploy_rejects_subnet_held_by_other_deployment_before_session(monkeypatch):
    """建会话之前就拒：接入网段撞上别的活跃真机部署 → 409，并说明是哪个会话占的"""
    from unittest.mock import MagicMock

    from fastapi import HTTPException

    import topologies

    monkeypatch.setattr('app.bridge', MagicMock())  # 万一没拦住，也不许打到真实 daemon
    _active(
        'deploy-other',
        3,
        rh.plan(definition(), host(address=OTHER_MACHINE, name='别的真机'), 3, 0).to_dict(),
    )
    deployable = {
        'schema_version': 2,
        'name': 't',
        'nodes': [{'id': 1, 'type': 'switch', 'name': 's'}, {'id': 2, 'type': 'host', 'name': 'n'}],
        'links': [{'node1_id': 1, 'node2_id': 2, 'iface2': {'ip4': '10.0.11.20', 'ip4_mask': 24}}],
        'real_hosts': [host()],
    }
    with pytest.raises(HTTPException) as caught:
        topologies.deploy_definition(deployable)
    assert caught.value.status_code == 409 and '会话 3' in caught.value.detail


def test_topology_validation_follows_configured_pool(client, monkeypatch):
    """想定保存按当前地址池校验 R2：改池后，原来撞旧池的编址放行、撞新池的拒绝"""
    monkeypatch.setattr(rh, '_run', RunStub())

    def topology(ip4):
        return {
            'schema_version': 2,
            'name': 't',
            'nodes': [
                {'id': 1, 'type': 'switch', 'name': 's'},
                {'id': 2, 'type': 'host', 'name': 'n'},
            ],
            'links': [{'node1_id': 1, 'node2_id': 2, 'iface2': {'ip4': ip4, 'ip4_mask': 24}}],
            'real_hosts': [host()],
        }

    under_old, under_new = topology('10.250.5.20'), topology('10.251.5.20')
    blocked = client.post('/topologies/import-check', json={'definition': under_old})
    assert blocked.status_code == 400 and '10.250.0.0/16' in blocked.json()['detail']
    assert (
        client.post('/topologies/import-check', json={'definition': under_new}).status_code == 200
    )
    assert (
        client.put('/realhosts/settings', json={'tunnel_pool': '10.251.0.0/16'}).status_code == 200
    )
    assert (
        client.post('/topologies/import-check', json={'definition': under_old}).status_code == 200
    )
    blocked = client.post('/topologies/import-check', json={'definition': under_new})
    assert blocked.status_code == 400 and '10.251.0.0/16' in blocked.json()['detail']


def test_settings_default_and_roundtrip(client, monkeypatch):
    import sqlite3

    import platform_db

    monkeypatch.setattr(rh, '_run', RunStub())
    view = client.get('/realhosts/settings').json()['data']
    assert view['tunnel_pool'] == view['default'] == rh.DEFAULT_TUNNEL_BASE
    assert view['in_use'] == [] and view['findings'] == []
    saved = client.put('/realhosts/settings', json={'tunnel_pool': '10.251.0.0/16'})
    assert saved.status_code == 200, saved.text
    data = saved.json()['data']
    assert data['tunnel_pool'] == '10.251.0.0/16' and data['previous'] == rh.DEFAULT_TUNNEL_BASE
    assert rh.current_pool() == '10.251.0.0/16'
    assert client.get('/realhosts/settings').json()['data']['tunnel_pool'] == '10.251.0.0/16'
    with sqlite3.connect(platform_db.DB_PATH) as con:
        rows = con.execute("select detail from audit where action='realhost.settings'").fetchall()
    assert len(rows) == 1 and '10.250.0.0/16' in rows[0][0] and '10.251.0.0/16' in rows[0][0]


def test_settings_rejects_invalid_pool(client, monkeypatch):
    monkeypatch.setattr(rh, '_run', RunStub())
    for bad in ('10.250.0.1/16', '10.0.0.0/31', 'fd00::/16', '', 'abc', None):
        assert client.put('/realhosts/settings', json={'tunnel_pool': bad}).status_code == 400, bad
    assert rh.current_pool() == rh.DEFAULT_TUNNEL_BASE, '拒绝后池不变'


def test_settings_blocked_while_tunnel_deployment_active(client, monkeypatch):
    monkeypatch.setattr(rh, '_run', RunStub())
    _active('deploy-t', 7, rh.plan(definition(), host(), 7, 0).to_dict())
    blocked = client.put('/realhosts/settings', json={'tunnel_pool': '10.251.0.0/16'})
    assert blocked.status_code == 409
    assert '会话 7' in blocked.json()['detail'] and '真机-kali' in blocked.json()['detail']
    assert (
        client.get('/realhosts/settings').json()['data']['in_use'][0]['tunnel_net']
        == '10.250.0.0/30'
    )
    assert (
        client.put('/realhosts/settings', json={'tunnel_pool': rh.DEFAULT_TUNNEL_BASE}).status_code
        == 200
    ), '改成当前值不算修改'
    import repository as repo

    repo.remove('deployments', 'deploy-t')
    _active('deploy-r', 8, rh.plan(definition(), host(mode='routed'), 8, 0).to_dict())
    assert (
        client.put('/realhosts/settings', json={'tunnel_pool': '10.251.0.0/16'}).status_code == 200
    ), '路由模式部署不用地址池，不拦'


def test_settings_report_lists_host_overlap_and_affected_topologies(client, monkeypatch):
    """面板报告：池与宿主地址重叠给提醒；按该池部署不了的已存想定列出来，改池时只报受影响的"""
    import repository as repo

    monkeypatch.setattr(
        rh,
        '_run',
        RunStub(
            addr4='2: eth0    inet 172.27.6.7/20 scope global eth0\n'
            '3: rhmx-host    inet 10.250.3.1/24 scope global rhmx-host\n'
            '4: tun1    inet 10.250.0.1/30 scope global tun1\n'  # 平台自己的隧道接口：不算重叠
        ),
    )

    def saved(topology_id, ip4):
        defn = definition(
            real_hosts=[host()],
            links=[
                {'node1_id': 1, 'node2_id': 2, 'iface1': {}, 'iface2': {'ip4': ip4, 'ip4_mask': 24}}
            ],
        )
        repo.put(
            'topologies',
            topology_id,
            {
                'topology_id': topology_id,
                'name': '想定-' + topology_id,
                'definition': defn,
                'revision': 1,
            },
        )

    saved('topo-old', '10.250.5.20')  # 撞缺省池
    saved('topo-new', '10.251.5.20')  # 撞新池
    findings = client.get('/realhosts/settings').json()['data']['findings']
    assert [f['level'] for f in findings] == ['warning', 'error'], findings
    assert not any('tun1' in f['message'] for f in findings), '平台自己的隧道接口不是重叠'
    assert 'rhmx-host（10.250.3.1/24）' in findings[0]['message']
    assert '想定-topo-old' in findings[1]['message'], '当前池下本来就部署不了的想定如实列出'
    changed = client.put('/realhosts/settings', json={'tunnel_pool': '10.251.0.0/16'}).json()[
        'data'
    ]
    assert [f['level'] for f in changed['findings']] == ['error']
    assert '想定-topo-new' in changed['findings'][0]['message'], '只报因这次改动才过不了的想定'


def _release_with(chain_output, exists=True):
    """把收尾命令真跑一遍：iptables 换成假脚本（-S 按给定内容回），PATH 里只留假脚本和 grep——
    就算判空逻辑写错，也绝无可能打到宿主上真的 iptables。返回假 iptables 收到的 -D/-X 调用。"""
    import os
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as work:
        calls = Path(work) / 'calls'
        fake = Path(work) / 'iptables'
        fake.write_text(
            '#!/bin/sh\n'
            'if [ "$1 $2 $3" = "-w -S ' + rh.CHAIN + '" ]; then\n'
            '  printf "%b" "' + chain_output + '"\n'  # %b 把参数里的 \n 转义成真正的换行
            '  exit ' + ('0' if exists else '1') + '\n'
            'fi\n'
            'echo "$*" >> "' + str(calls) + '"\n'
        )
        fake.chmod(0o755)
        os.symlink(shutil.which('grep'), Path(work) / 'grep')
        script = rh.teardown_cmds(rh.plan(definition(), host(), 7, 0))[-1][2]
        done = subprocess.run(
            ['/bin/sh', '-c', script], env={'PATH': work}, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stderr or done.stdout
        return calls.read_text().splitlines() if calls.exists() else []


def test_release_chain_only_clears_when_chain_is_empty():
    """共用链：还有别的会话的规则时入口与链都保留；空链、链不存在才摘除。
    2026-12-11 实测踩坑：无条件摘入口让别的会话真机接入静默失效。"""
    busy = '-N DRILL_REALHOST\\n-A DRILL_REALHOST -i tun2 -o rh9-rh2h -j ACCEPT\\n'
    assert _release_with(busy) == []
    both = ['-w -D FORWARD -j DRILL_REALHOST', '-w -X DRILL_REALHOST']
    assert _release_with('-N DRILL_REALHOST\\n') == both
    assert _release_with('', exists=False) == both, '链不存在也走摘除分支（容忍）'


def test_restore_skips_released_states(monkeypatch):
    """已随会话回收的部署不得被服务重启拉起（隧道单元、悬空 veth、真机残留路由都由此而来）"""
    import platform_db

    platform_db.init()
    stub = RunStub(unit_active=True)
    monkeypatch.setattr(rh, '_run', stub)
    _deployment_record(
        'deploy-stopped', 'stopped', _legacy_state() | {'ok': False, 'released': True}
    )
    assert rh.restore() == []
    assert stub.calls == [], '一条宿主命令都不发'


def test_attach_peers_skips_cascaded_switches():
    """接入交换机与别的交换机级联时，那台交换机不是节点，不作为下发对象"""
    cascaded = definition(
        nodes=[
            SWITCH,
            TARGET,
            {'id': 3, 'type': 'switch', 'name': 's2'},
            {'id': 4, 'type': 'hub', 'name': 'h2'},
            {'id': 5, 'type': 'host', 'name': 'n2'},
        ],
        links=[
            LINK,
            {'node1_id': 1, 'node2_id': 3, 'iface1': {'id': 1}, 'iface2': {'id': 0}},
            {'node1_id': 1, 'node2_id': 4, 'iface1': {'id': 2}, 'iface2': {'id': 0}},
            {'node1_id': 3, 'node2_id': 5, 'iface1': {'id': 1}, 'iface2': {'id': 2}},
        ],
    )
    assert rh._attach_peers(cascaded, 1) == [(2, LINK['iface2'])]
    live = {'links': cascaded['links'], 'nodes': cascaded['nodes']}
    assert rh._attach_peers(live, 1) == [(2, LINK['iface2'])], (
        '实时链路形态下节点类型取定义里的 nodes'
    )


def test_signature_ignores_realhost_runtime_takeover_and_coords():
    """_signature 只看真机定义态字段：运行态 takeover 与画布坐标变化不改变签名，改定义必变。"""
    import topologies

    base = definition(real_hosts=[host(x=100, y=200)])
    with_empty = definition(real_hosts=[host(x=500, y=600, takeover={})])
    with_released = definition(
        real_hosts=[host(x=100, y=200, takeover={'ok': False, 'step': None, 'released': True})]
    )
    assert topologies._signature(base) == topologies._signature(with_empty)
    assert topologies._signature(base) == topologies._signature(with_released)
    # 改业务定义字段必须触发签名变化
    for field, val in (
        ('address', '106.14.183.122'),
        ('mode', 'routed'),
        ('attach_node', 9),
        ('forward_subnet', '10.0.12.0/24'),
    ):
        assert topologies._signature(base) != topologies._signature(
            definition(real_hosts=[host(**{field: val})])
        )


def test_prepare_start_reuses_deployment_on_stop_start_with_realhost(monkeypatch):
    """回归：带真机想定 stop→start 不改定义时沿用同一 deployment_id 与 drill_id，不误 superseded。"""
    import types

    from core.api.grpc import wrappers

    import app
    import core_adapter
    import platform_db
    import repository as repo
    import topologies

    platform_db.init()
    monkeypatch.setattr(core_adapter, 'identities', lambda bridge: {'7': 'id-rh-stop-start'})
    fake_session = types.SimpleNamespace(
        id=7,
        nodes={
            1: wrappers.Node(
                id=1,
                name='s1',
                type=wrappers.NodeType.SWITCH,
                position=wrappers.Position(x=10, y=10),
            )
        },
        links=[],
        options={},
    )
    monkeypatch.setattr(app, 'bridge', types.SimpleNamespace(get_session=lambda sid: fake_session))
    monkeypatch.setattr(rh, 'teardown', lambda states, sid=None: [])
    monkeypatch.setattr(platform_db, 'subscribe_events', lambda sid: True)

    drill1 = platform_db.issue_drill(7, identity='id-rh-stop-start')
    repo.put(
        'deployments',
        'deploy-rh-keep',
        {
            'deployment_id': 'deploy-rh-keep',
            'core_sid': 7,
            'drill_id': drill1,
            'status': 'defined',
            'bindings': {},
            'has_run': False,
            'source': {
                'schema_version': 2,
                'name': 'topo-rh',
                'nodes': [{'id': 1, 'name': 's1', 'type': 'switch', 'x': 10, 'y': 10}],
                'links': [],
                'options': {},
                'real_hosts': [host(mode='routed')],
            },
        },
    )
    first = topologies.prepare_start(7)
    topologies.state(7, 'running')
    rec = topologies.for_session(7)
    rec['realhost_state'] = [{'name': '真机-kali', 'ok': True, 'step': None, 'error': None}]
    repo.put('deployments', rec['deployment_id'], rec)

    # 未修改拓扑直接停止再启动 → 沿用同一逻辑部署与 drill_id
    topologies.state(7, 'stopped')
    second = topologies.prepare_start(7)
    assert second['deployment_id'] == first['deployment_id'] == 'deploy-rh-keep'
    assert second['drill_id'] == first['drill_id'] == drill1
    assert repo.read('deployments', 'deploy-rh-keep')['status'] != 'superseded'

    # 确实修改了真机地址再启动 → 应当 superseded 并签发新部署
    cur = repo.read('deployments', 'deploy-rh-keep')
    cur['source']['real_hosts'][0]['address'] = '106.14.183.122'
    repo.put('deployments', 'deploy-rh-keep', cur)
    third = topologies.prepare_start(7)
    assert third['deployment_id'] != first['deployment_id']
    assert third['drill_id'] != first['drill_id']
    assert repo.read('deployments', 'deploy-rh-keep')['status'] == 'superseded'


def test_core_xml_rejects_real_hosts_and_native_xml_rolls_back_on_start_failure(monkeypatch):
    """core-xml 明确拒绝 real_hosts；native_xml 启动失败时完整清理会话、drill 与部署记录。"""
    import types

    import app
    import native_xml
    import platform_db
    import repository as repo
    import topologies

    with pytest.raises(ValueError, match='原生 XML 想定暂不支持配置外部真机'):
        topologies.validate(
            {
                'schema_version': 2,
                'format': 'core-xml',
                'name': 'xml-rh',
                'xml_text': '<scenario name="x"/>',
                'real_hosts': [host()],
            },
            check_local=False,
        )

    platform_db.init()
    deleted = []
    fake_bridge = types.SimpleNamespace(
        open_xml=lambda path, start: (True, 19),
        delete_session=lambda sid: (deleted.append(sid), True)[1],
    )
    monkeypatch.setattr(
        app, 'start_session', lambda sid, req: {'result': False, 'exceptions': ['boom']}
    )
    out = native_xml.load(fake_bridge, '<scenario name="x"/>', start=True)
    assert out['result'] is False and deleted == [19]
    assert platform_db.get_active_drill(19) is None
    deps = [d for d in repo.read('deployments').values() if d.get('core_sid') == 19]
    assert len(deps) == 1 and deps[0]['status'] == 'failed'


def test_teardown_distinguishes_absent_vs_real_failure_and_preserves_occupancy(monkeypatch):
    """teardown 对已不存在对象宽容 ok=True；关键释放命令真实失败/超时返 ok=False 且 state 不标 released。"""
    import subprocess

    import platform_db
    import repository as repo
    import topologies

    platform_db.init()
    p = rh.plan(definition(), host(), 7, 0)
    state_dict = p.to_dict() | {'ok': True}

    # 1) 对象已不存在 → ok=True
    def absent_run(cmd, timeout=rh.RUN_TIMEOUT):
        if cmd[:2] == ['systemctl', 'stop']:
            return 5, 'Unit drill-rh-7-rh1.service not loaded.'
        if cmd[:3] == ['ip', 'link', 'del']:
            return 1, 'Cannot find device "rh7-rh1h"'
        return 0, ''

    monkeypatch.setattr(rh, '_run', absent_run)
    res_ok = rh.teardown([state_dict], 7)
    assert res_ok[0]['ok'] is True and 'errors' not in res_ok[0]

    # 2) systemctl stop 超时 → ok=False 且 state('stopped') 保留 released=False，网段仍占位
    def timeout_run(cmd, timeout=rh.RUN_TIMEOUT):
        if cmd[:2] == ['systemctl', 'stop']:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return 0, ''

    monkeypatch.setattr(rh, '_run', timeout_run)
    drill = platform_db.issue_drill(7, identity='id-td-fail')
    repo.put(
        'deployments',
        'deploy-td-fail',
        {
            'deployment_id': 'deploy-td-fail',
            'core_sid': 7,
            'drill_id': drill,
            'status': 'running',
            'realhost_state': [state_dict],
        },
    )
    topologies.state(7, 'stopped')
    saved = repo.read('deployments', 'deploy-td-fail')
    assert saved['status'] == 'stopped'
    assert saved['realhost_state'][0]['released'] is False
    assert 'teardown_error' in saved['realhost_state'][0]
    assert rh.subnet_holders('10.0.11.0/24') != [], '回收失败时网段必须仍被视为占用'


def test_stop_session_and_superseded_and_delete_guard_prevent_orphan_realhost(client, monkeypatch):
    """stop 转定义态失败仍回收；superseded 前先回收；未释放宿主资源的记录删/清空时先回收，失败则拒删。"""
    import types

    from core.api.grpc import wrappers

    import app
    import platform_db
    import repository as repo
    import topologies

    platform_db.init()
    p = rh.plan(definition(), host(mode='routed'), 8, 0)
    live_state = p.to_dict() | {'ok': True}

    # 1) stop_session：start_session(definition=True) 返回 False，仍须触发真机回收与状态落账
    torn = []
    monkeypatch.setattr(
        rh,
        'teardown',
        lambda states, sid=None: (torn.append(sid), [{'name': p.name, 'ok': True}])[1],
    )
    drill = platform_db.issue_drill(8, identity='id-stop-fail')
    repo.put(
        'deployments',
        'deploy-stop-fail',
        {
            'deployment_id': 'deploy-stop-fail',
            'core_sid': 8,
            'drill_id': drill,
            'status': 'running',
            'realhost_state': [live_state],
        },
    )
    fake_bridge = types.SimpleNamespace(
        get_session=lambda sid: types.SimpleNamespace(id=sid, nodes={}, links=[], options={}),
        stop_session=lambda sid: True,
        start_session=lambda s, definition=False: (False, ['def-restore-err']),
    )
    monkeypatch.setattr(app, 'bridge', fake_bridge)
    resp = client.post('/api/sessions/8/stop')
    assert resp.status_code == 200 and resp.json()['result'] is False
    assert torn == [8]
    assert repo.read('deployments', 'deploy-stop-fail')['realhost_state'][0]['released'] is True

    # 2) delete_deployment / prune_deployments：未释放且回收失败 → 409 / 跳过保留台账；回收成功则允许删除
    repo.put(
        'deployments',
        'deploy-orphan-guard',
        {
            'deployment_id': 'deploy-orphan-guard',
            'core_sid': 9,
            'drill_id': 'd-closed',
            'status': 'superseded',
            'realhost_state': [live_state],
        },
    )
    monkeypatch.setattr(
        rh, 'teardown', lambda states, sid=None: [{'name': p.name, 'ok': False, 'errors': ['busy']}]
    )
    assert client.delete('/deployments/deploy-orphan-guard').status_code == 409
    pruned = client.post('/deployments/prune').json()['data']
    assert 'deploy-orphan-guard' not in pruned['removed']
    assert repo.read('deployments', 'deploy-orphan-guard') is not None

    monkeypatch.setattr(rh, 'teardown', lambda states, sid=None: [{'name': p.name, 'ok': True}])
    assert client.delete('/deployments/deploy-orphan-guard').status_code == 200
    assert repo.read('deployments', 'deploy-orphan-guard') is None

    # 3) prepare_start superseded 分支：旧部署仍有未释放 realhost_state 时先回收再 superseded
    import core_adapter

    monkeypatch.setattr(core_adapter, 'identities', lambda b: {'11': 'id-sup-11'})
    monkeypatch.setattr(platform_db, 'subscribe_events', lambda sid: True)
    fake_session = types.SimpleNamespace(
        id=11,
        nodes={
            1: wrappers.Node(
                id=1,
                name='s1',
                type=wrappers.NodeType.SWITCH,
                position=wrappers.Position(x=10, y=10),
            )
        },
        links=[],
        options={},
    )
    monkeypatch.setattr(app, 'bridge', types.SimpleNamespace(get_session=lambda sid: fake_session))
    d11 = platform_db.issue_drill(11, identity='id-sup-11')
    repo.put(
        'deployments',
        'deploy-sup-old',
        {
            'deployment_id': 'deploy-sup-old',
            'core_sid': 11,
            'drill_id': d11,
            'status': 'running',
            'has_run': True,
            'bindings': {},
            'source': {
                'schema_version': 2,
                'name': 'sup',
                'nodes': [{'id': 1, 'name': 's1', 'type': 'switch', 'x': 10, 'y': 10}],
                'links': [],
                'options': {},
                'real_hosts': [host(mode='routed', address='106.14.183.122')],
            },
            'execution_definition': {
                'schema_version': 2,
                'name': 'sup',
                'nodes': [{'id': 1, 'name': 's1', 'type': 'switch', 'x': 10, 'y': 10}],
                'links': [],
                'options': {},
                'real_hosts': [host(mode='routed', address='106.14.183.121')],
            },
            'realhost_state': [live_state],
        },
    )
    sup_calls = []
    monkeypatch.setattr(
        rh,
        'teardown',
        lambda states, sid=None: (sup_calls.append(sid), [{'name': p.name, 'ok': True}])[1],
    )
    topologies.prepare_start(11)
    assert sup_calls == [11]
    old_rec = repo.read('deployments', 'deploy-sup-old')
    assert old_rec['status'] == 'superseded' and old_rec['realhost_state'][0]['released'] is True


def test_restore_skips_dead_sessions_and_routed_status_heals_forward_jump(monkeypatch):
    """restore(live_sessions=...) 跳过已消失会话；routed 模式 status() 自检并补回丢失的 FORWARD 入口。"""
    import platform_db
    import repository as repo

    platform_db.init()
    p = rh.plan(definition(), host(mode='routed'), 7, 0)
    state_ok = p.to_dict() | {'ok': True}
    repo.put(
        'deployments',
        'deploy-dead-sid',
        {
            'deployment_id': 'deploy-dead-sid',
            'core_sid': 7,
            'drill_id': None,
            'status': 'running',
            'realhost_state': [state_ok],
        },
    )
    stub = RunStub()
    monkeypatch.setattr(rh, '_run', stub)
    assert rh.restore(live_sessions={99}) == []
    assert stub.calls == [], '已消失会话不得发出任何宿主命令'

    # routed 状态查询：FORWARD 入口缺失时幂等补回，补回成功则可达，补回失败则不可达
    cmds = []

    def routed_run(cmd, timeout=rh.RUN_TIMEOUT):
        cmds.append(cmd)
        if cmd[:3] == ['iptables', '-w', '-C']:
            return 1, 'bad rule'
        return 0, ''

    monkeypatch.setattr(rh, '_run', routed_run)
    st = rh.status('deploy-dead-sid')
    assert st[0]['reachable'] is True
    assert ['iptables', '-w', '-I', 'FORWARD', '1', '-j', rh.CHAIN] in cmds

    monkeypatch.setattr(
        rh,
        '_run',
        lambda cmd, timeout=rh.RUN_TIMEOUT: (1, 'denied') if cmd[0] == 'iptables' else (0, ''),
    )
    assert rh.status('deploy-dead-sid')[0]['reachable'] is False


def test_start_session_runs_takeover_outside_mutation_lock_with_placeholder(monkeypatch):
    """start_session 持锁写入占位（阻断并发冲突）→ 释放 mutation_lock 跑慢接管 → 回写结果。"""
    import threading
    import types

    from core.api.grpc import wrappers

    import app
    import core_adapter
    import platform_db
    import repository as repo
    import topologies

    platform_db.init()
    monkeypatch.setattr(core_adapter, 'identities', lambda b: {'12': 'id-lock-12'})
    monkeypatch.setattr(platform_db, 'subscribe_events', lambda sid: True)
    fake_session = types.SimpleNamespace(
        id=12,
        nodes={
            1: wrappers.Node(
                id=1,
                name='s1',
                type=wrappers.NodeType.SWITCH,
                position=wrappers.Position(x=10, y=10),
            ),
            2: wrappers.Node(
                id=2,
                name='n2',
                type=wrappers.NodeType.DOCKER,
                image='target-x:v1',
                position=wrappers.Position(x=80, y=10),
            ),
        },
        links=[
            wrappers.Link(
                node1_id=1,
                node2_id=2,
                iface2=wrappers.Interface(id=0, ip4='10.0.11.20', ip4_mask=24),
            )
        ],
        options={},
    )
    fake_bridge = types.SimpleNamespace(
        get_session=lambda sid: fake_session,
        start_session=lambda s, definition=False: (True, []),
        node_command=lambda *a, **kw: (0, ''),
    )
    monkeypatch.setattr(app, 'bridge', fake_bridge)
    drill = platform_db.issue_drill(12, identity='id-lock-12')
    topo_def = definition(real_hosts=[host(mode='routed')])
    repo.put(
        'deployments',
        'deploy-lock-12',
        {
            'deployment_id': 'deploy-lock-12',
            'core_sid': 12,
            'drill_id': drill,
            'status': 'defined',
            'bindings': {},
            'has_run': False,
            'source': topo_def,
        },
    )

    observed = {}

    def spy_takeover(defn, hosts, sid, node_command=None, live=None):
        # 在另一线程尝试获取 mutation_lock：必须立刻拿到（证明 takeover 在锁外运行）
        def probe():
            got = topologies.mutation_lock.acquire(blocking=False)
            if got:
                topologies.mutation_lock.release()
            observed['lock_free'] = got
            observed['subnet_blocked'] = bool(rh.subnet_holders('10.0.11.0/24'))
            observed['machine_blocked'] = bool(rh.machine_holders('106.14.183.121'))

        t = threading.Thread(target=probe)
        t.start()
        t.join(2)
        p = rh.plan(defn, hosts[0], sid, 0)
        return [p.to_dict() | {'ok': True}]

    monkeypatch.setattr(rh, 'takeover', spy_takeover)
    monkeypatch.setattr(rh, 'live_links', lambda sid: [])
    res = app.start_session(12, app.StartSessionRequest(definition=False))
    assert res['result'] is True
    assert observed == {'lock_free': True, 'subnet_blocked': True, 'machine_blocked': True}
    final = repo.read('deployments', 'deploy-lock-12')
    assert final['realhost_state'][0]['ok'] is True and 'veth_host' in final['realhost_state'][0]


# ───────────── 同一台真机不得同时出现在两个会话里（2026-12-11 第五轮）─────────────


def _other_session(deployment_id='deploy-other', core_sid=3, status='running', **host_over):
    """别的会话里已接入这台真机的活跃部署。接入网段用 10.0.12.0/24——与本用例不同，排除网段因素"""
    other = host(id='rh-o', name='别的会话的真机', **host_over)
    return _active(
        deployment_id, core_sid, rh.plan(OTHER_DEF, other, core_sid, 0).to_dict(), status=status
    )


def test_machine_holders_ignore_self_released_and_other_machines():
    """按真机地址识别：本会话不算、已回收的不算、别的真机不受影响、隧道与路由模式一视同仁"""
    _active('deploy-self', 7, rh.plan(definition(), host(), 7, 0).to_dict())
    assert rh.machine_holders('106.14.183.121') == ['会话 7（真机-kali，运行中）']
    assert rh.machine_holders('106.14.183.121', exclude_sid=7) == []
    assert rh.machine_holders('106.14.183.122') == []
    import repository as repo

    record = repo.read('deployments', 'deploy-self')
    record['realhost_state'] = [dict(s, released=True) for s in record['realhost_state']]
    repo.put('deployments', 'deploy-self', record)
    assert rh.machine_holders('106.14.183.121') == [], '停止会话即回收真机接入，不再占用这台真机'
    _other_session('deploy-routed', 8, mode='routed')
    assert rh.machine_holders('106.14.183.121') == ['会话 8（别的会话的真机，运行中）'], (
        '路由模式同样占用这台真机'
    )


def test_preflight_blocks_real_machine_used_by_other_session(monkeypatch):
    """stop→start 不经过建会话前的检查：真机在别的会话里，接管前预检兜住；接入网段不同也一样拒"""
    _other_session()
    stub = _ready(monkeypatch)
    state = rh.takeover(definition(), rh.validate_hosts(definition(real_hosts=[host()])), 7)[0]
    assert state['ok'] is False and state['step'] == 'preflight'
    assert (
        '真机-kali（106.14.183.121）已在别的会话接入（会话 3（别的会话的真机，运行中））'
        in state['error']
    )
    assert '同一台真机不能同时出现在两个会话里' in state['error']
    assert 'veth_host' not in state, '预检不过的失败状态不得带 veth_host（否则会被重建/回收）'
    assert not any(
        c[0] in ('systemd-run', 'iptables') or c[:2] == ['ip', 'link'] for c in stub.calls
    ), '预检不过：不碰宿主'


def test_validate_rejects_same_machine_twice_in_one_definition(client):
    """同一台真机在一个想定里只能写一处（R8，2026-12-11 定稿）：保存与部署时拒；两台不同真机照常"""
    twice = [host(), host(id='rh-2', name='第二处接入')]
    with pytest.raises(
        rh.RealhostError, match='第二处接入：与 真机-kali 是同一台真机（106.14.183.121）'
    ):
        rh.validate_hosts(OTHER_DEF | {'real_hosts': twice})
    blocked = client.post(
        '/topologies/import-check',
        json={
            'definition': {
                'schema_version': 2,
                'name': 't',
                'nodes': [
                    {'id': 1, 'type': 'switch', 'name': 's'},
                    {'id': 2, 'type': 'host', 'name': 'n'},
                ],
                'links': [
                    {'node1_id': 1, 'node2_id': 2, 'iface2': {'ip4': '10.0.11.20', 'ip4_mask': 24}}
                ],
                'real_hosts': twice,
            }
        },
    )
    assert blocked.status_code == 400, blocked.text
    assert '同一台真机在一个想定里只能写一处' in blocked.json()['detail']
    out = rh.validate_hosts(OTHER_DEF | {'real_hosts': TWO_HOSTS})
    assert [h['address'] for h in out] == ['106.14.183.121', '106.14.183.122'], '两台不同真机照常'


def test_preflight_reports_machine_and_subnet_conflicts_together(monkeypatch):
    """同一个想定再启动一份：真机与接入网段都撞，两条原因一次给全"""
    _active('deploy-other', 3, rh.plan(definition(), host(), 3, 0).to_dict())
    _ready(monkeypatch)
    state = rh.takeover(definition(), rh.validate_hosts(definition(real_hosts=[host()])), 7)[0]
    assert state['step'] == 'preflight'
    assert '真机-kali（106.14.183.121）已在别的会话接入' in state['error']
    assert '接入网段 10.0.11.0/24 已被其它真机部署占用' in state['error']


def _conflict(definition_with_host):
    with pytest.raises(rh.RealhostError) as caught:
        rh.check_deploy_conflicts(definition_with_host)
    return str(caught.value)


def test_check_deploy_conflicts_rejects_real_machine_in_other_session():
    """建会话前：真机已被别的会话占用 → 拒并说明是哪个会话；接入网段不同也拒；回收后放行"""
    with_host = definition(real_hosts=[host()])
    _other_session()
    message = _conflict(with_host)
    assert (
        '真机-kali（106.14.183.121）已在别的会话接入（会话 3（别的会话的真机，运行中））' in message
    )
    assert '接入网段' not in message, '两边接入网段不同：只报真机这一条'
    _other_session('deploy-stale', 5, status='stopped')
    assert '会话 5（别的会话的真机，已停止，真机接入尚未回收）' in _conflict(with_host)
    rh.check_deploy_conflicts(
        definition(real_hosts=[host(address='106.14.183.122')])
    )  # 换一台真机：放行
    import repository as repo

    for deployment_id in ('deploy-other', 'deploy-stale'):
        record = repo.read('deployments', deployment_id)
        record['realhost_state'] = [dict(s, released=True) for s in record['realhost_state']]
        repo.put('deployments', deployment_id, record)
    rh.check_deploy_conflicts(with_host)  # 那两个会话都回收了真机接入：放行（抛了用例即失败）


def test_check_deploy_conflicts_lists_machine_and_subnet_together():
    """同一个想定再部署一份：真机与接入网段都撞，一次列全（免得改完一处才看到下一处）"""
    _active('deploy-other', 3, rh.plan(definition(), host(), 3, 0).to_dict())
    message = str(_conflict(definition(real_hosts=[host()])))
    assert '真机-kali（106.14.183.121）已在别的会话接入（会话 3' in message
    assert '；真机-kali：接入网段 10.0.11.0/24 已被其它真机部署占用（会话 3' in message


def test_deploy_rejects_real_machine_in_other_session_before_session(monkeypatch):
    """建会话之前就拒：真机在别的会话里 → 409（接入网段不同也拒），不新建部署记录"""
    from unittest.mock import MagicMock

    from fastapi import HTTPException

    import topologies

    monkeypatch.setattr('app.bridge', MagicMock())  # 万一没拦住，也不许打到真实 daemon
    _other_session()
    deployable = {
        'schema_version': 2,
        'name': 't',
        'nodes': [{'id': 1, 'type': 'switch', 'name': 's'}, {'id': 2, 'type': 'host', 'name': 'n'}],
        'links': [{'node1_id': 1, 'node2_id': 2, 'iface2': {'ip4': '10.0.11.20', 'ip4_mask': 24}}],
        'real_hosts': [host()],
    }
    with pytest.raises(HTTPException) as caught:
        topologies.deploy_definition(deployable)
    detail = caught.value.detail
    assert caught.value.status_code == 409
    assert (
        '同一台真机不能同时出现在两个会话里' in detail
        and '会话 3（别的会话的真机，运行中）' in detail
    )
    import repository as repo

    assert list(repo.read('deployments')) == ['deploy-other'], '没有新建部署记录'


# ───────────── 接入网段的缺省与占用（2026-12-14 第六轮）─────────────


def _two_switch_def(second_ip='10.90.0.20', cascade=False):
    nodes = [
        {'id': 1, 'type': 'switch', 'name': 's1'},
        {'id': 2, 'type': 'host', 'name': 'n1'},
        {'id': 3, 'type': 'switch', 'name': 's2'},
        {'id': 4, 'type': 'host', 'name': 'n2'},
    ]
    links = [
        {'node1_id': 1, 'node2_id': 2, 'iface2': {'ip4': '10.90.0.10', 'ip4_mask': 24}},
        {'node1_id': 3, 'node2_id': 4, 'iface2': {'ip4': second_ip, 'ip4_mask': 24}},
    ]
    if cascade:
        links.append({'node1_id': 1, 'node2_id': 3})
    return {
        'schema_version': 2,
        'name': 'two-sw',
        'nodes': nodes,
        'links': links,
        'real_hosts': [
            host(id='rh-1', name='真机A', attach_node=1, address='106.14.183.121'),
            host(id='rh-2', name='真机B', attach_node=3, address='106.14.183.122'),
        ],
    }


def test_access_reservations_lists_pool_host_topologies_and_deployments(monkeypatch, client):
    """占用清单涵盖四类：隧道池、宿主网卡（跳过 tun/rh 平台口，docker0 算）、已存想定（可排除自己）、活跃部署"""
    import repository as repo

    monkeypatch.setattr(
        rh,
        '_run',
        RunStub(
            addr4='2: eth0    inet 172.27.6.7/20 scope global eth0\n'
            '3: docker0    inet 172.17.0.1/16 scope global docker0\n'
            '4: tun1    inet 10.250.0.1/30 scope global tun1\n'
            '5: rh1-rh1h    inet 10.0.11.1/24 scope global rh1-rh1h\n'
        ),
    )
    repo.put(
        'topologies',
        'topo-a',
        {
            'topology_id': 'topo-a',
            'name': '想定A',
            'definition': definition(real_hosts=[host()]),
            'revision': 1,
        },
    )
    _active('deploy-run', 4, rh.plan(OTHER_DEF, host(address=OTHER_MACHINE), 4, 0).to_dict())
    entries = rh.access_reservations()
    by_kind = {(e['kind'], e['subnet']): e for e in entries}
    assert ('pool', rh.DEFAULT_TUNNEL_BASE) in by_kind
    assert ('host', '172.27.0.0/20') in by_kind and ('host', '172.17.0.0/16') in by_kind
    assert not any('tun1' in e['label'] or 'rh1-rh1h' in e['label'] for e in entries), (
        '平台接口不算宿主网络'
    )
    assert by_kind[('topology', '10.0.11.0/24')]['topology_id'] == 'topo-a'
    assert ('deployment', '10.0.12.0/24') in by_kind
    assert not any(e.get('topology_id') == 'topo-a' for e in rh.access_reservations('topo-a'))
    settings = client.get('/realhosts/settings').json()['data']
    assert 'reserved' in settings and any(e['kind'] == 'pool' for e in settings['reserved'])


def test_access_warnings_and_save_endpoint(monkeypatch, client):
    """三类提醒措辞 + 保存端点：同网段第二个想定 201 且 data.warnings 点名第一个；无重叠不带 warnings 键"""
    monkeypatch.setattr(
        rh,
        '_run',
        RunStub(addr4='2: eth0    inet 10.90.8.7/24 scope global eth0\n'),
    )
    _active('deploy-run', 4, rh.plan(OTHER_DEF, host(address=OTHER_MACHINE), 4, 0).to_dict())
    def_a = {
        'schema_version': 2,
        'name': '想定A',
        'nodes': [{'id': 1, 'type': 'switch', 'name': 's'}, {'id': 2, 'type': 'host', 'name': 'n'}],
        'links': [{'node1_id': 1, 'node2_id': 2, 'iface2': {'ip4': '10.90.0.10', 'ip4_mask': 24}}],
        'real_hosts': [host(address='106.14.183.121')],
    }
    first = client.post('/topologies', json={'definition': def_a})
    assert first.status_code == 201, first.text
    assert 'warnings' not in first.json()['data'], '没有重叠时不带 warnings 键'

    def_b = {**def_a, 'name': '想定B', 'real_hosts': [host(address='106.14.183.122')]}
    second = client.post('/topologies', json={'definition': def_b})
    assert second.status_code == 201, second.text
    warnings = second.json()['data'].get('warnings') or []
    assert any('10.90.0.0/24' in w and '想定「想定A」' in w for w in warnings), warnings

    # 覆盖另两类提醒措辞：活跃会话、宿主网卡
    w_dep = rh.access_warnings(OTHER_DEF | {'real_hosts': [host()]})
    assert any('会话 4' in w and '现在启动会被拒' in w for w in w_dep), w_dep
    host_def = {
        **def_a,
        'links': [{'node1_id': 1, 'node2_id': 2, 'iface2': {'ip4': '10.90.8.10', 'ip4_mask': 24}}],
    }
    w_host = rh.access_warnings(host_def)
    assert any('eth0' in w and '真机接入会被拒' in w for w in w_host), w_host


def test_validate_segments_r9_and_endpoints(monkeypatch, client):
    """R9：不同交换机同网段拒（保存 400、部署 400）；级联同段放行、不同网段放行；导入检查不阻断"""
    from unittest.mock import MagicMock

    from fastapi import HTTPException

    import topologies

    monkeypatch.setattr('app.bridge', MagicMock())
    monkeypatch.setattr(rh, '_run', RunStub(addr4=''))
    bad = _two_switch_def(second_ip='10.90.0.20', cascade=False)
    with pytest.raises(rh.RealhostError, match='却接在另一段网络上'):
        rh.validate_segments(bad)
    assert client.post('/topologies', json={'definition': bad}).status_code == 400
    with pytest.raises(HTTPException) as caught:
        topologies.deploy_definition(bad)
    assert caught.value.status_code == 400 and '却接在另一段网络上' in caught.value.detail
    assert client.post('/topologies/import-check', json={'definition': bad}).status_code == 200

    # 级联同段 / 不同网段均放行
    rh.validate_segments(_two_switch_def(second_ip='10.90.0.20', cascade=True))
    rh.validate_segments(_two_switch_def(second_ip='10.90.1.20', cascade=False))


def test_preflight_blocks_host_network_overlap(monkeypatch):
    """接管前预检：接入网段与宿主网卡重叠 → 拒并点名接口，不碰宿主；tun1/rh1-rh1h 不算"""
    _ready(monkeypatch)
    stub = RunStub(
        addr4='2: eth0    inet 10.90.0.9/24 scope global eth0\n'
        '3: tun1    inet 10.0.11.1/24 scope global tun1\n'
        '4: rh1-rh1h    inet 10.0.11.2/24 scope global rh1-rh1h\n'
    )
    monkeypatch.setattr(rh, '_run', stub)
    bad_def = definition(
        links=[
            {
                'node1_id': 1,
                'node2_id': 2,
                'iface1': {},
                'iface2': {'ip4': '10.90.0.20', 'ip4_mask': 24},
            }
        ],
        real_hosts=[host()],
    )
    state = rh.takeover(bad_def, rh.validate_hosts(bad_def), 7)[0]
    assert state['step'] == 'preflight'
    assert '与宿主自身网络重叠（eth0 10.90.0.9/24）' in state['error']
    assert not any(
        c[0] in ('systemd-run', 'iptables') or c[:2] == ['ip', 'link'] for c in stub.calls
    )
    # tun1 / rh1-rh1h 上的 10.0.11.0/24 不算宿主网络重叠
    assert rh._host_network_conflicts('10.0.11.0/24') == []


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


# ───────────── wireguard 承载（v1 只接入不接管，2026-12-24） ─────────────


def test_validate_wireguard_allows_missing_credential():
    out = rh.validate_hosts(definition(real_hosts=[host(transport='wireguard', credential='')]))
    assert out[0]['transport'] == 'wireguard'
    assert (
        'credential' not in out[0] and 'ssh_user' not in out[0]
    )  # 零真机控制,凭据/SSH 用户一并清理


def test_validate_wireguard_keeps_declared_credential_for_r10():
    out = rh.validate_hosts(definition(real_hosts=[host(transport='wireguard')]))
    assert out[0]['credential'] == 'rh-test'  # 保留声明值，接管时给 R10 警示


def test_validate_routed_drops_transport():
    out = rh.validate_hosts(definition(real_hosts=[host(mode='routed', transport='wireguard')]))
    assert 'transport' not in out[0]


def test_validate_rejects_unknown_transport():
    with pytest.raises(rh.RealhostError, match='transport'):
        rh.validate_hosts(definition(real_hosts=[host(transport='gre')]))


def test_plan_wireguard_identity_and_slice_are_independent():
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    assert p.transport == 'wireguard' and (p.wg, p.wg_port, p.wg_index) == ('wg1', 51820, 1)
    assert (p.tunnel_net, p.tunnel_local, p.tunnel_remote) == (
        '10.250.0.0/30',
        '10.250.0.1/30',
        '10.250.0.2',
    )
    assert p.route_table == rh.ROUTE_TABLE_BASE and p.wg_slice == 0
    assert p.unit is None and p.credential is None and p.tun is None
    # 身份序号(接口/端口)与片序号(/30/路由表)互相独立:
    # 身份 #3 的真机落在池内第 6 片——wg3/51822 与 10.250.0.20/30、表 10006 互不绑定
    q = rh.plan(definition(), host(transport='wireguard', id='rh-9', name='b'), 7, 5, wg_index=3)
    assert (q.wg, q.wg_port, q.wg_index, q.wg_slice) == ('wg3', 51822, 3, 5)
    assert (q.tunnel_net, q.tunnel_remote) == ('10.250.0.20/30', '10.250.0.22')
    assert q.route_table == rh.ROUTE_TABLE_BASE + 5


def test_plan_wireguard_requires_identity():
    with pytest.raises(rh.RealhostError, match='身份序号'):
        rh.plan(definition(), host(transport='wireguard'), 7, 0)


def test_takeover_cmds_wireguard_shape():
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    p.wg_host_key = '/keys/wg-host.key'
    p.wg_client_pub = 'CLIENTPUB'
    flat = [' '.join(c) for c in rh.takeover_cmds(p)]
    assert 'ip link add wg1 type wireguard' in flat
    assert 'wg set wg1 listen-port 51820 private-key /keys/wg-host.key' in flat
    # 真机真实地址 /32 必须在 allowed-ips:wg 按"内层源地址"过滤对端流量,节点访问真机真实地址
    # 的回包源是真机地址本身,漏了会被服务端 wg 静默丢弃(2026-12-24 复检抓出)
    assert 'wg set wg1 peer CLIENTPUB allowed-ips 10.250.0.2/32,106.14.183.121/32' in flat
    assert 'ip addr replace 10.250.0.1/30 dev wg1' in flat
    # 后半段与 ssh 分支共用：FORWARD jump / veth / 链内规则 / 策略路由 / 真机地址进策略表
    assert any('-C FORWARD -j DRILL_REALHOST' in s for s in flat)
    assert any('-i wg1 -o rh7-rh1h' in s for s in flat)
    assert any(
        'ip route replace 106.14.183.121 via 10.250.0.2 dev wg1 table 10001' in s for s in flat
    )
    # 裸 ip/wg 命令形态：无 _wait_iface（ip link add 同步返回）、无 systemctl（无单元）
    assert not any('systemctl' in s for s in flat)
    assert not any('seq' in s for s in flat)


def test_takeover_cmds_wireguard_requires_keys():
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    with pytest.raises(rh.RealhostError, match='密钥'):
        rh.takeover_cmds(p)


def test_takeover_optional_covers_wireguard_add_only():
    assert rh.takeover_optional(['ip', 'link', 'add', 'wg1', 'type', 'wireguard'])
    assert not rh.takeover_optional(
        ['wg', 'set', 'wg1', 'listen-port', '51820', 'private-key', '/k']
    )


def test_teardown_cmds_wireguard_deletes_interface_not_unit():
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    flat = [' '.join(c) for c in rh.teardown_cmds(p)]
    assert 'ip link del wg1' in flat
    assert any('-i wg1 -o rh7-rh1h' in s for s in flat)
    assert 'ip route del 106.14.183.121 table 10001' in flat
    assert not any('systemctl' in s for s in flat), 'wg 接口即隧道，无 systemd 单元可停'


def test_wg_userspace_decision_kernel_module_present(monkeypatch):
    """内核模块在(探测真建成功)→ 内核态,判定不落 Plan 用户态标记。"""
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    calls = []

    def stub(cmd, timeout=120):
        calls.append(' '.join(cmd))
        return (0, '')

    monkeypatch.setattr(rh, '_run', stub)
    assert rh._wg_userspace_decision(p) is None
    assert p.wg_userspace is False
    assert any(s.startswith('ip link add probe-wg1') for s in calls), calls
    assert 'ip link del probe-wg1' in calls, '探测接口用后即清'


def test_wg_userspace_decision_falls_back_to_wireguard_go(monkeypatch):
    """探测失败 + wireguard-go 在 PATH → 回落用户态,随 Plan 持久。"""
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)

    def stub(cmd, timeout=120):
        text = cmd[2] if len(cmd) > 2 else ''
        if 'command -v' in text:
            return (0, '/usr/local/bin/wireguard-go')
        return (1, 'Operation not supported')

    monkeypatch.setattr(rh, '_run', stub)
    assert rh._wg_userspace_decision(p) is None
    assert p.wg_userspace is True
    assert p.to_dict()['wg_userspace'] is True, '随 Plan 持久(回收补杀依据)'


def test_wg_userspace_decision_requires_binary(monkeypatch):
    """探测失败且无 wireguard-go → 如实报错,不静默走内核态。"""
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)

    def stub(cmd, timeout=120):
        return (1, '')

    monkeypatch.setattr(rh, '_run', stub)
    failure = rh._wg_userspace_decision(p)
    assert failure and failure['ok'] is False and 'wireguard-go' in failure['error']


def test_takeover_cmds_wireguard_userspace_shape():
    """用户态承载:守护进程 setsid 拉起 + 等接口就绪;无内核态 add;wg 命令流与内核态一致。"""
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    p.wg_host_key = '/keys/wg-host.key'
    p.wg_client_pub = 'CLIENTPUB'
    p.wg_userspace = True
    flat = [' '.join(c) for c in rh.takeover_cmds(p)]
    assert any('setsid "$WGGO" wg1' in s and '/var/log/wireguard-go-wg1.log' in s for s in flat), (
        flat
    )
    assert any('command -v wireguard-go || echo /usr/local/bin/wireguard-go' in s for s in flat), (
        '二进制定位不依赖进程 PATH'
    )
    assert any('ip link show wg1' in s and 'seq 1 25' in s for s in flat), '等接口就绪的守门命令'
    assert any('tail -5 /var/log/wireguard-go-wg1.log' in s for s in flat), (
        '等待失败带出守护进程日志尾'
    )
    assert not any('ip link add wg1 type wireguard' in s for s in flat)
    assert 'wg set wg1 listen-port 51820 private-key /keys/wg-host.key' in flat, 'wg 命令流不变'
    assert 'ip addr replace 10.250.0.1/30 dev wg1' in flat
    assert any(
        'ip route replace 106.14.183.121 via 10.250.0.2 dev wg1 table 10001' in s for s in flat
    )


def test_teardown_cmds_wireguard_userspace_pkill_guarded():
    """用户态回收:补杀守护进程——[w] 括号防自匹配,$ 锚定防 wg1 误杀 wg12。"""
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    p.wg_userspace = True
    flat = [' '.join(c) for c in rh.teardown_cmds(p)]
    assert any('pkill -f "[w]ireguard-go wg1$"' in s for s in flat), flat
    assert 'ip link del wg1' in flat, '删接口仍在(守护进程自退的主动作,pkill 兜底)'
    kernel_flat = [
        ' '.join(c)
        for c in rh.teardown_cmds(
            rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
        )
    ]
    assert any('pkill' in s for s in kernel_flat), '内核态也带 pkill(空转容忍,命令序列统一)'


def test_ensure_wireguard_userspace_fallback_flow(monkeypatch):
    """ensure 集成:探测失败回落用户态,spawn/等接口/wg 命令逐条执行成功。"""
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/keys/wg-host.key', 'HOSTPUB'))
    monkeypatch.setattr(rh, 'wg_client_keypair', lambda address, runner=None: ('priv', 'CLIENTPUB'))
    calls = []

    def stub(cmd, timeout=120):
        flat = ' '.join(cmd)
        calls.append(flat)
        if 'probe-wg1' in flat and 'link add' in flat:
            return (1, 'Operation not supported')
        if 'command -v' in flat:
            return (0, '/usr/local/bin/wireguard-go')
        if 'ip link show wg1' in flat:
            return (0, '')
        return (0, '')

    monkeypatch.setattr(rh, '_run', stub)
    out = rh.ensure(p)
    assert out['ok'] is True, out
    assert p.wg_userspace is True
    assert any('setsid "$WGGO" wg1' in s for s in calls), calls
    assert not any('ip link add wg1 type wireguard' in s for s in calls), '回落路径不发生内核态 add'


def test_ensure_wireguard_no_module_no_binary_reports(monkeypatch):
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/keys/wg-host.key', 'HOSTPUB'))
    monkeypatch.setattr(rh, 'wg_client_keypair', lambda address, runner=None: ('priv', 'CLIENTPUB'))
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (1, ''))
    out = rh.ensure(p)
    assert out['ok'] is False and 'wireguard-go' in out['error'], out


def test_ensure_wireguard_generates_keys_and_runs_cmds(monkeypatch):
    calls = []

    def stub(cmd, timeout=120):
        calls.append(cmd)
        return 0, ''

    monkeypatch.setattr(rh, '_run', stub)
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/keys/wg-host.key', 'HOSTPUB'))
    monkeypatch.setattr(
        rh, 'wg_client_keypair', lambda address, runner=None: ('/keys/client.key', 'CLIENTPUB')
    )
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    result = rh.ensure(p)
    assert result['ok'] and result['step'] is None
    assert p.wg_client_pub == 'CLIENTPUB' and p.wg_host_key == '/keys/wg-host.key'
    assert 'wg set wg1 peer CLIENTPUB allowed-ips 10.250.0.2/32,106.14.183.121/32' in [
        ' '.join(c) for c in calls
    ]


def test_ensure_wireguard_reports_keygen_failure_without_raising(monkeypatch):
    def boom(runner=None):
        raise rh.RealhostError('wg 不可用')

    monkeypatch.setattr(rh, 'wg_host_keypair', boom)
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    result = rh.ensure(p)
    assert not result['ok'] and result['step'] == 'exception' and 'wg 不可用' in result['error']


def test_wg_identity_persisted_and_slice_avoids_ssh_slices(monkeypatch):
    import repository as repo

    repo.initialize()
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (0, ''))
    first = rh.wg_identity_for('106.14.183.121', '真机-kali')
    again = rh.wg_identity_for('106.14.183.121', '真机-kali')  # 同机复用（conf 稳定之根基）
    other = rh.wg_identity_for('106.14.183.122', '真机-b')
    assert first == again == {'wg_index': 1, 'wg_slice': 0}
    assert other == {'wg_index': 2, 'wg_slice': 1}
    # ssh 隧道已占片 2（活跃部署 tun3）、旧 wg 状态占片 0（无 wg_slice 键,按池反推）→ 第 3 台让到片 3
    monkeypatch.setattr(
        rh,
        'active_deployments',
        lambda: [
            {
                'realhost_state': [
                    {'mode': 'tunnel', 'tun': 'tun3', 'name': 'ssh-机器'},
                    {
                        'mode': 'tunnel',
                        'transport': 'wireguard',
                        'name': 'wg-旧',
                        'tunnel_net': '10.250.0.0/30',
                    },
                ]
            }
        ],
    )
    third = rh.wg_identity_for('106.14.183.123', '真机-c')
    assert third == {'wg_index': 3, 'wg_slice': 3}, 'ssh 与 wg 旧状态占的片必须让开: %s' % third
    # 宿主孤儿 wgN 设备计身份占用（片不受 wgN 编号影响）
    monkeypatch.setattr(rh, 'active_deployments', lambda: [])
    monkeypatch.setattr(
        rh, '_run', lambda cmd, timeout=120: (0, '8: wg3: <POINTOPOINT,UP> mtu 1420\n9: tun1: <>')
    )
    orphan = rh.wg_identity_for('106.14.183.124', '真机-d')
    assert orphan == {'wg_index': 4, 'wg_slice': 2}


def test_used_indexes_counts_wg_registry_and_states(monkeypatch):
    import repository as repo

    repo.initialize()
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (0, ''))
    rh.wg_identity_for('106.14.183.121', '真机-kali')  # 注册表占片 0
    with repo.transaction():
        repo.put(
            rh.WG_REGISTRY,
            rh._machine_key('106.14.183.122'),
            {
                'wg_index': 2,
                'wg_slice': 5,
                'name': 'b',
                'address': '106.14.183.122',
                'created': 'x',
            },
        )
    monkeypatch.setattr(
        rh,
        'active_deployments',
        lambda: [
            {
                'realhost_state': [
                    {'mode': 'tunnel', 'tun': 'tun2', 'name': 'ssh'},  # 片 1
                    {
                        'mode': 'tunnel',
                        'transport': 'wireguard',
                        'wg_slice': 7,
                        'name': 'wg',
                    },  # 片 7
                ]
            }
        ],
    )
    used = rh.used_indexes()
    assert used == {0, 1, 5, 7}, 'ssh tun 编号 / wg 注册表片 / 活跃 wg 片全部入账: %s' % used
    assert rh.next_index(used) == 2


def test_wg_host_keypair_runner_injected_and_idempotent(monkeypatch, tmp_path):
    import realhost as _rh

    monkeypatch.setattr(_rh, 'key_dir', lambda: tmp_path)
    runs = []

    def fake_run(cmd, timeout=120):
        runs.append(cmd)
        (tmp_path / 'wg-host.key').write_text('PRIV\n')
        (tmp_path / 'wg-host.pub').write_text('HOSTPUB\n')
        return 0, ''

    priv, pub = _rh.wg_host_keypair(runner=fake_run)
    assert priv.endswith('wg-host.key') and pub == 'HOSTPUB' and len(runs) == 1
    assert (tmp_path / 'wg-host.key').stat().st_mode & 0o777 == 0o600
    _rh.wg_host_keypair(runner=fake_run)  # 已存在不再生成
    assert len(runs) == 1


def test_wg_client_keypair_rejects_bad_identity(monkeypatch, tmp_path):
    monkeypatch.setattr(rh, 'key_dir', lambda: tmp_path)
    with pytest.raises(rh.RealhostError, match='识别键'):
        rh.wg_client_keypair('bad;address;here')


def test_wg_handshake_age_parses_and_tolerates_failure(monkeypatch):
    import time

    now = int(time.time())
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (0, f'pub-x \t {now - 42}'))
    assert rh._wg_handshake_age('wg1') == 42
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (7, 'unable'))
    assert rh._wg_handshake_age('wg1') is None


def test_wireguard_conf_content(monkeypatch, tmp_path):
    monkeypatch.setattr(rh, 'key_dir', lambda: tmp_path)
    (tmp_path / 'wg-106.14.183.121.client.key').write_text('CLIENTPRIV\n')
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/k', 'HOSTPUB'))
    monkeypatch.setattr(
        rh,
        '_run',
        lambda cmd, timeout=120: (
            (0, '106.14.183.121 dev eth0 src 10.0.0.8 uid 0')
            if cmd[:3] == ['ip', 'route', 'get']
            else (0, '')
        ),
    )
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    conf = rh.wireguard_conf(p)
    assert 'PrivateKey = CLIENTPRIV' in conf  # 私钥只在下发时从文件读出，不进 Plan
    assert 'Address = 10.250.0.2/30' in conf and 'MTU = 1420' in conf
    assert 'PublicKey = HOSTPUB' in conf and 'Endpoint = 10.0.0.8:51820' in conf
    assert 'AllowedIPs = 10.250.0.0/30, 10.0.11.0/24' in conf  # 严格 = 隧道 /30 + 转发网段，禁超网
    assert 'PersistentKeepalive = 25' in conf


def test_wireguard_conf_requires_client_key(monkeypatch, tmp_path):
    monkeypatch.setattr(rh, 'key_dir', lambda: tmp_path)
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    with pytest.raises(rh.RealhostError, match='密钥不存在'):
        rh.wireguard_conf(p)


def test_wireguard_conf_requires_endpoint_src(monkeypatch, tmp_path):
    monkeypatch.setattr(rh, 'key_dir', lambda: tmp_path)
    (tmp_path / 'wg-106.14.183.121.client.key').write_text('CLIENTPRIV\n')
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/k', 'HOSTPUB'))
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (0, ''))
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    with pytest.raises(rh.RealhostError, match='src'):
        rh.wireguard_conf(p)


def test_preflight_wireguard_skips_remote_probe(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError('wireguard 真机零真机控制，不应发起 SSH 探测')

    monkeypatch.setattr(rh, 'probe_remote', boom)
    monkeypatch.setattr(rh, 'remote_conflicts', boom)
    monkeypatch.setattr(rh, 'machine_holders', lambda *a, **k: [])
    monkeypatch.setattr(rh, 'subnet_holders', lambda *a, **k: [])
    monkeypatch.setattr(rh, '_host_network_conflicts', lambda *a, **k: [])
    monkeypatch.setattr(rh, 'host_route_conflict', lambda *a, **k: {'level': None})
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    failed, warnings = rh.preflight(p, 7)
    assert failed is None and warnings == []


def test_wireguard_conf_download_endpoint_audits_and_404s(client, monkeypatch, tmp_path):
    import platform_db
    import repository as repo

    monkeypatch.setattr(rh, 'key_dir', lambda: tmp_path)
    (tmp_path / 'wg-106.14.183.121.client.key').write_text('CLIENTPRIV\n')
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/k', 'HOSTPUB'))
    monkeypatch.setattr(
        rh, '_run', lambda cmd, timeout=120: (0, '106.14.183.121 dev eth0 src 10.0.0.8')
    )
    audited = []
    monkeypatch.setattr(platform_db, 'write_audit', lambda action, **kw: audited.append(action))
    p = rh.plan(definition(), host(transport='wireguard', name='win7'), 7, 0, wg_index=1)
    repo.put(
        'deployments',
        'dep-wg',
        {'status': 'running', 'realhost_state': [{**p.to_dict(), 'ok': True}]},
    )
    r = client.get('/deployments/dep-wg/realhosts/win7/wireguard-conf')
    assert r.status_code == 200
    data = r.json()['data']
    assert data['filename'] == 'win7-wg1.conf' and 'CLIENTPRIV' in data['conf']
    assert 'realhost.wireguard_conf.download' in audited, 'conf 含私钥材料，下载必须留痕'
    assert client.get('/deployments/dep-wg/realhosts/none/wireguard-conf').status_code == 404
    assert client.get('/deployments/nope/realhosts/win7/wireguard-conf').status_code == 404


def test_wireguard_conf_filename_ascii_for_chinese_name(client, monkeypatch, tmp_path):
    """Win WireGuard 客户端拿 conf 文件名(去 .conf)当隧道名,不支持非 ASCII——
    中文名里的非 ASCII 折叠为 '-',纯中文折叠为空则退回真机地址(身份键,天然 ASCII)。"""
    import platform_db
    import repository as repo

    monkeypatch.setattr(rh, 'key_dir', lambda: tmp_path)
    (tmp_path / 'wg-106.14.183.121.client.key').write_text('CLIENTPRIV\n')
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/k', 'HOSTPUB'))
    monkeypatch.setattr(
        rh, '_run', lambda cmd, timeout=120: (0, '106.14.183.121 dev eth0 src 10.0.0.8')
    )
    monkeypatch.setattr(platform_db, 'write_audit', lambda action, **kw: None)

    def conf_for(name):
        p = rh.plan(definition(), host(transport='wireguard', name=name), 7, 0, wg_index=1)
        repo.put(
            'deployments',
            'dep-wg',
            {'status': 'running', 'realhost_state': [{**p.to_dict(), 'ok': True}]},
        )
        return client.get(f'/deployments/dep-wg/realhosts/{name}/wireguard-conf').json()['data'][
            'filename'
        ]

    assert conf_for('财务室-win7') == 'win7-wg1.conf', '中文段折叠为 - 且首尾去 -'
    assert conf_for('财务室') == '106.14.183.121-wg1.conf', '纯中文名退回真机地址'
    assert conf_for('win7') == 'win7-wg1.conf', 'ASCII 名称原样保留'


def test_wg_identity_extra_used_forces_slice_skip(monkeypatch):
    import repository as repo

    repo.initialize()
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (0, ''))
    ident = rh.wg_identity_for('106.14.183.130', '真机-x', extra_used={0, 3})
    assert ident['wg_slice'] == 1, '本批已占片 0/3 须让开: %s' % ident


def test_takeover_locked_mixed_batch_slices_do_not_collide(monkeypatch):
    """同一部署里 ssh 与 wireguard 混布:两种次序都不得同片(2026-12-24 三轮复检)。"""
    import repository as repo

    repo.initialize()
    monkeypatch.setattr(rh, '_run', lambda cmd, timeout=120: (0, ''))
    monkeypatch.setattr(rh, 'preflight', lambda p, sid=None: (None, []))
    monkeypatch.setattr(rh, 'ensure', lambda p: {'ok': True, 'step': None, 'error': None})
    monkeypatch.setattr(
        rh, 'push_node_config', lambda *a, **k: {'node_neighbors': [], 'return_routes': []}
    )
    monkeypatch.setattr(rh, '_iface_mac', lambda name: 'aa:bb:cc:dd:ee:ff')
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/k', 'HOSTPUB'))
    monkeypatch.setattr(rh, 'wg_client_keypair', lambda address, runner=None: ('/ck', 'CLIENTPUB'))

    # ssh 在前、wg 在后
    states = rh._takeover_locked(
        definition(), [host(), host(id='rh-2', name='真机-wg', transport='wireguard')], 9
    )
    ssh_p, wg_p = rh._state_to_plan(states[0]), rh._state_to_plan(states[1])
    assert (ssh_p.tunnel_net, wg_p.tunnel_net) == ('10.250.0.0/30', '10.250.0.4/30'), (
        'ssh 在前占片 0,wg 须让到片 1: %s / %s' % (ssh_p.tunnel_net, wg_p.tunnel_net)
    )
    assert ssh_p.route_table != wg_p.route_table

    # 反序:wg 在前、ssh 在后(各机独立地址——身份按地址持久,同地址会被识别为同一台)
    states2 = rh._takeover_locked(
        definition(),
        [
            host(id='rh-3', name='真机-wg2', transport='wireguard', address='203.0.114.5'),
            host(id='rh-4', name='真机-ssh2', address='203.0.114.6'),
        ],
        10,
    )
    wg2_p, ssh2_p = rh._state_to_plan(states2[0]), rh._state_to_plan(states2[1])
    assert wg2_p.tunnel_net == '10.250.0.0/30' and ssh2_p.tunnel_net == '10.250.0.8/30', (
        'wg2 让开注册表里批 1 的片 1 取片 0,ssh 须取片 2: %s / %s'
        % (wg2_p.tunnel_net, ssh2_p.tunnel_net)
    )
    assert wg2_p.route_table != ssh2_p.route_table


# ───────────── 真机一键体检（2026-12-30,工作计划第一阶段项 5） ─────────────


def _wg_checkup_plan():
    p = rh.plan(definition(), host(transport='wireguard'), 7, 0, wg_index=1)
    p.wg_userspace = True
    p.forward_ip = '10.0.2.1'
    p.forward_mac = 'aa:bb:cc:dd:ee:ff'
    p.node_routes = ['10.0.2.0/24']
    return p


def _healthy_run(monkeypatch):
    """健康宿主的 _run 打桩:按命令子串返回;返回 (calls) 供只读断言。"""
    import time as _time

    table = [
        ('FORWARD', (0, '1')),
        ('DRILL_REALHOST', (0, '3')),
        ('ip link show', (0, 'wg1')),
        ('latest-handshakes', (0, 'wg1\t%d' % int(_time.time()))),
        ('pgrep', (0, '1234')),
        ('ip rule show', (0, '1')),
        ('ip route show table', (0, '1')),
        ('ping', (0, 'ok')),
    ]
    calls = []

    def fake(cmd, timeout=120):
        text = ' '.join(cmd) if isinstance(cmd, list) else str(cmd)
        calls.append(text)
        for key, val in table:
            if key in text:
                return val
        return (0, '')

    monkeypatch.setattr(rh, '_run', fake)
    return calls


def _node_ok(nid, command):
    if 'neigh' in command:
        return 0, '10.0.2.1 dev eth0 lladdr aa:bb:cc:dd:ee:ff PERMANENT'
    if 'ping' in command:
        return 0, 'ok'
    return 0, 'default via 10.0.2.1 dev eth0\n10.0.2.0/24 dev eth0'


def _items(report, key):
    return {i['label']: i for g in report['groups'] if g['key'] == key for i in g['items']}


def test_checkup_wireguard_healthy(monkeypatch):
    calls = _healthy_run(monkeypatch)
    report = rh.checkup(_wg_checkup_plan(), node_command=_node_ok, neighbors=[{'node_id': 3}])
    assert report['ok'] is True and report['failed'] == []
    tunnel = _items(report, 'tunnel')
    assert (
        tunnel['接口在位']['ok'] is True and '握手新鲜度' in tunnel and '用户态承载进程' in tunnel
    )
    assert tunnel['握手新鲜度']['value'].endswith('秒前')
    node = _items(report, 'node')
    assert node['宿主 → 真机连通']['ok'] is True
    assert node['节点 3 网关邻居项']['ok'] is True and node['节点 3 回程路由']['ok'] is True
    assert node['节点 3 → 真机连通']['ok'] is True


def test_checkup_wireguard_stale_handshake_is_warning_not_failure(monkeypatch):
    import time as _time

    # 握手 400 秒 → 警告(ok=None)不计失败
    table_time = int(_time.time()) - 400

    def fake(cmd, timeout=120):
        text = ' '.join(cmd) if isinstance(cmd, list) else str(cmd)
        if 'latest-handshakes' in text:
            return 0, 'wg1\t%d' % table_time
        if 'ip link show' in text:
            return 0, 'wg1'
        if 'wireguard-go' in text:
            return 0, '1234'
        if 'FORWARD' in text:
            return 0, '1'
        if 'DRILL_REALHOST' in text:
            return 0, '3'
        if 'ip rule show' in text:
            return 0, '1'
        if 'ip route show table' in text:
            return 0, '1'
        if 'ping' in text:
            return 0, 'ok'
        return 0, '0'

    monkeypatch.setattr(rh, '_run', fake)
    report = rh.checkup(_wg_checkup_plan())
    stale = _items(report, 'tunnel')['握手新鲜度']
    assert stale['ok'] is None and '偏旧' in stale['value']
    assert report['ok'] is True, '警告项不计失败'


def test_checkup_wireguard_dead_reports_failures_with_hint(monkeypatch):
    def dead(cmd, timeout=120):
        text = ' '.join(cmd) if isinstance(cmd, list) else str(cmd)
        if 'ping' in text:
            return 1, ''
        return 1, ''

    monkeypatch.setattr(rh, '_run', dead)
    report = rh.checkup(_wg_checkup_plan(), node_command=_node_ok, neighbors=[{'node_id': 3}])
    assert report['ok'] is False and report['failed']
    for label in ('接口在位', '握手新鲜度', '用户态承载进程'):
        assert label in report['failed']
    for label in report['failed']:
        pass
    hinted = [i for g in report['groups'] for i in g['items'] if i.get('hint')]
    assert hinted, '失败项须带白话建议'


def test_checkup_ssh_unit(monkeypatch):
    def fake(active):
        def run(cmd, timeout=120):
            text = ' '.join(cmd) if isinstance(cmd, list) else str(cmd)
            if 'is-active' in text:
                return 0, 'active' if active else 'inactive'
            if 'ip link show' in text:
                return 0, 'tun1'
            if 'FORWARD' in text:
                return 0, '1'
            if 'DRILL_REALHOST' in text:
                return 0, '3'
            if 'ip rule show' in text or 'ip route show table' in text:
                return 0, '1'
            if 'ping' in text:
                return 0, 'ok'
            return 0, '0'

        return run

    p = rh.plan(definition(), host(), 7, 0)  # ssh 隧道
    monkeypatch.setattr(rh, '_run', fake(True))
    report = rh.checkup(p)
    assert _items(report, 'tunnel')['隧道单元']['ok'] is True
    monkeypatch.setattr(rh, '_run', fake(False))
    report = rh.checkup(p)
    assert _items(report, 'tunnel')['隧道单元']['ok'] is False
    assert '隧道单元' in report['failed']


def test_checkup_chain_missing_fails(monkeypatch):
    def fake(cmd, timeout=120):
        text = ' '.join(cmd) if isinstance(cmd, list) else str(cmd)
        if 'FORWARD' in text:
            return 0, '0'
        if 'DRILL_REALHOST' in text:
            return 0, '0'
        if 'ip link show' in text:
            return 0, 'wg1'
        return 0, '0'

    monkeypatch.setattr(rh, '_run', fake)
    report = rh.checkup(_wg_checkup_plan())
    assert 'DRILL_REALHOST 链' in report['failed'] and 'FORWARD 跳转' in report['failed']


def test_checkup_node_side_mac_and_route_mismatch(monkeypatch):
    _healthy_run(monkeypatch)

    def nc(nid, command):
        if 'neigh' in command:
            return (
                0,
                '10.0.2.1 dev eth0 lladdr ff:ee:dd:cc:bb:aa REACHABLE',
            )  # MAC 不对且非 PERMANENT
        if 'ping' in command:
            return 0, 'ok'
        return 0, 'default via 10.0.2.1 dev eth0'  # 缺 10.0.2.0/24 回程路由

    report = rh.checkup(_wg_checkup_plan(), node_command=nc, neighbors=[{'node_id': 3}])
    node = _items(report, 'node')
    assert node['节点 3 网关邻居项']['ok'] is False
    assert node['节点 3 回程路由']['ok'] is False
    assert node['节点 3 → 真机连通']['ok'] is True
    assert report['ok'] is False


def test_checkup_node_command_exception_does_not_crash(monkeypatch):
    _healthy_run(monkeypatch)

    def boom(nid, command):
        raise RuntimeError('节点不可达')

    report = rh.checkup(_wg_checkup_plan(), node_command=boom, neighbors=[{'node_id': 3}])
    node = _items(report, 'node')
    assert node['节点 3 网关邻居项']['ok'] is False
    assert (
        'RuntimeError' in node['节点 3 网关邻居项']['value'] or node['节点 3 网关邻居项']['value']
    )


def test_checkup_without_channel_or_neighbors_is_warning(monkeypatch):
    calls = _healthy_run(monkeypatch)
    report = rh.checkup(_wg_checkup_plan(), node_command=_node_ok)  # 旧部署无 node_neighbors
    node = _items(report, 'node')
    assert node['节点侧体检']['ok'] is None and '重新部署' in node['节点侧体检']['hint']
    assert node['宿主 → 真机连通']['ok'] is True
    assert report['ok'] is True
    report = rh.checkup(_wg_checkup_plan())  # 连节点命令通道都没有(非会话面板发起)——同样只警告
    assert _items(report, 'node')['节点侧体检']['ok'] is None
    assert report['ok'] is True


def test_checkup_is_readonly(monkeypatch):
    calls = _healthy_run(monkeypatch)
    node_cmds = []
    report = rh.checkup(
        _wg_checkup_plan(),
        node_command=lambda nid, c: (node_cmds.append(c) or (0, 'ok')) or (0, 'ok'),
        neighbors=[{'node_id': 3}],
    )
    forbidden = (
        ' replace ',
        ' -I ',
        ' -D ',
        ' -N ',
        ' -F ',
        'netns',
        ' del ',
        'flush',
        'systemctl start',
        'systemctl restart',
        'sysctl -w',
        'link add',
        'link del',
    )
    for text in calls + node_cmds:
        assert not any(pat in text for pat in forbidden), '体检出现改状态命令: ' + text


def test_realhost_checkup_endpoint_audits_and_404s(client, mock_bridge, monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    import platform_db
    import repository as repo

    calls = _healthy_run(monkeypatch)
    monkeypatch.setattr(rh, 'key_dir', lambda: tmp_path)
    (tmp_path / 'wg-106.14.183.121.client.key').write_text('CLIENTPRIV\n')
    monkeypatch.setattr(rh, 'wg_host_keypair', lambda runner=None: ('/k', 'HOSTPUB'))
    audited = []
    monkeypatch.setattr(platform_db, 'write_audit', lambda action, **kw: audited.append(action))
    p = rh.plan(definition(), host(transport='wireguard', name='win7'), 7, 0, wg_index=1)
    p.wg_userspace = True
    state = {**p.to_dict(), 'ok': True, 'node_neighbors': [{'node_id': 3}]}
    repo.put('deployments', 'dep-ck', {'status': 'running', 'realhost_state': [state]})
    mock_bridge.node_command = MagicMock(return_value=(0, 'ok'))
    monkeypatch.setattr(
        rh,
        '_node_exec',
        lambda nc, nid, cmd: (
            (0, 'PERMANENT')
            if 'neigh' in cmd
            else (0, 'ok')
            if 'ping' in cmd
            else (0, '10.250.0.0/30 via 10.0.11.1\n106.14.183.121/32 via 10.250.0.1')
        ),
    )

    r = client.post('/deployments/dep-ck/realhosts/win7/checkup')
    assert r.status_code == 200, r.text
    data = r.json()['data']
    assert data['name'] == 'win7' and data['ok'] is True and len(data['groups']) == 4
    assert 'realhost.checkup' in audited, '体检必须审计留痕'

    # 非活跃部署 404
    repo.put('deployments', 'dep-ck2', {'status': 'deploying', 'realhost_state': [dict(state)]})
    assert client.post('/deployments/dep-ck2/realhosts/win7/checkup').status_code == 404
    # 名字不存在 404
    assert client.post('/deployments/dep-ck/realhosts/none/checkup').status_code == 404
    # 部署不存在 404
    assert client.post('/deployments/nope/realhosts/win7/checkup').status_code == 404
