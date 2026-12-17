"""包内 src ≡ 仓库 HEAD：逐个跟踪文件比对内容，并查多余文件。用法：python3 本脚本 <解包后的 src 目录> <HEAD 短哈希>"""

import hashlib
import os
import subprocess
import sys

repo = os.environ.get('REPO', '/opt/core-http-bridge')
src, head = sys.argv[1], sys.argv[2]


def git(*args):
    return subprocess.check_output(['git', '-C', repo, *args])


tracked = [t for t in git('ls-files', '-z').decode().split('\0') if t]
missing, differ = [], []
for rel in tracked:
    path = os.path.join(src, rel)
    if not os.path.isfile(path):
        missing.append(rel)
        continue
    with open(path, 'rb') as f:
        if (
            hashlib.sha256(f.read()).digest()
            != hashlib.sha256(git('show', head + ':' + rel)).digest()
        ):
            differ.append(rel)
known = set(tracked)
extra = [
    os.path.relpath(os.path.join(root, name), src)
    for root, _dirs, files in os.walk(src)
    for name in files
    if os.path.relpath(os.path.join(root, name), src) not in known
]
print(
    f'src ≡ {head}：跟踪文件 {len(tracked)} 个，缺失 {len(missing)}，内容不同 {len(differ)}，多出 {len(extra)}'
)
for label, items in (('缺失', missing), ('不同', differ), ('多出', extra)):
    for item in items[:10]:
        print('  ', label, item)
sys.exit(1 if missing or differ or extra else 0)
