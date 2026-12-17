"""级联说明文件（round notes）读取：每轮重打把"本轮内容"写进一份按日期命名的 markdown，随提交入库。

格式：`@键 值` 单行字段；`@entries` 之后到下一个 `@` 行之前是多行条目（升级说明里插入的更新条目）。
占位符 {NEW} {OLD} {DATE} 在读取时替换（用 str.replace，不用 format——中文正文里的花括号不该被解释）。

用法：
  python3 round_notes.py <notes.md> <键>        # 打印某字段（entries 原样多行输出）
  python3 round_notes.py <notes.md> --check      # 只做字段完整性检查（cascade 前置闸）
"""

import pathlib
import sys

REQUIRED = ('pytest', 'mock', 'deps', 'openapi', 'manifest', 'code', 'entries')


def load(path, new='', old='', date=''):
    fields, current = {}, None
    for raw in pathlib.Path(path).read_text(encoding='utf-8').splitlines():
        if raw.startswith('@'):
            head, _, rest = raw[1:].partition(' ')
            current = head.strip()
            fields[current] = rest.strip()
            continue
        if current is not None and raw.strip():
            fields[current] = (fields[current] + '\n' + raw).strip('\n') if fields[current] else raw
    for key in ('manifest', 'code', 'entries'):
        fields[key] = (
            fields.get(key, '').replace('{NEW}', new).replace('{OLD}', old).replace('{DATE}', date)
        )
    fields['deps'] = fields.get('deps', 'unchanged')
    return fields


def check(fields):
    missing = [key for key in REQUIRED if not fields.get(key)]
    assert not missing, '级联说明缺字段: %s' % missing
    assert fields['pytest'].isdigit(), '@pytest 必须是数字: %r' % fields['pytest']
    assert fields['openapi'].isdigit(), '@openapi 必须是数字: %r' % fields['openapi']
    assert fields['deps'] == 'unchanged' or fields['deps'].startswith('changed:'), (
        '@deps 只能是 unchanged 或 changed:<说明>'
    )
    assert '{NEW}' in fields['code'] or fields['code'].startswith('- **主包代码 = commit `'), (
        '@code 应是主包代码整行'
    )
    for line in fields['entries'].splitlines():
        assert line.startswith('> - '), (
            '@entries 每行都应是升级说明里的条目形态（"> - "）: ' + line[:40]
        )
    return True


if __name__ == '__main__':
    notes, key = sys.argv[1], sys.argv[2]
    data = load(
        notes,
        sys.argv[3] if len(sys.argv) > 3 else '',
        sys.argv[4] if len(sys.argv) > 4 else '',
        sys.argv[5] if len(sys.argv) > 5 else '',
    )
    if key == '--check':
        print('级联说明字段完整:', notes)
        sys.exit(0 if check(data) else 1)
    print(data.get(key, ''))
