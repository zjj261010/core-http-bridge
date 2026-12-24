#!/usr/bin/env bash
# 级联第三步——打单体总成（多 -C 拼装，零临时副本）+ 重写外层清单 SHA256SUMS.txt。
# 环境变量：NEW（新锚）必填；OFF / IMG 可覆盖默认路径。refresh_stage.sh 成功后才能跑。
# 两道闸：offline 下主包目录必须唯一；image-imports 不得有非 tar.gz 的暂存残留（上传测试会落在那里）。
set -euo pipefail
: "${NEW:?缺 NEW（新锚）}"
OFF=${OFF:-/opt/artifacts/core-drill/offline}
IMG=${IMG:-/opt/artifacts/core-drill/image-imports}
OUT=$OFF/core-drill-offline-final-20261125.tar.gz
SUMS=$OFF/SHA256SUMS.txt
STAGE=bridge-v1.3-$NEW

# ── 1. 哈希清单（bundle 内相对路径；排除 __pycache__/*.pyc）──
: > "$SUMS"
sum_tree() { # $1=源根  $2=bundle 内前缀
  (cd "$1" && find . -type f \
     ! -path '*/__pycache__/*' ! -name '*.pyc' ! -path '*/.pytest_cache/*' ! -name 'SHA256SUMS.txt' \
     | sed 's|^\./||' | sort | while read -r f; do
       printf '%s  %s\n' "$(sha256sum "$f" | cut -d' ' -f1)" "$2$f"
     done) >> "$SUMS"
}
printf '%s  %s\n' "$(sha256sum "$OFF/README-安装指引.md" | cut -d' ' -f1)" 'README-安装指引.md' >> "$SUMS"
printf '%s  %s\n' "$(sha256sum "$OFF/README-传输分册.md" | cut -d' ' -f1)" 'README-传输分册.md' >> "$SUMS"
printf '%s  %s\n' "$(sha256sum "$OFF/现场安装手册.md" | cut -d' ' -f1)" '现场安装手册.md' >> "$SUMS"
sum_tree "$OFF/$STAGE"                 "$STAGE/"
sum_tree "$IMG"                        'image-imports/'
sum_tree "$OFF/rules"                  'rules/'
sum_tree "$OFF/core-network-tools-kylinv10" 'core-network-tools-kylinv10/'
sum_tree "$OFF/wireguard-备件-20261224" 'wireguard-备件-20261224/'
sum_tree "$OFF/docs"                   'docs/'
wc -l "$SUMS"

# ── 2. 打 tar.gz ──
test -d "$OFF/$STAGE"
test "$(ls -d "$OFF"/bridge-v1.3-* | wc -l)" = 1 || { echo 'offline 下主包目录不唯一'; ls -d "$OFF"/bridge-v1.3-*; exit 1; }
test "$(ls "$IMG" | grep -vc '\.tar\.gz$' || true)" = 0 || { echo 'image-imports 有非包文件（暂存残留）'; ls "$IMG" | grep -v '\.tar\.gz$'; exit 1; }
tar czf "$OUT" \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' --exclude='src/SHA256SUMS.txt' \
  -C "$OFF" 'README-安装指引.md' 'README-传输分册.md' '现场安装手册.md' \
  -C "$OFF" SHA256SUMS.txt \
  -C "$OFF" "$STAGE" \
  -C "$OFF" rules \
  -C "$OFF" core-network-tools-kylinv10 \
  -C "$OFF" wireguard-备件-20261224 \
  -C "$OFF" docs \
  -C /opt/artifacts/core-drill image-imports
ls -lh "$OUT"
sha256sum "$OUT"
