/* Allocate IPv4 per broadcast segment and keep manually configured interfaces intact. */
const TopologyAddressing = (() => {
  const ends = ['iface1', 'iface2'];
  const nodeId = (link, end) => link[end === 'iface1' ? 'node1_id' : 'node2_id'];
  const isNetwork = node => ['switch', 'hub', 'wlan', 'wireless_lan', '4', '5'].includes(String(node.type).toLowerCase());
  const ipText = ip => [24, 16, 8, 0].map(shift => (ip >>> shift) & 255).join('.');
  const overlaps = (a, b) => a.first <= b.last && b.first <= a.last;
  // 画布缺省编址范围：10.90.0.0/24 起逐个 /24，到 10.255.255.0/24
  const FIRST = 0x0a5a0000, LIMIT = 0x0b000000;

  function address(link, end) {
    const text = link[end]?.ip4 ?? link[end + '_ip4'];
    const prefix = Number(link[end]?.ip4_mask ?? link[end + '_ip4_mask'] ?? 24);
    if (typeof text !== 'string' || !/^(?:\d{1,3}\.){3}\d{1,3}$/.test(text) || !Number.isInteger(prefix) ||
        prefix < 0 || prefix > 32) return null;
    const octets = text.split('.').map(Number);
    if (octets.some(value => value > 255)) return null;
    const ip = octets.reduce((value, octet) => value * 256 + octet, 0);
    const size = 2 ** (32 - prefix);
    const first = Math.floor(ip / size) * size;
    return {ip, prefix, first, last:first + size - 1, node:nodeId(link, end)};
  }

  // "a.b.c.d/nn" → {first, last}；解析不了回 null。占用清单（reserved）以这个形态参与避让
  function parseCidr(text) {
    const [host, prefix] = String(text ?? '').trim().split('/');
    if (!/^(?:\d{1,3}\.){3}\d{1,3}$/.test(host || '') || !/^\d{1,2}$/.test(prefix || '')) return null;
    const octets = host.split('.').map(Number), size = 2 ** (32 - Number(prefix));
    if (octets.some(value => value > 255) || size < 1) return null;
    const first = Math.floor(octets.reduce((value, octet) => value * 256 + octet, 0) / size) * size;
    return {first, last:first + size - 1};
  }

  function segments(links, networks) {
    const neighbors = new Map();
    for (const link of links) {
      for (const id of [link.node1_id, link.node2_id]) {
        if (!networks.has(id)) continue;
        if (!neighbors.has(id)) neighbors.set(id, []);
        neighbors.get(id).push(link);
      }
    }
    const seen = new Set(), visitedNetworks = new Set(), groups = [];
    for (const link of links) {
      if (seen.has(link)) continue;
      const group = [link];
      seen.add(link);
      for (const current of group) {
        for (const id of [current.node1_id, current.node2_id]) {
          if (visitedNetworks.has(id)) continue;
          visitedNetworks.add(id);
          for (const neighbor of neighbors.get(id) || []) {
            if (seen.has(neighbor)) continue;
            seen.add(neighbor);
            group.push(neighbor);
          }
        }
      }
      groups.push(group);
    }
    return groups;
  }

  const addresses = links => links.flatMap(link => ends.map(end => address(link, end)).filter(Boolean));
  const networkIds = nodes => new Set(nodes.filter(isNetwork).map(node => node.id));
  const segmentOf = (links, nodes, network) => segments(links, networkIds(nodes))
    .find(group => group.some(link => [link.node1_id, link.node2_id].includes(network))) || [];

  // 接口对象与编号：沿用在用的接口，否则按该节点已有接口号取下一个
  function ensureIface(link, end, links) {
    const id = nodeId(link, end);
    if (link[end] && link[end].id !== undefined && link[end].id !== null) return link[end];
    const ids = links.flatMap(other => ends.filter(side => nodeId(other, side) === id)
      .map(side => other[side]?.id)).map((value, index) => value ?? index);
    link[end] = {...(link[end] || {}), id:Math.max(-1, ...ids) + 1};
    return link[end];
  }

  function assign(link, links, nodes, reserved = []) {
    const networks = networkIds(nodes);
    const segment = segments([...links, link], networks).find(group => group.includes(link));
    const existing = addresses(segment);
    let subnet = existing[0];
    const usable = ends.filter(end => !networks.has(nodeId(link, end)));
    if (!usable.length) return '';
    if (!subnet) {
      // 新画的网段：避开本拓扑已用的，也避开占用清单（别的想定/会话里真机的接入网段、
      // 宿主自身网络、隧道地址池）——已有地址的网段一律不改
      const taken = [...addresses(links), ...reserved];
      for (let first = FIRST; first < LIMIT; first += 256) {
        const candidate = {first, last:first + 255, prefix:24};
        if (taken.some(item => overlaps(item, candidate))) continue;
        subnet = candidate;
        break;
      }
    }
    const used = new Set(existing.map(item => item.ip));
    const assignments = [];
    for (const end of usable) {
      const id = nodeId(link, end);
      ensureIface(link, end, links);
      if (!subnet || subnet.prefix === 32 ||
          existing.some(item => item.first !== subnet.first || item.prefix !== subnet.prefix)) continue;
      const lower = subnet.first + (subnet.prefix === 31 ? 0 : 1);
      const upper = subnet.last - (subnet.prefix === 31 ? 0 : 1);
      const preferred = subnet.first + ((id - 1) % 250 + 250) % 250 + 1;
      let ip = preferred >= lower && preferred <= upper && !used.has(preferred) ? preferred : lower;
      while (ip <= upper && used.has(ip)) ip++;
      if (ip > upper) continue;
      used.add(ip);
      assignments.push([end, ip]);
    }
    if (assignments.length !== usable.length) return '该链路所在网络的网段不一致或地址不足，请手动设置 IPv4。';
    for (const [end, ip] of assignments) Object.assign(link[end], {ip4:ipText(ip), ip4_mask:subnet.prefix});
    return '';
  }

  // 接入交换机所在广播段当前的网段（段内还没有任何地址时回 null）
  const segmentSubnet = (links, nodes, network) => addresses(segmentOf(links, nodes, network))[0] || null;

  // 第一个没被占用的缺省 /24（本拓扑已用的与占用清单都避开）；没有可用的回 null
  function free(links, reserved = []) {
    const taken = [...addresses(links), ...reserved];
    for (let first = FIRST; first < LIMIT; first += 256) {
      const candidate = {first, last:first + 255, prefix:24};
      if (!taken.some(item => overlaps(item, candidate))) return candidate;
    }
    return null;
  }

  // 一键换网段：把接入交换机所在广播段里节点侧接口的 IPv4 改到新网段，主机位尽量保留
  // （10.90.0.12 → 10.90.5.12）。交换机与集线器那一侧不动；接口对象、编号与其他字段都保留。
  // 挂在这一段里的真机若显式填了 forward_subnet，一并改成新网段（否则保存时会被拒）。
  function readdress(links, nodes, network, subnet, hosts = []) {
    const networks = networkIds(nodes);
    const group = segmentOf(links, nodes, network);
    const used = new Set();
    let changed = 0;
    for (const link of group) {
      for (const end of ends) {
        const id = nodeId(link, end);
        if (networks.has(id)) continue;
        const current = address(link, end);
        // 没配过地址的节点按编号取主机位（与 assign 一致：节点 2 → .2），配过的保留原主机位
        const offset = current ? current.ip - current.first : ((id - 1) % 250 + 250) % 250 + 1;
        let ip = subnet.first + Math.min(254, Math.max(1, offset));
        while (ip <= subnet.last - 1 && used.has(ip)) ip++;
        if (ip > subnet.last - 1) continue;
        used.add(ip);
        Object.assign(ensureIface(link, end, links), {ip4:ipText(ip), ip4_mask:subnet.prefix});
        changed++;
      }
    }
    const inside = new Set(group.flatMap(link => [link.node1_id, link.node2_id]));
    for (const host of hosts) {
      if (inside.has(host.attach_node) && host.forward_subnet) host.forward_subnet = ipText(subnet.first) + '/' + subnet.prefix;
    }
    return changed;
  }

  function warnings(links, nodes) {
    const names = new Map(nodes.map(node => [node.id, node.name]));
    const label = id => names.get(id) || '#' + id;
    const issues = [], seen = new Map(), segmentsByNode = new Map();
    for (const group of segments(links, networkIds(nodes))) {
      const configured = addresses(group);
      const first = configured[0];
      if (first && configured.some(item => item.first !== first.first || item.prefix !== first.prefix)) {
        issues.push('同一链路或交换网络内的 IPv4 网段不一致：' +
          [...new Set(configured.map(item => label(item.node)))].join('、'));
      }
      for (const item of configured) {
        const prior = seen.get(item.ip);
        if (prior) issues.push('IPv4 ' + ipText(item.ip) + ' 重复：' + label(prior.node) + '、' + label(item.node));
        seen.set(item.ip, item);
        const connected = segmentsByNode.get(item.node) || [];
        if (connected.some(entry => entry.group !== group && overlaps(entry.item, item))) {
          issues.push(label(item.node) + ' 的不同网络使用了重叠 IPv4 网段。');
        }
        connected.push({group, item});
        segmentsByNode.set(item.node, connected);
      }
    }
    return [...new Set(issues)];
  }

  // 占用清单（GET /realhosts/settings 的 reserved）换算成 {first, last}，给 assign 与 free 避让用
  const ranges = entries => (entries || []).map(entry => parseCidr(entry.subnet)).filter(Boolean);
  const cidr = range => ipText(range.first) + '/' + (32 - Math.log2(range.last - range.first + 1));
  // 某个广播段里节点侧的编号（交换机与集线器不算）——换网段前告诉用户会改几个接口
  const segmentHosts = (links, nodes, network) => [...new Set(segmentOf(links, nodes, network)
    .flatMap(link => [link.node1_id, link.node2_id]).filter(id => !networkIds(nodes).has(id)))];

  return {assign, warnings, free, readdress, segmentSubnet, segmentHosts, ranges, cidr};
})();
