/* 真机接入 UI 只读走查（2026-12-16 首做于验收目录，12-17 入库；浏览器只发 GET，改动只在页面内存里——不保存不部署）：
   新建拓扑 → 添加真机 → 落点在视野内、真实点击可选中、节点 id 单前缀（rh-1，12-17 修正双前缀）→ 属性面板
   → 凭据 / 模式切换（切路由再切回隧道，凭据不丢）→ 改名后凭据仍在 →「真机接入设置」弹窗：
   「生成新凭据」空名本地拦截（不发请求、聚焦到凭据名，12-17 补）→「查看公钥」文本框无内联样式、样式来自
   .install-command（12-17 补）。结果写 realhost-panel.json，失败置退出码。 */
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
 await page.getByRole('button',{name:'添加真机'}).click();
 await page.waitForTimeout(800);
 // ① 落点与选中：新加的真机缺省点要在可视区（画布 overflow:clip，滚不进来），真实点击（不 force）要能命中
 out.added=await page.evaluate(()=>{const n=document.querySelector('.canvas-node.real-host');const r=n.getBoundingClientRect();const c=n.closest('.topology-canvas').getBoundingClientRect();
   return {id:n.dataset.nodeId,visibleInCanvas:r.top>=c.top&&r.bottom<=c.bottom,selected:n.classList.contains('selected'),inspectorName:document.querySelector('.topology-panel-body.topology-properties input')?.value};});
 check(out.added.id==='rh-1','新加真机的节点 id 是 rh-1（单前缀；此前是 rh-rh-1）');
 check(out.added.visibleInCanvas&&out.added.selected,'新加真机落在画布可视区且已选中');
 check(out.added.inspectorName==='真机 1','属性面板显示真机名称「真机 1」');
 await page.locator('.canvas-node.real-host').first().click();
 await page.waitForTimeout(500);
 out.clicked=await page.evaluate(()=>({selected:document.querySelector('.canvas-node.real-host')?.classList.contains('selected'),inspectorName:document.querySelector('.topology-panel-body.topology-properties input')?.value}));
 check(out.clicked.selected&&out.clicked.inspectorName==='真机 1','真实点击真机节点 → 选中并打开属性面板');
 await shot('realhost-1-added');
 // ② 凭据 / 模式切换：切到路由模式凭据行隐藏，切回隧道要还原；改名触发重绘后凭据仍在
 const panel=page.locator('.topology-panel-body.topology-properties');
 const credSel=panel.locator('.real-host-mode-only select').first();
 const credOptions=await credSel.locator('option').evaluateAll(os=>os.map(o=>o.value).filter(Boolean));
 if(credOptions.length){
   await credSel.selectOption(credOptions[0]);await page.waitForTimeout(300);
   out.credentialPicked=await credSel.inputValue();
   const modeSel=panel.locator('select').filter({has:page.locator('option[value="routed"]')}).first();
   await modeSel.selectOption('routed');await page.waitForTimeout(300);
   out.credentialRowHiddenInRouted=await page.evaluate(()=>document.querySelector('.real-host-mode-only')?.hidden);
   await modeSel.selectOption('tunnel');await page.waitForTimeout(300);
   out.credentialAfterBack=await page.evaluate(()=>document.querySelector('.real-host-mode-only select')?.value);
   check(out.credentialRowHiddenInRouted===true&&out.credentialAfterBack===out.credentialPicked,'切路由再切回隧道：凭据行隐藏 / 凭据还原');
   await panel.locator('input').first().fill('真机 甲');await page.waitForTimeout(600);
   out.credentialAfterRename=await page.evaluate(()=>document.querySelector('.real-host-mode-only select')?.value);
   check(out.credentialAfterRename===out.credentialPicked,'改名重绘后凭据仍在');
 } else { out.credentialPicked='（无已登记凭据，跳过）';console.log('  · 没有已登记凭据，凭据 / 模式切换段跳过'); }
 await shot('realhost-2-inspector');
 // ③ 设置弹窗：生成新凭据空名本地拦截；查看公钥文本框样式来自类
 await page.getByRole('button',{name:'真机接入设置'}).click();
 await page.waitForSelector('dialog[open]');
 await page.waitForTimeout(1200);
 out.settings=await page.evaluate(()=>{const d=document.querySelector('dialog[open]');const text=el=>(el?.textContent||'').trim().replace(/\s+/g,' ');
   return {title:text(d.querySelector('h2')),credentialRows:d.querySelectorAll('tbody tr').length,pool:(text(d).match(/当前地址池：[^。]*/)||[''])[0],inlineStyles:d.querySelectorAll('[style]').length};});
 check(out.settings.title==='真机接入设置'&&out.settings.credentialRows>0,'设置弹窗打开且凭据表有记录（'+out.settings.credentialRows+' 行）');
 const writesBefore=writes.length;
 await page.getByRole('button',{name:'生成新凭据',exact:true}).click();
 await page.waitForTimeout(500);
 out.emptyName=await page.evaluate(()=>{const d=document.querySelector('dialog[open]');
   return {message:(d.textContent||'').includes('请填凭据名'),focusOnName:[...d.querySelectorAll('input')].some(i=>i===document.activeElement&&i.placeholder==='如 rh-kali-01')};});
 check(out.emptyName.message&&out.emptyName.focusOnName&&writes.length===writesBefore,'「生成新凭据」空名：本地提示 + 聚焦凭据名，不发请求');
 await shot('realhost-3-settings');
 if(out.settings.credentialRows>0){
   await page.getByRole('button',{name:'查看公钥'}).first().click();
   await page.waitForTimeout(500);
   out.pubkey=await page.evaluate(()=>{const ds=[...document.querySelectorAll('dialog[open]')];const d=ds.at(-1);const box=d.querySelector('textarea');const cs=getComputedStyle(box);
     return {dialogs:ds.length,hasTextarea:!!box,inlineStyle:box?.getAttribute('style'),className:box?.className,fontSize:cs.fontSize,fontFamily:cs.fontFamily,widthRatio:box?Math.round(box.getBoundingClientRect().width/d.querySelector('form,div')?.getBoundingClientRect().width*100):0,hasCommand:(box?.value||'').length>10};});
   check(out.pubkey.dialogs===2&&out.pubkey.hasTextarea&&out.pubkey.hasCommand,'「查看公钥」：第二层弹窗带安装命令文本框');
   check(out.pubkey.inlineStyle===null&&out.pubkey.className.includes('install-command')&&out.pubkey.fontSize==='12px','公钥文本框：无内联样式、样式来自 .install-command（字号 '+out.pubkey.fontSize+'）');
   check(out.pubkey.fontFamily!=='inherit'&&!out.pubkey.fontFamily.startsWith('system-ui'),'公钥文本框：等宽字体（'+out.pubkey.fontFamily.slice(0,30)+'…）');
   await shot('realhost-4-pubkey');
   await page.keyboard.press('Escape');
   await page.waitForTimeout(300);
 }
 out.writes=writes;out.errors=errors;out.dialogs=dialogs;
 check(errors.length===0,'页面无运行时错误（实测 '+errors.length+'）');
 check(writes.length===0,'全程零写请求（实测 '+writes.length+(writes.length?'：'+writes.join(' | '):'')+'）');
 fs.writeFileSync(path.join(root,'realhost-panel.json'),JSON.stringify(out,null,2));
 await browser.close();
 if(failures.length){console.error('\n✗ 未通过 '+failures.length+' 项');process.exitCode=1;}else console.log('\n✓ 真机接入 UI 走查全部通过');
})().catch(async e=>{console.error(e);process.exitCode=1;try{await browser?.close();}catch{}});
