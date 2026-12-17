/* 旧浏览器兼容垫片（内网 Chromium<98；2026-11-27 现场 structuredClone 报错引入）。
   platform-ui.js 为全站首个脚本，垫片在此一处覆盖所有页面。数据均为 JSON 系，深拷贝回退安全。 */
if (typeof structuredClone !== 'function') window.structuredClone = value => JSON.parse(JSON.stringify(value));
if (!Array.prototype.at) Object.defineProperty(Array.prototype, 'at', {value(n){n = Math.trunc(n) || 0; return this[n < 0 ? this.length + n : n];}, writable: true, configurable: true});
if (!Object.hasOwn) Object.hasOwn = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
if (!Object.fromEntries) Object.fromEntries = entries => Object.assign({}, ...Array.from(entries, ([k, v]) => ({[k]: v})));
if (!Element.prototype.replaceChildren) Element.prototype.replaceChildren = function (...children) { while (this.firstChild) this.removeChild(this.firstChild); this.append(...children); };

/* Native controls shared by resource and topology editors. */
window.Platform = (() => {
  'use strict';
  const clone = value => structuredClone(value);
  const dirtyEditors = new Set();
  let leaving = false;
  function guardNavigation(isDirty, question = '存在尚未保存的修改，离开后将丢失，是否放弃？') {
    const editor = {isDirty, question}; dirtyEditors.add(editor);
    return () => dirtyEditors.delete(editor);
  }
  function confirmLeave() {
    const pending = [...dirtyEditors].filter(editor => editor.isDirty());
    return !pending.length || confirm(pending[pending.length - 1].question);
  }
  window.addEventListener('beforeunload', event => {
    if (!leaving && [...dirtyEditors].some(editor => editor.isDirty())) {event.preventDefault(); event.returnValue = '';}
  });
  window.addEventListener('pageshow', () => {leaving = false;});
  window.addEventListener('message', event => {
    if (event.origin !== location.origin || event.source !== window.parent || event.data?.type !== 'editor-navigation-request') return;
    const allowed = confirmLeave(); if (allowed) leaving = true;
    window.parent.postMessage({type:allowed ? 'editor-navigation-approved' : 'editor-navigation-denied', target:event.data.target, requestId:event.data.requestId}, location.origin);
  });
  document.addEventListener('click', event => {
    const link = event.target.closest?.('nav a[href]');
    if (!link || event.defaultPrevented || link.target === '_blank' || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
    if (!confirmLeave()) event.preventDefault(); else leaving = true;
  });
  function workspaceContext(value) {
    const key = 'core-bridge-runtime-context';
    try {
      if (arguments.length) {if (value) sessionStorage.setItem(key, JSON.stringify(value)); else sessionStorage.removeItem(key); return value;}
      return JSON.parse(sessionStorage.getItem(key) || 'null');
    } catch {return null;}
  }
  function replace(node, ...children) {node.replaceChildren(...children.flat(Infinity).filter(child => child !== null && child !== undefined && child !== false));}
  // 轮询列表"不整表重建"口径的通用件（容器页 2026-12-15 首做，12-17 抽出来给监测页用）：
  // keyedRows——表体按键就地更新：行元素按键复用，单元格内容变了才写；新键建行、消失的键删行、按接口顺序就位。
  //   attrs 是每列 <td> 的属性串（如 ' class="mono"'）；返回 键 → <tr> 的 Map（也挂在 tbody._keyedRows 上）。
  // syncSelect——下拉选项就地同步：值 + 文字都没变就一个节点都不动（返回 false）；变了才增删改并按给定顺序就位；
  //   下拉正被操作（有焦点）时这一轮不动，免得把展开的列表关掉。
  function keyedRows(tbody, items, keyOf, cellsOf, attrs = []) {
    const rows = tbody._keyedRows || (tbody._keyedRows = new Map());
    const keys = new Set(items.map(keyOf));
    // ① 先删不再有的行；② 新键建行（先不入 DOM）、旧键就地更新单元格；③ 按新顺序逐行放到上一行的后面——
    //   相对顺序没变的行不会被移动（先删后插也让"中间插一行"不再牵动后面的行）
    rows.forEach((tr, key) => { if (!keys.has(key)) { tr.remove(); rows.delete(key); } });
    items.forEach(item => {
      const key = keyOf(item), cells = cellsOf(item);
      let tr = rows.get(key);
      if (!tr) {
        tr = document.createElement('tr');
        tr.innerHTML = cells.map((cell, k) => '<td' + (attrs[k] || '') + '>' + cell + '</td>').join('');
        rows.set(key, tr);
      } else cells.forEach((cell, k) => { if (tr.cells[k] && tr.cells[k].innerHTML !== cell) tr.cells[k].innerHTML = cell; });
    });
    let anchor = null;
    items.forEach(item => {
      const tr = rows.get(keyOf(item));
      const place = anchor ? anchor.nextSibling : tbody.rows[0];
      if (place !== tr) tbody.insertBefore(tr, place || null);
      anchor = tr;
    });
    return rows;
  }
  function syncSelect(select, options) {
    const current = Array.from(select.options);
    const same = current.length === options.length && options.every(([value, text], index) => current[index].value === value && current[index].textContent === text);
    if (same || document.activeElement === select) return false;
    const wanted = new Set(options.map(([value]) => value));
    current.forEach(option => { if (!wanted.has(option.value)) option.remove(); });
    let anchor = null;
    options.forEach(([value, text]) => {
      let option = Array.from(select.options).find(item => item.value === value);
      if (!option) { option = document.createElement('option'); option.value = value; option.textContent = text; }
      else if (option.textContent !== text) option.textContent = text;
      const place = anchor ? anchor.nextSibling : select.firstChild;
      if (place !== option) select.insertBefore(option, place);
      anchor = option;
    });
    return true;
  }
  function bytes(value) {
    if (!Number.isFinite(value) || value < 0) return '暂不可用';
    const units = ['B','KiB','MiB','GiB','TiB']; let index = 0;
    while (value >= 1024 && index < units.length - 1) {value /= 1024; index++;}
    return value.toFixed(index ? 1 : 0) + ' ' + units[index];
  }
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (value !== undefined && value !== null) {
        if (key in node && !key.startsWith('aria-') && key !== 'role') node[key] = value;
        else node.setAttribute(key, value);
      }
    }
    children.flat(Infinity).forEach(child => { if (child !== null && child !== undefined) node.append(child instanceof Node ? child : document.createTextNode(String(child))); });
    return node;
  }
  function errorText(error) {
    if (typeof error === 'string') return error;
    if (Array.isArray(error)) return error.map(errorText).join('；');
    return error?.message || error?.msg || error?.detail && errorText(error.detail) || '请求失败，请查看当前处理阶段';
  }
  async function api(path, method = 'GET', body, raw = false) {
    const response = await fetch(path, {method, headers: raw ? {} : {'Content-Type':'application/json'}, body: body === undefined ? undefined : raw ? body : JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok || data.ok === false) throw Error(errorText(data.error || data.detail || response.statusText));
    return data.data ?? data;
  }
  const button = (text, run, primary = false) => el('button', {type:'button', class:primary?'btn primary':'btn', onclick:async event=>{
    const b=event.currentTarget;b.disabled=true;try {await run(event);} catch(error){notice(error.message,true);}finally{b.disabled=false;}
  }}, text);
  function field(label,control){control.setAttribute('aria-label',label);return el('label',{class:'form-field'},el('span',{},label),control);}
  function input(value, change, type='text') { return el('input',{type,value:value??'',oninput:event=>change(event.target.value)}); }
  function select(options,value,change) {
    const node=el('select',{onchange:event=>change(event.target.value)}, options.map(([v,label])=>el('option',{value:v},label)));
    node.value=value??'';return node;
  }
  function checkbox(value,change,label='') {return el('label',{class:'check-field'},el('input',{type:'checkbox',checked:!!value,onchange:event=>change(event.target.checked)}),label);}
  function table(headers, rows, layout = '') {
    const headings = headers.map(text => el('th', {scope:'col'}, text));
    const body = rows.length
      ? rows.map(row => el('tr', {}, row.map(cell => el('td', {}, cell))))
      : el('tr', {}, el('td', {colSpan:headers.length,class:'empty'}, '暂无记录'));
    return el('div', {class:'data-table-wrap'}, el('table', {class:layout ? 'data-table-' + layout : ''},
      el('thead', {}, el('tr', {}, headings)), el('tbody', {}, body)));
  }
  function notice(text, error=false) {const area=document.getElementById('message');if(area){area.className=error?'notice error':'notice';area.textContent=text;}}
  function localMessage(area,text,error=false){area.className=error?'notice error':'notice';area.textContent=text;}
  function modal(title, body, actions=[], closed=()=>{}) {
    const opener=document.activeElement;
    const dialog=el('dialog',{class:'resource-dialog','aria-label':title});
    let isDirty=()=>false, question='放弃当前弹窗尚未保存的修改？';
    const unregister=guardNavigation(()=>dialog.open && isDirty(), '存在尚未保存的修改，离开后将丢失，是否放弃？');
    const finish=()=>dialog.close();
    const close=()=>{if (!isDirty() || confirm(question)) finish();};
    const heading=el('header',{},el('h2',{},title),button('关闭',close));
    const content=el('div',{class:'dialog-content'},body);
    const footer=el('footer',{class:'actions'},actions);
    dialog.append(heading,content,footer);
    dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
    dialog.addEventListener('close',()=>{unregister();closed();dialog.remove();if(opener?.isConnected)opener.focus();else if(opener?.dataset.returnId)document.querySelector('[data-return-id="'+CSS.escape(opener.dataset.returnId)+'"]')?.focus();},{once:true});
    document.body.append(dialog);dialog.showModal();
    return {dialog,content,footer,close,finish,heading,guard:(check,prompt)=>{isDirty=check;if(prompt)question=prompt;}};
  }
  function fields(value) {
    if (value === null || value === undefined) return el('span',{},'—');
    if (value instanceof Node) return value;   // 现成的控件直接当这一格的内容（镜像详情的「类别」行）
    if (typeof value !== 'object') return el('span',{},String(value));
    if (Array.isArray(value)) return value.length?el('div',{class:'field-list'},value.map((item,index)=>el('div',{},el('span',{class:'muted'},String(index+1)+'. '),fields(item)))):el('span',{},'无');
    return table(['项目','内容'],Object.entries(value).map(([name,item])=>[name,fields(item)]),'fields');
  }
  function download(blob,name){const url=URL.createObjectURL(blob),a=el('a',{href:url,download:name});a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  async function downloadConfig(catalog){const response=await fetch('/image-services/export/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({catalog})});if(!response.ok){const data=await response.json();throw Error(errorText(data.detail||data.error));}download(await response.blob(),'image-config.zip');}
  function ports(rows,changed=()=>{}) {
    const area=el('div');
    const headers=['起始端口','结束端口','协议','监听地址','IPv6 独占','操作'];
    function render(){
      const controls=rows.map((row,index)=>{
        const cells=[
          input(row.port,v=>{row.port=Number(v);changed();},'number'),
          input(row.end||row.port,v=>{row.end=Number(v);changed();},'number'),
          select([['tcp','TCP'],['udp','UDP']],row.protocol||'tcp',v=>{row.protocol=v;changed();}),
          input(row.address||'0.0.0.0',v=>{row.address=v;changed();})
        ];
        const exclusive=checkbox(row.ipv6_only,v=>{row.ipv6_only=v;changed();});
        [...cells,exclusive.querySelector('input')].forEach((control,column)=>{
          control.setAttribute('aria-label',headers[column]+' · 第 '+(index+1)+' 行');
        });
        return [...cells,exclusive,button('移除',()=>{rows.splice(index,1);render();changed();})];
      });
      area.replaceChildren(table(headers,controls,'ports'),
        button('添加端口',()=>{rows.push({port:80,protocol:'tcp',address:'0.0.0.0'});render();changed();}));
    }
    render();return area;
  }
  function keyValues(rows,changed=()=>{}) {
    const area=el('div');
    function render(){
      const controls=rows.map((row,index)=>{
        const name=input(row.name,v=>{row.name=v;changed();});
        const value=input(row.value,v=>{row.value=v;changed();});
        name.setAttribute('aria-label','变量名称 · 第 '+(index+1)+' 行');
        value.setAttribute('aria-label','变量值 · 第 '+(index+1)+' 行');
        return [name,value,button('移除',()=>{rows.splice(index,1);render();changed();})];
      });
      area.replaceChildren(table(['名称','值','操作'],controls,'variables'),
        button('添加变量',()=>{rows.push({name:'',value:''});render();changed();}));
    }
    render();return area;
  }
  function navigation(active){const nav=document.querySelector('nav.nav');if(!nav)return;nav.replaceChildren(el('a',{href:'/',class:'nav-home'},'CORE BRIDGE'),...[['overview.html','概览'],['target-admin.html','镜像管理'],['containers.html','容器管理'],['instances.html','节点模板'],['topologies.html','拓扑管理'],['monitor.html','数据监测'],['audit.html','审计日志']].map(([page,name])=>el('a',{href:'/static/'+page,class:page===active?'on':'','aria-current':page===active?'page':null},name)));}
  function describe(value){if(value===null||value===undefined)return '无';if(Array.isArray(value))return value.map(describe).join('；');if(typeof value==='object')return Object.entries(value).map(([key,item])=>key+'：'+describe(item)).join('；');return String(value);}
  function describeText(text){try{return describe(JSON.parse(text));}catch{return String(text);}}
  /* ── 批量删除通用件（2026-12-08，用户定稿：每处批量删除都必须过确认弹窗）──
     config: {keyOf(item), labelOf(item), deletable(item)->''|不可删原因, deleteOne(item)->Promise,
              done() 刷新回调, hint 确认弹窗附加提示,
              extra? {label(n)->string, run(items, rerender)} 非破坏性附加动作（2026-12-10 镜像类别）
              rowCount? () -> number 列表总行数：为 0（列表根本没有任何可勾选行）时整条隐藏；
                        不传则始终显示。勾选后仍常驻，不随勾选显隐（2026-12-08 定稿不变）}
     返回 {cell(item,rerender) 行选择框, headCell(items,rerender) 全选框, bar(rerender) 批量浮条,
           clear() 清空选中, isEmpty()}。
     执行语义：逐项调用 deleteOne（复用单删守卫与审计），部分成功——失败项汇总弹窗逐条列原因。
     extra 只是浮条上多一个按钮：拿到的是与删除同一份选中快照（含被筛选隐藏的已勾选项）。
     视觉（2026-12-15 定稿）：「删除选中」全站统一为红字描边（.btn.danger），破坏性动作不与主按钮同色。 */
  function batchDeleter(config) {
    const picked = new Map();                    // key -> item 快照（含删除所需字段，列表刷新后仍可执行）
    let running = false;
    const reason = item => (config.deletable ? config.deletable(item) : '') || '';
    function rerenderTick(rerender){ if (rerender) rerender(); }
    function cell(item, rerender) {
      const blocked = reason(item);
      return el('input', {type:'checkbox',
        'aria-label':'选中 ' + config.labelOf(item), disabled:!!blocked,
        title:blocked || (config.extra ? '勾选加入批量操作' : '勾选加入批量删除'), checked:picked.has(config.keyOf(item)),
        onchange:event => {if (running) {event.target.checked = picked.has(config.keyOf(item)); return;}
          if (event.target.checked) picked.set(config.keyOf(item), item); else picked.delete(config.keyOf(item));
          rerenderTick(rerender);}});
    }
    function headCell(items, rerender) {
      const eligible = items.filter(item => !reason(item));
      const allOn = eligible.length > 0 && eligible.every(item => picked.has(config.keyOf(item)));
      return el('input', {type:'checkbox', 'aria-label':'全选本列表', checked:allOn,
        title:'全选 / 清空本列表（不可删项自动跳过）',
        onchange:event => {if (running) {event.target.checked = allOn; return;}
          for (const item of eligible) event.target.checked ? picked.set(config.keyOf(item), item) : picked.delete(config.keyOf(item));
          rerenderTick(rerender);}});
    }
    function bar(rerender) {
      // 固化按钮（2026-12-08 用户定稿）：删除选中常驻工具条，未勾选时置灰；无「取消选择」——反选走复选框/全选框
      // 列表为空（没有任何可勾选行）时整条隐藏，不给空表配一条批量操作
      if (config.rowCount && config.rowCount() === 0 && !picked.size) return el('div', {hidden:true});
      const n = picked.size;
      const del = button('删除选中' + (n ? '（' + n + '）' : ''), () => run(rerender));
      del.className = 'btn danger';
      if (!n || running) del.disabled = true;
      const extra = config.extra
        ? button(config.extra.label(n), () => config.extra.run([...picked.values()], rerender)) : null;
      if (extra && (!n || running)) extra.disabled = true;
      return el('div', {class:'batch-bar', role:'status'}, del, extra,
        el('span', {class:'muted'}, running ? '正在删除…' : n ? '已选 ' + n + ' 项'
          : config.extra ? '勾选要处理的行，再选择批量操作' : '勾选要删除的行后批量删除'));
    }
    async function run(rerender) {
      if (running || !picked.size) return;
      const items = [...picked.values()];
      const names = items.map(item => config.labelOf(item));
      const preview = names.slice(0, 5).join('、') + (names.length > 5 ? ' …等 ' + names.length + ' 项' : '');
      // 确认弹窗为硬要求：任何批量删除都必须先确认，无跳过通道
      const box = modal('确认批量删除', el('div', {},
        el('p', {}, '将删除以下 ' + items.length + ' 项：'),
        el('p', {class:'mono batch-preview'}, preview),
        el('p', {class:'notice'}, config.hint || '逐项执行；受保护（占用 / 被引用 / 非终态）的项会失败并保留，其余照常删除。')));
      box.footer.append(button('取消', box.close), button('确认删除', async () => {
        box.finish(); running = true; rerenderTick(rerender);
        const results = [];
        for (const item of items) {
          try { await config.deleteOne(item); results.push({label:config.labelOf(item), ok:true}); }
          catch (error) { results.push({label:config.labelOf(item), ok:false, error:error.message}); }
        }
        running = false;
        const failed = results.filter(result => !result.ok);
        const summary = el('div', {},
          el('p', {class:'notice' + (failed.length ? '' : ' ok')},
            '批量删除完成：成功 ' + (results.length - failed.length) + ' / 失败 ' + failed.length),
          failed.length ? el('div', {class:'batch-failures'},
            failed.map(result => el('p', {}, '✗ ' + result.label + '：' + result.error))) : null);
        modal('批量删除结果', summary, [], () => {
          picked.clear(); rerenderTick(rerender); if (config.done) config.done();
        });
      }, true));
    }
    return {cell, headCell, bar, clear:() => picked.clear(), isEmpty:() => !picked.size};
  }
  // 「更多」菜单（2026-12-15）：页头的低频操作收进 details.menu（零框架：summary 当按钮）。菜单项复用 button()，
  // 点击后先收起再执行。点外部 / Esc 关闭走模块级委托——页面 render() 会反复重建页头，监听只在模块加载时挂一次。
  function menu(items, label = '更多') {
    const root = el('details', {class:'menu'},
      el('summary', {class:'btn', 'aria-haspopup':'menu', title:label}, label),
      el('div', {class:'menu-list', role:'menu'}, items.map(([text, run]) => button(text, async event => {
        root.open = false;
        await run(event);
      }))));
    return root;
  }
  document.addEventListener('click', event => {
    document.querySelectorAll('details.menu[open]').forEach(box => { if (!box.contains(event.target)) box.open = false; });
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    const open = [...document.querySelectorAll('details.menu[open]')];
    if (!open.length) return;
    open.forEach(box => { box.open = false; });
    open[0].querySelector('summary')?.focus();   // 键盘用户关掉菜单后焦点回到触发按钮
  });
  return {clone,el,api,button,field,input,select,checkbox,table,notice,localMessage,modal,fields,download,downloadConfig,ports,keyValues,navigation,errorText,describe,describeText,guardNavigation,workspaceContext,replace,keyedRows,syncSelect,bytes,batchDeleter,menu};
})();
