#!/usr/bin/env python3
"""清单数据一致性探针(只读)——编目/声明/修订/激活 四层不变量巡检。

三条不变量(2026-12-23 inn 服务清单事故的教训):
  I1 编目↔声明对齐   catalog.services 每条都被 manifest.services 声明引用,声明引用不悬空
  I2 激活修订=最新   已发布(带编目)的修订里,不存在"未激活"的僵尸修订(发布≠生效,激活才算数)
  I3 记录间一致      清单文档 target_revision = 编目记录 applied_target_version = 有激活记录的修订

用法:
  python3 scripts/catalog_consistency_check.py            # 表格输出
  python3 scripts/catalog_consistency_check.py --json     # JSON 输出(供 /health 自检复用)
退出码:全部一致 = 0,有问题 = 1。零写入,可随时在生产跑。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import repository  # noqa: E402


def _signature(services):
    """编目服务的稳定签名——只比结构字段,不带易变附件内容,防误报。"""
    out = []
    for s in services or []:
        out.append(
            (
                s.get('id'),
                s.get('name'),
                tuple(
                    (
                        m.get('id'),
                        m.get('name'),
                        m.get('implementation'),
                        m.get('strategy'),
                        m.get('default'),
                    )
                    for m in s.get('modes') or []
                ),
            )
        )
    return sorted(out, key=lambda x: x[0] or '')


def check_manifest(name, manifest):
    """I1:编目↔声明对齐。返回 findings 列表(ok 的清单返回空)。"""
    findings = []
    catalog = (manifest.get('catalog') or {}).get('services') or []
    declared = manifest.get('services') or []
    declared_ids = {s.get('service_id') for s in declared if isinstance(s, dict)}
    known_mode_ids = {m.get('id') for c in catalog for m in (c.get('modes') or [])}
    for c in catalog:
        if c.get('id') not in declared_ids:
            findings.append(
                (
                    'I1',
                    'warn',
                    f'{name}: 编目条目「{c.get("name")}」({c.get("id")}) 未被清单声明引用(历史残留)',
                )
            )
    for s in declared:
        if (
            isinstance(s, dict)
            and s.get('service_id')
            and s['service_id'] not in {c.get('id') for c in catalog}
        ):
            findings.append(
                ('I1', 'error', f'{name}: 声明引用的编目条目 {s["service_id"]} 不存在(悬空)')
            )
        if isinstance(s, dict) and s.get('mode_id') and s['mode_id'] not in known_mode_ids:
            findings.append(('I1', 'error', f'{name}: 声明引用的模式 {s["mode_id"]} 不存在(悬空)'))
    return findings


def check_revisions(name):
    """I2:只报高于最高已激活版本的未激活修订(僵尸态);低于它的属历史,不算。"""
    findings = []
    history = repository.history('target', name)
    catalog_versions = [v for v in history if v.get('catalog')]
    activated = [
        v['version']
        for v in catalog_versions
        if repository.read('image_catalog_activations', f'{name}:{v["version"]}')
    ]
    unactivated = sorted(
        v['version']
        for v in catalog_versions
        if not repository.read('image_catalog_activations', f'{name}:{v["version"]}')
    )
    ceiling = max(activated) if activated else 0
    zombies = [v for v in unactivated if v > ceiling]
    if zombies:
        findings.append(
            (
                'I2',
                'warn',
                f'{name}: 高于已激活版本({ceiling})的修订未激活: {zombies}'
                + '——模板仍绑定旧修订,请到镜像详情「确认保存并生效」',
            )
        )
    return findings


def _record_for(name, manifest):
    """按系统同款口径(catalog_for,按现行镜像 digest)定位编目记录,但取原始持久化内容
    (catalog_for 对旧格式记录会做 healed 变形,直接拿来比对会假阳性)。"""
    img = manifest.get('image') or {}
    ref = ':'.join(str(img.get(k)) for k in ('name', 'tag') if img.get(k))
    if ref:
        try:
            from image_services import catalog_for

            cid = catalog_for(ref).get('catalog_id')
            if cid:
                raw = repository.read('image_catalogs', cid)
                if raw:
                    return raw, []
        except Exception:
            pass
    same = [
        rec for rec in repository.read('image_catalogs').values() if rec.get('target_name') == name
    ]
    if not same:
        return None, []
    notes = []
    if len(same) > 1:
        notes.append(
            (
                'I3',
                'info',
                f'{name}: 同目标存在 {len(same)} 份编目记录(旧镜像 digest 残留),按 applied 最高的一份评估',
            )
        )
    return max(same, key=lambda r: r.get('applied_target_version') or 0), notes


def check_records(name, manifest):
    """I3:清单文档 / 编目记录 / 激活记录 三者指向一致。"""
    findings = []
    rev = manifest.get('target_revision')
    state = manifest.get('publication_state')
    record, notes = _record_for(name, manifest)
    findings += notes
    if not record:
        return findings
    applied = record.get('applied_target_version')
    if state == 'published' and not rev:
        level = (
            'warn'
            if applied and repository.read('image_catalog_activations', f'{name}:{applied}')
            else 'error'
        )
        findings.append(
            ('I3', level, f'{name}: 清单已发布但缺 target_revision(编目记录 applied={applied})')
        )
        rev = applied
    if state == 'published' and applied != rev:
        findings.append(
            (
                'I3',
                'error',
                f'{name}: 清单 target_revision={rev} 与编目记录 applied_target_version={applied} 不一致',
            )
        )
    if record.get('state') != 'applied' and state == 'published':
        findings.append(
            ('I3', 'error', f'{name}: 编目记录 state={record.get("state")} 但清单已发布')
        )
    if applied:
        applied_rev = repository.revision('target', name, applied)
        legacy_era = not (manifest.get('catalog') or {}).get('services')
        if not applied_rev:
            findings.append(
                ('I3', 'error', f'{name}: applied_target_version={applied} 的修订不存在')
            )
        elif not repository.read('image_catalog_activations', f'{name}:{applied}'):
            level = 'info' if legacy_era else 'error'
            findings.append(
                (
                    'I3',
                    level,
                    f'{name}: applied_target_version={applied} 无激活记录'
                    + ('(旧代清单,先于激活机制)' if legacy_era else '(僵尸指向)'),
                )
            )
        else:
            cur = _signature(record.get('services'))
            rev_services = _signature((applied_rev.get('catalog') or {}).get('services'))
            if cur != rev_services:
                findings.append(
                    (
                        'I3',
                        'warn',
                        f'{name}: 编目内容与已生效修订 {applied} 的清单有差异(改过清单未生效)',
                    )
                )
    return findings


def run():
    findings = []
    manifests = repository.read('manifests')
    targets = set()
    for name, manifest in manifests.items():
        if not isinstance(manifest, dict):
            continue
        if manifest.get('catalog') or manifest.get('services'):
            findings += check_manifest(name, manifest)
        targets.add(name)
    for name in sorted(targets):
        history = repository.history('target', name)
        if any(v.get('catalog') for v in history):
            findings += check_revisions(name)
        findings += check_records(name, manifests.get(name) or {})
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--json', action='store_true', help='JSON 输出')
    args = parser.parse_args()
    findings = run()
    if args.json:
        print(
            json.dumps(
                {
                    'ok': not any(level == 'error' for _, level, _ in findings),
                    'findings': [{'rule': r, 'level': lv, 'message': m} for r, lv, m in findings],
                },
                ensure_ascii=False,
                indent=1,
            )
        )
    else:
        if not findings:
            print('全部一致(编目↔声明对齐 / 无僵尸修订 / 记录指向一致)')
        for rule, level, message in findings:
            mark = '✗' if level == 'error' else '△'
            print(f'{mark} [{rule}] {message}')
    sys.exit(0 if not any(level == 'error' for _, level, _ in findings) else 1)


if __name__ == '__main__':
    main()
