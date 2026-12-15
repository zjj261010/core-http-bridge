/* mock-DOM 整页测试：topology-manager.js 交互闭环（停止即回编辑 + 列表就地操作 + 删除联动弹窗 + 历史面板修复）。
   覆盖：
   ① 运行态「停止运行」调 session delete 后直接回到可编辑画布（关联已保存配置 & 未保存裸会话）
   ② 列表卡片直接支持就地「停止运行」与未保存会话「停止并移除」，不离开列表页
   ③ 列表与编辑页共用「删除拓扑」联动弹窗：默认勾选停会话与清历史，取消勾选按实传参
   ④ 历史卡片按 topology_id 整组清空（不打地鼠），无 topology_id 时单删
   ⑤ 历史折叠面板单条「删除历史」不再报 show is not defined 且就地刷新；单拓扑清空只传本 topology_id
   ⑥ 列表总历史全局清空 / 删除弹窗取消勾选按实传参
   ⑦ 列表卡片布局固化：固定列宽 + 三段固定分区 + 长名省略，三种卡片同构 */
import {readFileSync} from 'fs';
import assert from 'assert';
import vm from 'vm';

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
    tag, children: [], textContent: '', className: '', value: '', checked: false,
    disabled: false, title: '', hidden: false,
    dataset: {}, style: {}, isConnected: true, open: false, namespaceURI: 'http://www.w3.org/2000/svg',
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    _attrs: {}, setAttribute(k, v){node._attrs[k] = String(v);}, getAttribute(k){return node._attrs[k] ?? null;}, removeAttribute(k){delete node._attrs[k];},
    append(...k){node.children.push(...k.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));},
    replaceChildren(...k){node.children = k.flat(Infinity).filter(Boolean);},
    hasChildNodes(){return node.children.length > 0;},
    addEventListener(type, fn){ (node._listeners ??= {})[type] ??= []; node._listeners[type].push(fn); },
    removeEventListener(){},
    dispatch(type, event={}){ event.currentTarget ??= node; event.target ??= node; for(const fn of (node._listeners?.[type]||[]).slice()) fn(event); },
    remove(){ const idx = document.body.children.indexOf(node); if (idx >= 0) document.body.children.splice(idx, 1); node.isConnected = false; },
    focus(){}, click(){node.dispatch('click');},
    close(){ node.open = false; node.dispatch('close'); },
    showModal(){ node.open = true; },
    querySelector(sel){
      const match = n => {
        if (!n || typeof n !== 'object') return null;
        if (sel === 'input' && n.tag === 'input') return n;
        for (const c of n.children || []) { const hit = match(c); if (hit) return hit; }
        return null;
      };
      return match(node);
    },
    querySelectorAll(){return [];},
  });
  node.__isFakeEl = true;
  return new Proxy(node, {
    set(obj, prop, val){ if(prop==='textContent' && typeof val==='string') POOL.push(val); obj[prop]=val; return true; },
  });
};

const els = {};
globalThis.document = {
  getElementById: id => (els[id] ??= fakeEl('div#' + id)),
  querySelector: () => null, querySelectorAll: () => [],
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
globalThis.sessionStorage = {getItem(){return null;}, setItem(){}, removeItem(){}};
globalThis.confirm = () => true;
globalThis.navigator = {clipboard: {writeText: async () => {}}};
globalThis.requestAnimationFrame = fn => fn();

const settle = async () => { for (let i = 0; i < 14; i++) await new Promise(r => setTimeout(r, 0)); };
const textOf = node => {
  if (!node || typeof node !== 'object') return '';
  if (node.tag === '#text') return node.textContent || '';
  return (node.textContent || '') + (node.children || []).map(textOf).join('');
};
const findAll = (root, pred, out = []) => {
  if (!root || typeof root !== 'object') return out;
  if (pred(root)) out.push(root);
  for (const c of root.children || []) findAll(c, pred, out);
  return out;
};
const findBtn = (root, exact) => findAll(root, n => n.tag === 'button' && textOf(n) === exact)[0];
const dialogs = () => document.body.children.filter(n => n.tag === 'dialog' && n.open);

// 动态状态桩
let WORKSPACE = null;
let HISTORY_ITEMS = [];
const CALLS = [];

function resetState() {
  CALLS.length = 0;
  POOL.length = 0;
  WORKSPACE = {
    topologies: [
      {
        topology_id: 'topo-1', name: '演练拓扑A', revision: 2, updated_at: '2026-12-14T10:00:00Z',
        definition: {schema_version:2, name:'演练拓扑A', nodes:[{id:1, name:'s1', type:'switch', x:100, y:100}], links:[], wlans:[]},
      },
    ],
    deployments: [
      {deployment_id:'dep-live-1', topology_id:'topo-1', core_sid:1, drill_id:'d-live-1', live:true, current_state:4, current_status:'运行中', status:'running', created_at:'2026-12-14 10:01:00', node_count:1},
      {deployment_id:'dep-raw-2', topology_id:null, core_sid:2, drill_id:'d-live-2', live:true, current_state:4, current_status:'运行中', status:'running', topology_name:'临时裸会话', created_at:'2026-12-14 10:02:00', node_count:1},
      {deployment_id:'dep-arch-1', topology_id:'topo-deleted', core_sid:9, drill_id:'d-old-1', live:false, current_state:null, current_status:'历史记录', status:'closed', topology_name:'已删旧拓扑', created_at:'2026-12-13 09:00:00', node_count:2},
      {deployment_id:'dep-orphan', topology_id:null, core_sid:10, drill_id:'d-old-2', live:false, current_state:null, current_status:'历史记录', status:'closed', topology_name:'无主历史', created_at:'2026-12-12 08:00:00', node_count:1},
    ],
    sessions: [
      {id:1, identity:'id-1', state:4, drill_id:'d-live-1', nodes:1},
      {id:2, identity:'id-2', state:4, drill_id:'d-live-2', nodes:1},
    ],
    history_counts: {'topo-1': 3, 'topo-deleted': 4},
    native_models: {},
    updated_at: '2026-12-14T10:05:00Z',
  };
  HISTORY_ITEMS = [
    {deployment_id:'dep-h1', topology_id:'topo-1', drill_id:'d-h1', live:false, status:'closed', current_status:'历史记录', topology_name:'演练拓扑A', created_at:'2026-12-14 08:00:00', node_count:1},
    {deployment_id:'dep-h2', topology_id:'topo-1', drill_id:'d-h2', live:false, status:'closed', current_status:'历史记录', topology_name:'演练拓扑A', created_at:'2026-12-14 07:00:00', node_count:1},
  ];
}
resetState();

globalThis.fetch = async (url, opts = {}) => {
  const method = opts.method || 'GET';
  const body = opts.body ? JSON.parse(opts.body) : undefined;
  CALLS.push({method, url, body});
  const ok = data => ({ok:true, status:200, json: async () => ({ok:true, data})});

  if (url.startsWith('/topology-workspace?')) return ok(structuredClone(WORKSPACE));
  if (url === '/instances') return ok([]);
  if (url === '/realhosts/settings') return ok({tunnel_pool:'10.250.0.0/16', default:'10.250.0.0/16', reserved:[], findings:[], in_use:[]});
  if (url.startsWith('/topology-workspace/sessions/1?')) {
    return ok({schema_version:2, name:'演练拓扑A', nodes:[{id:1, name:'s1', type:'switch', x:100, y:100}], links:[], wlans:[]});
  }
  if (url.startsWith('/topology-workspace/sessions/2?')) {
    return ok({schema_version:2, name:'临时裸会话', nodes:[{id:1, name:'h1', type:'default', x:100, y:100}], links:[], wlans:[],
      real_hosts:[{id:'rh-1', name:'真机1', attach_node:1, address:'10.99.0.1', mode:'routed', takeover:{ok:true}}]});
  }
  if (url === '/topology-workspace/sessions/1/delete' && method === 'POST') {
    WORKSPACE.sessions = WORKSPACE.sessions.filter(s => s.id !== 1);
    WORKSPACE.deployments = WORKSPACE.deployments.map(d => d.core_sid === 1 ? {...d, live:false, status:'closed'} : d);
    WORKSPACE.history_counts['topo-1'] = (WORKSPACE.history_counts['topo-1'] || 0) + 1;
    return ok({result:true});
  }
  if (url === '/topology-workspace/sessions/2/delete' && method === 'POST') {
    WORKSPACE.sessions = WORKSPACE.sessions.filter(s => s.id !== 2);
    WORKSPACE.deployments = WORKSPACE.deployments.map(d => d.core_sid === 2 ? {...d, live:false, status:'closed'} : d);
    return ok({result:true});
  }
  if (url.startsWith('/topologies/topo-1') && method === 'DELETE') {
    WORKSPACE.topologies = WORKSPACE.topologies.filter(t => t.topology_id !== 'topo-1');
    if (url.includes('stop_sessions=true')) {
      WORKSPACE.sessions = WORKSPACE.sessions.filter(s => s.id !== 1);
    }
    if (url.includes('delete_history=true')) {
      WORKSPACE.deployments = WORKSPACE.deployments.filter(d => d.topology_id !== 'topo-1');
      delete WORKSPACE.history_counts['topo-1'];
    }
    return ok({topology_id:'topo-1', stopped_sessions:url.includes('stop_sessions=true') ? [1] : [], removed_history:url.includes('delete_history=true') ? ['dep-h1','dep-h2'] : [], kept_history:[]});
  }
  if (url === '/deployments/prune' && method === 'POST') {
    const tid = body?.topology_id;
    if (tid) {
      HISTORY_ITEMS = HISTORY_ITEMS.filter(h => h.topology_id !== tid);
      WORKSPACE.deployments = WORKSPACE.deployments.filter(d => d.topology_id !== tid);
      delete WORKSPACE.history_counts[tid];
    } else {
      HISTORY_ITEMS = [];
      WORKSPACE.deployments = WORKSPACE.deployments.filter(d => d.live);
    }
    return ok({removed:['dep-1','dep-2'], kept:0, kept_ids:[]});
  }
  if (url.startsWith('/deployments/') && method === 'DELETE') {
    const id = decodeURIComponent(url.slice('/deployments/'.length));
    HISTORY_ITEMS = HISTORY_ITEMS.filter(h => h.deployment_id !== id);
    WORKSPACE.deployments = WORKSPACE.deployments.filter(d => d.deployment_id !== id);
    return ok({removed:id});
  }
  if (url.startsWith('/deployment-history?')) {
    return ok({items:structuredClone(HISTORY_ITEMS), has_more:false});
  }
  return ok({});
};

globalThis.NativeServices = {readCatalog: async () => [], editor: () => fakeEl('div')};
globalThis.NetworkActivity = {sameLink: () => false, show(){}, editor(){}};
globalThis.TopologyAddressing = {
  ranges: () => [], segmentSubnet: () => null, segmentHosts: () => [],
  free: () => null, cidr: () => '', readdress(){}, assign: () => '', warnings: () => [],
};

const ROOT = '/opt/core-http-bridge';
vm.runInThisContext(readFileSync(ROOT + '/static/platform-ui.js', 'utf8'));
const tmSrc = readFileSync(ROOT + '/static/topology-manager.js', 'utf8');
// 暴露内部状态检查钩子，不改业务行为
const hooked = tmSrc.replace(
  'load().catch(error => P.notice(error.message, true));',
  'globalThis.__T = {view:()=>view, definition:()=>definition, current:()=>current, dirty:()=>dirty, refresh, render}; load().catch(error => P.notice(error.message, true));',
);
vm.runInThisContext(hooked);
await settle();

const app = document.getElementById('app');

// ① 列表卡片就地展示：已保存卡片有「打开配置」「查看运行」「停止运行」「删除」；未保存会话有「停止并移除」；历史卡片显示累计条数
{
  const cards = findAll(app, n => n.tag === 'article' && String(n.className).includes('topology-card'));
  const savedCard = cards.find(c => textOf(c).includes('演练拓扑A'));
  assert(savedCard, '应渲染已保存拓扑卡片');
  assert(textOf(savedCard).includes('3 条历史'), '已保存卡片应显示历史条数：' + textOf(savedCard));
  assert(findBtn(savedCard, '打开配置'), '缺「打开配置」');
  assert(findBtn(savedCard, '查看运行'), '缺「查看运行」');
  assert(findBtn(savedCard, '停止运行'), '已保存运行中卡片应提供就地「停止运行」');
  assert(findBtn(savedCard, '删除'), '已保存卡片应提供就地「删除」');

  const rawCard = cards.find(c => textOf(c).includes('临时裸会话'));
  assert(rawCard && findBtn(rawCard, '停止并移除'), '未保存活动会话卡片应提供「停止并移除」');

  const histCard = cards.find(c => textOf(c).includes('已删旧拓扑'));
  assert(histCard && textOf(histCard).includes('共 4 条运行记录'), '历史卡片应显示累计条数：' + textOf(histCard));
  console.log('✓ ① 列表卡片就地按钮与历史计数渲染完整');
}

// ①b 页头只留高频入口（2026-12-15 定稿）：「导入 / 新建拓扑」平铺，「刷新状态 / 动作映射」收进「更多」菜单，点菜单项后收起
{
  const heading = app.children.find(n => String(n.className).includes('page-heading'));
  const actions = heading.children.find(n => String(n.className) === 'actions');
  const flat = actions.children.filter(n => n.tag === 'button').map(textOf);
  assert.deepStrictEqual(flat, ['导入', '新建拓扑'], '页头平铺按钮应只剩导入与新建拓扑：' + flat);
  const box = actions.children.find(n => n.tag === 'details');
  assert(box && String(box.className).includes('menu'), '低频操作应收进 details.menu');
  const summary = box.children.find(n => n.tag === 'summary');
  assert(textOf(summary) === '更多' && summary._attrs?.['aria-haspopup'] === 'menu', '菜单触发器应为「更多」并声明 aria-haspopup');
  const items = box.children.find(n => String(n.className).includes('menu-list')).children.filter(n => n.tag === 'button');
  assert.deepStrictEqual(items.map(textOf), ['刷新状态', '动作映射'], '菜单项应为刷新状态与动作映射');
  box.open = true;
  items[1].click();            // 动作映射：执行前先收起菜单
  await settle();
  assert(box.open === false, '点击菜单项后应收起菜单');
  const css = readFileSync(ROOT + '/static/workbench.css', 'utf8');
  assert(/details\.menu > summary \{ list-style: none;/.test(css) && /\.menu-list \{ position: absolute; right: 0;/.test(css), '「更多」菜单样式契约缺失');
  console.log('✓ ①b 页头低频操作收进「更多」菜单');
}

// ② 运行态点「停止运行」→ 一步停止并直接回到编辑画布（含关联配置）
{
  const cards = findAll(app, n => n.tag === 'article');
  const savedCard = cards.find(c => textOf(c).includes('演练拓扑A'));
  findBtn(savedCard, '查看运行').click();
  await settle();
  assert.strictEqual(__T.view(), 'live');
  assert(findBtn(app, '停止运行'), '运行态应有「停止运行」');
  assert(!findBtn(app, '删除会话'), '运行态不再并列冗余的「删除会话」');

  findBtn(app, '停止运行').click();
  await settle();
  assert(CALLS.some(c => c.method === 'POST' && c.url === '/topology-workspace/sessions/1/delete'), '停止运行应走 session delete');
  assert.strictEqual(__T.view(), 'edit', '停止运行后应直接回到编辑态');
  assert.strictEqual(__T.current()?.topology_id, 'topo-1');
  assert(findBtn(app, '保存') && findBtn(app, '启动'), '回到编辑态后应立即出现保存与启动按钮');
  assert(!findBtn(app, '停止运行'), '回到编辑态后不应再显示停止运行');
  console.log('✓ ② 运行态点「停止运行」直接解锁回到编辑画布（关联已保存拓扑）');
}

// ③ 折叠面板单条「删除历史」不再报 show is not defined，且就地刷新；「清空本拓扑已结束历史」带 topology_id
{
  const details = findAll(app, n => n.tag === 'details' && String(n.className).includes('topology-history'))[0];
  assert(details, '编辑态应渲染当前拓扑的运行记录面板');
  details.open = true;
  details.dispatch('toggle');
  await settle();
  assert(findBtn(details, '清空本拓扑已结束历史'), '单拓扑面板清空按钮文案应标明本拓扑');
  const delRowBtn = findBtn(details, '删除历史');
  assert(delRowBtn, '展开后应有单条删除历史按钮');
  POOL.length = 0;
  delRowBtn.click();
  await settle();
  assert(!POOL.some(t => t.includes('show is not defined')), '不得再出现 show is not defined 错误：' + POOL.join('|'));
  assert(CALLS.some(c => c.method === 'DELETE' && c.url === '/deployments/dep-h1'), '应删除单条历史 dep-h1');
  assert.strictEqual(HISTORY_ITEMS.length, 1, '删除后剩余 1 条');
  assert(textOf(details).includes('演练拓扑A') && !textOf(details).includes('08:00:00'), '表格应就地刷新移除已删行');

  // 点击单拓扑清空：必须传 {topology_id: 'topo-1'}，不误清全局
  findBtn(details, '清空本拓扑已结束历史').click();
  await settle();
  const scopedPrune = CALLS.find(c => c.method === 'POST' && c.url === '/deployments/prune');
  assert.deepStrictEqual(scopedPrune?.body, {topology_id: 'topo-1'}, '单拓扑清空必须带 topology_id 作用域');
  console.log('✓ ③ 历史折叠面板单删无 show 报错且就地刷新，单拓扑清空只清本拓扑');
}

// ④ 未保存裸会话运行态点「停止运行」→ 转为可编辑草稿且剥离 takeover 运行态
{
  findBtn(app, '返回列表').click();
  await settle();
  const rawCard = findAll(app, n => n.tag === 'article').find(c => textOf(c).includes('临时裸会话'));
  findBtn(rawCard, '查看运行').click();
  await settle();
  assert.strictEqual(__T.view(), 'live');
  findBtn(app, '停止运行').click();
  await settle();
  assert.strictEqual(__T.view(), 'edit', '未保存裸会话停止后应转为编辑态');
  assert.strictEqual(__T.current(), null);
  assert.strictEqual(__T.dirty(), true, '未保存草稿应标记有未保存修改');
  assert.strictEqual(__T.definition().real_hosts?.[0]?.takeover, undefined, '转为编辑态时应剥离 takeover 运行状态');
  console.log('✓ ④ 未保存裸会话停止后自动转为可编辑草稿并剥离运行态');
}

// ⑤ 列表页就地操作：历史卡片按组清空、未保存卡片就地停止、已保存卡片就地「删除」弹窗联动停会话+清历史
{
  resetState();
  // 先清空工作区返回列表
  findBtn(app, '返回列表').click();
  await settle();
  await __T.refresh();
  await settle();

  // 5a. 历史卡片（有 topology_id）→ 一次按组 prune，不打地鼠
  const histCard = findAll(app, n => n.tag === 'article').find(c => textOf(c).includes('已删旧拓扑'));
  findBtn(histCard, '删除历史').click();
  await settle();
  assert(CALLS.some(c => c.method === 'POST' && c.url === '/deployments/prune' && c.body?.topology_id === 'topo-deleted'),
    '有 topology_id 的历史卡片应按组 prune');

  // 5b. 无 topology_id 的历史卡片 → 走单删 DELETE /deployments/{id}
  const orphanCard = findAll(app, n => n.tag === 'article').find(c => textOf(c).includes('无主历史'));
  findBtn(orphanCard, '删除历史').click();
  await settle();
  assert(CALLS.some(c => c.method === 'DELETE' && c.url === '/deployments/dep-orphan'), '无主历史卡片应单删');

  // 5c. 未保存会话卡片就地「停止并移除」→ 不离开列表
  const rawCard = findAll(app, n => n.tag === 'article').find(c => textOf(c).includes('临时裸会话'));
  findBtn(rawCard, '停止并移除').click();
  await settle();
  assert(CALLS.some(c => c.method === 'POST' && c.url === '/topology-workspace/sessions/2/delete'), '未保存会话应就地停止并移除');
  assert.strictEqual(__T.definition(), null, '列表就地停止后应留在列表页');

  // 5d. 已保存运行中卡片直接点「删除」→ 弹联动确认弹窗，默认双勾选，确认一次带 stop_sessions=true&delete_history=true
  const savedCard = findAll(app, n => n.tag === 'article').find(c => textOf(c).includes('演练拓扑A'));
  findBtn(savedCard, '删除').click();
  await settle();
  const dlg = dialogs()[0];
  assert(dlg, '点删除应打开联动确认弹窗');
  const dlgText = textOf(dlg);
  assert(dlgText.includes('关联活动会话') && dlgText.includes('当前已有 3 条'), '弹窗应展示活动会话与历史条数：' + dlgText);
  const checks = findAll(dlg, n => n.tag === 'input' && n._attrs?.type === 'checkbox');
  assert.strictEqual(checks.length, 2, '应有两个联动复选框');
  assert(checks[0].checked && checks[1].checked, '两个联动复选框应默认勾选');
  findBtn(dlg, '确认删除').click();
  await settle();
  const delCall = CALLS.find(c => c.method === 'DELETE' && c.url.startsWith('/topologies/topo-1'));
  assert(delCall && delCall.url.includes('stop_sessions=true') && delCall.url.includes('delete_history=true'),
    '确认删除应同时携带 stop_sessions 与 delete_history：' + delCall?.url);
  assert(!findAll(app, n => n.tag === 'article').some(c => textOf(c).includes('演练拓扑A')),
    '彻底删除后列表不应残留原卡片或历史卡片');
  console.log('✓ ⑤ 列表就地操作与删除联动弹窗全路径通过（无跳页、无历史残影）');
}

// ⑥ 列表页底部「全部运行历史」清空传 {}（全局），编辑页删除弹窗支持取消勾选
{
  resetState();
  await __T.refresh();
  await settle();
  const listHist = findAll(app, n => n.tag === 'details' && String(n.className).includes('topology-history'))[0];
  listHist.open = true;
  listHist.dispatch('toggle');
  await settle();
  assert(findBtn(listHist, '清空全部已结束历史'), '列表页底部清空按钮应标明全部');
  findBtn(listHist, '清空全部已结束历史').click();
  await settle();
  const globalPrune = CALLS.find(c => c.method === 'POST' && c.url === '/deployments/prune');
  assert.deepStrictEqual(globalPrune?.body, {}, '列表页总历史清空应传空对象 {}');

  // 取消勾选停会话后删除：不应带 stop_sessions=true
  resetState();
  await __T.refresh();
  await settle();
  const savedCard = findAll(app, n => n.tag === 'article').find(c => textOf(c).includes('演练拓扑A'));
  findBtn(savedCard, '删除').click();
  await settle();
  const dlg = dialogs()[0];
  const checks = findAll(dlg, n => n.tag === 'input' && n._attrs?.type === 'checkbox');
  checks[0].checked = false;
  checks[0].dispatch('change');
  checks[1].checked = false;
  checks[1].dispatch('change');
  findBtn(dlg, '确认删除').click();
  await settle();
  const delCall = CALLS.find(c => c.method === 'DELETE' && c.url.startsWith('/topologies/topo-1'));
  assert.strictEqual(delCall?.url, '/topologies/topo-1', '全部取消勾选时应仅删拓扑配置本身：' + delCall?.url);
  console.log('✓ ⑥ 列表总历史全局清空 + 删除弹窗取消勾选按实传参通过');
}

// ⑦ 列表卡片布局固化：固定列宽 / 固定分区（标题行 + 两行说明 + 两列按钮）/ 长名字只省略不撑开
{
  const css = readFileSync(ROOT + '/static/topology-workspace.css', 'utf8');
  assert(/\.topology-cards\{[^}]*grid-template-columns:repeat\(auto-fill,minmax\(min\(100%,var\(--topology-card-width\)\),var\(--topology-card-width\)\)\)/.test(css),
    '列表必须是固定列宽的 auto-fill 网格');
  assert(/\.topology-card\{[^}]*display:flex;flex-direction:column/.test(css), '卡片必须是纵向弹性分区');
  assert(/\.topology-card \.page-heading\{[^}]*flex-wrap:nowrap/.test(css), '标题行不得换行');
  assert(/\.topology-card h3\{[^}]*white-space:nowrap;overflow:hidden;text-overflow:ellipsis/.test(css), '名称必须单行省略');
  assert(!/\.topology-card h3\{[^}]*overflow-wrap:anywhere/.test(css), '名称不得再任意折行撑高卡片');
  assert(/\.topology-card \.actions\{[^}]*display:grid;grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/.test(css), '按钮区必须是固定两列网格');
  assert(/grid-template-rows:repeat\(2,minmax\(36px,auto\)\)/.test(css), '按钮区必须是固定两行网格（按钮少也占位，卡片等高）');
  assert(/\.topology-card \.actions\{[^}]*margin-top:auto/.test(css), '按钮区必须贴底对齐');
  assert(/\.topology-card-meta\{[^}]*margin:10px 0 12px/.test(css), '说明区外边距必须固定');

  resetState();
  WORKSPACE.topologies[0].name = '超长拓扑名称'.repeat(12);
  WORKSPACE.topologies[0].definition.name = WORKSPACE.topologies[0].name;
  await __T.refresh();
  await settle();
  const shapes = kind => {
    const card = findAll(app, n => n.tag === 'article').find(c => textOf(c).includes(kind));
    const zones = card.children.filter(c => c.tag === 'div');
    return {
      zoneClasses: zones.map(z => z.className),
      metaLines: zones[1]?.children.filter(c => c.tag === 'p').length,
      looseParagraphs: card.children.filter(c => c.tag === 'p').length,
      buttons: zones[2]?.children.filter(c => c.tag === 'button').length,
      nameTitle: zones[0]?.children.find(c => c.tag === 'h3')?._attrs?.title ?? zones[0]?.children.find(c => c.tag === 'h3')?.title,
    };
  };
  const saved = shapes('超长拓扑名称');
  assert.deepStrictEqual(saved.zoneClasses, ['page-heading', 'topology-card-meta', 'actions'], '已保存卡片分区顺序固定');
  assert.strictEqual(saved.metaLines, 2, '说明固定两行');
  assert.strictEqual(saved.looseParagraphs, 0, '卡片内不得有分区外的散落段落撑高');
  assert.strictEqual(saved.buttons, 4, '运行中的已保存卡片固定 4 个按钮（≤ 两行）');
  assert.strictEqual(saved.nameTitle, '超长拓扑名称'.repeat(12), '长名称省略后靠 title 提供全名');
  const session = shapes('临时裸会话');
  assert.deepStrictEqual(session.zoneClasses, ['page-heading', 'topology-card-meta', 'actions']);
  assert.strictEqual(session.buttons, 2, '未保存会话卡片 2 个按钮');
  const history = shapes('已删旧拓扑');
  assert.deepStrictEqual(history.zoneClasses, ['page-heading', 'topology-card-meta', 'actions']);
  assert.strictEqual(history.buttons, 2, '历史卡片 2 个按钮');
  console.log('✓ ⑦ 卡片布局固化：固定列宽 + 三段固定分区 + 长名省略，三种卡片同构');
}

console.log('\n全部通过（7 项）');
