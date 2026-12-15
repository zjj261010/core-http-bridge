"""容器列表刷新体检夹具：三个保活的独立容器；--cleanup 按名精确删除。

容器页每 5 秒轮询一次列表，`tests/e2e/container_list_refresh.cjs` 在真实浏览器里观察轮询期间
表体是否被重建（行节点标识 / 占位行闪现 / 焦点保持）。列表至少要有两行才量得出「有容器时闪烁」。
"""

import argparse
import json
import urllib.error
import urllib.request

BASE = 'http://127.0.0.1:8080'
CONTAINERS = ['standalone-list-check-a', 'standalone-list-check-b', 'standalone-list-check-c']
IMAGE = 'ubuntu:22.04'


def request(path, method='GET', body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read().decode())
    return payload.get('data', payload)


def create():
    created = []
    for name in CONTAINERS:
        try:
            request(
                '/containers/standalone/run',
                'POST',
                {'image': IMAGE, 'name': name, 'command': 'tail -f /dev/null'},
            )
            created.append(name)
        except urllib.error.HTTPError as error:
            if error.code != 409:
                raise
    print(json.dumps({'containers': CONTAINERS, 'created': created}, ensure_ascii=False))


def toggle(name):
    """把某个夹具容器在 运行↔停止 之间翻一次（供浏览器脚本观察状态单元格就地更新）。"""
    items = request('/containers/standalone')
    items = items if isinstance(items, list) else items.get('items', [])
    item = next((entry for entry in items if entry.get('name') == name), None)
    if item is None:
        raise SystemExit('夹具容器不存在: ' + name)
    action = 'stop' if str(item.get('status', '')).startswith('Up') else 'start'
    request('/containers/standalone/' + name + '/' + action, 'POST', {})
    print(
        json.dumps(
            {'name': name, 'action': action, 'before': item.get('status')}, ensure_ascii=False
        )
    )


def cleanup():
    removed = []
    items = request('/containers/standalone')
    items = items if isinstance(items, list) else items.get('items', [])
    names = {item.get('name') for item in items}
    for name in CONTAINERS:
        if name in names:
            request('/containers/standalone/' + name, 'DELETE')
            removed.append(name)
    print(json.dumps({'removed': removed}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--cleanup', action='store_true')
    parser.add_argument(
        '--toggle', metavar='NAME', help='翻转指定夹具容器的运行状态（只接受 list-check 容器）'
    )
    options = parser.parse_args()
    if options.toggle:
        if options.toggle not in CONTAINERS:
            raise SystemExit('只允许翻转夹具容器: ' + ', '.join(CONTAINERS))
        toggle(options.toggle)
    else:
        cleanup() if options.cleanup else create()
