/* Read-only layout check: 拓扑列表卡片布局固化（固定列宽 + 固定分区）。
   与 topology_navigation_smoke.cjs 同类的只读页面检查：所有非 GET/HEAD/OPTIONS 请求在浏览器层直接中止，
   不点击任何会改变状态的控件；量测每张卡片的 bounding box 与内部各分区的相对位置，
   断言不同内容（长名字 / 按钮数 / 历史条数）的卡片长宽一致、文字与按钮位置一致。
   证据：screenshots/*.png + topology-list-layout.json 写入 BRIDGE_TEST_RUN_DIR。 */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
assert(root&&base,'需要 BRIDGE_TEST_RUN_DIR 与 BRIDGE_TEST_URL（经 scripts/dev-tools.py browser 入口设置）');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 const context=await browser.newContext({viewport:{width:1366,height:900}}),page=await context.newPage();page.setDefaultTimeout(20000);
 const report={mutations:[],errors:[],viewports:{}};
 // 只读硬保证：非安全方法在浏览器层中止（不仅是记录）
 await page.route('**/*',route=>['GET','HEAD','OPTIONS'].includes(route.request().method())?route.continue():route.abort('blockedbyclient'));
 page.on('request',r=>{if(!['GET','HEAD','OPTIONS'].includes(r.method()))report.mutations.push(r.method()+' '+r.url());});
 page.on('pageerror',e=>report.errors.push(e.message));
 fs.mkdirSync(path.join(root,'screenshots'),{recursive:true});
 const measure=()=>page.evaluate(()=>{
   const cards=[...document.querySelectorAll('.topology-card')];
   const rel=(box,card)=>({x:+(box.x-card.x).toFixed(1),y:+(box.y-card.y).toFixed(1),w:+box.width.toFixed(1),h:+box.height.toFixed(1)});
   return cards.map(card=>{
     const cb=card.getBoundingClientRect();
     const q=sel=>card.querySelector(sel),qa=sel=>[...card.querySelectorAll(sel)];
     const h3=q('h3'),tag=q('.tag'),meta=qa('.topology-card-meta p'),actions=q('.actions'),buttons=qa('.actions button.btn'),placeholders=qa('.actions .topology-card-placeholder');
     const fontsOk=getComputedStyle(h3).fontFamily;
     return {
       name:h3?.textContent,title:h3?.getAttribute('title'),
       card:{w:+cb.width.toFixed(1),h:+cb.height.toFixed(1),x:+cb.x.toFixed(1),y:+cb.y.toFixed(1)},
       nameOverflow:h3?h3.scrollWidth>h3.clientWidth:null,
       fontFamily:fontsOk,
       zones:[q('.page-heading'),q('.topology-card-meta'),actions].filter(Boolean).map(z=>rel(z.getBoundingClientRect(),cb)),
       h3:h3?rel(h3.getBoundingClientRect(),cb):null,
       tag:tag?rel(tag.getBoundingClientRect(),cb):null,
       meta:meta.map(p=>({box:rel(p.getBoundingClientRect(),cb),overflow:p.scrollWidth>p.clientWidth})),
       buttons:buttons.map(b=>rel(b.getBoundingClientRect(),cb)),
       placeholders:placeholders.length,
       gridColumns:getComputedStyle(document.querySelector('.topology-cards')).gridTemplateColumns.split(' ').length,
       cjkRendered:(()=>{const c=document.createElement('canvas').getContext('2d');c.font='16px sans-serif';return c.measureText('拓扑管理').width;})(),
     };
   });
 });
 try{
   for(const [label,viewport] of [['1366x900',{width:1366,height:900}],['1920x1080',{width:1920,height:1080}]]){
     await page.setViewportSize(viewport);
     await page.goto(base+'/static/topologies.html',{waitUntil:'networkidle'});
     await page.locator('.topology-card').first().waitFor();
     const cards=await measure();
     assert(cards.length>=2,'列表至少需要两张卡片才能比较布局，当前 '+cards.length+' 张');
     const widths=new Set(cards.map(c=>c.card.w)),heights=new Set(cards.map(c=>c.card.h));
     const same=(pick)=>new Set(cards.map(pick).map(v=>JSON.stringify(v)));
     const zones=same(c=>c.zones),h3s=same(c=>c.h3),tags=same(c=>c.tag),metas=same(c=>c.meta.map(m=>m.box));
     const buttonCounts=cards.map(c=>c.buttons.length);
     const firstRowYs=new Set(cards.map(c=>c.buttons[0]?.y)),buttonWs=new Set(cards.flatMap(c=>c.buttons.map(b=>b.w)));
     report.viewports[label]={cards:cards.length,gridColumns:cards[0].gridColumns,widths:[...widths],heights:[...heights],
       distinctZones:zones.size,distinctH3:h3s.size,distinctTag:tags.size,distinctMeta:metas.size,buttonCounts,
       firstRowButtonYs:[...firstRowYs],buttonWidths:[...buttonWs],placeholderCounts:cards.map(c=>c.placeholders),cjkTextWidth:cards[0].cjkRendered,
       nameOverflowCount:cards.filter(c=>c.nameOverflow).length,fontFamily:cards[0].fontFamily,details:cards};
     await page.screenshot({path:path.join(root,'screenshots',`topology-list-${label}.png`),fullPage:true});
     await page.locator('.topology-card').first().screenshot({path:path.join(root,'screenshots',`topology-card-${label}.png`)});
   }
   for(const [label,v] of Object.entries(report.viewports)){
     assert.strictEqual(v.widths.length,1,`${label}：卡片宽度不一致 ${v.widths}`);
     assert.strictEqual(v.heights.length,1,`${label}：卡片高度不一致 ${v.heights}`);
     for(const key of ['distinctZones','distinctH3','distinctTag','distinctMeta'])
       assert.strictEqual(v[key],1,`${label}：${key} 位置不一致（${v[key]} 种）`);
     assert.strictEqual(v.firstRowButtonYs.length,1,`${label}：首行按钮 y 不一致`);
     assert.strictEqual(v.buttonWidths.length,1,`${label}：按钮宽度不一致 ${v.buttonWidths}`);
     assert(Math.max(...v.buttonCounts)<=4,`${label}：按钮超过两行`);
     // 每张卡 真按钮 + 隐藏占位 = 4：空行靠同尺寸占位撑到与有按钮的卡片一致
     assert(v.placeholderCounts.every((n,i)=>n+v.buttonCounts[i]===4),`${label}：占位未补齐到四格 ${JSON.stringify(v.placeholderCounts)}`);
     assert(v.cjkTextWidth>40,`${label}：中文未按字体渲染（宽度 ${v.cjkTextWidth}）`);
   }
   // 视口从 1366 变到 1920：列数变化但单卡宽度不变
   assert.strictEqual(report.viewports['1366x900'].widths[0],report.viewports['1920x1080'].widths[0],'视口变化后卡片宽度应保持固定');
   assert.notStrictEqual(report.viewports['1366x900'].gridColumns,report.viewports['1920x1080'].gridColumns,'视口变宽后列数应增加');
   assert.deepStrictEqual(report.errors,[]);assert.deepStrictEqual(report.mutations,[]);report.status='passed';
 }catch(e){report.status='failed';report.message=e.message;process.exitCode=1;
   try{await page.screenshot({path:path.join(root,'screenshots','topology-list-failure.png'),fullPage:true});}catch{}}
 finally{fs.writeFileSync(path.join(root,'topology-list-layout.json'),JSON.stringify(report,null,2));
   const {details,...summary}=report;console.log(JSON.stringify(summary,null,2));await context.close();await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
