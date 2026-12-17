"""真机接入第六轮运行态实测：占用清单 + 保存提醒 + R9 + 换网段并发 + 宿主网络重叠预检拒绝。

来源：2026-12-14 在 /tmp 使用的 rh_batch4.py，12-17 入库。用法：/opt/core/venv/bin/python tests/integration/realhost_round6.py
会真实接管真机并在宿主上建临时 netns / 网卡（结束时清理），只在授权批次运行。
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import realhost_e2e_lib as lib
import realhost_matrix as mx

http, lk, sw, dk = mx.http, mx.lk, mx.sw, mx.dk
REAL_IP = '106.14.183.121'
CRED = 'rh-kali-106'
SIM_A = '198.51.100.12'
SIM_B = '198.51.100.13'
SIM_HOST_IP = '198.51.100.1/24'
SIM_NS = 'rhb4-sim'
HOST_OVERLAP_IF = 'rhb4-lan'

checks = 0


def ok(cond, msg):
    global checks
    assert cond, msg
    checks += 1
    print(f'  [PASS {checks}] {msg}')


def sh(cmd):
    subprocess.run(cmd, shell=True, check=True)


def setup_sim_realhost():
    sh(f'ip netns del {SIM_NS} 2>/dev/null || true')
    sh('ip link del rhb4-sh 2>/dev/null || true')
    sh(f'ip netns add {SIM_NS}')
    sh(f'ip link add rhb4-sh type veth peer name rhb4-sp netns {SIM_NS}')
    sh(f'ip addr add {SIM_HOST_IP} dev rhb4-sh && ip link set rhb4-sh up')
    sh(f'ip -n {SIM_NS} link set lo up')
    sh(f'ip -n {SIM_NS} addr add {SIM_A}/24 dev rhb4-sp && ip -n {SIM_NS} link set rhb4-sp up')
    sh(f'ip -n {SIM_NS} route add default via 198.51.100.1')


def cleanup_sim():
    sh(f'ip netns del {SIM_NS} 2>/dev/null || true')
    sh('ip link del rhb4-sh 2>/dev/null || true')
    sh(f'ip link del {HOST_OVERLAP_IF} 2>/dev/null || true')


def topo_single(name, ip4, real_host):
    return {
        'schema_version': 2,
        'name': name,
        'nodes': [sw(1), dk(2, 'n1')],
        'links': [lk(1, 0, 2, {'id': 0}, ip4)],
        'real_hosts': [real_host],
    }


def main():
    sids = []
    tids = []
    setup_sim_realhost()
    try:
        # 1. GET /realhosts/settings 的 reserved 含隧道池与宿主 eth0
        code, body = http('GET', '/realhosts/settings')
        ok(code == 200, 'GET /realhosts/settings 200')
        settings = body['data']
        reserved = settings.get('reserved') or []
        ok(
            any(e['kind'] == 'pool' and e['subnet'] == settings['tunnel_pool'] for e in reserved),
            'reserved 含隧道地址池',
        )
        ok(
            any(e['kind'] == 'host' and 'eth0' in e['label'] for e in reserved),
            'reserved 含宿主 eth0 网络',
        )

        # 2. 保存想定 A（无 warnings）与想定 B（同网段，warnings 点名 A）
        host_a = {
            'id': 'rh-1',
            'name': '真机106',
            'attach_node': 1,
            'address': REAL_IP,
            'mode': 'tunnel',
            'credential': CRED,
        }
        host_b = {
            'id': 'rh-1',
            'name': '模拟真机',
            'attach_node': 1,
            'address': SIM_A,
            'mode': 'routed',
        }
        code, ra = http(
            'POST', '/topologies', {'definition': topo_single('rhb4-A', '10.90.0.3', host_a)}
        )
        ok(code == 201, f'保存想定 A 201: {code}')
        tid_a = ra['data']['topology_id']
        tids.append(tid_a)
        ok('warnings' not in ra['data'], '保存想定 A 无 warnings')

        code, rb = http(
            'POST', '/topologies', {'definition': topo_single('rhb4-B', '10.90.0.3', host_b)}
        )
        ok(code == 201, f'保存想定 B 201: {code}')
        tid_b = rb['data']['topology_id']
        tids.append(tid_b)
        wb = rb['data'].get('warnings') or []
        ok(
            any('10.90.0.0/24' in w and 'rhb4-A' in w for w in wb),
            f'保存想定 B 带 warnings 点名 A: {wb}',
        )

        # 3. R9：不同交换机同网段 400；级联放行
        def_c_bad = {
            'schema_version': 2,
            'name': 'rhb4-C-bad',
            'nodes': [sw(1), dk(2, 'n1'), sw(3), dk(4, 'n2')],
            'links': [lk(1, 0, 2, {'id': 0}, '10.90.3.10'), lk(3, 0, 4, {'id': 0}, '10.90.3.20')],
            'real_hosts': [
                {
                    'id': 'rh-1',
                    'name': '模拟A',
                    'attach_node': 1,
                    'address': SIM_A,
                    'mode': 'routed',
                },
                {
                    'id': 'rh-2',
                    'name': '模拟B',
                    'attach_node': 3,
                    'address': SIM_B,
                    'mode': 'routed',
                },
            ],
        }
        code, body = http('POST', '/topologies', {'definition': def_c_bad})
        ok(
            code == 400 and '却接在另一段网络上' in str(body),
            f'R9 不同交换机同网段拒存 400: {code}',
        )

        def_c_ok = {
            **def_c_bad,
            'name': 'rhb4-C-ok',
            'links': [*def_c_bad['links'], {'node1_id': 1, 'node2_id': 3}],
        }
        code, rc = http('POST', '/topologies', {'definition': def_c_ok})
        ok(code == 201, f'R9 级联交换机同网段放行 201: {code}')
        tids.append(rc['data']['topology_id'])

        # 4. 部署 A → 10/10；部署 B（同网段）→ 409
        dep_a = mx.deploy(tid_a)
        sid_a = dep_a['sid']
        sids.append(sid_a)
        st_a = mx.states(dep_a['dep'])
        ok(st_a[0]['ok'] is True, '想定 A 接管成功')
        ok(mx.ping(sid_a, 2, st_a[0]['tunnel_remote'], 10) == (10, 0), '想定 A 节点→真机 10/10')

        code_b, body_b = http(
            'POST', f'/topologies/{tid_b}/deploy', {'revision': rb['data']['revision']}
        )
        ok(
            code_b == 409 and '接入网段 10.90.0.0/24' in str(body_b),
            f'部署同网段 B 被拒 409: {code_b}',
        )

        # 5. 把 B 换到空闲网段 10.90.5.0/24 → 保存无 warnings → 部署 201、5/5，A 仍 10/10
        code, rb2 = http(
            'PUT',
            f'/topologies/{tid_b}',
            {
                'revision': rb['data']['revision'],
                'definition': topo_single('rhb4-B', '10.90.5.3', host_b),
            },
        )
        ok(
            code == 200 and 'warnings' not in rb2['data'],
            f'B 改到 10.90.5.0/24 后保存无 warnings: {code}',
        )

        dep_b = mx.deploy(tid_b)
        sid_b = dep_b['sid']
        sids.append(sid_b)
        st_b = mx.states(dep_b['dep'])
        ok(st_b[0]['ok'] is True, '想定 B 换网段后接管成功')
        ok(mx.ping(sid_b, 2, SIM_A, 5) == (5, 0), '想定 B 节点→模拟真机 5/5')
        ok(mx.ping(sid_a, 2, st_a[0]['tunnel_remote'], 10) == (10, 0), '并发期间想定 A 仍 10/10')

        # 释放 B，腾出模拟真机给步骤 6
        mx.delete(sid_b)
        sids.remove(sid_b)

        # 6. 宿主临时挂 dummy 10.90.9.1/24 → 部署 D（10.90.9.0/24）→ 预检拒绝并点名接口；摘掉后 stop→start 恢复
        sh(
            f'ip link add {HOST_OVERLAP_IF} type dummy && ip addr add 10.90.9.1/24 dev {HOST_OVERLAP_IF} && ip link set {HOST_OVERLAP_IF} up'
        )
        code, rd = http(
            'POST', '/topologies', {'definition': topo_single('rhb4-D', '10.90.9.3', host_b)}
        )
        ok(code == 201, f'保存想定 D 201: {code}')
        tid_d = rd['data']['topology_id']
        tids.append(tid_d)
        ok(
            any(HOST_OVERLAP_IF in w for w in (rd['data'].get('warnings') or [])),
            '保存 D 时提醒与宿主网卡重叠',
        )

        dep_d = mx.deploy(tid_d)
        sid_d = dep_d['sid']
        sids.append(sid_d)
        st_d = mx.states(dep_d['dep'])
        ok(
            st_d[0]['ok'] is False
            and st_d[0].get('step') == 'preflight'
            and HOST_OVERLAP_IF in st_d[0].get('error', ''),
            f'宿主网络重叠在预检被拒并点名 {HOST_OVERLAP_IF}: {st_d[0].get("error")}',
        )
        ok('veth_host' not in st_d[0], '预检拒绝未碰宿主（无 veth_host）')

        # 摘掉临时网卡 → stop → start 恢复
        sh(f'ip link del {HOST_OVERLAP_IF}')
        http('POST', f'/api/sessions/{sid_d}/stop')
        import time

        time.sleep(2)
        code_s, _ = http('POST', f'/api/sessions/{sid_d}/start', {'definition': False})
        ok(code_s == 200, f'stop→start 200: {code_s}')
        lib.wait_runtime(sid_d)
        dep_d2 = mx.running_deployment(sid_d)
        st_d2 = mx.states(dep_d2['deployment_id'])
        ok(st_d2[0]['ok'] is True, f'摘掉冲突网卡后 stop→start 接管恢复: {st_d2[0]}')
        ok(mx.ping(sid_d, 2, SIM_A, 5) == (5, 0), '恢复后节点→模拟真机 5/5')
    finally:
        for sid in list(sids):
            try:
                mx.delete(sid)
            except Exception:
                pass
        for tid in tids:
            http('DELETE', f'/topologies/{tid}')
        cleanup_sim()

    mx.expect_clean('第六批收尾')
    print(f'\n全部通过（{checks} 项），宿主与真机已清理干净')


if __name__ == '__main__':
    main()
