/* 终端页体检：term.html（CORE 节点终端）与 cterm.html（独立容器终端）。
   参数：node terminal_pages_check.cjs <fixture.json>（terminal_check_fixtures.py 的输出）。
   流程：打开页面自动连接 → 等 PTY 提示符 → 执行 echo / stty size → 改视口验证 PTY 跟随重排 →
        Ctrl+C 打断 sleep 后提示符恢复 → 断开。页面本身的 HTTP 仍只允许 GET；键盘输入经 WS 进入
        节点/容器内的 PTY，是本用例的被测对象（会留 term.node 审计）。
   证据：terminal-check.json + screenshots/term-*.png、cterm-*.png 写入 BRIDGE_TEST_RUN_DIR。 */
const fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE);
const root=process.env.BRIDGE_TEST_RUN_DIR,base=process.env.BRIDGE_TEST_URL;
const fixture=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const screen=page=>page.evaluate(()=>{const b=term.buffer.active;let out='';for(let i=0;i<b.length;i++){const l=b.getLine(i);if(l)out+=l.translateToString(true)+'\n';}return out;});
const grid=page=>page.evaluate(()=>({cols:term.cols,rows:term.rows}));
async function waitScreen(page,expect,timeout=20000){
  const start=Date.now();let text='';
  while(Date.now()-start<timeout){await sleep(250);text=await screen(page);if(text.includes(expect))return text;}
  throw Error('未在终端看到预期输出 '+JSON.stringify(expect)+'，屏幕末尾：'+text.slice(-300));
}
// 发命令后用一个唯一标记 echo 确认提示符已回来，再从屏幕上解析该命令的输出行
let seq=0;
async function runAndSettle(page,command){
  await page.keyboard.type(command,{delay:15});await page.keyboard.press('Enter');await sleep(200);
  const tag='__done_'+(++seq)+'__';
  await page.keyboard.type('echo '+tag,{delay:5});await page.keyboard.press('Enter');
  return waitScreen(page,tag);
}
const ptySize=text=>{const line=text.split('\n').map(s=>s.trim()).filter(s=>/^\d+\s+\d+$/.test(s));return line.length?line[line.length-1]:null;};
async function exercise(page,label,report){
  await page.waitForFunction(()=>document.getElementById('status').textContent==='已连接',{timeout:30000});
  // 等提示符：从屏幕最后一行往上找第一条非空行，须以 # 或 $ 结尾（缓冲区下方是空白行，不能只看末几行）
  await page.waitForFunction(()=>{const t=term.buffer.active;for(let i=t.length-1;i>=0;i--){const l=t.getLine(i);const s=l?l.translateToString(true):'';if(s.trim())return /[#$]\s*$/.test(s);}return false;},{timeout:30000});
  const steps={};
  const mark='终端体检-'+label+'-'+seq;
  steps.echo=(await runAndSettle(page,'echo '+mark)).includes(mark);
  steps.gridBefore=await grid(page);
  steps.ptySizeBefore=ptySize(await runAndSettle(page,'stty size'));
  await page.setViewportSize({width:1000,height:560});await sleep(900);
  steps.gridAfter=await grid(page);
  steps.ptySizeAfter=ptySize(await runAndSettle(page,'stty size'));
  steps.resizeFollowed=steps.gridAfter.cols!==steps.gridBefore.cols||steps.gridAfter.rows!==steps.gridBefore.rows;
  steps.ptyMatchesGrid=steps.ptySizeAfter===steps.gridAfter.rows+' '+steps.gridAfter.cols;
  await page.setViewportSize({width:1366,height:900});await sleep(600);
  // Ctrl+C 打断前台 sleep 后提示符必须回来
  await page.keyboard.type('sleep 40',{delay:10});await page.keyboard.press('Enter');await sleep(600);
  await page.keyboard.press('Control+c');await sleep(300);
  const afterInterrupt='打断恢复-'+label;
  steps.ctrlC=(await runAndSettle(page,'echo '+afterInterrupt)).includes(afterInterrupt);
  steps.title=await page.title();
  // X4（2026-12-15）：主题跟随 workbench 控制台色板——xterm 底色 = --console 且与页面底色无缝，不再是黑客绿 #33ff33 on #0a0a0a
  steps.theme=await page.evaluate(()=>{
    const cssVar=getComputedStyle(document.documentElement).getPropertyValue('--console').trim();
    const probe=document.createElement('div');probe.style.backgroundColor=cssVar;document.body.append(probe);
    const consoleRgb=getComputedStyle(probe).backgroundColor;probe.remove();
    // xterm 把 theme.background 画在 .xterm-viewport（.xterm 容器本身透明）
    return {themeBg:termTheme.background,themeFg:termTheme.foreground,consoleVar:cssVar,consoleRgb,
      xtermBg:getComputedStyle(document.querySelector('.xterm-viewport')||document.querySelector('.xterm')).backgroundColor,
      bodyBg:getComputedStyle(document.body).backgroundColor,headerBg:getComputedStyle(document.querySelector('.header')).backgroundColor};
  });
  steps.themeFollowsPalette=steps.theme.themeBg===steps.theme.consoleVar&&steps.theme.themeFg==='#dbe4ef'
    &&steps.theme.xtermBg===steps.theme.consoleRgb&&steps.theme.bodyBg===steps.theme.consoleRgb;
  await page.screenshot({path:path.join(root,'screenshots',label+'.png')});
  report[label]=steps;
  await page.locator('#connBtn').click();
  await page.waitForFunction(()=>document.getElementById('status').textContent==='未连接',{timeout:10000});
}
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:chromium.executablePath(),args:['--no-sandbox']});
 const context=await browser.newContext({viewport:{width:1366,height:900}});
 const page=await context.newPage();
 const report={errors:[],console:[],failed:[],http:[],mutations:[]};
 await page.route('**/*',r=>['GET','HEAD','OPTIONS'].includes(r.request().method())?r.continue():(report.mutations.push(r.request().method()+' '+r.url()),r.abort()));
 page.on('pageerror',e=>report.errors.push(String(e.message).slice(0,200)));
 page.on('console',m=>{if(m.type()==='error')report.console.push(m.text().slice(0,200));});
 page.on('requestfailed',r=>report.failed.push(r.url().replace(base,'')+' '+(r.failure()?.errorText||'')));
 page.on('response',r=>{if(r.status()>=400)report.http.push(r.status()+' '+r.url().replace(base,''));});
 fs.mkdirSync(path.join(root,'screenshots'),{recursive:true});
 try{
   const q=new URLSearchParams({sid:String(fixture.sid),nid:String(fixture.nid),name:'term-b',identity:fixture.identity});
   await page.goto(base+'/static/term.html?'+q,{waitUntil:'load'});
   await exercise(page,'term',report);
   await page.goto(base+'/static/cterm.html?name='+encodeURIComponent(fixture.container),{waitUntil:'load'});
   await exercise(page,'cterm',report);
   report.verdict='passed';
   // 主题断言（X4）：两个终端页的 xterm 底色都必须等于 --console 且与页面底色无缝
   for(const label of ['term','cterm']) if(!report[label]?.themeFollowsPalette){report.verdict='failed';report.message=label+' 终端主题未跟随控制台色板：'+JSON.stringify(report[label]?.theme);process.exitCode=1;}
 }catch(e){report.verdict='failed';report.message=e.message;process.exitCode=1;try{await page.screenshot({path:path.join(root,'screenshots','terminal-failure.png')});}catch{}}
 finally{fs.writeFileSync(path.join(root,'terminal-check.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
