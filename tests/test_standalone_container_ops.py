"""独立容器操作互斥（2026-12-15 用户反馈：停止可能要等 docker 的 10s 宽限期，期间容易重复点停止或点到别的按钮）。

stop / start / rm 按容器名互斥：进行中时同类操作与 exec 返回 409 CONTAINER_BUSY；exec / 终端只检查不登记；
docker 失败返回带原因的错误响应（此前是 ok:false 且没有 error，前端只能显示「HTTP 200」）。"""

import json
import time

import pytest

import target_admin as ta

NAME = 'standalone-a'


@pytest.fixture
def docker(monkeypatch):
    """记录 docker 命令；outcome 可改成 (输出, 退出码) 或抛出的异常"""
    state = type('State', (), {'calls': [], 'outcome': ('standalone-a\n', 0)})()

    def run(command, timeout):
        state.calls.append(command)
        if isinstance(state.outcome, Exception):
            raise state.outcome
        return state.outcome

    monkeypatch.setattr(ta, '_docker', run)
    ta._container_ops.clear()
    yield state
    ta._container_ops.clear()


def test_list_route_registered(client, monkeypatch):
    """路由注册守卫：加互斥逻辑时曾把 @router.get('/containers/standalone') 装饰器碰掉，线上列表直接 404"""
    monkeypatch.setattr(
        ta, '_docker', lambda command, timeout: ('standalone-a\timg:a\tUp 2 minutes', 0)
    )
    resp = client.get('/containers/standalone')
    assert resp.status_code == 200
    assert resp.json()['data'] == [
        {'name': 'standalone-a', 'image': 'img:a', 'status': 'Up 2 minutes'}
    ]


def test_stop_success_releases_lock(client, docker):
    resp = client.post(f'/containers/standalone/{NAME}/stop')
    assert resp.status_code == 200 and resp.json()['ok'] is True
    # 宽限期 -t 3（2026-12-15 用户定稿）：验证容器不等 docker 默认的 10s
    assert ta._CONTAINER_STOP_TIMEOUT == 3
    assert docker.calls == [f'stop -t 3 {NAME}']
    assert ta._container_op_in_progress(NAME) is None


@pytest.mark.parametrize(
    ('path', 'method', 'verb', 'code'),
    [
        ('stop', 'POST', 'stop', 'STOP_FAILED'),
        ('start', 'POST', 'start', 'START_FAILED'),
        ('', 'DELETE', 'rm -f', 'DELETE_FAILED'),
    ],
)
def test_docker_failure_returns_reason(client, docker, path, method, verb, code):
    docker.outcome = (f'Error response from daemon: No such container: {NAME}', 1)
    url = f'/containers/standalone/{NAME}' + (f'/{path}' if path else '')
    resp = client.request(method, url)
    body = resp.json()
    assert resp.status_code == 500 and body['ok'] is False
    assert body['error']['code'] == code and 'No such container' in body['error']['message']
    assert ta._container_op_in_progress(NAME) is None, '失败也要释放互斥条目'


def test_in_flight_stop_rejects_start_delete_and_exec(docker):
    with ta._container_lifecycle(NAME, '停止') as denied:
        assert denied is None
        assert ta._container_busy(NAME) is not None, '进行中应能查到'
        for respond in (
            lambda: ta.standalone_container_start(NAME),
            lambda: ta.standalone_container_delete(NAME),
            lambda: ta.standalone_container_exec(NAME, {'cmd': 'ls'}),
        ):
            resp = respond()
            assert resp.status_code == 409, resp.status_code
            error = json.loads(resp.body)['error']
            assert error['code'] == 'CONTAINER_BUSY' and '正在停止' in error['message']
    assert docker.calls == [], '被拒的操作不得真正调用 docker'
    assert ta._container_op_in_progress(NAME) is None, '离开 with 后条目必须清除'


def test_exec_does_not_register_so_stop_is_allowed(docker):
    assert ta._container_busy(NAME) is None
    with ta._container_lifecycle(NAME, '删除') as denied:
        # 同一容器上另一个生命周期操作被拒（第二层 with 拿到的就是拒绝响应）
        assert denied is None
        with ta._container_lifecycle(NAME, '停止') as second:
            assert second is not None and second.status_code == 409
    assert ta._container_op_in_progress(NAME) is None


def test_stale_entry_past_ttl_is_ignored(client, docker):
    ta._container_ops[NAME] = {'op': '停止', 'at': time.monotonic() - ta._CONTAINER_OP_TTL - 1}
    assert ta._container_busy(NAME) is None, '过期条目不应再拦'
    resp = client.post(f'/containers/standalone/{NAME}/start')
    assert resp.status_code == 200 and resp.json()['ok'] is True
    assert ta._container_op_in_progress(NAME) is None


def test_lock_released_when_docker_raises(docker):
    docker.outcome = RuntimeError('docker cli crashed')
    with pytest.raises(RuntimeError):
        ta.standalone_container_stop(NAME)
    assert ta._container_op_in_progress(NAME) is None
    docker.outcome = ('', 0)
    assert ta.standalone_container_start(NAME).status_code == 200


def test_non_standalone_names_still_refused(client, docker):
    resp = client.post('/containers/standalone/core-node-1/stop')
    assert resp.status_code == 403 and resp.json()['error']['code'] == 'NOT_STANDALONE'
    assert docker.calls == []
