"""拓扑防火墙节点——运行时可视化规则操作(防火墙节点设计-20261224 §3/§4)。

节点身份:定义节点带 firewall 标记(画布 🛡 构件/手工声明),部署随绑定落部署记录——
运行时据 bindings(来源定义兜底)识别。不新增 CORE node type:防火墙节点 = netns 节点
(model=router + IPForward) + 基线 + 构件身份,daemon 侧零改动。

基线:会话启动钩子(app.start_session)对每个防火墙节点执行 BASELINE_CMD——建独立链
DRILL_FW_IN/OUT/FWD 并挂 INPUT/OUTPUT/FORWARD 入口,**启动即清链**,这就是
「重启回基线」的落地机制。链在节点 netns 内,与宿主 Docker FORWARD 区/DRILL_REALHOST 零交集。

规则:平台语义(动作×方向×协议×端口×可选源/目的网段×可选日志)映射为链内 iptables 规则,
-m comment --comment 'drill:<sid>:<seq>' 标记(值无空格,组合命令零引号);序号无状态分配
——该会话现有标记最大值 +1,重启后自然从 1 重计(动态语义);撤除按标记精确删(-S 逐行
重建 -D);修改(PATCH)=撤旧后按新参数重下发,序号/标记不变。
proto=any 带端口时展开为 tcp+udp 两条同标记规则;log=true 时每条终端规则再伴生一条
-j LOG 同标记规则(-I 后发使其居上,先记日志后终止)。每条操作 write_audit('firewall.rule') 留痕。

导出为基线(P2):POST .../firewall/export 把当前规则按链自上而下固化成平台语义列表
(不带 mark/raw),写入部署绑定 firewall_rules(重启清链后每链倒序重放,mark 按新会话重建、
序号原样保留)并尽力同步拓扑定义(未来部署继承,revision 乐观锁,失败不拖垮导出)。
"""

import copy
import ipaddress
import re
import threading

from fastapi import APIRouter, HTTPException

router = APIRouter()

# 规则变更互斥:序号分配是「读最大值+1」,并发 POST 会同 seq 同标记(按序号撤除连带误删);
# 重放(启动钩子)同锁,防用户下发与重放交错打乱链序。
_op_lock = threading.Lock()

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


def apply_baseline(session_id: int, node_ids, rules_by_node: dict | None = None) -> list[dict]:
    """启动钩子入口:对每个防火墙节点重建基线(幂等;失败只记不拦,不阻塞启动)。

    rules_by_node = {str(node_id): [导出的固化规则]}——基线清链成功后按链分组、
    每链倒序重放(-I 前插 → 复现导出时的链自上而下序号);基线失败则跳过重放。
    """
    rules_by_node = rules_by_node or {}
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
        stored = rules_by_node.get(str(nid)) or []
        if ok and stored:
            applied = []
            with _op_lock:  # 与运行时增删改互斥,防交错打乱链序
                for (
                    direction
                ) in DIRECTION_CHAINS:  # 每链独立倒序重放,-I 前插还原导出时的链自上而下序
                    for rule in reversed([r for r in stored if r.get('direction') == direction]):
                        results: list = []
                        _emit_rule(session_id, nid, rule.get('seq') or 0, rule, results)
                        applied.extend(results)
            rule_ok = all(r['rc'] == 0 for r in applied)
            entry['applied'] = len(applied)
            if not rule_ok:
                entry['error'] = next(
                    (r['output'] or f'exit {r["rc"]}' for r in applied if r['rc'] != 0), ''
                )
            ok = ok and rule_ok
            entry['ok'] = ok
        out.append(entry)
        audit_detail = {'ok': ok, 'rc': rc}
        if 'applied' in entry:
            audit_detail['applied'] = entry['applied']
        _audit('firewall.baseline', session_id, nid, **audit_detail)
    return out


def parse_rules(session_id: int, output: str) -> list[dict]:
    """iptables -S 输出 → 平台规则列表(只收带本会话 drill 标记的;-S 会展开 -m tcp 等模块)。

    pos = 该链内的 0 基位置(-S 行序,即链自上而下);-j LOG 伴生行收为 action='log'。
    排序按 (direction, seq) 稳定排序,同 seq 的 LOG 保持在终端之上(与链序一致)。
    """
    rules = []
    chain_direction = {v: k for k, v in DIRECTION_CHAINS.items()}
    chain_pos: dict = {}  # 各链已收的本会话规则计数——pos = 链内 0 基序(只数带标记规则)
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
        entry = {
            'direction': chain_direction[parts[1]],
            'seq': seq,
            'mark': mark,
            'raw': line,
            'pos': chain_pos.get(parts[1], 0),
        }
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
            elif token == '-s':
                entry['src'] = nxt
            elif token == '-d':
                entry['dst'] = nxt
            elif token == '-j' and nxt in ('DROP', 'REJECT'):
                entry['action'] = 'block'
            elif token == '-j' and nxt == 'ACCEPT':
                entry['action'] = 'allow'
            elif token == '-j' and nxt == 'LOG':
                entry['action'] = 'log'
        if entry.get('action'):
            chain_pos[parts[1]] = chain_pos.get(parts[1], 0) + 1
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


def _validated_params(body: dict) -> dict:
    """POST/PATCH 共用的平台语义校验:action/direction/proto/port/iface/src/dst/log。

    src/dst 可选,IPv4 地址或网段(strict=False 归一化,裸 IP 视作 /32);log 可选 bool;
    port 可选(留空=不限端口,网段级封禁)。
    """
    action, direction = str(body.get('action') or ''), str(body.get('direction') or '')
    proto = str(body.get('proto') or 'any')
    port = body.get('port')
    if port in ('', None):
        port = None
    iface = str(body.get('iface') or '').strip()
    if action not in ACTIONS:
        raise HTTPException(400, 'action 仅支持 block / allow')
    if direction not in DIRECTION_CHAINS:
        raise HTTPException(400, 'direction 仅支持 in / out / forward')
    if proto not in PROTOS:
        raise HTTPException(400, 'proto 仅支持 tcp / udp / any')
    if port is not None and (
        not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535
    ):
        raise HTTPException(400, 'port 须为 1-65535 的整数(留空=不限端口)')
    if iface and not _IFACE.match(iface):
        raise HTTPException(400, f'iface 非法: {iface}')

    def _network(value, label):
        try:
            net = ipaddress.ip_network(value, strict=False)
        except ValueError:
            raise HTTPException(400, f'{label}须为 IPv4 地址或网段: {value}') from None
        if net.version != 4:
            raise HTTPException(400, f'{label}须为 IPv4 地址或网段: {value}')
        return str(net)

    src_raw, dst_raw = str(body.get('src') or '').strip(), str(body.get('dst') or '').strip()
    log = body.get('log', False)
    if not isinstance(log, bool):
        raise HTTPException(400, 'log 仅支持 true / false')
    return {
        'action': action,
        'direction': direction,
        'proto': proto,
        'port': port,
        'iface': iface,
        'src': _network(src_raw, '源地址') if src_raw else None,
        'dst': _network(dst_raw, '目的地址') if dst_raw else None,
        'log': log,
    }


def _run_rule(session_id: int, node_id: int, cmd: str, results: list) -> None:
    try:
        rc, output = _node_command(session_id, node_id, cmd)
    except Exception as error:
        rc, output = None, str(error)[:200]
    results.append({'command': cmd, 'rc': rc, 'output': (output or '')[:200]})


def _match_spec(chain: str, direction: str, proto: str, port, iface: str, src, dst) -> list:
    """一条规则的匹配部分(链名 + 接口 + 网段 + 协议端口),终端命令与 LOG 命令共用。

    port 为空=不限端口;proto=any 且无端口则不带 -p(全部协议)。
    """
    parts = [chain]
    if iface and direction == 'out':
        parts += ['-o', iface]
    elif iface:
        parts += ['-i', iface]  # in=入接口;forward 缺省全接口,给 iface 视作入接口
    if src:
        parts += ['-s', src]
    if dst:
        parts += ['-d', dst]
    if proto in ('tcp', 'udp'):
        parts += ['-p', proto]
        if port:
            parts += ['--dport', str(port)]
    return parts


def _rule_cmd(
    chain: str,
    action: str,
    direction: str,
    proto: str,
    port: int,
    iface: str,
    mark: str,
    src=None,
    dst=None,
) -> str:
    parts = ['iptables', '-I'] + _match_spec(chain, direction, proto, port, iface, src, dst)
    parts += ['-m', 'comment', '--comment', mark, '-j', 'DROP' if action == 'block' else 'ACCEPT']
    return ' '.join(parts)


def _log_cmd(
    chain: str, direction: str, proto: str, port: int, iface: str, mark: str, src=None, dst=None
) -> str:
    # LOG 不终止流程,只记内核日志后继续匹配;必须插在终端规则之上(命令顺序:终端先发,LOG 后发,-I 前插使其居上)。
    parts = ['iptables', '-I'] + _match_spec(chain, direction, proto, port, iface, src, dst)
    parts += ['-m', 'comment', '--comment', mark, '-j', 'LOG', '--log-prefix', mark]
    return ' '.join(parts)


def _emit_rule(session_id: int, node_id: int, seq: int, params: dict, results: list) -> None:
    """按平台语义下发一条规则(终端 + 可选 LOG 伴生);POST/PATCH/基线重放共用。

    seq 由调用方给定(新增=分配,修改/重放=保持);mark 含会话号,重放时按新会话重建。
    """
    mark = f'{MARK_PREFIX}{session_id}:{seq}'
    params = {
        'port': None,
        'iface': None,
        'src': None,
        'dst': None,
        'log': False,
        **params,
    }  # 导出规则可省略可选键(端口留空=不限)
    chain = DIRECTION_CHAINS[params['direction']]
    kw = {'src': params.get('src'), 'dst': params.get('dst')}
    if params['proto'] == 'any':
        # any+带端口:展开 tcp+udp 两条(--dport 依赖 -p);any+无端口:单条全协议(不带 -p)
        protos = ['tcp', 'udp'] if params['port'] else ['any']
    else:
        protos = [params['proto']]
    for p in protos:
        _run_rule(
            session_id,
            node_id,
            _rule_cmd(
                chain,
                params['action'],
                params['direction'],
                p,
                params['port'],
                params['iface'],
                mark,
                **kw,
            ),
            results,
        )
        if params.get('log'):
            _run_rule(
                session_id,
                node_id,
                _log_cmd(
                    chain, params['direction'], p, params['port'], params['iface'], mark, **kw
                ),
                results,
            )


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
    params = _validated_params(body)
    with _op_lock:
        seq = _allocate_seq(session_id, node_id)
        results = []
        _emit_rule(session_id, node_id, seq, params, results)
    ok = all(r['rc'] == 0 for r in results)
    mark = f'{MARK_PREFIX}{session_id}:{seq}'
    _audit(
        'firewall.rule',
        session_id,
        node_id,
        ok=ok,
        **{k: v for k, v in params.items() if v not in (None, False, '')},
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
    with _op_lock:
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
    params = _validated_params(body)
    rules = _list_rules(session_id, node_id)
    targets = [r for r in rules if r['seq'] == seq]
    if not targets:
        raise HTTPException(404, f'序号 {seq} 的规则不存在(可能已被撤除)')
    with _op_lock:
        results = []
        for target in targets:  # 撤旧:seq 的 any 展开两条与 LOG 伴生一并撤
            _run_rule(session_id, node_id, _delete_cmd_for(target['raw']), results)
        _emit_rule(session_id, node_id, seq, params, results)
    ok = all(r['rc'] == 0 for r in results)
    mark = f'{MARK_PREFIX}{session_id}:{seq}'
    _audit(
        'firewall.rule',
        session_id,
        node_id,
        ok=ok,
        **{k: v for k, v in params.items() if v not in (None, False, '')},
        seq=seq,
        mark=mark,
        updated=True,
        rules=results,
    )
    if not ok:
        failed = next(r for r in results if r['rc'] != 0)
        raise HTTPException(502, f'规则修改失败: {failed["output"] or "exit " + str(failed["rc"])}')
    return {'ok': True, 'data': {'seq': seq, 'mark': mark, 'rules': results}}


def _export_rules(rules: list) -> list:
    """回读规则 → 可固化规则列表(平台语义,不带 mark/raw——mark 含会话号,重放按新会话重建)。

    按 (direction, seq, proto) 分组:终端条目为基,同组 LOG 伴生置 log=True;any 展开的
    tcp+udp 保留为两条(重放等效)。存储顺序 = 链自上而下(DIRECTION_CHAINS 链序 × pos 升序),
    apply_baseline 重放时每链倒序 -I 前插即复现该链序。
    """
    groups: dict = {}
    for r in rules:
        key = (r['direction'], r['seq'], r.get('proto') or 'any')
        g = groups.setdefault(key, {'base': None, 'log': False})
        if r['action'] == 'log':
            g['log'] = True
        elif g['base'] is None:
            g['base'] = r
    exported = []
    for direction in DIRECTION_CHAINS:
        members = sorted(
            ((k, v) for k, v in groups.items() if k[0] == direction),
            key=lambda item: (item[1]['base'] or {}).get('pos', 1 << 30),
        )
        for (_, seq, proto), g in members:
            base = g['base']
            if not base:
                continue
            entry = {
                'seq': seq,
                'action': base['action'],
                'direction': direction,
                'proto': proto,
            }
            for opt in ('port', 'iface', 'src', 'dst'):
                if base.get(opt):
                    entry[opt] = base[opt]
            if g['log']:
                entry['log'] = True
            exported.append(entry)
    return exported


def _sync_topology(record: dict, node_id: int, rules: list) -> int | None:
    """尽力把固化规则写进拓扑定义(未来部署继承);任何失败返回 None,不拖垮导出。"""
    import repository as repo
    import topologies

    topology_id = record.get('topology_id')
    if not topology_id:
        return None
    topo = repo.read('topologies', topology_id)
    if not isinstance(topo, dict) or not isinstance(topo.get('definition'), dict):
        return None
    definition = copy.deepcopy(topo['definition'])
    node = next(
        (n for n in definition.get('nodes') or [] if str(n.get('id')) == str(node_id)), None
    )
    if node is None:
        return None
    node['firewall_rules'] = copy.deepcopy(rules)
    try:
        with topologies.mutation_lock:
            saved = topologies.save(
                {'definition': definition, 'revision': topo.get('revision')}, topology_id
            )
    except Exception:  # 尽力而为:修订冲突/校验/通道等任何失败都不拖垮导出(绑定已写)
        return None
    return (saved or {}).get('revision')


@router.post('/api/sessions/{session_id}/nodes/{node_id}/firewall/export')
def export_firewall_baseline(session_id: int, node_id: int):
    """导出为基线:当前运行规则固化为节点基线——部署绑定(重启清链后重放)+ 拓扑定义(未来部署继承)。

    导出 0 条合法(显式回全通基线)。拓扑同步尽力而为:失败只记审计,绑定写入不受影响。
    """
    _require_running(session_id)
    record = _deployment(session_id)
    _require_firewall(record, node_id)
    deployment_id = record.get('deployment_id')
    if not deployment_id:
        raise HTTPException(409, '当前会话无部署记录,规则无法固化')
    rules = _export_rules(_list_rules(session_id, node_id))
    import topologies

    # firewall 标记一并固化:来源定义兜底识别的节点(绑定缺标记)若只写 rules,
    # 重启钩子按 bindings 的 firewall 过滤会静默跳过重放
    saved = topologies.set_node_binding_field(
        session_id, node_id, {'firewall': True, 'firewall_rules': rules}
    )
    if not saved:
        raise HTTPException(502, '基线写入部署绑定失败')
    revision = _sync_topology(record, node_id, rules)
    _audit(
        'firewall.export',
        session_id,
        node_id,
        ok=True,
        rules=len(rules),
        deployment_id=deployment_id,
        topology_saved=revision is not None,
        **({'topology_revision': revision} if revision is not None else {}),
    )
    return {
        'ok': True,
        'data': {
            'rules': len(rules),
            'deployment_id': deployment_id,
            'topology_saved': revision is not None,
            'topology_revision': revision,
        },
    }
