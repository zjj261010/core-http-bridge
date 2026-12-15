/* 容器行级操作进行中状态（2026-12-15 用户反馈：停止可能要等 docker 的 10s 宽限期，期间容易重复点停止或点到别的按钮）。
   停止请求在浏览器层被拦截并延迟 6s（模拟慢停止），不落到后端；其余请求只允许 GET/HEAD/OPTIONS。
   ① 点「停止」后该行状态变「停止中…」、操作列全部置灰不可点（无 href / onclick）
   ② 再点停止位置 / 调 ctStop / openExec / openTerm → 不发第二个请求，只弹「正在停止，请稍候」
   ③ 6s 内必经一次 5s 轮询，期间保持置灰、行节点不变
   ④ 响应回来后恢复：状态按接口、操作可点
   ⑤ 后端 409 CONTAINER_BUSY（另一页面并发）→ 文案进提示，行恢复
   结果写 container-actions-busy.json，失败置退出码。夹具：tests/integration/container_list_fixtures.py。 */
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
const DELAY_MS=6000;
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 const context=await browser.newContext({viewport:{width:1366,height:900}});
 const page=await context.newPage();page.setDefaultTimeout(30000);
 const errors=[],writes=[];let stopCalls=0,mode='slow';
 page.on('pageerror',e=>errors.push(String(e)));
 // 浏览器对故意模拟的 409 会打一条「Failed to load resource」控制台日志——那不是页面脚本错误，只收 JS 异常与其他 console.error
 page.on('console',m=>{if(m.type()==='error'&&!/^Failed to load resource/.test(m.text()))errors.push(m.text());});
 await page.route('**/*',async r=>{
   const req=r.request();
   // 停止请求在浏览器层拦截：slow 模式延迟 6s 后成功（模拟 docker stop 宽限期），busy409 模式立即回 409（另一页面并发）
   if(req.method()==='POST'&&/\/containers\/standalone\/[^/]+\/stop$/.test(req.url())){
     stopCalls++;
     if(mode==='slow'){await new Promise(res=>setTimeout(res,DELAY_MS));await r.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,data:{name:'x',output:''}})});}
     else await r.fulfill({status:409,contentType:'application/json',body:JSON.stringify({ok:false,error:{code:'CONTAINER_BUSY',message:'容器正被另一页面停止，请等待完成后再操作'}})});
     return;
   }
   if(['GET','HEAD','OPTIONS'].includes(req.method())) return r.continue();
   writes.push(req.method()+' '+req.url());
   await r.abort();
 });
 await page.goto(base+'/static/containers.html',{waitUntil:'load'});
 await page.waitForSelector('#ctList tr td.mono',{timeout:30000});
 const rowOf=name=>page.locator('#ctList tr',{has:page.locator('td.mono',{hasText:name})}).first();
 const name=await page.evaluate(()=>document.querySelector('#ctList tr td:nth-child(2)').textContent);
 const row=rowOf(name);
 const snapshot=()=>page.evaluate(name=>{
   const tr=[...document.getElementById('ctList').rows].find(r=>r.cells[1]?.textContent===name);
   const links=[...tr.cells[4].querySelectorAll('a')];
   return {status:tr.cells[3].textContent.trim(),wait:!!tr.cells[3].querySelector('.st.wait'),
     disabled:links.length>0&&links.every(a=>a.classList.contains('off')&&a.getAttribute('aria-disabled')==='true'&&!a.hasAttribute('href')),
     labels:links.map(a=>a.textContent),toast:document.getElementById('toast').textContent,toastShown:getComputedStyle(document.getElementById('toast')).display!=='none'};
 },name);
 const failures=[];const check=(cond,msg)=>{if(!cond)failures.push(msg);};
 const idle=await snapshot();
 check(!idle.wait&&/^Up|^Exited/.test(idle.status),`初始状态不对：${JSON.stringify(idle)}`);
 // ① 点停止 → 进行中
 const pollDuringBusy=page.waitForResponse(r=>r.url().includes('/containers/standalone')&&!r.url().endsWith('/stop')&&r.request().method()==='GET',{timeout:DELAY_MS}).then(()=>true).catch(()=>false);
 await row.locator('a',{hasText:'停止'}).click();
 const busy=await snapshot();
 check(busy.wait&&busy.status==='停止中…',`点停止后状态应显示停止中：${JSON.stringify(busy)}`);
 check(busy.disabled,`进行中操作列应置灰不可点：${JSON.stringify(busy)}`);
 check(stopCalls===1,'应只发起一次停止请求：'+stopCalls);
 await page.screenshot({path:path.join(root,'container-actions-busy.png'),fullPage:true});
 // ② 重复点击 / ctStop / openExec / openTerm → 不发第二个请求，只提示
 await row.locator('a',{hasText:'停止'}).click({force:true}).catch(()=>{});
 await page.evaluate(n=>{ctStop(n);openExec(n);openTerm(n);},name);
 const again=await snapshot();
 check(stopCalls===1,'重复点击不得再发停止请求：'+stopCalls);
 check(again.toast.includes('正在停止，请稍候')&&again.toastShown,`应提示正在进行中：${again.toast}`);
 check(await page.evaluate(()=>document.getElementById('execBar').style.display!=='flex'),'进行中不应打开 exec 栏');
 // ③ 轮询期间保持
 const polled=await pollDuringBusy;
 const during=await snapshot();
 check(polled,'窗口内应至少经历一次列表轮询');
 check(during.wait&&during.disabled&&during.status==='停止中…',`轮询不得解除进行中状态：${JSON.stringify(during)}`);
 // ④ 响应回来后恢复
 await page.waitForFunction(n=>{const tr=[...document.getElementById('ctList').rows].find(r=>r.cells[1]?.textContent===n);return tr&&!tr.cells[3].querySelector('.st.wait');},name,{timeout:DELAY_MS+5000});
 const restored=await snapshot();
 check(!restored.wait&&!restored.disabled&&/^(Up|Exited)/.test(restored.status),`完成后应恢复：${JSON.stringify(restored)}`);
 check(restored.labels.join('|')===idle.labels.join('|'),`操作列应恢复原样：${restored.labels} vs ${idle.labels}`);
 // ⑤ 后端 409 → 文案进提示，行恢复
 mode='busy409';
 await page.evaluate(n=>ctStop(n),name);
 await page.waitForFunction(()=>{const t=document.getElementById('toast');return getComputedStyle(t).display!=='none'&&t.textContent.includes('另一页面');},null,{timeout:8000});
 await page.waitForFunction(n=>{const tr=[...document.getElementById('ctList').rows].find(r=>r.cells[1]?.textContent===n);return tr&&!tr.cells[3].querySelector('.st.wait');},name,{timeout:8000});
 const after409=await snapshot();
 check(!after409.wait&&!after409.disabled,`409 后行应恢复可操作：${JSON.stringify(after409)}`);
 check(errors.length===0,'页面报错：'+errors.join(' | '));
 check(writes.length===0,'除拦截的停止请求外不得有写请求：'+writes.join(';'));
 const report={status:failures.length?'failed':'passed',failures,stopCalls,name,idle,busy,again,during,restored,after409,errors,writes};
 fs.writeFileSync(path.join(root,'container-actions-busy.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report,null,2));
 if(failures.length)process.exitCode=1;
 await browser.close();
})().catch(e=>{console.error(e);process.exitCode=1;});
