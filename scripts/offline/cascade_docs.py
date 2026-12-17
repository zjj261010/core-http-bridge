"""级联第一步——文档对齐（先改文档再打包，总成只打一遍）：
① offline/docs 每份副本与权威源对齐（包内比源多行 → 中止，绝不用旧源覆盖新副本；包根《现场安装手册》同）
② 交付总清单：锚 / 包名 / 日期 / 测试口径做机械替换，"本轮内容"两段来自级联说明（@manifest / @code）
③ 交付总清单同步到包内 docs/

环境变量：NEW=新锚  OLD=上一交付锚  DATE=YYYY-MM-DD  NOTES=级联说明（默认 scripts/offline/notes/<DATE 去横线>.md）
规矩：清单类文档不写件数；@deps 若不是 unchanged，清单里的"依赖零变化"措辞会被换掉。
"""

import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import round_notes  # noqa: E402

OFF = pathlib.Path(os.environ.get('OFF', '/opt/artifacts/core-drill/offline'))
REPO = pathlib.Path(os.environ.get('REPO', '/opt/core-http-bridge'))
ART = pathlib.Path('/opt/artifacts/core-drill')
NEW, OLD = os.environ['NEW'], os.environ['OLD']
DATE = os.environ['DATE']
MMDD = DATE[5:]
COMPACT = DATE.replace('-', '')
NOTES = pathlib.Path(
    os.environ.get('NOTES', REPO / 'scripts' / 'offline' / 'notes' / (COMPACT + '.md'))
)

notes = round_notes.load(NOTES, NEW, OLD, DATE)
round_notes.check(notes)
assert re.fullmatch(r'[0-9a-f]{7}', NEW) and re.fullmatch(r'[0-9a-f]{7}', OLD), '锚应为 7 位短哈希'
print('级联说明:', NOTES, '| 锚', OLD, '→', NEW, '| 日期', DATE)

# ── ① 文档副本对齐 ──
SOURCES = (REPO / 'docs', REPO / 'docs' / 'platform', ART)
synced = 0
for target in sorted((OFF / 'docs').iterdir()):
    if not target.is_file() or target.name == '交付总清单.md':
        continue
    cands = [s / target.name for s in SOURCES if (s / target.name).is_file()]
    assert cands, '找不到权威源: ' + target.name
    if any(c.read_bytes() == target.read_bytes() for c in cands):
        continue
    source = cands[0]
    package_lines = set(target.read_text(encoding='utf-8').splitlines())
    source_lines = set(source.read_text(encoding='utf-8').splitlines())
    extra = package_lines - source_lines
    assert not extra, '包内副本比权威源多行，先人工裁定（不能反向覆盖）: %s %s' % (
        target.name,
        sorted(extra)[:2],
    )
    target.write_bytes(source.read_bytes())
    synced += 1
    print('① 已同步 docs/%s ← %s' % (target.name, source))
manual = OFF / '现场安装手册.md'
if manual.read_bytes() != (REPO / 'docs' / '现场安装手册.md').read_bytes():
    manual.write_bytes((REPO / 'docs' / '现场安装手册.md').read_bytes())
    synced += 1
    print('① 已同步 现场安装手册.md（包根）← 仓库 docs')
print('① 文档同步 %d 份（其余已一致）' % synced)

# ── ② 交付总清单：机械替换 + 本轮内容 ──
p = OFF / '交付总清单.md'
t = p.read_text(encoding='utf-8')


def sub(pattern, repl, text, flags=0):
    new, n = re.subn(pattern, repl, text, count=1, flags=flags)
    assert n == 1, '未命中: ' + pattern[:60]
    return new


t = sub(
    r'(✅ 解包校验全数 OK（)\d{4}-\d{2}-\d{2}( 重打，锚 )[0-9a-f]{7}；含 .*?(） \|)',
    lambda m: m.group(1) + DATE + m.group(2) + NEW + '；含 ' + notes['manifest'] + m.group(3),
    t,
)
t = t.replace('bridge-v1.3-' + OLD, 'bridge-v1.3-' + NEW)
t = sub(r'src@[0-9a-f]{7}', 'src@' + NEW, t)
t = sub(
    r'(✅ )\d+( 项测试 \+ mock-DOM ).套(全过（)\d\d-\d\d(）)',
    lambda m: (
        m.group(1) + notes['pytest'] + m.group(2) + notes['mock'] + m.group(3) + MMDD + m.group(4)
    ),
    t,
)
deps = (
    '依赖零变化'
    if notes['deps'] == 'unchanged'
    else '依赖有变化：' + notes['deps'].split(':', 1)[1].strip()
)
t = sub(
    r'（依赖[^；]*；\d\d-\d\d 重打锚 [0-9a-f]{7}）', '（%s；%s 重打锚 %s）' % (deps, MMDD, NEW), t
)
t = sub(
    r'core-bridge-full-[0-9a-f]{7}-\d{8}\.tar\.gz',
    'core-bridge-full-%s-%s.tar.gz' % (NEW, COMPACT),
    t,
)
t = sub(
    r'(src ≡ commit )[0-9a-f]{7}(（)\d\d-\d\d(）)',
    lambda m: m.group(1) + NEW + m.group(2) + MMDD + m.group(3),
    t,
)
t = sub(
    r'(✅ 随总成分发（)\d\d-\d\d( 与各权威源逐份比对一致：)',
    lambda m: m.group(1) + MMDD + m.group(2),
    t,
)
t = sub(r'^- \*\*主包代码 = commit `[0-9a-f]{7}`\*\*.*$', lambda m: notes['code'], t, flags=re.M)
assert OLD not in t, '清单里仍有旧锚残留'
assert notes['pytest'] + ' 项测试' in t and 'mock-DOM ' + notes['mock'] in t, '测试口径未写入'
p.write_text(t, encoding='utf-8')
(OFF / 'docs' / '交付总清单.md').write_bytes(p.read_bytes())
print('② 交付总清单已更新到', NEW, '（顶层与包内一致）')
