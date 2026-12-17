#!/bin/bash
# 级联第五步——离线包复验：解包逐文件校验 + 文档与版本标 + src ≡ HEAD + 包内自检 + 全量包对账 + 迁档 + 外层哈希。
# 环境变量：NEW OLD DATE 必填；NOTES 默认 scripts/offline/notes/<DATE 去横线>.md；REPO / OFF / ARC 可覆盖。
# 每项检查显式判定，失败立即中止并说明是哪一项。数值先算进变量再比对（不嵌字符串、不转义）；
# 计数为 0 时 grep 退出码 1，一律 || true 兜底。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
: "${NEW:?缺 NEW}"; : "${OLD:?缺 OLD}"; : "${DATE:?缺 DATE}"
REPO=${REPO:-/opt/core-http-bridge}
OFF=${OFF:-/opt/artifacts/core-drill/offline}
ARC=${ARC:-/opt/artifacts/core-drill/_archived}
NOTES=${NOTES:-$HERE/notes/${DATE//-/}.md}
field() { python3 "$HERE/round_notes.py" "$NOTES" "$1" "$NEW" "$OLD" "$DATE"; }
PYTEST_N=$(field pytest)
MOCK=$(field mock)
OPENAPI_N=$(field openapi)
STAGE=bridge-v1.3-$NEW
FULL=core-bridge-full-$NEW-${DATE//-/}.tar.gz
OLDFULL=$(cd "$OFF" >/dev/null 2>&1 && ls core-bridge-full-"$OLD"-*.tar.gz 2>/dev/null || (cd "$ARC" && ls core-bridge-full-"$OLD"-*.tar.gz))
V=/tmp/verify_final_$NEW
VF=/tmp/verify_full_$NEW
T=/tmp/v_$NEW

ck() { # $1=检查项描述  其余=直接执行的命令
  local desc=$1; shift
  if "$@"; then echo "✓ $desc"; else echo "✗ 失败：$desc" >&2; exit 1; fi
}
ck_empty() { # $1=检查项描述  $2=应为空的临时文件
  if [ -s "$2" ]; then echo "✗ 失败：$1" >&2; sed 's/^/     /' "$2" >&2; exit 1; fi
  echo "✓ $1"
}

rm -rf "$V" "$VF" && mkdir -p "$V" "$VF"

echo "── 总成：解包逐文件校验 ──"
tar xzf "$OFF/core-drill-offline-final-20261125.tar.gz" -C "$V"
cd "$V"
TOTAL=$(wc -l < SHA256SUMS.txt)
MALFORMED=$(grep -cvE '^[0-9a-f]{64}  ' SHA256SUMS.txt || true)
echo "顶层清单 $TOTAL 行"
ck "清单行格式全部合法（实测异常 $MALFORMED）" test "$MALFORMED" = 0
sha256sum -c SHA256SUMS.txt > ${T}_check.txt 2>&1 || true
OKN=$(grep -c ': OK$' ${T}_check.txt || true)
BADN=$(grep -cv ': OK$' ${T}_check.txt || true)
ck "顶层清单 $TOTAL 行逐文件校验全 OK（实测 OK $OKN / 失败 $BADN）" test "$OKN" = "$TOTAL"
ck "校验失败数 0（实测 $BADN）" test "$BADN" = 0
PYC=$(find . -name '*.pyc' | wc -l)
ck "包内 pyc 残留 0（实测 $PYC）" test "$PYC" = 0
find . -type f | sed 's|^\./||' | sort > ${T}_files.txt
cut -c67- SHA256SUMS.txt | sort > ${T}_manifest.txt
comm -23 ${T}_files.txt ${T}_manifest.txt > ${T}_extra.txt   # 包内有、清单没有
comm -13 ${T}_files.txt ${T}_manifest.txt > ${T}_absent.txt  # 清单有、包内没有
printf '%s\n' 'SHA256SUMS.txt' "$STAGE/SHA256SUMS.txt" | sort > ${T}_expect.txt
echo "包内实物 $(wc -l < ${T}_files.txt) 个；清单外文件（应为两份清单自身）："
sed 's/^/    /' ${T}_extra.txt
ck "清单外的文件只有两份清单自身（顶层清单 + 主包内清单）" diff ${T}_extra.txt ${T}_expect.txt
ck_empty "清单里的文件包内全部实存" ${T}_absent.txt

echo "─ 总成：包内文档与版本标 ──"
python3 "$HERE/docs_drift_check.py"
ck "包内 接口文档-外部调用版 ≡ 仓库版" cmp docs/接口文档-外部调用版.md "$REPO/docs/接口文档-外部调用版.md"
ck "包内 交付总清单 ≡ offline 顶层那份" cmp docs/交付总清单.md "$OFF/交付总清单.md"
for f in docs/交付总清单.md "$STAGE/install.sh" "$STAGE/升级说明.md" "$OFF/SHA256SUMS-final.txt"; do
  # 这些文件里不得出现当前锚以外的主包目录锚（哈希文件本就不含锚，所以只查"无其它"，不强求"有当前"）
  grep -ohE 'bridge-v1\.3-[0-9a-f]{7}' "$f" | sort -u | grep -v "^bridge-v1\.3-$NEW$" > ${T}_stale.txt || true
  ck_empty "$f 无当前锚以外的主包目录锚" ${T}_stale.txt
done
echo "bridge-v1.3-$NEW" > ${T}_anchor_new.txt
# 本轮条目：级联说明里每条 @entries 的首个加粗短语都必须在升级说明里
grep -oE '\*\*[^*]+\*\*' <<<"$(field entries)" | sed 's/^\*\*//; s/\*\*$//' | sort -u > ${T}_entry_phrases.txt
echo "本轮升级说明条目应含（$(wc -l < ${T}_entry_phrases.txt) 个短语）："; sed 's/^/    /' ${T}_entry_phrases.txt
while read -r phrase; do
  test -n "$phrase" || continue
  ck "升级说明含条目「$phrase」" grep -qF "$phrase" "$STAGE/升级说明.md"
done < ${T}_entry_phrases.txt
ck "升级说明含 $PYTEST_N 项测试口径" grep -q "$PYTEST_N 项单元测试" "$STAGE/升级说明.md"
ck "升级说明含 mock-DOM $MOCK 口径" grep -q "mock-DOM 前端$MOCK" "$STAGE/升级说明.md"
ck "交付总清单锚为 $NEW" grep -q "$NEW" docs/交付总清单.md
ck "交付总清单测试口径为 $PYTEST_N 项 + $MOCK" grep -q "$PYTEST_N 项测试 + mock-DOM $MOCK" docs/交付总清单.md

echo "─ 总成：去锚化契约 ──"
ck "包根 现场安装手册 ≡ 仓库权威源" cmp 现场安装手册.md "$REPO/docs/现场安装手册.md"
ck "包内 docs/现场安装手册 ≡ 仓库权威源" cmp docs/现场安装手册.md "$REPO/docs/现场安装手册.md"
n=$(grep -c 'cd /opt/drill-offline/bridge-v1.3-\*' 现场安装手册.md || true)
ck "手册 §2 进入主包目录用通配符（实测 $n 处）" test "$n" = 1
n=$(grep -c 'bridge-v1.3-\*/src/scripts/offline-check.py --network-tools' 现场安装手册.md || true)
ck "手册 §6 自检路径用通配符（实测 $n 处）" test "$n" = 1
grep -rE 'workbench\.css\?v=' 现场安装手册.md docs/*.md > ${T}_cssver.txt || true
ck_empty "交付文档不再写死 workbench.css 版本号" ${T}_cssver.txt
grep -rl 'MEASURED_TABLE_PLACEHOLDER' docs/ 现场安装手册.md > ${T}_placeholder.txt || true
ck_empty "文档无未替换的占位符" ${T}_placeholder.txt
ck "README-安装指引 指向交付总清单取提交号" grep -q '《交付总清单.md》' README-安装指引.md
ck "README-安装指引 主包目录用通配符" grep -qF '`bridge-v1.3-*/`' README-安装指引.md
ck "README-传输分册 标明形态已退役" grep -q '已于 2026-11-30 退役' README-传输分册.md
grep -rhoE 'bridge-v1\.3-[0-9a-f]{7}' --include='*.md' --include='*.sh' --include='*.txt' . | sort -u > ${T}_anchors.txt || true
echo "全树（md/sh/txt）出现的主包目录锚："; sed 's/^/    /' ${T}_anchors.txt
ck "全树写死的主包目录锚只有当前锚" diff ${T}_anchors.txt ${T}_anchor_new.txt

echo "─ 总成：src ≡ HEAD ──"
python3 "$HERE/check_src_equals_head.py" "$V/$STAGE/src" "$NEW"

echo "─ 总成：包内自检 ──"
cd "$V/$STAGE/src"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD" OPENAPI_N="$OPENAPI_N" /opt/core/venv/bin/python "$HERE/stage_selfcheck.py"
PYC2=$(find "$V/$STAGE" -name '*.pyc' | wc -l)
ck "自检后解包副本内 pyc 残留 0（实测 $PYC2）" test "$PYC2" = 0

echo "─ 全量覆盖包：解包校验 + 与总成内主包一致 ──"
tar xzf "$OFF/$FULL" -C "$VF"
cd "$VF/$STAGE"
FTOTAL=$(wc -l < SHA256SUMS.txt)
sha256sum -c SHA256SUMS.txt > ${T}_fcheck.txt 2>&1 || true
FOKN=$(grep -c ': OK$' ${T}_fcheck.txt || true)
FOBAD=$(grep -cv ': OK$' ${T}_fcheck.txt || true)
echo "全量覆盖包内清单 $FTOTAL 行"
ck "全量覆盖包内清单逐文件校验全 OK（实测 OK $FOKN / 失败 $FOBAD）" test "$FOKN" = "$FTOTAL"
cd "$V/$STAGE"
ITOTAL=$(wc -l < SHA256SUMS.txt)
sha256sum -c SHA256SUMS.txt > ${T}_icheck.txt 2>&1 || true
IOKN=$(grep -c ': OK$' ${T}_icheck.txt || true)
echo "总成内主包内清单 $ITOTAL 行"
ck "总成内主包内清单逐文件校验全 OK（实测 OK $IOKN）" test "$IOKN" = "$ITOTAL"
ck "两份内清单行数一致" test "$FTOTAL" = "$ITOTAL"
ck "全量覆盖包 ≡ 总成内的升级主包（diff -r 零差异）" diff -r "$VF/$STAGE" "$V/$STAGE"
FPYC=$(find "$VF" -name '*.pyc' | wc -l)
ck "全量覆盖包内 pyc 残留 0（实测 $FPYC）" test "$FPYC" = 0

echo "─ 新旧全量包逐成员对账（差异须恰 = 提交差异 + 三个版本标文件）─"
python3 "$HERE/cmp_full_packages.py" "$ARC/$OLDFULL" "$OFF/$FULL" "$OLD" "$NEW"

echo "─ 旧包迁档确认（禁删只迁）─"
ls -la --time-style=long-iso "$ARC/$OLDFULL"
ck "归档区有旧全量包 $OLDFULL" test -s "$ARC/$OLDFULL"
ck "offline 目录已无旧全量包" test ! -e "$OFF/$OLDFULL"

echo "─ 外层哈希 ──"
cd "$OFF" && sha256sum -c SHA256SUMS-final.txt

cd / && rm -rf "$V" "$VF" ${T}_*.txt
echo
echo "复验全部通过（锚 $NEW），临时解包目录与临时文件已清理"
