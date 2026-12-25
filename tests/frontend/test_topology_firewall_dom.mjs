/* mock-DOM 整页测试：topology-manager.js 防火墙节点 P1（防火墙节点设计-20261224 §3.3）
   覆盖：① 构件建节点（firewall 标记落定义 + nodeKind 防火墙 + 面板只留防火墙相关项）
        ② 定义态提示 ③ RUNTIME 规则弹窗（表格渲染 / 编辑 PATCH / 撤除 DELETE / 下发 POST）
        ④ 端口非法本地拦截
   抓的是 new Function 查不出的运行时错 */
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
globalThis.confirm = () => true;
globalThis.navigator = {clipboard: {writeText: async () => {}}};
globalThis.requestAnimationFrame = fn => fn();
globalThis.setInterval = () => 0;   // 面板轮询不真实起定时器（进程退出不被挂起）

const CALLS = [];
const BODIES = [];
globalThis.fetch = async (url, init={}) => {
  const method = init.method || 'GET';
  CALLS.push(method + ' ' + url);
  BODIES.push({method, url, body: init.body ? JSON.parse(init.body) : null});
  if (method === 'POST' && url.endsWith('/firewall/export')) return {ok:true, json: async () => ({ok:true, data:{rules:2, deployment_id:'deploy-x', topology_revision:3, topology_saved:true}})};
  if (method === 'POST' && url.includes('/firewall')) return {ok:true, json: async () => ({ok:true, data:{seq:7, mark:'drill:3:7', rules:[]}})};
  if (method === 'PATCH' && url.includes('/firewall')) return {ok:true, json: async () => ({ok:true, data:{seq:1, mark:'drill:3:1', rules:[]}})};
  if (method === 'DELETE' && url.includes('/firewall')) return {ok:true, json: async () => ({ok:true, data:{removed:1, seq:1}})};
  const key = Object.keys(ROUTES).find(route => url.startsWith(route));
  return {ok:true, json: async () => (key ? {ok:true, data:ROUTES[key]} : {ok:true, data:{}})};
};

const ROUTES = {
  '/topology-workspace?summary=true': {topologies:[], deployments:[], sessions:[], native_models:{}},
  '/topology-workspace': {topologies:[], deployments:[], sessions:[], native_models:{}},
  '/instances/available-services': [], '/validation/action-mappings': {items:[]},
  '/instances': [], '/image-services': {services:[]}, '/native-services': {},
  '/realhosts/settings': {tunnel_pool:'10.250.0.0/16', default:'10.250.0.0/16', in_use:[], findings:[]},
  '/api/sessions/3/nodes/5/firewall': {rules:[
    {direction:'forward', action:'log', proto:'tcp', port:8080, seq:1, mark:'drill:3:1', src:'10.0.22.0/24'},
    {direction:'forward', action:'block', proto:'tcp', port:8080, seq:1, mark:'drill:3:1', src:'10.0.22.0/24'},
    {direction:'forward', action:'block', proto:'udp', port:8080, seq:1, mark:'drill:3:1', src:'10.0.22.0/24'},
    {direction:'in', action:'allow', proto:'udp', port:53, seq:2, mark:'drill:3:2'},
  ], next_seq:3},
};

import vm from 'vm';
const managerSrc = readFileSync('/opt/core-http-bridge/static/topology-manager.js', 'utf-8');
if (!managerSrc.trimEnd().endsWith('})();')) throw Error('topology-manager.js 尾部结构变化');
const hooked = managerSrc.trimEnd().slice(0, -'})();'.length) +
  'window.__test={setDefinition,canvasNodes,addNative,nodeKind,firewallPanel,firewallRulesDialog,ruleFormDialog,allNodes,refresh};})();';
const bundle = ['platform-ui.js', 'native-services.js', 'network-activity.js', 'topology-addressing.js']
  .map(file => readFileSync('/opt/core-http-bridge/static/' + file, 'utf-8')).join('\n;\n') + '\n;\n' + hooked;
vm.runInThisContext(bundle, {filename: 'topologies.bundle.js'});
const T = globalThis.__test;
if (!T?.setDefinition) throw Error('测试钩子未暴露');

const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(resolve => setTimeout(resolve, 0)); };
const findAll = (root, predicate, found=[]) => {
  if (!root || typeof root !== 'object') return found;
  if (Array.isArray(root)) { for (const item of root) findAll(item, predicate, found); return found; }
  if (predicate(root)) found.push(root);
  for (const child of root.children || []) findAll(child, predicate, found);
  return found;
};
const byText = (root, text) => findAll(root, node => typeof node.textContent === 'string' && node.textContent.includes(text));
let passed = 0;

// ── ① 构件建节点:firewall 标记落定义 + nodeKind「防火墙」+ 画布类型标 ──
const FW_FIELDS = {type:'default', model:'router', services:['IPForward'], firewall:true};
T.setDefinition({schema_version:2, name:'t-fw', nodes:[], links:[]}, null, 'edit');
T.addNative('防火墙', FW_FIELDS);
const node = T.allNodes()[0];
assert(node.firewall === true && node.model === 'router', '构件字段未落定义: ' + JSON.stringify(node));
assert(T.nodeKind(node) === '防火墙', 'nodeKind 应为防火墙: ' + T.nodeKind(node));
await settle();
const app = document.getElementById('app');
assert(byText(app, '防火墙').length > 0, '画布/面板未出现防火墙字样');
assert(byText(app, '防火墙节点:启动会话后在此可视化封禁/开放端口').length > 0, '定义态提示缺失');
assert(byText(app, '节点型号').length === 0, '防火墙节点不应出现节点型号下拉');
assert(byText(app, '原生节点设置').length === 0, '防火墙节点不应出现原生节点设置');
assert(byText(app, 'CORE 原生服务').length === 0, '防火墙节点不应出现通用服务编辑区');
assert(byText(app, '序列执行节点').length === 0, '防火墙节点不应出现序列验证组');
assert(byText(app, '底层为 netns 路由器形态').length === 0, '防火墙节点不应出现形态说明组');
passed++; console.log('✓ 构件建节点:firewall 标记 + nodeKind + 定义态提示');

// ── ② live 未运行提示(state 2) ──
const DEFINITION = {schema_version:2, name:'t-fw',
  nodes:[{id:5, name:'防火墙 5', type:'default', model:'router', services:['IPForward'], firewall:true, x:200, y:200}],
  links:[]};
ROUTES['/topology-workspace?summary=true'] = {topologies:[], deployments:[],
  sessions:[{id:3, state:2, identity:'id-3', drill_id:'d-x'}], native_models:{}};
T.setDefinition(DEFINITION, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
await settle();
assert(byText(document.getElementById('app'), '会话启动后可在此可视化封禁/开放端口').length > 0, 'live 未运行提示缺失');
passed++; console.log('✓ live 未运行提示');

// ── ③ RUNTIME(state 4):面板入口 + 规则弹窗(表格+增加规则按钮) + 增/改独立弹窗 ──
const byLabel = (root, text) => findAll(root, n => n.tag === 'button'
  && (n.textContent === text || (n.children || []).some(c => c.textContent === text)));
const dialogByTitle = title => findAll(document.body, n => n.tag === 'dialog'
  && (n._attrs?.['aria-label'] || '').includes(title))[0];
ROUTES['/topology-workspace?summary=true'] = {topologies:[], deployments:[],
  sessions:[{id:3, state:4, identity:'id-3', drill_id:'d-x'}], native_models:{}};
await T.refresh(false);   // 让 contextSession() 能匹配到 state=4 的会话(data 缓存来自 summary)
T.setDefinition(DEFINITION, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
await settle();
const panel = byText(document.getElementById('app'), '防火墙规则').at(-1);
assert(panel, 'RUNTIME 面板未渲染');
const opener = byLabel(app, '规则配置…')[0];
assert(opener, '规则配置入口按钮缺失');
opener.dispatch('click');
await settle();
const dialog = dialogByTitle('防火墙规则');
assert(dialog, '规则弹窗未打开');
assert(byText(dialog, '8080').length > 0 && byText(dialog, '封禁').length > 0, '弹窗规则表未渲染出规则');
assert(byText(dialog, '暂无平台下发的规则').length === 0, '有规则却显示空态');
assert(byLabel(dialog, '撤除').length === 2, '同 seq 的 LOG 伴生应合并为一行: ' + byLabel(dialog, '撤除').length);
assert(byText(dialog, '·日志').length > 0, '伴生日志未并入动作格');
const addBtn = byLabel(dialog, '增加规则')[0];
assert(addBtn, '表格上方增加规则按钮缺失');
const exportBtn = byLabel(dialog, '导出为基线')[0];
assert(exportBtn, '导出为基线按钮缺失');
// 增:点「增加规则」→ 独立弹窗表单 → 下发 → POST
addBtn.dispatch('click');
await settle();
const addDialog = dialogByTitle('增加规则');
assert(addDialog && addDialog !== dialog, '增加规则应开独立弹窗');
const portField = findAll(addDialog, n => n._attrs?.['aria-label'] === '端口（留空=不限）')[0];
assert(portField, '增加弹窗缺端口输入');
assert(findAll(addDialog, n => n._attrs?.['aria-label'] === '源地址/IP 或网段（可选）').length > 0, '源地址输入缺失');
assert(findAll(addDialog, n => n._attrs?.['aria-label'] === '记日志').length > 0, '记日志控件缺失');
const callsBefore = CALLS.length;
portField.value = '8080';
byLabel(addDialog, '下发规则')[0].dispatch('click');
await settle();
assert(CALLS.slice(callsBefore).some(c => c.startsWith('POST ') && c.includes('/firewall') && !c.endsWith('/export')), '下发未调端点');
// 改:表格行「编辑」→ 独立弹窗(回填含源地址/日志) → 保存 → PATCH(序号不变)
byLabel(dialog, '编辑')[0].dispatch('click');
await settle();
const editDialog = dialogByTitle('修改规则');
assert(editDialog, '修改规则应开独立弹窗');
const ePort = findAll(editDialog, n => n._attrs?.['aria-label'] === '端口（留空=不限）')[0];
assert(ePort && ePort.value === '8080', '编辑未回填端口');
const eSrc = findAll(editDialog, n => n._attrs?.['aria-label'] === '源地址/IP 或网段（可选）')[0];
assert(eSrc && eSrc.value === '10.0.22.0/24', '编辑未回填源地址');
const eProto = findAll(editDialog, n => n._attrs?.['aria-label'] === '协议')[0];
assert(eProto && eProto.value === 'any', 'any 展开行编辑应预填任意协议(否则保存丢 udp 半条): ' + eProto?.value);
ePort.value = '9999';
const bodiesBefore = BODIES.length;
byLabel(editDialog, '保存修改')[0].dispatch('click');
await settle();
assert(CALLS.some(c => c.startsWith('PATCH ') && c.includes('/firewall')), '修改未调 PATCH 端点');
const patchBody = BODIES.slice(bodiesBefore).find(b => b.method === 'PATCH')?.body;
assert(patchBody && patchBody.src === '10.0.22.0/24' && patchBody.log === true && patchBody.proto === 'any', 'PATCH 载荷缺 src/log/proto: ' + JSON.stringify(patchBody));
// 撤:表格行「撤除」→ DELETE;导出:POST /export
byLabel(dialog, '撤除')[0].dispatch('click');
await settle();
assert(CALLS.some(c => c.startsWith('DELETE ') && c.includes('/firewall')), '撤除未调端点');
exportBtn.dispatch('click');
await settle();
assert(CALLS.some(c => c.endsWith('/firewall/export')), '导出未调端点');
assert(POOL.some(t => typeof t === 'string' && t.includes('已固化 2 条基线规则')), '导出成功提示缺失');
passed++; console.log('✓ RUNTIME 弹窗:表格合并(日志/proto) + 增改撤 + 导出为基线');

// ── ③b 定义态固化提示 ──
T.setDefinition({schema_version:2, name:'t-fw2',
  nodes:[{id:6, name:'防火墙 6', type:'default', model:'router', services:['IPForward'], firewall:true, x:200, y:200,
    firewall_rules:[{seq:1, action:'block', direction:'forward', proto:'tcp', port:8080}, {seq:2, action:'allow', direction:'in', proto:'udp', port:53}]}],
  links:[]}, null, 'edit');
await settle();
assert(byText(document.getElementById('app'), '已固化 2 条基线规则').length > 0, '定义态固化提示缺失');
passed++; console.log('✓ 定义态:已固化基线提示');

// ── ④ 直接调 ruleFormDialog:端口非法本地拦截(不发光) ──
const popup = T.ruleFormDialog({id:5, name:'防火墙 5'}, {id:3}, null, () => {});
await settle();
const badPort = findAll(popup.dialog, n => n._attrs?.['aria-label'] === '端口（留空=不限）')[0];
badPort.value = '0'; badPort.dispatch('input', {target:{value:'0'}});
const before = CALLS.length;
byLabel(popup.dialog, '下发规则')[0].dispatch('click');
await settle();
assert(CALLS.length === before, '端口非法不得发请求');
assert(byText(popup.dialog, '端口须为 1-65535').length > 0, '端口校验提示缺失');
// 端口留空 = 不限端口:POST 载荷不带 port 键
badPort.value = '';
const bodiesBefore4 = BODIES.length;
byLabel(popup.dialog, '下发规则')[0].dispatch('click');
await settle();
const postBody4 = BODIES.slice(bodiesBefore4).find(b => b.method === 'POST' && b.url.includes('/firewall') && !b.url.endsWith('/export'))?.body;
assert(postBody4 && !('port' in postBody4), '端口留空载荷不应带 port: ' + JSON.stringify(postBody4));
popup.finish();
passed++; console.log('✓ 端口校验:非法拦截 + 留空=不限端口');

console.log('\n全部通过（' + passed + ' 项）');
