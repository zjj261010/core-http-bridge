(() => {
  'use strict';
  const P=Platform,{el,button,field,input,select,checkbox,table,api}=P;
  const app=document.getElementById('app');let images=[],manifests={},jobTimer,jobCount=0;
  P.navigation('target-admin.html');
  const uid=prefix=>prefix+'-'+(crypto.randomUUID?crypto.randomUUID():[...crypto.getRandomValues(new Uint8Array(16))].map(b=>b.toString(16).padStart(2,'0')).join(''));  // randomUUID 仅安全上下文(HTTPS/localhost)可用, HTTP+IP 访问走 getRandomValues 回退
  const stateName=value=>({applied:'已生效',pending:'已保存待生效',unconfigured:'未配置服务',incomplete:'已保存待完善',failed:'生效失败'})[value]||value;
  const importStatus={queued:'排队中',running:'处理中',succeeded:'已完成',partial:'部分完成',failed:'失败',interrupted:'已中断'};
  const importStage={queued:'等待处理',unpacking:'解包',validating:'校验归档',loading:'准备加载',image:'加载镜像',services:'服务配置',manifest:'清单'};
  const guarded=(message,fn)=>async()=>{try{await fn();}catch(error){P.localMessage(message,error.message,true);}};
  const noticeArea=()=>el('div',{'aria-live':'polite'});
  function imageSection(title, contents, actions=null, variant=''){
    return el('section',{class:'image-dialog-section '+variant},
      el('div',{class:'image-dialog-section-title'},el('h3',{},title),actions),
      el('div',{class:'image-dialog-section-body'},contents));
  }
  function modeGroup(title,...contents){
    return el('section',{class:'mode-group'},el('h4',{},title),contents);
  }
  async function waitSessionIdle(id){
    // stop 是异步收尾；轮询直到该会话离开活动态（1=定义/6=关闭），最多 ~18s
    for(let i=0;i<12;i++){
      await new Promise(r=>setTimeout(r,1500));
      try{
        const ss=await api('/api/sessions');
        const list=Array.isArray(ss)?ss:(ss.data||ss.sessions||[]);
        const s=list.find(x=>String(x.id)===String(id));
        if(!s||s.state===1||s.state===6)return true;
      }catch(error){}
    }
    return false;
  }
  function blockingSessions(sessions = [], onStopped = null){
    const states={2:'配置中',3:'启动中',4:'运行中',5:'停止中'};
    return sessions.length ? table(['CORE 会话','状态','操作'],sessions.map(session=>{
      const stop=button('停止会话',async()=>{
        stop.disabled=true;
        try{
          await api('/api/sessions/'+session.id+'/stop','POST',{});
          await waitSessionIdle(session.id);
          if(onStopped)await onStopped();
        }catch(error){P.notice(error.message,true);stop.disabled=false;}
      },true);
      return [session.id,states[session.state]||'状态待确认',
        el('div',{class:'actions'},stop,
          el('a',{href:'/static/topologies.html?session='+encodeURIComponent(session.id),target:'_blank',rel:'noopener'},'查看会话'))];
    })) : null;
  }
  let imageQuery='';
  // ── 镜像类别（2026-12-10）：词表存平台侧，按 ref 单选；下拉末尾两个入口项只开弹窗不发请求 ──
  let categories=[],categoryFilter='',categorySelect=null;
  const NONE='__none__',MANAGE='__manage__',NEW='__new__';
  const categoryName=id=>(categories.find(c=>c.id===id)||{}).name||'';
  // 数量一律按当前镜像列表本地算：导入任务轮询那条刷新路径只换 images，用服务端计数会漂
  function categoryCounts(){
    const out={};for(const c of categories)out[c.id]=0;let none=0;
    for(const im of images){const id=im.category?.id;if(id&&Object.hasOwn(out,id))out[id]++;else none++;}
    out.none=none;return out;
  }
  function filterOptions(counts){
    return [['','全部类别'],...categories.map(c=>[c.id,c.name+'（'+counts[c.id]+'）']),
      [NONE,'未分类（'+counts.none+'）'],[NEW,'新增类别…'],[MANAGE,'管理类别…']];
  }
  function syncCategoryFilter(){          // 选项有变化才重绘，保住焦点与展开态
    if(!categorySelect)return;
    const options=filterOptions(categoryCounts()),signature=JSON.stringify(options);
    if(categorySelect.dataset.signature===signature)return;
    categorySelect.dataset.signature=signature;
    categorySelect.replaceChildren(...options.map(([value,label])=>el('option',{value},label)));
    categorySelect.value=categoryFilter||'';
  }
  // 批量删除（2026-12-08）：镜像 / 导入任务记录——逐项走单删接口，占用中的镜像失败并保留
  const imageBatch=P.batchDeleter({keyOf:im=>im.ref,labelOf:im=>im.ref,
    deleteOne:im=>api('/targets/image/delete','POST',{ref:im.ref}),done:load,rowCount:()=>images.length,
    hint:'已被容器或部署使用的镜像会被拒绝并保留，其余照常删除。',
    extra:{label:n=>'设置类别'+(n?'（'+n+'）':''),run:items=>batchCategoryDialog(items.map(im=>im.ref))}});
  const jobBatch=P.batchDeleter({keyOf:job=>job.job_id,labelOf:job=>(job.created_at||'')+' · '+String(job.job_id||'').slice(0,12),
    deletable:job=>['succeeded','failed','partial','interrupted'].includes(job.status)?'':'任务进行中，完成后才能删除',
    deleteOne:job=>api('/jobs/'+job.job_id,'DELETE'),done:loadJobs,rowCount:()=>jobCount,
    hint:'只删除任务记录，不影响已导入的镜像；进行中的任务不可删。'});
  function renderInventory(){
    const area=document.getElementById('imageInventory');if(!area)return;
    const q=(imageQuery||'').trim().toLowerCase();
    const list=images.filter(im=>(!q||im.ref.toLowerCase().includes(q))
      &&(!categoryFilter||(categoryFilter===NONE?!im.category:im.category?.id===categoryFilter)));
    const note=[];
    if(q||categoryFilter)note.push('匹配 '+list.length+' / '+images.length+' 个镜像');
    if(categoryFilter)note.push('类别：'+(categoryFilter===NONE?'未分类':categoryName(categoryFilter)));
    P.replace(area,imageBatch.bar(renderInventory),imageTable(list),
      note.length?el('p',{class:'muted'},note.join(' · ')):null);
    syncCategoryFilter();
  }
  async function load(){
    const data=await api('/targets');images=data.images;manifests=data.manifests;
    categories=Array.isArray(data.categories)?data.categories:[];
    if(categoryFilter&&categoryFilter!==NONE&&!categories.some(c=>c.id===categoryFilter))categoryFilter='';
    const search=input(imageQuery,()=>{imageQuery=search.value;renderInventory();});
    categorySelect=select(filterOptions(categoryCounts()),categoryFilter||'',value=>{
      if(value===NEW||value===MANAGE){       // 入口项只开弹窗，筛选保持不变
        categorySelect.value=categoryFilter||'';
        if(value===NEW)categoryCreateDialog(null);else categoryManageDialog();return;}
      categoryFilter=value;renderInventory();});
    categorySelect.dataset.signature=JSON.stringify(filterOptions(categoryCounts()));
    app.replaceChildren(el('header',{class:'page-heading'},el('div',{},el('div',{class:'eyebrow'},'资源管理'),el('h1',{},'镜像管理'),el('p',{class:'muted'},'声明镜像提供的完整服务，在模板与节点中选择实际启用项。')),button('导入',importImage,true)),
      el('div',{class:'form-grid'},field('搜索镜像（名称 / 标签）',search),field('类别',categorySelect)),
      el('div',{id:'imageInventory'}),el('section',{id:'jobs',class:'surface'}));
    renderInventory();
    await loadJobs();
  }
  function imageTable(items){
    return table([imageBatch.headCell(items,renderInventory),'镜像 / 标签','类别','本地大小','导入时间','操作'],items.map(image=>[
      imageBatch.cell(image,renderInventory),
      image.ref,categoryCell(image),P.bytes(image.size_bytes),
      // 导入时间三级兜底（后端 import_time_kind）：清单/登记时间直接显示；只剩 docker 创建时间的标明「创建于」
      image.import_time?(image.import_time_kind==='created'?'创建于 ':'')+image.import_time:'—',
      el('div',{class:'actions'},button('详情',()=>openImage(image.ref),true),button('导出',()=>exportImage(image.ref)),
        button('删除镜像',()=>removeImage(image.ref)))
    ]));
  }
  function categoryCell(image){
    // 表格里只显示（2026-12-10 用户定稿：类别不在这里改，修改入口在详情抽屉）
    return image.category?.id?categoryName(image.category.id)||'—':el('span',{class:'muted'},'未分类');
  }
  async function refreshCategories(){
    const data=await api('/targets/categories');
    categories=Array.isArray(data?.categories)?data.categories:[];
    if(categoryFilter&&categoryFilter!==NONE&&!categories.some(c=>c.id===categoryFilter))categoryFilter='';
  }
  function batchCategoryDialog(refs){
    const message=noticeArea(),pick=select([['','请选择类别'],[NONE,'未分类'],...categories.map(c=>[c.id,c.name])],'',()=>{});
    const modal=P.modal('设置类别',el('div',{},
      el('p',{},'将把以下 '+refs.length+' 个镜像设为所选类别（含被当前筛选隐藏的已勾选项）。只改平台侧归类：不改镜像内容、不触发服务生效、不影响模板与部署。'),
      el('p',{class:'mono batch-preview'},refs.slice(0,5).join('、')+(refs.length>5?' …等 '+refs.length+' 项':'')),
      field('类别',pick),message));
    modal.footer.append(button('取消',modal.close),button('确认设置',guarded(message,async()=>{
      if(!pick.value)throw Error('请选择类别');
      const result=await api('/targets/image/category','POST',{refs,category_id:pick.value===NONE?'':pick.value});
      for(const im of images)if(refs.includes(im.ref))im.category=result.category??null;
      imageBatch.clear();modal.finish();renderInventory();
      P.notice('已为 '+refs.length+' 个镜像设置类别：'+(result.category?result.category.name:'未分类'));
    }),true));
  }
  function categoryCreateDialog(assignRef,done){
    const message=noticeArea(),name=input('',()=>{});
    const modal=P.modal('新增类别',el('div',{},
      el('p',{class:'muted'},'类别词表存放在平台，不写入镜像包；已有离线镜像包无需重新打包。'),
      field('类别名称',name),message));
    modal.footer.append(button('取消',modal.close),button('创建',guarded(message,async()=>{
      if(!name.value.trim())throw Error('请填写类别名称');
      const created=await api('/targets/categories','POST',{name:name.value});
      await refreshCategories();
      if(assignRef){   // 从单元格进入：创建后顺手把该镜像归入
        const result=await api('/targets/image/category','POST',{refs:[assignRef],category_id:created.id});
        for(const im of images)if(im.ref===assignRef)im.category=result.category??null;
      }
      modal.finish();renderInventory();if(done)done();
      P.notice('类别已创建：'+created.name+(assignRef?'，并已归入 '+assignRef:''));
    }),true));
  }
  function categoryManageDialog(done){   // done：词表变了之后回调（详情抽屉用它刷新自己的类别下拉）
    const body=el('div'),modal=P.modal('管理类别',body,[],()=>{});
    let message=noticeArea();            // 每次重绘换新——上一次的失败提示不残留到下一次操作之后
    const renderRows=()=>{message=noticeArea();return P.replace(body,message,
      el('p',{class:'muted'},'改名只改显示名，镜像归属不变；删除要求该类别下没有镜像。'),
      table(['类别','镜像数','操作'],categories.map(c=>[c.name,String(categoryCounts()[c.id]),
        el('div',{class:'actions'},button('改名',()=>renameRow(c)),button('删除',()=>removeCategory(c)))])));};
    const vocabularyChanged=()=>{renderRows();if(done)done();};   // 词表变了：本表与调用方都要刷新
    function renameRow(c){
      const area=noticeArea(),name=input(c.name,()=>{});
      const box=P.modal('改名 · '+c.name,el('div',{},field('类别名称',name),area));
      box.footer.append(button('取消',box.close),button('保存',guarded(area,async()=>{
        await api('/targets/categories/'+encodeURIComponent(c.id),'POST',{name:name.value});
        await refreshCategories();box.finish();vocabularyChanged();renderInventory();
      }),true));
    }
    async function removeCategory(c){
      if(!confirm('删除类别「'+c.name+'」？该类别下没有镜像时才能删除。'))return;
      try{
        await api('/targets/categories/'+encodeURIComponent(c.id),'DELETE');
        if(categoryFilter===c.id)categoryFilter='';
        await refreshCategories();vocabularyChanged();renderInventory();P.notice('类别已删除：'+c.name);
      }catch(error){P.localMessage(message,error.message,true);}   // 仍有镜像时 409，原因就地显示
    }
    renderRows();
    modal.footer.append(button('新增类别…',()=>categoryCreateDialog(null,vocabularyChanged)),button('关闭',modal.close));
  }
  async function removeImage(ref){if(!confirm('删除本地镜像 '+ref+'？已被容器或部署使用的镜像会被拒绝。'))return;await api('/targets/image/delete','POST',{ref});await load();}
  async function loadJobs(){
    clearTimeout(jobTimer);const area=document.getElementById('jobs');if(!area)return;
    const [jobs,exports]=await Promise.all([api('/jobs'),api('/image-services/exports')]);if(!area.isConnected)return;
    jobCount=jobs.length;
    const finished=jobs.filter(job=>['succeeded','failed','partial','interrupted'].includes(job.status));
    const renderJobs=()=>{                    // 批量勾选的就地重渲（不重新拉数据，轮询才拉）
      const imports=table([jobBatch.headCell(finished,renderJobs),'时间','状态 / 阶段','结果','操作'],jobs.slice().reverse().map(job=>{
        const refs=Object.keys(job.result?.pieces?.image?.receipt?.images||{});
        return [
          jobBatch.cell(job,renderJobs),
          job.created_at,(importStatus[job.status]||job.status)+' · '+(importStage[job.stage]||job.stage||'等待处理'),
          el('div',{},job.message||'',Object.entries(job.result?.pieces||{}).map(([name,item])=>el('p',{},name+'：'+item.detail))),
          el('div',{class:'actions'},
            ['failed','partial','interrupted'].includes(job.status)?button('续办',()=>resumeImport(job)):
              button('查看结果',()=>P.modal('任务结果',P.fields(job.result||{}),[button('刷新',loadJobs)])),
            ['succeeded','failed','partial','interrupted'].includes(job.status)?button('删除任务',async()=>{if(!confirm('删除该导入任务记录？不影响已导入的镜像。'))return;await api('/jobs/'+job.job_id,'DELETE');await loadJobs();}):null,
            refs.length === 1 ? button('打开镜像详情',()=>openImage(refs[0])) : null)
        ];
      }));
      const exported=table(['镜像','状态 / 阶段','结果','操作'],exports.slice().reverse().map(job=>[
        job.image_ref,job.state+' / '+(job.stage||'等待处理'),job.message||'',
        job.state==='succeeded'?el('a',{href:job.download},'下载完整镜像包'):['failed','interrupted'].includes(job.state)?button('重新导出',()=>exportImage(job.image_ref,null,'full')):'后台处理中'
      ]));
      P.replace(area,el('h2',{},'导入任务'),jobBatch.bar(renderJobs),imports,el('h2',{},'完整包导出任务'),exported);
    };
    // 轮询不整块重建：任务数据没变就不重绘（此前轮询每 2s 把整块换成新节点，悬停态 / 文字选中 / 焦点都被清一次）；
    // 焦点还在任务区里（键盘操作中、刚点过勾选框）时也先不重绘，等下一拍——没重绘就不记签名，数据变了迟早会画上去
    const signature=JSON.stringify([jobs,exports]);
    if(signature!==area.dataset.signature&&!area.contains(document.activeElement)){area.dataset.signature=signature;renderJobs();}
    const importing=jobs.some(job=>['queued','running'].includes(job.status));
    if(area.dataset.importing==='true' && !importing){
      const data=await api('/targets');
      if(area.isConnected){
        images=data.images;
        categories=Array.isArray(data.categories)?data.categories:categories;
        renderInventory();
      }
    }
    area.dataset.importing=String(importing);
    if(importing||exports.some(job=>['queued','running'].includes(job.state)))jobTimer=setTimeout(()=>loadJobs().catch(error=>P.notice(error.message,true)),2000);
  }

  async function resumeImport(job){const record=await api('/jobs/'+job.job_id),message=noticeArea();const imagePath=input('',()=>{});const body=el('div',{},el('p',{},'沿用已接收文件和已完成结果。如镜像文件已移动，可重新指定路径；配置内容在镜像详情中导入和修改。'),field('新的镜像路径（可留空）',imagePath),message);const modal=P.modal('续办导入',body);modal.footer.append(button('取消',modal.close),button('继续导入',guarded(message,async()=>{const patch=imagePath.value?{image_path:imagePath.value,defer_services:true}:{defer_services:true};await api('/jobs/'+job.job_id+'/resume','POST',patch);modal.close();await loadJobs();}),true));}
  async function exportImage(ref,catalog=null,initialScope='config'){const message=noticeArea(),scope=select([['config','配置与脚本'],['full','完整镜像包']], initialScope,()=>{});const modal=P.modal('导出',el('div',{},field('导出范围',scope),el('p',{class:'muted'},'配置与脚本包含全部附件；完整包另含镜像本体，后台打包后下载。'),message));modal.footer.append(button('取消',modal.close),button('开始导出',guarded(message,async()=>{if(scope.value==='config'){if(catalog)await P.downloadConfig(catalog);else {const response=await fetch('/image-services/export?ref='+encodeURIComponent(ref));if(!response.ok){const data=await response.json();throw Error(P.errorText(data.detail));}P.download(await response.blob(),'image-config.zip');}P.localMessage(message,'配置与脚本已生成。');}else {let job=await api('/image-services/export/full','POST',{ref});P.localMessage(message,'完整包正在后台生成。');const poll=async()=>{if(!modal.dialog.open)return;try{job=await api('/image-services/exports/'+job.job_id);P.localMessage(message,job.message||'处理阶段：'+job.stage);if(job.state==='succeeded'){message.replaceChildren(el('a',{href:job.download},'下载完整镜像包（'+Math.round(job.size/1024/1024)+' MiB）'));}else if(job.state!=='failed'&&job.state!=='interrupted')setTimeout(poll,2000);}catch(error){P.localMessage(message,error.message,true);}};setTimeout(poll,1000);}}),true));}
  async function openImage(ref){
    let baseline=await api('/image-services/detail?ref='+encodeURIComponent(ref)),work=P.clone(baseline),dirty=false;
    const message=noticeArea(),body=el('div'),modal=P.modal('镜像详情',body,[],()=>{});
    modal.dialog.classList.add('image-dialog');
    const changed=()=>{dirty=true;};
    let draft=null;
    const draftDirty=()=>draft && JSON.stringify(draft.value)!==draft.initial;
    /* 类别（2026-12-10 用户定稿：表格里只显示，修改在详情里；类别是「基本信息」表的一行，不另起模块）。
     * 独立的轻量保存——不走底部「确定」的服务生效流程，也不进 work/baseline 的草稿对比；
     * 选了没保存就关闭，要像其他未保存改动一样先确认 */
    let categoryDirty=false,categoryPick=null,categorySave=null;
    const categoryArea=el('div',{class:'actions'}),categoryNote=el('span',{class:'muted'});
    const categoryNoteSay=(text,error=false)=>{categoryNote.className=error?'notice error':'muted';categoryNote.textContent=text;};
    const savedCategory=()=>images.find(im=>im.ref===ref)?.category?.id||'';
    function renderCategory(){
      const current=savedCategory();
      categoryDirty=false;
      categoryNoteSay('');
      categoryPick=select([['','未分类'],...categories.map(c=>[c.id,c.name]),[NEW,'新增类别…'],[MANAGE,'管理类别…']],current,value=>{
        if(value===NEW||value===MANAGE){categoryPick.value=current;   // 入口项只开弹窗，不留在下拉上
          if(value===NEW)categoryCreateDialog(ref,renderCategory);else categoryManageDialog(renderCategory);return;}
        categoryDirty=value!==current;categorySave.disabled=!categoryDirty;categoryNoteSay('未保存');});
      categoryPick.setAttribute('aria-label','类别');
      categorySave=button('保存类别',async()=>{
        try{
          const result=await api('/targets/image/category','POST',{refs:[ref],category_id:categoryPick.value});
          const mine=images.find(im=>im.ref===ref);if(mine)mine.category=result.category??null;
          renderInventory();renderCategory();
          categoryNoteSay('已保存：'+(result.category?result.category.name:'未分类'));
        }catch(error){categoryNoteSay(error.message,true);}   // 失败时归属未变
      });
      categorySave.disabled=!categoryDirty;
      P.replace(categoryArea,categoryPick,categorySave,categoryNote);
    }
    modal.guard(()=>dirty || !!draftDirty() || categoryDirty);
    const close=modal.close;
    /* exploit_id（2026-12-03 拆分）：模式级属性，入口只在启动模式弹窗（exploits 上下文经参数传入 modesDialog）。
     * 显示取自清单读取（含运行时 CVE 注入），键=mode_id；
     * 手动绑定走清单编辑接口（POST /targets/manifest/{name}）——不触发服务重编译，imgmode 执行名保持稳定 */
    const manifestMap={};   // {mode_id: exploit_id}
    const manifestName=work.target_name||'';
    if(manifestName)api('/targets/manifest/'+encodeURIComponent(manifestName)).then(man=>{
      for(const s of man.services||[])if(s.exploit_id&&s.mode_id&&!manifestMap[s.mode_id])manifestMap[s.mode_id]=s.exploit_id;
      if(!draft)render();   // 用户已在编辑表单/模式弹窗时不打断
    }).catch(()=>{});
    const exploitContext={map:manifestMap,set:setExploit};
    function setExploit(mode,done){
      api('/validation/exploits').then(list=>{
        const exploits=list.exploits||[],msg=noticeArea();
        const pick=select([['','（空 = 按 CVE 自动匹配）']].concat(exploits.map(x=>[x.exploit_id,x.exploit_id+(x.cve&&x.cve.length?' · '+x.cve.join('/'):'')])),manifestMap[mode.id]||'');
        const pane=el('div',{},
          el('p',{class:'muted'},'为漏洞模式显式绑定利用实现（exploit_id）。有 CVE 编号的模式留空即可自动匹配；无 CVE 编号的漏洞在此手动绑定。绑定只写入清单声明，不影响服务定义、已注册执行名与已部署节点。'),
          field('exploit_id',pick),msg);
        const box=P.modal('设定 exploit_id · '+(mode.name||'模式'),pane);
        box.footer.append(button('取消',box.close),button('保存',guarded(msg,async()=>{
          if(!manifestName)throw Error('该镜像没有关联清单，无法绑定');
          const man=await api('/targets/manifest/'+encodeURIComponent(manifestName));
          const rows=(man.services||[]).filter(s=>s.mode_id===mode.id);
          if(!rows.length)throw Error('清单中未找到该模式的条目');
          for(const row of rows){if(pick.value)row.exploit_id=pick.value;else delete row.exploit_id;}
          await api('/targets/manifest/'+encodeURIComponent(manifestName),'POST',{manifest:man});
          if(pick.value)manifestMap[mode.id]=pick.value;else delete manifestMap[mode.id];
          box.close();
          P.localMessage(message,'exploit_id 已写入清单：'+(pick.value||'（已清除，恢复按 CVE 自动匹配）'));
          if(done)done();
        },true)));
      }).catch(error=>P.localMessage(message,error.message,true));
    }
    /* 一致性状态灯 + 生效失败红条（2026-12-23 inn 复盘：发布≠生效、失败只藏 message，
     * 两个坑都靠这里可见化——僵尸修订一出现就能看见、可一键闭合） */
    const consistencyNotice=()=>{
      const c=work.consistency;
      if(!c||c.state==='ok')return null;
      if(c.state==='unknown')return el('p',{class:'muted'},'清单一致性未能核对：'+(c.note||'未知原因'));
      const parts=[];
      if(c.content_drift)parts.push('清单内容与已生效修订 '+(c.applied_version||'—')+' 不一致（改过未生效）');
      if(c.applied_unactivated)parts.push('已生效指向的修订缺少激活记录');
      if((c.unactivated||[]).length)parts.push('存在已发布待生效的修订 '+c.unactivated.join('、'));
      return parts.length?el('p',{class:'notice'},'⚠ '+parts.join('；')+'。请核对服务清单后点「确认保存并生效」，模板面板将改用新修订。'):null;
    };
    const failedNotice=()=>work.state==='failed'&&work.message
      ?el('p',{class:'notice error'},'✗ '+work.message+(work.failed_stage?'（阶段：'+work.failed_stage+'）':'')):null;
    function render(){
      draft=null;
      renderCategory();
      const metadata=P.fields({镜像:ref,类别:categoryArea,镜像标识:work.image_id,平台:work.info.platform,本地大小:P.bytes(work.info.size),工作目录:work.info.workdir,启动入口:work.info.entrypoint,启动命令:work.info.command,标签:work.info.tags,配置状态:stateName(work.state),处理阶段:work.failed_stage||work.stage||'—'});
      const serviceActions=el('div',{class:'actions'},
        button('导入清单',()=>chooseCatalog(work,acceptPreview)),button('导出当前配置与脚本',()=>P.downloadConfig(work)),
        button('新增服务',()=>editService(null),true));
      const serviceRows=work.services.map(service=>[
        el('div',{class:JSON.stringify(service)!==JSON.stringify(baseline.services.find(s=>s.id===service.id))?'changed-row':''},service.name||'未命名服务'),
        service.software||'—',service.description||'—',String(service.modes.length),
        el('div',{class:'actions'},serviceDetailsButton(service),button('编辑',()=>editService(service)),button('移除声明',()=>deleteDeclaration(service)))
      ]);
      const imports=(work.imports||[]).map(item=>button('预览导入 '+item.created_at,()=>{
        const rows=item.catalog.services.map(incoming=>{
          const existing=work.services.find(s=>s.id===incoming.id||s.name.toLocaleLowerCase()===incoming.name.toLocaleLowerCase());
          return {incoming,existing,match_id:existing?.id,action:existing?'skip':'add'};
        });
        previewImport({rows,legacy_sources:item.catalog.legacy_sources,legacy_templates:item.catalog.legacy_templates},work,acceptPreview,body);
      }));
      P.replace(body,message,
        imageSection('基本信息',[metadata,failedNotice(),consistencyNotice(),work.message?el('p',{class:'notice'},work.message):null,blockingSessions(work.activation_blockers, () => openImage(ref)),
          work.migration_note?el('p',{class:'muted'},work.migration_note):null],null,'image-metadata'),
        imageSection('服务清单',[table(['服务','软件版本','用途','启动模式','操作'],serviceRows),
          el('p',{class:'muted'},'清单包含镜像的全部服务。暂时不运行时在模板或节点取消启用；移除声明不会卸载镜像软件。')],serviceActions),
        imports.length?imageSection('已接收的导入记录',el('div',{class:'actions'},imports)):null);
      modal.footer.replaceChildren(button('取消',close),button('确定',guarded(message,review),true));
    }
    function serviceDetailsButton(service){const action=button('详情',()=>{if(draftDirty()&&!confirm('放弃当前服务表单尚未暂存的修改？'))return;if(draft)render();modesDialog(service,work,updated=>{work.services[work.services.findIndex(s=>s.id===service.id)]=updated;changed();render();},exploitContext);});action.dataset.returnId=service.id;return action;}
    function acceptPreview(value){work=value;changed();render();P.localMessage(message,'导入内容已合入本次编辑，尚未保存或注册。');}
    function editService(service){
      if(draftDirty()&&!confirm('放弃当前服务表单尚未暂存的修改？'))return;
      render();
      const copy=P.clone(service||{id:uid('service'),name:'',software:'',description:'',ports:[],modes:[]});
      const name=input(copy.name,value=>copy.name=value);
      const form=imageSection(service?'编辑服务 · '+service.name:'新增服务',[
        el('div',{class:'form-grid'},field('服务名称',name),field('软件版本',input(copy.software,value=>copy.software=value))),
        field('用途说明',input(copy.description,value=>copy.description=value)),
        modeGroup('监听端口',P.ports(copy.ports)),
        el('div',{class:'actions'},button('取消编辑',render),button('暂存此服务',()=>{
          if(!copy.name.trim()){P.localMessage(message,'请填写服务名称',true);message.scrollIntoView({block:'nearest'});return;}
          if(work.services.some(s=>s.id!==copy.id&&s.name.trim().toLocaleLowerCase()===copy.name.trim().toLocaleLowerCase())){
            P.localMessage(message,'服务名称重复',true);message.scrollIntoView({block:'nearest'});return;
          }
          const index=work.services.findIndex(s=>s.id===copy.id);
          if(index<0)work.services.push(copy);else work.services[index]=copy;
          changed();render();
        },true))
      ],null,'mode-editor');
      draft={value:copy,initial:JSON.stringify(copy)};
      body.append(form);
      form.scrollIntoView({block:'start'});
      name.focus({preventScroll:true});
    }
    function deleteDeclaration(service){const area=el('section',{class:'surface'},el('h3',{},'移除 '+service.name+' 的声明？'),el('p',{},'会移除本清单中的该服务及其模式，不卸载软件，不直接停止已有节点。旧模板和历史实现继续保留。若只是本次不运行，请保留声明并在模板或节点取消启用。'),el('p',{class:'muted'},'相关模板修订：'+(work.references?.revisions?.length||0)+'；最终确认时统一核对引用。'),el('div',{class:'actions'},button('保留',render),button('确认移除声明',()=>{work.services=work.services.filter(s=>s.id!==service.id);changed();render();})));body.append(area);area.scrollIntoView({block:'nearest'});}
    async function review(){
      if(draft){P.localMessage(message,'请先暂存服务修改或取消当前服务编辑。',true);return;}
      const result=await api('/image-services/'+work.catalog_id+'/validate','POST',{services:work.services});
      const status=await api('/image-services/activation-status').catch(()=>null);
      const blockers=status?.blockers||[];
      const acknowledgment=checkbox(false,()=>{
        apply.disabled=!acknowledgment.querySelector('input').checked||!status||blockers.length>0||result.issues.length>0;
      },'我确认保存并向 CORE 注册此配置。若后续需要重启 CORE，全部会话将受影响。');
      const guidance=!status?'CORE 状态暂不可用，可以先保存配置。':blockers.length?
        '请先停止下列活动会话。也可以先保存配置，稍后生效。':'独立修订可以直接注册，已停止的会话可以保留。';
      P.replace(body,message,imageSection('最后确认', [
        P.fields({声明服务:work.services.map(s=>s.name),新增服务:work.services.filter(s=>!baseline.services.some(old=>old.id===s.id)).map(s=>s.name),移除声明:baseline.services.filter(s=>!work.services.some(now=>now.id===s.id)).map(s=>s.name),受引用模板修订:work.references?.revisions||[]}),
        el('div',{class:'notice'},guidance),blockingSessions(blockers, () => review()),
        result.issues.length?P.fields({待完善项:result.issues}):null,acknowledgment]));
      modal.content.scrollTop=0;
      const save=async action=>{const record=await api('/image-services/'+work.catalog_id+'/commit','POST',{...work,base_revision:work.revision,action,acknowledge:acknowledgment.querySelector('input').checked,request_id:uid('request')});work={...work,...record};baseline=P.clone(work);dirty=false;render();P.localMessage(message,stateName(record.state)+'。'+(record.message||''),record.state==='failed');await load();};
      const apply=button('确认保存并生效',guarded(message,()=>save('apply')),true);apply.disabled=true;
      modal.footer.replaceChildren(button('返回修改',render),button('仅保存，稍后生效',guarded(message,()=>save('save'))),apply);
    }
    render();
  }
  function modesDialog(service,catalog,saved,exploits){
    const work=P.clone(service),initial=JSON.stringify(service),message=noticeArea(),body=el('div'),modal=P.modal(service.name+' · 启动模式',body);
    modal.dialog.classList.add('image-dialog');
    let editing=null;
    const moved=[];
    modal.guard(()=>JSON.stringify(work)!==initial||moved.length>0,'放弃当前启动模式尚未暂存的修改？');
    function validateLocal(){
      const names=work.modes.map(mode=>mode.name.trim().toLocaleLowerCase());
      const validNames=names.every(Boolean)&&new Set(names).size===names.length;
      const issues=validNames?[]:['模式名称不能为空或重复'];
      for(const mode of work.modes)if(mode.strategy==='script'&&!mode.files.some(file=>file.role==='startup'))issues.push(mode.name+' 缺少启动脚本');
      P.localMessage(message,issues.join('；'),!!issues.length);
      return validNames;
    }
    function render(focusEditor=false){
      const add=button('新增模式',()=>{
        const mode={id:uid('mode'),name:'新模式',strategy:'script',interpreter:'sh',workdir:'/',args:'',env:[],ports:null,depends_on:[],default:!work.modes.length,files:[],cve:[],vulnerable:null};
        work.modes.push(mode);editing=mode.id;render(true);
      },true);
      // 漏洞标注（纯声明元数据，平台不验证实际是否存在该漏洞）
      const vulnTag=mode=>{
        if(mode.vulnerable===true)return el('span',{class:'cve-tag cve-vuln'},...(mode.cve||[]).length?mode.cve:['有']);
        if(mode.vulnerable===false)return el('span',{class:'cve-tag cve-baseline'},'无');
        return el('span',{class:'muted'},'未知');
      };
      // exploit_id 仅漏洞模式可绑定（模式级属性）；设定走清单接口，不随本弹窗的暂存/commit 链
      const exploitTag=mode=>{
        if(mode.vulnerable!==true)return el('span',{class:'muted'},'—');
        const xid=exploits?.map?.[mode.id];
        return el('div',{class:'actions'},
          xid?el('span',{class:'mono'},xid):el('span',{class:'muted'},'未设定'),
          exploits?.set?button('设定',()=>exploits.set(mode,()=>render())):null);
      };
      const rows=work.modes.map(mode=>[
        el('span',{class:mode.id===editing?'mode-row-active':''},mode.name),
        ({script:'脚本',manual:'手动',legacy:'原有实现附件'})[mode.strategy],
        vulnTag(mode),
        exploitTag(mode),
        el('div',{},mode.files.filter(file=>file.role==='startup').map(file=>el('div',{},file.name))),
        checkbox(mode.default,checked=>{work.modes.forEach(item=>item.default=checked&&item.id===mode.id);render();}),
        el('div',{class:'actions'},
          button('编辑 / 脚本',()=>{editing=mode.id;render(true);}),
          button('删除模式',()=>{work.modes=work.modes.filter(item=>item.id!==mode.id);editing=null;render();}))
      ]);
      const mode=work.modes.find(item=>item.id===editing);
      const form=mode?editor(mode):null;
      P.replace(body,message,imageSection('模式列表',[
        el('p',{class:'muted'},'节点每次只选择此服务的一种启动模式。exploit_id 是漏洞模式的属性——仅漏洞模式可绑定利用实现，保存写入清单声明，不影响服务定义。'),
        table(['模式','启动方式','漏洞标注','exploit_id','启动脚本','默认','操作'],rows)
      ],add),form,moveEditor());
      validateLocal();
      if(focusEditor && form){
        form.scrollIntoView({block:'start'});
        form.querySelector('input').focus({preventScroll:true});
      }
    }
    function moveEditor(){const candidates=catalog.services.filter(s=>s.id!==service.id).flatMap(s=>s.modes.filter(m=>!moved.some(item=>item.serviceId===s.id&&item.modeId===m.id)).map(m=>({service:s,mode:m})));if(!candidates.length)return null;const chooser=select(candidates.map((item,index)=>[String(index),item.service.name+' / '+item.mode.name]),'0',()=>{});return imageSection('将旧模式合并到此服务',[field('来源服务 / 模式',chooser),el('p',{class:'muted'},'确定后移入模式；来源服务没有剩余模式时移除其空声明。取消本弹窗不会影响来源服务。旧模板和运行记录保持原修订。'),button('暂存移入',()=>{const item=candidates[Number(chooser.value)];const mode=P.clone(item.mode);mode.default=false;work.modes.push(mode);moved.push({serviceId:item.service.id,modeId:item.mode.id});render();})]);}
    function editor(mode){const fileArea=el('div'),environment=mode.env??[];
      function files(){fileArea.replaceChildren(table(['用途','文件','摘要','操作'],mode.files.map((item,index)=>[({startup:'启动',shutdown:'停止',validate:'就绪检查'})[item.role],item.name,item.sha256.slice(0,12),el('div',{class:'actions'},el('a',{href:'/image-services/attachments/'+item.sha256+'?name='+encodeURIComponent(item.name),download:item.name},'导出'),button('上移',()=>{if(index){[mode.files[index-1],mode.files[index]]=[mode.files[index],mode.files[index-1]];files();}}),button('移除',()=>{mode.files.splice(index,1);files();validateLocal();}))])));}
      files();const role=select([['startup','启动'],['shutdown','停止'],['validate','就绪检查']],'startup',()=>{});const upload=el('input',{type:'file',multiple:true,onchange:async event=>{try{for(const file of event.target.files){const attachment=await api('/image-services/attachments?name='+encodeURIComponent(file.name)+'&role='+role.value,'POST',file,true);const index=mode.files.findIndex(f=>f.name===attachment.name&&f.role===attachment.role);if(index<0)mode.files.push(attachment);else mode.files[index]=attachment;}files();validateLocal();}catch(error){P.localMessage(message,error.message,true);}}});
      const override=el('div');
      const effectivePorts=el('div');
      function summarizePorts(){
        const rows=mode.ports??service.ports;
        P.replace(effectivePorts,el('p',{class:'muted'},'生效端口声明 · '+(mode.ports==null?'从服务继承':'此模式覆盖')),
          rows.length?table(['监听地址','协议','端口'],rows.map(row=>[
            row.address||'0.0.0.0',(row.protocol||'tcp').toUpperCase(),
            row.end&&row.end!==row.port?row.port+'–'+row.end:row.port
          ])):el('p',{class:'muted'},'未声明端口'));
      }
      function renderPorts(){
        const overrides=mode.ports!=null;
        P.replace(override,checkbox(overrides,value=>{mode.ports=value?P.clone(service.ports):null;renderPorts();},
          '此模式覆盖服务端口'),overrides?P.ports(mode.ports,summarizePorts):null,effectivePorts);
        summarizePorts();
      }
      renderPorts();
      const dependencies=catalog.services.filter(s=>s.id!==service.id).map(s=>{const existing=(mode.depends_on||[]).find(d=>d.service_id===s.id),dep={service_id:s.id};const options=select([['','任一模式'],...s.modes.map(m=>[m.id,m.name])],existing?.mode_id||'',value=>{const item=mode.depends_on.find(d=>d.service_id===s.id);if(item)item.mode_id=value||null;});options.disabled=!existing;return el('div',{class:'actions'},checkbox(!!existing,checked=>{mode.depends_on??=[];mode.depends_on=mode.depends_on.filter(d=>d.service_id!==s.id);if(checked)mode.depends_on.push(dep);options.disabled=!checked;},s.name),options);});
      const purpose=field('导入用途',role), filePicker=field('选择脚本文件',upload);
      return imageSection('编辑模式 · '+mode.name,[
        el('div',{class:'form-grid'},
          field('模式名称',input(mode.name,value=>{mode.name=value;validateLocal();})),
          field('启动方式',select([['script','按脚本启动'],['manual','仅手动操作'],...(mode.implementation?[['legacy','保留原有实现附件']]:[])],mode.strategy,value=>{mode.strategy=value;validateLocal();})),
          field('执行器',select([['sh','sh'],['bash','bash'],['python3','python3'],['shebang','按脚本声明']],mode.interpreter||'sh',value=>mode.interpreter=value)),
          field('工作目录',input(mode.workdir||'/',value=>mode.workdir=value))),
        // 漏洞标注（纯声明元数据：给人看的提示，平台不验证实际是否有洞，也不参与就绪检查）
        // 顺序: 先定性(漏洞状态)后细节(CVE 编号)——漏洞状态决定"这是不是可攻击环境", CVE 是它的索引细节
        el('div',{class:'form-grid'},
          field('漏洞状态',select([['','未知'],['true','有'],['false','无']],mode.vulnerable===true?'true':mode.vulnerable===false?'false':'',value=>{mode.vulnerable=value===''?null:value==='true';if(value==='true'&&!(mode.cve||[]).length)mode.cve=['CVE-0000-0000'];})),
          field('CVE 标注（逗号分隔，可空）',input((mode.cve||[]).join(', '),value=>{mode.cve=value.split(',').map(s=>s.trim()).filter(Boolean);}))),
        field('传给启动脚本的参数',input(mode.args||'',value=>mode.args=value)),
        modeGroup('脚本文件',fileArea,el('div',{class:'form-grid'},purpose,filePicker),
          el('p',{class:'muted'},'脚本随本次模式暂存，服务在镜像详情最后确认时统一注册。')),
        modeGroup('环境变量',P.keyValues(environment,()=>{mode.env=environment;})),
        modeGroup('端口',override,el('p',{class:'muted'},'端口声明用于组合与就绪检查。脚本实际监听的端口由脚本、启动参数或环境变量决定。')),
        dependencies.length?modeGroup('依赖服务',dependencies):null
      ],null,'mode-editor');
    }
    modal.footer.append(button('取消',modal.close),button('确定并暂存回镜像详情',()=>{if(!validateLocal())return;for(const item of moved){const source=catalog.services.find(s=>s.id===item.serviceId);source.modes=source.modes.filter(m=>m.id!==item.modeId);if(!source.modes.length){catalog.services=catalog.services.filter(s=>s.id!==source.id);for(const target of [...catalog.services,work])for(const mode of target.modes)for(const dep of mode.depends_on||[])if(dep.service_id===source.id)dep.service_id=work.id;}}saved(work);modal.finish();},true));render();
  }
  async function chooseCatalog(catalog,accepted){const file=el('input',{type:'file',accept:'.zip,.json',onchange:async event=>{try{const chosen=event.target.files[0];if(!chosen)return;const preview=await api('/image-services/import/preview?ref='+encodeURIComponent(catalog.image_ref),'POST',chosen,true);const parent=document.querySelector('dialog[open] .dialog-content');previewImport(preview,catalog,accepted,parent);}catch(error){P.notice(error.message,true);}}});file.click();}
  function previewImport(preview,catalog,accepted,parent){const content=el('div'),area=imageSection('导入冲突预览',content),message=noticeArea();const choices=preview.rows.map(row=>{row=P.clone(row);const name=input(row.incoming.name,value=>row.incoming.name=value);const action=select([['skip','跳过'],...(row.match_id?[['replace','替换服务及全部模式']]:[]),['add','新增独立服务']],row.action,value=>row.action=value);return {row,controls:[name,row.existing?.name||'无匹配服务',row.incoming.modes.map(m=>m.name).join('、'),action]};});content.append(el('p',{class:'muted'},'新增同名服务前请修改名称；替换包含该服务全部模式与脚本。合入后仍需最后确定。'),table(['导入名称','现有服务','导入模式','处理方式'],choices.map(x=>x.controls),'preview'),message,el('div',{class:'actions'},button('取消预览',()=>area.remove()),button('合入本次编辑',guarded(message,async()=>{const result=await api('/image-services/import/merge','POST',{catalog,preview:{...preview,rows:choices.map(x=>x.row)}});accepted(result.catalog);area.remove();}),true)));parent.append(area);area.scrollIntoView({block:'nearest'});}
  function importImage(){const message=noticeArea(),source=select([['upload','本机上传'],['path','服务器路径']],'upload',render),kind=select([['bundle','完整交付包（tar.gz）'],['image','镜像归档（tar）']],'bundle',render),path=input('',()=>{}),file=el('input',{type:'file'}),form=el('div');const modal=P.modal('导入',el('div',{},el('div',{class:'form-grid'},field('来源',source),field('内容',kind)),form,message));const autoName=()=>((file.files[0]&&file.files[0].name)||'').replace(/\.(tar\.gz|tgz|tar|gz)$/i,'').replace(/[^a-zA-Z0-9_-]+/g,'-').replace(/^-+|-+$/g,'')||'image-import';
    function render(){form.replaceChildren(source.value==='upload'?field('文件',file):field(kind.value==='bundle'?'服务器包目录':'服务器镜像路径',path),el('p',{class:'muted'},'接收镜像与配置后，在镜像详情中预览服务清单，最后确定才注册。名称自动取自包内清单。'));}render();
    modal.footer.append(button('取消',modal.close),button('导入',guarded(message,async()=>{
      const body={defer_services:true};
      if(source.value==='path'){
        if(!path.value.trim())throw Error('请填写服务器路径');
        body[kind.value==='bundle'?'dir':'image_path']=path.value.trim();
      }else{
        if(!file.files[0])throw Error('请选择文件');
        P.localMessage(message,'正在上传，请保持页面打开。文件接收后，可在后台继续处理。');
        if(kind.value==='bundle'){
          const uploaded=await api('/targets/import/bundle/upload?defer_extract=true&name='+encodeURIComponent(autoName()),'POST',file.files[0],true);
          if(uploaded.upload_id)body.bundle_upload_id=uploaded.upload_id;else body.dir=uploaded.dir;
        }else{
          const uploaded=await api('/targets/import/upload?rel_path='+encodeURIComponent(autoName()+'/'+file.files[0].name),'POST',file.files[0],true);
          body.image_path=uploaded.path;
        }
      }
      const job=await api('/jobs/import','POST',body);
      P.localMessage(message,'已提交后台任务。可以关闭弹窗，在导入任务列表查看进度。');
      await loadJobs();
      const poll=async()=>{
        if(!modal.dialog.open)return;
        try{
          const status=await api('/jobs/'+job.job_id);
          if(!modal.dialog.open)return;
          P.localMessage(message,status.message||importStatus[status.status]||status.status);
          if(['queued','running'].includes(status.status))setTimeout(poll,1500);
          else{
            await load();
            const refs=Object.keys(status.result?.pieces?.image?.receipt?.images||{});
            if(refs.length===1 && modal.dialog.open){modal.close();await openImage(refs[0]);}
          }
        }catch(error){P.localMessage(message,error.message,true);}
      };
      setTimeout(poll,1000);
    }),true));}
  load().catch(error=>P.notice(error.message,true));
})();
