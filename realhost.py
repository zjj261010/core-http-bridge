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
import threading
from dataclasses import dataclass, field

from fastapi import APIRouter, HTTPException

# 序列化并发真机接管的 tun 序号分配与宿主接管，与 topologies.mutation_lock 独立避免阻塞全站编辑
_takeover_lock = threading.Lock()

MODES = ('tunnel', 'routed')
TRANSPORTS = (
    'ssh',
    'wireguard',
)  # tunnel 承载形态:ssh=现网 Linux(引擎代配隧道远端),wireguard=客户端自理(v1 零真机控制)
WG_PORT_BASE = (
    51820  # wg 监听端口基号:端口 = 51820 + wg_index − 1(真机 #1 = 51820,内网实测 UDP 双通的端口)
)
WG_REGISTRY = (
    'realhost_wireguard'  # wg 注册表集合:真机地址(识别键)→ wg_index(持久——客户端 conf 稳定之根基)
)
CHAIN = 'DRILL_REALHOST'  # iptables 自定义链（与 Docker 规则区隔离）
DEFAULT_TUNNEL_BASE = (
    '10.250.0.0/16'  # 隧道点对点网段池的内置缺省（可在真机接入设置里改），每台真机一个 /30
)
TUN_NUMBER_OFFSET = 1  # tun 编号偏移：序号 0 → tun1（tun0 留给人工排障，勿占）
FORWARD_HOST_SUFFIX = 1  # 宿主网关在转发网段内的起始偏移（.1 起，被占则顺延避让）
ROUTE_TABLE_BASE = 10001  # 隧道策略路由表基号（按真机序号 +index；避开 local/main/default）
RULE_PRIORITY = 20000  # ip rule 优先级：先于 main(32766)，晚于 local(0)
RUN_TIMEOUT = 25  # 单条宿主命令限时（秒）
PROBE_TIMEOUT = 15  # 真机侧只读探测限时（秒，含 ssh 建连）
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


def _machine_key(address) -> str | None:
    """ "同一台真机"的识别键——真机地址（归一化后的地址文本；解析不了的原样比）。"""
    text = str(address or '').strip()
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return text or None


def validate_hosts(definition: dict, pool: str | None = None) -> list[dict]:
    """校验并归一化 real_hosts 段（想定保存与部署时调用，不合法即抛 RealhostError）。

    definition 需已含归一化节点（app.TopologyInput.model_dump 形态）；返回深拷贝后的声明列表。
    pool：当前隧道地址池（CIDR）；不传按内置缺省——纯函数不读仓库，由调用方传 current_pool()。
    """
    import copy

    pool_text = pool or DEFAULT_TUNNEL_BASE
    pool_net = ipaddress.ip_network(pool_text)
    hosts = definition.get('real_hosts') or []
    if not isinstance(hosts, list):
        raise RealhostError('real_hosts 须为数组')
    nodes = {n['id']: n for n in definition.get('nodes') or []}
    used_ids: set[str] = set()
    machines: dict[str, str] = {}  # 识别键 → 首次出现的真机名（R8：同一台真机只能写一处）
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
        if not address:
            # 真机地址是必填项（宿主连真机、节点回程、"同一台真机"识别都靠它），与转发网段无推导关系
            raise RealhostError(f'{name}：真机地址不能为空（填真机自己的地址，不是接入网段）')
        if not _ADDRESS.match(address):
            raise RealhostError(f'{name}：真机地址无效（{address!r}）')
        try:
            addr = ipaddress.ip_address(address)
        except ValueError as exc:
            raise RealhostError(f'{name}：真机地址无效（{address!r}）') from exc
        if addr.version != 4:
            raise RealhostError(f'{name}：真机地址暂只支持 IPv4（{address}）')
        if (
            addr.is_loopback
            or addr.is_unspecified
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
        ):
            raise RealhostError(
                f'{name}：真机地址 {address} 不是可寻址的单播地址'
                '（回环、全零、链路本地、组播、保留地址均不支持）'
            )
        key = _machine_key(address)
        if key in machines:
            # R8：同一台真机在一个想定里只能写一处——两处接同一接入网段时，真机侧两条隧道
            # 各自下发同一条回程路由、互相顶掉，实际只有一条生效；跨会话的占用另由部署前检查拦
            raise RealhostError(
                f'{name}：与 {machines[key]} 是同一台真机（{address}）——'
                '同一台真机在一个想定里只能写一处'
            )
        machines[key] = name
        if mode == 'tunnel' and addr in pool_net:
            # R4：真机自身地址占了池内地址——真机上同一地址会同时出现在网卡与隧道两端
            raise RealhostError(
                f'{name}：真机地址 {address} 落在隧道地址池 {pool_text} 内——'
                '隧道点对点地址从该池分配，请在真机接入设置里更换地址池，或更换真机地址'
            )
        if attach not in nodes:
            raise RealhostError(f'{name}：attach_node 引用的节点不存在（{attach}）')
        node_type = str(nodes[attach].get('type', '')).lower()
        if node_type not in ('switch', 'hub', '4', '5'):
            raise RealhostError(f'{name}：attach_node 须为交换机或集线器（节点 {attach} 不是）')
        host = copy.deepcopy(host)
        host.update(id=hid, name=name, mode=mode, address=address, attach_node=attach)
        if mode == 'tunnel':
            transport = str(host.get('transport') or 'ssh').strip()
            if transport not in TRANSPORTS:
                raise RealhostError(f'{name}：transport 仅支持 {" / ".join(TRANSPORTS)}')
            host['transport'] = transport
            credential = str(host.get('credential') or '').strip()
            if credential:
                # wireguard 下不参与控制(客户端自理),保留仅供接管时给 R10 警示;ssh 承载必须已登记
                host['credential'] = credential
            elif transport == 'ssh':
                raise RealhostError(f'{name}：ssh 承载须指定已登记的凭据名（credential）')
            else:
                host.pop('credential', None)  # wireguard 未声明凭据:连空键也不留(声明如实)
            if transport == 'ssh':
                host.setdefault('ssh_user', 'root')
            else:
                host.pop('ssh_user', None)  # wireguard 零真机控制,SSH 用户随凭据一并无意义
        else:
            host.pop('transport', None)
            host.pop('credential', None)
            host.pop('ssh_user', None)
        if host.get('forward_subnet') is not None:
            value = str(host['forward_subnet']).strip()
            if not value:
                host.pop('forward_subnet', None)
            else:
                # 必须显式带掩码（裸地址会被 ip_network 当 /32 接受，属用户漏写掩码）；且须为网段边界
                if '/' not in value:
                    raise RealhostError(f'{name}：forward_subnet 须带掩码（如 10.0.11.0/24）')
                try:
                    value = str(ipaddress.ip_network(value, strict=True))
                except ValueError as exc:
                    raise RealhostError(
                        f'{name}：forward_subnet 不是合法网段（须为网络地址，如 10.0.11.0/24）'
                    ) from exc
                host['forward_subnet'] = value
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
        for node_id, ip4, network in networks:  # R2：隧道池被仿真编址占用
            if network.version == 4 and network.overlaps(pool_net):
                raise RealhostError(
                    f'拓扑编址网段 {network}（节点 {name_of.get(str(node_id), node_id)}）'
                    f'与隧道地址池 {pool_text} 重叠——隧道点对点地址从该池分配，请更换仿真编址'
                )
        for h in out:  # R2 补充：手填 forward_subnet 也不得与隧道地址池重叠（链路未配 IP 时的漏口）
            explicit = h.get('forward_subnet')
            if explicit and ipaddress.ip_network(explicit, strict=True).overlaps(pool_net):
                raise RealhostError(
                    f'{h["name"]}：forward_subnet（{explicit}）与隧道地址池 {pool_text} 重叠'
                    '——隧道点对点地址从该池分配，请更换转发网段或隧道地址池'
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


def tunnel_address(index: int, pool: str | None = None) -> tuple[str, str, str]:
    """按序号切出隧道 /30 → (网段 CIDR, 宿主端地址, 真机端地址)。

    index 从 0 起，是**全宿主范围**的隧道序号（见 used_indexes），不是部署内的下标；
    pool 不传按内置缺省。
    """
    network = ipaddress.ip_network(pool or DEFAULT_TUNNEL_BASE)
    limit = network.num_addresses // 4
    if not 0 <= index < limit:
        raise RealhostError(f'隧道序号越界: {index}（上限 {limit - 1}）')
    base = int(network.network_address) + index * 4  # 每 /30 占 4 个地址，按序号在池内步进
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


def validate_pool(value) -> str:
    """校验隧道地址池：合法 IPv4 网段（须为网段地址）、前缀不大于 /30（每台真机占一个 /30）。返回规范化 CIDR。"""
    text = str(value or '').strip()
    if not text:
        raise RealhostError('隧道地址池不能为空')
    try:
        network = ipaddress.ip_network(text, strict=True)
    except ValueError as error:
        raise RealhostError(
            f'隧道地址池 {text!r} 不是合法的网段地址（形如 10.251.0.0/16，主机位须为 0）'
        ) from error
    if network.version != 4:
        raise RealhostError('隧道地址池暂只支持 IPv4')
    if network.prefixlen > 30:
        raise RealhostError(f'隧道地址池 {network} 过小：每台真机要占一个 /30')
    return str(network)


def next_index(used) -> int:
    """全宿主范围的最小未占用隧道序号。"""
    index = 0
    while index in used:
        index += 1
    return index


def pick_forward_ip(network: ipaddress.IPv4Network, definition: dict, attach_node, taken=()) -> str:
    """宿主网关地址：从 FORWARD_HOST_SUFFIX 偏移起取网段内首个未被占用的地址。

    ⚠ 不能固定取 .1——仿真编址习惯把网段 .1 给网关节点（fw=10.0.x.1），同一 L2 两个 .1
    会 ARP 抢答，把既有网关搞坏。自动避让后实际取值随计划落 status；回程路由经
    Plan.forward_ip 单一数据源自动跟随。网段编满（无空闲）报错。
    taken：同一部署内别的真机已取走的网关地址——多台真机接同一台交换机时依次顺延
    （2026-12-11 实测：两台都拿 .1，网关地址撞车）。
    """
    used = set(taken)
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
    transport: str = (
        'ssh'  # tunnel 承载形态:ssh=引擎代配隧道远端;wireguard=客户端自理(v1 零真机控制)
    )
    wg: str | None = None  # wireguard：接口名 wgN
    wg_port: int | None = None  # wireguard：监听端口(51820 + wg_index − 1)
    wg_index: int | None = (
        None  # wireguard：持久身份序号(注册表按真机地址分配,定接口名/端口,conf 稳定之根基)
    )
    wg_slice: int | None = (
        None  # wireguard：池内片序号(与 ssh 隧道共用全宿主片池,持久于注册表,定 /30 与路由表)
    )
    wg_host_key: str | None = (
        None  # wireguard：宿主私钥文件路径(execution 层 ensure 时就绪;不存密钥本体)
    )
    wg_client_pub: str | None = (
        None  # wireguard：真机端公钥文本(服务端 Peer 用;客户端私钥只在 conf 下发时读文件)
    )
    wg_userspace: bool = False  # wireguard：用户态承载(wireguard-go)。内核无模块(如 4.19)时
    # ensure 探测自动回落,随 Plan 持久——回收据此补杀用户态守护进程(删接口自退,此处兜底)

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def plan(
    definition: dict,
    host: dict,
    core_sid: int,
    index: int,
    pool: str | None = None,
    taken=(),
    wg_index: int | None = None,
) -> Plan:
    """由声明生成接管计划。

    index：隧道片序号（决定 /30 与策略表号），全宿主范围内分配，见 used_indexes——ssh 与
    wireguard 共用同一片池；pool：当前隧道地址池，不传按内置缺省；taken：本部署内已被别的
    真机取走的网关地址。wireguard 承载另须 wg_index（持久身份序号，定接口名 wgN 与监听端口，
    注册表按真机地址持久）——身份与片址分离，混布互不碰撞（2026-12-24 复检）。
    """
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
    forward_ip = pick_forward_ip(network, definition, host['attach_node'], taken)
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
        if host.get('transport') == 'wireguard':
            if wg_index is None:
                raise RealhostError(f'{host["name"]}：wg 身份序号缺失（wg_identity_for 未调用）')
            # index=片序号(全宿主片池,与 ssh 共用);wg_index=身份序号(接口/端口)。两者都持久,
            # 但语义分离:身份稳定 conf,片址稳定编址——混布时谁也不占谁的 /30 与路由表
            p.tunnel_net, p.tunnel_local, p.tunnel_remote = tunnel_address(index, pool)
            p.transport = 'wireguard'
            p.wg_slice = index
            p.wg = f'wg{wg_index}'
            p.wg_port = WG_PORT_BASE + wg_index - 1
            p.wg_index = wg_index
            p.route_table = ROUTE_TABLE_BASE + index
        else:
            p.tunnel_net, p.tunnel_local, p.tunnel_remote = tunnel_address(index, pool)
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
    """策略路由规则参数：只吸"从本部署网关 veth 进来、源属仿真网段"的包查独立表进隧道。

    ⚠ 不能写主路由表（`ip route replace <真机地址> dev tun`）——那会把宿主自身的相关流量
    （包括建隧道用的 ssh，源=公网 IP）也吸进隧道，隧道断后 ssh 永远走不通，死循环。
    iif 把规则钉在本部署的网关 veth 上（纵深防护）：只按源网段匹配时，接入网段相同的两个
    部署会抢同一条规则；接入网段撞车另由 check_deploy_conflicts 在建会话前拒绝。
    """
    return (
        f'from {p.forward_subnet} iif {p.veth_host} table {p.route_table} priority {RULE_PRIORITY}'
    )


def _legacy_rule_spec(p: Plan) -> str:
    """加 iif 之前的规则形态（2026-12-11 起）。回收与重放时一并删除，升级不留残留规则。"""
    return f'from {p.forward_subnet} table {p.route_table} priority {RULE_PRIORITY}'


def takeover_cmds(p: Plan) -> list[list[str]]:
    """接管的幂等命令序列——**完整自洽**：执行层逐条下发即完成全部接管，不另有游离步骤。

    幂等语义：`ip link add` 已存在报错由执行层按 optional 容忍；规则/链用 `-C || -A` 自幂等。
    """
    cmds: list[list[str]] = [['sysctl', '-w', 'net.ipv4.ip_forward=1']]
    if p.mode == 'tunnel' and p.transport == 'wireguard':
        if not p.wg_host_key or not p.wg_client_pub:
            raise RealhostError('wg 密钥未就绪(ensure 未生成/载入)')
        # 裸 ip/wg 命令(不用 wg-quick——AllowedIPs 路由会污染 main 表)。内核态 ip link add 同步
        # 返回;用户态(wireguard-go,内核无模块如 4.19 的宿主)先 setsid 拉守护进程再等接口出现
        # ——它实现标准 WG netlink,wg set/show 直管,后续命令两条路完全一致。密钥:宿主私钥按
        # 文件路径交给 wg(不进命令文本)
        if p.wg_userspace:
            cmds += [
                # setsid 脱离会话存活(bridge 重启不影响);日志落 /var/log 便于现场排障。
                # 二进制定位不依赖 bridge 进程 PATH(单元级 Environment 覆盖会静默破坏):
                # command -v 失败落 /usr/local/bin 兜底
                [
                    'sh',
                    '-c',
                    f'WGGO=$(command -v wireguard-go || echo /usr/local/bin/wireguard-go); '
                    f'setsid "$WGGO" {p.wg} >>/var/log/wireguard-go-{p.wg}.log 2>&1 & sleep 0.2; true',
                ],
                # 等用户态接口就绪(tun 注册需 1~2s);失败时把守护进程日志尾带出来——真实报错
                # (如缺 /dev/net/tun、架构不符)只在日志文件里,面板/审计只看到 exit 1 无从定障
                [
                    'sh',
                    '-c',
                    f'for i in $(seq 1 25); do ip link show {p.wg} >/dev/null 2>&1 && exit 0; sleep 0.3; done; '
                    f"echo '--- wireguard-go 日志尾 ---'; tail -5 /var/log/wireguard-go-{p.wg}.log 2>/dev/null; exit 1",
                ],
            ]
        else:
            cmds += [['ip', 'link', 'add', p.wg, 'type', 'wireguard']]
        cmds += [
            ['wg', 'set', p.wg, 'listen-port', str(p.wg_port), 'private-key', p.wg_host_key],
            # allowed-ips 须含真机真实地址 /32:wg 按"内层源地址"做对端过滤(加密路由)。节点主动
            # 访问真机真实地址时,回包源地址是真机自己的地址而非隧道对端——只放行 tunnel_remote
            # 会把这类回包静默丢弃(节点侧表现为连接发出去了、永远等不到回包)。2026-12-24 复检抓出
            [
                'wg',
                'set',
                p.wg,
                'peer',
                p.wg_client_pub,
                'allowed-ips',
                f'{p.tunnel_remote}/32,{p.address}/32',
            ],
            ['ip', 'addr', 'replace', p.tunnel_local, 'dev', p.wg],
            ['ip', 'link', 'set', p.wg, 'up'],
        ]
    elif p.mode == 'tunnel':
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
        iface = p.wg if p.transport == 'wireguard' else p.tun
        cmds += [
            _ensure_rule(CHAIN, '-i', iface, '-o', p.veth_host, '-j', 'ACCEPT'),
            _ensure_rule(CHAIN, '-i', p.veth_host, '-o', iface, '-j', 'ACCEPT'),
            # 节点用真实地址访问真机（2026-12-08 实测缺口）：宿主主路由表会把该地址送公网口，
            # 策略路由把来自仿真网段的包引进策略表再进隧道；rule 先 del（含旧形态）再 add 保幂等
            [
                'sh',
                '-c',
                f'ip rule del {_legacy_rule_spec(p)} 2>/dev/null; ip rule del {_rule_spec(p)} '
                f'2>/dev/null; ip rule add {_rule_spec(p)}',
            ],
            [
                'ip',
                'route',
                'replace',
                p.address,
                'via',
                p.tunnel_remote,
                'dev',
                iface,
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
    if p.mode == 'tunnel' and p.transport == 'wireguard':
        iface = p.wg
        cmds += [
            # 用户态承载补杀(删接口守护进程自退,此处兜底;[w] 括号防 pkill 自匹配——sh 自身
            # 命令行含 pattern 文本,正则 [w]ireguard 不匹配它;$ 锚定防 wg1 误杀 wg12 的守护进程)。
            # 内核态无此进程,pkill 空转容忍
            ['sh', '-c', f'pkill -f "[w]ireguard-go {iface}$" 2>/dev/null; true'],
            ['iptables', '-w', '-D', CHAIN, '-i', iface, '-o', p.veth_host, '-j', 'ACCEPT'],
            ['iptables', '-w', '-D', CHAIN, '-i', p.veth_host, '-o', iface, '-j', 'ACCEPT'],
            ['ip', 'link', 'del', iface],
            [
                'sh',
                '-c',
                f'ip rule del {_legacy_rule_spec(p)} 2>/dev/null; ip rule del {_rule_spec(p)} '
                '2>/dev/null; true',
            ],  # 无 systemd 单元——接口即隧道，删掉即回收；密钥与 wg_index 持久，下次接管原样重建
            ['ip', 'route', 'del', p.address, 'table', str(p.route_table)],
        ]  # 不存在则非零，容忍
    elif p.mode == 'tunnel':
        iface = p.tun
        cmds += [
            ['iptables', '-w', '-D', CHAIN, '-i', p.tun, '-o', p.veth_host, '-j', 'ACCEPT'],
            ['iptables', '-w', '-D', CHAIN, '-i', p.veth_host, '-o', p.tun, '-j', 'ACCEPT'],
            ['systemctl', 'stop', p.unit],
            ['systemctl', 'reset-failed', p.unit],
            [
                'sh',
                '-c',
                f'ip rule del {_legacy_rule_spec(p)} 2>/dev/null; ip rule del {_rule_spec(p)} '
                '2>/dev/null; true',
            ],  # 先停脚本再清，防其重建；加 iif 之前的旧形态规则一并清掉
            ['ip', 'route', 'del', p.address, 'table', str(p.route_table)],
        ]  # 不存在则非零，容忍
    else:
        cmds += [
            ['iptables', '-w', '-D', CHAIN, '-d', p.forward_subnet, '-j', 'ACCEPT'],
            ['iptables', '-w', '-D', CHAIN, '-s', p.forward_subnet, '-j', 'ACCEPT'],
        ]
    cmds += [
        ['ip', 'link', 'del', p.veth_host],  # veth 成对，删一端即两端消失
        _release_chain(),
    ]
    return cmds


def _release_chain() -> list[str]:
    """共用链的收尾：链空才摘 FORWARD 入口并删链；链内还有别的规则（另有真机在用）时原样保留。

    ⚠ 2026-12-11 实测踩坑：此前无条件 `-D FORWARD -j CHAIN`——回收任一会话都会摘掉共用
    入口，别的会话的规则还在链里却再也匹配不到，真机接入静默失效（状态仍显示可达）。
    链不存在时 `-S` 无输出，照样走摘除分支（两条命令都容忍对象不存在）。
    """
    check = f'iptables -w -S {CHAIN} 2>/dev/null | grep -qv "^-N {CHAIN}" '
    return [
        'sh',
        '-c',
        f'{check}|| {{ iptables -w -D FORWARD -j {CHAIN}; iptables -w -X {CHAIN}; }}; true',
    ]


def tunnel_script(p: Plan, key_path: str) -> str:
    """生成隧道脚本正文（systemd 单元入口）：断线自愈循环；远端地址+路由随隧道重建。

    本端（宿主）配置同样自愈：tun 由 ssh 建立，断线重连后宿主侧地址与路由随旧 tun 一并消失，
    heal 在隧道存活期间每 10s 重放（addr/route replace 幂等；tun 未就绪时 2>/dev/null 容忍）。
    """
    heal = (
        f'ip addr replace {p.tunnel_local} dev {p.tun} 2>/dev/null; '
        f'ip link set {p.tun} up 2>/dev/null; '
        f'ip route replace {p.address} via {p.tunnel_remote} dev {p.tun} table {p.route_table} 2>/dev/null; '
        # 共用入口被摘时补回（升级前版本的回收会无条件摘），位置仍在 Docker 规则之前
        f'iptables -w -C FORWARD -j {CHAIN} 2>/dev/null || iptables -w -I FORWARD 1 -j {CHAIN}'
    )
    remote = (
        f'ip link set {p.tun} up && ip addr replace {p.tunnel_remote}/30 peer {p.tunnel_local.split("/")[0]} '
        f'dev {p.tun} && ip route replace {p.forward_subnet} via {p.tunnel_local.split("/")[0]}'
    )
    return f"""#!/bin/bash
# 由 core-http-bridge 生成（真机 {p.name} / 部署 {p.key}）——请勿手改，接管回收时删除
ip rule del {_legacy_rule_spec(p)} 2>/dev/null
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


def wg_registry() -> dict:
    import repository as repo

    return repo.read(WG_REGISTRY) or {}


def used_wg_interfaces() -> set[int]:
    """宿主现有 wgN 设备的序号——异常退出未回收的孤儿接口与人工接口同样占号(同 used_indexes 哲学)。"""
    rc, out = _run(['ip', '-o', 'link', 'show'])
    return {int(m) for m in re.findall(r'\bwg(\d+):', out if rc == 0 and out else '')}


def wg_identity_for(address: str, name: str, extra_used=()) -> dict:
    """真机的持久 wg 身份：{'wg_index': 接口名/端口序号, 'wg_slice': 池内片序号}。

    身份按真机地址（识别键）绑定——同一台真机跨部署永远同一接口、同一端口、同一 /30，
    客户端 conf 稳定之根基（设计四①）。两个序号语义分离（2026-12-24 复检）：
    wg_index 只在 wg 域内分配（注册表 ∪ 宿主 wgN 设备，孤儿接口同 used_indexes 哲学）；
    wg_slice 在全宿主片池内分配（used_indexes 同时计入 ssh 隧道与 wg 注册表/活跃片，
    混布互不碰撞）。旧条目只存了 wg_index 时按新规则补片序号回填。幂等；并发由
    _takeover_lock 串行化。
    """
    import repository as repo

    key = _machine_key(address) or address
    reg = repo.read(WG_REGISTRY) or {}
    entry = reg.get(key) or {}
    wg_index = int(entry['wg_index']) if entry.get('wg_index') else None
    wg_slice = int(entry['wg_slice']) if entry.get('wg_slice') is not None else None
    if wg_index is None:
        used = {int(e['wg_index']) for e in reg.values() if e.get('wg_index')}
        used |= used_wg_interfaces()
        wg_index = 1
        while wg_index in used:
            wg_index += 1
    if wg_slice is None:
        # extra_used:同一部署批次里先前分配的片（ssh 或 wg）——它们还不在活跃部署记录里,
        # 全局 used_indexes 看不见,不传入就会同批互抢（2026-12-24 三轮复检）
        used = used_indexes() | set(extra_used or ())
        wg_slice = 0
        while wg_slice in used:
            wg_slice += 1
    if entry.get('wg_index') and entry.get('wg_slice') is not None:
        return {'wg_index': wg_index, 'wg_slice': wg_slice}
    with repo.transaction():
        repo.put(
            WG_REGISTRY,
            key,
            {
                'wg_index': wg_index,
                'wg_slice': wg_slice,
                'name': name,
                'address': address,
                'created': repo.now(),
            },
        )
    return {'wg_index': wg_index, 'wg_slice': wg_slice}


def _wg_keypair(priv, pub, runner) -> None:
    """生成一对 wg 密钥到给定路径(wg genkey | wg pubkey);缺失即生成,幂等。runner 注入供测试。"""
    import os

    d = key_dir()
    d.mkdir(parents=True, exist_ok=True)
    run = runner or _run
    if priv.exists() and pub.exists():
        return
    rc, out = run(['sh', '-c', f'wg genkey | tee {priv} | wg pubkey > {pub}'])
    if rc:
        raise RealhostError('生成 wg 密钥失败:' + (out or f'exit {rc}'))
    os.chmod(priv, 0o600)


def wg_host_keypair(runner=None) -> tuple[str, str]:
    """宿主全局一对 wg 密钥(wg-host.key/.pub,0600):所有接口同一私钥,客户端 conf 的 Peer PublicKey 恒定。"""
    d = key_dir()
    priv, pub = d / 'wg-host.key', d / 'wg-host.pub'
    _wg_keypair(priv, pub, runner)
    return str(priv), pub.read_text(encoding='utf-8').strip()


def wg_client_keypair(address: str, runner=None) -> tuple[str, str]:
    """真机一对 wg 密钥(wg-<识别键>.client.key/.pub):.pub 进服务端 Peer,.key 只在 conf 下发时读文件。"""
    machine_key = _machine_key(address) or address
    if not _ID.match(machine_key):
        raise RealhostError('真机识别键非法')
    d = key_dir()
    priv, pub = d / f'wg-{machine_key}.client.key', d / f'wg-{machine_key}.client.pub'
    _wg_keypair(priv, pub, runner)
    return str(priv), pub.read_text(encoding='utf-8').strip()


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


def tunnel_failure(p: Plan) -> dict:
    """等隧道接口超时的失败——面板原样显示这段，要给得出结论的原因，不是裸 `exit 1`。

    2026-12-11 实测：真机连不上、凭据不对、隧道编号被占，落到面板上全是「接入失败：exit 1」。
    """
    return {
        'ok': False,
        'step': 'tunnel',
        'error': f'隧道未建立（等待 {p.tun} 超时）：真机 SSH 连不上、凭据不对，或隧道编号被占用。'
        f'排查：journalctl -u {p.unit}',
    }


def ensure(p: Plan) -> dict:
    """幂等执行一次接管，返回 {ok, step, error}。不抛异常——失败如实回报。"""
    try:
        wait = None
        if p.mode == 'tunnel' and p.transport == 'wireguard':
            # 密钥就绪(execution 层:缺失即生成)+ 身份字段回填——命令序列是 p 的纯函数
            p.wg_host_key, _ = wg_host_keypair()
            _, client_pub = wg_client_keypair(p.address)
            p.wg_client_pub = client_pub
            if failure := _wg_userspace_decision(p):  # 内核模块探测→无则回落 wireguard-go
                return failure
        elif p.mode == 'tunnel':
            wait = _wait_iface(p.tun)
            if failure := _start_tunnel(p):
                return failure
        for cmd in takeover_cmds(p):
            rc, out = _run(cmd, timeout=RUN_TIMEOUT + 10 if cmd[0] == 'sh' else RUN_TIMEOUT)
            if rc and not takeover_optional(cmd):
                if cmd == wait:
                    return tunnel_failure(p)
                return {'ok': False, 'step': ' '.join(cmd[:4]), 'error': out or f'exit {rc}'}
        return {'ok': True, 'step': None, 'error': None}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {'ok': False, 'step': 'exception', 'error': str(error)}


def _wg_userspace_decision(p: Plan) -> dict | None:
    """内核 wireguard 模块探测；缺失时自动回落 wireguard-go 用户态承载（2026-12-25）。

    探测用临时接口名真建一次（最可靠：内核内建 =y 时无模块文件，modinfo 会误报缺失）；
    判定结果随 Plan 持久（wg_userspace）——teardown 据此补杀用户态守护进程。
    回落仅要求 /dev/net/tun，与内核版本无关；二进制缺失则如实报错（不静默走内核态）。
    """
    probe = 'probe-' + (p.wg or 'wg0')
    _run(['ip', 'link', 'del', probe])  # 清理上次异常残留（容忍不存在）
    rc, out = _run(['ip', 'link', 'add', probe, 'type', 'wireguard'])
    if rc == 0:
        _run(['ip', 'link', 'del', probe])
        p.wg_userspace = False
        return None
    rc, out = _run(['sh', '-c', 'command -v wireguard-go || test -x /usr/local/bin/wireguard-go'])
    if rc != 0:
        return {
            'ok': False,
            'step': 'wireguard 承载探测',
            'error': (
                '内核无 wireguard 模块且未安装 wireguard-go(PATH 或 /usr/local/bin)——'
                '4.19 等旧内核须装用户态承载'
                f'（ip link add 探测: {(out or f"exit {rc}")[:120]}）'
            ),
        }
    p.wg_userspace = True
    return None


def reachable(p: Plan) -> bool:
    """传输层可达探测：tunnel ping 隧道对端；routed ping 真机地址。"""
    target = p.tunnel_remote if p.mode == 'tunnel' else p.address
    rc, _ = _run(
        ['ping', '-c', str(PING_COUNT), '-W', str(PING_WAIT), target], timeout=PING_COUNT * 2 + 3
    )
    return rc == 0


def _wg_handshake_age(iface: str) -> int | None:
    """wgN 最后握手秒数(面板「最后握手 N 秒前」)——比 ping 可靠(客户端防火墙可能拦 ICMP)。
    查询失败返回 None:只作展示,不作可达判据(可达性由 reachable 负责)。"""
    import time as _time

    rc, out = _run(['wg', 'show', iface, 'latest-handshakes'])
    if rc:
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                return max(0, int(_time.time()) - int(parts[-1]))
            except ValueError:
                continue
    return None


# ═══════════════════════════════════════════════
# 真机一键体检（2026-12-30,工作计划第一阶段项 5）
# 全部只读:不建对象/不改状态/不碰配置;平台对真机零控制——不 ssh 真机,
# 真机侧状态只经「节点 → 真机连通性」间接反映(素材:realhost_matrix.py 只读探针)。
# ═══════════════════════════════════════════════

CHECKUP_IFACE_HINT = '接口不存在=引擎没铺好或被清理，重新部署或重启会话重建'


def checkup(p: Plan, node_command=None, neighbors=None) -> dict:
    """真机体检单:按 transport/mode 逐层只读探测,返回分组结果与失败建议。

    node_command(node_id, command) 为节点内命令通道(与 takeover 同款注入);宿主命令走 _run。
    neighbors 为部署 state 里的 node_neighbors(非 Plan 字段,_state_to_plan 不带,由端点直传);
    通道为 None 或 neighbors 缺失(旧部署)时,节点侧两组如实标注「无法体检」。
    真机侧不做任何探测(零控制原则),只经节点连通性间接反映。"""
    groups: list[dict] = []
    failed: list[str] = []
    wg = p.transport == 'wireguard'
    iface = p.wg if wg else p.tun

    def item(label, ok, value, hint=None):
        entry = {'label': label, 'ok': ok, 'value': value}
        if hint and not ok:
            entry['hint'] = hint
        if ok is False:
            failed.append(label)
        return entry

    def count_of(cmd: list[str]) -> int:
        """sh -c 计数探测:取 stdout 尾行数字;查询失败 -1。"""
        rc, out = _run(cmd, timeout=PROBE_TIMEOUT)
        if rc:
            return -1
        tail = out.splitlines()[-1].strip() if out.strip() else '0'
        try:
            return int(tail)
        except ValueError:
            return -1

    # ── 隧道层 ──
    rc_iface, _ = _run(['ip', 'link', 'show', iface], timeout=PROBE_TIMEOUT)
    items = [
        item(
            '接口在位',
            rc_iface == 0,
            f'{iface} 在位' if rc_iface == 0 else '不在',
            CHECKUP_IFACE_HINT,
        )
    ]
    if wg:
        age = _wg_handshake_age(p.wg)
        if age is None:
            items.append(
                item(
                    '握手新鲜度',
                    False,
                    '查询失败',
                    '握手查询失败=接口不在或 wg 命令不可用，先看上一项',
                )
            )
        elif age <= 180:
            items.append(item('握手新鲜度', True, f'最后握手 {age} 秒前'))
        elif age <= 600:
            items.append(
                item(
                    '握手新鲜度',
                    None,
                    f'最后握手 {age} 秒前（偏旧）',
                    '握手偏旧=真机客户端可能在断线边缘，留意观察',
                )
            )
        else:
            items.append(
                item(
                    '握手新鲜度',
                    False,
                    f'最后握手 {age} 秒前',
                    '长时间没握手=真机客户端没在跑或网络断了，先查真机 WireGuard 服务',
                )
            )
        if p.wg_userspace:
            rc_go, out_go = _run(
                ['sh', '-c', f'pgrep -f "[w]ireguard-go {p.wg}$" || true'], timeout=PROBE_TIMEOUT
            )
            alive = rc_go == 0 and bool(out_go.strip())
            items.append(
                item(
                    '用户态承载进程',
                    alive,
                    '在位' if alive else '不在',
                    'wireguard-go 守护进程不在了，重启会话自愈重建',
                )
            )
    elif p.unit:
        rc_u, out_u = _run(['systemctl', 'is-active', p.unit], timeout=PROBE_TIMEOUT)
        items.append(
            item(
                '隧道单元',
                rc_u == 0 and out_u.strip() == 'active',
                out_u.strip() or '未知',
                '隧道单元挂了，重启会话自愈重建',
            )
        )
    groups.append({'key': 'tunnel', 'label': '隧道', 'items': items})

    # ── 宿主路由层 ──
    expected_rules = 2 if p.mode == 'routed' else 1
    n_rules = count_of(['sh', '-c', f"ip rule show | grep -c 'lookup {p.route_table}' || true"])
    n_route = count_of(
        ['sh', '-c', f'ip route show table {p.route_table} | grep -c {p.address} || true']
    )
    groups.append(
        {
            'key': 'route',
            'label': '宿主路由',
            'items': [
                item(
                    '策略规则',
                    n_rules >= expected_rules,
                    f'{n_rules} 条（期望 ≥{expected_rules}）',
                    '路由规则缺失=引擎没铺好',
                ),
                item(
                    '隧道网段路由',
                    n_route >= 1,
                    f'{n_route} 条',
                    '真机地址不在隧道路由表=引擎没铺好',
                ),
            ],
        }
    )

    # ── 转发链层 ──
    n_chain = count_of(
        ['sh', '-c', "iptables -w -S DRILL_REALHOST 2>/dev/null | grep -vc '^-N' || true"]
    )
    n_jump = count_of(
        ['sh', '-c', 'iptables -w -S FORWARD 2>/dev/null | grep -c DRILL_REALHOST || true']
    )
    groups.append(
        {
            'key': 'chain',
            'label': '转发链',
            'items': [
                item(
                    'DRILL_REALHOST 链',
                    n_chain >= 1,
                    f'{n_chain} 条规则',
                    '链空=引擎没铺好或被宿主防火墙操作清掉',
                ),
                item('FORWARD 跳转', n_jump >= 1, f'{n_jump} 条', '跳转不在=节点→真机转发会被丢'),
            ],
        }
    )

    # ── 连通(宿主→真机) ──
    host_ok = reachable(p)
    node_group = {
        'key': 'node',
        'label': '节点侧与连通',
        'items': [
            item(
                '宿主 → 真机连通',
                host_ok,
                '通' if host_ok else '不通',
                '隧道通但 ping 不通=真机防火墙拦 ICMP，看握手更准',
            ),
        ],
    }

    # ── 节点侧 + 连通(节点→真机):需会话运行中的节点命令通道 ──
    neighbors = neighbors or []
    if not node_command:
        node_group['items'].append(
            item(
                '节点侧体检', None, '未体检', '节点侧探测需会话运行中——在会话面板里发起体检即可覆盖'
            )
        )
    elif not neighbors:
        node_group['items'].append(
            item('节点侧体检', None, '不可体检', '该部署早于节点侧配置下发，重新部署后可体检节点侧')
        )
    else:
        target = p.tunnel_remote if p.mode == 'tunnel' else p.address
        for entry in neighbors:
            nid = entry.get('node_id')
            name = f'节点 {nid}'
            if p.forward_ip and p.forward_mac:
                nrc, nout = _node_exec(node_command, nid, f'ip neigh show {p.forward_ip}')
                learned = p.forward_mac in nout and 'PERMANENT' in nout
                node_group['items'].append(
                    item(
                        f'{name} 网关邻居项',
                        nrc == 0 and learned,
                        (nout.splitlines()[0][:60] if nout.strip() else '无'),
                        '邻居项丢失=节点重启过；重新部署或重启会话补发',
                    )
                )
            else:
                node_group['items'].append(
                    item(
                        f'{name} 网关邻居项',
                        None,
                        '未体检',
                        '部署记录缺网关地址/记录（旧部署），重新部署后可体检',
                    )
                )
            rrc, rout = _node_exec(node_command, nid, 'ip route show')
            ok_routes = rrc == 0 and all(
                route.replace('/32', '') in rout for route in (p.node_routes or [])
            )
            node_group['items'].append(
                item(
                    f'{name} 回程路由',
                    ok_routes,
                    '已下发' if ok_routes else '缺失',
                    '回程路由丢失=真机回包到不了节点',
                )
            )
            prc, _ = _node_exec(node_command, nid, f'ping -c1 -W2 {target}')
            node_group['items'].append(
                item(
                    f'{name} → 真机连通',
                    prc == 0,
                    '通' if prc == 0 else '不通',
                    '节点到真机不通=回程路由/邻居项/转发链三者之一，结合上面两行定位',
                )
            )
    groups.append(node_group)

    return {'name': p.name, 'ok': not failed, 'groups': groups, 'failed': failed}


def _conf_filename(name: str, wg_index: int, address: str | None = None) -> str:
    """客户端 conf 文件名。Win WireGuard 客户端拿文件名(去 .conf)当隧道名,不支持非 ASCII——
    真机名称里的非 ASCII/不安全字符统一折叠为 '-'(首尾去 -);折叠后为空(纯中文名)退回
    真机地址(身份键,天然 ASCII),再空落 realhost。"""
    safe = re.sub(r'[^A-Za-z0-9._-]+', '-', str(name or '')).strip('-')
    if not safe:
        safe = re.sub(r'[^A-Za-z0-9._-]+', '-', str(address or '')).strip('-')
    return f'{safe or "realhost"}-wg{wg_index}.conf'


def wireguard_conf(p: Plan) -> str:
    """客户端 conf(设计六节):AllowedIPs 严格 = 隧道 /30 + 转发网段(禁超网——真机自身内网
    10.0.0.x 靠物理网,放行超网会把真机的正常内网访问吸进隧道);Endpoint 按宿主朝真机网卡
    的源地址现算(ip route get)。私钥在此处才从文件读出,不进 Plan/状态。"""
    machine_key = _machine_key(p.address) or p.address
    client_key = key_dir() / f'wg-{machine_key}.client.key'
    if not client_key.exists():
        raise RealhostError('真机客户端 wg 密钥不存在——请先部署该真机（首次接入会生成密钥）')
    _, host_pub = wg_host_keypair()
    rc, out = _run(['ip', 'route', 'get', p.address])
    endpoint_ip = ''
    if rc == 0:
        match = re.search(r'\bsrc (\S+)', out)
        if match:
            endpoint_ip = match.group(1)
    if not endpoint_ip:
        raise RealhostError(f'无法确定宿主朝真机 {p.address} 的源地址（ip route get 无 src）')
    if not p.forward_subnet:
        raise RealhostError('该真机的转发网段未知——请重新部署后再下载 conf')
    return (
        '[Interface]\n'
        f'# 由 core-http-bridge 生成（真机 {p.name} / wg{p.wg_index}）——私钥勿外传\n'
        f'PrivateKey = {client_key.read_text(encoding="utf-8").strip()}\n'
        f'Address = {p.tunnel_remote}/30\n'
        'MTU = 1420\n'
        '\n'
        '[Peer]\n'
        f'PublicKey = {host_pub}\n'
        f'Endpoint = {endpoint_ip}:{p.wg_port}\n'
        f'AllowedIPs = {p.tunnel_net}, {p.forward_subnet}\n'
        'PersistentKeepalive = 25\n'
    )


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
    """接入交换机各链路的对端 (node_id, 该节点侧接口)——网关邻居项与回程路由的下发对象。

    对端是交换机/集线器（级联）时跳过：它们不是节点，没有可下发的协议栈（2026-12-11 实测：
    级联时把那台交换机当成节点下发了一遍，无害但多余）。
    """
    kind_of = {n.get('id'): str(n.get('type', '')).lower() for n in definition.get('nodes') or []}
    peers = []
    for link in definition.get('links') or []:
        if attach_node not in (link.get('node1_id'), link.get('node2_id')):
            continue
        if link.get('node1_id') == attach_node:
            node_id, iface = link.get('node2_id'), link.get('iface2') or {}
        else:
            node_id, iface = link.get('node1_id'), link.get('iface1') or {}
        if kind_of.get(node_id) in ('switch', 'hub', '4', '5'):
            continue
        peers.append((node_id, iface))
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
    节点类型两种情况都取定义里的 nodes——实时链路只有接口名，看不出对端是不是交换机。
    逐条如实记录 {node_id, command, rc, output}，不抛异常、不判接管失败——镜像没有 ip、
    容器缺 CAP_NET_ADMIN 等按 rc 非零落在记录里，由前端面板提示。
    """
    neighbors, routes = [], []
    source = {'links': live, 'nodes': definition.get('nodes')} if live else definition
    for node_id, iface in _attach_peers(source, p.attach_node):
        pending = [(neighbors, c) for c in gateway_neighbor_cmds(p, iface)]
        pending += [(routes, c) for c in return_route_cmds(p)]
        for sink, command in pending:
            rc, out = _node_exec(node_command, node_id, command)
            sink.append(
                {'node_id': node_id, 'command': command, 'rc': rc, 'output': (out or '')[:200]}
            )
    return {'node_neighbors': neighbors, 'return_routes': routes}


# ───────────────────────── 地址池设置与活跃部署 ─────────────────────────


def current_pool() -> str:
    """当前隧道地址池（CIDR）。没设置过就是内置缺省——老环境免迁移。"""
    import repository as repo

    saved = (repo.read('realhost_settings', 'tunnel') or {}).get('tunnel_pool')
    return saved or DEFAULT_TUNNEL_BASE


# 回收时"对象本就不存在"的命令输出片段：属于幂等重放的正常结果，不算失败
_ABSENT_MARKERS = (
    'not loaded',
    'not found',
    'does not exist',
    'cannot find device',
    'no such process',
    'no chain/target/match',
)


def _is_critical_teardown(cmd: list[str]) -> bool:
    return cmd[:2] == ['systemctl', 'stop'] or cmd[:3] == ['ip', 'link', 'del']


def _is_absent_output(output: str) -> bool:
    low = (output or '').lower()
    return any(marker in low for marker in _ABSENT_MARKERS)


def active_deployments() -> list[dict]:
    """仍占着宿主侧资源的真机部署：running（含正在接管占位），或 stopped 但还没回收（状态未标 released）。

    已回收的不算——它们的 veth、隧道、规则都已清掉，不再占用接入网段与隧道序号。
    """
    import repository as repo

    out = []
    for record in repo.read('deployments').values():
        if record.get('status') not in ('running', 'stopped'):
            continue
        states = [
            s
            for s in record.get('realhost_state') or []
            if ('veth_host' in s or s.get('taking_over')) and not s.get('released')
        ]
        if states:
            out.append({**record, 'realhost_state': states})
    return out


def tunnel_users() -> list[dict]:
    """正在用隧道地址池的部署（改池前要它们先停：在用的 /30 来自旧池）。"""
    return [
        {
            'deployment_id': record.get('deployment_id'),
            'core_sid': record.get('core_sid'),
            'drill_id': record.get('drill_id'),
            'name': state.get('name'),
            'tun': state.get('tun'),
            'tunnel_net': state.get('tunnel_net'),
        }
        for record in active_deployments()
        for state in record['realhost_state']
        if state.get('mode') == 'tunnel'
    ]


def _slice_index_of(tunnel_net: str) -> int:
    """隧道 /30 CIDR → 当前池内的片序号。池对不上抛 RealhostError（不该发生：改池被
    tunnel_users 挡住，活跃部署的隧道网段必属当前池）。"""
    pool = ipaddress.ip_network(current_pool())
    net = ipaddress.ip_network(tunnel_net)
    offset = int(net.network_address) - int(pool.network_address)
    if net.prefixlen != 30 or offset < 0 or offset % 4 or offset >= pool.num_addresses:
        raise RealhostError(f'隧道网段 {tunnel_net} 不在当前地址池 {current_pool()} 内')
    return offset // 4


def used_indexes() -> set[int]:
    """已占用的隧道片序号 = 活跃部署里隧道状态带的 tun 编号 ∪ 宿主现有的 tunN 设备
    ∪ wg 注册表持久片 ∪ 活跃 wg 部署的片（wg_slice 或由 tunnel_net 反推）。

    ⚠ 2026-12-11 实测踩坑：此前按"部署内下标"分配，任何两个会话同时带隧道真机都会在宿主上
    抢同一个 tun1——第二个开不了隧道却报成功，还周期性清掉第一条的地址。
    宿主侧实际存在的 tun 设备也计入：异常退出没回收的孤儿隧道、人工建的同样占着编号。
    ⚠ 2026-12-24 复检：ssh 与 wireguard 共用同一片池——wg 的片序号持久在注册表，ssh 分配
    时必须把它算作已占，否则两套承载会抢同一个 /30 与同一路由表（静默互踩）。
    """
    used = set()
    for record in active_deployments():
        for state in record['realhost_state']:
            if state.get('mode') != 'tunnel':
                continue
            if state.get('tun'):
                try:
                    used.add(int(str(state['tun'])[3:]) - TUN_NUMBER_OFFSET)
                except ValueError:
                    continue
            elif state.get('wg_slice') is not None:
                used.add(int(state['wg_slice']))
            elif state.get('tunnel_net'):
                try:  # 旧 wg 状态无 wg_slice 键：按当前池反推
                    used.add(_slice_index_of(state['tunnel_net']))
                except (ValueError, RealhostError):
                    continue
    rc, out = _run(['ip', '-o', 'link', 'show'])
    for number in re.findall(r'\btun(\d+):', out if rc == 0 and out else ''):
        used.add(int(number) - TUN_NUMBER_OFFSET)
    used |= {
        int(e['wg_slice']) for e in (wg_registry() or {}).values() if e.get('wg_slice') is not None
    }
    return used


def subnet_holders(subnet: str, exclude_sid=None) -> list[str]:
    """活跃真机部署里接入网段与 subnet 重叠的（exclude_sid 指定的会话不算）。

    同一接入网段不能被两个部署同时用：宿主网关地址会在宿主上重复、宿主直连路由出现两条，
    回包走错会话；策略路由规则也会互相抢。
    """
    network = ipaddress.ip_network(subnet)
    holders = []
    for record in active_deployments():
        if exclude_sid is not None and record.get('core_sid') == exclude_sid:
            continue
        for state in record['realhost_state']:
            other = state.get('forward_subnet')
            try:
                if other and ipaddress.ip_network(other).overlaps(network):
                    holders.append(f'会话 {record.get("core_sid")}（{state.get("name")}，{other}）')
            except ValueError:
                continue
    return holders


def machine_holders(address: str, exclude_sid=None) -> list[str]:
    """活跃真机部署里已经在用这台真机的（按真机地址识别；exclude_sid 指定的会话不算）。

    同一台真机不能同时出现在两个会话里（2026-12-11 定稿）：真机只有一张路由表，两个会话的
    回程路由都往它上面压；接入网段相同时它更是分不清两个会话里的同一个节点地址（实测：
    第二个会话 0/5）。停止会话即回收真机接入（状态标 released），所以占用只算 running
    与尚未回收的部署；隧道与路由模式一视同仁。
    """
    key = _machine_key(address)
    holders = []
    for record in active_deployments():
        if exclude_sid is not None and record.get('core_sid') == exclude_sid:
            continue
        for state in record['realhost_state']:
            if key and _machine_key(state.get('address')) == key:
                running = record.get('status') == 'running'
                holders.append(
                    f'会话 {record.get("core_sid")}（{state.get("name")}，'
                    + ('运行中' if running else '已停止，真机接入尚未回收')
                    + '）'
                )
    return holders


def _machine_conflict(name, address, holders: list[str]) -> str:
    return (
        f'{name}（{address}）已在别的会话接入（{"、".join(holders)}）——'
        '同一台真机不能同时出现在两个会话里，请先停止那个会话，或更换真机'
    )


def check_deploy_conflicts(definition: dict) -> None:
    """建会话之前的检查：真机本身、或它的接入网段，已被别的活跃真机部署占用即拒。

    没有 real_hosts 不查。问题一次列全（同一想定再部署一份时真机与接入网段都撞），
    免得改完一处才看到下一处。stop→start 不经过这里，在 preflight 里兜住。
    """
    problems = []
    for host in definition.get('real_hosts') or []:
        address = host.get('address')
        if holders := machine_holders(address):
            problems.append(_machine_conflict(host.get('name'), address, holders))
        subnet = host.get('forward_subnet') or forward_subnet_for(
            definition, host.get('attach_node')
        )
        if subnet and (holders := subnet_holders(subnet)):
            problems.append(
                f'{host.get("name")}：接入网段 {subnet} 已被其它真机部署占用（{"、".join(holders)}）'
                '——宿主网关地址在宿主上必须唯一，请更换接入网段，或先停止那些部署'
            )
    if problems:
        raise RealhostError('；'.join(problems))


_ADDR_LINE = re.compile(r'\binet (\d{1,3}(?:\.\d{1,3}){3}/\d+)')


def _parse_addresses(text: str) -> list[tuple[str, str]]:
    """`ip -o -4 addr show` 输出 → [(接口, CIDR)]；宿主与真机两侧同一格式。"""
    out = []
    for line in (text or '').splitlines():
        found, device = _ADDR_LINE.search(line), re.match(r'\s*\d+:\s+(\S+)', line)
        if found and device:
            out.append((device.group(1), found.group(1)))
    return out


def pool_report(pool: str, baseline: str | None = None) -> list[dict]:
    """地址池的重叠报告（设置面板随时可看；改池时按新池算）。

    warning：与宿主的地址或直连网段重叠——接管前的预检会再按实际分配到的隧道地址判一次。
    平台自己建的隧道接口（tunN）天然在池内，不算重叠（2026-12-11 运行态实测抓到的噪音）。
    error：已存想定按该池校验不过，部署时会被拒。给了 baseline（改池前的池）时，只报因这次
    改动才不过的想定，原本就不合规的不重复刷屏。
    """
    import repository as repo

    network = ipaddress.ip_network(pool)
    out = []
    rc, text = _run(['ip', '-o', '-4', 'addr', 'show'])
    for device, cidr in _parse_addresses(text if rc == 0 else ''):
        if re.fullmatch(r'tun\d+', device):
            continue
        try:
            if ipaddress.ip_network(cidr, strict=False).overlaps(network):
                out.append(
                    {
                        'level': 'warning',
                        'message': f'地址池 {pool} 与宿主的 {device}（{cidr}）重叠'
                        '——隧道地址可能撞上宿主自己的地址或直连网络',
                    }
                )
        except ValueError:
            continue
    for record in repo.read('topologies').values():
        definition = record.get('definition')
        if not isinstance(definition, dict) or not definition.get('real_hosts'):
            continue
        try:
            validate_hosts(definition, pool)
        except RealhostError as error:
            if baseline and baseline != pool:
                try:
                    validate_hosts(definition, baseline)  # 改之前能过：才是这次改动引起的
                except RealhostError:
                    continue
            out.append(
                {
                    'level': 'error',
                    'message': f'想定「{record.get("name") or record.get("topology_id")}」'
                    f'在该地址池下无法部署：{error}',
                }
            )
    return out


# ───────────────────────── 接入网段的缺省与占用 ─────────────────────────

_PLATFORM_IFACE = re.compile(
    r'^(tun\d+|rh\d+-)'
)  # 平台自己的接口：隧道 tunN、真机网关 veth rh<会话>-…


def _overlaps(subnet: str, other: str) -> bool:
    try:
        return ipaddress.ip_network(subnet, strict=False).overlaps(
            ipaddress.ip_network(other, strict=False)
        )
    except ValueError:
        return False


def _host_networks() -> list[tuple[str, str]]:
    """宿主自身网卡所在的网络 → [(接口, CIDR)]。

    平台自己的隧道（tunN）与真机网关 veth（rh<会话>-…）不算——它们的地址本来就在隧道池与
    接入网段内。docker0 这类是宿主真在用的网络，照算。
    """
    rc, text = _run(['ip', '-o', '-4', 'addr', 'show'])
    return [
        (device, cidr)
        for device, cidr in _parse_addresses(text if rc == 0 else '')
        if not _PLATFORM_IFACE.match(device)
    ]


def _host_network_conflicts(subnet: str) -> list[str]:
    """接入网段撞上的宿主自身网络 → ['eth0 172.27.6.7/20', …]。"""
    return [f'{device} {cidr}' for device, cidr in _host_networks() if _overlaps(subnet, cidr)]


def access_subnets(definition: dict) -> list[str]:
    """想定里各台真机的接入网段（显式或从接入交换机链路推导；推不出的不计），去重保序。"""
    out = []
    for host in (definition or {}).get('real_hosts') or []:
        subnet = host.get('forward_subnet') or forward_subnet_for(
            definition, host.get('attach_node')
        )
        if not subnet:
            continue
        try:
            network = str(ipaddress.ip_network(subnet, strict=False))
        except ValueError:
            continue
        if network not in out:
            out.append(network)
    return out


def access_reservations(exclude_topology_id=None) -> list[dict]:
    """接入网段的占用清单 → [{subnet, kind, label, topology_id?}]。

    画布给新画的网段选缺省地址时避开这些（GET /realhosts/settings 的 reserved）；保存想定时的
    同网段提醒（access_warnings）也由它得出。四类：pool 隧道地址池 / host 宿主自身网卡所在的
    网络 / topology 别的已存想定里真机的接入网段 / deployment 活跃部署正占着的接入网段。
    只读，不探测真机。
    """
    import repository as repo

    out = [{'subnet': current_pool(), 'kind': 'pool', 'label': '隧道地址池'}]
    for device, cidr in _host_networks():
        try:
            network = str(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
        out.append({'subnet': network, 'kind': 'host', 'label': f'宿主网卡 {device}（{cidr}）'})
    for record in repo.read('topologies').values():
        definition = record.get('definition')
        if record.get('topology_id') == exclude_topology_id or not isinstance(definition, dict):
            continue
        topology_id, name = (
            record.get('topology_id'),
            record.get('name') or record.get('topology_id'),
        )
        for subnet in access_subnets(definition):
            out.append(
                {
                    'subnet': subnet,
                    'kind': 'topology',
                    'label': f'想定「{name}」',
                    'topology_id': topology_id,
                }
            )
    seen = set()
    for record in active_deployments():
        for state in record['realhost_state']:
            subnet = state.get('forward_subnet')
            if not subnet:
                continue
            try:
                subnet = str(ipaddress.ip_network(subnet, strict=False))
            except ValueError:
                continue
            label = f'会话 {record.get("core_sid")}（{state.get("name")}）'
            if (subnet, label) not in seen:
                seen.add((subnet, label))
                out.append({'subnet': subnet, 'kind': 'deployment', 'label': label})
    return out


def access_warnings(definition: dict, exclude_topology_id=None) -> list[str]:
    """保存想定时的非阻断提醒：接入网段撞上别的想定、在跑的会话或宿主自己的网络。

    不拦——撞别的想定只在"两个同时部署且都接真机"时才出问题，那是部署时拒；撞宿主网络是
    接管前预检拒。这里提前说一声，免得等到部署才发现。隧道地址池不提：保存时 R2 就拒了。
    """
    warnings = []
    for subnet in access_subnets(definition):
        for entry in access_reservations(exclude_topology_id):
            if not _overlaps(subnet, entry['subnet']):
                continue
            kind, label = entry['kind'], entry['label']
            if kind == 'topology':
                warnings.append(
                    f'接入网段 {subnet} 与{label}的真机相同——两个想定同时部署时，'
                    '后部署的一份会被拒（可在真机属性里换一个空闲网段）'
                )
            elif kind == 'deployment':
                warnings.append(f'接入网段 {subnet} 已被{label}的真机占用——现在启动会被拒')
            elif kind == 'host':
                warnings.append(
                    f'接入网段 {subnet} 与{label}所在网络重叠——真机接入会被拒，请更换接入网段'
                )
    return warnings


def _network_nodes(definition: dict) -> set:
    """交换机与集线器（类型名与数字皆可）——广播段由它们连起来。"""
    return {
        node.get('id')
        for node in (definition or {}).get('nodes') or []
        if str(node.get('type', '')).lower() in ('switch', 'hub', '4', '5')
    }


def _same_segment(definition: dict, first, second) -> bool:
    """两台接入交换机是否在同一广播段（直接级联，或经别的交换机/集线器连着）。"""
    if first == second:
        return True
    networks, parent = _network_nodes(definition), {}

    def find(x):
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x

    for link in (definition or {}).get('links') or []:
        a, b = link.get('node1_id'), link.get('node2_id')
        if a in networks and b in networks:
            parent[find(a)] = find(b)
    return first in networks and second in networks and find(first) == find(second)


def validate_segments(definition: dict) -> None:
    """R9：同一想定里两台真机的接入网段重叠时，必须接在同一广播段。

    接在两段不同的网络上却用同一个网段：宿主上会有两条同网段的路由，真机的回包分不清该回
    哪一段——2026-12-11 实测第二台"接管成功"却静默通到了第一段。级联的交换机算同一段
    （网关依次 .1/.2，正常）。保存与部署时调用；不放进 validate_hosts——那个函数还被地址池
    报告和导入检查调用，放进去会把问题误报成地址池的事，还会让带毛病的文件导不进来。
    """
    hosts = [
        (
            host,
            host.get('forward_subnet') or forward_subnet_for(definition, host.get('attach_node')),
        )
        for host in (definition or {}).get('real_hosts') or []
    ]
    for index, (later, subnet) in enumerate(hosts):
        if not subnet:
            continue
        for earlier, other in hosts[:index]:
            if not other or not _overlaps(subnet, other):
                continue
            if _same_segment(definition, later.get('attach_node'), earlier.get('attach_node')):
                continue
            raise RealhostError(
                f'{later.get("name")}：接入网段 {subnet} 与 {earlier.get("name")} 的相同，'
                f'却接在另一段网络上（交换机 {later.get("attach_node")} 与 '
                f'{earlier.get("attach_node")} 之间没有级联）——宿主回包分不清这两段，'
                '真机会通到另一段去。请把两台真机接到同一网段，或把两段改成不同的网段'
            )


# ───────────────────────── 接管前预检 ─────────────────────────


def host_route_conflict(target: str) -> dict:
    """看宿主怎么选路到 target（接管前、隧道还没建时）→ {'level', 'detail'}。

    error：解析成本机地址——宿主自己占着隧道对端地址，接管后节点连到的是宿主，真机双向不通
    （2026-12-11 实测：状态全绿、ping 全通，22 端口横幅却是宿主的）。
    warning：解析到直连网卡——target 落在宿主的直连网段里，隧道存活期间宿主访问不到该网段内
    占用隧道地址的其它机器。经网关出去或不可达都算无冲突（level=None）。
    """
    rc, out = _run(['ip', 'route', 'get', target])
    line = (out or '').splitlines()[0] if rc == 0 and out else ''
    device = re.search(r'\bdev (\S+)', line or '')
    if line.startswith('local '):
        return {
            'level': 'error',
            'detail': f'宿主自身占用隧道对端地址 {target}（接口 {device.group(1) if device else "?"}）',
        }
    if device and ' via ' not in line:
        return {
            'level': 'warning',
            'detail': f'隧道对端地址 {target} 落在宿主直连网络 {device.group(1)} 内'
            '——隧道存活期间，宿主访问不到该网段里占用隧道地址的其它机器',
        }
    return {'level': None, 'detail': ''}


def _ssh_probe(p: Plan) -> list[str]:
    path = key_path(p.credential)
    return [
        'ssh',
        '-i',
        path,
        '-o',
        'BatchMode=yes',
        '-o',
        'StrictHostKeyChecking=no',
        '-o',
        'UserKnownHostsFile=/dev/null',
        '-o',
        'ConnectTimeout=10',
        f'{p.ssh_user}@{p.address}',
        'ip -o -4 addr show',
    ]


def probe_remote(p: Plan) -> str | None:
    """起隧道前到真机上只读探测一次地址清单。探测不了返回 None——不据此判失败，交给后续隧道流程。"""
    try:
        rc, out = _run(_ssh_probe(p), timeout=PROBE_TIMEOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return out if rc == 0 else None


def remote_conflicts(addr_text: str, p: Plan) -> list[str]:
    """真机地址清单里与隧道 /30 或接入网段重叠的「接口 网段」列表。

    接管会在真机上执行 `ip route replace <接入网段> via 隧道本端`——真机自己的直连网段若与
    接入网段重叠，会被这条路由顶掉；真机自身地址若与隧道 /30 重叠，同一地址出现在网卡与隧道两端。
    """
    guarded = [ipaddress.ip_network(cidr) for cidr in (p.tunnel_net, p.forward_subnet) if cidr]
    return [
        f'{device} {cidr}'
        for device, cidr in _parse_addresses(addr_text)
        if any(ipaddress.ip_network(cidr, strict=False).overlaps(net) for net in guarded)
    ]


def preflight(p: Plan, core_sid: int | None = None) -> tuple[str | None, list[str]]:
    """接管前检查，只读探测、不改任何配置。返回 (失败原因 | None, 提醒列表)。

    确定会坏的拒绝：宿主自己占用了隧道对端地址；真机自身网络与隧道地址或接入网段重叠；
    真机已在别的会话接入；接入网段已被别的活跃部署占用，或与宿主自身网络重叠（后几条
    stop→start 不经过建会话前的检查，在这里兜住）。
    可能影响别的机器的只提醒：隧道对端地址落在宿主直连网段内。
    真机侧探测失败（连不上、没有 ip 命令）不判失败——那是后续隧道流程的事，那边有明确报错。
    """
    errors, warnings = [], []
    # 同一台真机不能同时出现在两个会话里：只查部署记录、不用探测，放在最前面；本会话自己不算
    if holders := machine_holders(p.address, core_sid):
        errors.append(_machine_conflict(p.name, p.address, holders))
    if p.mode == 'tunnel':
        conflict = host_route_conflict(p.tunnel_remote)
        if conflict['level'] == 'error':
            errors.append(
                f'{conflict["detail"]}——接入后节点连到的是宿主而不是真机，'
                '请在真机接入设置里修改隧道地址池'
            )
        elif conflict['level'] == 'warning':
            warnings.append(conflict['detail'])
        if p.transport != 'wireguard':
            # v1 零真机控制:wireguard 真机不做 SSH 探测(客户端自理);ssh 承载维持只读探测
            remote = probe_remote(p)
            if remote is not None and (hits := remote_conflicts(remote, p)):
                errors.append(
                    '真机自身的网络与隧道地址或接入网段重叠（' + '、'.join(hits) + '）'
                    '——接入会顶掉真机自己的直连路由，请更换接入网段或隧道地址池'
                )
    if p.forward_subnet and (holders := subnet_holders(p.forward_subnet, core_sid)):
        errors.append(
            f'接入网段 {p.forward_subnet} 已被其它真机部署占用（{"、".join(holders)}）'
            '——宿主网关地址在宿主上必须唯一，请更换接入网段，或先停止那些部署'
        )
    if p.forward_subnet and (hits := _host_network_conflicts(p.forward_subnet)):
        # 2026-12-11 隔离实测：接入网段与宿主所在网络同前缀、网关又取到上游网关地址时，宿主
        # 默认路由失效；是宿主所在网络的更具体子网时，该子网内的机器全被吸到真机网关上
        errors.append(
            f'接入网段 {p.forward_subnet} 与宿主自身网络重叠（{"、".join(hits)}）'
            '——接入会把宿主发往该网段的流量吸到真机网关上，可能让宿主断网，请更换接入网段'
        )
    return ('；'.join(errors) if errors else None), warnings


def takeover_placeholders(definition: dict, hosts: list[dict]) -> list[dict]:
    """在释放 topologies.mutation_lock 跑慢接管前写入占位，确保并发部署/改池立即被冲突检查拦截。"""
    out = []
    for host in hosts or []:
        subnet = host.get('forward_subnet') or forward_subnet_for(
            definition, host.get('attach_node')
        )
        out.append(
            {
                'id': host.get('id'),
                'name': host.get('name'),
                'mode': host.get('mode', 'tunnel'),
                'address': host.get('address'),
                'credential': host.get('credential'),
                'forward_subnet': subnet,
                'taking_over': True,
                'ok': False,
                'released': False,
            }
        )
    return out


def takeover(
    definition: dict, hosts: list[dict], core_sid: int, node_command=None, live: list | None = None
) -> list[dict]:
    """部署钩子入口：对声明逐台接管。返回持久化用的状态列表（含计划，供重启重建与回收）。

    node_command: 可选的节点命令通道 (node_id, command) -> (rc, output)；提供时向 attach 网段内
    各节点下发网关邻居项与回程路由（push_node_config）。未提供则跳过——节点侧配置随会话存续。
    live: 会话启动后回读的链路（live_links）——节点内接口名以此为准，见 node_iface_name。

    隧道序号在全宿主范围内分配（used_indexes）；每台真机动手前先做预检（preflight），预检不过
    的只记失败、不碰宿主。地址池与已占序号用到时才读——声明阶段就不成立的真机不产生宿主命令。
    """
    with _takeover_lock:
        return _takeover_locked(definition, hosts, core_sid, node_command=node_command, live=live)


def _takeover_locked(
    definition: dict, hosts: list[dict], core_sid: int, node_command=None, live: list | None = None
) -> list[dict]:
    import platform_db

    pool, used, taken = current_pool(), None, set()
    states = []
    for host in hosts:
        tunnel = host.get('mode') == 'tunnel'
        wg = tunnel and host.get('transport') == 'wireguard'
        try:
            # 先规划一遍：声明层面的问题（网段推不出、无空闲网关地址）在这里暴露，不产生任何宿主命令。
            # wireguard 的持久序号先落注册表（幂等——身份先于一切，声明检查与正式规划共用同一序号）；
            # 其余承载按序号 0 做声明检查，隧道序号要读宿主与活跃部署，放到声明成立之后再算
            ident = wg_identity_for(host['address'], host['name'], extra_used=used) if wg else None
            p = plan(
                definition,
                host,
                core_sid,
                ident['wg_slice'] if wg else 0,
                pool,
                taken,
                wg_index=ident['wg_index'] if wg else None,
            )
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
        index = 0
        if tunnel:
            if used is None:
                used = used_indexes()
            if wg:
                # 本批账本记下 wg 的片：同批后续 ssh 的 next_index 与后续 wg 的 extra_used 都据此让开
                used.add(ident['wg_slice'])
            else:
                index = next_index(used)
                used.add(index)
                p = plan(definition, host, core_sid, index, pool, taken)
        r10 = (
            ['声明了 credential——wireguard 承载不参与真机控制，已被忽略（R10）']
            if wg and host.get('credential')
            else []
        )
        failed, warnings = preflight(p, core_sid)
        warnings = r10 + warnings
        if failed:
            _audit('realhost.takeover', p, ok=False, step='preflight', error=failed)
            # 不带 veth_host：回收与重启重建都以它为"动过宿主"的标志，预检没过的不得被重建
            states.append(
                {
                    'id': host.get('id'),
                    'name': host.get('name'),
                    'mode': p.mode,
                    'address': p.address,
                    'forward_subnet': p.forward_subnet,
                    'tun': p.tun,
                    'tunnel_remote': p.tunnel_remote,
                    'ok': False,
                    'step': 'preflight',
                    'error': failed,
                }
            )
            continue
        taken.add(ipaddress.ip_address(p.forward_ip.split('/')[0]))
        result = ensure(p)
        pushed = {'node_neighbors': [], 'return_routes': []}
        if result['ok'] and node_command is not None:
            # 网关 veth 刚由 ensure 建好：读它的 MAC，与回程路由一并下发到接入网段各节点
            p.forward_mac = _iface_mac(p.veth_host)
            pushed = push_node_config(definition, p, node_command, live)
        states.append(
            {**p.to_dict(), **result, **pushed, **({'warnings': warnings} if warnings else {})}
        )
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
    """回收入口：倒序容忍已不存在对象；但关键释放命令（停单元/删 veth）超时或真实失败时如实回报 ok=False。"""
    results = []
    for state in reversed(states or []):
        if 'veth_host' not in state:
            continue
        p = _state_to_plan(state)
        ignored = []
        failed = []
        for cmd in teardown_cmds(p):
            label = ' '.join(cmd[:4])
            try:
                rc, out = _run(cmd)
            except (subprocess.SubprocessError, OSError) as exc:
                msg = f'{label}: {exc}'
                if _is_critical_teardown(cmd):
                    failed.append(msg)
                else:
                    ignored.append(msg)
                continue
            if rc:
                msg = label + ': ' + (out or f'exit {rc}')
                if _is_critical_teardown(cmd) and not _is_absent_output(out):
                    failed.append(msg)
                else:
                    ignored.append(msg)
        import os

        if not failed and p.script and os.path.isfile(p.script):
            try:
                os.remove(p.script)
            except OSError:
                pass
        ok = not failed
        entry = {'name': p.name, 'ok': ok, 'ignored': ignored}
        if failed:
            entry['errors'] = failed
        results.append(entry)
        _audit('realhost.teardown', p, ok=ok, **({'errors': failed} if failed else {}))
    return results


def restore(channel_for=None, live_sessions: set[int] | None = None) -> list[dict]:
    """bridge 启动时对活跃部署幂等重建接管（命令可重入，重复执行无副作用）。

    channel_for: 可选，(core_sid) -> 节点命令通道。提供时对 running 的部署把节点侧配置
    （网关邻居项 + 回程路由）重放一遍并写回部署记录——早于修复的部署重启即被修复；网关 veth
    若被重建换了 MAC，节点里的永久邻居项也随之更正。
    live_sessions: 可选，当前 CORE 中仍存活的会话号集合；提供时跳过已消失会话避免建出孤儿 veth。
    下发对象按启动后的实时链路定位（live_links），回读不到时退回部署记录里的定义。
    已随会话回收的状态（released）一律跳过：宿主侧已清干净，重新 ensure 会把隧道单元拉起来、
    留下悬空 veth，真机上还会重新出现指向已停会话网段的路由（2026-12-11 实测）。
    """
    import platform_db
    import repository as repo

    restored = []
    for record in repo.read('deployments').values():
        if record.get('status') not in ('running', 'stopped') or not record.get('realhost_state'):
            continue
        if live_sessions is not None and record.get('core_sid') not in live_sessions:
            continue
        if platform_db.drill_status(record.get('drill_id')) not in (None, 'active'):
            continue
        changed = False
        for state in record['realhost_state']:
            if 'veth_host' not in state or state.get('released'):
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


def _ensure_forward_jump() -> bool:
    """确认 FORWARD → DRILL_REALHOST 入口仍在；若因 Docker 重启丢失则幂等插回首位。"""
    try:
        rc, _ = _run(['iptables', '-w', '-C', 'FORWARD', '-j', CHAIN])
        if rc == 0:
            return True
        rc, _ = _run(['iptables', '-w', '-I', 'FORWARD', '1', '-j', CHAIN])
        return rc == 0
    except (subprocess.SubprocessError, OSError):
        return False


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
        if active and state.get('ok') and 'veth_host' in state:
            p = _state_to_plan(state)
            # routed 模式无后台 heal 循环：查状态时顺带校验 FORWARD 入口，丢失即补回，补不回则判不可达
            forward_ok = True if p.mode != 'routed' else _ensure_forward_jump()
            item['reachable'] = forward_ok and reachable(p)
            if p.transport == 'wireguard' and p.wg:
                item['handshake_age'] = _wg_handshake_age(p.wg)
        else:
            item['reachable'] = False
        out.append(item)
    return out


# ───────────────────────────── HTTP 端点 ─────────────────────────────

router = APIRouter()


def _load_registry() -> dict:
    import repository as repo

    return repo.read('realhost_credentials') or {}


def _public_key(name: str) -> str:
    return (key_dir() / f'{name}.pub').read_text(encoding='utf-8').strip()


def _settings_view(pool: str, baseline: str | None = None) -> dict:
    return {
        'tunnel_pool': pool,
        'default': DEFAULT_TUNNEL_BASE,
        'in_use': tunnel_users(),
        'findings': pool_report(pool, baseline),
        'reserved': access_reservations(),  # 接入网段占用清单：画布给新网段选缺省地址时避开
    }


@router.get('/realhosts/settings')
def get_settings():
    """真机接入设置：隧道地址池 + 在用部署 + 重叠报告（面板随时可看）。"""
    return {'ok': True, 'data': _settings_view(current_pool())}


@router.put('/realhosts/settings')
def put_settings(body: dict):
    """修改隧道地址池 {"tunnel_pool": "10.251.0.0/16"}。

    有隧道部署在运行时拒绝——在用的 /30 来自旧池，先停再改。已存想定按新池的冲突只报告不拦
    （部署时会按新池重新校验并拒绝）。已存部署不受影响：隧道地址随部署记录落库。
    """
    import platform_db
    import repository as repo
    import topologies

    try:
        pool = validate_pool((body or {}).get('tunnel_pool'))
    except RealhostError as error:
        raise HTTPException(400, str(error)) from error
    with topologies.mutation_lock:
        old = current_pool()
        if pool != old and (users := tunnel_users()):
            raise HTTPException(
                409,
                '有隧道部署正在使用当前地址池，请先停止：'
                + '、'.join(f'会话 {u["core_sid"]}（{u["name"]}）' for u in users),
            )
        if pool != old:
            repo.put('realhost_settings', 'tunnel', {'tunnel_pool': pool, 'updated_at': repo.now()})
            platform_db.write_audit(
                'realhost.settings', name='tunnel_pool', detail={'old': old, 'new': pool}
            )
    return {'ok': True, 'data': {**_settings_view(pool, old), 'previous': old}}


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
    """删除凭据（仅未被活跃且未回收的部署引用时可删；私钥文件一并清除）。"""
    import platform_db
    import repository as repo
    import topologies

    with topologies.mutation_lock:
        if name not in _load_registry():
            raise HTTPException(404, '凭据不存在')
        used = [
            s.get('name')
            for record in active_deployments()
            for s in record.get('realhost_state') or []
            if s.get('credential') == name
        ]
        if used:
            raise HTTPException(
                409, '凭据正被活跃部署使用：' + '、'.join(sorted(filter(None, used)))
            )
        repo.remove('realhost_credentials', name)
        for path in (key_dir() / name, key_dir() / f'{name}.pub'):
            try:
                path.unlink()
            except OSError:
                pass
        platform_db.write_audit('realhost.credential.delete', name=name)
    return {'ok': True}


@router.get('/deployments/{deployment_id}/realhosts')
def deployment_realhosts(deployment_id: str):
    """接管状态（veth/隧道单元/实时可达），供画布徽标与排障。"""
    return {'ok': True, 'data': status(deployment_id)}


@router.get('/deployments/{deployment_id}/realhosts/{name}/wireguard-conf')
def deployment_wireguard_conf(deployment_id: str, name: str):
    """客户端 conf 下发(设计六节)。含客户端私钥材料——下载必须审计留痕(谁/何时/哪台真机)。"""
    import platform_db
    import repository as repo

    record = repo.read('deployments', deployment_id)
    if not record:
        raise HTTPException(404, '部署不存在')
    for state in record.get('realhost_state') or []:
        if state.get('name') == name and state.get('transport') == 'wireguard' and state.get('ok'):
            p = _state_to_plan(state)
            conf = wireguard_conf(p)
            platform_db.write_audit(
                'realhost.wireguard_conf.download',
                name=name,
                session_id=p.core_sid,
                detail={'deployment': deployment_id, 'wg': p.wg, 'wg_port': p.wg_port},
            )
            return {
                'ok': True,
                'data': {'conf': conf, 'filename': _conf_filename(name, p.wg_index, p.address)},
            }
    raise HTTPException(
        404, '该部署下没有此名的 wireguard 真机（或接入未成功/不是 wireguard 承载）'
    )


@router.post('/deployments/{deployment_id}/realhosts/{name}/checkup')
def deployment_realhost_checkup(deployment_id: str, name: str):
    """真机一键体检（只读）：按 transport/mode 逐层探测隧道/宿主路由/转发链/节点侧/连通。

    门槛与 conf 下载一致（部署活跃、接入成功、动过宿主）；节点侧探测经 bridge 的节点命令
    通道（会话运行中才可用，缺失时体检单如实标注）；操作审计留痕。"""
    import platform_db
    import repository as repo

    record = repo.read('deployments', deployment_id)
    if not record:
        raise HTTPException(404, '部署不存在')
    if record.get('status') not in ('running', 'stopped'):
        raise HTTPException(404, '该部署不活跃，无可体检的接入状态')
    for state in record.get('realhost_state') or []:
        if state.get('name') == name and state.get('ok') and 'veth_host' in state:
            p = _state_to_plan(state)

            def node_command(node_id: int, command: str):
                return __import__('app').bridge.node_command(
                    p.core_sid, node_id, command, wait=True, shell=True
                )

            report = checkup(p, node_command=node_command, neighbors=state.get('node_neighbors'))
            _audit(
                'realhost.checkup',
                p,
                ok=report['ok'],
                **({'failed': '、'.join(report['failed'])} if report['failed'] else {}),
                probes=sum(len(g['items']) for g in report['groups']),
                deployment=deployment_id,
            )
            return {'ok': True, 'data': report}
    raise HTTPException(404, '该部署下没有此名的真机（或接入未成功）')
