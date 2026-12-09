"""Docker exec 终端通道（Docker API hijack 版，纯标准库零依赖）。

为什么不用 `docker exec` CLI：CLI 的 -t 给容器分配的 tty 尺寸固定 80x24 且
CLI 不暴露 exec id——没法调 resize 端点。API 路线 create_exec → start(hijack
raw 双向流) → resize 端点可随时改容器内 tty 尺寸，top/vim 收 SIGWINCH 自动
重画。netns/vcmd 路径不走这里（那边的 pty master ioctl 直接生效）。

API 版本固定 v1.44：docker 29.x 最低支持 1.44，旧版本协商已移除。
"""

import asyncio
import json

API_PREFIX = '/v1.44'
DOCKER_SOCK = '/var/run/docker.sock'


async def _request(method: str, path: str, body: bytes | None = None):
    """unix socket 上的裸 HTTP 请求（一次性连接，读完整响应）。"""
    reader, writer = await asyncio.open_unix_connection(DOCKER_SOCK)
    payload = body or b''
    head = (
        f'{method} {API_PREFIX}{path} HTTP/1.1\r\n'
        'Host: docker\r\n'
        'Content-Type: application/json\r\n'
        f'Content-Length: {len(payload)}\r\n'
        '\r\n'
    ).encode()
    writer.write(head + payload)
    await writer.drain()
    status_line = await reader.readline()
    status = status_line.split()[1].decode() if status_line else '000'
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if line in (b'\r\n', b''):
            break
        key, _, val = line.partition(b':')
        headers[key.strip().lower().decode()] = val.strip().decode()
    data = b''
    if 'content-length' in headers:
        data = await reader.readexactly(int(headers['content-length']))
    elif headers.get('transfer-encoding', '').lower() == 'chunked':
        while True:
            size = int(await reader.readline() or b'0', 16)
            if size == 0:
                await reader.readline()
                break
            data += await reader.readexactly(size)
            await reader.readline()
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return status, data


async def create_exec(container: str, cmd: list[str]) -> str:
    """创建 exec 实例（Tty 模式），返回 exec_id。"""
    body = json.dumps(
        {
            'AttachStdin': True,
            'AttachStdout': True,
            'AttachStderr': True,
            'Tty': True,
            'Cmd': cmd,
        }
    ).encode()
    status, data = await _request('POST', f'/containers/{container}/exec', body)
    if status != '201':
        raise RuntimeError(f'docker create_exec 失败: HTTP {status} {data[:200]!r}')
    return json.loads(data)['Id']


async def resize_exec(exec_id: str, cols: int, rows: int) -> None:
    """调整 exec tty 尺寸（容器内前台进程收到 SIGWINCH 自动重画）。"""
    try:
        await _request('POST', f'/exec/{exec_id}/resize?w={cols}&h={rows}', b'{}')
    except Exception:
        pass  # exec 已退出时 resize 会 404, 忽略


async def attach_exec(exec_id: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """hijack exec 双向流：101 UPGRADED 后同一连接即 raw 字节流（Tty 模式无多路复用）。"""
    reader, writer = await asyncio.open_unix_connection(DOCKER_SOCK)
    body = b'{"Detach":false,"Tty":true}'
    head = (
        f'POST {API_PREFIX}/exec/{exec_id}/start HTTP/1.1\r\n'
        'Host: docker\r\n'
        'Content-Type: application/json\r\n'
        f'Content-Length: {len(body)}\r\n'
        'Connection: Upgrade\r\n'
        'Upgrade: tcp\r\n'
        '\r\n'
    ).encode()
    writer.write(head + body)
    await writer.drain()
    status = (await reader.readline()).decode().strip()
    while True:
        line = await reader.readline()
        if line in (b'\r\n', b''):
            break
    if '101' not in status:
        writer.close()
        raise RuntimeError(f'docker attach_exec 失败: {status}')
    return reader, writer
