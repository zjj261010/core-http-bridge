"""独立容器慢停止互斥实测：起一个忽略 SIGTERM 的容器（docker stop 要等满宽限期：接口 -t 3，
2026-12-15 用户定稿由默认 10s 缩短），停止进行中再发 start / exec / 删除 → 应全部 409 CONTAINER_BUSY
且 docker 未被真正调用；停止完成后互斥释放（可再启动）。结束后删除容器，只动 standalone-busy-probe 这一个名字。"""

import json
import threading
import time
import urllib.error
import urllib.request

BASE = 'http://127.0.0.1:8080'
NAME = 'standalone-busy-probe'
IMAGE = 'ubuntu:22.04'
# run 接口把 command 拼进 shell 串：外层 shell 吃掉单引号，容器 PID 1 是 sh，trap 忽略 TERM，sleep 继承忽略
COMMAND = 'sh -c \'trap "" TERM; sleep infinity\''


def request(path, method='GET', body=None, timeout=90):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or '{}')
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode() or '{}')


def main():
    code, body = request(
        '/containers/standalone/run', 'POST', {'image': IMAGE, 'name': NAME, 'command': COMMAND}
    )
    if code != 200:
        raise SystemExit(f'run failed: {code} {body}')
    results = []
    try:
        t0 = time.monotonic()
        done = threading.Event()

        def stop():
            code, body = request(f'/containers/standalone/{NAME}/stop', 'POST', {})
            results.append(('stop', code, body.get('ok'), round(time.monotonic() - t0, 1)))
            done.set()

        threading.Thread(target=stop, daemon=True).start()
        time.sleep(1.0)  # 等 stop 进入 docker 的宽限期等待（宽限期只有 3s，并发请求要在这之内发出）
        for label, suffix, method, payload in (
            ('start-during-stop', '/start', 'POST', None),
            ('exec-during-stop', '/exec', 'POST', {'cmd': 'true'}),
            ('delete-during-stop', '', 'DELETE', None),
        ):
            code, body = request(f'/containers/standalone/{NAME}{suffix}', method, payload)
            results.append(
                (
                    label,
                    code,
                    (body.get('error') or {}).get('code'),
                    round(time.monotonic() - t0, 1),
                )
            )
        done.wait(70)
        code, body = request('/containers/standalone')
        item = next(c for c in body['data'] if c['name'] == NAME)
        results.append(('status-after-stop', item['status']))
        code, body = request(f'/containers/standalone/{NAME}/start', 'POST', {})
        results.append(('start-after-stop', code, body.get('ok')))
    finally:
        code, _ = request(f'/containers/standalone/{NAME}', 'DELETE')
        results.append(('cleanup-delete', code))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    by_label = {row[0]: row for row in results}
    checks = [
        by_label['stop'][1] == 200
        and 2 <= by_label['stop'][3] <= 8,  # 真的等了 3s 宽限期，但不再是 10s
        all(
            by_label[label][1] == 409 and by_label[label][2] == 'CONTAINER_BUSY'
            for label in ('start-during-stop', 'exec-during-stop', 'delete-during-stop')
        ),
        str(by_label['status-after-stop'][1]).startswith('Exited (137)'),
        by_label['start-after-stop'][1] == 200,
        by_label['cleanup-delete'][1] == 200,
    ]
    print('PASS' if all(checks) else 'FAIL ' + json.dumps(checks))
    raise SystemExit(0 if all(checks) else 1)


if __name__ == '__main__':
    main()
