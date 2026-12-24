"""拓扑防火墙节点——运行时可视化规则操作(防火墙节点设计-20261224 §3/§4)。

节点身份:定义节点带 firewall 标记(画布 🛡 构件/手工声明),部署随绑定落部署记录——
运行时据 bindings(来源定义兜底)识别。不新增 CORE node type:防火墙节点 = netns 节点
(model=router + IPForward) + 基线 + 构件身份,daemon 侧零改动。

基线:会话启动钩子(app.start_session)对每个防火墙节点执行 BASELINE_CMD——建独立链
DRILL_FW_IN/OUT/FWD 并挂 INPUT/OUTPUT/FORWARD 入口,**启动即清链**,这就是
「重启回基线」的落地机制。链在节点 netns 内,与宿主 Docker FORWARD 区/DRILL_REALHOST 零交集。

规则:平台语义(动作×方向×协议×端口)映射为链内 iptables 规则,-m comment --comment
'drill:<sid>:<seq>' 标记(值无空格,组合命令零引号);序号无状态分配——该会话现有标记
最大值 +1,重启后自然从 1 重计(动态语义);撤除按标记精确删(-S 逐行重建 -D);
修改(PATCH)=撤旧后按新参数重下发,序号/标记不变。
proto=any 带端口时展开为 tcp+udp 两条同标记规则。每条操作 write_audit('firewall.rule') 留痕。
"""

import re

from fastapi import APIRouter, HTTPException

router = APIRouter()

DIRECTION_CHAINS = {'in': 'DRILL_FW_IN', 'out': 'DRILL_FW_OUT', 'forward': 'DRILL_FW_FWD'}
ACTIONS = ('block', 'allow')
PROTOS = ('tcp', 'udp', 'any')
MARK_PREFIX = 'drill:'
_IFACE = re.compile(r'^[A-Za-z0-9._@:-]{1,15}$')

# 启动基线:清链(重启回基线)+ 挂入口(幂等);结尾 true 保 rc=0(链已存在属正常)
BASELINE_CMD = (
    'sysctl -w net.ipv4.ip_forward=1 2>/dev/null; '
    'sysctl -w net.ipv4.conf.all.rp_filter=0 2>/dev/null; '
    'sysctl -w net.ipv4.conf.default.rp_filter=0 2>/dev/null; '
    'iptables -N DRILL_FW_IN 2>/dev/null; iptables -F DRILL_FW_IN; '
    'iptables -N DRILL_FW_OUT 2>/dev/null; iptables -F DRILL_FW_OUT; '
    'iptables -N DRILL_FW_FWD 2>/dev/null; iptables -F DRILL_FW_FWD; '
    'iptables -C INPUT -j DRILL_FW_IN 2>/dev/null || iptables -I INPUT 1 -j DRILL_FW_IN; '
    'iptables -C OUTPUT -j DRILL_FW_OUT 2>/dev/null || iptables -I OUTPUT 1 -j DRILL_FW_OUT; '
    'iptables -C FORWARD -j DRILL_FW_FWD 2>/dev/null || iptables -I FORWARD 1 -j DRILL_FW_FWD; '
    'true'
)

# 三条链的 -S 一次取回(链未建时输出报错文本,解析层只认 -A 行);结尾 true 保 rc=0
LIST_CMD = 'iptables -S DRILL_FW_IN; iptables -S DRILL_FW_OUT; iptables -S DRILL_FW_FWD; true'


def _bridge():
    import app

    return app.bridge


def _node_command(session_id: int, node_id: int, command: str) -> tuple[int, str]:
    # 与真机回程路由同通道:节点 netns 内 bash -c(shell=True)
    return _bridge().node_command(session_id, node_id, command, wait=True, shell=True)


def _audit(event: str, session_id: int, node_id: int, **detail) -> None:
    # event=审计动作码;detail 可含 action(规则语义)等键——形参名避开,防撞名(测试抓出)
    import platform_db

    platform_db.write_audit(
        event, session_id=session_id, node_id=node_id, target=f'节点{node_id}', detail=detail
    )


def _deployment(session_id: int) -> dict:
    import topologies

    record = topologies.for_session(session_id)
    return record if isinstance(record, dict) else {}


def is_firewall_node(record: dict, node_id) -> bool:
    """部署绑定带 firewall 标记的节点;来源定义兜底(早于绑定的部署/直建会话)。"""
    nid = str(node_id)
    binding = (record.get('bindings') or {}).get(nid)
    if isinstance(binding, dict) and binding.get('firewall'):
        return True
    for node in (record.get('source') or {}).get('nodes') or []:
        if isinstance(node, dict) and str(node.get('id')) == nid and node.get('firewall'):
            return True
    return False


def _require_running(session_id: int):
    try:
        sess = _bridge().get_session(session_id)
    except Exception as error:
        raise HTTPException(404, f'会话不存在: {error}') from error
    st = getattr(sess.state, 'value', sess.state)
    if st not in (4, 5):
        raise HTTPException(409, f'会话未运行(state={st})——启动后防火墙规则才可操作')


def _require_firewall(record: dict, node_id: int) -> None:
    if not is_firewall_node(record, node_id):
        raise HTTPException(400, f'节点 {node_id} 不是防火墙节点(定义节点须带 firewall 标记)')


def apply_baseline(session_id: int, node_ids) -> list[dict]:
    """启动钩子入口:对每个防火墙节点重建基线(幂等;失败只记不拦,不阻塞启动)。"""
    out = []
    for nid in node_ids:
        try:
            rc, output = _node_command(session_id, nid, BASELINE_CMD)
            ok = rc == 0
        except Exception as error:  # 通道异常同样不拦启动
            rc, output, ok = None, str(error)[:300], False
        entry = {'node_id': nid, 'ok': ok, 'rc': rc}
        if not ok:
            entry['error'] = output
        out.append(entry)
        _audit('firewall.baseline', session_id, nid, ok=ok, rc=rc)
    return out


def parse_rules(session_id: int, output: str) -> list[dict]:
    """iptables -S 输出 → 平台规则列表(只收带本会话 drill 标记的;-S 会展开 -m tcp 等模块)。"""
    rules = []
    chain_direction = {v: k for k, v in DIRECTION_CHAINS.items()}
    for line in (output or '').splitlines():
        line = line.strip()
        if not line.startswith('-A '):
            continue
        parts = line.split()
        if len(parts) < 3 or parts[1] not in chain_direction:
            continue
        mark = None
        for idx, token in enumerate(parts):
            if token == '--comment' and idx + 1 < len(parts):
                mark = parts[idx + 1].strip('"')
            elif token.startswith('--comment='):
                mark = token.split('=', 1)[1].strip('"')
        if not mark or not mark.startswith(f'{MARK_PREFIX}{session_id}:'):
            continue
        try:
            seq = int(mark.rsplit(':', 1)[1])
        except ValueError:
            continue
        entry = {'direction': chain_direction[parts[1]], 'seq': seq, 'mark': mark, 'raw': line}
        for idx, token in enumerate(parts):
            if idx + 1 >= len(parts):
                break
            nxt = parts[idx + 1].strip('"')
            if token == '-p':
                entry['proto'] = nxt
            elif token == '--dport':
                try:
                    entry['port'] = int(nxt)
                except ValueError:
                    pass
            elif token in ('-i', '-o'):
                entry['iface'] = nxt
            elif token == '-j' and nxt in ('DROP', 'REJECT'):
                entry['action'] = 'block'
            elif token == '-j' and nxt == 'ACCEPT':
                entry['action'] = 'allow'
        if entry.get('action'):
            rules.append(entry)
    rules.sort(key=lambda r: (r['direction'], r['seq']))
    return rules


def _list_rules(session_id: int, node_id: int) -> list[dict]:
    rc, output = _node_command(session_id, node_id, LIST_CMD)
    if rc != 0:
        raise HTTPException(502, f'节点防火墙规则读取失败: {output[:200]}')
    return parse_rules(session_id, output)


def _allocate_seq(session_id: int, node_id: int) -> int:
    return max((r['seq'] for r in _list_rules(session_id, node_id)), default=0) + 1


def _validated_params(body: dict) -> tuple[str, str, str, int, str]:
    """POST/PATCH 共用的平台语义校验:action/direction/proto/port/iface。"""
    action, direction = str(body.get('action') or ''), str(body.get('direction') or '')
    proto = str(body.get('proto') or 'any')
    port, iface = body.get('port'), str(body.get('iface') or '').strip()
    if action not in ACTIONS:
        raise HTTPException(400, 'action 仅支持 block / allow')
    if direction not in DIRECTION_CHAINS:
        raise HTTPException(400, 'direction 仅支持 in / out / forward')
    if proto not in PROTOS:
        raise HTTPException(400, 'proto 仅支持 tcp / udp / any')
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise HTTPException(400, 'port 须为 1-65535 的整数')
    if iface and not _IFACE.match(iface):
        raise HTTPException(400, f'iface 非法: {iface}')
    return action, direction, proto, port, iface


def _run_rule(session_id: int, node_id: int, cmd: str, results: list) -> None:
    try:
        rc, output = _node_command(session_id, node_id, cmd)
    except Exception as error:
        rc, output = None, str(error)[:200]
    results.append({'command': cmd, 'rc': rc, 'output': (output or '')[:200]})


def _rule_cmd(
    chain: str, action: str, direction: str, proto: str, port: int, iface: str, mark: str
) -> str:
    parts = ['iptables', '-I', chain]
    if iface and direction == 'out':
        parts += ['-o', iface]
    elif iface:
        parts += ['-i', iface]  # in=入接口;forward 缺省全接口,给 iface 视作入接口
    if proto in ('tcp', 'udp'):
        parts += ['-p', proto, '--dport', str(port)]
    parts += ['-m', 'comment', '--comment', mark, '-j', 'DROP' if action == 'block' else 'ACCEPT']
    return ' '.join(parts)


def _delete_cmd_for(raw: str) -> str:
    """-S 行 → -D 命令:逐 token 去引号(-S 的 comment 带双引号;标记值无空格,去引号安全)。"""
    parts = [p.strip('"') for p in raw.split()]
    return 'iptables -D ' + ' '.join(parts[1:])  # 保留链名:-A CHAIN args → -D CHAIN args


@router.post('/api/sessions/{session_id}/nodes/{node_id}/firewall')
def add_firewall_rule(session_id: int, node_id: int, body: dict):
    """下发一条规则(封禁/开放)。RUNTIME 限定;非防火墙节点 400;每条操作审计留痕。"""
    _require_running(session_id)
    record = _deployment(session_id)
    _require_firewall(record, node_id)
    body = body or {}
    action, direction, proto, port, iface = _validated_params(body)
    seq = _allocate_seq(session_id, node_id)
    mark = f'{MARK_PREFIX}{session_id}:{seq}'
    protos = ['tcp', 'udp'] if proto == 'any' else [proto]
    results = []
    for p in protos:
        _run_rule(
            session_id,
            node_id,
            _rule_cmd(DIRECTION_CHAINS[direction], action, direction, p, port, iface, mark),
            results,
        )
    ok = all(r['rc'] == 0 for r in results)
    _audit(
        'firewall.rule',
        session_id,
        node_id,
        ok=ok,
        action=action,
        direction=direction,
        proto=proto,
        port=port,
        iface=iface or None,
        seq=seq,
        rules=results,
    )
    if not ok:
        failed = next(r for r in results if r['rc'] != 0)
        raise HTTPException(502, f'规则下发失败: {failed["output"] or "exit " + str(failed["rc"])}')
    return {'ok': True, 'data': {'seq': seq, 'mark': mark, 'rules': results}}


@router.get('/api/sessions/{session_id}/nodes/{node_id}/firewall')
def list_firewall_rules(session_id: int, node_id: int):
    """实时回读规则列表(只含平台下发的带标记规则)。"""
    _require_running(session_id)
    record = _deployment(session_id)
    _require_firewall(record, node_id)
    rules = _list_rules(session_id, node_id)
    return {
        'ok': True,
        'data': {'rules': rules, 'next_seq': max((r['seq'] for r in rules), default=0) + 1},
    }


@router.delete('/api/sessions/{session_id}/nodes/{node_id}/firewall')
def delete_firewall_rule(session_id: int, node_id: int, body: dict):
    """按序号撤除(同 seq 的 any 展开两条一并撤)。"""
    _require_running(session_id)
    record = _deployment(session_id)
    _require_firewall(record, node_id)
    seq = (body or {}).get('seq')
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise HTTPException(400, 'seq 须为正整数(规则表里的序号)')
    rules = _list_rules(session_id, node_id)
    targets = [r for r in rules if r['seq'] == seq]
    if not targets:
        raise HTTPException(404, f'序号 {seq} 的规则不存在(可能已被撤除)')
    results = []
    for target in targets:
        _run_rule(session_id, node_id, _delete_cmd_for(target['raw']), results)
    ok = all(r['rc'] == 0 for r in results)
    _audit('firewall.rule', session_id, node_id, ok=ok, action='delete', seq=seq, rules=results)
    if not ok:
        failed = next(r for r in results if r['rc'] != 0)
        raise HTTPException(502, f'撤除失败: {failed["output"] or "exit " + str(failed["rc"])}')
    return {'ok': True, 'data': {'removed': len(targets), 'seq': seq, 'rules': results}}


@router.patch('/api/sessions/{session_id}/nodes/{node_id}/firewall')
def modify_firewall_rule(session_id: int, node_id: int, body: dict):
    """按序号修改规则:撤旧(-S 逐行 -D)后按新参数重下发,序号/标记保持不变。

    新规则走 -I 链内置顶(与下发一致);改方向自然落到新链。先删后加——删除成功而
    重下发失败时该序号规则消失(audit ok=False 留痕),不出现 block/allow 双存窗口。
    """
    _require_running(session_id)
    record = _deployment(session_id)
    _require_firewall(record, node_id)
    body = body or {}
    seq = body.get('seq')
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise HTTPException(400, 'seq 须为正整数(规则表里的序号)')
    action, direction, proto, port, iface = _validated_params(body)
    rules = _list_rules(session_id, node_id)
    targets = [r for r in rules if r['seq'] == seq]
    if not targets:
        raise HTTPException(404, f'序号 {seq} 的规则不存在(可能已被撤除)')
    results = []
    for target in targets:  # 撤旧:seq 的 any 展开两条一并撤
        _run_rule(session_id, node_id, _delete_cmd_for(target['raw']), results)
    mark = f'{MARK_PREFIX}{session_id}:{seq}'
    for p in ['tcp', 'udp'] if proto == 'any' else [proto]:
        _run_rule(
            session_id,
            node_id,
            _rule_cmd(DIRECTION_CHAINS[direction], action, direction, p, port, iface, mark),
            results,
        )
    ok = all(r['rc'] == 0 for r in results)
    _audit(
        'firewall.rule',
        session_id,
        node_id,
        ok=ok,
        action=action,
        direction=direction,
        proto=proto,
        port=port,
        iface=iface or None,
        seq=seq,
        mark=mark,
        updated=True,
        rules=results,
    )
    if not ok:
        failed = next(r for r in results if r['rc'] != 0)
        raise HTTPException(502, f'规则修改失败: {failed["output"] or "exit " + str(failed["rc"])}')
    return {'ok': True, 'data': {'seq': seq, 'mark': mark, 'rules': results}}
