/* mock-DOM 整页测试：platform-ui.js + template-manager.js 真源码在 mock 环境执行，
   直调 load / edit 抓作用域与运行时错；断言 2026-12-23 inn 复盘的三条行为：
   ① pending 修订不再静默滤掉（下拉标注「待生效」+ 黄条引导）
   ② 服务面板声明对齐：只列声明引用条目，编目残留折叠进「未声明条目」
   ③ 声明为空的旧形态保持全列兼容 */
import {readFileSync} from 'fs';

const POOL = [];
class FakeNode {}
globalThis.Node = FakeNode;
const fakeEl = tag => {
  const node = Object.assign(new FakeNode(), {
    tag, children: [], textContent: '', className: '', value: '', disabled: false,
    dataset: {}, style: {}, files: [], isConnected: true, open: true,
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    setAttribute(){}, append(...k){node.children.push(...k.flat().filter(Boolean));},
    hasChildNodes(){return node.children.length > 0;},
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
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/instances.html'};
globalThis.history = {pushState(){}, replaceState(){}};

// 数据：inn 事故形态——编目 5 条（2 条声明 + 3 条历史残留），修订 7 待生效 / 修订 4 已生效
const image = {ref: 'test-image:v1', image_digest: 'sha256:' + 'c'.repeat(64)};
const svc = (id, name, modes) => ({id, name, software: '', description: '', modes});
const mode = (id, name, impl, def) => ({id, name, strategy: 'legacy', implementation: impl, default: def, files: [], env: [], ports: null, depends_on: []});
const catalogServices = [
  svc('service-a', 'svc-redis-unauth', [mode('mode-a1', 'normal', 'svc-redis-unauth-normal', true), mode('mode-a2', 'vuln', 'svc-redis-unauth-vuln', false)]),
  svc('service-b', 'nginx', [mode('mode-b1', 'normal', 'svc-nginx-normal', true)]),
  svc('service-x', 'redis-unauth-normal', [mode('mode-x1', 'normal', 'import-9322-redis-unauth-normal', true)]),
  svc('service-y', 'redis-unauth-vuln', [mode('mode-y1', 'vuln', 'import-9322-redis-unauth-vuln', true)]),
  svc('service-z', 'svc-inn-redis-nginx-normal', [mode('mode-z1', '原有启动方式', 'import-9322-nginx-normal', true)]),
];
const declared = [
  {name: 'imgmode-a1', service_id: 'service-a', mode_id: 'mode-a1'},
  {name: 'imgmode-a2', service_id: 'service-a', mode_id: 'mode-a2'},
  {name: 'imgmode-b1', service_id: 'service-b', mode_id: 'mode-b1'},
];
const revBody = n => ({version: n, image_ref: 'test-image:v1', image_digest: image.image_digest,
  catalog: {catalog_id: 'image-test', services: catalogServices},
  manifest: {name: 'test-target', services: declared}});
const history = [
  {...revBody(7), activation_state: 'pending', publication_state: 'published'},
  {...revBody(4), activation_state: 'applied', publication_state: 'published'},
];
globalThis.fetch = async url => {
  const path = String(url);
  if (path.includes('/instances')) return {ok: true, json: async () => ({ok: true, data: []})};
  if (path.includes('/targets/registry')) return {ok: true, json: async () => ({ok: true, data: [{name: 'test-target', image_ref: 'test-image:v1', image_digest: image.image_digest}]})};
  if (path === '/targets' || path.includes('/targets?')) return {ok: true, json: async () => ({ok: true, data: {images: [image]}})};
  if (path.includes('/versions/target/')) return {ok: true, json: async () => ({ok: true, data: history})};
  if (path.includes('/validate')) return {ok: true, json: async () => ({ok: true, data: {errors: [], warnings: []}})};
  if (path.includes('/targets/manifest/')) return {ok: true, json: async () => ({ok: true, data: {services: []}})};
  return {ok: true, json: async () => ({ok: true, data: {}})};
};

eval(readFileSync('/opt/core-http-bridge/static/platform-ui.js', 'utf-8'));
if (!globalThis.Platform) throw Error('Platform 未挂载');
let src = readFileSync('/opt/core-http-bridge/static/template-manager.js', 'utf-8');
if (!src.trimEnd().endsWith('})();')) throw Error('文件尾部结构变化');
src = src.trimEnd().slice(0, -'})();'.length) + 'window.__test={edit, load};})();';
eval(src);
if (!globalThis.__test?.edit) throw Error('测试钩子未暴露');

await globalThis.__test.load();
POOL.length = 0;
const original = {name: 't1', runtime_type: 'docker', image_tag: 'test-image:v1', services: [], notes: ''};
await globalThis.__test.edit(original, 'docker');
await new Promise(r => setTimeout(r, 10));
const html = POOL.join('\n');

// ① pending 修订可见 + 引导
if (!html.includes('已发布待生效的修订：7')) throw Error('pending 修订未在黄条可见');
if (!html.includes('待生效')) throw Error('下拉选项缺「待生效」标注');
console.log('✓ pending 修订照常可见：黄条引导 + 下拉标注「待生效」');

// ② 服务面板声明对齐：表只列声明的 2 条，3 条残留折叠进未声明区
const dialog = globalThis.document.body.children.filter(n => n.tag === 'dialog').at(-1);
const tables = [], details = [];
const walk = n => {
  if (!n || typeof n !== 'object') return;
  if (n.tag === 'table') tables.push(n);
  if (n.tag === 'details') details.push(n);
  for (const c of n.children || []) walk(c);
};
walk(dialog);
if (!tables.length) throw Error('服务表未渲染');
const rowTexts = [];
const collect = n => {
  if (!n || typeof n !== 'object') return;
  if (n.tag === 'td') rowTexts.push((n.children || []).map(c => typeof c === 'string' ? c : (c.textContent || '')).join(''));
  for (const c of n.children || []) collect(c);
};
collect(tables.at(-1));
const rows = rowTexts.join('\n');
for (const name of ['svc-redis-unauth', 'nginx']) if (!rows.includes(name)) throw Error('声明条目不在表中：' + name);
for (const name of ['redis-unauth-normal', 'redis-unauth-vuln', 'svc-inn-redis-nginx-normal'])
  if (rows.includes(name)) throw Error('历史残留泄漏进面板表：' + name);
if (!details.length) throw Error('未声明条目折叠区缺失');
const textOf = n => {
  let out = '';
  const go = x => {
    if (x === null || x === undefined) return;
    if (typeof x === 'string') { out += x; return; }
    if (x.textContent) out += x.textContent;
    for (const c of x.children || []) go(c);
  };
  go(n);
  return out;
};
const summaryText = textOf(details[0]);
if (!summaryText.includes('未声明条目（3）')) throw Error('折叠区计数不对：' + summaryText);
console.log('✓ 声明对齐：面板只列 2 条声明条目，3 条历史残留折叠进「未声明条目（3）」');

// ③ 声明为空的旧形态保持全列（兼容）
globalThis.history2 = null;
const emptyDecl = history.map(v => ({...v, manifest: {...v.manifest, services: []}}));
globalThis.fetch = async url => {
  const path = String(url);
  if (path.includes('/instances')) return {ok: true, json: async () => ({ok: true, data: []})};
  if (path.includes('/targets/registry')) return {ok: true, json: async () => ({ok: true, data: [{name: 'test-target', image_ref: 'test-image:v1', image_digest: image.image_digest}]})};
  if (path === '/targets' || path.includes('/targets?')) return {ok: true, json: async () => ({ok: true, data: {images: [image]}})};
  if (path.includes('/versions/target/')) return {ok: true, json: async () => ({ok: true, data: emptyDecl})};
  if (path.includes('/validate')) return {ok: true, json: async () => ({ok: true, data: {errors: [], warnings: []}})};
  if (path.includes('/targets/manifest/')) return {ok: true, json: async () => ({ok: true, data: {services: []}})};
  return {ok: true, json: async () => ({ok: true, data: {}})};
};
POOL.length = 0;
await globalThis.__test.edit({name: 't2', runtime_type: 'docker', image_tag: 'test-image:v1', services: [], notes: ''}, 'docker');
await new Promise(r => setTimeout(r, 10));
const dialog2 = globalThis.document.body.children.filter(n => n.tag === 'dialog').at(-1);
const tables2 = [];
const walk2 = n => {
  if (!n || typeof n !== 'object') return;
  if (n.tag === 'table') tables2.push(n);
  for (const c of n.children || []) walk2(c);
};
walk2(dialog2);
const rowTexts2 = [];
const collect2 = n => {
  if (!n || typeof n !== 'object') return;
  if (n.tag === 'td') rowTexts2.push((n.children || []).map(c => typeof c === 'string' ? c : (c.textContent || '')).join(''));
  for (const c of n.children || []) collect2(c);
};
collect2(tables2.at(-1));
const rows2 = rowTexts2.join('\n');
for (const name of ['svc-redis-unauth', 'nginx', 'redis-unauth-normal'])
  if (!rows2.includes(name)) throw Error('无声明时未全列：' + name);
console.log('✓ 声明为空 → 全列兼容（旧形态不受影响）');

console.log('\n全部通过');
