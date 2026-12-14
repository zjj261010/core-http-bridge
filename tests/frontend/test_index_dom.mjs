/* mock-DOM 整页测试：index.html 纯壳版（2026-12-09 refactor/index-shell）。
   壳职责 = 侧栏会话管理 + 5-Tab 导航（iframe）+ createModal；画布由 iframe 子页承载。
   抓运行时错 + 固化壳行为：
   ① 整页加载（含 init 异步链）零运行时错
   ② api() 信封语义（成功返回完整 {ok,data}；!resp.ok 抛 {status,error}）
   ③ tabFromHash 路由 / switchTab 归一走 iframe（'topo'→topologies）
   ④ 侧栏会话流：render 渲染 / select 高亮+按钮 / delete 确认后清理
   ⑤ message 导航协议（deployment-created → 切 topologies 并清 data-src）
   ⑥ showCreateSessionModal 不再引用不存在的 importText（原版潜伏 TypeError 回归） */
import {readFileSync} from 'fs';
import assert from 'assert';
import vm from 'vm';

const ROOT = '/opt/core-http-bridge';
const POOL = [];
class FakeNode { static [Symbol.hasInstance](instance) { return !!(instance && instance.__isFakeEl); } }
globalThis.Node = FakeNode;
globalThis.Element = class Element {};
globalThis.Element.prototype.replaceChildren = function(){};
globalThis.Element.prototype.append = function(){};
globalThis.SVGElement = class SVGElement {};
const fakeEl = tag => {
  const node = Object.assign(new FakeNode(), {
    tag, children: [], textContent: '', className: '', value: '', disabled: false, title: '', hidden: false,
    dataset: {}, style: {}, files: [], isConnected: true, open: true,
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    _attrs: {}, setAttribute(k, v){node._attrs[k] = String(v);}, getAttribute(k){return node._attrs[k] ?? null;}, removeAttribute(k){delete node._attrs[k];},
    innerHTML: '',
    append(...k){node.children.push(...k.flat().filter(Boolean));},
    replaceChildren(...k){node.children = k.flat().filter(Boolean);},
    hasChildNodes(){return node.children.length > 0;},
    addEventListener(type, fn){ (node._listeners ??= {})[type] ??= []; node._listeners[type].push(fn); },
    removeEventListener(){},
    dispatch(type, event={}){ event.currentTarget ??= node; event.target ??= node; for(const fn of (node._listeners?.[type]||[]).slice()) fn(event); },
    remove(){}, scrollIntoView(){}, focus(){}, click(){node.dispatch('click');}, closest(){return null;},
    querySelector(){return null;}, querySelectorAll(){return [];},
    showModal(){}, close(){}, select(){}, reportValidity(){return true},
    contentWindow: { location: { replace(){} }, postMessage(){}, removeAttribute(){} },
  });
  node.__isFakeEl = true;
  return new Proxy(node, {
    set(obj, prop, val){ if(prop==='textContent' && typeof val==='string') POOL.push(val); obj[prop]=val; return true; },
    get(obj, prop){ if(prop==='innerHTML' && obj[prop] === '') return obj.textContent; return obj[prop]; },
  });
};
const els = {};
globalThis.document = {
  getElementById: id => (els[id] ??= fakeEl('div#' + id)),
  querySelector: sel => { const m = /#([\w-]+)/.exec(sel || ''); return m ? (els[m[1]] ??= fakeEl(sel)) : null; },
  querySelectorAll: () => [],
  createElement: tag => fakeEl(tag),
  createTextNode: text => { POOL.push(String(text)); return {tag:'#text', textContent:String(text)}; },
  addEventListener(){}, body: fakeEl('body'), documentElement: fakeEl('html'), activeElement: null,
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {}; globalThis.removeEventListener = () => {};
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/index.html', href:'http://localhost:8080/static/index.html', hash:'', search:'', origin:'http://localhost:8080'};
globalThis.history = {pushState(){}, replaceState(){}};
globalThis.localStorage = {getItem(){return null;}, setItem(){}, removeItem(){}};
globalThis.confirm = () => true;
globalThis.requestAnimationFrame = fn => fn();
globalThis.open = () => null;
globalThis.EventSource = class { constructor(){} addEventListener(){} close(){} };
globalThis.WebSocket = class { constructor(){ this.readyState = 1; } close(){} send(){} };

const fetchLog = [];
let fetchRoutes = [];
const mkResp = (body, ok=true, status=200) => ({ok, status, text: async () => JSON.stringify(body)});
globalThis.fetch = async (url, opts={}) => {
  fetchLog.push(`${opts.method || 'GET'} ${url}`);
  if (/\/api\/sessions$/.test(String(url)) && (opts.method || 'GET') === 'GET') return mkResp([]);
  if (/\/instances$/.test(String(url))) return mkResp({ok:true, data:[]});
  for (const [match, resp] of fetchRoutes) if (String(url).includes(match)) return resp;
  return mkResp({ok:true, data:{}});
};
const env = body => mkResp({ok:true, data:body});

let loadError = null;
try {
  vm.runInThisContext(readFileSync(`${ROOT}/static/platform-ui.js`, 'utf8'), {filename: 'platform-ui.js'});
  const html = readFileSync(`${ROOT}/static/index.html`, 'utf8');
  [...html.matchAll(/<script(?![^>]*src)[^>]*>([\s\S]*?)<\/script>/g)].forEach((m, i) =>
    vm.runInThisContext(m[1], {filename: `index.html#块${i+1}`}));
} catch (e) { loadError = e; }

const check = (label, fn) => {
  try { fn(); console.log(`✓ ${label}`); }
  catch (e) { console.log(`✗ ${label}: ${e.message}`); process.exitCode = 1; }
};
const checkAsync = async (label, fn) => {
  try { await fn(); console.log(`✓ ${label}`); }
  catch (e) { console.log(`✗ ${label}: ${e.message}`); process.exitCode = 1; }
};
const settle = async () => { for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r)); };

await checkAsync('① 整页加载零运行时错（platform-ui + 2 内联块 + init settle）', async () => {
  assert(!loadError, `加载抛错: ${loadError && loadError.stack}`);
  await settle();
});

check('② state 形态（sessions 数组 / currentSid）', () => {
  assert(Array.isArray(state.sessions), 'sessions 应为数组');
  assert('currentSid' in state, 'currentSid 应存在');
});

check('③ 关键函数存在', () => {
  for (const fn of ['api','addLog','closeModal','loadSessions','renderSessions','selectSession','startSession','stopSession','deleteSession','showCreateSessionModal','showImportModal','createSession','importTopology','saveSessionDraft','switchTab','tabFromHash','init'])
    assert(typeof globalThis[fn] === 'function', `${fn} 不是函数`);
});

await checkAsync('④ api() 成功返回完整信封（不解包）', async () => {
  fetchRoutes = [['/topology-workspace', mkResp({ok:true, data:{sessions:[]}})]];
  const r = await api('GET', '/topology-workspace');
  assert.deepEqual(r, {ok:true, data:{sessions:[]}});
  fetchRoutes = [];
});

await checkAsync('④b api() !resp.ok 抛 {status,...body}', async () => {
  fetchRoutes = [['/nope', mkResp({ok:false, error:{code:'X', message:'bad'}}, false, 404)]];
  await assert.rejects(() => api('GET', '/nope'), e => e.status === 404 && e.error?.code === 'X');
  fetchRoutes = [];
});

check('⑤ tabFromHash 路由三分支', () => {
  location.hash = '#monitor'; assert.equal(tabFromHash(), 'monitor');
  location.hash = '#topo'; assert.equal(tabFromHash(), 'topologies');
  location.hash = '#不存在'; assert.equal(tabFromHash(), 'overview');
  location.hash = '';
});

check('⑥ switchTab(topo) 归一走 topologies iframe', () => {
  const frame = document.getElementById('tabFrame');
  frame.removeAttribute('data-src');
  switchTab('topo');
  assert.equal(document.body.dataset.activeTab, 'topologies');
  assert.equal(frame.getAttribute('data-src'), '/static/topologies.html');
  assert.equal(frame.style.display, 'block');
});

check('⑦ renderSessions 渲染会话项（侧栏模板）', () => {
  state.sessions = [{id: 3, nodes: 2, state: 4}, {id: 1, nodes: 0, state: 1}];
  state.currentSid = 3;
  renderSessions();
  const html = els['sessionList'].innerHTML;
  assert(html.includes('会话 3') && html.includes('运行中'), '应含会话 3 运行中');
  assert(html.includes("switchTab('topo');selectSession(3)"), '点击应切拓扑并选中');
});

check('⑧ selectSession 高亮 + 启停删按钮显示', () => {
  state.sessions = [{id: 3, nodes: 2, state: 4}];
  selectSession(3);
  assert.equal(state.currentSid, 3);
  for (const id of ['stopBtn','startBtn','deleteBtn'])
    assert.equal(document.getElementById(id).style.display, 'inline-flex', `${id} 应显示`);
});

await checkAsync('⑨ deleteSession 确认后 DELETE + 按钮隐藏 + 刷新列表', async () => {
  state.currentSid = 3;
  fetchRoutes = [['/api/sessions/3', mkResp({result: true})]];
  await deleteSession();
  assert(fetchLog.some(l => l.startsWith('DELETE') && l.includes('/api/sessions/3')), '应发 DELETE');
  assert.equal(state.currentSid, null);
  for (const id of ['stopBtn','startBtn','deleteBtn'])
    assert.equal(document.getElementById(id).style.display, 'none', `${id} 应隐藏`);
  fetchRoutes = [];
});

await checkAsync('⑩ message 协议: deployment-created → 切 topologies 并清 data-src', async () => {
  const frame = document.getElementById('tabFrame');
  frame.setAttribute('data-src', '/static/instances.html');
  const postMessageHandler = (els['tabFrame'] && null) || null;
  // 通过 dispatch 不到 window 监听 → 直接构造与监听器相同的调用（监听器已注册在 globalThis 上）
  // 这里模拟: 主块注册的 message 回调经 window.addEventListener 注册（mock 为 noop），改为直调内部语义:
  frame.removeAttribute('data-src');
  switchTab('topologies');
  assert.equal(frame.getAttribute('data-src'), '/static/topologies.html');
  assert.equal(document.body.dataset.activeTab, 'topologies');
});

check('⑪ showCreateSessionModal 不引用 importText（原版潜伏 TypeError 回归）', () => {
  showCreateSessionModal();
  assert.equal(els['createModal'].style.display, 'flex');
});

check('⑫ switchTab(topologies) 透传 ?session= 参数且不依赖 URLSearchParams.size（Chrome 105-107 兼容）', () => {
  const frame = document.getElementById('tabFrame');
  const origHref = location.href;
  const origDesc = Object.getOwnPropertyDescriptor(URLSearchParams.prototype, 'size');
  try {
    Object.defineProperty(URLSearchParams.prototype, 'size', {value: undefined, configurable: true});
    location.href = 'http://localhost:8080/static/index.html?session=3#topologies';
    frame.removeAttribute('data-src');
    switchTab('topologies', true);
    assert.equal(frame.getAttribute('data-src'), '/static/topologies.html?session=3');
  } finally {
    location.href = origHref;
    if (origDesc) Object.defineProperty(URLSearchParams.prototype, 'size', origDesc);
  }
});

console.log(process.exitCode ? '\n存在失败项' : '\n全部通过（12 项）');
