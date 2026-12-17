/* 轮询列表"不整表重建"复查（只读，2026-12-17）——照容器页 12-15 的口径查其余带轮询的列表：
   ① 监测页：会话下拉 / 历史运行记录下拉 / 拓扑运行下拉（30s 刷新）——选项（值 + 文字）没变时零 DOM 变动；
      历史运行记录 / 审计页演练筛选须列全量（/drills 默认封顶 200，请求带 limit=-1；12-17 修正）
   ② 监测页三张容器表（3s 轮询）：现网没有容器时用路由拦截把 GET /monitor/containers 换成假分组数据
      （浏览器侧，不写后端）——容器集合不变、指标每拍变化时：表体零增删、行节点身份保持、单元格文字就地更新；
      集合变化（一删一增）时：只增删对应的行，其余行不动
   ③ 镜像页导入任务区：只在有进行中任务时轮询——同样用假数据（GET /jobs、/image-services/exports）：
      数据不变时任务区零 DOM 变动；阶段文字变化后恰好重绘一次
   ④ 监测页「背景流量与 Snort 告警」运行面板（2s 轮询，假数据）：指标每拍变时任务表不重建（「停止任务」按钮仍是原节点、
      只改「实际数据」单元格文字）；告警列表没变不重画、多一条才重画一次；任务状态变化才重建任务表
   只允许 GET/HEAD/OPTIONS（假数据只在浏览器侧拦截）；结果写 polling-lists.json，失败置退出码。 */
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
const out={},failures=[];let browser=null;
const check=(cond,msg)=>{console.log((cond?'✓ ':'✗ ')+msg);if(!cond)failures.push(msg);};
const json=(data,status=200)=>({status,contentType:'application/json',body:JSON.stringify(data)});

(async()=>{
 browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 const context=await browser.newContext({viewport:{width:1366,height:900}});
 const page=await context.newPage();page.setDefaultTimeout(20000);
 const writes=[];await page.route('**/*',r=>['GET','HEAD','OPTIONS'].includes(r.request().method())?r.continue():(writes.push(r.request().method()+' '+r.url()),r.abort()));

 // ── ① 监测页三个下拉（真实数据）──
 await page.goto(base+'/static/monitor.html',{waitUntil:'load'});
 // 首屏异步链（工作区 → 会话 / 运行记录下拉 → 网络运行历史）在慢机器上要好几秒：等运行记录下拉填上再取样
 await page.waitForFunction(()=>document.getElementById('histDrill').options.length>1,null,{timeout:30000}).catch(()=>{});
 await page.waitForTimeout(1500);
 const watch=(names,deep)=>page.evaluate(({names,deep})=>{
   window.__probe=window.__probe||{counts:{}};
   for(const [name,sel] of Object.entries(names)){
     const node=document.querySelector(sel);window.__probe.counts[name]=node?0:'missing';
     if(node)new MutationObserver(records=>{window.__probe.counts[name]+=records.length;}).observe(node,deep?{childList:true,subtree:true,characterData:true}:{childList:true});
   }
 },{names,deep});
 const optionSnap=()=>page.evaluate(()=>{const text=el=>(el?.textContent||'').trim();const s={};for(const id of ['sessSel','histDrill','networkDeployment'])s[id]=[...document.getElementById(id).options].map(o=>[o.value,text(o)]);return s;});
 await watch({sessSel:'#sessSel',histDrill:'#histDrill',networkDeployment:'#networkDeployment'},true);
 const optionsBefore=await optionSnap();
 await page.waitForTimeout(36000);   // 覆盖一次 30s 刷新
 const optionsAfter=await optionSnap();
 const counts=await page.evaluate(()=>JSON.parse(JSON.stringify(window.__probe.counts)));
 out.selects={optionsBefore:{...optionsBefore},counts};
 for(const id of ['sessSel','histDrill','networkDeployment']){
   const stable=JSON.stringify(optionsBefore[id])===JSON.stringify(optionsAfter[id]);
   if(!stable){console.log('  · #'+id+' 的选项在窗口内发生了变化（'+optionsBefore[id].length+' → '+optionsAfter[id].length+'），零变动断言不适用');continue;}
   check(counts[id]===0,`监测页下拉 #${id}：选项未变（${optionsAfter[id].length} 项）→ 36s 内零 DOM 变动（实测 ${counts[id]}）`);
 }
 // 下拉要全量：/drills 默认封顶 200，下拉请求须带 limit=-1（12-17 修正：演练超过 200 条时更早的在页面上选不到）
 const drillTotal=await page.evaluate(async()=>((await (await fetch('/drills?display_names=true&limit=-1')).json()).data||[]).length);
 const drillShown=optionsAfter.histDrill.length-1;
 check(drillTotal>0&&drillShown===drillTotal,`监测页「历史指标」下拉列出全部演练（${drillShown}/${drillTotal}）`);
 if(drillTotal>200)check(drillShown>200,'演练超过 200 条时下拉不再被接口默认 limit 截断');

 // ── ② 监测页三张容器表（假数据：集合不变、指标每拍变；之后一删一增）──
 let tick=0,swap=false;
 const container=(name,image,drills)=>({name,image,status:'Up 2 hours',drills,stats:{cpu:(tick%50)+'.'+(tick%10)+'%',mem_usage:'120MiB / 2GiB',mem_pct:(6+tick%3)+'.'+tick%10+'%',net_io:(1000*tick)+'kB / '+(2000*tick)+'kB'}});
 await page.route('**/monitor/containers',r=>{
   tick++;
   const core=[container('chb-a-1','target-dmz-base:v3',['drill-x']),container('chb-a-2','target-inn-base:v3',['drill-x'])];
   if(swap)core.splice(0,1,container('chb-a-3','target-fw:v1',['drill-x']));
   r.fulfill(json({ok:true,data:{groups:{core,standalone:[container('standalone-probe','kali:v1',[])],others:[]}}}));
 });
 await page.waitForTimeout(4000);   // 两拍：空态 → 建表
 const tableState=()=>page.evaluate(()=>{
   const text=el=>(el?.textContent||'').trim();const s={};
   for(const id of ['coreTbl','stTbl','otTbl']){const tb=document.querySelector('#'+id+' tbody');s[id]=tb?[...tb.querySelectorAll('tr')].map(tr=>({name:text(tr.cells[0]),cpu:text(tr.cells[4]||tr.cells[0]),marked:!!tr.__probeMark})):'no-table';}
   s.counts=JSON.parse(JSON.stringify(window.__probe.counts));return s;
 });
 await page.evaluate(()=>{window.__probe.counts={coreTbl:0,stTbl:0};for(const id of ['coreTbl','stTbl']){const tb=document.querySelector('#'+id+' tbody');[...tb.querySelectorAll('tr')].forEach(tr=>{tr.__probeMark=1;});new MutationObserver(records=>{window.__probe.counts[id]+=records.length;}).observe(tb,{childList:true});}});
 const rowsBefore=await tableState();
 await page.waitForTimeout(10000);  // 三拍，指标每拍不同
 const rowsStable=await tableState();
 check(rowsStable.coreTbl.length===2&&rowsStable.stTbl.length===1,'监测页容器表：假数据建表（core 2 行 / standalone 1 行）');
 check(rowsStable.counts.coreTbl===0&&rowsStable.counts.stTbl===0,`容器集合不变 → 表体零增删（core ${rowsStable.counts.coreTbl} / standalone ${rowsStable.counts.stTbl}）`);
 check(rowsStable.coreTbl.every(r=>r.marked)&&rowsStable.stTbl.every(r=>r.marked),'容器集合不变 → 行节点身份保持');
 check(rowsStable.coreTbl[0].cpu!==rowsBefore.coreTbl[0].cpu,`指标每拍变化 → 单元格文字就地更新（CPU ${rowsBefore.coreTbl[0].cpu} → ${rowsStable.coreTbl[0].cpu}）`);
 check((await page.locator('#coreTbl td').first().innerText()).includes('chb-a-1')||(await page.locator('#coreTbl').innerText()).includes('chb-a-1'),'core 表显示容器运行名');
 swap=true;
 await page.waitForTimeout(4000);
 const rowsSwapped=await tableState();
 check(rowsSwapped.coreTbl.map(r=>r.name).join(',')===rowsStable.coreTbl.map(r=>r.name).join(',').replace('chb-a-1','chb-a-3'),'集合一删一增 → 表体只剩新集合（'+rowsSwapped.coreTbl.map(r=>r.name).join(', ')+'）');
 check(rowsSwapped.coreTbl.filter(r=>r.marked).length===1&&rowsSwapped.coreTbl.find(r=>r.marked)?.name===rowsStable.coreTbl[1].name,'集合一删一增 → 未变的行仍是原节点');
 check(rowsSwapped.counts.coreTbl===2,`集合一删一增 → 表体只有一删一增两条记录、其余行不移动（实测 ${rowsSwapped.counts.coreTbl} 条）`);
 out.tables={rowsBefore,rowsStable,rowsSwapped};
 await page.screenshot({path:path.join(root,'polling-monitor.png'),fullPage:true});

 // ── ③ 镜像页导入任务区（假数据）──
 let stage='loading',jobsFetches=0;
 await page.route('**/jobs',r=>{jobsFetches++;r.fulfill(json({ok:true,data:[{job_id:'probe-job',status:'running',stage,message:'探针假任务（浏览器侧拦截）',created_at:'2026-12-17 10:00:00',result:{}}]}));});
 await page.route('**/image-services/exports',r=>r.fulfill(json({ok:true,data:[]})));
 await page.goto(base+'/static/target-admin.html',{waitUntil:'load'});
 await page.waitForSelector('#jobs table',{timeout:45000});
 await page.evaluate(()=>{
   window.__jobsMutations=0;const area=document.getElementById('jobs');
   [...area.children].forEach(c=>{c.__probeMark=1;});
   new MutationObserver(records=>{window.__jobsMutations+=records.length;}).observe(area,{childList:true,subtree:true,characterData:true});
 });
 await page.waitForTimeout(7000);   // 三拍 2s 轮询，假数据不变
 const idle=await page.evaluate(()=>({mutations:window.__jobsMutations,kept:[...document.getElementById('jobs').children].every(c=>c.__probeMark)}));
 check(jobsFetches>=3,`镜像页：进行中任务触发轮询（7s 内 /jobs 拉取 ${jobsFetches} 次）`);
 check(idle.mutations===0&&idle.kept,`镜像页：任务数据未变 → 任务区零 DOM 变动、节点身份保持（实测变动 ${idle.mutations}）`);
 stage='image';
 await page.waitForTimeout(4000);
 const changed=await page.evaluate(()=>({mutations:window.__jobsMutations,text:(document.getElementById('jobs').textContent||'').includes('加载镜像')}));
 check(changed.mutations>0&&changed.text,`镜像页：阶段文字变化 → 重绘并显示新阶段「加载镜像」（变动 ${changed.mutations}）`);
 await page.waitForTimeout(5000);
 const settled=await page.evaluate(()=>window.__jobsMutations);
 check(settled===changed.mutations,`镜像页：数据再次稳定后不再重绘（后续 5s 新增变动 ${settled-changed.mutations}）`);
 out.jobs={jobsFetches,idle,changed};

 // ── ④ 监测页「背景流量与 Snort 告警」运行面板（假数据）──
 let n=0,alertExtra=false,trafficStatus='running';
 await page.route('**/deployment-history?*',r=>r.fulfill(json({ok:true,data:{items:[{deployment_id:'dep-probe',display_name:'探针运行（浏览器侧假数据）',created_at:'2026-12-17 10:00:00',has_network_activity:true}],has_more:false}})));
 await page.route('**/network-activity/batches?*',r=>{
   n++;
   const items={t1:{id:'t1',kind:'traffic',name:'http-flood',protocol:'http',source_id:1,target_id:2,endpoint:'80',rate:50,status:trafficStatus,
       metrics:{requests_per_second:50+n,requests:1000*n,successes:900*n,errors:100*n}},
     p1:{id:'p1',kind:'probe',name:'snort-dmz',node_id:2,interface:'eth0',ruleset_name:'drill-csle',rules_sha256:'abc',status:'running',metrics:{packets:100*n,drops:0,alerts:n}}};
   r.fulfill(json({ok:true,data:{run:{run_id:'run-probe',node_names:{1:'kali',2:'target'},items},items:[{run_id:'run-probe',created_at:'2026-12-17 10:00:00'}],has_more:false,startup_error:null}}));
 });
 const alertRow=i=>({ts:'2026-12-17 10:00:0'+(i+1),detail:{msg:'SQL 注入尝试 #'+i,rule:'1:1000105:1',src_ap:'10.0.0.10:123'+i,dst_ap:'10.0.2.20:80',probe:'snort-dmz',interface:'eth0'}});
 await page.route('**/network-activity/*/alerts?*',r=>r.fulfill(json({ok:true,data:{items:alertExtra?[alertRow(0),alertRow(1)]:[alertRow(0)],next_before_id:null}})));
 await page.goto(base+'/static/monitor.html',{waitUntil:'load'});
 await page.waitForFunction(()=>document.getElementById('networkDeployment').options.length>1,null,{timeout:30000});
 await page.selectOption('#networkDeployment','dep-probe');
 await page.waitForSelector('#networkRuntime table',{timeout:20000});
 await page.waitForTimeout(2500);
 const panel=()=>page.evaluate(()=>{
   const area=document.getElementById('networkRuntime'),tasks=area.children[1],alerts=area.children[2];
   const stop=[...tasks.querySelectorAll('button')].find(b=>b.textContent==='停止任务');
   return {tasksMutations:window.__panel.tasks,alertsMutations:window.__panel.alerts,
     stopKept:!!stop?.__probeMark,stopPresent:!!stop,
     metricsCells:[...tasks.querySelectorAll('tbody tr')].map(tr=>[...tr.cells].map(c=>c.textContent.trim()).filter(x=>/请求\/秒|捕获/.test(x)).join('|')),
     alertRows:alerts.querySelectorAll('tbody tr').length};
 });
 await page.evaluate(()=>{
   const area=document.getElementById('networkRuntime');window.__panel={tasks:0,alerts:0};
   new MutationObserver(r=>{window.__panel.tasks+=r.length;}).observe(area.children[1],{childList:true});
   new MutationObserver(r=>{window.__panel.alerts+=r.length;}).observe(area.children[2],{childList:true,subtree:true});   // 告警表在面板内部重画
   [...area.children[1].querySelectorAll('button')].find(b=>b.textContent==='停止任务').__probeMark=1;
 });
 const panelBefore=await panel();
 await page.waitForTimeout(6500);   // 三拍，指标每拍不同
 const panelStable=await panel();
 check(panelStable.tasksMutations===0,`运行面板：指标每拍变化 → 任务表不重建（表体容器变动 ${panelStable.tasksMutations}）`);
 check(panelStable.stopKept&&panelStable.stopPresent,'运行面板：「停止任务」按钮仍是原节点');
 check(panelStable.metricsCells.join(';')!==panelBefore.metricsCells.join(';'),`运行面板：只就地改「实际数据」文字（${panelBefore.metricsCells[0]} → ${panelStable.metricsCells[0]}）`);
 check(panelStable.alertsMutations===0,`运行面板：告警没变 → 告警表不重画（变动 ${panelStable.alertsMutations}）`);
 alertExtra=true;
 await page.waitForTimeout(4000);
 const panelAlerts=await panel();
 check(panelAlerts.alertsMutations>0&&panelAlerts.alertRows===2,`运行面板：告警多一条 → 重画一次并显示 2 行（变动 ${panelAlerts.alertsMutations}，行 ${panelAlerts.alertRows}）`);
 trafficStatus='stopped';
 await page.waitForTimeout(4000);
 const panelStopped=await panel();
 check(panelStopped.tasksMutations>0&&!panelStopped.stopPresent,`运行面板：任务状态变化 → 任务表重建、停止按钮消失（变动 ${panelStopped.tasksMutations}）`);
 out.networkPanel={panelBefore,panelStable,panelAlerts,panelStopped};
 await page.screenshot({path:path.join(root,'polling-network-panel.png'),fullPage:true});

 // ── ⑤ 审计页「演练」筛选同样是全量下拉 ──
 await page.goto(base+'/static/audit.html',{waitUntil:'load'});
 await page.waitForFunction(()=>document.getElementById('drillSel').options.length>1,null,{timeout:30000}).catch(()=>{});
 const auditShown=await page.evaluate(()=>document.getElementById('drillSel').options.length-1);
 check(auditShown===drillTotal,`审计页「演练」筛选列出全部演练（${auditShown}/${drillTotal}）`);

 out.writes=writes;
 check(writes.length===0,'全程零写请求（实测 '+writes.length+'）');
 fs.writeFileSync(path.join(root,'polling-lists.json'),JSON.stringify(out,null,2));
 await browser.close();
 if(failures.length){console.error('\n✗ 未通过 '+failures.length+' 项');process.exitCode=1;}else console.log('\n✓ 轮询列表复查全部通过');
})().catch(async e=>{console.error(e);process.exitCode=1;try{await browser?.close();}catch{}});
