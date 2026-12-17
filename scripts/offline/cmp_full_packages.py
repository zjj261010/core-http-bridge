"""两份全量覆盖包逐成员对账：包间差异必须恰好等于「提交差异 + 三个版本标文件」。

用法：python3 本脚本 <旧全量包 tar.gz> <新全量包 tar.gz> <旧锚> <新锚>
不落盘解包（直接读 tar 成员），不留临时目录。
"""

import hashlib
import os
import subprocess
import sys
import tarfile

old_tgz, new_tgz, old_head, new_head = sys.argv[1:5]
repo = os.environ.get('REPO', '/opt/core-http-bridge')
VERSION_MARKS = (
    'install.sh',
    '升级说明.md',
    'SHA256SUMS.txt',
)  # 级联时按版本号改写/重生成的三个非 src 文件


def load(path):
    out = {}
    with tarfile.open(path) as tar:
        for member in tar:
            if member.isfile():
                out[member.name.split('/', 1)[1]] = hashlib.sha256(
                    tar.extractfile(member).read()
                ).hexdigest()
    return out


old, new = load(old_tgz), load(new_tgz)
added = sorted(set(new) - set(old))
removed = sorted(set(old) - set(new))
changed = sorted(k for k in set(old) & set(new) if old[k] != new[k])

# -z：状态与路径按 NUL 两两交替、原样输出（默认会给中文路径加引号并转八进制，对不上账）
tokens = (
    subprocess.check_output(['git', '-C', repo, 'diff', '--name-status', '-z', old_head, new_head])
    .decode()
    .strip('\0')
    .split('\0')
)
assert len(tokens) % 2 == 0, tokens
exp_added, exp_removed, exp_changed = [], [], []
for status, path in zip(tokens[0::2], tokens[1::2]):
    if status.startswith('A'):
        exp_added.append('src/' + path)
    elif status.startswith('D'):
        exp_removed.append('src/' + path)
    else:
        exp_changed.append('src/' + path)
exp_changed += list(VERSION_MARKS)
exp_added, exp_removed, exp_changed = sorted(exp_added), sorted(exp_removed), sorted(exp_changed)

print(f'旧包成员 {len(old)} 个，新包成员 {len(new)} 个')
for label, got, exp in (
    ('新增', added, exp_added),
    ('移除', removed, exp_removed),
    ('内容不同', changed, exp_changed),
):
    print(f'── {label}：包间 {len(got)} 个 / 预期 {len(exp)} 个 ──')
    for name in got:
        print('   ', name)
    if got != exp:
        print(
            '    预期清单与此不一致：',
            [n for n in exp if n not in got],
            [n for n in got if n not in exp],
        )
        sys.exit(1)

untouched = sorted(set(old) & set(new) - set(changed))
wheels = [k for k in untouched if k.startswith('wheels/')]
print(f'── 其余 {len(untouched)} 个成员逐字节未变（其中 wheels {len(wheels)} 个、锁文件 1 个）──')
assert 'requirements.lock.txt' in untouched
sys.exit(0)
