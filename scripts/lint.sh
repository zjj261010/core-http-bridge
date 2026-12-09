#!/bin/bash
# 风格/正确性检查入口（2026-12-09 立约）。
# ruff 安装在维护工具目录（AGENTS.md 约定 ~/.local/share/core-http-bridge/tools/python-deps），
# 不进 CORE 运行 venv——它是开发工具，不是运行依赖。
# 重装（有网时）： /opt/core/venv/bin/pip install --target ~/.local/share/core-http-bridge/tools/python-deps \
#                  ruff -i https://mirrors.aliyun.com/pypi/simple/ --no-deps
# （默认 pip 源 mirrors.cloud.aliyuncs.com 是阿里云内网镜像，本机不在其内网时不可达，须显式 -i 公网源）
VENV=${VENV:-/opt/core/venv}
DEPS="$HOME/.local/share/core-http-bridge/tools/python-deps"
export PYTHONPATH="$DEPS${PYTHONPATH:+:$PYTHONPATH}"
cd "$(dirname "$0")/.."
if "$VENV/bin/python" -m ruff --version >/dev/null 2>&1; then
    "$VENV/bin/python" -m ruff check . || exit 1
    # 格式闸门（2026-12-09 风格统一后固化）：排版漂移在提交前被拦。
    # 漂移修复：直接跑 ruff format <file>（或全量 ruff format .）
    exec "$VENV/bin/python" -m ruff format --check .
else
    echo 'ruff 不可用（安装命令见本脚本头注）。当前降级：仅语法编译检查。'
    "$VENV/bin/python" -m compileall -q . && echo '✓ 语法编译通过'
fi
