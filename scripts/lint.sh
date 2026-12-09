#!/bin/bash
# 风格/正确性检查入口（2026-12-09 立约）。
# ruff 本体暂未装入 CORE venv（构建环境离线）——配置已就位（ruff.toml），
# 有网时 `pip install ruff` 或离线 wheel 装入后，本脚本即为唯一检查入口。
VENV=${VENV:-/opt/core/venv}
if "$VENV/bin/python" -m ruff --version >/dev/null 2>&1; then
    cd "$(dirname "$0")/.." && exec "$VENV/bin/python" -m ruff check .
else
    echo 'ruff 未安装（配置见 ruff.toml，安装说明见本脚本头注）。'
    echo '当前可用的最小检查：python 语法编译（不含未定义名/未使用导入）。'
    cd "$(dirname "$0")/.."
    "$VENV/bin/python" -m compileall -q . && echo '✓ 语法编译通过'
fi
