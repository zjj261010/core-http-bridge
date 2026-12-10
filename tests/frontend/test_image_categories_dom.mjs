/* mock-DOM 整页测试：镜像类别（2026-12-10）——平台侧词表 + 表格类别列 + 筛选 + 详情里改 + 批量设置。
   抓的是 new Function 查不出的运行时错与交互链断点：
   ① batchDeleter 的 extra（批量条附加非删除按钮；不配置时行为逐字不变）
   ② 镜像页：类别列只显示、筛选下拉、详情里选类别 → 保存类别（未保存先确认）、详情里的「新增类别…」、
      按类别/未分类筛选、批量设置、管理类别（改名不动归属 / 有镜像的类别删除被拒）
   fetch 桩按服务端语义保存状态：/targets 的行与数量由桩里的归属推出来。 */
import {readFileSync} from 'fs';
import assert from 'assert';
import vm from 'vm';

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
  querySelector: () => null, querySelectorAll: () => [],
  createElement: tag => fakeEl(tag),
  createTextNode: text => { POOL.push(String(text)); return {tag:'#text', textContent:String(text)}; },
  addEventListener(){}, body: fakeEl('body'), documentElement: fakeEl('html'), activeElement: null,
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {}; globalThis.removeEventListener = () => {};
globalThis.innerWidth = 1280;
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/target-admin.html'};
globalThis.history = {pushState(){}, replaceState(){}};
globalThis.localStorage = {getItem(){return null;}, setItem(){}, removeItem(){}};
globalThis.confirm = () => true;
globalThis.navigator = {clipboard: {writeText: async () => {}}};
globalThis.requestAnimationFrame = fn => fn();

const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setTimeout(r, 0)); };
const textOf = node => {
  if (!node || typeof node !== 'object') return '';
  if (node.tag === '#text') return node.textContent || '';
  return (node.textContent || '') + (node.children || []).map(textOf).join('');
};
const dialogs = () => document.body.children.filter(n => n.tag === 'dialog' && n.open);
const walk = function* (node) {
  if (!node || typeof node !== 'object') return;
  yield node;
  for (const c of node.children || []) yield* walk(c);
};
const findBtn = (root, text) => {
  for (const n of walk(root)) if (n.tag === 'button' && textOf(n).includes(text)) return n;
  return null;
};
const buttons = (root, text) => [...walk(root)].filter(n => n.tag === 'button' && textOf(n).includes(text));
const findAria = (root, label) => {
  for (const n of walk(root)) if (n._attrs?.['aria-label'] === label) return n;
  return null;
};
// 模拟浏览器：原生下拉先改值再触发 change（假 DOM 不会自己改 node.value）
const choose = (node, value) => { node.value = value; node.dispatch('change', {target:{value}}); };
const count = (text, word) => (text.match(new RegExp(word, 'g')) || []).length;
let passed = 0;
const check = async (label, fn) => { await fn(); passed++; console.log('✓ ' + label); };

vm.runInThisContext(readFileSync('/opt/core-http-bridge/static/platform-ui.js', 'utf-8'), {filename:'platform-ui.js'});
const P = globalThis.Platform;
if (!P?.batchDeleter) throw Error('Platform.batchDeleter 未挂载');

// ── ① batchDeleter：extra ──
await check('extra：不配置时浮条与复选框文案逐字不变', () => {
  const plain = P.batchDeleter({keyOf:r => r.id, labelOf:r => r.name, deleteOne:() => {}});
  const bar = plain.bar(() => {});
  assert(findBtn(bar, '设置类别') === null, '不配置 extra 不应出现附加按钮');
  assert(textOf(bar).includes('勾选要删除的行后批量删除'), '原有空态提示被改动');
  assert(plain.cell({id:'a', name:'甲'}, () => {}).title === '勾选加入批量删除', '原有复选框提示被改动');
});

await check('extra：附加按钮随勾选启用并拿到同一份选中快照', () => {
  const seen = [];
  const rich = P.batchDeleter({keyOf:r => r.id, labelOf:r => r.name, deleteOne:() => {},
    extra:{label:n => '设置类别' + (n ? '（' + n + '）' : ''), run:items => {seen.push(items.map(i => i.id));}}});
  const cell = rich.cell({id:'a', name:'甲'}, () => {});
  assert(cell.title === '勾选加入批量操作', '配置 extra 后复选框提示应为中性文案');
  const idle = rich.bar(() => {});
  assert(textOf(idle).includes('勾选要处理的行，再选择批量操作'), '配置 extra 后空态提示应为中性文案');
  assert(findBtn(idle, '设置类别').disabled === true, '未勾选时附加按钮应置灰');
  assert(findBtn(idle, '删除选中').disabled === true, '原有删除按钮行为不变');
  cell.dispatch('change', {target:{checked:true}});
  const bar = rich.bar(() => {});
  const extra = findBtn(bar, '设置类别');
  assert(textOf(extra) === '设置类别（1）' && extra.disabled === false, '勾选后附加按钮应启用带计数');
  assert(textOf(bar).includes('已选 1 项'), '原有计数提示缺失');
  extra.dispatch('click');
  assert(seen[0][0] === 'a', '附加动作未拿到选中项');
  rich.clear();
});

// ── ② 镜像页 ──
const server = {categories:[{id:'cat-1', name:'漏洞靶标'}, {id:'cat-2', name:'攻击机'}], assign:{}, seq:2};
const ROWS = [{ref:'target-a:v1', size_bytes:1024}, {ref:'target-b:v1', size_bytes:2048}];
const nameOf = id => (server.categories.find(c => c.id === id) || {}).name;
const categoryOf = ref => (nameOf(server.assign[ref]) ? {id:server.assign[ref], name:nameOf(server.assign[ref])} : null);
const view = c => ({id:c.id, name:c.name, count:ROWS.filter(r => server.assign[r.ref] === c.id).length,
  created_at:'2026-12-10 10:00:00'});
const detailOf = url => {                       // 镜像详情（image-services/detail）的最小可用回包
  const ref = decodeURIComponent(url.split('ref=')[1] || '');
  return {catalog_id:'image-' + ref, image_id:'sha256:' + ref.length, image_ref:ref, target_name:'pkg-' + ref,
    target_version:1, state:'applied', revision:1, services:[], imports:[], references:{revisions:[], documents:[]},
    info:{id:'sha256:' + ref.length, tags:[ref], size:1024, platform:'linux/amd64', created:'',
      workdir:'/', entrypoint:[], command:[], ports:[], labels:{}}};
};
const ok = data => ({ok:true, json: async () => ({ok:true, data})});
const CALLS = [];
globalThis.fetch = async (url, init={}) => {
  const method = init.method || 'GET', body = init.body ? JSON.parse(init.body) : undefined;
  if (method === 'POST' && url === '/targets/image/category') {
    CALLS.push(['assign', body]);
    for (const ref of body.refs) { if (body.category_id) server.assign[ref] = body.category_id; else delete server.assign[ref]; }
    return ok({refs:body.refs, category:body.category_id ? {id:body.category_id, name:nameOf(body.category_id)} : null});
  }
  if (method === 'POST' && url === '/targets/categories') {
    CALLS.push(['create', body]);
    const created = {id:'cat-' + (++server.seq), name:body.name};
    server.categories.push(created);
    return ok({...created, count:0});
  }
  if (method === 'POST' && url.startsWith('/targets/categories/')) {
    CALLS.push(['rename', url, body]);
    const c = server.categories.find(x => url.endsWith('/' + x.id));
    c.name = body.name;
    return ok({id:c.id, name:c.name});
  }
  if (method === 'DELETE' && url.startsWith('/targets/categories/')) {
    CALLS.push(['delete', url]);
    const id = url.split('/').pop();
    if (ROWS.some(r => server.assign[r.ref] === id)) return {ok:false, json: async () => ({ok:false, error:{
      code:'CATEGORY_IN_USE', message:'该类别下仍有 2 个镜像，删除被拒：target-a:v1、target-b:v1。请先把这些镜像改派到其他类别或设为未分类。'}})};
    server.categories = server.categories.filter(x => x.id !== id);
    return ok({id});
  }
  if (url.startsWith('/image-services/detail')) return ok(detailOf(url));
  if (url === '/targets/categories') return ok({categories:server.categories.map(view)});
  if (url.startsWith('/targets/manifest/')) return ok({name:'pkg', services:[]});
  if (url.startsWith('/targets')) {                                   // 兜底分支须排在上面各分支之后
    CALLS.push(['list']);
    return ok({images:ROWS.map(r => ({...r, category:categoryOf(r.ref)})), manifests:{}, categories:server.categories.map(view)});
  }
  return ok([]);                                                      // /jobs、导出任务等
};
vm.runInThisContext(readFileSync('/opt/core-http-bridge/static/image-manager.js', 'utf-8'), {filename:'image-manager.js'});
await settle();

const area = () => els['imageInventory'];
const filter = () => findAria(els['app'], '类别');
const bar = () => area().children.find(n => String(n.className).includes('batch-bar'));
const lastCall = () => CALLS[CALLS.length - 1];
const detail = () => dialogs().filter(d => textOf(d).includes('镜像详情')).at(-1);
const openDetail = async ref => {                 // 点某一行的「详情」
  const row = [...walk(area())].find(n => n.tag === 'tr' && textOf(n).includes(ref));
  findBtn(row, '详情').dispatch('click');
  await settle();
  return detail();
};
const assigns = () => CALLS.filter(c => c[0] === 'assign').length;

await check('页面：类别列只显示不可改；筛选下拉带数量与两个入口项', () => {
  assert(area() && area().children.length, '镜像清单未渲染');
  const text = textOf(area());
  assert(textOf(area().children[1].children[0]).includes('类别'), '表头缺「类别」列');
  assert(count(text, '未分类') === 2, '两行应显示未分类：' + text);
  assert([...walk(area())].every(n => n.tag !== 'select'), '表格里不应出现可改的类别下拉');
  for (const expected of ['全部类别', '漏洞靶标（0）', '攻击机（0）', '未分类（2）', '新增类别…', '管理类别…'])
    assert(textOf(els['app']).includes(expected), '筛选项缺失：' + expected);
});

await check('详情里改类别：改了才能保存，保存只发一次请求，表格与数量随之更新', async () => {
  const lists = CALLS.filter(c => c[0] === 'list').length;
  const drawer = await openDetail('target-a:v1');
  assert(drawer && textOf(drawer).includes('基本信息'), '详情弹窗未打开');
  let pick = findAria(drawer, '类别'), save = findBtn(drawer, '保存类别');
  assert(pick && pick.value === '', '详情缺类别下拉，或初值不是未分类');
  const row = [...walk(drawer)].find(n => n.tag === 'tr' && textOf(n.children[0]) === '类别');
  assert(row && findAria(row, '类别') && findBtn(row, '保存类别'), '类别应是「基本信息」表里的一行，下拉和保存都在这一格');
  assert(save.disabled === true, '未改动时保存按钮应置灰');
  choose(pick, 'cat-1');
  assert(save.disabled === false, '改动后保存按钮应可用');
  assert(textOf(drawer).includes('未保存'), '改了没保存应有提示');
  assert(assigns() === 0, '没点保存不应发请求');
  save.dispatch('click');
  await settle();
  assert(lastCall()[0] === 'assign' && JSON.stringify(lastCall()[1]) === JSON.stringify({refs:['target-a:v1'], category_id:'cat-1'}),
    '保存请求不对：' + JSON.stringify(lastCall()));
  assert(assigns() === 1, '保存只应发一次请求');
  assert(textOf(drawer).includes('已保存：漏洞靶标'), '保存后缺提示');
  pick = findAria(drawer, '类别'); save = findBtn(drawer, '保存类别');
  assert(pick.value === 'cat-1' && save.disabled === true, '保存后下拉应停在所选类别，按钮回置灰');
  assert(CALLS.filter(c => c[0] === 'list').length === lists, '保存类别不应重拉整页');
  assert(count(textOf(area()), '漏洞靶标') === 1 && textOf(els['app']).includes('漏洞靶标（1）'), '表格与数量未更新');
});

await check('详情里改了没保存：关闭要先确认，选回已保存的值才能直接关', async () => {
  const drawer = await openDetail('target-a:v1');
  choose(findAria(drawer, '类别'), 'cat-2');                          // 改了但不保存
  const asked = [];
  globalThis.confirm = q => { asked.push(q); return false; };
  findBtn(drawer, '关闭').dispatch('click');
  assert(asked.length === 1, '有未保存的类别改动时关闭应先确认');
  assert(assigns() === 1, '关闭不得代替保存');
  choose(findAria(drawer, '类别'), 'cat-1');                          // 选回已保存的值
  findBtn(drawer, '关闭').dispatch('click');
  globalThis.confirm = () => true;
  assert(asked.length === 1, '没有未保存改动时不应再确认');
});

await check('筛选：按类别与未分类，可与名称搜索叠加', async () => {
  choose(filter(), '__none__');
  assert(textOf(area()).includes('target-b:v1') && !textOf(area()).includes('target-a:v1'), '未分类筛选不对');
  assert(textOf(area()).includes('匹配 1 / 2 个镜像 · 类别：未分类'), '筛选提示缺失');
  choose(filter(), 'cat-1');
  assert(textOf(area()).includes('target-a:v1') && !textOf(area()).includes('target-b:v1'), '按类别筛选不对');
  assert(filter().value === 'cat-1', '筛选下拉未保持所选类别');
  const search = findAria(els['app'], '搜索镜像（名称 / 标签）');
  search.value = 'target-b';
  search.dispatch('input', {target:{value:'target-b'}});            // 名称与类别两个条件取与
  assert(textOf(area()).includes('匹配 0 / 2 个镜像 · 类别：漏洞靶标'), '名称与类别未叠加：' + textOf(area()));
  assert(textOf(area()).includes('暂无记录'), '空结果缺占位');
  search.value = '';
  search.dispatch('input', {target:{value:''}});
  choose(filter(), '');
  assert(textOf(area()).includes('target-a:v1') && textOf(area()).includes('target-b:v1'), '恢复全部后行不全');
});

await check('详情里的「新增类别…」：入口项不发请求，创建后该镜像归入新类别', async () => {
  const before = CALLS.length;
  const drawer = await openDetail('target-b:v1');
  choose(findAria(drawer, '类别'), '__new__');
  await settle();
  assert(CALLS.length === before, '选到入口项不得发请求');
  assert(findAria(drawer, '类别').value === '', '入口项不得留在下拉上');
  const box = dialogs().at(-1);
  assert(box && textOf(box).includes('新增类别'), '新增类别弹窗未打开');
  findAria(box, '类别名称').value = '新类别';
  findBtn(box, '创建').dispatch('click');
  await settle();
  const tail = CALLS.slice(-2).map(c => c[0] + ':' + JSON.stringify(c[c.length - 1]));
  assert(tail[0] === 'create:' + JSON.stringify({name:'新类别'}), '未先创建类别：' + tail);
  assert(tail[1] === 'assign:' + JSON.stringify({refs:['target-b:v1'], category_id:'cat-3'}), '未把该镜像归入新类别：' + tail);
  assert(findAria(drawer, '类别').value === 'cat-3', '详情下拉未刷新为新类别');
  assert(textOf(els['app']).includes('新类别（1）') && count(textOf(area()), '新类别') === 1, '表格与数量未更新');
});

await check('批量设置类别：浮条按钮带计数，弹窗列清单，完成后清空勾选', async () => {
  findAria(area(), '全选本列表').dispatch('change', {target:{checked:true}});
  const extra = findBtn(bar(), '设置类别');
  assert(textOf(extra) === '设置类别（2）' && extra.disabled === false, '批量条附加按钮不对');
  assert(findBtn(bar(), '删除选中（2）'), '原有删除按钮缺失');
  extra.dispatch('click');
  const box = dialogs().at(-1);
  assert(textOf(box).includes('将把以下 2 个镜像') && textOf(box).includes('target-a:v1') && textOf(box).includes('target-b:v1'), '批量弹窗清单缺失');
  const beforeEmpty = CALLS.length;
  findBtn(box, '确认设置').dispatch('click');
  await settle();
  assert(CALLS.length === beforeEmpty, '未选类别时不应提交');
  const errorLine = [...walk(box)].find(n => String(n.className) === 'notice error');
  assert(errorLine && textOf(errorLine) === '请选择类别', '未选类别应就地提示');
  findAria(box, '类别').value = 'cat-2';
  findBtn(box, '确认设置').dispatch('click');
  await settle();
  assert(lastCall()[0] === 'assign' && JSON.stringify(lastCall()[1]) === JSON.stringify({refs:['target-a:v1', 'target-b:v1'], category_id:'cat-2'}), '批量载荷不对：' + JSON.stringify(lastCall()));
  assert(count(textOf(area()), '攻击机') === 2, '两行未同时更新：' + textOf(area()));
  assert(findBtn(bar(), '删除选中').disabled === true, '完成后勾选未清空');
  assert(textOf(els['app']).includes('攻击机（2）'), '数量未更新');
});

await check('管理类别…：筛选入口不改筛选；改名不动归属', async () => {
  const before = CALLS.length;
  choose(filter(), '__manage__');
  assert(filter().value === '' && CALLS.length === before, '入口项不得改筛选、不得发请求');
  const box = dialogs().at(-1);
  assert(box && textOf(box).includes('管理类别'), '管理类别弹窗未打开');
  assert(textOf(box).includes('攻击机') && textOf(box).includes('2'), '管理表缺类别或镜像数');
  buttons(box, '改名')[1].dispatch('click');                        // 第二行 = 攻击机
  const rename = dialogs().at(-1);
  assert(textOf(rename).includes('改名 · 攻击机'), '改名弹窗未打开');
  findAria(rename, '类别名称').value = '红队靶机';
  findBtn(rename, '保存').dispatch('click');
  await settle();
  assert(lastCall()[0] === 'rename' && lastCall()[1] === '/targets/categories/cat-2' && lastCall()[2].name === '红队靶机', '改名请求不对：' + JSON.stringify(lastCall()));
  assert(textOf(els['app']).includes('红队靶机（2）') && count(textOf(area()), '红队靶机') === 2, '改名后归属应保持（仍 2 个）');
  assert(textOf(box).includes('红队靶机'), '管理表未刷新显示新名');
});

await check('管理类别…：有镜像的类别删除被拒并就地显示原因，空类别可删', async () => {
  const manage = dialogs().filter(d => textOf(d).includes('管理类别')).at(-1);   // 上一步打开的管理弹窗
  buttons(manage, '删除')[1].dispatch('click');                      // 第二行 = 红队靶机：仍有 2 个镜像
  await settle();
  assert(textOf(manage).includes('仍有 2 个镜像') && textOf(manage).includes('改派'), '409 原因未就地显示');
  assert(server.categories.some(c => c.id === 'cat-2'), '被拒的类别不得被删');
  buttons(manage, '删除')[0].dispatch('click');                      // 第一行 = 漏洞靶标：0 个镜像
  await settle();
  assert(lastCall()[0] === 'delete' && lastCall()[1] === '/targets/categories/cat-1', '空类别应可删：' + JSON.stringify(lastCall()));
  assert(!textOf(manage).includes('漏洞靶标'), '管理表未移除已删类别');
  assert(!textOf(els['app']).includes('漏洞靶标'), '页面词表未刷新');
});

console.log('\n全部通过（' + passed + ' 项）');
