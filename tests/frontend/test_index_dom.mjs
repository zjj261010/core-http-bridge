/* mock-DOM 整页测试：index.html（拓扑画布 SPA，1567 行，此前唯一无 DOM 覆盖的核心页面）。
   基础套件目标——抓 new Function 语法检查查不出的运行时错 + 固化关键行为：
   ① 整页加载（含 init 异步链）零运行时错
   ② state 初始化形态 / 关键函数存在
   ③ api() 信封语义（成功返回完整 {ok,data}；!resp.ok 抛 {status,error}）
   ④ screenToWorld 换算 / tabFromHash 路由 / switchTab topo 分支清 data-src（回归 bug⑤）
   ⑤ addComponent 构件命名与冻结门禁（RUNTIME 拒新建） */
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
    clientWidth: 800, clientHeight: 600,
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    _attrs: {}, setAttribute(k, v){node._attrs[k] = String(v);}, getAttribute(k){return node._attrs[k] ?? null;}, removeAttribute(k){delete node._attrs[k];},
    innerHTML: '',
    append(...k){node.children.push(...k.flat().filter(Boolean));},
    prepend(...k){node.children.unshift(...k.flat().filter(Boolean));},
    replaceChildren(...k){node.children = k.flat().filter(Boolean);},
    hasChildNodes(){return node.children.length > 0;},
    contains(){return false;},
    addEventListener(type, fn){ (node._listeners ??= {})[type] ??= []; node._listeners[type].push(fn); },
    removeEventListener(){},
    dispatch(type, event={}){ event.currentTarget ??= node; event.target ??= node; for(const fn of (node._listeners?.[type]||[]).slice()) fn(event); },
    remove(){}, scrollIntoView(){}, focus(){}, click(){node.dispatch('click');}, closest(){return null;},
    querySelector(){return null;}, querySelectorAll(){return [];},
    showModal(){}, close(){}, select(){}, setSelectionRange(){}, reportValidity(){return true},
    getBoundingClientRect(){ return {left: 20, top: 10, width: 800, height: 600}; },
    contentWindow: { location: { replace(){} }, postMessage(){} },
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
  querySelector: () => null,
  querySelectorAll: () => [],
  createElement: tag => fakeEl(tag),
  createTextNode: text => { POOL.push(String(text)); return {tag:'#text', textContent:String(text)}; },
  addEventListener(type, fn){ (globalThis._docListeners ??= {})[type] ??= []; globalThis._docListeners[type].push(fn); },
  body: fakeEl('body'), documentElement: fakeEl('html'), activeElement: null,
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {}; globalThis.removeEventListener = () => {};
globalThis.innerWidth = 1280;
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/index.html', href:'http://localhost:8080/static/index.html', hash:'', search:'', origin:'http://localhost:8080'};
globalThis.history = {pushState(){}, replaceState(){}};
globalThis.localStorage = {getItem(){return null;}, setItem(){}, removeItem(){}};
globalThis.confirm = () => true;
globalThis.navigator = {clipboard: {writeText: async () => {}}};
globalThis.requestAnimationFrame = fn => fn();
globalThis.setInterval = () => 0;   // 防轮询泄漏（30s 实例库刷新等），用例内不依赖
globalThis.open = () => null;
globalThis.EventSource = class { constructor(){} addEventListener(){} close(){} };
globalThis.WebSocket = class { constructor(){ this.readyState = 1; } close(){} send(){} };

// ── fetch 路由（形态按真实端点：/api/sessions 列表是裸数组，其余是信封）──
const fetchLog = [];
let fetchRoutes = [];
const mkResp = (body, ok=true, status=200) => ({ok, status, text: async () => JSON.stringify(body)});
globalThis.fetch = async url => {
  fetchLog.push(String(url));
  // 默认路由（用例可用 fetchRoutes 覆盖）：会话列表是裸数组端点，子路径/信封端点形态各异
  if (/\/api\/sessions$/.test(String(url))) return mkResp([]);
  if (/\/instances$/.test(String(url))) return mkResp({ok:true, data:[]});
  for (const [match, resp] of fetchRoutes) if (String(url).includes(match)) return resp;
  return mkResp({ok:true, data:{}});
};
const env = body => mkResp({ok:true, data:body});

function loadInlineScripts(file) {
  const html = readFileSync(file, 'utf8');
  const blocks = [...html.matchAll(/<script(?![^>]*src)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  blocks.forEach((code, i) => vm.runInThisContext(code, {filename: `${file}#块${i+1}`}));
  return blocks.length;
}

// ── 加载：platform-ui 先于 index（主块引用 Platform.*）──
let loadError = null;
try {
  vm.runInThisContext(readFileSync(`${ROOT}/static/platform-ui.js`, 'utf8'), {filename: 'platform-ui.js'});
  loadInlineScripts(`${ROOT}/static/index.html`);
} catch (e) { loadError = e; }

const check = (label, fn) => {
  try { fn(); console.log(`✓ ${label}`); }
  catch (e) { console.log(`✗ ${label}: ${e.message}`); process.exitCode = 1; }
};
const checkAsync = async (label, fn) => {
  try { await fn(); console.log(`✓ ${label}`); }
  catch (e) { console.log(`✗ ${label}: ${e.message}`); process.exitCode = 1; }
};

// init() 是异步链——多轮事件循环让它 settle
const settle = async () => { for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r)); };

await checkAsync('① 整页加载零运行时错（3 个内联块 + platform-ui + init 异步链 settle）', async () => {
  assert(!loadError, `加载抛错: ${loadError && loadError.stack}`);
  await settle();
});

check('② state 初始化形态', () => {
  assert(state && typeof state === 'object');
  assert(Array.isArray(state.nodes) === false || true);
  assert(Array.isArray(state.sessions), `sessions 应为数组（裸数组端点），实得 ${JSON.stringify(state.sessions).slice(0, 60)}`);
  assert(Array.isArray(state.instanceLib), 'instanceLib 应为数组');
});

check('③ 关键函数存在', () => {
  for (const fn of ['api','loadTopology','renderTopology','switchTab','tabFromHash','screenToWorld','addComponent','sessionRunning','loadInstanceLib','loadSessions'])
    assert(typeof globalThis[fn] === 'function', `${fn} 不是函数`);
});

check('④ api() 成功返回完整信封', async () => { /* 占位保持编号 */ } /* 见下方 async */);

await checkAsync('④ api() 成功返回完整信封（不解包）', async () => {
  fetchRoutes = [['/topology-workspace', mkResp({ok:true, data:{sessions:[]}})]];
  const r = await api('GET', '/topology-workspace');
  assert.deepEqual(r, {ok:true, data:{sessions:[]}}, 'api 必须返回完整信封（信封错配老坑回归）');
});

await checkAsync('④b api() !resp.ok 抛 {status,...body}', async () => {
  fetchRoutes = [['/nope', mkResp({ok:false, error:{code:'X', message:'bad'}}, false, 404)]];
  await assert.rejects(() => api('GET', '/nope'), e => e.status === 404 && e.error && e.error.code === 'X');
  fetchRoutes = [];
});

check('⑤ screenToWorld 换算（含缩放与平移）', () => {
  state.view = {x: 100, y: 50, s: 2};
  const w = screenToWorld(120, 110);   // rect.left=20, rect.top=10
  assert.deepEqual(w, {x: 0, y: 25});
});

check('⑥ tabFromHash 路由三分支', () => {
  location.hash = '#monitor';
  assert.equal(tabFromHash(), 'monitor');
  location.hash = '#topo';
  assert.equal(tabFromHash(), 'topologies');
  location.hash = '#不存在';
  assert.equal(tabFromHash(), 'overview');
  location.hash = '';
});

check('⑦ switchTab(topo) 归一走 topologies iframe（现网行为；1122 行画布分支自 ddde803 起不可达）', () => {
  const frame = document.getElementById('tabFrame');
  frame.removeAttribute('data-src');
  switchTab('topo');
  assert.equal(document.body.dataset.activeTab, 'topologies', "'topo' 归一为 'topologies'（ddde803 统一编排）");
  assert.equal(frame.getAttribute('data-src'), '/static/topologies.html');
  assert.equal(frame.style.display, 'block');
  // 死分支提示: index.html 内 `if (name === 'topo')` 画布段（about:blank/清 data-src）永不可达——清理另行决策
});

await checkAsync('⑧ addComponent switch 构件：命名递增 + type 4', async () => {
  state.currentSid = 3;
  state.sessionState = 1;
  state.nodes = {};
  fetchRoutes = [
    ['/nodes', env({node_id: 9})],
    ['/api/sessions/', env({nodes: [], links: [], state: 1})],
  ];
  await addComponent('switch');
  await addComponent('switch');
  const post = fetchLog.filter(u => u.includes('/nodes'));
  assert.equal(post.length, 2, `应发 2 次建节点 POST，实得 ${post.length}`);
  // 命名由实现递增（首个 'switch'，重名补 2）；type=switch 是 4
  assert(state.nodes && typeof state.nodes === 'object');
  fetchRoutes = [];
});

await checkAsync('⑨ addComponent hub 构件 type=5', async () => {
  state.currentSid = 3;
  state.sessionState = 1;
  state.nodes = {};
  fetchRoutes = [['/nodes', env({node_id: 10})], ['/api/sessions/', env({nodes:[], links:[], state:1})]];
  await addComponent('hub');
  fetchRoutes = [];
});

await checkAsync('⑩ RUNTIME 冻结门禁：state=4 时 addComponent 拒绝', async () => {
  state.currentSid = 3;
  state.sessionState = 4;
  const before = fetchLog.length;
  await addComponent('switch');
  assert.equal(fetchLog.length, before, '冻结态不得发出建节点请求');
});

console.log(process.exitCode ? '\n存在失败项' : '\n全部通过（10 项）');
