"""真机接入运行态实测公共函数（realhost_matrix.py / realhost_round6.py 共用）。

来源：2026-12-11 起在 /tmp 使用的 rh_e2e_lib.py，12-17 入库到 tests/integration。状态文件与桥地址可用环境变量覆盖：
BRIDGE_URL（默认本机 8080）、RH_STATE（默认持久目录 ~/.local/share/core-http-bridge/acceptance/ 下）。
"""

import json
import os
import pathlib
import subprocess
import time
import urllib.error
import urllib.request

BASE = os.environ.get('BRIDGE_URL', 'http://127.0.0.1:8080')
STATE = os.environ.get(
    'RH_STATE',
    str(pathlib.Path.home() / '.local/share/core-http-bridge/acceptance/realhost-e2e-state.json'),
)
TOPO = 'topo-a6aa4d16a1df42f588e541160883c145'  # 「新拓扑」
REMOTE = '10.250.0.2'  # 隧道对端（真机侧 tun 地址）


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, headers={'Content-Type': 'application/json'}, method=method
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.load(resp)


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()


def mac_of(dev):
    return sh(f"ip -o link show dev {dev} | sed -n 's/.*link\\/ether \\([0-9a-f:]*\\).*/\\1/p'")


def load():
    return json.load(open(STATE))


def save(**kw):
    data = load() if __import__('os').path.exists(STATE) else {}
    data.update(kw)
    json.dump(data, open(STATE, 'w'))


def wait_runtime(sid, limit=60):
    for _ in range(limit):
        if call('GET', f'/api/sessions/{sid}').get('state') == 4:
            return True
        time.sleep(1.5)
    return False


def docker_node(sid):
    return next(n['id'] for n in call('GET', f'/api/sessions/{sid}')['nodes'] if n['type'] == 15)


def node(sid, nid, command):
    """节点内执行一条命令——与平台下发节点侧配置同一通道（wait=True, shell=True）→ (rc, output)。"""
    r = call(
        'POST',
        f'/api/sessions/{sid}/nodes/{nid}/command',
        {'command': command, 'wait': True, 'shell': True},
    )
    return r.get('return_code'), (r.get('output') or '').strip()


def count(cmd):
    """shell 计数（grep -c 无命中时输出 0 且退出码非零，统一转成整数）。"""
    return int(sh(cmd) or 0)


def neigh(sid, nid, gateway):
    return node(sid, nid, f'ip -4 neigh show {gateway}')[1]


def ping(sid, nid, target, rounds=20):
    """逐次 ping（每次独立进程）→ (成功次数, 失败次数)。"""
    ok = 0
    for _ in range(rounds):
        rc, _ = node(sid, nid, f'ping -c 1 -W 2 {target}')
        ok += rc == 0
    return ok, rounds - ok


def ping_sample(sid, nid, target):
    """一次 3 包的采样，展示 RTT。"""
    return node(sid, nid, f'ping -c 3 -W 2 {target}')[1]


def host_status(deployment_id):
    return call('GET', f'/deployments/{deployment_id}/realhosts')['data']


def chain_counters():
    out = sh('iptables -w -L DRILL_REALHOST -v -n -x 2>/dev/null')
    return [line.split()[:1] + line.split()[1:3] for line in out.splitlines()[2:]] if out else []
