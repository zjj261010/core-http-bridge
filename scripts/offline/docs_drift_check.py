"""打包前漂移检查：offline/docs 每份文件与同名权威源逐份比对（严格口径，无例外）。

权威源候选目录：仓库 docs/、仓库 docs/platform/、平台文档目录 /opt/artifacts/core-drill/。
任一份"与所有同名源都不同"或"找不到同名源"即判失败（副本 ≠ 源 = 不能打包）。
注：本检查只保证副本 = 源；源自身内容是否陈旧要靠全树扫旧锚（见 verify_final.sh）。
历史：2026-11-25～12-16 曾容忍《网络工具包-构建指导》包内版比仓库多 6 行（r3.1 勘误未回填），
12-17 已回填仓库，例外取消——此后包内比源多行一律判失败（先 cascade_docs.py 对齐或人工裁定）。
"""

import pathlib
import sys

OFF = pathlib.Path('/opt/artifacts/core-drill/offline')
SOURCES = (
    pathlib.Path('/opt/core-http-bridge/docs'),
    pathlib.Path('/opt/core-http-bridge/docs/platform'),
    pathlib.Path('/opt/artifacts/core-drill'),
)

bad = 0
for f in sorted((OFF / 'docs').iterdir()):
    if not f.is_file():
        continue
    body = f.read_bytes()
    cands = [s / f.name for s in SOURCES if (s / f.name).is_file()]
    if f.name == '交付总清单.md':
        cands = [OFF / '交付总清单.md']  # 这份的权威源是 offline 顶层那份
    if not cands:
        print(f'✗ {f.name}: 找不到同名权威源')
        bad += 1
        continue
    same = [c for c in cands if c.read_bytes() == body]
    if same:
        print(f'✓ {f.name}: 一致（{same[0]}）')
    else:
        print(f'✗ {f.name}: 与同名源不同（{[str(c) for c in cands]}）')
        bad += 1
top = (OFF / '交付总清单.md').read_bytes()
if top != (OFF / 'docs' / '交付总清单.md').read_bytes():
    print('✗ 两份交付总清单不一致')
    bad += 1
total = sum(1 for f in (OFF / 'docs').iterdir() if f.is_file())
print(f'offline/docs 共 {total} 份，问题 {bad} 份')
sys.exit(1 if bad else 0)
