"""docker_exec.py 单测（2026-12-09 终端 Docker API hijack 通道）。

negotiate: 版本协商三分支 + 缓存幂等 + 并发单次协商（daemon 不碰，_request 全桩）。
create_exec/attach_exec/resize_exec: 响应分派与错误路径（open_unix_connection 桩）。
"""

import asyncio
import sys

import pytest

sys.path.insert(0, '/opt/core-http-bridge')

import docker_exec as de

_ORIG_REQUEST = de._request  # 用例直接赋值替换 de._request（不经 monkeypatch），fixture 统一恢复


@pytest.fixture(autouse=True)
def reset_negotiation():
    """每用例重置协商缓存与 _request 桩（模块全局，跨用例残留会让协商吃到上一个用例的假响应）。"""
    de._API_PREFIX = f'/v{de._CLIENT_API[0]}.{de._CLIENT_API[1]}'
    de._negotiated = False
    de._negotiate_lock = None
    de._request = _ORIG_REQUEST
    yield


def install_fake_request(
    calls, status='200', resp=None, exc=None
):  # 生产 _request 返回字符串状态码
    """桩 _request：resp 是模拟的 daemon 响应体（形参名避开 body——create_exec 会传请求体）。"""

    async def fake(method, path, body=None):
        calls.append((method, path))
        if exc:
            raise exc
        return status, resp if resp is not None else b'{}'

    return fake


def test_negotiate_daemon_newer_takes_client_cap():
    calls = []
    de._request = install_fake_request(calls, '200', b'{"ApiVersion":"1.52"}')
    assert asyncio.run(de.negotiate()) == '/v1.44'
    assert de._API_PREFIX == '/v1.44'


def test_negotiate_daemon_older_takes_daemon_cap():
    calls = []
    de._request = install_fake_request(calls, '200', b'{"ApiVersion":"1.37"}')
    assert asyncio.run(de.negotiate()) == '/v1.37'
    assert de._API_PREFIX == '/v1.37'


def test_negotiate_version_endpoint_failure_keeps_fallback_and_retries():
    calls = []
    de._request = install_fake_request(calls, '500', b'{"message":"boom"}')
    assert asyncio.run(de.negotiate()) == '/v1.44'  # fallback 放行，不让现场打不开终端
    assert de._negotiated is False  # 失败不永久锁死，下次打开终端允许重新协商
    de._request = install_fake_request(calls, '200', b'{"ApiVersion":"1.37"}')
    assert asyncio.run(de.negotiate()) == '/v1.37'
    assert de._negotiated is True


def test_negotiate_connection_error_keeps_fallback_and_retries():
    calls = []
    de._request = install_fake_request(calls, exc=OSError('sock unreachable'))
    assert asyncio.run(de.negotiate()) == '/v1.44'
    assert de._negotiated is False
    de._request = install_fake_request(calls, '200', b'{"ApiVersion":"1.37"}')
    assert asyncio.run(de.negotiate()) == '/v1.37'
    assert de._negotiated is True


def test_negotiate_is_cached():
    calls = []
    de._request = install_fake_request(calls, '200', b'{"ApiVersion":"1.37"}')
    assert asyncio.run(de.negotiate()) == '/v1.37'
    assert asyncio.run(de.negotiate()) == '/v1.37'
    assert len(calls) == 1  # 第二次走缓存，不再发 /version


def test_negotiate_concurrent_single_call():
    calls = []
    de._request = install_fake_request(calls, '200', b'{"ApiVersion":"1.37"}')

    async def two():
        return await asyncio.gather(de.negotiate(), de.negotiate())

    assert asyncio.run(two()) == ['/v1.37', '/v1.37']
    assert len(calls) == 1  # 并发锁保证只协商一次


def test_create_exec_returns_id():
    calls = []
    de._request = install_fake_request(calls, '201', resp=b'{"Id":"abc123"}\n')
    assert asyncio.run(de.create_exec('c1', ['bash'])) == 'abc123'
    # calls[0] 是 create_exec 内 negotiate() 的 GET /version；POST 才是业务请求
    assert calls[1] == ('POST', '/containers/c1/exec')


def test_create_exec_uses_negotiated_prefix(monkeypatch):
    """协商前缀拼进真实请求行（走真 _request + 假 socket 捕获写入）。"""
    responses = [
        # negotiate 的 /version（Content-Length 须与 body 字节数一致）
        b'HTTP/1.1 200 OK\r\nContent-Length: 21\r\n\r\n{"ApiVersion":"1.37"}',
        # create_exec 的 201
        b'HTTP/1.1 201 Created\r\nContent-Length: 11\r\n\r\n{"Id":"x"}\n',
    ]
    sent = []
    idx = {'i': 0}

    class _SpyWriter(_FakeWriter):
        def write(self, data):
            sent.append(data)

    async def scenario():
        async def fake_open(sock, **kw):
            reader = asyncio.StreamReader()
            reader.feed_data(responses[idx['i']])
            reader.feed_eof()
            idx['i'] += 1
            return reader, _SpyWriter()

        monkeypatch.setattr('asyncio.open_unix_connection', fake_open)
        await de.create_exec('c1', ['bash'])

    asyncio.run(scenario())
    assert sent[0].startswith(b'GET /version HTTP/1.1\r\n')
    assert any(s.startswith(b'POST /v1.37/containers/c1/exec') for s in sent)


def test_negotiate_against_docker_1804_rejects_v144_version(monkeypatch):
    """回归（麒麟 Docker 18.04，最高 API 1.37）：/v1.44/* 会被拒 400，唯有无前缀 GET /version 才通。"""
    sent = []

    class _Docker1804Writer(_FakeWriter):
        def __init__(self, reader):
            super().__init__()
            self._reader = reader

        def write(self, data):
            sent.append(data)
            line = data.split(b'\r\n', 1)[0]
            target = line.split()[1]
            if target == b'/version':
                body = b'{"ApiVersion":"1.37"}'
                resp = b'HTTP/1.1 200 OK\r\nContent-Length: 21\r\n\r\n' + body
            elif target == b'/v1.37/containers/c1/exec':
                body = b'{"Id":"kylin-eid"}\n'
                resp = b'HTTP/1.1 201 Created\r\nContent-Length: 19\r\n\r\n' + body
            else:
                body = b'{"message":"client version 1.44 is too new. Maximum supported API version is 1.37"}'
                resp = (
                    b'HTTP/1.1 400 Bad Request\r\nContent-Length: '
                    + str(len(body)).encode()
                    + b'\r\n\r\n'
                    + body
                )
            self._reader.feed_data(resp)
            self._reader.feed_eof()

    async def scenario():
        async def fake_open(sock, **kw):
            reader = asyncio.StreamReader()
            return reader, _Docker1804Writer(reader)

        monkeypatch.setattr('asyncio.open_unix_connection', fake_open)
        return await de.create_exec('c1', ['bash'])

    assert asyncio.run(scenario()) == 'kylin-eid'
    assert sent[0].startswith(b'GET /version HTTP/1.1\r\n')
    assert sent[1].startswith(b'POST /v1.37/containers/c1/exec HTTP/1.1\r\n')
    assert de._API_PREFIX == '/v1.37'
    assert de._negotiated is True


def test_create_exec_non_201_raises():
    de._request = install_fake_request([], '400', b'{"message":"no such container"}')
    with pytest.raises(RuntimeError, match='create_exec'):
        asyncio.run(de.create_exec('c1', ['bash']))


def test_resize_exec_swallows_errors():
    # exec 已退出时 daemon 会 404/断连——resize 必须吞错不炸 WS 会话
    async def boom(method, path, body=None):
        raise OSError('stream gone')

    de._request = boom
    asyncio.run(de.resize_exec('eid', 120, 40))  # 不抛即通过


class _FakeWriter:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True

    async def wait_closed(self):
        return None

    def write(self, data):
        pass

    async def drain(self):
        return None


def test_attach_exec_101_returns_pair(monkeypatch):
    de._negotiated = True  # 预置协商完成态——attach 用例只关注 hijack 分派，不让 negotiate 消耗假流
    holder = {}

    async def scenario():
        reader = asyncio.StreamReader()
        reader.feed_data(b'HTTP/1.1 101 UPGRADED\r\nHost: docker\r\n\r\n')
        reader.feed_eof()
        writer = _FakeWriter()
        holder['w'] = writer
        calls = []

        async def fake_open(sock, **kw):
            calls.append(sock)
            return reader, writer

        monkeypatch.setattr('asyncio.open_unix_connection', fake_open)
        got_r, got_w = await de.attach_exec('eid')
        return calls, got_w

    calls, got_w = asyncio.run(scenario())
    assert got_w is holder['w']
    assert calls == [de.DOCKER_SOCK]


def test_attach_exec_rejects_non_upgrade(monkeypatch):
    holder = {}

    async def scenario():
        reader = asyncio.StreamReader()
        reader.feed_data(b'HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\n\r\n')
        reader.feed_eof()
        writer = _FakeWriter()
        holder['w'] = writer

        async def fake_open(sock, **kw):
            return reader, writer

        monkeypatch.setattr('asyncio.open_unix_connection', fake_open)
        await de.attach_exec('eid')

    with pytest.raises(RuntimeError, match='attach_exec'):
        asyncio.run(scenario())
    assert holder['w'].closed is True  # 失败路径必须关流


def test_attach_exec_writes_negotiated_prefix(monkeypatch):
    """hijack 的 start 请求行必须带协商出的 API 前缀。"""
    de._request = install_fake_request([], '200', resp=b'{"ApiVersion":"1.37"}')
    asyncio.run(de.negotiate())
    sent = []

    async def scenario():
        reader = asyncio.StreamReader()
        reader.feed_data(b'HTTP/1.1 101 UPGRADED\r\n\r\n')
        reader.feed_eof()
        writer = _FakeWriter()

        async def fake_open(sock, **kw):
            return reader, writer

        monkeypatch.setattr('asyncio.open_unix_connection', fake_open)
        orig_write = writer.write

        def spy(data):
            sent.append(data)
            orig_write(data)

        writer.write = spy
        await de.attach_exec('eid')

    asyncio.run(scenario())
    assert sent and sent[0].startswith(b'POST /v1.37/exec/eid/start')


def test_release_exec_sighups_running_process(monkeypatch):
    """断开收尾（2026-12-10）：exec 仍在运行 → 查宿主 pid 并发 SIGHUP。
    背景：Docker 无 exec kill 端点，客户端断开不终止 exec——不收尾则每开一次终端
    泄漏一个 bash（实测三种断开方式均残留；SIGHUP 后残留全部消失）。"""
    calls, sent = [], []
    de._request = install_fake_request(calls, '200', b'{"Running":true,"Pid":424242}')
    monkeypatch.setattr(de.os, 'kill', lambda pid, sig: sent.append((pid, sig)))
    asyncio.run(de.release_exec('e' * 32))
    # negotiate 幂等先行（calls[0]=/version），再查 exec 状态
    assert calls == [
        ('GET', '/version'),
        ('GET', '/exec/' + 'e' * 32 + '/json'),
    ]
    assert sent == [(424242, de.signal.SIGHUP)]


def test_release_exec_skips_when_not_running(monkeypatch):
    calls, sent = [], []
    de._request = install_fake_request(calls, '200', b'{"Running":false,"Pid":424242,"ExitCode":0}')
    monkeypatch.setattr(de.os, 'kill', lambda pid, sig: sent.append((pid, sig)))
    asyncio.run(de.release_exec('e' * 32))  # 用户已 exit：不再发信号
    assert sent == []
    # 缺 Pid / Pid 非法 → 不发
    de._request = install_fake_request(calls, '200', b'{"Running":true,"Pid":0}')
    asyncio.run(de.release_exec('e' * 32))
    assert sent == []


def test_release_exec_swallows_daemon_errors(monkeypatch):
    """收尾在 finally 里，任何失败都不能盖住主流程：404 / 坏 JSON / 连接错误一律吞。"""
    sent = []
    monkeypatch.setattr(de.os, 'kill', lambda pid, sig: sent.append((pid, sig)))
    for status, resp, exc in (
        ('404', b'{"message":"No such exec"}', None),  # daemon 重启后 exec 记录不在
        ('200', b'not-json', None),
        ('200', b'', OSError('sock unreachable')),
    ):
        calls = []
        de._request = install_fake_request(calls, status, resp, exc)
        asyncio.run(de.release_exec('e' * 32))  # 不抛
    assert sent == []


def test_interactive_shell_forces_utf8_locale_and_is_the_only_shell_recipe():
    """交互式 shell 必须带 UTF-8 locale：靶标镜像多不设 LANG，POSIX locale 下 readline 把中文
    输入当非法字节（响铃 + 吞整行，2026-12-15 容器终端实测）。两个终端入口都只能用这一份常量。"""
    from pathlib import Path

    assert 'TERM=xterm' in de.INTERACTIVE_SHELL
    assert 'LANG=C.UTF-8' in de.INTERACTIVE_SHELL
    assert 'LC_ALL=C.UTF-8' in de.INTERACTIVE_SHELL
    assert de.INTERACTIVE_SHELL[-1] == 'bash'
    root = Path(__file__).resolve().parents[1]
    for name in ('app.py', 'target_admin.py'):
        source = (root / name).read_text(encoding='utf-8')
        assert "'TERM=xterm', 'bash'" not in source, (
            f'{name} 仍在自行拼 shell 启动命令，应改用 docker_exec.INTERACTIVE_SHELL'
        )
        assert 'docker_exec.INTERACTIVE_SHELL' in source
