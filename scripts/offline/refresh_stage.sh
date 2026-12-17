#!/bin/bash
# 级联第二步——staging 刷新到 HEAD：git archive 重切 src → 打包副本测试 → 版本标 / 升级说明条目
# → 改名 → 重生成内清单 → 校验
# 环境变量：NEW（新锚）OLD（上一交付锚）DATE（YYYY-MM-DD）必填；NOTES 默认 scripts/offline/notes/<DATE 去横线>.md；
#           PYTEST 可覆盖级联说明里的 @pytest；REPO / OFF 可覆盖默认路径。
# 规矩：打包副本测试在临时副本上跑（staging 里不跑——残留 pyc 会让清单 / 实物错位）；改名放在所有旧目录引用之后。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
: "${NEW:?缺 NEW（新锚）}"; : "${OLD:?缺 OLD（上一交付锚）}"; : "${DATE:?缺 DATE（YYYY-MM-DD）}"
REPO=${REPO:-/opt/core-http-bridge}
OFF=${OFF:-/opt/artifacts/core-drill/offline}
OLD_DIR=$OFF/bridge-v1.3-$OLD
NEW_DIR=$OFF/bridge-v1.3-$NEW
NOTES=${NOTES:-$HERE/notes/${DATE//-/}.md}
field() { python3 "$HERE/round_notes.py" "$NOTES" "$1" "$NEW" "$OLD" "$DATE"; }
python3 "$HERE/round_notes.py" "$NOTES" --check "$NEW" "$OLD" "$DATE"
PYTEST_N=${PYTEST:-$(field pytest)}
MOCK=$(field mock)

test -d "$OLD_DIR" || { echo "旧主包目录不存在: $OLD_DIR"; exit 1; }
test ! -e "$NEW_DIR" || { echo "新主包目录已存在: $NEW_DIR"; exit 1; }
cd "$REPO"
test "$(git rev-parse --short HEAD)" = "$NEW" || { echo "HEAD 不是 $NEW"; exit 1; }
# 已跟踪文件必须干净（未跟踪文件不进 git archive，不影响"包内 src ≡ HEAD"，不拦）
DIRTY=$(git -c core.quotepath=false status --porcelain --untracked-files=no || true)
test -z "$DIRTY" || { echo '已跟踪文件有未提交改动'; echo "$DIRTY"; exit 1; }

# 1) git archive 重切 src（零 pyc / 日志残留；未跟踪文件天然不入）
rm -rf /tmp/stage_src_new && mkdir -p /tmp/stage_src_new
git archive HEAD | tar x -C /tmp/stage_src_new
rm -rf "$OLD_DIR/src" && mv /tmp/stage_src_new "$OLD_DIR/src"
echo "src 文件数: $(find "$OLD_DIR/src" -type f | wc -l)"
# src 内不得有任何写死的主包目录锚（本行的正则字面量带反斜杠，不会自匹配）
test "$(grep -rlE 'bridge-v1\.3-[0-9a-f]{7}' "$OLD_DIR/src" | wc -l)" = 0 && echo 'src 内无写死的主包目录锚'

# 1b) 打包副本单元测试（临时副本）
rm -rf /tmp/stage_test_src && cp -a "$OLD_DIR/src" /tmp/stage_test_src
RESULT=$(cd /tmp/stage_test_src && PYTHONDONTWRITEBYTECODE=1 /opt/core/venv/bin/python -m pytest tests/ -q -p no:cacheprovider 2>&1 | tail -1)
rm -rf /tmp/stage_test_src
echo "打包副本单元测试: $RESULT"
case "$RESULT" in "$PYTEST_N passed"*) ;; *) echo "打包副本测试未全过（期望 $PYTEST_N passed），中止"; exit 1;; esac

# 2) 版本标：install.sh 一处 + 升级说明（旧串必须恰好出现一次；条目来自级联说明 @entries）
OLD_MARK=$(grep -oE 'bridge-v1\.3-[0-9a-f]{7} \([0-9-]+\)' "$OLD_DIR/install.sh")
test "$(printf '%s\n' "$OLD_MARK" | wc -l)" = 1 || { echo 'install.sh 版本标不是恰好一处'; exit 1; }
python3 - "$OLD_DIR/install.sh" "$OLD_MARK" "bridge-v1.3-$NEW ($DATE)" <<'PYEOF'
import sys

path, old, new = sys.argv[1:4]
t = open(path, encoding='utf-8').read()
assert t.count(old) == 1, 'install.sh 版本标未恰好出现一次: ' + old
open(path, 'w', encoding='utf-8').write(t.replace(old, new, 1))
print('install.sh 版本标:', old, '→', new)
PYEOF
NEW="$NEW" OLD="$OLD" DATE="$DATE" NOTES="$NOTES" PYTEST_N="$PYTEST_N" MOCK="$MOCK" python3 "$HERE/refresh_notes.py" "$OLD_DIR/升级说明.md"
test "$(grep -c "$OLD" "$OLD_DIR/install.sh" || true)" = 0

# 3) 改名（放在所有 $OLD_DIR 引用之后）
mv "$OLD_DIR" "$NEW_DIR"

# 4) 重生成内清单
python3 - "$NEW_DIR" <<'PYEOF'
import hashlib
import os
import sys

B = sys.argv[1]
lines = []
for root, dirs, files in os.walk(B):
    dirs[:] = [d for d in dirs if d not in ('__pycache__', '.pytest_cache')]
    for f in files:
        fp = os.path.join(root, f)
        rel = os.path.relpath(fp, B)
        if f == 'SHA256SUMS.txt' or f.endswith('.pyc'):
            continue
        lines.append(hashlib.sha256(open(fp, 'rb').read()).hexdigest() + '  ' + rel)
lines.sort(key=lambda l: l.split('  ', 1)[1])
open(os.path.join(B, 'SHA256SUMS.txt'), 'w').write('\n'.join(lines) + '\n')
print('staging 内清单', len(lines), '条')
PYEOF

# 5) 校验（计数为 0 时 grep 退出码 1，一律 || true 兜底）
cd "$NEW_DIR"
CHECK=/tmp/stage_check_$NEW.txt
sha256sum -c SHA256SUMS.txt > "$CHECK" 2>&1 || true
FAILED=$(grep -cv ': OK$' "$CHECK" || true)
MALFORMED=$(grep -cvE '^[0-9a-f]{64}  ' SHA256SUMS.txt || true)
echo "staging 校验失败数: $FAILED / 清单格式异常行: $MALFORMED"
test "$FAILED" = 0 && test "$MALFORMED" = 0
echo "✓ staging 就绪: $(basename "$NEW_DIR")"
echo "旧版本号残留: $(grep -c "$OLD" 升级说明.md install.sh || true)"
echo "pyc 残留: $(find . -name '*.pyc' | wc -l)"
