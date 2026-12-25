#!/usr/bin/env bash
# 级联外——WG 现场验证一站包:全量覆盖包 + wireguard 备件 + 现场说明文档。
# 用途:内网麒麟宿主已有部署,一个包带齐 P2 现场验证所需(代码升级 + 两端装件 + 说明)。
# 前置:refresh_stage.sh 与 build_full_package.sh 已在当前锚成功跑过。
# 环境变量 NEW(锚)/DATE(YYYY-MM-DD) 必填;OFF/REPO 可覆盖。
set -euo pipefail
: "${NEW:?缺 NEW(锚)}"; : "${DATE:?缺 DATE(YYYY-MM-DD)}"
OFF=${OFF:-/opt/artifacts/core-drill/offline}
REPO=${REPO:-/opt/core-http-bridge}
FULL_TGZ=$(cd "$OFF" && ls core-bridge-full-"$NEW"-*.tar.gz)
OUT=$OFF/core-bridge-wg-field-$NEW-${DATE//-/}.tar.gz
SPARE=$OFF/wireguard-备件-20261224
DOC=$REPO/docs/真机接入-WG现场验证包说明.md
INNER=core-bridge-wg-field-$NEW

test -f "$OFF/$FULL_TGZ" || { echo "全量包不存在: $FULL_TGZ"; exit 1; }
test -d "$SPARE" || { echo "备件目录不存在: $SPARE"; exit 1; }
test -f "$DOC" || { echo "说明文档不存在(权威源在仓库 docs): $DOC"; exit 1; }

rm -rf /tmp/wg_field && mkdir -p "/tmp/wg_field/$INNER"
T="/tmp/wg_field/$INNER"
cp "$DOC" "$T/现场验证说明.md"
if [ "${TRIM_DOCS:-0}" = 1 ]; then
  # TRIM_DOCS=1:升级载体由 staging 现切、去掉 src/docs(截图类资源,5.4M)——部署 rsync --delete
  # 会同步移除现场树的 docs/(功能零影响,需要完整树改用规范全量包)。内清单按裁后树重生成。
  STAGE_COPY=/tmp/wg_field_stage
  rm -rf "$STAGE_COPY" && mkdir -p "$STAGE_COPY"
  cp -a "$OFF/bridge-v1.3-$NEW" "$STAGE_COPY/bridge-v1.3-$NEW"
  rm -rf "$STAGE_COPY/bridge-v1.3-$NEW/src/docs"
  (cd "$STAGE_COPY/bridge-v1.3-$NEW" && python3 - "$STAGE_COPY/bridge-v1.3-$NEW" <<'PYEOF'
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
print('裁剪树内清单', len(lines), '条')
PYEOF
  )
  tar czf "$T/bridge-v1.3-$NEW.tar.gz" -C "$STAGE_COPY" "bridge-v1.3-$NEW"
  rm -rf "$STAGE_COPY"
else
  cp "$OFF/$FULL_TGZ" "$T/"
fi
cp -r "$SPARE" "$T/wireguard-备件-20261224"

# 外层哈希清单(逐成员,不含自身)——现场解包后 sha256sum -c 全数 OK
(cd "$T" && find . -type f ! -name 'SHA256SUMS.txt' | sed 's|^\./||' | sort |
  while read -r f; do printf '%s  %s\n' "$(sha256sum "$f" | cut -d' ' -f1)" "$f"; done) \
  > "$T/SHA256SUMS.txt"

tar czf "$OUT" -C /tmp/wg_field "$INNER"
rm -rf /tmp/wg_field
echo "== 成员 ==" && tar tzf "$OUT"
echo "== 哈希 ==" && ls -lh "$OUT" && sha256sum "$OUT"
