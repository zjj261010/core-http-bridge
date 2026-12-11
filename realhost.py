"""真机接入拓扑 — 接管引擎（docs/真机接入拓扑-开发方案.md，2026-12-08）

设计口径（定稿）：
1. 真机不是 CORE 节点：想定以独立段 real_hosts[] 声明，永不传 daemon。仿真世界与真机之间
   由宿主做"接管"——veth 挂进会话网桥 + 内核转发，真机以真实 IP 与仿真节点对等互访（无 NAT）。
2. 接管失败不阻塞演练：任一步失败只记状态、留审计，仿真拓扑照常 RUNTIME（真机是增强不是依赖）。
3. 全部宿主侧命令可重入（ip link replace / iptables -C || -A / systemctl start || systemd-run）——
   bridge 重启后按部署记录幂等重建，不依赖易失的进程内存。
4. 不碰 Docker 的 FORWARD 规则区：放行规则全部落在自定义链 DRILL_REALHOST，回收时整链摘除。

传输层两种模式（按真机声明切换，接管四件共用）：
- tunnel：跨网。ssh -w L3 隧道（走已放行的 TCP/22，零安全组变更），systemd 瞬态单元托管、断线自愈。
  2026-12-04 实证：双向 12ms、真实源 IP 保留。GRE(协议47) 被云安全组挡且明文过公网，不采用。
- routed：内网。不建隧道，宿主按 address 直连转发，真机侧一条回程路由。

模块分层：validate/plan/*_cmds 为纯函数（单测覆盖，依赖注入 runner）；takeover/teardown/restore
为落宿主的执行层，被 topologies.py 的部署钩子与状态回调调用。
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
from dataclasses import dataclass, field

from fastapi import APIRouter, HTTPException

MODES = ('tunnel', 'routed')
CHAIN = 'DRILL_REALHOST'  # iptables 自定义链（与 Docker 规则区隔离）
TUNNEL_BASE = '10.250.0.0/16'  # 隧道点对点网段池，每台真机一个 /30
TUN_NUMBER_OFFSET = 1  # tun 编号偏移：序号 0 → tun1（tun0 留给人工排障，勿占）
FORWARD_HOST_SUFFIX = 1  # 宿主网关在转发网段内的起始偏移（.1 起，被占则顺延避让）
ROUTE_TABLE_BASE = 10001  # 隧道策略路由表基号（按真机序号 +index；避开 local/main/default）
RULE_PRIORITY = 20000  # ip rule 优先级：先于 main(32766)，晚于 local(0)
RUN_TIMEOUT = 25  # 单条宿主命令限时（秒）
PING_COUNT, PING_WAIT = 2, 1  # 可达性探测参数

# 需要是"可达地址"的字段：合法 IPv4/IPv6，禁止空白与 shell 元字符（命令行以列表传参，此处只做语义校验）
_ADDRESS = re.compile(r'^[0-9A-Fa-f:.]{2,45}$')
_ID = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_TEMP_IFACE = re.compile(
    r'^veth\d+\.\d+\.\d+$'
)  # CORE 自动起的接口临时名 veth<节点>.<接口>.<会话短号>


class RealhostError(ValueError):
    """声明不合法或接管失败（消息直接面向用户）"""


# ───────────────────────────── 纯函数层 ─────────────────────────────


def validate_hosts(definition: dict) -> list[dict]:
    """校验并归一化 real_hosts 段（想定保存时调用，不合法即抛 RealhostError）。

    definition 需已含归一化节点（app.TopologyInput.model_dump 形态）；返回深拷贝后的声明列表。
    """
    import copy

    hosts = definition.get('real_hosts') or []
    if not isinstance(hosts, list):
        raise RealhostError('real_hosts 须为数组')
    nodes = {n['id']: n for n in definition.get('nodes') or []}
    used_ids: set[str] = set()
    out = []
    for host in hosts:
        if not isinstance(host, dict):
            raise RealhostError('real_hosts 条目须为对象')
        name = str(host.get('name') or '').strip()
        hid = str(host.get('id') or '').strip()
        mode = str(host.get('mode') or 'tunnel')
        address = str(host.get('address') or '').strip()
        attach = host.get('attach_node')
        if not name:
            raise RealhostError('真机名称不能为空')
        if not _ID.match(hid):
            raise RealhostError(f'{name}：id 须为 1–64 位字母数字 _ . -')
        if hid in used_ids:
            raise RealhostError(f'真机 ID 重复: {hid}')
        used_ids.add(hid)
        if mode not in MODES:
            raise RealhostError(f'{name}：mode 仅支持 {" / ".join(MODES)}')
        if not _ADDRESS.match(address):
            raise RealhostError(f'{name}：真机地址无效（{address!r}）')
        try:
            ipaddress.ip_address(address)
        except ValueError as exc:
            raise RealhostError(f'{name}：真机地址无效（{address!r}）') from exc
        if attach not in nodes:
            raise RealhostError(f'{name}：attach_node 引用的节点不存在（{attach}）')
        node_type = str(nodes[attach].get('type', '')).lower()
        if node_type not in ('switch', 'hub', '4', '5'):
            raise RealhostError(f'{name}：attach_node 须为交换机或集线器（节点 {attach} 不是）')
        host = copy.deepcopy(host)
        host.update(id=hid, name=name, mode=mode, address=address, attach_node=attach)
        if mode == 'tunnel':
            credential = str(host.get('credential') or '').strip()
            if not _ID.match(credential):
                raise RealhostError(f'{name}：隧道模式须指定已登记的凭据名（credential）')
            host['credential'] = credential
            host.setdefault('ssh_user', 'root')
        else:
            host.pop('credential', None)
            host.pop('ssh_user', None)
        if host.get('forward_subnet'):
            value = str(host['forward_subnet']).strip()
            # 必须显式带掩码（裸地址会被 ip_network 当 /32 接受，属用户漏写掩码）；且须为网段边界
            if '/' not in value:
                raise RealhostError(f'{name}：forward_subnet 须带掩码（如 10.0.11.0/24）')
            try:
                ipaddress.ip_network(value, strict=True)
            except ValueError as exc:
                raise RealhostError(
                    f'{name}：forward_subnet 不是合法网段（须为网络地址，如 10.0.11.0/24）'
                ) from exc
        out.append(host)

    # ── 编址重叠校验（撞车三面，保存时静态拦截）──
    ifaces = _link_ifaces(definition)
    name_of = {str(n['id']): (n.get('name') or n['id']) for n in definition.get('nodes') or []}
    networks = []
    for node_id, ip4, mask in ifaces:
        if mask is None:
            continue
        try:
            networks.append((node_id, ip4, ipaddress.ip_interface(f'{ip4}/{mask}').network))
        except ValueError:
            continue
    if any(h['mode'] == 'tunnel' for h in out):
        pool = ipaddress.ip_network(TUNNEL_BASE)
        for node_id, ip4, network in networks:  # R2：隧道池被仿真编址占用
            if network.version == 4 and network.overlaps(pool):
                raise RealhostError(
                    f'拓扑编址网段 {network}（节点 {name_of.get(str(node_id), node_id)}）'
                    f'与隧道地址池 {TUNNEL_BASE} 重叠——隧道点对点地址从该池分配，请更换仿真编址'
                )
    for h in out:
        addr = ipaddress.ip_address(h['address'])
        for node_id, ip4, network in networks:  # R1：真机地址落在拓扑编址内
            if addr.version != 4:
                break
            if addr == ipaddress.ip_address(ip4) or addr in network:
                raise RealhostError(
                    f'{h["name"]}：真机地址 {h["address"]} 与拓扑编址网段 {network}'
                    f'（节点 {name_of.get(str(node_id), node_id)} 接口）重叠——发往真机的包'
                    '会被节点路由/ARP 留在仿真网段内，请更换仿真编址或真机'
                )
        explicit = h.get('forward_subnet')  # R3：手填网段与接入链路实际网段不一致
        derived = forward_subnet_for(definition, h['attach_node'])
        if (
            explicit
            and derived
            and ipaddress.ip_network(explicit, strict=True)
            != ipaddress.ip_network(derived, strict=True)
        ):
            raise RealhostError(
                f'{h["name"]}：forward_subnet（{explicit}）与接入交换机链路网段（{derived}）不一致——'
                '宿主网关挂在接入交换机的网桥上，两网段不一致时回程路由与放行规则全部落空'
            )
    return out


def tunnel_address(index: int) -> tuple[str, str, str]:
    """按序号切出隧道 /30 → (网段 CIDR, 宿主端地址, 真机端地址)。index 从 0 起（部署内真机序号）。"""
    pool = ipaddress.ip_network(TUNNEL_BASE)
    limit = pool.num_addresses // 4
    if not 0 <= index < limit:
        raise RealhostError(f'隧道序号越界: {index}（上限 {limit - 1}）')
    base = int(pool.network_address) + index * 4  # 每 /30 占 4 个地址，按序号在 /16 池内步进
    host, remote = ipaddress.ip_address(base + 1), ipaddress.ip_address(base + 2)
    return f'{ipaddress.ip_address(base)}/30', f'{host}/30', f'{remote}'


def forward_subnet_for(definition: dict, attach_node) -> str | None:
    """从 attach 交换机的链路接口推导转发网段（取该交换机首个带 ip4 的对端接口）。"""
    for link in definition.get('links') or []:
        if attach_node not in (link.get('node1_id'), link.get('node2_id')):
            continue
        other = link.get('iface2') if link.get('node1_id') == attach_node else link.get('iface1')
        ip4, mask = (other or {}).get('ip4'), (other or {}).get('ip4_mask')
        if ip4 and mask:
            try:
                return str(ipaddress.ip_interface(f'{ip4}/{mask}').network)
            except ValueError:
                continue
    return None


def _link_ifaces(definition: dict) -> list[tuple]:
    """全部链路接口的 (node_id, ip4, ip4_mask)——重叠校验与网关避让共用。"""
    out = []
    for link in definition.get('links') or []:
        for key, node_key in (('iface1', 'node1_id'), ('iface2', 'node2_id')):
            iface = link.get(key) or {}
            if iface.get('ip4'):
                out.append((link.get(node_key), iface['ip4'], iface.get('ip4_mask')))
    return out


def pick_forward_ip(network: ipaddress.IPv4Network, definition: dict, attach_node) -> str:
    """宿主网关地址：从 FORWARD_HOST_SUFFIX 偏移起取网段内首个未被节点占用的地址。

    ⚠ 不能固定取 .1——仿真编址习惯把网段 .1 给网关节点（fw=10.0.x.1），同一 L2 两个 .1
    会 ARP 抢答，把既有网关搞坏。自动避让后实际取值随计划落 status；回程路由经
    Plan.forward_ip 单一数据源自动跟随。网段编满（无空闲）报错。
    """
    used = set()
    for node_id, ip4, _mask in _link_ifaces(definition):
        try:
            used.add(ipaddress.ip_address(ip4))
        except ValueError:
            continue
    for offset in range(FORWARD_HOST_SUFFIX, network.num_addresses - 1):  # 跳过网络地址与广播地址
        candidate = ipaddress.ip_address(int(network.network_address) + offset)
        if candidate not in used:
            return f'{candidate}/{network.prefixlen}'
    raise RealhostError(f'转发网段 {network} 内已无空闲地址供宿主网关使用（节点编址占满）')


@dataclass
class Plan:
    """一台真机的接管计划（纯数据；takeover_cmds/teardown_cmds 只读它）"""

    key: str  # 单元名/接口名共用的短键（会话号+真机id 派生，主机名安全字符）
    name: str
    mode: str
    address: str  # 真机可达地址
    core_sid: int
    attach_node: int
    bridge: str  # 会话网桥名 b.<attach>.<sid>
    veth_host: str  # 宿主侧 veth
    veth_bridge: str  # 挂进网桥的 veth
    forward_subnet: str | None = None  # 转发网段 CIDR
    forward_ip: str | None = None  # 宿主在转发网段的地址（带掩码）
    forward_mac: str | None = None  # 宿主网关 veth 的 MAC：节点侧固定网关邻居项用（ARP 多应答防治）
    tun: str | None = None  # tunnel：本端 tun 名
    tunnel_net: str | None = None  # tunnel：/30 CIDR
    tunnel_local: str | None = None  # tunnel：宿主端地址/30
    tunnel_remote: str | None = None  # tunnel：真机端地址
    credential: str | None = None  # tunnel：凭据名
    route_table: int | None = (
        None  # tunnel：策略路由表号（来自仿真网段查表进隧道，不吸宿主自身流量）
    )
    node_routes: list = field(default_factory=list)  # 须下发到仿真节点的回程路由（真机侧地址空间）
    ssh_user: str = 'root'
    unit: str | None = None  # tunnel：systemd 瞬态单元名
    script: str | None = None  # tunnel：隧道脚本路径

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def plan(definition: dict, host: dict, core_sid: int, index: int) -> Plan:
    """由声明生成接管计划。index 为该部署内真机的序号（决定隧道 /30 与 tun 编号）。"""
    safe = re.sub(r'[^A-Za-z0-9]', '', host['id'])[:12] or 'rh'
    key = f'{core_sid}-{safe}'.lower()
    subnet = host.get('forward_subnet') or forward_subnet_for(definition, host['attach_node'])
    if not subnet:
        raise RealhostError(
            f'{host["name"]}：无法确定转发网段——交换机 {host["attach_node"]} 的链路尚未配置 IP，'
            '请先给链路配 IP 或显式填写 forward_subnet'
        )
    network = ipaddress.ip_network(subnet, strict=True)
    if network.version != 4:
        raise RealhostError(f'{host["name"]}：转发网段暂只支持 IPv4')
    if network.num_addresses < 4:
        raise RealhostError(f'{host["name"]}：转发网段 {subnet} 过小')
    forward_ip = pick_forward_ip(network, definition, host['attach_node'])
    p = Plan(
        key=key,
        name=host['name'],
        mode=host['mode'],
        address=host['address'],
        core_sid=int(core_sid),
        attach_node=int(host['attach_node']),
        bridge=f'b.{host["attach_node"]}.{core_sid}',
        veth_host=f'rh{key}h',
        veth_bridge=f'rh{key}b',
        forward_subnet=subnet,
        forward_ip=forward_ip,
    )
    if host['mode'] == 'tunnel':
        p.tunnel_net, p.tunnel_local, p.tunnel_remote = tunnel_address(index)
        p.tun = f'tun{TUN_NUMBER_OFFSET + index}'
        p.credential, p.ssh_user = host['credential'], host.get('ssh_user', 'root')
        p.unit = f'drill-rh-{key}'
        p.script = f'/tmp/drill-rh-{key}.sh'
        p.route_table = ROUTE_TABLE_BASE + index
        # 仿真节点须能回到：隧道对端（真机→节点流量的源地址是隧道对端）+ 真机真实地址（节点主动访问用）
        p.node_routes = [p.tunnel_net, f'{host["address"]}/32']
    else:
        p.node_routes = [f'{host["address"]}/32']  # routed：只对真机本身回程，不吞整段
    return p


def _wait_iface(name: str, tries: int = 20) -> list[str]:
    """等待接口出现（ssh 建 tun 有延迟）——单条 shell 轮询，保持命令清单"每条可直接下发"。
    接口始终不出现则非零退出，执行层按普通失败处理。"""
    return [
        'sh',
        '-c',
        f'for i in $(seq {tries}); do ip link show {name} >/dev/null 2>&1 && exit 0; sleep 0.5; done; exit 1',
    ]


def _ensure_rule(chain: str, *rule: str, insert: int | None = None) -> list[str]:
    """幂等添加一条 iptables 规则：存在则跳过，不存在则追加。

    ⚠ 不能用裸 `iptables -C` 充当"幂等添加"——-C 只检查不写入（2026-12-08 集成实测踩坑：
    链建成空链、FORWARD 无 jump，转发被 Docker 的 DROP 拦住，而状态误报成功）。
    以 `sh -c 'A || B'` 复合命令表达，失败会如实非零，不靠执行层吞错误。
    """
    add = ' '.join(
        ['iptables', '-w', '-I' if insert is not None else '-A', chain]
        + ([str(insert)] if insert is not None else [])
        + list(rule)
    )
    check = ' '.join(['iptables', '-w', '-C', chain] + list(rule))
    return ['sh', '-c', f'{check} 2>/dev/null || {add}']


def _rule_spec(p: Plan) -> str:
    """策略路由规则参数：只吸"来自仿真网段"的包查独立表进隧道。

    ⚠ 不能写主路由表（`ip route replace <真机地址> dev tun`）——那会把宿主自身的相关流量
    （包括建隧道用的 ssh，源=公网 IP）也吸进隧道，隧道断后 ssh 永远走不通，死循环。
    """
    return f'from {p.forward_subnet} table {p.route_table} priority {RULE_PRIORITY}'


def takeover_cmds(p: Plan) -> list[list[str]]:
    """接管的幂等命令序列——**完整自洽**：执行层逐条下发即完成全部接管，不另有游离步骤。

    幂等语义：`ip link add` 已存在报错由执行层按 optional 容忍；规则/链用 `-C || -A` 自幂等。
    """
    cmds: list[list[str]] = [['sysctl', '-w', 'net.ipv4.ip_forward=1']]
    if p.mode == 'tunnel':
        # 先起隧道：本端 tun 由 ssh 建立，初始 DOWN 且无地址（2026-12-08 实测），须等它出现再配置
        cmds += [
            _wait_iface(p.tun),
            ['ip', 'addr', 'replace', p.tunnel_local, 'dev', p.tun],
            ['ip', 'link', 'set', p.tun, 'up'],
        ]
    cmds += [
        ['ip', 'link', 'add', p.veth_host, 'type', 'veth', 'peer', 'name', p.veth_bridge],
        ['ip', 'link', 'set', p.veth_bridge, 'master', p.bridge],
        ['ip', 'addr', 'replace', p.forward_ip, 'dev', p.veth_host],
        ['ip', 'link', 'set', p.veth_host, 'up'],
        ['ip', 'link', 'set', p.veth_bridge, 'up'],
        ['iptables', '-w', '-N', CHAIN],  # 已存在则报错，由 optional 容忍
        _ensure_rule('FORWARD', '-j', CHAIN, insert=1),  # jump 置于 Docker 规则之前
    ]
    if p.mode == 'tunnel':
        cmds += [
            _ensure_rule(CHAIN, '-i', p.tun, '-o', p.veth_host, '-j', 'ACCEPT'),
            _ensure_rule(CHAIN, '-i', p.veth_host, '-o', p.tun, '-j', 'ACCEPT'),
            # 节点用真实地址访问真机（2026-12-08 实测缺口）：宿主主路由表会把该地址送公网口，
            # 策略路由把来自仿真网段的包引进步路由表再进隧道；rule 先 del 再 add 保幂等
            ['sh', '-c', f'ip rule del {_rule_spec(p)} 2>/dev/null; ip rule add {_rule_spec(p)}'],
            [
                'ip',
                'route',
                'replace',
                p.address,
                'via',
                p.tunnel_remote,
                'dev',
                p.tun,
                'table',
                str(p.route_table),
            ],
        ]
    else:
        cmds += [
            _ensure_rule(CHAIN, '-d', p.forward_subnet, '-j', 'ACCEPT'),
            _ensure_rule(CHAIN, '-s', p.forward_subnet, '-j', 'ACCEPT'),
        ]
    return cmds


def takeover_optional(cmd: list[str]) -> bool:
    """重放时"非零即正常"的命令：建链（已存在）、veth 创建（已在位）。其余失败一律如实上报。"""
    if cmd[:2] == ['iptables', '-w'] and cmd[2] == '-N':
        return True
    return cmd[:3] == ['ip', 'link', 'add']


def teardown_cmds(p: Plan) -> list[list[str]]:
    """回收命令（倒序；全部容忍对象不存在）。"""
    cmds: list[list[str]] = []
    if p.mode == 'tunnel':
        cmds += [
            ['iptables', '-w', '-D', CHAIN, '-i', p.tun, '-o', p.veth_host, '-j', 'ACCEPT'],
            ['iptables', '-w', '-D', CHAIN, '-i', p.veth_host, '-o', p.tun, '-j', 'ACCEPT'],
            ['systemctl', 'stop', p.unit],
            ['systemctl', 'reset-failed', p.unit],
            [
                'sh',
                '-c',
                f'ip rule del {_rule_spec(p)} 2>/dev/null; true',
            ],  # 先停脚本再清，防其重建
            ['ip', 'route', 'del', p.address, 'table', str(p.route_table)],
        ]  # 不存在则非零，容忍
    else:
        cmds += [
            ['iptables', '-w', '-D', CHAIN, '-d', p.forward_subnet, '-j', 'ACCEPT'],
            ['iptables', '-w', '-D', CHAIN, '-s', p.forward_subnet, '-j', 'ACCEPT'],
        ]
    cmds += [
        ['ip', 'link', 'del', p.veth_host],  # veth 成对，删一端即两端消失
        ['iptables', '-w', '-D', 'FORWARD', '-j', CHAIN],  # 链空则摘 jump；非空(另有真机在用)时保留
        ['iptables', '-w', '-X', CHAIN],
    ]
    return cmds


def tunnel_script(p: Plan, key_path: str) -> str:
    """生成隧道脚本正文（systemd 单元入口）：断线自愈循环；远端地址+路由随隧道重建。

    本端（宿主）配置同样自愈：tun 由 ssh 建立，断线重连后宿主侧地址与路由随旧 tun 一并消失，
    heal 在隧道存活期间每 10s 重放（addr/route replace 幂等；tun 未就绪时 2>/dev/null 容忍）。
    """
    heal = (
        f'ip addr replace {p.tunnel_local} dev {p.tun} 2>/dev/null; '
        f'ip link set {p.tun} up 2>/dev/null; '
        f'ip route replace {p.address} via {p.tunnel_remote} dev {p.tun} table {p.route_table} 2>/dev/null'
    )
    remote = (
        f'ip link set {p.tun} up && ip addr replace {p.tunnel_remote}/30 peer {p.tunnel_local.split("/")[0]} '
        f'dev {p.tun} && ip route replace {p.forward_subnet} via {p.tunnel_local.split("/")[0]}'
    )
    return f"""#!/bin/bash
# 由 core-http-bridge 生成（真机 {p.name} / 部署 {p.key}）——请勿手改，接管回收时删除
ip rule del {_rule_spec(p)} 2>/dev/null
ip rule add {_rule_spec(p)}
heal() {{ {heal}; }}
while true; do
  ssh -w {p.tun[3:]}:{p.tun[3:]} -o Tunnel=point-to-point \\
      -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \\
      -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \\
      -o ExitOnForwardFailure=yes -o BatchMode=yes -o ConnectTimeout=10 \\
      -i {key_path} {p.ssh_user}@{p.address} '{remote}' &
  ssh_pid=$!
  while kill -0 $ssh_pid 2>/dev/null; do heal; sleep 10; done
  wait $ssh_pid
  ip addr flush dev {p.tun} 2>/dev/null
  sleep 5
done
"""


# ───────────────────────────── 执行层 ─────────────────────────────


def _run(cmd: list[str], timeout: int = RUN_TIMEOUT) -> tuple[int, str]:
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
    return proc.returncode, (proc.stdout or '').strip()


def key_dir():
    from pathlib import Path

    from settings import settings

    return Path(settings.data_dir) / 'realhost-keys'


def key_path(credential: str) -> str:
    if not _ID.match(credential or ''):
        raise RealhostError('凭据名非法')
    return str(key_dir() / credential)


def _audit(action: str, p: Plan, **detail) -> None:
    import platform_db

    platform_db.write_audit(
        action, name=p.name, session_id=p.core_sid, detail={**p.to_dict(), **detail}
    )


def _start_tunnel(p: Plan) -> dict | None:
    """落隧道脚本并起 systemd 瞬态单元。成功返回 None，失败返回错误字典。"""
    import os

    path = key_path(p.credential)
    if not os.path.isfile(path):
        return {'ok': False, 'step': 'credential', 'error': f'凭据私钥不存在: {path}'}
    with open(p.script, 'w', encoding='utf-8') as handle:
        handle.write(tunnel_script(p, path))
    os.chmod(p.script, 0o700)
    if _run(['systemctl', 'is-active', p.unit])[0] != 0:
        # 单元不存在或已停：先清失败态再瞬态启动（Stop 后单元呈 failed，直接 systemd-run 会报已存在）
        _run(['systemctl', 'reset-failed', p.unit])
        _run(['systemctl', 'stop', p.unit])
        rc, out = _run(
            [
                'systemd-run',
                '--unit',
                p.unit,
                '-p',
                'Restart=always',
                '-p',
                'RestartSec=3',
                p.script,
            ]
        )
        if rc:
            return {'ok': False, 'step': 'systemd-run', 'error': out or f'exit {rc}'}
    return None


def ensure(p: Plan) -> dict:
    """幂等执行一次接管，返回 {ok, step, error}。不抛异常——失败如实回报。"""
    try:
        if p.mode == 'tunnel':
            if failure := _start_tunnel(p):
                return failure
        for cmd in takeover_cmds(p):
            rc, out = _run(cmd, timeout=RUN_TIMEOUT + 10 if cmd[0] == 'sh' else RUN_TIMEOUT)
            if rc and not takeover_optional(cmd):
                return {'ok': False, 'step': ' '.join(cmd[:4]), 'error': out or f'exit {rc}'}
        return {'ok': True, 'step': None, 'error': None}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {'ok': False, 'step': 'exception', 'error': str(error)}


def reachable(p: Plan) -> bool:
    """传输层可达探测：tunnel ping 隧道对端；routed ping 真机地址。"""
    target = p.tunnel_remote if p.mode == 'tunnel' else p.address
    rc, _ = _run(
        ['ping', '-c', str(PING_COUNT), '-W', str(PING_WAIT), target], timeout=PING_COUNT * 2 + 3
    )
    return rc == 0


def return_route_cmds(p: Plan) -> list[str]:
    """须在仿真节点内执行的回程路由命令（节点命令通道下发）。

    ⚠ 2026-12-08 集成实测踩坑：只配宿主侧与真机侧时，包能到节点但节点不知道往哪回——
    docker 节点只有直连网段路由、无默认网关，必须显式下发"真机侧网段 via 宿主 veth 地址"。
    2026-12-08 补（第二次实测）：节点用真实地址访问真机同样缺路由——隧道模式补
    真机地址 /32（/30 只覆盖隧道对端，真机→节点的源地址是对端，节点主动访问走 /32）。
    """
    gateway = p.forward_ip.split('/')[0]
    return [f'ip route replace {route} via {gateway}' for route in p.node_routes]


def node_iface_name(iface: dict) -> str:
    """节点内的接口名，与 CORE adopt_iface 的规则一致：显式起名用其名，否则 eth<接口id>。

    ⚠ 2026-12-11 集成实测踩坑：会话**启动前**的链路快照里，接口名一律是 CORE 自动起的临时名
    （veth<节点>.<接口>.<会话短号>），看不出用户有没有显式起名；节点内的最终名要到启动、
    adopt_iface 之后才定。所以下发对象要以启动后回读的链路为准（live_links），这里只作兜底：
    临时名按"没起名"处理。
    """
    name = iface.get('name') or ''
    if not name or _TEMP_IFACE.match(name):
        return f'eth{iface.get("id", 0)}'
    return name


def live_links(core_sid: int) -> list | None:
    """回读会话启动后的链路（字典形态同想定 links）——此时接口名已是节点内的最终名。

    供接管与重启补推确定"往节点的哪个接口下发"；回读失败返回 None，调用方退回定义里的名字。
    """
    try:
        import app

        return [app._link_to_dict(link) for link in app.bridge.get_session(core_sid).links or []]
    except Exception:
        return None


def _attach_peers(definition: dict, attach_node) -> list[tuple]:
    """接入交换机各链路的对端 (node_id, 该节点侧接口)——网关邻居项与回程路由的下发对象。"""
    peers = []
    for link in definition.get('links') or []:
        if attach_node not in (link.get('node1_id'), link.get('node2_id')):
            continue
        if link.get('node1_id') == attach_node:
            peers.append((link.get('node2_id'), link.get('iface2') or {}))
        else:
            peers.append((link.get('node1_id'), link.get('iface1') or {}))
    return peers


def gateway_neighbor_cmds(p: Plan, iface: dict) -> list[str]:
    """节点内固定网关 MAC 的命令（永久邻居项，经节点命令通道下发）。

    ⚠ 2026-12-11 集成实测踩坑：节点广播解析网关地址时宿主对 ARP **多应答**（arp_ignore=0，
    每个设备都应答）——该节点链路上的网桥 p.<n>.<sid>、会话网桥、网关 veth 本尊各回一份，
    先到的往往是那层网桥的 → 节点把发往网关的帧交给网桥设备 → 上送宿主进转发链 →
    被转发默认策略静默丢弃。原生与 docker 节点都中招（对照实验 26 轮 25 轮记错）。
    永久邻居项让节点不再解析；forward_mac 未知时不下发（按"无法固定"如实留空）。
    """
    if not p.forward_mac:
        return []
    gateway = p.forward_ip.split('/')[0]
    return [
        f'ip neigh replace {gateway} lladdr {p.forward_mac} '
        f'dev {node_iface_name(iface)} nud permanent'
    ]


def _iface_mac(name: str) -> str | None:
    """宿主接口的 MAC（ip -o link show 解析）；读不到或命令异常返回 None，调用方按"无法下发"处理。"""
    try:
        rc, out = _run(['ip', '-o', 'link', 'show', 'dev', name])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    found = (
        re.search(r'link/ether\s+([0-9a-f]{2}(?::[0-9a-f]{2}){5})', out or '') if rc == 0 else None
    )
    return found.group(1) if found else None


def _node_exec(node_command, node_id, command) -> tuple[int, str]:
    """经节点命令通道下发一条命令：命令失败回非零码是常态；通道自身抛异常（会话/节点不存在）
    也转成记录——一条异常不得把整批接管状态冲成单条 exception。"""
    try:
        return node_command(node_id, command)
    except Exception as error:
        return -1, f'{type(error).__name__}: {error}'[:200]


def push_node_config(definition: dict, p: Plan, node_command, live: list | None = None) -> dict:
    """向接入网段各节点下发节点侧配置：先网关邻居项、后回程路由（路由一生效，第一包就走对网关）。

    live: 会话启动后回读的链路（live_links），有值时以它定位对端接口（名字最终）；否则用定义。
    逐条如实记录 {node_id, command, rc, output}，不抛异常、不判接管失败——镜像没有 ip、
    容器缺 CAP_NET_ADMIN 等按 rc 非零落在记录里，由前端面板提示。
    """
    neighbors, routes = [], []
    source = {'links': live} if live else definition
    for node_id, iface in _attach_peers(source, p.attach_node):
        pending = [(neighbors, c) for c in gateway_neighbor_cmds(p, iface)]
        pending += [(routes, c) for c in return_route_cmds(p)]
        for sink, command in pending:
            rc, out = _node_exec(node_command, node_id, command)
            sink.append(
                {'node_id': node_id, 'command': command, 'rc': rc, 'output': (out or '')[:200]}
            )
    return {'node_neighbors': neighbors, 'return_routes': routes}


def takeover(
    definition: dict, hosts: list[dict], core_sid: int, node_command=None, live: list | None = None
) -> list[dict]:
    """部署钩子入口：对声明逐台接管。返回持久化用的状态列表（含计划，供重启重建与回收）。

    node_command: 可选的节点命令通道 (node_id, command) -> (rc, output)；提供时向 attach 网段内
    各节点下发网关邻居项与回程路由（push_node_config）。未提供则跳过——节点侧配置随会话存续。
    live: 会话启动后回读的链路（live_links）——节点内接口名以此为准，见 node_iface_name。
    """
    import platform_db

    states = []
    for index, host in enumerate(hosts):
        try:
            p = plan(definition, host, core_sid, index)
        except RealhostError as error:
            states.append(
                {
                    'id': host.get('id'),
                    'name': host.get('name'),
                    'ok': False,
                    'step': 'plan',
                    'error': str(error),
                }
            )
            continue
        result = ensure(p)
        pushed = {'node_neighbors': [], 'return_routes': []}
        if result['ok'] and node_command is not None:
            # 网关 veth 刚由 ensure 建好：读它的 MAC，与回程路由一并下发到接入网段各节点
            p.forward_mac = _iface_mac(p.veth_host)
            pushed = push_node_config(definition, p, node_command, live)
        states.append({**p.to_dict(), **result, **pushed})
        _audit('realhost.takeover', p, ok=result['ok'], step=result['step'], error=result['error'])
    if states:
        platform_db.write_audit(
            'realhost.takeover.summary',
            name=f'session-{core_sid}',
            session_id=core_sid,
            detail={'total': len(states), 'failed': [s['name'] for s in states if not s['ok']]},
        )
    return states


def _state_to_plan(state: dict) -> Plan:
    data = {k: v for k, v in state.items() if k in Plan.__dataclass_fields__}
    if not data.get('node_routes') and state.get('return_route'):
        data['node_routes'] = [state['return_route']]  # 12-08 首版持久化单条 return_route 的兼容
    if data.get('mode') == 'tunnel' and not data.get('route_table'):
        # 首版状态无 route_table——序号从 tun 编号反推（tun1→0），否则会生成 `table None` 坏命令
        try:
            data['route_table'] = ROUTE_TABLE_BASE + (
                int(str(data.get('tun', 'tun1'))[3:]) - TUN_NUMBER_OFFSET
            )
        except ValueError:
            pass
    return Plan(**data)


def teardown(states: list[dict], core_sid: int | None = None) -> list[dict]:
    """回收入口：倒序容忍执行。链非空（另有真机在用）时保留链与 jump。"""
    results = []
    for state in reversed(states or []):
        if 'veth_host' not in state:
            continue
        p = _state_to_plan(state)
        errors = []
        for cmd in teardown_cmds(p):
            rc, out = _run(cmd)
            if rc:
                errors.append(' '.join(cmd[:4]) + ': ' + (out or f'exit {rc}'))
        import os

        if p.script and os.path.isfile(p.script):
            try:
                os.remove(p.script)
            except OSError:
                pass
        results.append({'name': p.name, 'ok': True, 'ignored': errors})
        _audit('realhost.teardown', p, ok=True)
    return results


def restore(channel_for=None) -> list[dict]:
    """bridge 启动时对活跃部署幂等重建接管（命令可重入，重复执行无副作用）。

    channel_for: 可选，(core_sid) -> 节点命令通道。提供时对 running 的部署把节点侧配置
    （网关邻居项 + 回程路由）重放一遍并写回部署记录——早于修复的部署重启即被修复；网关 veth
    若被重建换了 MAC，节点里的永久邻居项也随之更正。stopped 的会话节点已销毁，只重建宿主侧。
    下发对象按启动后的实时链路定位（live_links），回读不到时退回部署记录里的定义。
    """
    import platform_db
    import repository as repo

    restored = []
    for record in repo.read('deployments').values():
        if record.get('status') not in ('running', 'stopped') or not record.get('realhost_state'):
            continue
        if platform_db.drill_status(record.get('drill_id')) not in (None, 'active'):
            continue
        changed = False
        for state in record['realhost_state']:
            if 'veth_host' not in state:
                continue
            p = _state_to_plan(state)
            result = ensure(p)
            entry = {'deployment_id': record['deployment_id'], 'name': state.get('name'), **result}
            if result['ok'] and channel_for and record.get('status') == 'running':
                p.forward_mac = _iface_mac(p.veth_host)
                definition = record.get('execution_definition') or record.get('source') or {}
                pushed = push_node_config(
                    definition,
                    p,
                    channel_for(record.get('core_sid')),
                    live_links(record.get('core_sid')),
                )
                state.update(forward_mac=p.forward_mac, **pushed)
                entry['node_config'] = {
                    'total': len(pushed['node_neighbors']) + len(pushed['return_routes']),
                    'failed': sum(
                        1 for r in pushed['node_neighbors'] + pushed['return_routes'] if r['rc']
                    ),
                }
                changed = True
            restored.append(entry)
        if changed:
            repo.put('deployments', record['deployment_id'], record)
    return restored


def status(deployment_id: str) -> list[dict]:
    """接管状态查询（含实时可达探测），供 GET /deployments/{id}/realhosts。"""
    import repository as repo

    record = repo.read('deployments', deployment_id)
    if not record:
        return []
    active = record.get('status') in ('running', 'stopped')
    out = []
    for state in record.get('realhost_state') or []:
        item = dict(state)
        item['active'] = active
        item['reachable'] = (
            reachable(_state_to_plan(state))
            if active and state.get('ok') and 'veth_host' in state
            else False
        )
        out.append(item)
    return out


# ───────────────────────────── HTTP 端点 ─────────────────────────────

router = APIRouter()


def _load_registry() -> dict:
    import repository as repo

    return repo.read('realhost_credentials') or {}


def _public_key(name: str) -> str:
    return (key_dir() / f'{name}.pub').read_text(encoding='utf-8').strip()


@router.get('/realhosts/credentials')
def list_credentials():
    """已登记的真机接入凭据（只返回公钥指纹与安装命令，私钥永不出宿主）。"""
    import base64
    import hashlib

    out = []
    for name, record in sorted(_load_registry().items()):
        item = {
            'name': name,
            'created_at': record.get('created_at'),
            'address': record.get('address'),
        }
        try:
            public = _public_key(name)
            digest = base64.b64encode(
                hashlib.sha256(base64.b64decode(public.split()[1])).digest()
            ).decode()[:-3]
            item.update(
                fingerprint='SHA256:' + digest,
                public_key=public,
                install_command=f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '{public}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys",
            )
        except OSError:
            item['missing'] = True
        out.append(item)
    return {'ok': True, 'data': out}


@router.post('/realhosts/credentials', status_code=201)
def create_credential(body: dict):
    """生成专用 ed25519 密钥对。私钥落 data_dir/realhost-keys/<name>（600），返回公钥与安装命令。"""
    import os
    import subprocess as sp

    import repository as repo

    name = str((body or {}).get('name') or '').strip()
    address = str((body or {}).get('address') or '').strip() or None
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', name):
        raise HTTPException(400, '凭据名须以字母数字开头，仅含字母数字 _ . -')
    if name in _load_registry():
        raise HTTPException(409, '凭据名已存在')
    directory = key_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    private = directory / name
    if private.exists():
        raise HTTPException(409, '同名私钥文件已存在')
    proc = sp.run(
        ['ssh-keygen', '-t', 'ed25519', '-N', '', '-C', f'realhost-{name}', '-f', str(private)],
        stdout=sp.PIPE,
        stderr=sp.STDOUT,
        text=True,
        stdin=sp.DEVNULL,
        timeout=30,
    )
    if proc.returncode:
        raise HTTPException(500, '密钥生成失败：' + (proc.stdout or '').strip()[:200])
    os.chmod(private, 0o600)
    public = _public_key(name)
    import platform_db

    repo.put(
        'realhost_credentials',
        name,
        {'name': name, 'address': address, 'created_at': repo.now(), 'public_key': public},
    )
    platform_db.write_audit('realhost.credential.create', name=name, detail={'address': address})
    return {
        'ok': True,
        'data': {
            'name': name,
            'public_key': public,
            'address': address,
            'install_command': f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '{public}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys",
        },
    }


def bootstrap_public_key(
    address: str, user: str, password: str, public_key: str, port: int = 22
) -> dict:
    """用密码 SSH 登录一次，把平台公钥追加到真机 authorized_keys。密码用完即弃——不落盘、不进日志。

    存在意义：拿到的真机只有 root 密码时，免去"手动复制公钥→登录→粘贴"三步。
    隧道本身仍走密钥（systemd 单元无人值守，密码无法安全常驻）。paramiko 是 CORE 既有依赖。
    """
    import paramiko

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            address,
            port=port,
            username=user or 'root',
            password=password,
            timeout=15,
            banner_timeout=15,
            auth_timeout=15,
            allow_agent=False,
            look_for_keys=False,
        )
        # 幂等追加：已含同一公钥则不重复写；权限与目录一并修正（真机 ~/.ssh 可能不存在或权限不对）
        command = (
            'umask 077; mkdir -p ~/.ssh && chmod 700 ~/.ssh; touch ~/.ssh/authorized_keys; '
            f"grep -qF '{public_key}' ~/.ssh/authorized_keys || echo '{public_key}' >> ~/.ssh/authorized_keys; "
            'chmod 600 ~/.ssh/authorized_keys; echo BOOTSTRAP_OK'
        )
        _, stdout, stderr = client.exec_command(command, timeout=15)
        output, error = (
            stdout.read().decode(errors='replace'),
            stderr.read().decode(errors='replace'),
        )
        if 'BOOTSTRAP_OK' not in output:
            raise RealhostError('公钥写入失败：' + (error or output).strip()[:200])
        return {'installed': True, 'address': address, 'user': user or 'root'}
    except RealhostError:
        raise
    except paramiko.AuthenticationException as error:
        raise RealhostError('SSH 认证失败（账号或密码不对，或真机禁用了密码登录）') from error
    except (paramiko.SSHException, OSError) as error:
        raise RealhostError(f'无法连接 {address}：{error}'[:200]) from error
    finally:
        client.close()


@router.post('/realhosts/credentials/bootstrap')
def bootstrap_credential(body: dict):
    """一次性密码引导：{name, address, user?, password?, port?}。

    - name 已登记：复用其公钥（不重置密钥对）；未登记：先生成专用密钥对再装。
    - password 只在本请求内使用，不写入任何存储/日志/审计；审计只记"谁给哪台机装了公钥"。
    """
    import platform_db
    import repository as repo

    name = str((body or {}).get('name') or '').strip()
    address = str((body or {}).get('address') or '').strip()
    user = str((body or {}).get('user') or 'root').strip() or 'root'
    password = str((body or {}).get('password') or '')
    port = (body or {}).get('port') or 22
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', name):
        raise HTTPException(400, '凭据名须以字母数字开头，仅含字母数字 _ . -')
    if not _ADDRESS.match(address):
        raise HTTPException(400, '真机地址无效')
    if not password:
        raise HTTPException(400, '请填写 SSH 密码')
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise HTTPException(400, 'SSH 端口须为 1–65535')
    registry = _load_registry()
    if name in registry:
        try:
            public = _public_key(name)
        except OSError as error:
            raise HTTPException(
                409, f'凭据 {name} 已登记但公钥文件缺失，请换名或先删除该凭据'
            ) from error
        created = False
    else:
        created_record = create_credential({'name': name, 'address': address})
        public = created_record['data']['public_key']
        created = True
    try:
        result = bootstrap_public_key(address, user, password, public, port)
    except RealhostError as error:
        if created:  # 引导失败不留下半成品凭据
            repo.remove('realhost_credentials', name)
            for path in (key_dir() / name, key_dir() / f'{name}.pub'):
                try:
                    path.unlink()
                except OSError:
                    pass
        raise HTTPException(400, str(error)) from error
    # 审计不含密码；只记目标与结果
    platform_db.write_audit(
        'realhost.credential.bootstrap',
        name=name,
        detail={'address': address, 'user': user, 'created': created},
    )
    return {
        'ok': True,
        'data': {
            'name': name,
            'created': created,
            **result,
            'install_command': f'（已自动安装到 {address}，无需手动执行）',
        },
    }


@router.delete('/realhosts/credentials/{name}')
def delete_credential(name: str):
    """删除凭据（仅未被活跃部署引用时可删；私钥文件一并清除）。"""
    import repository as repo

    if name not in _load_registry():
        raise HTTPException(404, '凭据不存在')
    used = []
    for record in repo.read('deployments').values():
        if record.get('status') in ('running', 'stopped'):
            used += [
                s.get('name')
                for s in record.get('realhost_state') or []
                if s.get('credential') == name
            ]
    if used:
        raise HTTPException(409, '凭据正被活跃部署使用：' + '、'.join(sorted(filter(None, used))))
    repo.remove('realhost_credentials', name)
    for path in (key_dir() / name, key_dir() / f'{name}.pub'):
        try:
            path.unlink()
        except OSError:
            pass
    import platform_db

    platform_db.write_audit('realhost.credential.delete', name=name)
    return {'ok': True}


@router.get('/deployments/{deployment_id}/realhosts')
def deployment_realhosts(deployment_id: str):
    """接管状态（veth/隧道单元/实时可达），供画布徽标与排障。"""
    return {'ok': True, 'data': status(deployment_id)}
