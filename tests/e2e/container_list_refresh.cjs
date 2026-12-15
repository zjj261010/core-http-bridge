/* 容器列表轮询刷新闪烁检查（只读，2026-12-15 用户报障：有容器时刷新页面闪烁）。
   首屏渲染后连续观察 ≥ 2 个轮询周期（11.5s）：
   ① 占位闪现：MutationObserver 记录表体新增节点含「加载中」的次数 + 50ms 采样表体文本
   ② 行节点复用：首屏每个 <tr> 打标记，窗口结束后当前行必须还是同一批节点（未被 innerHTML 重建）
   ③ 行增删：表体 childList 不得新增/删除行（容器集合静止时）
   ④ 焦点保持：预先聚焦某行复选框，窗口结束后 activeElement 仍是该节点
   ⑤ 列表仍实时：行内状态文案与 /containers/standalone 返回一致（按容器名集合 + 状态首词比对）
   只允许 GET/HEAD/OPTIONS；结果写 container-list-refresh.json，失败置退出码。
   夹具：tests/integration/container_list_fixtures.py（三个 standalone-list-check-* 保活容器）。 */
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
const WINDOW_MS=11500;
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 const context=await browser.newContext({viewport:{width:1366,height:900}});
 const page=await context.newPage();page.setDefaultTimeout(30000);
 const errors=[],writes=[];
 page.on('pageerror',e=>errors.push(String(e)));
 page.on('console',m=>{if(m.type()==='error')errors.push(m.text());});
 await page.route('**/*',r=>['GET','HEAD','OPTIONS'].includes(r.request().method())?r.continue():(writes.push(r.request().method()+' '+r.url()),r.abort()));
 await page.goto(base+'/static/containers.html',{waitUntil:'load'});
 await page.waitForSelector('#ctList tr td.mono',{timeout:30000});
 const out=await page.evaluate(async windowMs=>{
   const tb=document.getElementById('ctList');
   const rows0=[...tb.rows];
   rows0.forEach((r,i)=>{r.__listCheck='first-'+i;});
   const box=rows0[0]?.querySelector('input[type=checkbox]');
   if(box) box.focus();
   const log={added:0,removed:0,placeholderMutations:0,cellUpdates:0,checkboxCellMutations:0};
   const texts={before:rows0.map(r=>r.cells[3]?.textContent||'')};
   const mo=new MutationObserver(list=>{
     for(const m of list){
       if(m.target===tb){
         log.added+=m.addedNodes.length;log.removed+=m.removedNodes.length;
         for(const n of m.addedNodes) if((n.textContent||'').includes('加载中')) log.placeholderMutations++;
       }else{
         log.cellUpdates++;
         const td=m.target.nodeType===1?m.target:m.target.parentElement;
         if(td?.cellIndex===0) log.checkboxCellMutations++;
       }
     }
   });
   mo.observe(tb,{childList:true,subtree:true});
   let samples=0,placeholderSamples=0;
   const timer=setInterval(()=>{samples++;if(tb.textContent.includes('加载中'))placeholderSamples++;},50);
   await new Promise(r=>setTimeout(r,windowMs));
   clearInterval(timer);mo.disconnect();
   const rows1=[...tb.rows];
   const live=await (await fetch('/containers/standalone')).json();
   const items=live.data||[];
   return {
     rowsBefore:rows0.length,rowsAfter:rows1.length,
     sameNodes:rows0.length===rows1.length&&rows0.every((r,i)=>r===rows1[i]),
     marksKept:rows1.filter(r=>r.__listCheck).length,
     focusKept:!!box&&document.activeElement===box,
     samples,placeholderSamples,...log,
     statusBefore:texts.before[0],statusAfter:rows1[0]?.cells[3]?.textContent||'',
     namesDom:rows1.map(r=>r.cells[1]?.textContent||''),namesApi:items.map(c=>c.name),
     stateDom:rows1.map(r=>(r.cells[3]?.textContent||'').split(' ')[0]),stateApi:items.map(c=>String(c.status||'').split(' ')[0]),
   };
 },WINDOW_MS);
 await page.screenshot({path:path.join(root,'container-list-refresh.png'),fullPage:true});
 const failures=[];
 if(!out.rowsBefore) failures.push('列表为空，量不出闪烁——先运行 tests/integration/container_list_fixtures.py');
 if(out.placeholderMutations||out.placeholderSamples) failures.push(`轮询出现「加载中」占位：mutations=${out.placeholderMutations} samples=${out.placeholderSamples}/${out.samples}`);
 if(out.added||out.removed) failures.push(`轮询重建了行节点：added=${out.added} removed=${out.removed}`);
 if(!out.sameNodes) failures.push(`行节点未复用：before=${out.rowsBefore} after=${out.rowsAfter} marksKept=${out.marksKept}`);
 if(out.checkboxCellMutations) failures.push(`复选框单元格被重建 ${out.checkboxCellMutations} 次（会丢焦点）`);
 if(!out.focusKept) failures.push('轮询后复选框焦点丢失');
 if(JSON.stringify([...out.namesDom].sort())!==JSON.stringify([...out.namesApi].sort())) failures.push('页面行集合与接口不一致：'+JSON.stringify([out.namesDom,out.namesApi]));
 if(JSON.stringify(out.stateDom)!==JSON.stringify(out.stateApi)) failures.push('状态列与接口不一致：'+JSON.stringify([out.stateDom,out.stateApi]));
 if(errors.length) failures.push('页面报错：'+errors.join(' | '));
 if(writes.length) failures.push('不得产生写请求：'+writes.join(';'));
 const report={status:failures.length?'failed':'passed',failures,out,errors,writes};
 fs.writeFileSync(path.join(root,'container-list-refresh.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report,null,2));
 if(failures.length)process.exitCode=1;
 await browser.close();
})().catch(e=>{console.error(e);process.exitCode=1;});
