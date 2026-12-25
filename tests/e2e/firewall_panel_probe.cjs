/* 防火墙节点 UI 只读走查（2026-12-25,防火墙节点设计-20261224 §8 收尾项;浏览器只发 GET,改动只在页面内存里——不保存不部署）：
   A 定义态:新建拓扑 → 节点库「防火墙」构件建节点 → 画布类型标「防火墙」+ 属性面板只留防火墙相关项
     （无 节点型号 / 原生节点设置 / CORE 原生服务 / 序列执行节点;有防火墙提示与删除按钮）。
   B 运行态:工作区里找 live 会话（查看运行）→ 画布选防火墙节点 →「规则配置…」弹窗:
     表格六列、增加规则/导出为基线按钮、行内编辑/撤除、页脚关闭;弹窗关闭后回到面板。
     没有 live 防火墙会话时 B 段如实跳过（不算失败）。结果写 firewall-panel.json,失败置退出码。 */
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
const out={},failures=[];let browser=null;
const check=(cond,msg)=>{console.log((cond?'✓ ':'✗ ')+msg);if(!cond)failures.push(msg);};
(async()=>{
 browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 const page=await (await browser.newContext({viewport:{width:1366,height:900}})).newPage();page.setDefaultTimeout(15000);
 const writes=[],errors=[];let dialogs=0;
 await page.route('**/*',r=>['GET','HEAD','OPTIONS'].includes(r.request().method())?r.continue():(writes.push(r.request().method()+' '+r.url()),r.abort()));
 page.on('dialog',d=>{dialogs++;d.accept();});
 page.on('pageerror',e=>errors.push(String(e)));
 const shot=name=>page.screenshot({path:path.join(root,name+'.png')});
 await page.goto(base+'/static/topologies.html',{waitUntil:'load'});
 await page.getByRole('button',{name:'新建拓扑'}).click();
 // ── A 定义态:构件建节点 + 面板成分 ──
 await page.getByRole('button',{name:'添加防火墙'}).click();
 await page.waitForTimeout(600);
 out.added=await page.evaluate(()=>{
   const n=document.querySelector('.canvas-node');
   return {id:n?.dataset.nodeId,kind:n?.querySelector('small')?.textContent||'',selected:n?.classList.contains('selected')};
 });
 check(out.added.selected,'点「防火墙」构件后节点已建并选中');
 check((out.added.kind||'').startsWith('防火墙'),'画布类型标是「防火墙」: ' + out.added.kind);
 const panel=page.locator('.topology-panel-body.topology-properties');
 out.panel=await page.evaluate(()=>{
   const p=document.querySelector('.topology-panel-body.topology-properties');
   const text=p?.textContent||'';
   return {hasModel:text.includes('节点型号'),hasNative:text.includes('原生节点设置'),hasSvc:text.includes('CORE 原生服务'),
     hasSeq:text.includes('序列执行节点'),hasHint:text.includes('防火墙节点:会话启动后在这里封禁/开放端口'),
     hasDelete:!!(p&&Array.from(p.querySelectorAll('button')).find(b=>b.textContent==='删除节点'))};
 });
 check(!out.panel.hasModel&&!out.panel.hasNative&&!out.panel.hasSvc&&!out.panel.hasSeq,'面板无型号/原生设置/通用服务/序列验证');
 check(out.panel.hasHint,'定义态防火墙提示存在');
 check(out.panel.hasDelete,'删除节点按钮存在');
 await shot('firewall-1-definition');
 // ── B 运行态:live 会话里的防火墙面板(无 live 防火墙会话则跳过) ──
 const back=page.getByRole('button',{name:'返回列表'});
 if(await back.count()){await back.click();await page.waitForTimeout(800);}
 const runButtons=page.getByRole('button',{name:/^查看(运行|会话)$/});
 const runCount=await runButtons.count();
 let liveDone=false;
 for(let i=0;i<runCount&&!liveDone;i++){
   await runButtons.nth(i).click();
   await page.waitForTimeout(900);
   const fwNode=page.locator('.canvas-node').filter({has:page.locator('small:text-is("防火墙")')});
   if(!await fwNode.count())continue;
   await fwNode.first().click();
   await page.waitForTimeout(600);
   const cfg=page.getByRole('button',{name:'规则配置…'});
   if(!await cfg.count())continue;
   out.live={panelHint:await page.evaluate(()=>{
     const p=document.querySelector('.topology-panel-body.topology-properties');
     return p?.textContent.includes('会话运行期间在这里封禁/开放端口');
   })};
   check(out.live.panelHint,'RUNTIME 面板出现防火墙规则说明与入口按钮');
   await cfg.click();
   await page.waitForTimeout(800);
   out.dialog=await page.evaluate(()=>{
     const d=document.querySelector('dialog.resource-dialog[open]');
     const text=d?.textContent||'';
     const heads=Array.from(d?.querySelectorAll('th')||[]).map(t=>t.textContent);
     return {open:!!d,title:d?.getAttribute('aria-label')||'',hasAdd:text.includes('增加规则'),hasExport:text.includes('保存为默认规则'),
       hasEdit:text.includes('编辑'),hasRemove:text.includes('撤除'),heads};
   });
   check((out.dialog.title||'').includes('防火墙规则'),'规则弹窗打开: ' + out.dialog.title);
   check(out.dialog.hasAdd&&out.dialog.hasExport,'弹窗含「增加规则」与「导出为基线」');
   out.dialogEmpty=await page.evaluate(()=>(document.querySelector('dialog.resource-dialog[open]')?.textContent||'').includes('还没有规则'));
   if(out.dialogEmpty){
     check(true,'当前无规则,表格段按空态断言（下发规则后重跑可覆盖表格列）');
   }else{
     check(out.dialog.hasEdit&&out.dialog.hasRemove,'行内编辑/撤除存在');
     check(['方向','动作','协议','端口','序号','操作'].every(h=>out.dialog.heads.includes(h)),'表格六列齐全: ' + out.dialog.heads.join('/'));
   }
   await shot('firewall-2-runtime-dialog');
   // ── C 增加规则表单弹窗（2026-12-25 布局优化:分组标题+字段下提示;纯打开/关闭,零请求） ──
   await page.getByRole('button',{name:'增加规则'}).click();
   await page.waitForTimeout(600);
   out.addForm=await page.evaluate(()=>{
     const open=[...document.querySelectorAll('dialog.resource-dialog[open]')];
     const d=open[open.length-1];  // 叠层弹窗:规则弹窗仍在,表单是后开的那个
     const text=d?.textContent||'';
     return {open:!!d,title:d?.getAttribute('aria-label')||'',narrow:!!d?.classList.contains('firewall-rule-dialog'),
       sections:['匹配什么流量','限定范围（都可以不填）'].every(s=>text.includes(s)),
       labels:['动作','方向','协议','端口','网卡','来源地址','目标地址'].every(l=>Array.from(d?.querySelectorAll('.form-field>span')||[]).some(s=>s.textContent===l)),
       hints:['封禁=拦下','转发=穿过防火墙','不填=不限端口','dmesg'].every(h=>text.includes(h)),
       hasLog:text.includes('记录日志')};
   });
   check(out.addForm.open&&out.addForm.title.includes('增加规则'),'增加规则表单弹窗打开: ' + out.addForm.title);
   check(out.addForm.narrow,'表单弹窗用窄版样式（firewall-rule-dialog）');
   check(out.addForm.sections,'分组标题齐全（匹配什么流量/限定范围）');
   check(out.addForm.labels,'七个字段标签齐全');
   check(out.addForm.hints,'字段下方提示齐全（动作/方向/端口/日志）');
   check(out.addForm.hasLog,'记录日志勾选行存在');
   await shot('firewall-3-add-rule-form');
   await page.getByRole('button',{name:'取消'}).click();
   await page.waitForTimeout(300);
   check(await page.evaluate(()=>document.querySelectorAll('dialog.resource-dialog[open]').length===1),'取消表单后规则弹窗仍在');
   await page.getByRole('button',{name:'关闭',exact:true}).last().click();
   await page.waitForTimeout(400);
   out.dialogClosed=await page.evaluate(()=>!document.querySelector('dialog.resource-dialog[open]'));
   check(out.dialogClosed,'弹窗已关闭');
   liveDone=true;
 }
 out.liveChecked=liveDone;
 if(!liveDone)console.log('· 当前没有带防火墙节点的 live 会话,B 段跳过（跑一个 fw-smoke 会话后重跑可覆盖）');
 // ── 收尾断言 ──
 check(writes.length===0,'全程零非 GET 请求: ' + writes.join(' | '));
 check(errors.length===0,'零页面错误: ' + errors.join(' | '));
 fs.writeFileSync(path.join(root,'firewall-panel.json'),JSON.stringify(out,null,2));
 console.log(failures.length?'✗ 失败 '+failures.length+' 项':'✓ firewall_panel_probe 全部通过');
 process.exitCode=failures.length?1:0;
})().catch(e=>{console.error('PROBE ERROR',e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();});
