"""临时夹具：为只读布局量测准备三张内容不同的卡片（长名字 / 运行中 / 普通），量测后用 --cleanup 删除。

只创建轻量资源：两个原生裸节点 + 一条链路的已保存配置；B 顺带启动一个原生会话（无 Docker 容器），
以便列表出现「运行中」的四按钮卡片。所有名称带 layout-check 前缀，清理时按前缀匹配。
"""

import argparse
import json
import urllib.request

BASE = 'http://127.0.0.1:8080'
PREFIX = 'layout-check-'


def request(path, method='GET', body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read().decode())
    return payload.get('data', payload)


def definition(name, third=False):
    nodes = [
        {
            'id': 1,
            'name': 'n1',
            'type': 'default',
            'model': 'bare',
            'services': [],
            'x': 100,
            'y': 100,
        },
        {
            'id': 2,
            'name': 'n2',
            'type': 'default',
            'model': 'bare',
            'services': [],
            'x': 300,
            'y': 100,
        },
    ]
    if third:
        nodes.append(
            {
                'id': 3,
                'name': 'n3',
                'type': 'default',
                'model': 'bare',
                'services': [],
                'x': 500,
                'y': 100,
            }
        )
    return {
        'schema_version': 2,
        'name': name,
        'nodes': nodes,
        'links': [
            {
                'node1_id': 1,
                'node2_id': 2,
                'iface1': {'ip4': '10.97.60.1', 'ip4_mask': 24},
                'iface2': {'ip4': '10.97.60.2', 'ip4_mask': 24},
            }
        ],
        'wlans': [],
    }


def create():
    long_name = PREFIX + '超长拓扑名称' * 8
    created = {}
    created['long'] = request('/topologies', 'POST', {'definition': definition(long_name)})
    created['running'] = request(
        '/topologies', 'POST', {'definition': definition(PREFIX + '运行中', third=True)}
    )
    run = request(
        '/topologies/' + created['running']['topology_id'] + '/deploy',
        'POST',
        {'revision': created['running']['revision'], 'start': True},
    )
    created['running_sid'] = run['core_sid']
    print(json.dumps(created, ensure_ascii=False, indent=2))


def cleanup():
    workspace = request('/topology-workspace?summary=true')
    removed = []
    for record in workspace['topologies']:
        if not record['name'].startswith(PREFIX):
            continue
        result = request(
            '/topologies/' + record['topology_id'] + '?stop_sessions=true&delete_history=true',
            'DELETE',
        )
        removed.append({'name': record['name'][:24], **result})
    print(json.dumps(removed, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cleanup', action='store_true')
    options = parser.parse_args()
    cleanup() if options.cleanup else create()
