/* Page consistency checks (read-only): 全站页面一致性断言（2026-12-15 整改后的契约）。
   断言项：
   ① 主按钮统一深色 --primary（rgb(18,20,31)）
   ② 「删除选中」统一红字描边 .btn.danger（白底），空列表页批量条不可见
   ③ 页头眉题全中文（不再是英文大写装饰字）；标题统一带「· CORE Bridge」
   ④ 审计表时间/动作/结果列不折行（lines===1），行内零内联样式
   ⑤ 监测页未订阅占位收窄（#cpuLog 高度 < 60px）；主机卡 1366 四列、1024 两列（2×2，不再 3+1）
   ⑥ 概览页文字链接点击区 ≥ 28px；模板工具条无「N 个模板」计数（2026-12-15 定稿）
   ⑦ 审计页终端输出默认折叠，「展开输出 / 收起输出」页级开关生效（A5，2026-12-15 定稿）
   ⑧ 拓扑页头部只平铺 导入 / 新建拓扑，「更多」菜单含 刷新状态 / 动作映射，Esc 与点外部关闭（T3，2026-12-15 定稿）
   只允许 GET/HEAD/OPTIONS；结果写 pages-consistency.json，失败置退出码。 */
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
const PAGES=[['overview','/static/overview.html'],['images','/static/target-admin.html'],['containers','/static/containers.html'],
  ['instances','/static/instances.html'],['topologies','/static/topologies.html'],['monitor','/static/monitor.html'],['audit','/static/audit.html']];
const PRIMARY='rgb(18, 20, 31)', DANGER_BG='rgb(255, 255, 255)';
// 失败路径也要关浏览器：否则 catch 后进程挂着不退出（整个检查被 5 分钟超时杀掉）
let browser=null;
(async()=>{
 browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 const context=await browser.newContext({viewport:{width:1366,height:900}});
 const page=await context.newPage();page.setDefaultTimeout(20000);
 const mutations=[];await page.route('**/*',r=>['GET','HEAD','OPTIONS'].includes(r.request().method())?r.continue():(mutations.push(r.request().method()+' '+r.url()),r.abort()));
 const out={},failures=[];
 const check=(cond,msg)=>{if(!cond)failures.push(msg);};
 for(const [name,url] of PAGES){
   await page.goto(base+url,{waitUntil:'load'});
   // 镜像页首屏要等 docker images + inspect 回来；其余页等页头出现即可
   if(name==='images') await page.waitForSelector('#imageInventory table',{timeout:45000}).catch(()=>{});
   await page.waitForFunction(()=>document.querySelector('.page-heading, .overview-heading'),{timeout:30000}).catch(()=>{});
   await page.waitForTimeout(1500);   // 监测页有 SSE 长连接，networkidle 永不触发
   out[name]=await page.evaluate(()=>{
     const txt=el=>(el?.textContent||'').trim().replace(/\s+/g,' ');
     const bg=el=>el?getComputedStyle(el).backgroundColor:null;
     // 单元格高度随整行拉伸，不能用它判断折行：用 Range 取内容实际占用高度 ÷ 行高（标签比文字略高不算折行）
     const textLines=el=>{const r=document.createRange();r.selectNodeContents(el);const rects=[...r.getClientRects()].filter(x=>x.width>0);if(!rects.length)return 0;
       const top=Math.min(...rects.map(x=>x.top)),bottom=Math.max(...rects.map(x=>x.bottom));const lh=parseFloat(getComputedStyle(el).lineHeight)||20;
       return Math.max(1,Math.round((bottom-top)/lh));};
     const header=document.querySelector('main > .page-heading, .page-heading, .header, .overview-heading');
     const btns=[...document.querySelectorAll('.page-heading .btn, .header .btn, .header button, .overview-actions .btn')].filter(b=>b.getBoundingClientRect().width>0&&!b.classList.contains('danger'));
     const eyebrow=header?.querySelector('.eyebrow');
     const bar=document.querySelector('.batch-bar');
     const barVisible=!!bar&&bar.getBoundingClientRect().height>0&&!bar.hidden;
     const delBtn=bar?.querySelector('button, .btn');
     // 可勾选行:表格页在 tbody tr 里,卡片流(拓扑列表 12-08 起)的勾选框带 aria-label 选中 X——统一按勾选框计数
     const rows=[...document.querySelectorAll('input[type=checkbox]')].filter(c=>/^选中 /.test(c.getAttribute('aria-label')||'')).length;
     const audit=[...document.querySelectorAll('tbody tr')].filter(tr=>tr.children.length===4&&/^时间|2026/.test(txt(tr.children[0]))).slice(0,6).map(tr=>{
       const c=tr.children;
       return {timeLines:textLines(c[0]),actLines:textLines(c[1]),resLines:textLines(c[3]),inlineStyle:/ style="/.test(tr.innerHTML)};});
     const links=[...document.querySelectorAll('.overview-panel-heading a')].map(a=>Math.round(a.getBoundingClientRect().height));
     // 模板页工具条（2026-12-15 用户定稿）：搜索框右侧不再有「N 个模板」计数
     const templateToolbar=document.querySelector('.template-toolbar');
     const templateCountPresent=!!document.querySelector('.template-result-count')||/个模板|条匹配/.test(txt(templateToolbar));
     return {title:document.title,eyebrow:txt(eyebrow)||null,
       headerButtons:btns.map(b=>({text:txt(b).slice(0,12),bg:bg(b),primary:b.classList.contains('primary')})),
       batchBar:bar?{visible:barVisible,rows,deleteBg:bg(delBtn),deleteClass:String(delBtn?.className)}:null,
       audit,overviewLinks:links,
       templateToolbar:!!templateToolbar,templateCountPresent,
       cpuLogHeight:Math.round(document.getElementById('cpuLog')?.getBoundingClientRect().height||0),
       cpuIdle:!!document.getElementById('cpuLog')?.classList.contains('idle'),
       hostCardColumns:(getComputedStyle(document.getElementById('hostCards')||document.body).gridTemplateColumns||'').split(' ').length};
   });
 }
 // 概览页嵌在壳里（1024 视口 − 320 侧栏 ≈ 704px 文档宽）：宿主资源卡应 2×2；独立页 1024 宽仍 4 列
 // （宿主资源卡 2026-12-30 自监测页迁入概览页）
 await page.setViewportSize({width:1024,height:768});
 await page.goto(base+'/#overview',{waitUntil:'load'});await page.waitForTimeout(2500);
 const frame=page.frames().find(f=>f!==page.mainFrame()&&f.url().includes('/static/overview.html'));
 out.overview.cards1024=frame?await frame.evaluate(()=>getComputedStyle(document.getElementById('hostCards')).gridTemplateColumns.split(' ').length):null;
 await page.setViewportSize({width:1366,height:900});

 // A5（2026-12-15 定稿）：审计页终端输出默认折叠；「展开输出」后全部展开且文案切换，再点恢复（纯前端，不发请求）
 await page.goto(base+'/static/audit.html',{waitUntil:'load'});
 if(await page.locator('#actionSel option[value="term.node"]').count()){
   await page.selectOption('#actionSel','term.node');   // onchange → GET /audit?action=term.node
   await page.waitForFunction(()=>document.querySelectorAll('#audList details.audit-output').length>0,null,{timeout:15000}).catch(()=>{});
 }
 const outputState=()=>page.evaluate(()=>({total:document.querySelectorAll('#audList details.audit-output').length,open:document.querySelectorAll('#audList details.audit-output[open]').length,toggle:document.getElementById('outputToggle').textContent}));
 out.auditFold={initial:await outputState()};
 await page.click('#outputToggle');
 out.auditFold.expanded=await outputState();
 await page.click('#outputToggle');
 out.auditFold.collapsedAgain=await outputState();
 check(out.auditFold.initial.open===0&&out.auditFold.initial.toggle==='展开输出',`audit：输出应默认折叠：${JSON.stringify(out.auditFold.initial)}`);
 if(out.auditFold.initial.total){
   check(out.auditFold.expanded.open===out.auditFold.initial.total&&out.auditFold.expanded.toggle==='收起输出',`audit：点「展开输出」后应全部展开：${JSON.stringify(out.auditFold.expanded)}`);
   check(out.auditFold.collapsedAgain.open===0&&out.auditFold.collapsedAgain.toggle==='展开输出',`audit：再点应全部收起：${JSON.stringify(out.auditFold.collapsedAgain)}`);
 }

 // T3（2026-12-15 定稿）：拓扑页头部只平铺 导入 / 新建拓扑；「更多」菜单含 刷新状态 / 动作映射；Esc 与点外部都能关闭
 await page.goto(base+'/static/topologies.html',{waitUntil:'load'});
 await page.waitForSelector('.page-heading details.menu',{timeout:30000});
 await page.waitForTimeout(800);
 out.topologyMenu=await page.evaluate(()=>{
   const text=el=>(el?.textContent||'').trim().replace(/\s+/g,' ');
   const actions=document.querySelector('.page-heading .actions'),summary=actions.querySelector('details.menu > summary'),r=summary.getBoundingClientRect();
   return {flat:[...actions.querySelectorAll(':scope > button')].map(text),summary:text(summary),w:Math.round(r.width),h:Math.round(r.height),
     items:[...actions.querySelectorAll('.menu-list button')].map(text)};
 });
 await page.click('.page-heading details.menu > summary');
 out.topologyMenu.openedByClick=await page.evaluate(()=>document.querySelector('.page-heading details.menu').open);
 await page.keyboard.press('Escape');
 out.topologyMenu.closedByEsc=await page.evaluate(()=>!document.querySelector('.page-heading details.menu').open);
 await page.click('.page-heading details.menu > summary');
 await page.click('.page-heading h1');   // 点菜单外的惰性元素
 out.topologyMenu.closedByOutside=await page.evaluate(()=>!document.querySelector('.page-heading details.menu').open);
 check(JSON.stringify(out.topologyMenu.flat)===JSON.stringify(['导入','新建拓扑']),`topologies：页头平铺按钮应只有 导入/新建拓扑：${out.topologyMenu.flat}`);
 check(out.topologyMenu.summary==='更多'&&out.topologyMenu.w>=28&&out.topologyMenu.h>=28,`topologies：「更多」触发器尺寸/文案不对：${JSON.stringify(out.topologyMenu)}`);
 check(JSON.stringify(out.topologyMenu.items)===JSON.stringify(['刷新状态','动作映射']),`topologies：「更多」菜单项不对：${out.topologyMenu.items}`);
 check(out.topologyMenu.openedByClick&&out.topologyMenu.closedByEsc&&out.topologyMenu.closedByOutside,`topologies：「更多」菜单开合不对：${JSON.stringify(out.topologyMenu)}`);

 for(const [name,v] of Object.entries(out)){
   for(const b of v.headerButtons||[]) check(b.primary?b.bg===PRIMARY:true,`${name}：主按钮「${b.text}」应为深色 ${PRIMARY}，实际 ${b.bg}`);
   if(v.batchBar){
     check(v.batchBar.deleteBg===DANGER_BG&&/danger/.test(v.batchBar.deleteClass),`${name}：删除选中应为红字描边（白底 .btn.danger），实际 bg=${v.batchBar.deleteBg} class=${v.batchBar.deleteClass}`);
     check(v.batchBar.rows>0?!v.batchBar.visible===false:true,`${name}：有行时批量条应可见`);
     if(v.batchBar.rows===0) check(!v.batchBar.visible,`${name}：空列表批量条应隐藏`);
   }
   if(v.eyebrow) check(!/^[A-Z][A-Z &]+$/.test(v.eyebrow),`${name}：眉题不应再是英文大写：${v.eyebrow}`);
   if(v.title) check(/· CORE Bridge$/.test(v.title),`${name}：标题应带「· CORE Bridge」后缀：${v.title}`);
   for(const a of v.audit||[]){check(a.timeLines===1&&a.actLines===1&&a.resLines===1,`${name}：审计表时间/动作/结果列折行 ${JSON.stringify(a)}`);check(!a.inlineStyle,`${name}：审计行不得带内联样式`);}
   for(const h of v.overviewLinks||[]) check(h>=28,`${name}：概览链接点击区 ${h}px < 28px`);
   if(v.templateToolbar) check(!v.templateCountPresent,`${name}：模板工具条不应再有「N 个模板」计数`);
 }
 if(out.monitor.cpuIdle) check(out.monitor.cpuLogHeight<60,`monitor：未订阅占位应收窄（<60px），实际 ${out.monitor.cpuLogHeight}px`);
 else check(out.monitor.cpuLogHeight>=60,`monitor：存在运行会话首屏自动订阅（12-15 起），cpuLog 已开流高度 ${out.monitor.cpuLogHeight}px 属正常`);
 check(out.overview.hostCardColumns===4,`overview：1366 宿主资源卡应 4 列，实际 ${out.overview.hostCardColumns}`);
 check(out.overview.cards1024===2,`overview：1024 宿主资源卡应 2 列（2×2），实际 ${out.overview.cards1024}`);
 check(mutations.length===0,'不得产生写请求：'+mutations.join(';'));
 const report={status:failures.length?'failed':'passed',failures,mutations,pages:Object.fromEntries(Object.entries(out).map(([k,v])=>[k,{...v,audit:undefined,headerButtons:v.headerButtons?.map(b=>b.text+' '+b.bg)}]))};
 fs.writeFileSync(path.join(root,'pages-consistency.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report,null,2));
 if(failures.length)process.exitCode=1;
 await browser.close();
})().catch(async e=>{console.error(e);process.exitCode=1;try{await browser?.close();}catch{}});
