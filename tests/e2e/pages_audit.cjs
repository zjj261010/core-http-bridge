/* Read-only page audit: 管理平台全部页面的统一体检（与 topology_navigation_smoke.cjs 同类，只读）。
   所有非 GET/HEAD/OPTIONS 请求在浏览器层中止；只做导航与量测，不点击会改变状态的控件。
   覆盖：7 个独立页 + 壳（index.html）的 7 个 Tab（审计 iframe 内文档）。
   每页采集：控制台错误 / 页面异常 / 失败请求 / ≥400 响应 / 横向溢出 / 越界元素 / 无可访问名称的控件 /
   过小点击区 / 文本裁切 / UI 文本中的 emoji / 内联 style 数量 / 中文字体渲染。
   证据：report.json + screenshots/<name>-<viewport>.png 写入 BRIDGE_TEST_RUN_DIR。 */
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
if(!root||!base){console.error('需要 BRIDGE_TEST_RUN_DIR 与 BRIDGE_TEST_URL');process.exit(2);}
const PAGES=[
  ['overview','/static/overview.html'],['images','/static/target-admin.html'],['containers','/static/containers.html'],
  ['instances','/static/instances.html'],['topologies','/static/topologies.html'],['monitor','/static/monitor.html'],
  ['audit','/static/audit.html'],
];
const TABS=['overview','images','containers','instances','topologies','monitor','audit'];
const VIEWPORTS=[['1366',{width:1366,height:900}],['1024',{width:1024,height:768}]];
const probe=()=>{ // 在目标文档内执行，返回统一指标
  const doc=document,win=window;
  const nameOf=el=>{
    const t=(el.textContent||'').trim();
    if(t)return t;
    return el.getAttribute('aria-label')||el.getAttribute('title')||el.getAttribute('placeholder')||(el.labels&&el.labels.length?el.labels[0].textContent.trim():'')||'';
  };
  const visible=el=>{const r=el.getBoundingClientRect();const cs=getComputedStyle(el);return r.width>0&&r.height>0&&cs.visibility!=='hidden'&&cs.display!=='none';};
  const snippet=el=>{const cls=typeof el.className==='string'?el.className.split(' ').slice(0,2).join('.'):'';const id=el.id?'#'+el.id:'';const txt=(el.textContent||'').trim().replace(/\s+/g,' ').slice(0,30);return el.tagName.toLowerCase()+id+(cls?'.'+cls:'')+(txt?' "«'+txt+'»"':'');};
  const de=doc.documentElement;
  const all=[...doc.querySelectorAll('body *')].filter(visible);
  const overflowX=Math.max(0,de.scrollWidth-de.clientWidth);
  const offenders=all.filter(el=>{const r=el.getBoundingClientRect();return r.right>win.innerWidth+1&&r.width>0&&!el.closest('.data-table-wrap, .table-wrap, [style*="overflow"]');})
    .slice(0,6).map(el=>({el:snippet(el),right:Math.round(el.getBoundingClientRect().right)}));
  const unnamedButtons=all.filter(el=>(el.tagName==='BUTTON'||el.tagName==='A'||el.getAttribute('role')==='button')&&!nameOf(el)).map(snippet);
  const unnamedInputs=all.filter(el=>['INPUT','SELECT','TEXTAREA'].includes(el.tagName)&&!['checkbox','radio','hidden','file','submit','button'].includes(el.type||'')&&!nameOf(el)&&!el.closest('label')).map(snippet);
  const smallTargets=all.filter(el=>['BUTTON','A'].includes(el.tagName)||el.classList.contains('btn')).filter(el=>{const r=el.getBoundingClientRect();return r.height<28||r.width<28;}).map(el=>({el:snippet(el),w:Math.round(el.getBoundingClientRect().width),h:Math.round(el.getBoundingClientRect().height)})).slice(0,10);
  const clipped=all.filter(el=>(el.tagName==='BUTTON'||el.classList.contains('btn')||el.tagName==='A')&&el.scrollWidth>el.clientWidth+1&&getComputedStyle(el).overflow!=='visible').map(snippet).slice(0,10);
  const emojiRe=/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B50}\u{2705}\u{274C}]/u;
  // 只看会渲染出来的文本：<script>/<style> 里的字符（▶ ✗ 等符号在 JS 字符串里）不算 UI emoji
  const emojiHits=[];const walker=doc.createTreeWalker(doc.body,NodeFilter.SHOW_TEXT,{acceptNode:node=>/^(SCRIPT|STYLE|NOSCRIPT)$/.test(node.parentNode?.tagName)?NodeFilter.FILTER_REJECT:NodeFilter.FILTER_ACCEPT});let n;
  while((n=walker.nextNode())){if(emojiRe.test(n.nodeValue)){emojiHits.push(n.nodeValue.trim().replace(/\s+/g,' ').slice(0,40));if(emojiHits.length>=12)break;}}
  const c=doc.createElement('canvas').getContext('2d');c.font='16px sans-serif';const cjk=c.measureText('拓扑管理').width;
  const inlineStyles=doc.querySelectorAll('body [style]').length;
  const radii=new Set(),fonts=new Set();for(const el of all.slice(0,400)){radii.add(getComputedStyle(el).borderRadius);fonts.add(getComputedStyle(el).fontSize);}
  return {title:doc.title,h1:[...doc.querySelectorAll('h1')].map(h=>h.textContent.trim()).slice(0,3),
    overflowX,offenders,unnamedButtons,unnamedInputs,smallTargets,clipped,emojiHits,inlineStyles,
    buttons:doc.querySelectorAll('button').length,links:doc.querySelectorAll('a').length,inputs:doc.querySelectorAll('input,select,textarea').length,
    tables:doc.querySelectorAll('table').length,cjkWidth:cjk,fontFamily:getComputedStyle(doc.body).fontFamily.slice(0,60),
    distinctRadii:radii.size,distinctFontSizes:fonts.size,bodyText:doc.body.innerText.replace(/\s+/g,' ').slice(0,400)};
};
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 fs.mkdirSync(path.join(root,'screenshots'),{recursive:true});
 const report={pages:{},tabs:{},mutations:[]};
 for(const [vpLabel,viewport] of VIEWPORTS){
   const context=await browser.newContext({viewport});
   const page=await context.newPage();page.setDefaultTimeout(20000);
   await page.route('**/*',route=>['GET','HEAD','OPTIONS'].includes(route.request().method())?route.continue():(report.mutations.push(route.request().method()+' '+route.url()),route.abort('blockedbyclient')));
   const wire=(target,bucket)=>{
     target.console?.(m=>{if(m.type()==='error')bucket.console.push(m.text().slice(0,200));});
     target.pageerror?.(e=>bucket.errors.push(String(e.message).slice(0,200)));
     target.requestfailed?.(r=>bucket.failed.push(r.url().replace(base,'')+' '+(r.failure()?.errorText||'')));
     target.response?.(r=>{if(r.status()>=400)bucket.http.push(r.status()+' '+r.url().replace(base,''));});
   };
   // ── 独立页 ──
   for(const [name,url] of PAGES){
     const bucket={console:[],errors:[],failed:[],http:[]};wire(page,bucket);
     await page.goto(base+url,{waitUntil:'networkidle'}).catch(e=>bucket.errors.push('goto: '+e.message));
     await page.waitForTimeout(600);
     const metrics=await page.evaluate(probe).catch(e=>({probeError:String(e.message)}));
     await page.screenshot({path:path.join(root,'screenshots',`page-${name}-${vpLabel}.png`),fullPage:true}).catch(()=>{});
     report.pages[`${name}@${vpLabel}`]={...bucket,...metrics};
   }
   // ── 壳 + 各 Tab（审计 iframe 内文档）──
   for(const tab of TABS){
     const bucket={console:[],errors:[],failed:[],http:[]};wire(page,bucket);
     await page.goto(base+'/#'+tab,{waitUntil:'networkidle'}).catch(e=>bucket.errors.push('goto: '+e.message));
     await page.waitForTimeout(900);
     let metrics={};
     try{
       const frame=page.frames().find(f=>f!==page.mainFrame()&&f.url().includes('/static/'));
       if(frame){await frame.waitForLoadState('networkidle').catch(()=>{});metrics=await frame.evaluate(probe);}
       const shell=await page.evaluate(()=>({title:document.title,activeTab:document.body.dataset.activeTab,sidebarItems:[...document.querySelectorAll('.side-tab')].map(t=>t.textContent.trim()),width:innerWidth}));
       metrics.shell=shell;metrics.frameUrl=frame?frame.url().replace(base,''):null;
     }catch(e){metrics.probeError=String(e.message);}
     await page.screenshot({path:path.join(root,'screenshots',`shell-${tab}-${vpLabel}.png`),fullPage:false}).catch(()=>{});
     report.tabs[`${tab}@${vpLabel}`]={...bucket,...metrics};
   }
   await context.close();
 }
 fs.writeFileSync(path.join(root,'pages-audit.json'),JSON.stringify(report,null,2));
 // 摘要
 const issues=[];
 for(const [k,v] of Object.entries({...report.pages,...report.tabs})){
   for(const e of v.errors||[])issues.push(`${k} 页面异常: ${e}`);
   for(const c of (v.console||[]))issues.push(`${k} 控制台: ${c}`);
   for(const f of (v.failed||[]))issues.push(`${k} 请求失败: ${f}`);
   for(const h of (v.http||[]))issues.push(`${k} HTTP: ${h}`);
   if(v.overflowX>0)issues.push(`${k} 横向溢出 ${v.overflowX}px: ${JSON.stringify(v.offenders).slice(0,200)}`);
   if((v.unnamedButtons||[]).length)issues.push(`${k} 无名按钮/链接 ${v.unnamedButtons.length}: ${JSON.stringify(v.unnamedButtons).slice(0,200)}`);
   if((v.unnamedInputs||[]).length)issues.push(`${k} 无标签输入 ${v.unnamedInputs.length}: ${JSON.stringify(v.unnamedInputs).slice(0,200)}`);
   if((v.smallTargets||[]).length)issues.push(`${k} 过小点击区 ${v.smallTargets.length}: ${JSON.stringify(v.smallTargets).slice(0,200)}`);
   if((v.clipped||[]).length)issues.push(`${k} 文本裁切 ${v.clipped.length}: ${JSON.stringify(v.clipped).slice(0,200)}`);
   if((v.emojiHits||[]).length)issues.push(`${k} emoji ${v.emojiHits.length}: ${JSON.stringify(v.emojiHits).slice(0,200)}`);
 }
 console.log('mutations:',report.mutations.length);
 console.log(issues.length?issues.join('\n'):'（无自动检出的问题）');
 await browser.close();
})().catch(e=>{console.error(e);process.exitCode=1;});
