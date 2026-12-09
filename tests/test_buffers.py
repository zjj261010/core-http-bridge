"""buffers.py resize 助手单测（2026-12-09 终端尺寸自适应配套）。

decode_resize_frame: 二进制控制帧解析（键盘文本帧之外的控制通道，协议级零冲突）。
set_winsize: 真 pty 上验证 master 设置 → slave 读回（含 clamp 边界）。
"""

import fcntl
import pty
import struct
import termios

import pytest

import buffers


def test_decode_normal_frame():
    payload = b'{"type":"resize","cols":120,"rows":40}'
    assert buffers.decode_resize_frame(payload) == (120, 40)


def test_decode_accepts_string_numbers():
    # int() 容忍字符串数字——前端若发字符串也能落地
    assert buffers.decode_resize_frame(b'{"type":"resize","cols":"80","rows":"24"}') == (80, 24)


@pytest.mark.parametrize(
    'payload',
    [
        b'not json at all',  # 非 JSON
        b'[1,2,3]',  # JSON 但非 dict
        b'{"type":"focus","cols":1,"rows":1}',  # type 不符
        b'{"type":"resize"}',  # 缺 cols/rows
        b'{"type":"resize","cols":"abc","rows":24}',  # 非数字
        b'',  # 空帧
    ],
)
def test_decode_rejects(payload):
    assert buffers.decode_resize_frame(payload) is None


def test_init_defaults():
    assert (buffers.INIT_COLS, buffers.INIT_ROWS) == (80, 24)


def test_set_winsize_roundtrip():
    master, slave = pty.openpty()
    try:
        buffers.set_winsize(master, 120, 40)
        got = struct.unpack(
            'HHHH', fcntl.ioctl(slave, termios.TIOCGWINSZ, struct.pack('HHHH', 0, 0, 0, 0))
        )
        assert got == (40, 120, 0, 0)  # 行, 列
    finally:
        for fd in (master, slave):
            try:
                import os

                os.close(fd)
            except OSError:
                pass


def test_set_winsize_clamps():
    master, slave = pty.openpty()
    try:
        buffers.set_winsize(master, 1, 0)  # 低于下限 → 2
        got = struct.unpack(
            'HHHH', fcntl.ioctl(slave, termios.TIOCGWINSZ, struct.pack('HHHH', 0, 0, 0, 0))
        )
        assert got[:2] == (2, 2)
        buffers.set_winsize(master, 9999, 9999)  # 高于上限 → 500/200
        got = struct.unpack(
            'HHHH', fcntl.ioctl(slave, termios.TIOCGWINSZ, struct.pack('HHHH', 0, 0, 0, 0))
        )
        assert got[:2] == (200, 500)
    finally:
        for fd in (master, slave):
            try:
                import os

                os.close(fd)
            except OSError:
                pass


def test_set_winsize_rejects_non_numeric():
    master, slave = pty.openpty()
    try:
        with pytest.raises((ValueError, TypeError)):
            buffers.set_winsize(master, 'wide', 24)
    finally:
        for fd in (master, slave):
            try:
                import os

                os.close(fd)
            except OSError:
                pass
