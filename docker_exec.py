"""Docker exec 终端通道（Docker API hijack 版，纯标准库零依赖）。

为什么不用 `docker exec` CLI：CLI 的 -t 给容器分配的 tty 尺寸固定 80x24 且
CLI 不暴露 exec id——没法调 resize 端点。API 路线 create_exec → start(hijack
raw 双向流) → resize 端点可随时改容器内 tty 尺寸，top/vim 收 SIGWINCH 自动
重画。netns/vcmd 路径不走这里（那边的 pty master ioctl 直接生效）。

API 版本协商（negotiate）：本模块实现的最高 API 是 1.44（docker 29.x 移除了更旧
版本的协商，最低只收 1.44）；所用端点（exec create / start hijack / resize）在
API 1.37（docker 18.04）即已存在。首次使用时问 daemon 支持到哪，取两者较小值
——同一份代码兼容 docker 29（协商出 1.44）与老 daemon（协商出其上限，如麒麟
docker 18.04 → 1.37，待部署实测确认）。
"""

import asyncio
import json
import logging
import os
import signal

logger = logging.getLogger('core.docker_exec')

DOCKER_SOCK = '/var/run/docker.sock'
_CLIENT_API = (1, 44)  # 本模块实现的最高 API 版本（docker 29 的最低接受值）
_API_PREFIX = f'/v{_CLIENT_API[0]}.{_CLIENT_API[1]}'  # negotiate() 成功后按 daemon 覆盖
_negotiated = False
_negotiate_lock: asyncio.Lock | None = None
# 交互式 shell 的启动命令（CORE docker 节点终端与独立容器终端共用）。必须显式给 UTF-8 locale：
# 靶标镜像基本不设 LANG（POSIX locale），readline 把多字节输入当非法字节——中文一敲就响铃并把
# 整行吞掉（2026-12-15 容器终端实测）。C.UTF-8 是 glibc 内置，不依赖镜像是否生成 locale。
# 个别老镜像没有 C.UTF-8 时 bash 只会在启动时打一行 setlocale 警告，不影响使用。
INTERACTIVE_SHELL = ['env', 'TERM=xterm', 'LANG=C.UTF-8', 'LC_ALL=C.UTF-8', 'bash']


async def negotiate() -> str:
    """与 daemon 协商 API 版本前缀，结果缓存（幂等、并发安全）。"""
    global _API_PREFIX, _negotiated, _negotiate_lock
    if _negotiated:
        return _API_PREFIX
    if _negotiate_lock is None:
        _negotiate_lock = asyncio.Lock()
    async with _negotiate_lock:
        if _negotiated:
            return _API_PREFIX
        try:
            status, data = await _request('GET', '/version')
            if status == '200':
                daemon = str(json.loads(data).get('ApiVersion', '') or '')
                dmaj, dmin = (int(x) for x in daemon.split('.')[:2])
                use = min(_CLIENT_API, (dmaj, dmin))
                _API_PREFIX = f'/v{use[0]}.{use[1]}'
                _negotiated = True
                logger.info('docker API 前缀协商结果: %s', _API_PREFIX)
            else:
                logger.warning('docker /version 返回 HTTP %s, API 前缀暂用 %s', status, _API_PREFIX)
        except Exception as e:
            logger.warning('docker API 版本协商失败(%s), API 前缀暂用 %s', e, _API_PREFIX)
        return _API_PREFIX


async def _request(method: str, path: str, body: bytes | None = None):
    """unix socket 上的裸 HTTP 请求（一次性连接，读完整响应）。"""
    reader, writer = await asyncio.open_unix_connection(DOCKER_SOCK)
    payload = body or b''
    # /version 用于首次版本协商，必须无版本前缀：老 daemon（如麒麟 Docker 18.04，最高 1.37）
    # 收到 /v1.44/version 会直接返回 400（client version too new）导致协商失败
    target = path if path == '/version' else f'{_API_PREFIX}{path}'
    head = (
        f'{method} {target} HTTP/1.1\r\n'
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
    await negotiate()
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
    await negotiate()
    try:
        await _request('POST', f'/exec/{exec_id}/resize?w={cols}&h={rows}', b'{}')
    except Exception:
        pass  # exec 已退出时 resize 会 404, 忽略


async def attach_exec(exec_id: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """hijack exec 双向流：101 UPGRADED 后同一连接即 raw 字节流（Tty 模式无多路复用）。"""
    await negotiate()
    reader, writer = await asyncio.open_unix_connection(DOCKER_SOCK)
    body = b'{"Detach":false,"Tty":true}'
    head = (
        f'POST {_API_PREFIX}/exec/{exec_id}/start HTTP/1.1\r\n'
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


async def release_exec(exec_id: str) -> None:
    """终端断开收尾：终止 exec 进程。

    Docker 没有 exec kill 端点，且客户端断开不会终止 exec 进程（2026-12-10 实测：正常
    关闭、RST 断开、旧 `docker exec -it` CLI 被 kill，三种方式容器内 bash 均残留）。不收尾
    则每开一次终端泄漏一个 bash，其前台 top/nmap 等也一直跑。这里对 exec 进程（宿主 pid）
    发 SIGHUP——等价关掉终端窗口：交互 bash 自行 HUP 各作业后退出，nohup 启动的作业按
    Unix 语义保留。GET 与 kill 之间进程退出且 pid 被复用的窗口为毫秒级，不作额外防护。
    """

    try:
        await negotiate()  # 幂等（create_exec 时已协商）；前缀须与创建时一致
        status, data = await _request('GET', f'/exec/{exec_id}/json')
        if status != '200':
            return  # exec 记录不在（daemon 重启等）：进程已不在，无需收尾
        info = json.loads(data)
        pid = int(info.get('Pid') or 0)
        if info.get('Running') and pid > 0:
            os.kill(pid, signal.SIGHUP)
            logger.info('docker exec %s 已收尾 (SIGHUP pid=%d)', exec_id[:12], pid)
    except ProcessLookupError:
        pass  # 查询与发信号之间进程已退出
    except Exception as e:
        logger.warning('docker exec 收尾失败(%s): %s', exec_id[:12], e)
