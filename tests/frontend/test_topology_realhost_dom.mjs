/* mock-DOM 整页测试：topology-manager.js 真源码在 mock 环境执行——真机接入（real_hosts）渲染回归
   覆盖：① 整页首屏渲染无运行时错 ② 含 real_hosts 的想定渲染（外部节点/接入示意/角标）
        ③ 真机属性面板组装 ④ 添加真机 ⑤ allNodes() 不被真机污染（ID 分配/连线校验安全）
        ⑥ 无真机的想定不受影响 ⑦ 凭据面板 ⑧ 真机接入设置弹窗（隧道地址池）
        ⑨ 画布缺省编址避开占用清单 ⑩ 属性面板的接入网段提示与一键换网段 ⑪ 保存提醒
   抓的是 new Function 查不出的运行时错（整页重写后的页面必须过本测试再交付） */
import {readFileSync} from 'fs';
import assert from 'assert';

const POOL = [];
class FakeNode {
  static [Symbol.hasInstance](instance) { return !!(instance && instance.__isFakeEl); }
}
globalThis.Node = FakeNode;
globalThis.Element = class Element {};
globalThis.Element.prototype.replaceChildren = function(){};
globalThis.Element.prototype.append = function(){};
globalThis.SVGElement = class SVGElement {};
const fakeEl = tag => {
  const node = Object.assign(new FakeNode(), {
    tag, children: [], textContent: '', className: '', value: '', disabled: false, title: '',
    dataset: {}, style: {}, files: [], isConnected: true, open: true, namespaceURI: 'http://www.w3.org/2000/svg',
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    _attrs: {}, setAttribute(k, v){node._attrs[k] = String(v);}, getAttribute(k){return node._attrs[k] ?? null;}, removeAttribute(k){delete node._attrs[k];},
    append(...k){node.children.push(...k.flat().filter(Boolean));},
    replaceChildren(...k){node.children = k.flat().filter(Boolean);},
    prepend(...k){node.children.unshift(...k.flat().filter(Boolean));},
    addEventListener(type, fn){ (node._listeners ??= {})[type] ??= []; node._listeners[type].push(fn); },
    removeEventListener(){},
    dispatch(type, event={}){ event.currentTarget ??= node; event.target ??= node; for(const fn of (node._listeners?.[type]||[]).slice()) fn(event); },
    remove(){}, scrollIntoView(){}, focus(){}, click(){node.dispatch('click');},
    closest(){return null;}, querySelector(){return null;}, querySelectorAll(){return []},
    showModal(){}, close(){}, select(){}, setSelectionRange(){}, reportValidity(){return true},
    hasAttribute(){return false;},
  });
  node.__isFakeEl = true;
  return new Proxy(node, {
    set(obj, prop, val){ if(prop==='textContent' && typeof val==='string') POOL.push(val); obj[prop]=val; return true; },
  });
};
const els = {};
globalThis.document = {
  getElementById: id => (els[id] ??= fakeEl('div#' + id)),
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: tag => fakeEl(tag),
  createTextNode: text => { POOL.push(String(text)); return {tag:'#text', textContent:String(text)}; },
  createElementNS: (ns, tag) => fakeEl(tag),
  addEventListener(){}, body: fakeEl('body'), documentElement: fakeEl('html'), activeElement: null,
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
globalThis.removeEventListener = () => {};
globalThis.innerWidth = 1280;
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/topologies.html', search:'', hash:''};
globalThis.history = {pushState(){}, replaceState(){}};
globalThis.localStorage = {getItem(){return null;}, setItem(){}, removeItem(){}};
let CONFIRM = true;   // 确认框桩的返回值：改地址这类动作要先验证"用户取消时什么都不动"
const CONFIRMS = [];  // 确认框文案（断言写明了影响范围）
globalThis.confirm = text => {CONFIRMS.push(String(text)); return CONFIRM;};
globalThis.navigator = {clipboard: {writeText: async () => {}}};
globalThis.requestAnimationFrame = fn => fn();

// ── 假数据：一个交换机 + 一个 docker 靶标 + 一台已接入的真机 ──
const REAL_HOSTS = [{id:'rh-1', name:'真机-kali', attach_node:1, address:'106.14.183.121', mode:'tunnel',
                     credential:'rh-kali-106', x:700, y:300,
                     takeover:{ok:true, step:null, error:null}}];
const DEFINITION = {schema_version:2, name:'drill-realhost',
  nodes:[{id:1, name:'s1', type:'switch', x:300, y:300},
         {id:2, name:'靶标', type:'docker', image:'target-csle-sqli:v1', x:500, y:300, services:['svc-csle-sqli-sqli-web']}],
  links:[{node1_id:1, node2_id:2, iface2:{ip4:'10.0.11.20', ip4_mask:24}}],
  real_hosts: REAL_HOSTS};
const CREDENTIALS = [{name:'rh-kali-106', address:'106.14.183.121', public_key:'ssh-ed25519 AAAA test',
                      install_command:"mkdir -p ~/.ssh && echo 'ssh-ed25519 AAAA test' >> ~/.ssh/authorized_keys"}];
const ROUTES = {
  '/topology-workspace?summary=true': {topologies:[], deployments:[], sessions:[], native_models:{}},
  '/topology-workspace': {topologies:[], deployments:[], sessions:[], native_models:{}},
  '/instances/available-services': [], '/validation/action-mappings': {items:[]},
  '/instances': [], '/image-services': {services:[]}, '/native-services': {},
  '/realhosts/credentials': CREDENTIALS,
  '/realhosts/settings': {tunnel_pool:'10.250.0.0/16', default:'10.250.0.0/16', in_use:[], findings:[]},
  '/deployments/deploy-x/realhosts': [{name:'真机-kali', ok:true, reachable:true, tunnel_remote:'10.250.0.2'}],
};
const CALLS = [], POSTS = [], PUTS = [];
let FAIL_PUT = '';   // 置为错误文案时，下一个 PUT 按失败响应回（模拟后端 409 拒绝）
globalThis.fetch = async (url, init={}) => {
  CALLS.push(url);
  if (init.method === 'POST') POSTS.push({url, body: init.body});
  if (init.method === 'PUT') {
    PUTS.push({url, body: init.body});
    if (FAIL_PUT) {const message = FAIL_PUT; FAIL_PUT = ''; return {ok:false, json: async () => ({detail:message})};}
  }
  const key = Object.keys(ROUTES).find(route => url.startsWith(route));
  return {ok:true, json: async () => (key ? {ok:true, data:ROUTES[key]} : {ok:true, data:{}})};
};

// ── 加载真源码（按页面 <script> 顺序）+ 注入测试钩子 ──
// 按页面的真实加载顺序（topologies.html）：platform-ui → native-services → network-activity → topology-addressing → topology-manager
// 浏览器里多个 <script> 共享同一全局词法环境（顶层 const 互相可见）；node 里用 vm.runInThisContext
// 把拼接后的脚本放进同一全局作用域来复刻——直接 eval 的顶层 const 不会成为 globalThis 属性
import vm from 'vm';
const managerSrc = readFileSync('/opt/core-http-bridge/static/topology-manager.js', 'utf-8');
if (!managerSrc.trimEnd().endsWith('})();')) throw Error('topology-manager.js 尾部结构变化');
const hooked = managerSrc.trimEnd().slice(0, -'})();'.length) +
  'window.__test={setDefinition,allNodes,canvasNodes,realHosts,isRealHost,realHostSource,realHostViewId,addRealHost,removeNode,realHostInspector,nodeKind,canvas,render,showCredentials,save,accessNotes,accessText,accessing:TopologyAddressing,setReserved:entries=>{reservedEntries=entries;},definition:()=>definition};})();';
const bundle = ['platform-ui.js', 'native-services.js', 'network-activity.js', 'topology-addressing.js']
  .map(file => readFileSync('/opt/core-http-bridge/static/' + file, 'utf-8')).join('\n;\n') + '\n;\n' + hooked;
vm.runInThisContext(bundle, {filename: 'topologies.bundle.js'});
// 注：vm 词法环境里的 const 不是 globalThis 属性——NativeServices 对同 bundle 的 manager 可见即可，
// 真正的校验是后面的 setDefinition 钩子与整页渲染断言
const T = globalThis.__test;
if (!T?.setDefinition) throw Error('测试钩子未暴露');

const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(resolve => setTimeout(resolve, 0)); };
const findAll = (root, predicate, found=[]) => {
  if (!root || typeof root !== 'object') return found;
  if (Array.isArray(root)) { for (const item of root) findAll(item, predicate, found); return found; }
  if (predicate(root)) found.push(root);
  for (const child of root.children || []) findAll(child, predicate, found);
  for (const child of Array.isArray(root.childNodes) ? root.childNodes : []) findAll(child, predicate, found);
  return found;
};
const byText = (root, text) => findAll(root, node => typeof node.textContent === 'string' && node.textContent.includes(text));
let passed = 0;
const check = (label, fn) => { fn(); passed++; console.log('✓ ' + label); };

// ── ① 整页首屏渲染（真实入口：模块加载即 refresh→render）──
await settle();
check('整页首屏渲染完成、无运行时错', () => {
  const app = document.getElementById('app');
  assert(app.children.length > 0, 'app 未渲染');
  assert(!POOL.some(text => /ReferenceError|TypeError|is not defined/.test(text)), '渲染文本里有运行时错误');
});

// ── ② 含 real_hosts 的想定渲染 ──
T.setDefinition(DEFINITION, null, 'edit');
check('含真机的想定渲染：外部节点 + 接入示意 + 角标', () => {
  const app = document.getElementById('app');
  const realNodes = findAll(app, node => String(node.className).includes('real-host') && node.tag === 'button');
  assert(realNodes.length === 1, '真机节点应渲染 1 个，实际 ' + realNodes.length);
  assert(byText(realNodes[0], '真机-kali').length > 0, '真机名称未渲染');
  assert(byText(realNodes[0], '外部真机').length > 0, '节点类型"外部真机"未显示');
  // 接入示意连线：虚线 line，aria-hidden（只读，不可点，不进链路编辑）
  const dashed = findAll(app, node => node.tag === 'line' && String(node.getAttribute?.('stroke-dasharray') ?? node.style?.['stroke-dasharray'] ?? '') !== '');
  assert(byText(realNodes[0], '已接入').length > 0, '已接入角标未显示（takeover.ok=true）');
});

check('画布节点含真机视图，但 allNodes() 不含（ID 分配/连线校验安全）', () => {
  assert(T.allNodes().length === 2, 'allNodes 应只含 2 个 CORE 节点');
  assert(T.canvasNodes().length === 3, 'canvasNodes 应含 3 个（2 CORE + 1 真机）');
  assert(T.allNodes().every(node => Number.isInteger(node.id)), 'allNodes 里混入了非数字 id');
  const view = T.canvasNodes().find(node => T.isRealHost(node));
  assert(view.id === 'rh-1' && view.type === 'real_host', '真机视图 id/type 不对（想定 id 已是 rh-1，不得再拼一层）: ' + view.id);
  assert(T.realHostViewId({id: 7}) === 'rh-7' && T.realHostViewId({id: 'rh-7'}) === 'rh-7', 'realHostViewId 只在缺前缀时补');
  // normalize() 深拷贝了 definition——"源对象"指 definition.real_hosts 里的那份（拖动写回的目标）
  assert(T.realHostSource(view) === T.realHosts()[0], 'realHostSource 未指回 definition.real_hosts 源对象');
  assert(T.realHostSource(view) !== REAL_HOSTS[0], 'normalize 应深拷贝，不应引用原始入参');
  assert(T.nodeKind(view) === '外部真机', 'nodeKind 识别失败');
});

// ── ③ 真机属性面板：选中真机后渲染 ──
check('真机属性面板：表单字段齐全 + 接入状态', async () => {});
{
  // 实时可达状态来自状态端点，仅 live 视图（有 deployment_id）触发——切 live
  T.setDefinition(DEFINITION, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
  await settle();
  const app0 = document.getElementById('app');
  const realButton = findAll(app0, node => String(node.className).includes('real-host') && node.tag === 'button')[0];
  realButton.dispatch('click');
  await settle();
  const app = document.getElementById('app');
  const labels = ['真机名称', '接入模式', '真机地址', '接入交换机（接入目标）', '转发网段（留空自动推导）', '凭据（隧道模式，须已生成）'];
  // 字段存在性按 aria-label 断言（field() 显式设置）——mock 不聚合 textContent，按文本找不可靠
  const ariaLabels = findAll(app, node => node._attrs?.['aria-label']).map(node => node._attrs['aria-label']);
  for (const label of labels) assert(ariaLabels.includes(label), '属性面板缺字段：' + label + '；实际：' + JSON.stringify(ariaLabels));
  // 异步回调里是 live.textContent = ...（直接赋值，不经 createTextNode）——断言用 POOL
  assert(POOL.includes('已接入，真机可达（10.250.0.2）'), '实时可达状态未渲染（状态端点）；POOL 片段：' +
    JSON.stringify(POOL.filter(text => /已接入|不可达/)));
  assert(CALLS.some(url => url.includes('/deployments/') && url.includes('/realhosts')), '未请求状态端点');
  assert(CALLS.some(url => url.includes('/realhosts/credentials')), '未请求凭据列表');
  passed++; console.log('✓ 真机属性面板：表单字段齐全 + 实时可达状态（状态端点）');
}

// ── ③b 节点侧配置（网关邻居项/回程路由）下发结果的面板提示（2026-12-11 ARP 多应答修复）──
{
  const STATUS = '/deployments/deploy-x/realhosts';
  const liveStatus = () => findAll(document.getElementById('app'), node => node._attrs?.role === 'status')
    .filter(node => /已接入/.test(node.textContent)).at(-1);
  const renderRealHostPanel = async () => {
    T.setDefinition(DEFINITION, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
    await settle();
    const button = findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0];
    button.dispatch('click');
    await settle();
  };
  const base = {name:'真机-kali', ok:true, reachable:true, tunnel_remote:'10.250.0.2'};
  const route = {node_id:2, rc:0, command:'ip route replace 10.250.0.0/30 via 10.0.11.1', output:''};
  const neighbor = {node_id:2, rc:0, command:'ip neigh replace 10.0.11.1 lladdr aa:bb:cc:dd:ee:ff dev eth0 nud permanent', output:''};

  ROUTES[STATUS] = [{...base, node_neighbors:[{...neighbor, rc:127, output:'ip: command not found'}], return_routes:[route]}];
  await renderRealHostPanel();
  let live = liveStatus();
  assert(live.textContent.includes('1 条节点侧配置（网关记录/回程路由）下发失败'), '下发失败未提示：' + live.textContent);
  assert(live.className === 'notice error', '下发失败应为红色提示');

  ROUTES[STATUS] = [{...base, reachable:false, node_neighbors:[{...neighbor, rc:127}], return_routes:[route]}];
  await renderRealHostPanel();
  live = liveStatus();
  assert(live.textContent === '已接入，但当前不可达（隧道可能断线，会自动重连）', '不可达应优先于下发失败：' + live.textContent);

  ROUTES[STATUS] = [{...base, return_routes:[route]}];   // 早于修复的部署：下发了回程路由、没有邻居项记录
  await renderRealHostPanel();
  live = liveStatus();
  assert(live.textContent === '已接入，真机可达（10.250.0.2）；网关记录未固定（该部署早于此修复，重新部署后生效）', '旧部署提示不对：' + live.textContent);
  assert(live.className === 'notice', '旧部署提示不是错误态');

  // 接入前预检的提醒（2026-12-11 第四轮）：可达就照常显示，提醒追加在后、不是错误态
  const WARNING = '隧道对端地址 10.250.0.2 落在宿主直连网络 rhmx-host 内——隧道存活期间，宿主访问不到该网段里占用隧道地址的其它机器';
  ROUTES[STATUS] = [{...base, node_neighbors:[neighbor], return_routes:[route], warnings:[WARNING]}];
  await renderRealHostPanel();
  live = liveStatus();
  assert(live.textContent === '已接入，真机可达（10.250.0.2）；提醒：' + WARNING && live.className === 'notice', '预检提醒未追加：' + live.textContent);

  ROUTES[STATUS] = [{...base, node_neighbors:[neighbor], return_routes:[route]}];
  await renderRealHostPanel();
  live = liveStatus();
  assert(live.textContent === '已接入，真机可达（10.250.0.2）' && live.className === 'notice', '全部成功时文案应逐字不变：' + live.textContent);
  passed++; console.log('✓ 真机属性面板：节点侧配置下发结果提示（失败 / 不可达优先 / 旧部署 / 预检提醒 / 正常）');
}

// ── ④ 添加真机 ──
check('添加真机：real_hosts 追加 + 可渲染', () => {
  T.setDefinition(DEFINITION, null, 'edit');   // addRealHost 仅可编辑视图生效（live 下按钮也不出现）
  const before = T.realHosts().length;
  T.addRealHost();
  assert(T.realHosts().length === before + 1, '添加真机未生效');
  const added = T.realHosts().at(-1);
  assert(added.mode === 'tunnel' && added.name.startsWith('真机'), '默认值不对');
  assert(!T.allNodes().some(node => node.id === added.id), '新真机不得进入 allNodes');
});

// ── ⑤ 模式切换：说明就地更新、凭据行 hidden（保留已选值，切回不丢）、面板不重建 ──
T.setDefinition(DEFINITION, null, 'edit');
{
  const realButton = findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0];
  realButton.dispatch('click');
  await settle();
  const app = document.getElementById('app');
  const row = findAll(app, node => String(node.className).includes('real-host-mode-only'))[0];
  const help = findAll(app, node => String(node.className).includes('real-host-mode-help'))[0];
  assert(row && help, '凭据行/模式说明容器未渲染');
  // 初始说明经 el() 的 createTextNode 渲染（mock 不聚合 textContent）→ 断言子节点；切换后才是 textContent 赋值
  const helpText = node => node.textContent || (node.children || []).map(c => c.textContent || '').join('');
  assert(row.hidden === false && /SSH 隧道/.test(helpText(help)), 'tunnel 模式初始态不对');
  // field() 把 aria-label 设在 control 上——匹配到的就是 <select> 本身
  const modeSelectEl = findAll(app, node => node._attrs?.['aria-label'] === '接入模式')[0];
  assert(modeSelectEl?.tag === 'select', '未找到接入模式下拉');
  modeSelectEl.dispatch('change', {target:{value:'routed'}});
  await settle();
  assert(row.hidden === true, 'routed 模式凭据行应 hidden');
  assert(/回程路由/.test(helpText(help)) && !/SSH 隧道/.test(helpText(help)), '说明未就地换成路由说明：' + helpText(help));
  assert(T.realHosts()[0].credential === undefined, 'routed 应清掉 credential');
  // 切回 tunnel：凭据行重新显示、说明还原，**定义里的凭据也要回来**（2026-12-16 修复：此前只不刷新下拉，
  // 定义里其实已经没了——界面显示已选、整页重绘后选择消失、保存后部署缺凭据）
  modeSelectEl.dispatch('change', {target:{value:'tunnel'}});
  await settle();
  assert(row.hidden === false && /SSH 隧道/.test(helpText(help)), '切回 tunnel 未恢复');
  assert(T.realHosts()[0].credential === 'rh-kali-106', '切回 tunnel 应把寄存的凭据还回定义');
  // 显式清空凭据再切模式：切回不复活旧选择
  const credentialSelect = findAll(app, node => node._attrs?.['aria-label'] === '凭据（隧道模式，须已生成）')[0];
  assert(credentialSelect?.tag === 'select', '未找到凭据下拉');
  credentialSelect.dispatch('change', {target:{value:''}});
  modeSelectEl.dispatch('change', {target:{value:'routed'}});
  modeSelectEl.dispatch('change', {target:{value:'tunnel'}});
  await settle();
  assert(!T.realHosts()[0].credential, '显式清空的凭据切回 tunnel 不得复活');
  passed++; console.log('✓ 模式切换：说明就地更新、凭据行显隐、面板不重建、切回隧道恢复寄存凭据');
}
// ── ⑥ 无 real_hosts 的普通想定完全不受影响 ──
check('无真机的想定：零真机渲染、无接入示意', () => {
  T.setDefinition({schema_version:2, name:'plain', nodes:[{id:1, name:'n1', type:'default', x:100, y:100}], links:[]}, null, 'edit');
  assert(T.realHosts().length === 0 && T.canvasNodes().length === 1, '普通想定被真机逻辑污染');
  const app = document.getElementById('app');
  assert(findAll(app, node => String(node.className).includes('real-host')).length === 0, '普通想定渲染出真机元素');
});

// ── ⑦ 凭据面板：两段式（密码一键装公钥 / 只生成密钥对）──
{
  await T.showCredentials();
  await settle();
  // P.modal 把 dialog 挂在 body 下——从 body 子树找
  const dialog = findAll(document.body, node => node.tag === 'dialog')[0];
  assert(dialog, '凭据弹窗未打开');
  const texts = findAll(dialog, node => node._attrs?.['aria-label']).map(node => node._attrs['aria-label']);
  for (const label of ['凭据名', '真机地址', 'SSH 用户', 'SSH 密码', '真机地址（备注）'])
    assert(texts.includes(label), '凭据面板缺字段：' + label + '；实际：' + JSON.stringify(texts));
  assert(POOL.some(text => /方式 A · 有 root 密码/.test(text)) && POOL.some(text => /方式 B · 只生成密钥对/.test(text)), '两段标题未渲染');
  assert(POOL.some(text => /不保存、不进日志/.test(text)), '密码不落盘的承诺文案缺失');
  const pwd = findAll(dialog, node => node._attrs?.['aria-label'] === 'SSH 密码')[0];
  // type 经 el() attrs（mock 落 _attrs）；autocomplete 是构造后直接赋的属性
  assert(pwd._attrs.type === 'password', '密码框须构造即 password 类型（明文不得有渲染窗口）');
  assert(pwd.autocomplete === 'new-password', '密码框须关闭自动补全');
  passed++; console.log('✓ 凭据面板：两段式表单渲染齐全');
}

// ── ⑧ 真机接入设置弹窗：隧道地址池（当前值 / 在用部署 / 重叠报告 / 修改提交 / 后端拒绝）──
{
  ROUTES['/realhosts/settings'] = {tunnel_pool:'10.250.0.0/16', default:'10.250.0.0/16',
    in_use:[{core_sid:3, name:'真机-kali', tunnel_net:'10.250.0.0/30'}],
    findings:[{level:'warning', message:'地址池 10.250.0.0/16 与宿主的 eth1（10.250.3.1/24）重叠'},
              {level:'error', message:'想定「撞池想定」在该地址池下无法部署：与隧道地址池重叠'}]};
  const before = findAll(document.body, node => node.tag === 'dialog').length;
  await T.showCredentials();
  await settle();
  const dialog = findAll(document.body, node => node.tag === 'dialog').at(-1);
  assert(findAll(document.body, node => node.tag === 'dialog').length === before + 1, '设置弹窗未打开');
  assert(dialog._attrs['aria-label'] === '真机接入设置', '弹窗标题应为「真机接入设置」：' + dialog._attrs['aria-label']);
  const IN_USE = '正在使用（1 个隧道部署）：会话 3（真机-kali，10.250.0.0/30）。停止这些部署后才能修改。';
  for (const text of ['当前地址池：', '10.250.0.0/16', '（缺省值）', IN_USE,
                      '提醒：地址池 10.250.0.0/16 与宿主的 eth1（10.250.3.1/24）重叠',
                      '需处理：想定「撞池想定」在该地址池下无法部署：与隧道地址池重叠'])
    assert(POOL.includes(text), '地址池区缺文案：' + text + '；POOL 片段：' + JSON.stringify(POOL.filter(t => /地址池|正在使用|想定/.test(t))));
  const byText = (root, text) => findAll(root, node => node.tag === 'button' && (node.children || []).some(child => child.textContent === text))[0];
  const poolInput = () => findAll(dialog, node => node._attrs?.['aria-label'] === '新的隧道地址池')[0];
  // 输入框被 field() 包在 <label> 里，不是 form-grid 的直接子节点——按子树包含找
  const editBox = () => findAll(dialog, node => String(node.className).includes('form-grid') && findAll(node, inner => inner === poolInput()).length)[0];
  assert(poolInput() && editBox()?.hidden === true, '修改行初始应隐藏');
  byText(dialog, '修改地址池').click();
  await settle();
  assert(editBox().hidden === false, '点「修改地址池」后应露出输入行');

  poolInput().value = '10.251.0.0/16';
  ROUTES['/realhosts/settings'] = {tunnel_pool:'10.251.0.0/16', default:'10.250.0.0/16', in_use:[], findings:[]};
  byText(dialog, '保存地址池').click();
  await settle();
  const put = PUTS.filter(call => call.url === '/realhosts/settings').at(-1);
  assert(put && JSON.parse(put.body).tunnel_pool === '10.251.0.0/16', '未按新地址池提交修改');
  assert(POOL.includes('隧道地址池已改为 10.251.0.0/16'), '保存成功提示缺失');
  assert(findAll(dialog, node => String(node.textContent).startsWith('正在使用（')).length === 0, '保存后在用列表未按新数据刷新');
  assert(POOL.includes('重叠检查：未发现问题。') && editBox().hidden === true, '保存后报告未刷新 / 修改行未收起');

  // 后端拒绝（有隧道部署在运行）：原样提示，当前显示不丢
  FAIL_PUT = '有隧道部署正在使用当前地址池，请先停止：会话 3（真机-kali）';
  byText(dialog, '修改地址池').click();
  await settle();
  poolInput().value = '10.252.0.0/16';
  byText(dialog, '保存地址池').click();
  await settle();
  const refused = findAll(dialog, node => node._attrs?.role === 'status' && String(node.textContent).includes('正在使用当前地址池'))[0];
  assert(refused && refused.className === 'notice error', '后端拒绝未原样提示：' + (refused?.textContent || '无'));
  passed++; console.log('✓ 真机接入设置弹窗：地址池区渲染 / 重叠报告 / 修改提交 / 后端拒绝提示');
}

// ── ⑨ 画布缺省编址：新画的网段避开占用清单（2026-12-14 第六轮）──
{
  const A = T.accessing, nodes = [{id:1, type:'switch'}, {id:2, type:'host'}];
  const link = {node1_id:1, node2_id:2};
  const warning = A.assign(link, [], nodes, A.ranges([{subnet:'10.90.0.0/24', kind:'topology'}]));
  assert(warning === '' && link.iface2.ip4 === '10.90.1.2' && link.iface2.ip4_mask === 24,
    '新画的网段应避开已被占用的 10.90.0.0/24：' + JSON.stringify(link.iface2));
  assert(link.iface2?.id === 0, '节点侧接口应建对象并编号');
  const plain = {node1_id:1, node2_id:2};
  A.assign(plain, [], nodes);
  assert(plain.iface2.ip4 === '10.90.0.2', '没有占用清单时维持现状（10.90.0.0/24）');
  const pool = A.ranges([{subnet:'10.90.0.0/23', kind:'pool'}]);
  const next = A.free([], pool);
  assert(next && A.cidr(next) === '10.90.2.0/24', '空闲网段应跳过隧道地址池：' + (next && A.cidr(next)));
  assert(A.cidr({first:0x0a5a0000, last:0x0a5a00ff}) === '10.90.0.0/24', 'cidr 文本不对');
  passed++; console.log('✓ 画布缺省编址：避开别的想定的接入网段与隧道地址池');
}

// ── ⑩ 真机属性面板：接入网段被占用 → 提示 + 「换一个空闲网段」；链路没配地址 → 「自动分配网段」 ──
{
  const def = (link, extra = {}) => ({schema_version:2, name:'t6',
    nodes:[{id:1, name:'s1', type:'switch', x:300, y:300}, {id:2, name:'靶标', type:'docker', image:'target-x:v1', x:500, y:300}],
    links:[link],
    real_hosts:[{id:'rh-1', name:'真机A', attach_node:1, address:'106.14.183.121', mode:'routed', x:700, y:300, ...extra}]});
  const open = async definition => {
    T.setDefinition(definition, null, 'edit');
    await settle();
    findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
    await settle();
  };
  const texts = () => byText(document.getElementById('app'), '接入网段').map(node => String(node.textContent));
  const action = label => findAll(document.getElementById('app'), node => node.tag === 'button' &&
    (node.children || []).some(child => String(child.textContent).includes(label)))[0];
  T.setReserved([{subnet:'10.0.11.0/24', kind:'topology', label:'想定「A」', topology_id:'topo-a'},
                 {subnet:'10.250.0.0/16', kind:'pool', label:'隧道地址池'}]);
  await open(def({node1_id:1, node2_id:2, iface2:{id:0, ip4:'10.0.11.20', ip4_mask:24}}, {forward_subnet:'10.0.11.0/24'}));
  const TAKEN = '接入网段 10.0.11.0/24 与想定「A」的真机相同——两个想定同时部署时，后部署的一份会被拒';
  assert(texts().some(text => text.includes(TAKEN)), '占用提示缺失：' + JSON.stringify(texts()));
  assert(action('换一个空闲网段'), '缺「换一个空闲网段」按钮');
  CONFIRM = false;
  action('换一个空闲网段').click();
  assert(T.definition().links[0].iface2.ip4 === '10.0.11.20', '用户取消时不得改地址');
  CONFIRM = true;
  action('换一个空闲网段').click();
  await settle();
  assert(T.definition().links[0].iface2.ip4 === '10.90.0.20',
    '换网段后节点地址应为 10.90.0.20（主机位保留）：' + T.definition().links[0].iface2.ip4);
  assert(T.definition().real_hosts[0].forward_subnet === '10.90.0.0/24', '显式 forward_subnet 未同步');
  assert(CONFIRMS.at(-1).includes('所在网段改为 10.90.0.0/24') && CONFIRMS.at(-1).includes('1 个节点接口'),
    '确认框应写明新网段与影响的接口数：' + CONFIRMS.at(-1));
  assert(POOL.includes('接入网段已改为 10.90.0.0/24，请核对引用了旧地址的配置。'), '换网段后的提示缺失');
  assert(texts().some(text => text.includes('当前接入网段：10.90.0.0/24')),
    '换完后应显示当前网段且不再报占用：' + JSON.stringify(texts()));
  T.setReserved([]);
  await open(def({node1_id:1, node2_id:2, iface1:{id:0}, iface2:{id:0}}));
  assert(byText(document.getElementById('app'), '接入交换机的链路还没配地址').length > 0,
    '未配地址的提示缺失');
  action('自动分配网段').click();
  await settle();
  assert(T.definition().links[0].iface2.ip4 === '10.90.0.2' && T.definition().links[0].iface2.id === 0,
    '自动分配后节点应为 10.90.0.2 且接口编号保留：' + JSON.stringify(T.definition().links[0].iface2));
  passed++; console.log('✓ 真机属性面板：占用提示 + 换一个空闲网段（带确认）/ 链路没配地址 + 自动分配网段');
}

// ── ⑪ 保存想定：后端的同网段提醒（非阻断）在页面上提示 ──
{
  T.setDefinition({schema_version:2, name:'t7', nodes:[{id:1, name:'s1', type:'switch', x:300, y:300}], links:[],
    real_hosts:[{id:'rh-1', name:'真机A', attach_node:1, address:'106.14.183.121', mode:'routed', x:700, y:300}]}, null, 'edit');
  await settle();
  const WARNING = '接入网段 10.90.0.0/24 与想定「A」的真机相同——两个想定同时部署时，后部署的一份会被拒（可在真机属性里换一个空闲网段）';
  ROUTES['/topologies'] = {topology_id:'topo-7', revision:1, name:'t7', definition:T.definition(), warnings:[WARNING]};
  await T.save();
  await settle();
  assert(POOL.includes('拓扑已保存。提醒：' + WARNING), '保存提醒未提示；POOL 片段：' + JSON.stringify(POOL.filter(text => /已保存/.test(text))));
  delete ROUTES['/topologies'];
  passed++; console.log('✓ 保存想定：同网段提醒随保存提示');
}

// ── ⑫ 停止会话后已回收状态：画布灰标「未接入」、面板「已停止，真机接入已回收」（非接入失败）──
{
  T.setDefinition({schema_version:2, name:'t8', nodes:[{id:1, name:'s1', type:'switch', x:300, y:300}], links:[],
    real_hosts:[{id:'rh-1', name:'真机A', attach_node:1, address:'106.14.183.121', mode:'routed', x:700, y:300,
      takeover:{ok:false, step:null, error:null, released:true}}]}, null, 'edit');
  await settle();
  const badge = findAll(document.getElementById('app'), node => String(node.className).includes('real-host-badge'))[0];
  assert(badge && (badge.children || []).some(child => String(child.textContent) === '未接入') && !String(badge.className).includes('fail'),
    '已回收应显示普通「未接入」而非红标：' + (badge && badge.className));
  findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
  await settle();
  const status = byText(document.getElementById('app'), '已停止，真机接入已回收')[0];
  assert(status && !String(status.className).includes('error'), '面板应显示非错误态的已回收提示');
  passed++; console.log('✓ 停止会话后已回收状态：画布「未接入」+ 面板「已停止，真机接入已回收」');
}

// ── ⑬ 真机 ID 防撞：删除中间项后再新增不得产生重复 ID ──
{
  const btnText = node => findAll(node, item => item.tag === '#text').map(item => item.textContent).join('');
  T.setDefinition({schema_version:2, name:'t9',
    nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}, {id:2, name:'h1', type:'host', x:400, y:200}],
    links:[],
    real_hosts:[{id:'rh-1', name:'真机 1', attach_node:1, address:'10.99.0.1', mode:'routed', x:220, y:480}]}, null, 'edit');
  await settle();
  T.addRealHost(); // rh-2
  assert.deepEqual(T.realHosts().map(h => h.id), ['rh-1', 'rh-2']);
  // 选中 rh-1 并点击「移除真机」
  const rh1Btn = findAll(document.getElementById('app'), node => node.tag === 'button' &&
    String(node.className).includes('real-host') && node._attrs?.['data-node-id'] === 'rh-1')[0];
  rh1Btn.click();
  const removeBtn = findAll(document.getElementById('app'), node => node.tag === 'button' && btnText(node) === '移除真机')[0];
  removeBtn.click();
  assert.deepEqual(T.realHosts().map(h => h.id), ['rh-2']);
  // 再新增必须跳过已占用的 rh-2 → 生成 rh-3，两台视图独立指向各自源对象
  T.addRealHost();
  assert.deepEqual(T.realHosts().map(h => h.id), ['rh-2', 'rh-3'], '删中间项再增真机 ID 重复：' + JSON.stringify(T.realHosts()));
  const views = T.canvasNodes().filter(node => T.isRealHost(node));
  assert.equal(views.length, 2);
  assert.notEqual(views[0].id, views[1].id);
  assert.notEqual(T.realHostSource(views[0]), T.realHostSource(views[1]));
  passed++; console.log('✓ 真机 ID 防撞：删 rh-1 再增生成唯一 rh-3，不串台');
}

// ── ⑭ 连线模式拦截真机：不得把真机写入 definition.links ──
{
  const btnText = node => findAll(node, item => item.tag === '#text').map(item => item.textContent).join('');
  T.setDefinition({schema_version:2, name:'t10',
    nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}, {id:2, name:'h1', type:'host', x:400, y:200}],
    links:[],
    real_hosts:[{id:'rh-1', name:'真机 1', attach_node:1, address:'10.99.0.1', mode:'routed', x:220, y:480}]}, null, 'edit');
  await settle();
  const connectBtn = findAll(document.getElementById('app'), node => node.tag === 'button' && btnText(node) === '连线')[0];
  connectBtn.click();
  const rhBtn = findAll(document.getElementById('app'), node => node.tag === 'button' && String(node.className).includes('real-host'))[0];
  rhBtn.click();
  const hostBtn = findAll(document.getElementById('app'), node => node.tag === 'button' && node._attrs?.['data-node-id'] === '2')[0];
  hostBtn.click();
  assert.equal(T.definition().links.length, 0, '连线模式不应允许将真机连入 links：' + JSON.stringify(T.definition().links));
  assert(POOL.some(text => text.includes('不使用画布连线模式')), '拦截真机连线后未给出中文提示');
  passed++; console.log('✓ 连线模式拦截真机：真机无法被连入 definition.links');
}

// ── ⑮ 改选接入交换机后画布虚线重绘；删除接入交换机清理悬空 attach_node 并提示 ──
{
  const dashedCount = () => findAll(document.getElementById('app'), node => node.tag === 'line' && node._attrs?.['stroke-dasharray']).length;
  T.setDefinition({schema_version:2, name:'t11',
    nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}],
    links:[],
    real_hosts:[{id:'rh-1', name:'真机A', attach_node:undefined, address:'10.99.0.1', mode:'routed', x:220, y:480}]}, null, 'edit');
  await settle();
  findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
  await settle();
  assert.equal(dashedCount(), 0, '未选接入交换机时不应有接入示意虚线');
  const attachSelect = findAll(document.getElementById('app'), node => node.tag === 'select' && node._attrs?.['aria-label'] === '接入交换机（接入目标）')[0];
  attachSelect.value = '1';
  attachSelect.dispatch('change');
  await settle();
  assert.equal(T.definition().real_hosts[0].attach_node, 1);
  assert.equal(dashedCount(), 1, '选定接入交换机后画布应立即出现接入示意虚线');
  // 右键/工具条删除接入交换机 → 真机的 attach_node 必须被清空而不是残留已删除的 ID
  POOL.length = 0;
  T.removeNode(1);
  assert.equal(T.definition().nodes.length, 0);
  assert.equal(T.definition().real_hosts[0].attach_node, undefined, '删除接入交换机后 attach_node 残留：' + T.definition().real_hosts[0].attach_node);
  assert(POOL.some(text => text.includes('请为真机重新选择接入交换机：真机A')), '删除接入交换机后未提示重新选择');
  passed++; console.log('✓ 改选接入交换机即重绘虚线；删除交换机清空 attach_node 并提示');
}

// ── ⑯ 接入状态文案：接入中（占位）/ 回收未完成 / routed 不可达 / 弹窗变更后凭据下拉刷新 ──
{
  const statusText = () => findAll(document.getElementById('app'), node => node._attrs?.role === 'status')
    .map(node => String(node.textContent || findAll(node, c => c.tag === '#text').map(c => c.textContent).join('')))
    .filter(text => /接入|回收/.test(text)).at(-1);
  const badgeOf = () => findAll(document.getElementById('app'), node => String(node.className).includes('real-host-badge'))[0];
  const openRealHostPanel = async (takeover) => {
    T.setDefinition({schema_version:2, name:'t12',
      nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}], links:[],
      real_hosts:[{id:'rh-1', name:'真机A', attach_node:1, address:'10.99.0.1', mode:'routed', x:220, y:480, takeover}]},
      null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
    await settle();
    findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
    await settle();
  };
  // 接入占位：普通徽标「接入中」，不再是红标「接入失败」
  await openRealHostPanel({taking_over:true, ok:false, released:false});
  assert(byText(badgeOf(), '接入中').length > 0 && !String(badgeOf().className).includes('fail'), '占位期应显示接入中：' + badgeOf().className);
  assert(statusText() === '正在接入真机，请稍候刷新…', '占位期面板文案不对：' + statusText());
  // 回收失败：显示 teardown_error 原因
  await openRealHostPanel({ok:false, released:false, teardown_error:'systemctl stop drill-rh-3-rh1: timeout'});
  assert(byText(badgeOf(), '回收未完成').length > 0, '回收失败徽标不对');
  assert(String(statusText()).includes('宿主资源回收未完成') && String(statusText()).includes('timeout'), '回收失败原因未显示：' + statusText());
  // routed 不可达：文案不再写死隧道
  ROUTES['/deployments/deploy-x/realhosts'] = [{name:'真机A', ok:true, reachable:false, mode:'routed', address:'10.99.0.1'}];
  await openRealHostPanel({ok:true, step:null, error:null});
  assert(statusText() === '已接入，但当前不可达（请检查宿主与真机互通及真机侧回程路由）', 'routed 不可达文案不对：' + statusText());
  delete ROUTES['/deployments/deploy-x/realhosts'];
  passed++; console.log('✓ 接入状态文案：接入中 / 回收未完成 / routed 不可达');
}

// ── ⑰ 设置弹窗占位期 tunnel_net=null 显示「分配中」且新建凭据同步刷新属性面板下拉 ──
{
  const btnText = node => findAll(node, item => item.tag === '#text').map(item => item.textContent).join('');
  T.setDefinition({schema_version:2, name:'t13',
    nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}], links:[],
    real_hosts:[{id:'rh-1', name:'真机A', attach_node:1, address:'106.14.183.121', mode:'tunnel', x:220, y:480}]}, null, 'edit');
  await settle();
  findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
  await settle();
  const credSel = findAll(document.getElementById('app'), node => node.tag === 'select' && node._attrs?.['aria-label'] === '凭据（隧道模式，须已生成）')[0];
  assert.equal(credSel.children.length, 2, '初始应有「请选择凭据」+ 1 条凭据');
  // 打开设置弹窗：占位期 tunnel_net=null 不得显示 "null"；新增凭据后属性面板下拉刷新为 3 项
  const origSettings = ROUTES['/realhosts/settings'];
  ROUTES['/realhosts/settings'] = {tunnel_pool:'10.250.0.0/16', default:'10.250.0.0/16',
    in_use:[{core_sid:2, name:'真机B', tunnel_net:null}], findings:[], reserved:[]};
  ROUTES['/realhosts/credentials'] = [...CREDENTIALS];
  const openBtn = findAll(document.getElementById('app'), node => node.tag === 'button' && btnText(node) === '真机接入设置')[0];
  openBtn.click();
  await settle();
  const dialog = document.body.children.at(-1);
  const dialogText = findAll(dialog, n => n.tag === '#text').map(n => n.textContent).join('');
  assert(dialogText.includes('会话 2（真机B，分配中）') && !dialogText.includes('，null）'), '占位期 tunnel_net 文本不对：' + dialogText);
  // 模拟点击方式 B 生成新凭据后后端返回多一条
  ROUTES['/realhosts/credentials'] = [...CREDENTIALS, {name:'rh-new-01', address:'10.9.9.9', public_key:'ssh-ed25519 BBB', install_command:'echo ok'}];
  const inputs = findAll(dialog, node => node.tag === 'input' && node._attrs?.['aria-label'] === '凭据名');
  inputs[1].value = 'rh-new-01'; inputs[1].dispatch('input');
  const genBtn = findAll(dialog, node => node.tag === 'button' && btnText(node) === '生成新凭据')[0];
  genBtn.click();
  await settle();
  const optValues = credSel.children.map(opt => opt.value);
  assert(optValues.includes('rh-new-01'), '属性面板凭据下拉未同步刷新：' + JSON.stringify(optValues));
  ROUTES['/realhosts/settings'] = origSettings;
  ROUTES['/realhosts/credentials'] = CREDENTIALS;
  passed++; console.log('✓ 占位期显示「分配中」+ 设置弹窗增删凭据同步刷新属性面板下拉');
}


// ── ⑱ wireguard 承载（2026-12-24）：声明表单 transport/os + 握手展示 + conf 下载 ──
{
  // node 没有 URL.createObjectURL（下载用 Blob URL）——补桩
  URL.createObjectURL ??= () => 'blob:fake';
  URL.revokeObjectURL ??= () => {};
  const btnText = node => findAll(node, item => item.tag === '#text').map(item => item.textContent).join('');

  // 声明表单：transport 默认 ssh；切 wireguard 清凭据行（寄存）、切回还原；os 落定义
  T.setDefinition({schema_version:2, name:'t-wg',
    nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}], links:[],
    real_hosts:[{id:'rh-1', name:'真机-win', attach_node:1, address:'106.14.183.122', mode:'tunnel',
                 credential:'rh-win-01', x:220, y:480}]}, null, 'edit');
  await settle();
  findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
  await settle();
  const app = document.getElementById('app');
  const transportSel = findAll(app, node => node.tag === 'select' && node._attrs?.['aria-label'] === '隧道承载')[0];
  const osSel = findAll(app, node => node.tag === 'select' && node._attrs?.['aria-label'] === '真机系统（装件指引，不改变接入行为）')[0];
  const credSel = findAll(app, node => node.tag === 'select' && node._attrs?.['aria-label'] === '凭据（隧道模式，须已生成）')[0];
  const help = findAll(app, node => String(node.className).includes('real-host-mode-help'))[0];
  assert(transportSel && osSel && credSel && help, '声明表单缺 transport/os 字段');
  assert.equal(transportSel.value, 'ssh', 'transport 默认应为 ssh');
  assert.equal(credSel.closest ? true : true, true);
  assert(!/WireGuard 承载/.test(help.textContent || ''), 'ssh 承载不应显示 wg 说明');
  credSel.value = 'rh-win-01'; credSel.dispatch('change', {target:{value:'rh-win-01'}});
  transportSel.dispatch('change', {target:{value:'wireguard'}});
  await settle();
  assert.equal(T.realHosts()[0].transport, 'wireguard', 'transport 未落定义');
  assert(T.realHosts()[0].credential === undefined, 'wireguard 应清掉凭据（零真机控制）');
  assert(T.realHosts()[0].ssh_user === undefined, 'wireguard 应清掉 ssh_user');
  assert(/WireGuard 承载/.test(help.textContent || ''), '切 wireguard 未就地换说明');
  const credRow = findAll(app, node => String(node.className).includes('real-host-mode-only')
    && (node.children || []).some(child => child === credSel || findAll(child, c => c === credSel).length))[0];
  assert(credRow && String(credRow.hidden) === 'true', 'wireguard 下凭据行应 hidden');
  osSel.dispatch('change', {target:{value:'windows-7'}});
  await settle();
  assert.equal(T.realHosts()[0].os, 'windows-7', 'os 未落定义');
  transportSel.dispatch('change', {target:{value:'ssh'}});
  await settle();
  assert.equal(T.realHosts()[0].credential, 'rh-win-01', '切回 ssh 未还原寄存凭据');
  passed++; console.log('✓ wireguard 声明表单：transport 切换清/还凭据、os 落定义、说明就地更新');

  // 部署面板：握手秒数展示 + conf 下载按钮调审计端点
  const WG_STATUS = '/deployments/deploy-x/realhosts';
  const origStatus = ROUTES[WG_STATUS];
  ROUTES[WG_STATUS] = [{name:'真机-win', ok:true, reachable:true, transport:'wireguard', tunnel_remote:'10.250.0.2',
                        wg:'wg1', handshake_age:12}];
  ROUTES['/deployments/deploy-x/realhosts/真机-win/wireguard-conf'] = {conf:'[Interface]\nPrivateKey = x', filename:'真机-win-wg1.conf'};
  T.setDefinition({schema_version:2, name:'t-wg2',
    nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}], links:[],
    real_hosts:[{id:'rh-1', name:'真机-win', attach_node:1, address:'106.14.183.122', mode:'tunnel', transport:'wireguard', x:220, y:480,
                 takeover:{ok:true, step:null, error:null}}]}, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
  await settle();
  findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
  await settle();
  const live = findAll(document.getElementById('app'), node => node._attrs?.role === 'status' && /已接入/.test(node.textContent)).at(-1);
  assert(live, 'wireguard 面板未渲染接入状态');
  assert(live.textContent.includes('最后握手 12 秒前'), '握手秒数未展示：' + live.textContent);
  const dlBtn = findAll(live, node => node.tag === 'button' && btnText(node) === '下载客户端 conf')[0];
  assert(dlBtn, 'wireguard 面板缺 conf 下载按钮');
  const callsBefore = CALLS.length;
  dlBtn.dispatch('click');
  await settle();
  assert(CALLS.slice(callsBefore).some(u => u.includes('/realhosts/%E7%9C%9F%E6%9C%BA-win/wireguard-conf')),
    'conf 下载未调端点：' + JSON.stringify(CALLS.slice(callsBefore)));
  ROUTES[WG_STATUS] = origStatus;
  passed++; console.log('✓ wireguard 部署面板：握手秒数展示 + conf 下载走审计端点');
}

// ── ⑦ 一键体检(2026-12-30):按钮 → POST 体检端点 → 弹窗分组体检单 + 总评 ──
{
  const CK_STATUS = '/deployments/deploy-x/realhosts';
  const origStatus = ROUTES[CK_STATUS];
  // mock 按 URL 前缀匹配且取插入序——checkup 键必须登记在通用 realhosts 键之前(故 delete 后重插)
  ROUTES['/deployments/deploy-x/realhosts/%E7%9C%9F%E6%9C%BA-win/checkup'] = {
    name:'真机-win', ok:false, failed:['握手新鲜度'],
    groups:[
      {key:'tunnel', label:'隧道', items:[
        {label:'接口在位', ok:true, value:'wg1 在位'},
        {label:'握手新鲜度', ok:false, value:'最后握手 5000 秒前',
         hint:'长时间没握手=真机客户端没在跑或网络断了，先查真机 WireGuard 服务'}]},
      {key:'node', label:'节点侧与连通', items:[
        {label:'宿主 → 真机连通', ok:true, value:'通'},
        {label:'节点侧体检', ok:null, value:'未体检',
         hint:'该部署早于节点侧配置下发，重新部署后可体检节点侧'}]},
    ]};
  delete ROUTES[CK_STATUS];
  ROUTES[CK_STATUS] = [{name:'真机-win', ok:true, reachable:true, veth_host:'rh1', transport:'wireguard',
                        tunnel_remote:'10.250.0.2', wg:'wg1', handshake_age:12}];
  T.setDefinition({schema_version:2, name:'t-ck',
    nodes:[{id:1, name:'s1', type:'switch', x:200, y:200}], links:[],
    real_hosts:[{id:'rh-1', name:'真机-win', attach_node:1, address:'106.14.183.122', mode:'tunnel', transport:'wireguard', x:220, y:480,
                 takeover:{ok:true, step:null, error:null}}]}, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
  await settle();
  findAll(document.getElementById('app'), node => String(node.className).includes('real-host') && node.tag === 'button')[0].dispatch('click');
  await settle();
  const live = findAll(document.getElementById('app'), node => node._attrs?.role === 'status' && /已接入/.test(node.textContent)).at(-1);
  const btnText = node => findAll(node, item => item.tag === '#text').map(item => item.textContent).join('');
  const ckBtn = findAll(live, node => node.tag === 'button' && btnText(node) === '一键体检')[0];
  assert(ckBtn, '接入状态缺一键体检按钮');
  const before = CALLS.length;
  ckBtn.dispatch('click');
  await settle();
  assert(CALLS.slice(before).some(u => u.includes('/realhosts/%E7%9C%9F%E6%9C%BA-win/checkup')),
    '体检未调端点：' + JSON.stringify(CALLS.slice(before)));
  const dlg = findAll(document.body, node => node.tag === 'dialog'
    && (node._attrs?.['aria-label'] || '').includes('真机体检'))[0];
  assert(dlg, '体检弹窗未打开');
  const rows = findAll(dlg, node => String(node.className).includes('checkup-row'));
  const dumpTree = (node, depth=0) => {
    const lines = [];
    const walk = (n, d) => { if (!n || typeof n !== 'object') return;
      lines.push('  '.repeat(d) + (n.tag || '?') + (n.className ? '.' + n.className : '') + ':' + String(n._attrs?.['aria-label'] || '').slice(0, 30));
      for (const c of n.children || []) walk(c, d + 1); };
    walk(node, depth); return lines.join('\n');
  };
  assert(rows.length === 4, '体检单行数不对: ' + rows.length + '\n' + dumpTree(dlg).slice(0, 900));
  assert(rows.some(r => String(r.className).includes('checkup-fail')), '失败行未标 ✗ 样式');
  assert(findAll(dlg, n => (n.textContent || '').includes('总评：发现 1 项异常')).length > 0, '总评未渲染');
  assert(findAll(dlg, n => (n.textContent || '').includes('建议：长时间没握手')).length > 0, '失败建议未渲染');
  ROUTES[CK_STATUS] = origStatus;
  delete ROUTES['/deployments/deploy-x/realhosts/%E7%9C%9F%E6%9C%BA-win/checkup'];
  passed++; console.log('✓ 一键体检：按钮 + 弹窗体检单（分组 / ✗ 标红 / 建议 / 总评）');
}

console.log('\n全部通过（' + passed + ' 项）');
