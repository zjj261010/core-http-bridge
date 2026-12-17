"""升级说明.md 的版本标与本轮条目（refresh_stage.sh 调用；也可单独跑）。

用法：NEW=<新锚> OLD=<旧锚> DATE=<YYYY-MM-DD> NOTES=<级联说明> PYTEST_N=<n> MOCK=<x套> python3 refresh_notes.py <升级说明.md>
每处替换都要求旧串恰好命中一次；条目插在「install.sh 增无 rsync 回退」那行之前（保持时间顺序）；改完不得残留旧锚。
"""

import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import round_notes  # noqa: E402

NEW, OLD, DATE = os.environ['NEW'], os.environ['OLD'], os.environ['DATE']
notes = round_notes.load(os.environ['NOTES'], NEW, OLD, DATE)
path = pathlib.Path(sys.argv[1])
t = path.read_text(encoding='utf-8')


def sub(pattern, repl, flags=0):
    global t
    t, n = re.subn(pattern, repl, t, count=1, flags=flags)
    assert n == 1, '未命中: ' + pattern[:70]


sub(
    r'^# CORE HTTP Bridge 升级包 — bridge-v1\.3-[0-9a-f]{7}',
    '# CORE HTTP Bridge 升级包 — bridge-v1.3-' + NEW,
    re.M,
)
sub(r'^> \d{4}-\d{2}-\d{2} 更新 · 适用：', '> ' + DATE + ' 更新 · 适用：', re.M)
sub(r'（至 `[0-9a-f]{7}`，\d{4}-\d{2}-\d{2}）：', '（至 `' + NEW + '`，' + DATE + '）：')
sub(
    r'- \d+ 项单元测试（打包副本解包后复验）\+ mock-DOM 前端.套（同一提交）\d{4}-\d{2}-\d{2} 全过',
    '- %s 项单元测试（打包副本解包后复验）+ mock-DOM 前端%s（同一提交）%s 全过'
    % (os.environ['PYTEST_N'], os.environ['MOCK'], DATE),
)
sub(r'\| `src/` \| 固定 commit `[0-9a-f]{7}` 的程序', '| `src/` | 固定 commit `' + NEW + '` 的程序')

anchor = '> - install.sh 增无 rsync 回退（cp 等价部署）与 venv 创建失败提示。'
assert t.count(anchor) == 1, '更新条目锚点未恰好出现一次'
entries = notes['entries'].rstrip('\n')
assert entries.startswith('> - '), '@entries 第一行应以 "> - " 开头'
t = t.replace(anchor, entries + '\n' + anchor, 1)
assert OLD not in t, '升级说明里仍有旧锚'
path.write_text(t, encoding='utf-8')
print(
    '升级说明：版本标已更新，本轮条目 %d 条已补'
    % len([l for l in entries.splitlines() if l.startswith('> - ')])
)
