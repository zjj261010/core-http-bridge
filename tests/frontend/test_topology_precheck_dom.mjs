/* mock-DOM 整页测试：topology-manager.js 真源码在 mock 环境执行——环境就绪度预检入口回归
   入口 11-16 加在 index.html 画布，11-18 画布迁入本页时遗漏，12-09 壳化删掉死代码后前端无入口；
   12-10 恢复到本页 RUNTIME 动作栏。覆盖：
   ① 整页加载无运行时错 ② 按钮只在 RUNTIME 会话视图出现 ③ NOT_READY 报告渲染（中文标签/校验命令/端口/备注）
        ④ READY 报告渲染 ⑤ 接口失败（NOT_RUNNING）→ 页面提示、不开弹窗 ⑥ 会话失效防护 ⑦ 空报告 */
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
    tag, children: [], textContent: '', className: '', value: '', disabled: false, title: '',
    dataset: {}, style: {}, isConnected: true, open: true, namespaceURI: 'http://www.w3.org/2000/svg',
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    _attrs: {}, setAttribute(k, v){node._attrs[k] = String(v);}, getAttribute(k){return node._attrs[k] ?? null;}, removeAttribute(k){delete node._attrs[k];},
    append(...k){node.children.push(...k.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));},
    replaceChildren(...k){node.children = k.flat(Infinity).filter(Boolean);},
    addEventListener(type, fn){ (node._listeners ??= {})[type] ??= []; node._listeners[type].push(fn); },
    removeEventListener(){},
    dispatch(type, event={}){ event.currentTarget ??= node; event.target ??= node; for(const fn of (node._listeners?.[type]||[]).slice()) fn(event); },
    remove(){}, focus(){}, click(){node.dispatch('click');},
    close(){}, showModal(){}, querySelector(){return null;}, querySelectorAll(){return []},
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
globalThis.confirm = () => true;
globalThis.navigator = {clipboard: {writeText: async () => {}}};
globalThis.requestAnimationFrame = fn => fn();

const SESSION = {id:3, identity:'id-3', state:4, drill_id:'d-x', nodes:2};
const DEFINITION = {schema_version:2, name:'drill-precheck',
  nodes:[{id:1, name:'s1', type:'switch', x:300, y:300},
         {id:2, name:'靶标', type:'docker', image:'target-x:v1', x:500, y:300, services:['svc-x-web']}],
  links:[{node1_id:1, node2_id:2, iface2:{ip4:'10.0.9.20', ip4_mask:24}}]};
const NETWORK = {result:'not-tested', detail:'服务预检不代表拓扑联通，请主动执行联通检查'};
const NOT_READY = {drill_id:'d-x', session_id:3, verdict:'NOT_READY', nodes:[
  {node_id:1, name:'fw', runtime:'netns', container:null, services:[{name:'SSH', validate:[], result:'no-validate'}],
   ports:[], notes:['netns 节点（无容器实体, 仅校验服务）'], declaration:{result:'consistent', enabled:['SSH']}, network:NETWORK},
  {node_id:2, name:'靶标', runtime:'docker', container:'Up 2 minutes',
   services:[{name:'svc-x-web', validate:['pidof apache2'], result:'missing', detail:[]},
             {name:'svc-ghost', validate:null, result:'unknown', detail:'服务定义未注册'}],
   ports:[{port:80, result:'closed'}, {port:443, result:'open'}],
   notes:['镜像未编目（无端口声明）: 仅完成存活/服务检查'], declaration:{result:'unknown', enabled:[]}, network:NETWORK},
  {node_id:3, name:'dead', runtime:'docker', container:null, services:[], ports:[], notes:['容器未运行'],
   declaration:{result:'consistent', enabled:[]}, network:NETWORK}]};
const READY = {drill_id:'d-x', session_id:3, verdict:'READY', nodes:[
  {node_id:2, name:'靶标', runtime:'docker', container:'Up 5 minutes',
   services:[{name:'svc-x-web', validate:['pidof apache2'], result:'ok', detail:[]}],
   ports:[{port:80, result:'open'}], notes:[], declaration:{result:'consistent', enabled:['svc-x-web']}, network:NETWORK}]};

// 路由桩：值为 {__fail:{status, body}} 时模拟非 2xx（api() 抛错，由 button() 转页面提示）
const ROUTES = {
  '/topology-workspace?summary=true': {topologies:[], deployments:[], sessions:[SESSION], native_models:{}},
  '/topology-workspace': {topologies:[], deployments:[], sessions:[SESSION], native_models:{}},
  '/instances/available-services': [], '/validation/action-mappings': {items:[]},
  '/instances': [], '/image-services': {services:[]}, '/native-services': {},
  '/precheck?session_id=3': NOT_READY,
};
const CALLS = [];
globalThis.fetch = async (url, init={}) => {
  CALLS.push((init.method || 'GET') + ' ' + url);
  const key = Object.keys(ROUTES).find(route => url.startsWith(route));
  const value = key ? ROUTES[key] : {};
  if (value?.__fail) return {ok:false, status:value.__fail.status, json: async () => value.__fail.body};
  return {ok:true, status:200, json: async () => ({ok:true, data:value})};
};

const managerSrc = readFileSync('/opt/core-http-bridge/static/topology-manager.js', 'utf-8');
if (!managerSrc.trimEnd().endsWith('})();')) throw Error('topology-manager.js 尾部结构变化');
const hooked = managerSrc.trimEnd().slice(0, -'})();'.length) +
  'window.__test={setDefinition,precheckDialog,precheckReport,refresh};})();';
const bundle = ['platform-ui.js', 'native-services.js', 'network-activity.js', 'topology-addressing.js']
  .map(file => readFileSync('/opt/core-http-bridge/static/' + file, 'utf-8')).join('\n;\n') + '\n;\n' + hooked;
vm.runInThisContext(bundle, {filename: 'topologies.bundle.js'});
const T = globalThis.__test;
if (!T?.precheckDialog) throw Error('测试钩子未暴露');

const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(resolve => setTimeout(resolve, 0)); };
const findAll = (root, predicate, found=[]) => {
  if (!root || typeof root !== 'object') return found;
  if (Array.isArray(root)) { for (const item of root) findAll(item, predicate, found); return found; }
  if (predicate(root)) found.push(root);
  for (const child of root.children || []) findAll(child, predicate, found);
  return found;
};
const text = node => (node.children || []).map(child => child.textContent ?? '').join('');
const findButton = label => findAll(document.getElementById('app'), node => node.tag === 'button' && text(node) === label)[0];
const dialogs = () => findAll(document.body, node => node.tag === 'dialog');
const classOf = node => node.className || node._attrs?.class || '';
const tagged = (dialog, klass) => findAll(dialog, node => classOf(node) === klass).map(text);
const message = () => document.getElementById('message');
let passed = 0;
const check = async (label, fn) => { await fn(); passed++; console.log('✓ ' + label); };

await check('① 整页加载无运行时错；编辑视图无预检入口', async () => {
  await settle();
  assert(document.getElementById('app').children.length > 0, 'app 未渲染');
  assert(!POOL.some(t => /ReferenceError|TypeError|is not defined/.test(t)), '渲染文本里有运行时错误');
  T.setDefinition(DEFINITION, null, 'edit');
  assert(!findButton('环境预检'), '编辑视图不应出现预检按钮');
});

await check('② 未运行的会话视图无入口；RUNTIME 会话视图出现「环境预检」', async () => {
  const withSession = session => ({topologies:[], deployments:[], sessions: session ? [session] : [], native_models:{}});
  // data 是模块状态：改会话状态要走 refresh() 重载（等价现场"会话已启动/已停止"后的刷新）
  ROUTES['/topology-workspace?summary=true'] = withSession({...SESSION, state:1});
  await T.refresh();
  T.setDefinition(DEFINITION, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
  assert(findButton('启动会话'), '未运行视图应有「启动会话」');
  assert(!findButton('环境预检'), '未运行（state=1）不应出现预检按钮');
  ROUTES['/topology-workspace?summary=true'] = withSession(SESSION);
  await T.refresh();
  T.setDefinition(DEFINITION, null, 'live', {sid:3, identity:'id-3', deployment_id:'deploy-x', topology_id:null});
  assert(findButton('环境预检'), 'RUNTIME 会话视图缺少「环境预检」按钮');
  assert(findButton('检查联通'), '既有「检查联通」按钮丢失');
});

await check('③ 点击后请求 /precheck，NOT_READY 报告渲染（中文标签/校验命令/端口/备注）', async () => {
  findButton('环境预检').click();
  await settle();
  assert(CALLS.includes('POST /precheck?session_id=3'), '未发起预检请求；实际：' + JSON.stringify(CALLS.slice(-4)));
  const dialog = dialogs().at(-1);
  assert(dialog, '预检弹窗未打开');
  assert(POOL.includes('环境就绪度预检 · 会话 3'), '弹窗标题未带会话号');
  assert(POOL.some(t => t.startsWith('NOT_READY：存在未就绪项')), '缺少 NOT_READY 结论');
  for (const header of ['节点', '类型', '容器', '声明服务（校验命令）', '清单端口', '备注'])
    assert(POOL.includes(header), '表头缺失：' + header);
  assert(tagged(dialog, 'tag fail').join('|') === '未通过|未注册|80 未开放', '失败标签不对：' + tagged(dialog, 'tag fail'));
  assert(tagged(dialog, 'tag warn').join('|') === '无校验命令', '无校验命令标签不对：' + tagged(dialog, 'tag warn'));
  assert(tagged(dialog, 'tag ok').join('|') === '443 开放', '通过标签不对：' + tagged(dialog, 'tag ok'));
  assert(POOL.some(t => t.includes('pidof apache2')), '校验命令未展示');
  assert(POOL.includes('80 未开放') && POOL.includes('443 开放'), '端口号与开闭状态未展示');
  assert(POOL.includes('Up 2 minutes') && POOL.includes('未运行'), '容器状态未展示');
  assert(POOL.some(t => t.includes('镜像未编目')) && POOL.includes('容器未运行'), '备注未展示');
  assert(POOL.includes('靶标') && POOL.includes(' #2'), '节点名/编号未展示');
  assert(POOL.some(t => t.includes('不代表拓扑联通')), '联通性免责说明缺失');
  assert(message().className === 'notice error', 'NOT_READY 应给页面提示（notice error），实际 class=' + message().className);
});

await check('④ READY 报告渲染；空节点报告有占位', async () => {
  ROUTES['/precheck?session_id=3'] = READY;
  findButton('环境预检').click();
  await settle();
  const dialog = dialogs().at(-1);
  assert(POOL.some(t => t.startsWith('READY：各节点的存活')), '缺少 READY 结论');
  assert(tagged(dialog, 'tag ok').join('|') === '通过|80 开放', 'READY 标签不对：' + tagged(dialog, 'tag ok'));
  assert(tagged(dialog, 'tag fail').length === 0 && tagged(dialog, 'tag warn').length === 0, 'READY 不应有失败/警告标签');
  assert(message().className === 'notice', 'READY 不应按错误样式提示');
  T.precheckReport({verdict:'READY', nodes:[]});
  assert(POOL.includes('暂无记录'), '空报告应有占位');
});

await check('⑤ 接口失败（NOT_RUNNING）：页面提示、不开弹窗', async () => {
  const before = dialogs().length;
  ROUTES['/precheck?session_id=3'] = {__fail:{status:409, body:{ok:false, error:{code:'NOT_RUNNING', message:'会话未运行（state=1）——节点实例化后预检才有意义'}}}};
  findButton('环境预检').click();
  await settle();
  assert(dialogs().length === before, '接口失败不应打开弹窗');
  assert(message().className === 'notice error' && message().textContent.includes('会话未运行'), '失败信息未提示：' + message().textContent);
});

await check('⑥ 会话已失效（无当前会话）：不发请求、不开弹窗', async () => {
  const calls = CALLS.length, opened = dialogs().length;
  T.setDefinition(DEFINITION, null, 'edit');  // 无会话上下文——等价于"会话被替换后旧视图残留"
  await assert.rejects(T.precheckDialog(), /会话已结束或被替换/);
  assert(CALLS.length === calls && dialogs().length === opened, '会话失效时不应发请求/开弹窗');
});

console.log('\n全部通过（' + passed + ' 项）');
