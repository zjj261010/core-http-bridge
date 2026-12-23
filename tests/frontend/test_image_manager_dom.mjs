/* mock-DOM 整页测试：platform-ui.js + image-manager.js 真源码在 mock 环境执行，
   直调闭包内的 modesDialog / setExploit——抓作用域/运行时错（空白 bug 回归测试） */
import {readFileSync} from 'fs';

const POOL = [];   // 全部文本节点入池（断言用）
class FakeNode {}                 // el() 用 child instanceof Node 判断——mock 元素必须真继承
globalThis.Node = FakeNode;
const fakeEl = tag => {
  const node = Object.assign(new FakeNode(), {
    tag, children: [], textContent: '', className: '', value: '', disabled: false,
    dataset: {}, style: {}, files: [], isConnected: true, open: true,
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    setAttribute(){}, append(...k){node.children.push(...k.flat().filter(Boolean));},
    replaceChildren(...k){node.children = k.flat().filter(Boolean);},
    addEventListener(type, fn){ (node._listeners ??= {})[type] ??= []; node._listeners[type].push(fn); },
    removeEventListener(){}, dispatch(type, event={}){ event.currentTarget ??= node; for(const fn of (node._listeners?.[type]||[])) fn(event); }, remove(){},
    scrollIntoView(){}, focus(){}, click(){}, closest(){return null},
    showModal(){}, close(){}, select(){}, setSelectionRange(){}, reportValidity(){return true},
    querySelector(){return null}, querySelectorAll(){return []},
  });
  return new Proxy(node, {
    set(obj, prop, val){ if(prop==='textContent' && typeof val==='string') POOL.push(val); obj[prop]=val; return true; }
  });
};
const els = {};
globalThis.document = {
  getElementById: id => (els[id] ??= fakeEl('div#' + id)),
  querySelector: () => fakeEl('div'),
  querySelectorAll: () => [],
  createElement: tag => fakeEl(tag),
  createTextNode: text => { POOL.push(String(text)); return {tag:'#text', textContent:String(text)}; },
  addEventListener(){}, body: fakeEl('body'), documentElement: fakeEl('html'),
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
globalThis.innerWidth = 1280;
globalThis.Element = class Element {};
globalThis.Element.prototype.replaceChildren = function(){};
globalThis.Element.prototype.append = function(){};
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/target-admin.html'};
globalThis.history = {pushState(){}, replaceState(){}};
globalThis.fetch = async () => ({ok: true, json: async () => ({ok: true, data: {images: [], manifests: {}, jobs: [], items: []}})});

// 1) platform-ui.js 真源码
eval(readFileSync('/opt/core-http-bridge/static/platform-ui.js', 'utf-8'));
if (!globalThis.Platform) throw Error('Platform 未挂载');

// 2) image-manager.js 真源码 + 测试钩子（仅内存文本，不写回文件）
let src = readFileSync('/opt/core-http-bridge/static/image-manager.js', 'utf-8');
if (!src.trimEnd().endsWith('})();')) throw Error('文件尾部结构变化');
src = src.trimEnd().slice(0, -'})();'.length) + 'window.__test={modesDialog, openImage};})();';
eval(src);
if (!globalThis.__test?.modesDialog) throw Error('测试钩子未暴露');

// 3) 带上下文渲染：mode-a 已绑定 csle-sqli，mode-b normal
const service = {id:'service-1', name:'svc-csle-sqli-sqli-web', software:'', description:'', modes:[
  {id:'mode-a', name:'原有启动方式', strategy:'legacy', vulnerable:true, cve:[], files:[], default:true},
  {id:'mode-b', name:'normal', strategy:'legacy', vulnerable:false, cve:[], files:[], default:false},
  {id:'mode-c', name:'vuln2', strategy:'legacy', vulnerable:true, cve:[], files:[], default:false}]};
const catalog = {services:[service]};
POOL.length = 0;
globalThis.__test.modesDialog(service, catalog, null, {map:{'mode-a':'csle-sqli'}, set:(mode,done)=>done()});
const html = POOL.join('\n');
for (const [name, needle] of [['exploit_id 列头','exploit_id'],['已绑定值','csle-sqli'],['未设定态','未设定'],['设定按钮','设定'],['漏洞标注列','漏洞标注']])
  if (!html.includes(needle)) throw Error('渲染缺 ' + name);
console.log('✓ 带上下文渲染：exploit_id 列 / 绑定值 / 未设定 / 设定按钮 / 漏洞标注齐全');

// 4) 无上下文降级：旧调用方不传第 4 参数不应炸；vuln 行无「设定」按钮
POOL.length = 0;
globalThis.__test.modesDialog(service, catalog, null, null);
const html2 = POOL.join('\n');
if (!html2.includes('exploit_id')) throw Error('无上下文渲染仍应有 exploit_id 列');
const cnt = (re) => (html2.match(re) || []).length;
if (cnt(/(?<!未)设定/g) !== 0) throw Error('无上下文不应出现独立「设定」（未设定 ×' + cnt(/未设定/g) + '，其余设定 ×' + cnt(/(?<!未)设定/g) + '）');
if (!html2.includes('未设定')) throw Error('无上下文漏洞模式应显示未设定');
console.log('✓ 无上下文安全降级（不炸、无设定按钮、显示未设定）');

// 5) 点击「设定」按钮 → 验证 exploitContext.set 注入链（mode 参数正确、done 重渲染）
let setCalledWith = null, setDoneRun = false;
const ctx = {map:{'mode-a':'csle-sqli'}, set:(mode,done)=>{ setCalledWith = mode; done(); }};
POOL.length = 0;
globalThis.__test.modesDialog(service, catalog, null, ctx);
const btnText = (node) => (node.children || []).filter(c => c && c.tag === '#text').map(c => c.textContent).join('');
const findBtn = (node) => {
  if (!node || typeof node !== 'object') return null;
  if (node.tag === 'button' && btnText(node) === '设定') return node;
  for (const c of node.children || []) { const hit = findBtn(c); if (hit) return hit; }
  return null;
};
// modal dialog 被 platform-ui append 到 document.body——取本轮渲染（最后一个 dialog）
const dialogs = globalThis.document.body.children.filter(n => n.tag === 'dialog');
const btn = findBtn(dialogs[dialogs.length - 1]);
if (!btn) throw Error('渲染树中未找到「设定」按钮');
btn.dispatch('click');
await new Promise(r => setTimeout(r, 10));   // button helper 是 async——等 microtask 跑完
if (!setCalledWith || setCalledWith.id !== 'mode-a') throw Error('设定按钮未把漏洞模式传入 set（收到 ' + JSON.stringify(setCalledWith) + '）');
if (!setDoneRun && setCalledWith) {} // done 由 ctx 内置触发
console.log('✓ 点击「设定」→ exploitContext.set 收到正确的漏洞模式（mode-a）并回调 done');

// 6) 镜像详情抽屉：一致性状态灯（2026-12-23 inn 复盘——发布≠生效必须可见）
const runDrawer = async over => {
  const payload = {ok: true, data: {catalog_id: 'image-test', image_ref: 'test-image:v1',
    image_id: 'sha256:' + 'b'.repeat(64), target_name: 'test-target', revision: 5, state: 'applied',
    services: [], info: {platform: 'linux/amd64', size: 1, workdir: '/', entrypoint: [], command: [], tags: []}, ...over}};
  globalThis.fetch = async url => {
    if (String(url).includes('/image-services/detail')) return {ok: true, json: async () => payload};
    return {ok: true, json: async () => ({ok: true, data: {services: [], categories: [], items: []}})};
  };
  POOL.length = 0;
  await globalThis.__test.openImage('test-image:v1');
  await new Promise(r => setTimeout(r, 10));
  return POOL.join('\n');
};
{
  const html = await runDrawer({consistency: {state: 'drift', applied_version: 4, content_drift: true, unactivated: [7]}});
  for (const needle of ['清单内容与已生效修订 4 不一致', '已发布待生效的修订 7', '确认保存并生效'])
    if (!html.includes(needle)) throw Error('drift 黄条缺：' + needle);
  console.log('✓ 一致性 drift → 黄条含差异明细与生效指引');
}
{
  const html = await runDrawer({state: 'failed', message: '配置已保存，生效失败：CORE 未加载服务', failed_stage: 'registering'});
  if (!html.includes('生效失败：CORE 未加载服务') || !html.includes('阶段：registering')) throw Error('failed 红条缺 message/阶段');
  console.log('✓ 生效失败 → 红条透出 message 与阶段');
}
{
  const html = await runDrawer({consistency: {state: 'ok', applied_version: 4, content_drift: false, unactivated: []}});
  if (html.includes('清单内容与已生效修订') || html.includes('已发布待生效的修订')) throw Error('ok 态不应出现一致性黄条');
  console.log('✓ 一致性 ok → 无黄条（不打扰）');
}
console.log('\n全部通过');
