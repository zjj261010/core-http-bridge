#!/bin/bash
# 级联第四步——全量覆盖包（= staging 整目录）+ 旧全量包迁档（禁删只迁）+ 外层哈希两件重写。
# 增量更新包已于 2026-12-24 退役（update-20261208-r2 停在 c3f480b，迁 _archived/），不再进外层哈希。
# 环境变量：NEW OLD DATE 必填；OFF / ARC 可覆盖。build_final_bundle.sh 之后跑。
set -euo pipefail
: "${NEW:?缺 NEW}"; : "${OLD:?缺 OLD}"; : "${DATE:?缺 DATE}"
OFF=${OFF:-/opt/artifacts/core-drill/offline}
ARC=${ARC:-/opt/artifacts/core-drill/_archived}
STAGE=bridge-v1.3-$NEW
OLD_TGZ=$(cd "$OFF" && ls core-bridge-full-"$OLD"-*.tar.gz)
OUT=core-bridge-full-$NEW-${DATE//-/}.tar.gz

# 1) 全量覆盖包
test -d "$OFF/$STAGE"
tar czf "$OFF/$OUT" -C "$OFF" "$STAGE"
ls -lh --time-style=long-iso "$OFF/$OUT"
echo "包内成员数: $(tar tzf "$OFF/$OUT" | wc -l)"

# 2) 旧全量包迁档（归档区已有同名则中止，不覆盖）
test ! -e "$ARC/$OLD_TGZ" || { echo "归档区已有 $OLD_TGZ，中止"; exit 1; }
mv "$OFF/$OLD_TGZ" "$ARC/"
echo "旧包已迁档: _archived/$OLD_TGZ"

# 3) 外层哈希两件（总成 / 全量）——在 offline 目录内取相对名
cd "$OFF"
{
  sha256sum core-drill-offline-final-20261125.tar.gz
  sha256sum "$OUT"
} > SHA256SUMS-final.txt
cat SHA256SUMS-final.txt
sha256sum -c SHA256SUMS-final.txt
