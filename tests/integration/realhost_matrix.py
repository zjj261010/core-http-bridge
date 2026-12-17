"""真机接入——多角度运行态实测（真实接管真机 106.14.183.121，隧道模式）。每个角度一个子命令，用完即清；
结果累积在持久目录（环境变量 RH_RESULTS 可改，默认 ~/.local/share/core-http-bridge/acceptance/realhost-matrix-results.json）。

用法：/opt/core/venv/bin/python tests/integration/realhost_matrix.py <角度>   （summary 汇总；cleanup 兜底清理本脚本建的对象）
可用角度见文末 ANGLES。注意 multihost / concurrent 两个角度是第五轮（同一台真机不得跨会话 / 同想定不得重复写）之前的写法，
现在按设计会被拒，不再作为验收入口；第五/六轮的实测入口是 realhost_round6.py。
写法：f-string 花括号里只放变量（本机 Python 3.10 的 f-string 对"非 ASCII + 花括号内全角字符"会误报）。
"""

import json
import os
import pathlib
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import realhost_e2e_lib as lib

BASE = lib.BASE
IMG = 'target-attacker-kali:v1'
SSH = (
    'ssh -i /opt/artifacts/core-drill/realhost-keys/rh-kali-106 -o StrictHostKeyChecking=no '
    '-o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 root@106.14.183.121 '
)
RESULT_FILE = os.environ.get(
    'RH_RESULTS',
    str(
        pathlib.Path.home()
        / '.local/share/core-http-bridge/acceptance/realhost-matrix-results.json'
    ),
)
TOPOS, SIDS = [], []
ROWS = []


# ───────────── 基础工具 ─────────────


def sh(cmd):
    return lib.sh(cmd)


def count(cmd):
    return lib.count(cmd)


def node(sid, nid, cmd):
    return lib.node(sid, nid, cmd)


def ping(sid, nid, target, rounds=5):
    return lib.ping(sid, nid, target, rounds)


def real(cmd):
    """在真机上执行一条命令（取证/探测用）。"""
    return sh(SSH + shlex.quote(cmd))


def record(level, label, evidence=''):
    ROWS.append({'level': level, 'label': label, 'evidence': str(evidence)[:300]})
    tail = ('  —— ' + str(evidence)[:200]) if evidence != '' else ''
    print('  [%s] %s%s' % (level, label, tail))


def expect(cond, label, evidence=''):
    record('通过' if cond else '失败', label, evidence)


def note(label, evidence=''):
    record('观察', label, evidence)


def http(method, path, body=None):
    """→ (状态码, JSON 或 None)；4xx/5xx 不抛异常。"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, headers={'Content-Type': 'application/json'}, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read())
        except Exception:
            return error.code, None


# ───────────── 想定构件 ─────────────


def sw(nid, kind='switch'):
    return {'id': nid, 'name': 'sw%d' % nid, 'type': kind, 'position': {'x': 300 * nid, 'y': 200}}


def dk(nid, name):
    return {
        'id': nid,
        'name': name,
        'type': 'docker',
        'model': 'target',
        'image': IMG,
        'position': {'x': 100, 'y': 120 * nid},
    }


def nat(nid, name):
    return {
        'id': nid,
        'name': name,
        'type': 'host',
        'model': 'host',
        'services': [],
        'position': {'x': 100, 'y': 120 * nid},
    }


def lk(switch, switch_iface, peer, peer_iface, ip):
    return {
        'node1_id': switch,
        'node2_id': peer,
        'iface1': {'id': switch_iface},
        'iface2': dict(peer_iface, ip4=ip, ip4_mask=24),
    }


def host(hid='rh-1', name='真机', attach=1, **extra):
    base = {
        'id': hid,
        'name': name,
        'attach_node': attach,
        'address': '106.14.183.121',
        'mode': 'tunnel',
        'credential': 'rh-kali-106',
        'x': 700,
        'y': 200,
    }
    base.update(extra)
    return base


def create(name, nodes, links, hosts):
    code, body = http(
        'POST',
        '/topologies',
        {
            'definition': {
                'schema_version': 2,
                'name': name,
                'nodes': nodes,
                'links': links,
                'real_hosts': hosts,
            }
        },
    )
    assert code == 201, '建临时想定失败 %s %s' % (code, body)
    TOPOS.append(body['data']['topology_id'])
    return body['data']['topology_id']


def deploy(topo_id):
    code, body = http('GET', '/topologies/' + topo_id)
    assert code == 200, body
    started = time.time()
    code, body = http(
        'POST',
        '/topologies/' + topo_id + '/deploy',
        {'revision': body['data']['revision'], 'start': True},
    )
    assert code == 201, '部署失败 %s %s' % (code, body)
    data = body['data']
    sid = data['core_sid']
    assert lib.wait_runtime(sid), '会话未到 RUNTIME'
    SIDS.append(sid)
    # docker 节点启动后名字会换成运行名（chb-…-N）：按部署定义里的显示名建"名字 → 节点号"
    defined = (data.get('source') or {}).get('nodes') or []
    nodes = {n.get('display_name') or n['name']: n['id'] for n in defined}
    if not nodes:
        nodes = {n['name']: n['id'] for n in http('GET', '/api/sessions/%d' % sid)[1]['nodes']}
    return {
        'sid': sid,
        'dep': data['deployment_id'],
        'nodes': nodes,
        'secs': round(time.time() - started, 1),
    }


def states(dep):
    return http('GET', '/deployments/' + dep + '/realhosts')[1]['data']


def running_deployment(sid):
    """会话当前的 running 部署记录（停止后再启动会签发新记录，旧记录标 superseded）。"""
    rows = [
        d
        for d in http('GET', '/deployments')[1]['data']
        if d.get('core_sid') == sid and d['status'] == 'running'
    ]
    return rows[0] if rows else None


def gw(state):
    return state['forward_ip'].split('/')[0]


def neigh(sid, nid, gateway):
    return node(sid, nid, 'ip -4 neigh show ' + gateway)[1]


def routes(sid, nid):
    return node(sid, nid, 'ip -4 route show')[1]


def delete(sid):
    http('DELETE', '/api/sessions/%d' % sid)
    for _ in range(15):
        if not count("ip -o link show | grep -cE '^[0-9]+: rh[0-9]'"):
            break
        time.sleep(1)
    time.sleep(1)


def drop_topos():
    for topo_id in TOPOS:
        code, _ = http('DELETE', '/topologies/' + topo_id)
        if code not in (200, 404):
            print('  (临时想定 %s 删除返回 %s)' % (topo_id[-8:], code))


def leftover():
    return {
        '隧道单元': count("systemctl list-units 'drill-rh-*' --all --no-legend | wc -l"),
        '网关veth': count("ip -o link show | grep -cE '^[0-9]+: rh[0-9]'"),
        'tun': count("ip -o link show | grep -cE '^[0-9]+: tun[0-9]+:'"),
        '策略规则': count("ip rule show | grep -c 'lookup 1000'"),
        '链内规则': count("iptables -w -S DRILL_REALHOST 2>/dev/null | grep -vc '^-N DRILL'"),
        'FORWARD跳转': count('iptables -w -S FORWARD 2>/dev/null | grep -c DRILL_REALHOST'),
        '隧道脚本': count('ls /tmp/drill-rh-*.sh 2>/dev/null | wc -l'),
    }


def expect_clean(label):
    left = leftover()
    expect(not any(left.values()), label + '：宿主无残留', json.dumps(left, ensure_ascii=False))


def rule_counts():
    return (
        count("iptables -w -S DRILL_REALHOST 2>/dev/null | grep -vc '^-N DRILL'"),
        count("ip rule show | grep -c 'lookup 1000'"),
        count('ip route show table 10001 2>/dev/null | grep -c 106.14'),
    )


def expect_fixed(ctx, state, name, rounds=20, target=None):
    """节点侧三项：永久网关记录、回程路由、经网关访问目标地址。"""
    sid, nid = ctx['sid'], ctx['nodes'][name]
    gateway = gw(state)
    target = target or state['tunnel_remote'] or state['address']
    entry = neigh(sid, nid, gateway)
    expect(
        'PERMANENT' in entry and state.get('forward_mac') in entry,
        '%s：网关记录 PERMANENT 且 MAC 正确' % name,
        entry,
    )
    shown = routes(sid, nid)
    expect(
        all(route.replace('/32', '') in shown for route in state['node_routes']),
        '%s：回程路由在位' % name,
        shown.replace('\n', ' ; ')[:150],
    )
    ok, lost = ping(sid, nid, target, rounds)
    expect(ok == rounds, '%s：%s ping %d/%d' % (name, target, ok, rounds))


def banner(sid, nid, target, port=22):
    command = "timeout 5 bash -c 'exec 3<>/dev/tcp/%s/%s; head -n1 <&3'" % (target, port)
    return node(sid, nid, command)[1]


def real_to_node(ip, rounds=3):
    return real('ping -c %d -W 2 %s' % (rounds, ip)).count(' bytes from')


# ───────────── A 保存时校验 ─────────────


def angle_validate():
    print('\n【A 保存时校验（不部署）】')
    total_before = len(http('GET', '/topologies')[1]['data'])
    plain = lk(1, 0, 2, {'id': 0}, '10.90.0.3')

    def attempt(label, hosts, links=None, keyword=None, nodes=None, accept=False):
        code, body = http(
            'POST',
            '/topologies',
            {
                'definition': {
                    'schema_version': 2,
                    'name': 'mx-validate',
                    'nodes': nodes or [sw(1), dk(2, 'kali')],
                    'links': links or [plain],
                    'real_hosts': hosts,
                }
            },
        )
        detail = body.get('detail') if isinstance(body, dict) else None
        if code == 201:
            http('DELETE', '/topologies/' + body['data']['topology_id'])
        if accept:
            expect(code == 201, label, 'HTTP %s' % code)
        elif keyword is None:
            note(label, 'HTTP %s%s' % (code, ('：' + str(detail)[:70]) if detail else '（被接受）'))
        else:
            expect(
                code == 400 and keyword in str(detail),
                label,
                'HTTP %s：%s' % (code, str(detail)[:80]),
            )

    attempt('R1 真机地址落在链路网段 → 拒存', [host(address='10.90.0.9')], keyword='重叠')
    attempt(
        'R2 仿真编址占用隧道池 → 拒存',
        [host()],
        links=[lk(1, 0, 2, {'id': 0}, '10.250.1.5')],
        keyword='隧道地址池',
    )
    attempt(
        'R3 手填网段与链路网段不一致 → 拒存',
        [host(forward_subnet='10.0.99.0/24')],
        keyword='不一致',
    )
    attempt('接入点是主机节点 → 拒存', [host(attach=2)], keyword='交换机或集线器')
    attempt('接入点不存在 → 拒存', [host(attach=99)], keyword='不存在')
    attempt('真机 ID 重复 → 拒存', [host(), host(name='第二台')], keyword='重复')
    attempt('隧道模式缺凭据名 → 拒存', [host(credential='')], keyword='凭据名')
    attempt('地址含 shell 元字符 → 拒存', [host(address='10.0.0.1;reboot')], keyword='无效')
    attempt('地址为空 → 拒存', [host(address='')], keyword='无效')
    attempt('forward_subnet 无掩码 → 拒存', [host(forward_subnet='10.90.0.0')], keyword='须带掩码')
    attempt('mode 非法 → 拒存', [host(mode='gre')], keyword='mode')
    print('  —— 以下为观察项：这些地址目前是否被接受 ——')
    for address in ('127.0.0.1', '0.0.0.0', '224.0.0.1', 'fd00::1'):
        attempt('特殊地址 %s' % address, [host(address=address)])
    attempt('接入点为集线器 → 接受', [host()], nodes=[sw(1, 'hub'), dk(2, 'kali')], accept=True)
    total_after = len(http('GET', '/topologies')[1]['data'])
    expect(
        total_before == total_after, '被拒存的想定不留记录', '%d → %d' % (total_before, total_after)
    )


# ───────────── B 规划层纯函数 ─────────────

PLAN_CODE = r"""
import json, sys
sys.path.insert(0, os.environ.get('REPO', '/opt/core-http-bridge'))
import realhost as rh
NODES = [{'id': 1, 'name': 'sw', 'type': 'switch'}, {'id': 2, 'name': 'n', 'type': 'docker'},
         {'id': 3, 'name': 'sw2', 'type': 'switch'}, {'id': 4, 'name': 'n2', 'type': 'docker'}]
L1 = {'node1_id': 1, 'node2_id': 2, 'iface1': {}, 'iface2': {'ip4': '10.90.0.3', 'ip4_mask': 24}}
L2 = {'node1_id': 3, 'node2_id': 4, 'iface1': {}, 'iface2': {'ip4': '10.0.11.20', 'ip4_mask': 24}}
LR = {'node1_id': 1, 'node2_id': 2, 'iface1': {}, 'iface2': {'ip4': '10.90.0.1', 'ip4_mask': 24}}
def d(links):
    return {'schema_version': 2, 'name': 't', 'nodes': NODES, 'links': links}
A = dict(id='rh-1', name='A', attach_node=1, address='106.14.183.121', mode='tunnel', credential='c')
B = dict(id='rh-2', name='B', attach_node=1, address='106.14.183.121', mode='tunnel', credential='c')
out = {}
def build(definition, hosts):
    return [rh.plan(definition, h, 7, i) for i, h in enumerate(rh.validate_hosts(dict(definition, real_hosts=hosts)))]
same = build(d([L1]), [A, B])
out['same_switch'] = [p.forward_ip for p in same]
apart = build(d([L1, L2]), [A, dict(B, attach_node=3)])
out['apart'] = [(p.forward_ip, p.tun, p.route_table) for p in apart]
avoid = build(d([LR]), [A])
out['avoid'] = avoid[0].forward_ip
try:
    v6 = build(d([L1]), [dict(A, address='fd00::1')])[0]
    out['v6'] = rh.return_route_cmds(v6)
except rh.RealhostError as error:
    out['v6'] = 'rejected: ' + str(error)[:60]
out['special'] = {}
for address in ('127.0.0.1', '0.0.0.0', '224.0.0.1', '255.255.255.255'):
    try:
        build(d([L1]), [dict(A, address=address)])
        out['special'][address] = 'accepted'
    except rh.RealhostError as error:
        out['special'][address] = 'rejected: ' + str(error)[:40]
print(json.dumps(out, ensure_ascii=False))
"""


def angle_planning():
    print('\n【B 规划层纯函数（不部署）】')
    out = json.loads(
        subprocess.run(
            ['/opt/core/venv/bin/python3', '-c', PLAN_CODE],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    same = out['same_switch']
    expect(len(set(same)) == len(same), '两台真机接同一台交换机：网关地址不撞车', same)
    apart = out['apart']
    expect(
        apart[0][0] != apart[1][0] and apart[0][1] != apart[1][1] and apart[0][2] != apart[1][2],
        '两台真机接不同交换机：网关地址、隧道、策略表各不相同',
        apart,
    )
    expect(out['avoid'] == '10.90.0.2/24', '.1 被路由器占用时网关自动避让', out['avoid'])
    expect(
        not any(':' in c.split(' via ')[0] for c in out['v6'])
        if isinstance(out['v6'], list)
        else True,
        'IPv6 真机地址：生成的节点路由命令有效',
        out['v6'],
    )
    note('特殊地址在规划层的接受情况', json.dumps(out['special'], ensure_ascii=False))


# ───────────── C 集线器接入 ─────────────


def angle_hub():
    print('\n【C 接入点为集线器】')
    topo_id = create(
        'mx-hub', [sw(1, 'hub'), dk(2, 'kali')], [lk(1, 0, 2, {'id': 0}, '10.90.0.3')], [host()]
    )
    expect(True, '集线器作为接入点：想定保存通过')
    ctx = deploy(topo_id)
    state = states(ctx['dep'])[0]
    expect(
        state['ok'] and state['reachable'] and state['bridge'].startswith('b.1.'),
        '接管成功且挂在集线器的会话桥上',
        'bridge=%s 耗时=%ss' % (state['bridge'], ctx['secs']),
    )
    expect_fixed(ctx, state, 'kali')
    expect(real_to_node('10.90.0.3') == 3, '真机 → 节点 3/3')
    delete(ctx['sid'])
    expect_clean('集线器部署回收')


# ───────────── D 接入网段多节点 + 业务面 + 暴露面 ─────────────


def angle_multinode():
    print('\n【D 接入网段多节点 + 业务面 + 暴露面】')
    nodes = [sw(1), dk(2, 'kali'), nat(3, 'n1'), nat(4, 'n2')]
    links = [
        lk(1, 0, 2, {'id': 0}, '10.90.0.3'),
        lk(1, 1, 3, {'id': 0}, '10.90.0.4'),
        lk(1, 2, 4, {'id': 0}, '10.90.0.5'),
    ]
    topo_id = create('mx-multinode', nodes, links, [host()])
    ctx = deploy(topo_id)
    state = states(ctx['dep'])[0]
    pushed = [(r['node_id'], r['rc']) for r in state['node_neighbors']]
    expect(
        sorted(pushed) == [(2, 0), (3, 0), (4, 0)],
        '同网段 3 个节点（docker + 2 原生）各自下发邻居项且全部成功',
        pushed,
    )
    for name in ('kali', 'n1', 'n2'):
        expect_fixed(ctx, state, name, rounds=5)
    expect(
        all(real_to_node(ip) == 3 for ip in ('10.90.0.3', '10.90.0.4', '10.90.0.5')),
        '真机 → 三个节点各 3/3',
    )
    ok, _ = ping(ctx['sid'], ctx['nodes']['kali'], '10.90.0.4', 3)
    expect(ok == 3, '节点之间互通不受影响（kali → n1）')

    gateway = gw(state)
    # —— 业务面 ——
    text = banner(ctx['sid'], ctx['nodes']['kali'], lib.REMOTE)
    expect('SSH-' in text, '节点读到真机 sshd 横幅', text.strip())
    rc, out = node(ctx['sid'], ctx['nodes']['kali'], 'ping -M do -s 1472 -c 3 -W 2 ' + lib.REMOTE)
    expect(rc == 0, '大包不分片（1472 字节 DF）可过隧道', out.replace('\n', ' | ')[:120])
    rc, out = node(ctx['sid'], ctx['nodes']['kali'], 'ping -c 2 -W 2 106.14.183.121')
    note(
        '节点 ping 真机真实地址（EIP，已知不可达）',
        'rc=%d %s' % (rc, out.replace('\n', ' | ')[:60]),
    )
    big = sh(
        "find /opt/core/venv/lib -type f -size +3M -printf '%h %f %s\\n' 2>/dev/null | head -1"
    ).split()
    if big and real('command -v curl'):
        folder, name, size = big[0], big[1], int(big[2])
        serve = (
            '(timeout 45 python3 -m http.server 18080 --bind 10.90.0.4 --directory %s >/dev/null 2>&1 &); sleep 1; echo ok'
            % folder
        )
        node(ctx['sid'], ctx['nodes']['n1'], serve)
        got = real(
            "curl -m 40 -s -o /dev/null -w '%%{http_code} %%{size_download} %%{speed_download}' http://10.90.0.4:18080/%s"
            % name
        ).split()
        sh("pkill -f '[h]ttp.server 18080'; true")
        if len(got) == 3:
            expect(
                got[0] == '200' and int(float(got[1])) == size,
                '真机 → 节点 HTTP 拉取 %dKB 大文件完整' % (size // 1024),
                '%s Mbit/s' % round(float(got[2]) * 8 / 1e6, 1),
            )
        else:
            note('真机 → 节点 HTTP 拉取', ' '.join(got)[:80] or '无输出')
    else:
        note('大文件 HTTP 测试跳过', 'big=%s curl=%s' % (bool(big), real('command -v curl')))

    # —— 暴露面（观察，不判定）——
    code = node(
        ctx['sid'],
        ctx['nodes']['kali'],
        "curl -m 4 -s -o /dev/null -w '%%{http_code}' http://%s:8080/api/sessions" % gateway,
    )[1]
    note('靶标节点 → 宿主网关地址上的管理端口 8080', 'HTTP %s' % code)
    ssh_banner = banner(ctx['sid'], ctx['nodes']['kali'], gateway)
    note('靶标节点 → 宿主网关地址上的 22 端口', ssh_banner.strip()[:60] or '不通')
    note('宿主 INPUT 链策略', sh('iptables -w -S INPUT 2>/dev/null | head -2').replace('\n', ' | '))
    remote_code = real(
        "curl -m 4 -s -o /dev/null -w '%{http_code}' http://10.250.0.1:8080/api/sessions"
    )
    note('真机 → 隧道本端地址上的管理端口 8080', 'HTTP %s' % remote_code)

    # —— 默认路由是否把仿真流量泄出去 ——
    defaults = node(ctx['sid'], ctx['nodes']['n1'], 'ip -4 route show default')[1]
    note('原生节点的默认路由', defaults.strip() or '（无）')
    ok, _ = ping(ctx['sid'], ctx['nodes']['n1'], '223.5.5.5', 2)
    expect(ok == 0, '原生节点不能经宿主网关访问公网（无出口泄漏）', '通 %d/2' % ok)
    docker0 = sh("ip -4 -o addr show docker0 2>/dev/null | awk '{print $4}'").split('/')[0]
    if docker0:
        code = node(
            ctx['sid'],
            ctx['nodes']['n1'],
            "curl -m 4 -s -o /dev/null -w '%%{http_code}' http://%s:8080/api/sessions" % docker0,
        )[1]
        note('原生节点 → 宿主其它本地地址（docker0 %s）上的 8080' % docker0, 'HTTP %s' % code)

    delete(ctx['sid'])
    expect_clean('多节点部署回收')


# ───────────── E 生命周期：停止 → 再启动 ─────────────


def angle_lifecycle():
    print('\n【E 会话生命周期：停止 → 再启动】')
    topo_id = create(
        'mx-lifecycle', [sw(1), dk(2, 'kali')], [lk(1, 0, 2, {'id': 0}, '10.90.0.3')], [host()]
    )
    ctx = deploy(topo_id)
    state = states(ctx['dep'])[0]
    expect_fixed(ctx, state, 'kali')
    before, first_mac = rule_counts(), state['forward_mac']

    code, _ = http('POST', '/api/sessions/%d/stop' % ctx['sid'])
    time.sleep(3)
    expect(code == 200, '停止会话')
    expect_clean('停止会话')
    record_ = next(
        d for d in http('GET', '/deployments')[1]['data'] if d['deployment_id'] == ctx['dep']
    )
    expect(
        record_['status'] == 'stopped'
        and all(x.get('released') for x in record_['realhost_state']),
        '停止后部署记录为 stopped，接管状态标记已回收',
    )

    code, body = http('POST', '/api/sessions/%d/start' % ctx['sid'], {'definition': False})
    assert lib.wait_runtime(ctx['sid']), '再次启动未到 RUNTIME'
    fresh = running_deployment(ctx['sid'])
    note(
        '停止后再启动是否签发新的部署记录',
        '%s → %s' % (ctx['dep'][-8:], fresh['deployment_id'][-8:]),
    )
    ctx['dep'] = fresh['deployment_id']
    waited, again = time.time(), None
    while time.time() - waited < 30:  # 隧道刚重建时对端地址要一点时间才就绪
        again = states(ctx['dep'])[0]
        if again['ok'] and again['reachable']:
            break
        time.sleep(2)
    note('再次启动到"接管成功且可达"的耗时', '%s 秒' % round(time.time() - waited, 1))
    expect(
        again['ok'] and again['reachable'],
        '再次启动：接管重放成功且可达',
        'ok=%s reachable=%s step=%s' % (again['ok'], again['reachable'], again['step']),
    )
    expect_fixed(ctx, again, 'kali')
    note('网关 veth 重建后 MAC 是否变化', '%s → %s' % (first_mac, again['forward_mac']))
    after = rule_counts()
    expect(
        before == after, '再启动后宿主规则条数与首次一致（不重复叠加）', '%s → %s' % (before, after)
    )
    expect(real_to_node('10.90.0.3') == 3, '再启动后真机 → 节点 3/3')

    snapshot = http('GET', '/api/sessions/%d/topology' % ctx['sid'])[1]['real_hosts'][0]['takeover']
    expect(snapshot.get('ok') is True, 'RUNTIME 快照合并了接管成功态', snapshot)
    entries = http('GET', '/audit?action=realhost.takeover&limit=1')[1]['data']['entries']
    inner = (
        ((entries[0].get('detail') or {}).get('detail') or {}) if entries else {}
    )  # 审计的 detail 列外有一层包装
    expect(
        bool(entries) and 'forward_mac' in inner,
        '接管审计留痕含 forward_mac',
        inner.get('forward_mac'),
    )
    delete(ctx['sid'])
    expect_clean('生命周期部署回收')


# ───────────── F 隧道被杀后的自愈 ─────────────


def angle_heal():
    print('\n【F 隧道断线自愈】')
    topo_id = create(
        'mx-heal', [sw(1), dk(2, 'kali')], [lk(1, 0, 2, {'id': 0}, '10.90.0.3')], [host()]
    )
    ctx = deploy(topo_id)
    state = states(ctx['dep'])[0]
    expect_fixed(ctx, state, 'kali', rounds=5)
    sh('systemctl kill --kill-who=all -s KILL ' + state['unit'])
    time.sleep(2)
    down = states(ctx['dep'])[0]
    ok, _ = ping(ctx['sid'], ctx['nodes']['kali'], lib.REMOTE, 2)
    expect(
        down['reachable'] is False or ok == 0,
        '隧道被杀后状态变不可达、节点不通',
        'reachable=%s ping=%d/2' % (down['reachable'], ok),
    )

    started, seconds = time.time(), None
    while time.time() - started < 90:
        if (
            states(ctx['dep'])[0]['reachable']
            and ping(ctx['sid'], ctx['nodes']['kali'], lib.REMOTE, 3)[0] == 3
        ):
            seconds = round(time.time() - started)
            break
        time.sleep(3)
    expect(seconds is not None, '隧道自动重连、节点 → 真机恢复', '耗时 %s 秒' % seconds)
    entry = neigh(ctx['sid'], ctx['nodes']['kali'], gw(state))
    expect('PERMANENT' in entry, '重连后网关记录仍为 PERMANENT（veth 未重建）', entry)
    local = state['tunnel_local'].split('/')[0]
    expect(local in sh('ip -4 -o addr show ' + state['tun']), '宿主侧隧道地址由 heal 恢复')
    expect(
        count(
            'ip route show table %s 2>/dev/null | grep -c %s'
            % (state['route_table'], state['address'])
        )
        == 1,
        '宿主侧策略表路由由 heal 恢复',
    )
    expect(
        state['tunnel_remote'] in real('ip -4 -o addr show ' + state['tun'] + ' 2>&1'),
        '真机侧隧道地址随重连恢复',
    )
    expect(real_to_node('10.90.0.3') == 3, '重连后真机 → 节点 3/3')
    delete(ctx['sid'])
    expect_clean('自愈测试部署回收')


# ───────────── G 两台真机两条隧道 ─────────────


def angle_multihost():
    print('\n【G 同一部署两台真机（同一物理真机，两条隧道接两台交换机）】')
    nodes = [sw(1), dk(2, 'kali'), sw(3), nat(4, 'n2')]
    links = [lk(1, 0, 2, {'id': 0}, '10.90.0.3'), lk(3, 0, 4, {'id': 0}, '10.0.11.20')]
    topo_id = create(
        'mx-multihost',
        nodes,
        links,
        [host('rh-1', '真机A', attach=1), host('rh-2', '真机B', attach=3)],
    )
    ctx = deploy(topo_id)
    both = states(ctx['dep'])
    expect(
        len(both) == 2 and all(s['ok'] and s['reachable'] for s in both),
        '两台真机都接管成功且可达',
        [(s['ok'], s['reachable']) for s in both],
    )
    first, second = both
    expect(
        (first['tun'], first['route_table'], first['tunnel_remote'])
        == ('tun1', 10001, '10.250.0.2')
        and (second['tun'], second['route_table'], second['tunnel_remote'])
        == ('tun2', 10002, '10.250.0.6'),
        '隧道 /30、tun 编号、策略表按序号分配',
        '%s %s %s ｜ %s %s %s'
        % (
            first['tun'],
            first['route_table'],
            first['tunnel_remote'],
            second['tun'],
            second['route_table'],
            second['tunnel_remote'],
        ),
    )
    expect_fixed(ctx, first, 'kali', rounds=10)
    expect_fixed(ctx, second, 'n2', rounds=10)
    address = sh(
        'ip -4 -o addr show | grep -oE "inet 10\\.250\\.0\\.[0-9]+/30" | sort | tr "\\n" " "'
    )
    expect(
        '10.250.0.1/30' in address and '10.250.0.5/30' in address,
        '宿主上两条隧道本端地址都在',
        address.strip(),
    )
    expect(count("ip rule show | grep -c 'lookup 1000'") == 2, '策略路由规则 2 条')
    expect(rule_counts()[0] == 4, '转发链内 4 条放行规则（每台 2 条）', rule_counts()[0])
    remote_addr = real('ip -4 -o addr show 2>&1 | grep " tun" | tr "\\n" ";"')
    expect(
        'inet 10.250.0.2 peer' in remote_addr and 'inet 10.250.0.6 peer' in remote_addr,
        '真机上两个隧道端地址都在',
        remote_addr.strip()[:170],
    )
    remote_routes = real(
        "ip -4 route show | grep -E '^10\\.90\\.0\\.0|^10\\.0\\.11\\.0' | tr '\\n' ';'"
    )
    expect(
        '10.90.0.0/24' in remote_routes and '10.0.11.0/24' in remote_routes,
        '真机上两条回程路由都在',
        remote_routes.strip(),
    )
    expect(
        real('ping -I tun1 -c 3 -W 2 10.90.0.3 2>&1').count(' bytes from') == 3,
        '真机经 1 号隧道 → 网段 1 节点 3/3',
    )
    expect(
        real('ping -I tun2 -c 3 -W 2 10.0.11.20 2>&1').count(' bytes from') == 3,
        '真机经 2 号隧道 → 网段 2 节点 3/3',
    )
    delete(ctx['sid'])
    expect_clean('两台真机部署回收')


# ───────────── H 经路由器的多网段 ─────────────


def angle_multisubnet():
    print('\n【H 真机接在路由器外侧：经路由器后的内网节点】')
    nodes = [sw(1), dk(2, 'kali'), nat(3, 'r1'), sw(4), dk(5, 'inner')]
    links = [
        lk(1, 0, 2, {'id': 0}, '10.90.0.3'),
        lk(1, 1, 3, {'id': 0}, '10.90.0.1'),
        lk(4, 0, 5, {'id': 0}, '10.0.2.20'),
        lk(4, 1, 3, {'id': 1}, '10.0.2.1'),
    ]
    topo_id = create('mx-multisubnet', nodes, links, [host()])
    ctx = deploy(topo_id)
    sid = ctx['sid']
    state = states(ctx['dep'])[0]
    expect(
        state['forward_ip'] == '10.90.0.2/24', '网关地址避开路由器占用的 .1', state['forward_ip']
    )
    node(sid, ctx['nodes']['r1'], 'sysctl -w net.ipv4.ip_forward=1')
    node(sid, ctx['nodes']['inner'], 'ip route replace default via 10.0.2.1')
    expect_fixed(ctx, state, 'kali', rounds=5)
    expect_fixed(ctx, state, 'r1', rounds=5)
    inner_routes = routes(sid, ctx['nodes']['inner'])
    expect(
        ('via ' + gw(state)) not in inner_routes,
        '内网节点不在接入网段：不被下发真机网关的路由',
        inner_routes.replace('\n', ' ; ')[:120],
    )

    ok, _ = ping(sid, ctx['nodes']['inner'], lib.REMOTE, 3)
    note('内网节点 → 真机（默认，未加路由）', '通 %d/3' % ok)
    note(
        '真机侧对内网网段的路由',
        real('ip route get 10.0.2.20 from 10.250.0.2 iif tun1 2>&1 | head -1').strip(),
    )
    note('宿主侧对内网网段的路由', sh('ip route get 10.0.2.20 2>&1 | head -1').strip())

    added = []
    try:
        sh('ip route replace 10.0.2.0/24 via 10.90.0.1')
        added.append('ip route del 10.0.2.0/24 2>/dev/null; true')
        real('ip route replace 10.0.2.0/24 via 10.250.0.1')
        added.append('ip route del 10.0.2.0/24 2>/dev/null; true')
        time.sleep(1)
        ok, _ = ping(sid, ctx['nodes']['inner'], lib.REMOTE, 5)
        expect(ok == 5, '宿主与真机各补一条回程路由后，内网节点 ↔ 真机互通', '通 %d/5' % ok)
        expect(
            real('ping -c 3 -W 2 10.0.2.20 2>&1').count(' bytes from') == 3,
            '补路由后真机 → 内网节点 3/3',
        )
    finally:
        if added:
            real(added[1])
            sh(added[0])
    ok, _ = ping(sid, ctx['nodes']['inner'], lib.REMOTE, 2)
    note('撤掉补充路由后恢复原状', '通 %d/2' % ok)
    delete(sid)
    expect_clean('多网段部署回收')


# ───────────── I 故障路径 + 凭据锁定 ─────────────


def angle_failure():
    print('\n【I 故障路径：真机不可达 / 凭据私钥不存在 + 凭据引用锁定】')
    code, body = http('POST', '/realhosts/credentials', {'name': 'rh-mx-tmp'})
    expect(
        code == 201 and (body['data'].get('public_key') or '').startswith('ssh-'),
        '生成临时凭据（公钥返回）',
        list((body.get('data') or {}).keys())[:6],
    )

    topo_id = create(
        'mx-unreachable',
        [sw(1), dk(2, 'kali')],
        [lk(1, 0, 2, {'id': 0}, '10.90.0.3')],
        [host(credential='rh-mx-tmp', address='203.0.113.10')],
    )
    ctx = deploy(topo_id)
    state = states(ctx['dep'])[0]
    expect(
        state['ok'] is False and 'tun' in (state['step'] or '') + (state['error'] or ''),
        '真机不可达：接管如实报失败（等不到隧道）',
        'step=%s error=%s' % (state['step'], state['error']),
    )
    expect(
        ctx['secs'] < 40, '真机不可达不阻塞部署（会话照常 RUNTIME）', '部署耗时 %ss' % ctx['secs']
    )
    snapshot = http('GET', '/api/sessions/%d/topology' % ctx['sid'])[1]['real_hosts'][0]['takeover']
    expect(snapshot.get('ok') is False, 'RUNTIME 快照合并了接管失败态', snapshot)
    expect(count("ip -o link show | grep -cE '^[0-9]+: rh[0-9]'") == 0, '失败时不留下网关 veth')
    note(
        '失败后隧道单元的状态（会一直重试到回收）',
        sh('systemctl is-active ' + state['unit'] + ' 2>&1').strip(),
    )
    code, body = http('DELETE', '/realhosts/credentials/rh-mx-tmp')
    expect(code == 409, '被活跃部署引用的凭据不可删（409）', 'HTTP %s %s' % (code, str(body)[:60]))
    delete(ctx['sid'])
    expect_clean('不可达真机部署回收')

    topo_id = create(
        'mx-nokey',
        [sw(1), dk(2, 'kali')],
        [lk(1, 0, 2, {'id': 0}, '10.90.0.3')],
        [host(credential='rh-mx-none')],
    )
    ctx = deploy(topo_id)
    state = states(ctx['dep'])[0]
    expect(
        state['ok'] is False and state['step'] == 'credential',
        '凭据私钥不存在：失败步骤明确指向凭据',
        'step=%s error=%s' % (state['step'], state['error']),
    )
    expect(
        count("systemctl list-units 'drill-rh-*' --all --no-legend | wc -l") == 0,
        '凭据缺失时不启动隧道单元',
    )
    delete(ctx['sid'])
    expect_clean('凭据缺失部署回收')

    code, _ = http('DELETE', '/realhosts/credentials/rh-mx-tmp')
    expect(code == 200, '会话删除后临时凭据可删', 'HTTP %s' % code)
    names = [c['name'] for c in http('GET', '/realhosts/credentials')[1]['data']]
    expect(names == ['rh-kali-106'], '凭据库回到原状', names)


# ───────────── J routed 模式（宿主上的 netns 模拟内网真机） ─────────────


def angle_routed():
    print('\n【J routed 模式（宿主 netns 模拟内网真机 198.18.0.2）】')
    setup = [
        'ip netns add rhmx-real',
        'ip link add rhmx-h type veth peer name rhmx-r',
        'ip link set rhmx-r netns rhmx-real',
        'ip addr add 198.18.0.1/30 dev rhmx-h && ip link set rhmx-h up',
        'ip netns exec rhmx-real ip addr add 198.18.0.2/30 dev rhmx-r && ip netns exec rhmx-real ip link set rhmx-r up && ip netns exec rhmx-real ip link set lo up',
        'ip netns exec rhmx-real ip route add 10.90.0.0/24 via 198.18.0.1',  # 内网真机侧回程路由（手册 §9.1：操作者添加）
    ]
    fake = 'ip netns exec rhmx-real '
    try:
        for command in setup:
            assert sh(command + ' 2>&1') == '', command
        topo_id = create(
            'mx-routed',
            [sw(1), dk(2, 'kali')],
            [lk(1, 0, 2, {'id': 0}, '10.90.0.3')],
            [host(mode='routed', address='198.18.0.2')],
        )
        ctx = deploy(topo_id)
        state = states(ctx['dep'])[0]
        expect(
            state['ok'] and state['reachable'],
            'routed 模式接管成功、真机可达',
            'step=%s' % state['step'],
        )
        expect(
            state['tun'] is None and state['route_table'] is None and state['unit'] is None,
            'routed 模式不建隧道、不建策略路由表',
        )
        expect(
            rule_counts()[0] == 2 and rule_counts()[1] == 0,
            '转发链内 2 条按网段放行、策略路由规则 0 条',
            rule_counts(),
        )
        expect_fixed(ctx, state, 'kali', rounds=10, target='198.18.0.2')
        got = sh(fake + 'ping -c 3 -W 2 10.90.0.3 2>&1').count(' bytes from')
        expect(got == 3, '内网真机 → 节点 3/3（依赖真机侧回程路由）', got)
        node(
            ctx['sid'],
            ctx['nodes']['kali'],
            '(timeout 30 python3 -m http.server 18081 --bind 10.90.0.3 >/dev/null 2>&1 &); sleep 1; echo ok',
        )
        code = sh(
            fake + "curl -m 5 -s -o /dev/null -w '%{http_code}' http://10.90.0.3:18081/ 2>&1"
        ).strip()
        expect(code == '200', '内网真机 → 节点 HTTP 服务 200', code)
        sh("pkill -f '[h]ttp.server 18081'; true")
        delete(ctx['sid'])
        expect_clean('routed 部署回收')
    finally:
        sh('ip netns del rhmx-real 2>/dev/null; ip link del rhmx-h 2>/dev/null; true')
    expect(
        count('ip netns list | grep -c rhmx-real') == 0
        and count('ip -o link show | grep -c rhmx-') == 0,
        '模拟真机的 netns 与 veth 已清理',
    )


# ───────────── K 已停止未删除的部署 + 服务重启 ─────────────


def angle_restart_stopped():
    print('\n【K 已停止未删除的部署 + 重启服务】')
    topo_id = create(
        'mx-stopped', [sw(1), dk(2, 'kali')], [lk(1, 0, 2, {'id': 0}, '10.90.0.3')], [host()]
    )
    ctx = deploy(topo_id)
    state = states(ctx['dep'])[0]
    http('POST', '/api/sessions/%d/stop' % ctx['sid'])
    time.sleep(3)
    left = leftover()
    expect(not any(left.values()), '停止后宿主已清干净', json.dumps(left, ensure_ascii=False))
    remote_before = real("ip -4 route show | grep -c '^10\\.90\\.0\\.0'")
    sh('systemctl restart core-bridge')
    for _ in range(40):
        try:
            urllib.request.urlopen(BASE + '/api/sessions', timeout=3).read()
            break
        except Exception:
            time.sleep(1)
    time.sleep(3)
    left = leftover()
    expect(
        not any(left.values()),
        '服务重启后，已停止的部署不应被重新拉起',
        json.dumps(left, ensure_ascii=False),
    )
    note(
        '重启时 restore 的日志',
        sh(
            "journalctl -u core-bridge --since '-2min' --no-pager 2>/dev/null | grep -o 'realhost takeover restored: .*' | tail -1 | cut -c1-230"
        ),
    )
    note(
        '重启后真机上指向该网段的路由条数（停止后应为 0）',
        '%s → %s' % (remote_before, real("ip -4 route show | grep -c '^10\\.90\\.0\\.0'")),
    )
    delete(ctx['sid'])
    expect_clean('删除该会话后宿主清理干净')
    note('清理后真机上指向该网段的路由条数', real("ip -4 route show | grep -c '^10\\.90\\.0\\.0'"))


# ───────────── L 同一真机并发两个会话 ─────────────


def angle_concurrent():
    print('\n【L 同一台真机并发两个会话】')
    first_topo = create(
        'mx-concurrent-a', [sw(1), dk(2, 'kali')], [lk(1, 0, 2, {'id': 0}, '10.90.0.3')], [host()]
    )
    ctx_a = deploy(first_topo)
    state_a = states(ctx_a['dep'])[0]
    expect_fixed(ctx_a, state_a, 'kali', rounds=10)

    second_topo = create(
        'mx-concurrent-b', [sw(1), nat(2, 'nb')], [lk(1, 0, 2, {'id': 0}, '10.0.11.20')], [host()]
    )
    ctx_b = deploy(second_topo)
    state_b = states(ctx_b['dep'])[0]
    note(
        '第二个会话的接管状态（显示成功即问题：实际借用第一条隧道）',
        'ok=%s reachable=%s tun=%s 表=%s'
        % (state_b['ok'], state_b['reachable'], state_b['tun'], state_b['route_table']),
    )
    note(
        '宿主上的 tun 设备',
        sh("ip -o link show | grep -oE 'tun[0-9]+' | sort -u | tr '\\n' ' '").strip(),
    )
    ok_b, _ = ping(ctx_b['sid'], ctx_b['nodes']['nb'], lib.REMOTE, 5)
    expect(
        state_b['ok'] is False or ok_b == 5,
        '第二个会话要么明确报失败，要么真能通',
        '状态 ok=%s，实测 ping 通 %d/5' % (state_b['ok'], ok_b),
    )
    note(
        '真机上是否有第二会话网段的回程路由', real("ip -4 route show | grep -c '^10\\.0\\.11\\.0'")
    )
    ok_a, _ = ping(ctx_a['sid'], ctx_a['nodes']['kali'], lib.REMOTE, 5)
    expect(ok_a == 5, '并发期间先部署的会话不受影响', '通 %d/5' % ok_a)

    delete(ctx_b['sid'])
    seconds, started = None, time.time()
    while time.time() - started < 40:
        if (
            ping(ctx_a['sid'], ctx_a['nodes']['kali'], lib.REMOTE, 3)[0] == 3
            and count('ip route show table 10001 2>/dev/null | grep -c 106.14') == 1
        ):
            seconds = round(time.time() - started)
            break
        time.sleep(3)
    expect(seconds is not None, '删除并发会话后，先部署的会话自愈', '耗时 %s 秒' % seconds)
    stale = real("ip -4 route show | grep -c '^10\\.0\\.11\\.0'").strip()
    note('真机上是否残留第二会话网段的路由（应为 0）', stale)
    if stale not in ('', '0'):
        real('ip route del 10.0.11.0/24 2>/dev/null; true')
        note(
            '已清掉真机上残留的 10.0.11.0/24 路由',
            real("ip -4 route show | grep -c '^10\\.0\\.11\\.0'").strip(),
        )
    note(
        '宿主策略表 10001 的路由条数（应为 1）',
        count('ip route show table 10001 2>/dev/null | grep -c 106.14'),
    )
    delete(ctx_a['sid'])
    expect_clean('并发测试回收')


# ───────────── 汇总与兜底 ─────────────

ANGLES = {
    'validate': angle_validate,
    'planning': angle_planning,
    'hub': angle_hub,
    'multinode': angle_multinode,
    'lifecycle': angle_lifecycle,
    'heal': angle_heal,
    'multihost': angle_multihost,
    'multisubnet': angle_multisubnet,
    'failure': angle_failure,
    'routed': angle_routed,
    'restart-stopped': angle_restart_stopped,
    'concurrent': angle_concurrent,
}


def load_rows():
    return json.load(open(RESULT_FILE)) if os.path.exists(RESULT_FILE) else []


def summary():
    rows = load_rows()
    counts = {}
    for row in rows:
        counts[row['level']] = counts.get(row['level'], 0) + 1
    print('\n━━ 汇总 ━━')
    for level in ('失败', '通过', '观察'):
        print('  %s：%d' % (level, counts.get(level, 0)))
    print('\n未通过项：')
    for row in rows:
        if row['level'] == '失败':
            print('  ✗ %s  —— %s' % (row['label'], row['evidence'][:150]))
    print('\n观察项：')
    for row in rows:
        if row['level'] == '观察':
            print('  · %s  —— %s' % (row['label'], row['evidence'][:150]))


def sweep():
    """兜底清理：本进程建过的会话/想定（异常中断时用）。"""
    for sid in SIDS:
        try:
            http('DELETE', '/api/sessions/%d' % sid)
        except Exception as error:
            print('  会话 %s 删除异常：%r' % (sid, error))
    drop_topos()
    sh('ip netns del rhmx-real 2>/dev/null; true')


if __name__ == '__main__':
    name = sys.argv[1]
    if name == 'summary':
        summary()
    else:
        angle = ANGLES[name]
        failed = False
        try:
            angle()
        except Exception as error:
            failed = True
            record('失败', '【%s】角度执行异常' % name, repr(error)[:200])
        finally:
            sweep()
            time.sleep(1)
            rows = [r for r in load_rows() if not r['label'].startswith('【%s】' % name)]
            for row in ROWS:
                row['label'] = '【%s】%s' % (name, row['label'])
            json.dump(rows + ROWS, open(RESULT_FILE, 'w'), ensure_ascii=False, indent=1)
            left = leftover()
            print(
                '  收尾：%s'
                % ('宿主无残留' if not any(left.values()) else json.dumps(left, ensure_ascii=False))
            )
        sys.exit(1 if failed or any(r['level'] == '失败' for r in ROWS) else 0)
