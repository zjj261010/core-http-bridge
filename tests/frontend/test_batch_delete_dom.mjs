/* mock-DOM 整页测试：批量删除通用件（platform-ui.batchDeleter）+ 四页接入。
   抓的是 new Function 查不出的运行时错与交互链断点：
   ① 通用件单元行为（勾选/全选/浮条/确认弹窗硬要求/部分成功汇总/关闭清理）
   ② 镜像页集成（imageTable 选择列 + 批量条 + 确认→执行→汇总）
   ③ 节点模板页集成（templateTable 选择列）
   ④ 容器页原生实现（ctPick/ctAll/ctBatchAsk/ctBatchGo 全链） */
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
const detach = list => { for (const c of list) if (c?.parentNode) { const at = c.parentNode.children.indexOf(c); if (at >= 0) c.parentNode.children.splice(at, 1); } };
const fakeEl = tag => {
  const node = Object.assign(new FakeNode(), {
    tag, children: [], textContent: '', className: '', value: '', disabled: false, title: '', hidden: false,
    dataset: {}, style: {}, files: [], isConnected: true, open: true, parentNode: null, cells: [],
    classList: {add(){}, remove(){}, toggle(){}, contains(){return false}},
    _attrs: {}, setAttribute(k, v){node._attrs[k] = String(v);}, getAttribute(k){return node._attrs[k] ?? null;}, removeAttribute(k){delete node._attrs[k];},
    innerHTML: '',
    append(...k){node.children.push(...k.flat().filter(Boolean));},
    prepend(...k){node.children.unshift(...k.flat().filter(Boolean));},
    // 表体行级操作（容器页就地更新用）：维护 parentNode，模拟浏览器集合语义；rows 只认 <tr>（见下方 defineProperty）
    replaceChildren(...k){detach(node.children);node.children = k.flat().filter(Boolean);node.children.forEach(c => {c.parentNode = node;});},
    insertBefore(child, ref){if(child.parentNode)detach([child]);child.parentNode = node;const at = ref ? node.children.indexOf(ref) : -1;if (at < 0) node.children.push(child); else node.children.splice(at, 0, child);return child;},
    hasChildNodes(){return node.children.length > 0;},
    contains(){return false;},
    addEventListener(type, fn){ (node._listeners ??= {})[type] ??= []; node._listeners[type].push(fn); },
    removeEventListener(){},
    dispatch(type, event={}){ event.currentTarget ??= node; event.target ??= node; for(const fn of (node._listeners?.[type]||[]).slice()) fn(event); },
    remove(){if(this.parentNode){detach([this]);this.parentNode = null;}}, scrollIntoView(){}, focus(){}, click(){node.dispatch('click');}, closest(){return null;},
    querySelector(){return null;}, querySelectorAll(){return [];},
    showModal(){}, close(){}, select(){}, setSelectionRange(){}, reportValidity(){return true},
  });
  node.__isFakeEl = true;
  Object.defineProperty(node, 'rows', {get: () => node.children.filter(c => c.tag === 'tr')});
  return new Proxy(node, {
    set(obj, prop, val){
      // <tr>.innerHTML = "<td>…</td>…"：按浏览器语义拆出 cells（每格一个假 td，innerHTML 取格内片段；
      // 首格的 <input> 单独建成假节点，querySelector('input') 可取到、checked 可读写）
      if (prop === 'innerHTML' && obj.tag === 'tr' && typeof val === 'string') {
        obj.cells = [...val.matchAll(/<td([^>]*)>([\s\S]*?)<\/td>/g)].map(m => {
          const td = fakeEl('td'); td.innerHTML = m[2];
          if (/<input\b/.test(m[2])) { const input = Object.assign(new FakeNode(), {checked: /\bchecked\b/.test(m[2])}); td.querySelector = sel => sel === 'input' ? input : null; }
          return td;
        });
      }
      if(prop==='textContent' && typeof val==='string') POOL.push(val); obj[prop]=val; return true; },
    // esc()（containers 页）读 innerHTML——未显式赋值时回退 textContent，近似浏览器序列化行为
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
const findBtn = (root, text) => {
  const walk = node => {
    if (!node || typeof node !== 'object') return null;
    if (node.tag === 'button' && textOf(node).includes(text)) return node;
    for (const c of node.children || []) { const hit = walk(c); if (hit) return hit; }
    return null;
  };
  return walk(root);
};
const findAria = (root, label) => {
  const walk = node => {
    if (!node || typeof node !== 'object') return null;
    if (node._attrs?.['aria-label'] === label) return node;
    for (const c of node.children || []) { const hit = walk(c); if (hit) return hit; }
    return null;
  };
  return walk(root);
};
let passed = 0;
const check = async (label, fn) => { await fn(); passed++; console.log('✓ ' + label); };

vm.runInThisContext(readFileSync('/opt/core-http-bridge/static/platform-ui.js', 'utf-8'), {filename:'platform-ui.js'});
const P = globalThis.Platform;
if (!P?.batchDeleter) throw Error('Platform.batchDeleter 未挂载');

// ── ① 通用件单元行为 ──
const calls = [];
const rows = [{id:'a', name:'甲'}, {id:'b', name:'乙'}, {id:'c', name:'丙', locked:true}];
const b = P.batchDeleter({
  keyOf:r => r.id, labelOf:r => r.name,
  deletable:r => r.locked ? '被引用锁定' : '',
  deleteOne:r => {calls.push(r.id); return r.id === 'b' ? Promise.reject(Error('被引用锁定')) : Promise.resolve();},
  done:() => {calls.push('done');},
});

await check('cell：可删行可选、锁定行禁用带原因', () => {
  const cell = b.cell(rows[0], () => {});
  assert(cell._attrs['aria-label'] === '选中 甲', 'aria-label 缺失');
  assert(cell.title === '勾选加入批量删除', 'title 不对');
  assert(cell._attrs.checked === 'false', '初始未选中态缺失');
  const locked = b.cell(rows[2], () => {});
  assert(locked.disabled === true && locked.title === '被引用锁定', '锁定行应禁用并说明原因');
});

await check('bar：固化按钮——未选中禁用无计数，勾选后启用带计数', () => {
  const empty = b.bar(() => {});
  assert(empty, '删除选中按钮应常驻（固化）');
  const emptyBtn = findBtn(empty, '删除选中');
  assert(emptyBtn.disabled === true, '未勾选时按钮应置灰');
  assert(textOf(empty).includes('勾选要删除的行'), '空态提示缺失');
  // 2026-12-15 定稿：删除选中全站统一红字描边，不再与主按钮同色
  assert(String(emptyBtn.className).includes('danger') && !String(emptyBtn.className).includes('primary'), '删除选中应为 danger 描边：' + emptyBtn.className);
  const cell = b.cell(rows[0], () => {});
  cell.dispatch('change', {target:{checked:true}});
  const bar = b.bar(() => {});
  const btn = findBtn(bar, '删除选中');
  assert(btn.disabled === false && textOf(bar).includes('已选 1 项'), '勾选后应启用并计数');
  assert(!textOf(bar).includes('取消选择'), '不应再有「取消选择」按钮');
  b.clear();
});

await check('bar：列表没有任何可勾选行时整条隐藏（rowCount），有行时常驻', () => {
  let count = 0;
  const sparse = P.batchDeleter({keyOf:r => r.id, labelOf:r => r.name, rowCount:() => count, deleteOne:() => Promise.resolve()});
  const hidden = sparse.bar(() => {});
  assert(hidden.hidden === true, 'rowCount=0 时批量条应隐藏');
  count = 2;
  const shown = sparse.bar(() => {});
  assert(!shown.hidden && findBtn(shown, '删除选中'), '有行时批量条应恢复');
  const always = P.batchDeleter({keyOf:r => r.id, labelOf:r => r.name, deleteOne:() => Promise.resolve()});
  assert(!always.bar(() => {}).hidden, '未传 rowCount 的调用处保持原行为（始终显示）');
});

await check('headCell 全选：跳过锁定行、全选态正确', () => {
  const head = b.headCell(rows, () => {});
  assert(head._attrs.checked === 'false', '初始不应全选');
  head.dispatch('change', {target:{checked:true}});
  const head2 = b.headCell(rows, () => {});
  assert(head2._attrs.checked === 'true', '全选后应显示全选态');
  assert(findBtn(b.headCell(rows, () => {}) && b.bar(() => {}), '删除选中').disabled === false, '全选后按钮应启用');
  // 锁定行未进选中集
  head2.dispatch('change', {target:{checked:false}});
  assert(findBtn(b.bar(() => {}), '删除选中').disabled === true, '清空后按钮应回置灰');
});

await check('★ 确认弹窗硬要求：确认前不执行任何删除', () => {
  b.cell(rows[0], () => {}).dispatch('change', {target:{checked:true}});
  const before = calls.length;
  const cell = b.cell(rows[0], () => {});
  // 直接触发 run（bar 内部才接 run——这里经浮条按钮模拟）
  const bar = b.bar(() => {});
  const delBtn = findBtn(bar, '删除选中');
  assert(delBtn, '浮条缺删除按钮');
  delBtn.dispatch('click');
  const box = dialogs().at(-1);
  assert(box && textOf(box).includes('确认批量删除'), '确认弹窗未弹出');
  assert(textOf(box).includes('将删除以下 1 项') && textOf(box).includes('甲'), '确认清单缺失');
  assert(calls.length === before, '确认前不得执行删除');
  box.dispatch('close');           // 取消路径：直接关闭
  POOL.length = 0;
});

await check('确认后逐项执行 + 部分失败汇总 + 关闭清理', async () => {
  b.headCell(rows, () => {}).dispatch('change', {target:{checked:true}});   // 甲乙丙(丙禁用跳过)
  const bar = b.bar(() => {});
  findBtn(bar, '删除选中').dispatch('click');
  const box = dialogs().at(-1);
  assert(textOf(box).includes('受保护'), '确认弹窗缺保护说明');
  findBtn(box, '确认删除').dispatch('click');
  for (let i = 0; i < 8; i++) await new Promise(r => setTimeout(r, 0));
  const result = dialogs().at(-1);
  assert(result !== box, '结果弹窗未弹出');
  const text = textOf(result);
  assert(text.includes('成功 1 / 失败 1'), '汇总数字不对：' + text);
  assert(text.includes('乙：被引用锁定'), '失败项未列原因');
  result.dispatch('close');        // 关闭 → 清空选中 + done 回调
  await settle();
  assert(findBtn(b.bar(() => {}), '删除选中').disabled === true, '关闭结果弹窗后选中应清空（按钮回置灰）');
  assert(calls.includes('done'), '关闭后未触发刷新回调');
  assert(calls.includes('a') && !calls.includes('c'), '执行清单不对：' + calls);
});

// ── ② 镜像页集成 ──
const DELETES = [];
globalThis.fetch = async (url, init={}) => {
  if (init.method === 'POST' && url.includes('/targets/image/delete')) { DELETES.push(JSON.parse(init.body).ref); return {ok:true, json: async () => ({ok:true})}; }
  if (url.startsWith('/targets') && !url.includes('registry')) return {ok:true, json: async () => ({ok:true, data:{images:[
    {ref:'target-a:v1', size_bytes:1024}, {ref:'target-b:v1', size_bytes:2048}], manifests:{}}})};
  if (url.startsWith('/jobs')) return {ok:true, json: async () => ({ok:true, data:[]})};
  if (url.startsWith('/image-services/exports')) return {ok:true, json: async () => ({ok:true, data:[]})};
  return {ok:true, json: async () => ({ok:true, data:[]})};
};
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/target-admin.html'};
vm.runInThisContext(readFileSync('/opt/core-http-bridge/static/image-manager.js', 'utf-8'), {filename:'image-manager.js'});
await settle();

await check('镜像页：选择列 + 全选 + 浮条出现', () => {
  const area = els['imageInventory'];
  assert(area && area.children.length, '镜像清单未渲染');
  const all = findAria(area, '全选本列表');
  assert(all, '镜像表缺全选框');
  all.dispatch('change', {target:{checked:true}});
  assert(POOL.includes('已选 2 项'), '批量条未出现/计数不对：' + POOL.filter(t => t.includes('已选')).join('|'));
});

await check('镜像页：确认→执行→删除接口逐项调用→汇总', async () => {
  const bar = els['imageInventory'].children.find(n => String(n.className).includes('batch-bar'));
  findBtn(bar, '删除选中').dispatch('click');
  const box = dialogs().at(-1);
  assert(textOf(box).includes('target-a:v1') && textOf(box).includes('target-b:v1'), '确认清单缺镜像名');
  findBtn(box, '确认删除').dispatch('click');
  for (let i = 0; i < 10; i++) await new Promise(r => setTimeout(r, 0));
  assert(DELETES.includes('target-a:v1') && DELETES.includes('target-b:v1'), '删除接口未逐项调用：' + DELETES);
  const result = dialogs().at(-1);
  assert(textOf(result).includes('成功 2 / 失败 0'), '镜像页汇总不对：' + textOf(result));
  result.dispatch('close');
  await settle();
});

// ── ③ 节点模板页集成 ──
globalThis.NativeServices = {readCatalog: async () => []};
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/instances.html'};
globalThis.fetch = async (url) => {
  if (url.startsWith('/instances')) return {ok:true, json: async () => ({ok:true, data:[
    {name:'tpl-a', runtime_type:'docker', image_tag:'target-a:v1', services:[], version:2},
    {name:'tpl-b', runtime_type:'docker', image_tag:'target-b:v1', services:[], version:2}]})};
  if (url.startsWith('/targets/registry')) return {ok:true, json: async () => ({ok:true, data:[]})};
  if (url.startsWith('/targets')) return {ok:true, json: async () => ({ok:true, data:{images:[], manifests:{}}})};
  return {ok:true, json: async () => ({ok:true, data:[]})};
};
vm.runInThisContext(readFileSync('/opt/core-http-bridge/static/template-manager.js', 'utf-8'), {filename:'template-manager.js'});
await settle();

await check('节点模板页：选择列渲染 + 勾选出现批量条', () => {
  const all = findAria(els['app'], '全选本列表');
  assert(all, '模板表缺全选框');
  all.dispatch('change', {target:{checked:true}});
  assert(POOL.includes('已选 2 项'), '模板页批量条未出现');
  const cell = findAria(els['app'], '选中 tpl-a');
  assert(cell, '模板行选择框缺失');
});

// ── ④ 容器页（原生实现，非 Platform）──
els['ctBatchBar'] = els['ctBatchBar'] || fakeEl('div#ctBatchBar');
els['batchBody'] = els['batchBody'] || fakeEl('div#batchBody');
els['ctAll'] = els['ctAll'] || fakeEl('input#ctAll');
els['batchGo'] = els['batchGo'] || fakeEl('button#batchGo');
const CT_DELETE = [];
globalThis.location = {protocol:'http:', host:'localhost:8080', pathname:'/static/containers.html'};
globalThis.fetch = async (url, init={}) => {
  if (init.method === 'DELETE' && url.startsWith('/containers/standalone/')) {
    const name = decodeURIComponent(url.split('/').at(-1));
    if (name === 'standalone-busy') throw Error('容器正被占用');
    CT_DELETE.push(name);
    return {ok:true, json: async () => ({ok:true, data:{}})};
  }
  if (url.startsWith('/containers/standalone')) return {ok:true, json: async () => ({ok:true, data:[
    {name:'standalone-a', image:'img:a', status:'Up 2 minutes'},
    {name:'standalone-busy', image:'img:b', status:'Up 3 minutes'}]})};
  return {ok:true, json: async () => ({ok:true, data:[]})};
};
// 容器页脚本是 HTML 内联的第二个 <script>——提取后执行（第一个是 embedded 标记）
const html = readFileSync('/opt/core-http-bridge/static/containers.html', 'utf-8');
const blocks = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi)].map(m => m[1]);
vm.runInThisContext(blocks.at(-1), {filename:'containers-inline.js'});
await settle();

await check('容器页：勾选 → 浮条 → 确认弹窗内容', () => {
  const pick = {getAttribute:() => 'standalone-a', checked:true};
  globalThis.ctPick(pick);
  const busy = {getAttribute:() => 'standalone-busy', checked:true};
  globalThis.ctPick(busy);
  const bar = els['ctBatchBar'];
  assert(bar.innerHTML.includes('已选 2 项'), '容器页浮条不对：' + bar.innerHTML);
  globalThis.ctBatchAsk();
  assert(els['batchBody'].innerHTML.includes('将删除以下 2 个容器'), '确认内容缺失');
  assert(els['batchBody'].innerHTML.includes('standalone-a'), '确认清单缺容器名');
  assert(els['batchBody'].innerHTML.includes('强制删除'), '缺运行中容器强删提示');
});

await await check('容器页：确认后逐项执行，失败项列原因', async () => {
  globalThis.ctBatchGo();
  for (let i = 0; i < 10; i++) await new Promise(r => setTimeout(r, 0));
  assert(CT_DELETE.includes('standalone-a'), '成功项未调用删除');
  // standalone-busy 的 DELETE 已发起并被 mock 拒绝（异常即证明尝试过）——失败须进汇总
  const body = els['batchBody'].innerHTML;
  assert(body.includes('成功 1 / 失败 1'), '容器页汇总不对：' + body);
  assert(body.includes('standalone-busy') && body.includes('容器正被占用'), '失败项/原因未展示：' + body);
});

await check('容器页：轮询刷新就地更新——行节点复用、勾选态保留、状态单元格跟随、消失的容器只删自己那行', async () => {
  // 2026-12-15 用户报障「有容器时刷新闪烁」：轮询不得重建表体
  const tb = els['ctList'];
  const first = tb.rows.slice();
  assert(first.length === 2, '容器行数不对：' + first.length);
  assert(first[0].cells.length === 5 && first[0].cells[1].innerHTML === 'standalone-a', '行未按 <td> 拆出单元格：' + first.map(r => r.cells.length));
  const tick = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setTimeout(r, 0)); };
  globalThis.ctPick({getAttribute:() => 'standalone-a', checked:true});
  globalThis.loadContainers();
  await tick();
  let rows = tb.rows;
  assert(rows.length === 2 && rows[0] === first[0] && rows[1] === first[1], '轮询不应重建行节点');
  assert(rows[0].cells[0].querySelector('input').checked === true, '勾选态应同步到复选框');
  assert(rows[1].cells[0].querySelector('input').checked === false, '未勾选的行不应被勾上');
  // 接口顺序变化 + 状态翻转：同一批节点按新顺序就位，只改变化的单元格
  const listFetch = globalThis.fetch;
  const withList = items => async (url, init={}) => url.startsWith('/containers/standalone') && init.method !== 'DELETE'
    ? {ok:true, json: async () => ({ok:true, data:items})} : listFetch(url, init);
  globalThis.fetch = withList([{name:'standalone-busy', image:'img:b', status:'Exited (0) 5 seconds ago'}, {name:'standalone-a', image:'img:a', status:'Up 2 hours'}]);
  globalThis.loadContainers();
  await tick();
  rows = tb.rows;
  assert(rows.length === 2 && rows[0] === first[1] && rows[1] === first[0], '顺序变化应移动同一批行节点而非重建');
  assert(rows[0].cells[3].innerHTML.includes('Exited') && rows[0].cells[3].innerHTML.includes('down'), '状态单元格未跟随：' + rows[0].cells[3].innerHTML);
  assert(rows[0].cells[4].innerHTML.includes('启动') && !rows[0].cells[4].innerHTML.includes('停止'), '操作列未随运行状态切换');
  assert(rows[0].cells[0].querySelector('input').checked === false, '状态更新不应改动复选框');
  // 容器消失：只删那一行；回来时按顺序插回，仍是原节点
  globalThis.fetch = withList([{name:'standalone-a', image:'img:a', status:'Up 2 hours'}]);
  globalThis.loadContainers();
  await tick();
  rows = tb.rows;
  assert(rows.length === 1 && rows[0] === first[0], '消失的容器应只删自己那一行');
  globalThis.fetch = listFetch;
  globalThis.ctPick({getAttribute:() => 'standalone-a', checked:false});
  globalThis.loadContainers();
  await tick();
  assert(tb.rows.length === 2 && tb.rows[0] === first[0] && tb.rows[1] !== first[1], '回来时应回到两行：未消失的行仍复用、重新出现的是新行');
});

await check('容器页：停止进行中——不重复发起、状态显示「停止中…」、操作置灰；轮询不解锁；完成后恢复；后端 409 文案进提示', async () => {
  // 2026-12-15 用户反馈：停止可能要等 docker 10s 宽限期，期间容易重复点停止或点到别的按钮
  const tb = els['ctList'];
  const tick = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setTimeout(r, 0)); };
  let stops = 0, reject = false, release;
  const gate = new Promise(r => { release = r; });
  const listFetch = globalThis.fetch;
  const stopGate = (pending, respond) => async (url, init={}) => {
    if (init.method === 'POST' && /\/containers\/standalone\/[^/]+\/stop$/.test(url)) { stops++; return pending.then(respond); }
    return listFetch(url, init);
  };
  globalThis.fetch = stopGate(gate, () => reject
    ? {status:409, json: async () => ({ok:false, error:{code:'CONTAINER_BUSY', message:'容器 standalone-a 正在停止，请等待完成后再操作'}})}
    : {status:200, json: async () => ({ok:true, data:{name:'standalone-a'}})});
  POOL.length = 0;
  const row = tb.rows[0];
  globalThis.ctStop('standalone-a');
  globalThis.ctStop('standalone-a');                                   // 第二次点击：不发请求、只提示
  globalThis.openExec('standalone-a');                                 // 进行中不开 exec
  assert(stops === 1, '进行中不应重复发起停止：' + stops);
  assert(row.cells[3].innerHTML.includes('停止中') && row.cells[3].innerHTML.includes('wait'), '状态应显示停止中：' + row.cells[3].innerHTML);
  assert(row.cells[4].innerHTML.includes('off') && row.cells[4].innerHTML.includes('aria-disabled') && !row.cells[4].innerHTML.includes('onclick'), '操作列应置灰且不可点：' + row.cells[4].innerHTML);
  assert(POOL.filter(t => String(t).includes('正在停止，请稍候')).length === 2, '重复点击/开 exec 应提示正在进行中：' + POOL.filter(t => String(t).includes('正在')).join('|'));
  assert(document.getElementById('execBar').style.display !== 'flex', '进行中不应打开 exec 栏');
  globalThis.loadContainers();
  await tick();
  assert(tb.rows[0] === row && row.cells[3].innerHTML.includes('停止中'), '轮询不得解除进行中状态');
  release();
  await tick();
  assert(tb.rows[0] === row && row.cells[3].innerHTML.includes('Up') && row.cells[4].innerHTML.includes('onclick'), '完成后应恢复状态与操作：' + row.cells[3].innerHTML);
  // 另一页面/接口并发：后端 409 CONTAINER_BUSY → 文案进提示，行恢复
  reject = true;
  let release2; const gate2 = new Promise(r => { release2 = r; });
  globalThis.fetch = stopGate(gate2, () => ({status:409, json: async () => ({ok:false, error:{code:'CONTAINER_BUSY', message:'容器 standalone-a 正在停止，请等待完成后再操作'}})}));
  POOL.length = 0;
  globalThis.ctStop('standalone-a');
  release2();
  await tick();
  assert(POOL.some(t => String(t).includes('容器 standalone-a 正在停止，请等待完成后再操作')), '409 文案应进提示：' + POOL.join('|'));
  assert(row.cells[3].innerHTML.includes('Up') && row.cells[4].innerHTML.includes('onclick'), '409 后行应恢复可操作：' + row.cells[4].innerHTML);
  globalThis.fetch = listFetch;
});

await await check('容器页：空列表隐藏批量条，有行时恢复', async () => {
  assert(els['ctBatchBar'].style.display === 'flex', '有容器时批量条应显示');
  const listFetch = globalThis.fetch;
  globalThis.fetch = async (url, init={}) => url.startsWith('/containers/standalone') && init.method !== 'DELETE'
    ? {ok:true, json: async () => ({ok:true, data:[]})} : listFetch(url, init);
  globalThis.loadContainers();
  for (let i = 0; i < 10; i++) await new Promise(r => setTimeout(r, 0));
  assert(els['ctBatchBar'].style.display === 'none', '空列表时批量条应隐藏');
  globalThis.fetch = listFetch;
});

console.log('\n全部通过（' + passed + ' 项）');
