"""终端页体检夹具：一个原生节点会话 + 一个保活的独立容器；--cleanup 全部清理。

会话只建两个裸原生节点（无 Docker 容器），独立容器用 ubuntu:22.04 保活（tail -f /dev/null）。
两者都带 term-check 前缀/名称，清理按名精确删除。
"""

import argparse
import json
import time
import urllib.error
import urllib.request

BASE = 'http://127.0.0.1:8080'
TOPOLOGY = 'term-check-会话'
CONTAINER = 'standalone-term-check'
IMAGE = 'ubuntu:22.04'


def request(path, method='GET', body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read().decode())
    return payload.get('data', payload)


def create():
    definition = {
        'schema_version': 2,
        'name': TOPOLOGY,
        'nodes': [
            {
                'id': 1,
                'name': 'term-a',
                'type': 'default',
                'model': 'bare',
                'services': [],
                'x': 200,
                'y': 200,
            },
            {
                'id': 2,
                'name': 'term-b',
                'type': 'default',
                'model': 'bare',
                'services': [],
                'x': 420,
                'y': 200,
            },
        ],
        'links': [
            {
                'node1_id': 1,
                'node2_id': 2,
                'iface1': {'ip4': '10.97.61.1', 'ip4_mask': 24},
                'iface2': {'ip4': '10.97.61.2', 'ip4_mask': 24},
            }
        ],
        'wlans': [],
    }
    record = request('/topologies', 'POST', {'definition': definition})
    run = request(
        '/topologies/' + record['topology_id'] + '/deploy',
        'POST',
        {'revision': record['revision'], 'start': True},
    )
    session = None
    for _ in range(60):
        workspace = request('/topology-workspace?summary=true')
        session = next(
            (
                s
                for s in workspace['sessions']
                if s['id'] == run['core_sid'] and s['drill_id'] == run['drill_id']
            ),
            None,
        )
        if session and session['state'] == 4:
            break
        time.sleep(1)
    if not session or session['state'] != 4:
        raise SystemExit('会话未进入运行态: ' + json.dumps(session, ensure_ascii=False))
    try:
        request(
            '/containers/standalone/run',
            'POST',
            {'image': IMAGE, 'name': CONTAINER, 'command': 'tail -f /dev/null'},
        )
    except urllib.error.HTTPError as error:
        if error.code != 409:
            raise
    print(
        json.dumps(
            {
                'sid': session['id'],
                'identity': session['identity'],
                'nid': 2,
                'container': CONTAINER,
            },
            ensure_ascii=False,
        )
    )


def cleanup():
    removed = []
    workspace = request('/topology-workspace?summary=true')
    for record in workspace['topologies']:
        if record['name'] == TOPOLOGY:
            removed.append(
                request(
                    '/topologies/'
                    + record['topology_id']
                    + '?stop_sessions=true&delete_history=true',
                    'DELETE',
                )
            )
    containers = request('/containers/standalone')
    items = containers if isinstance(containers, list) else containers.get('items', [])
    if any(item.get('name') == CONTAINER for item in items):
        request('/containers/standalone/' + CONTAINER, 'DELETE')
        removed.append({'container': CONTAINER})
    print(json.dumps(removed, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cleanup', action='store_true')
    options = parser.parse_args()
    cleanup() if options.cleanup else create()
