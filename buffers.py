"""Bound PTY buffering with backpressure instead of dropping terminal bytes."""

import asyncio
import fcntl
import json
import struct
import termios

INIT_COLS, INIT_ROWS = 80, 24


def set_winsize(master_fd, cols: int, rows: int) -> None:
    """设置 PTY 窗口尺寸(内核随即向前台进程组发 SIGWINCH, top/vim 自动重画)。"""
    cols = max(2, min(int(cols), 500))
    rows = max(2, min(int(rows), 200))
    fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))


def decode_resize_frame(payload: bytes) -> tuple[int, int] | None:
    """解析前端发来的二进制控制帧 {"type":"resize","cols":N,"rows":N}。

    键盘输入走文本帧、resize 走二进制帧, 协议级零冲突; 非法帧返回 None 忽略。
    """
    try:
        ctrl = json.loads(payload.decode())
    except Exception:
        return None
    if not isinstance(ctrl, dict) or ctrl.get('type') != 'resize':
        return None
    try:
        return int(ctrl['cols']), int(ctrl['rows'])
    except (KeyError, TypeError, ValueError):
        return None


class PtyQueue(asyncio.Queue):
    def __init__(self, loop, fd):
        super().__init__(maxsize=128)
        self.loop, self.fd, self.callback = loop, fd, None
        self.paused = False

    def put_nowait(self, item):
        super().put_nowait(item)
        if self.full() and self.callback:
            self.loop.remove_reader(self.fd)
            self.paused = True

    async def get(self):
        item = await super().get()
        if self.paused and self.qsize() < 64:
            self.loop.add_reader(self.fd, self.callback)
            self.paused = False
        return item
