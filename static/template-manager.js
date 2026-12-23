(() => {
  'use strict';
  const P = Platform, {el, api, button, field, input, select, checkbox, table} = P;
  const app = document.getElementById('app');
  const typeNames = {docker:'Docker 节点模板', netns:'CORE 原生节点模板'};
  const createNames = {docker:'新建 Docker 模板', netns:'新建原生模板'};
  const nodeModels = [['bare','裸节点'],['PC','PC'],['host','主机'],['router','路由器'],['mdr','无线多播路由器']];
  let images = [], registry = [], native = [];
  let activeType = 'docker';
  const queries = {docker:'', netns:''};
  P.navigation('instances.html');

  async function load() {
    const [templates, registrations] = await Promise.all([api('/instances'), api('/targets/registry')]);
    images = (await api('/targets')).images;
    registry = registrations;
    try {native = await NativeServices.readCatalog();} catch {native = [];}
    const legacy = templates.filter(t => !Object.hasOwn(typeNames, t.runtime_type));
    P.replace(app, el('header', {class:'page-heading'}, el('div', {},
      el('div', {class:'eyebrow'}, '资源管理'), el('h1', {}, '节点模板'),
      el('p', {class:'muted'}, '管理 Docker 与原生节点模板，供拓扑编排引用。'))), templateTabs(templates),
      legacy.length ? el('details', {class:'template-section template-legacy'},
        el('summary', {}, '待修正的旧模板（' + legacy.length + '）'),
        el('div', {class:'template-section-body'}, templateList(legacy, '运行时', t => t.runtime_type || '未声明'))) : null);
  }

  // 批量删除（2026-12-08）：模板列表——逐项走单删接口，被引用/有历史的模板失败并保留。
  // batcher 在列表容器级别创建（搜索/重渲不清空勾选）；返回带批量条的容器。
  function templateList(templates, configLabel, configSummary) {
    const batcher = P.batchDeleter({keyOf:t => t.name, labelOf:t => t.name,
      deleteOne:t => api('/instances/' + encodeURIComponent(t.name), 'DELETE'), done:load, rowCount:() => templates.length,
      hint:'有历史或拓扑引用的模板会被拒绝并保留，其余照常删除。'});
    const area = el('div');
    const rerender = () => P.replace(area, templateTable(templates, configLabel, configSummary, batcher, rerender),
      batcher.bar(rerender));
    rerender();
    return area;
  }

  function templateTabs(templates) {
    const types = Object.keys(typeNames);
    const panels = types.map(type => el('section', {
      class:'template-section', id:type + '-templates', role:'tabpanel', 'aria-labelledby':type + '-template-tab'
    }));
    const tabs = types.map((type, index) => el('button', {
      class:'template-tab', id:type + '-template-tab', type:'button', role:'tab', 'aria-controls':panels[index].id,
      onclick:() => activate(index),
      onkeydown:event => {
        const next = {ArrowLeft:(index + types.length - 1) % types.length, ArrowRight:(index + 1) % types.length, Home:0, End:types.length - 1}[event.key];
        if (next === undefined) return;
        event.preventDefault();
        activate(next);
        tabs[next].focus();
      }
    }, typeNames[type]));
    function activate(index) {
      activeType = types[index];
      tabs.forEach((tab, i) => {
        const selected = i === index;
        tab.setAttribute('aria-selected', String(selected));
        tab.tabIndex = selected ? 0 : -1;
        panels[i].hidden = !selected;
      });
      const panel = panels[index];
      if (!panel.hasChildNodes()) renderTemplatePanel(panel, activeType, templates.filter(t => t.runtime_type === activeType));
    }
    activate(types.indexOf(activeType));
    return [el('div', {class:'template-tabs', role:'tablist', 'aria-label':'节点模板类型'}, tabs), panels];
  }

  function renderTemplatePanel(panel, type, templates) {
    const body = el('div', {class:'template-section-body'});
    // 工具条只放搜索框与新建按钮（2026-12-15 用户定稿：去掉搜索框右侧的「N 个模板」计数；
    // 搜索无命中时表格区有「没有匹配的模板」空态，不需要额外计数）
    const search = input(queries[type], value => {queries[type] = value; updateResults();}, 'search');
    search.placeholder = '按模板名称搜索';
    search.setAttribute('aria-label', '搜索模板');
    const batcher = P.batchDeleter({keyOf:t => t.name, labelOf:t => t.name,
      deleteOne:t => api('/instances/' + encodeURIComponent(t.name), 'DELETE'), done:load, rowCount:() => templates.length,
      hint:'有历史或拓扑引用的模板会被拒绝并保留，其余照常删除。'});
    const batchArea = el('div');
    panel.append(el('div', {class:'template-toolbar'},
      el('div', {class:'template-search'}, search),
      button(createNames[type], () => edit(null, type), true)), batchArea, body);
    const configLabel = type === 'docker' ? '镜像' : '节点型号';
    const configSummary = type === 'docker' ? t => t.image_tag || '—' : t => {
      const model = t.model || 'bare';
      return nodeModels.find(([id]) => id === model)?.[1] || model;
    };
    function updateResults() {
      const keyword = queries[type].trim().toLowerCase();
      const matches = keyword ? templates.filter(t => t.name.toLowerCase().includes(keyword)) : templates;
      P.replace(body, matches.length ? templateTable(matches, configLabel, configSummary, batcher, updateResults)
        : el('p', {class:'muted template-empty'}, keyword ? '没有匹配的模板' : '暂无' + typeNames[type]));
      P.replace(batchArea, batcher.bar(updateResults));
    }
    updateResults();
  }

  function templateTable(templates, configLabel, configSummary, batcher, rerender) {
    const rows = templates.map(t => {
      const url = '/instances/' + encodeURIComponent(t.name);
      const actions = el('div', {class:'actions'},
        button('编辑', () => edit(t)),
        button('复制', async () => {await api(url + '/clone', 'POST', {}); await load();}),
        button('删除', async () => {
          if (!confirm('删除模板 ' + t.name + '？有历史或拓扑引用时会保留。')) return;
          await api(url, 'DELETE'); await load();
        }));
      const name = el('div', {}, t.name, t.migration_error ? el('small', {class:'template-migration muted'}, t.migration_error) : null);
      const services = (Array.isArray(t.services) ? t.services : []).filter(Boolean)
        .map(s => el('div', {}, s.service_name || s.name, s.mode_name ? ' / ' + s.mode_name : ''));
      return [batcher.cell(t, rerender), name, configSummary(t), services.length ? el('div', {}, services) : '—', String(t.version || '未迁移'), actions];
    });
    return table([batcher.headCell(templates, rerender), '模板', configLabel, '默认服务', '固定修订', '操作'], rows);
  }

  async function edit(original, type) {
    const work = P.clone(original || {name:'', runtime_type:type, image_tag:type === 'docker' ? images[0]?.ref || '' : '', services:[], notes:''});
    const message = el('div', {'aria-live':'polite'}), content = el('div'), servicesArea = el('section'), bound = el('section');
    let target = null, selection = P.clone(work.service_selection || {}), version = work.target_version, bindToken = 0, validationToken = 0;
    const runtimeOptions = [['docker','Docker 镜像节点'],['netns','CORE 原生节点']];
    if (!Object.hasOwn(typeNames, work.runtime_type)) runtimeOptions.unshift(['','请选择运行时']);
    const title = original ? '编辑模板' : createNames[type];
    const modal = P.modal(title, el('div', {}, message, content, bound, servicesArea));
    let userDirty=false;modal.dialog.addEventListener('input',()=>userDirty=true);modal.dialog.addEventListener('change',()=>userDirty=true);modal.guard(()=>userDirty,'放弃当前模板尚未保存的修改？');
    const guarded = fn => async (...args) => {try {await fn(...args);} catch (error) {P.localMessage(message, error.message, true);}};
    async function bind() {
      const token = ++bindToken;
      validationToken++;
      target = null;
      message.replaceChildren(); bound.replaceChildren(); servicesArea.replaceChildren();
      if (work.runtime_type === 'netns') {renderNative(); return;}
      if (work.runtime_type !== 'docker' || !work.image_tag) return;
      const image = images.find(item => item.ref === work.image_tag);
      const matchesImage = item => image?.image_digest && item.image_digest ?
        item.image_digest === image.image_digest : item.image_ref === work.image_tag;
      const ordered = [...registry.filter(matchesImage)]
        .sort((a, b) => Number(b.name === work.target_name) - Number(a.name === work.target_name));
      // 同一镜像可能挂新旧两份清单（legacy 无 catalog）：有 applied 版本的候选优先，默认落最新 applied 修订
      let pick = null;
      for (const item of ordered) {
        // 全面新版（2026-12-02 定稿）：legacy 修订不出现在候选里。
        // pending 修订不再静默滤掉（2026-12-23 inn 复盘：修订已发布未激活时用户看不见，
        // 模板默默绑旧修订）——照常列出并标「待生效」，绑定前给引导。
        const vs = (await api('/versions/target/' + encodeURIComponent(item.name))).filter(v =>
          v.activation_state !== 'legacy' && matchesImage(v));
        if (!vs.length) continue;
        const hasApplied = vs.some(v => v.activation_state === 'applied');
        if (!pick || (hasApplied && !pick.hasApplied)) pick = { item, versions: vs, hasApplied };
        if (pick.hasApplied) break;
      }
      if (token !== bindToken) return;
      if (!pick) {
        servicesArea.append(el('p', {class:'notice'}, '请先在镜像管理里确认服务清单并生效。空服务清单也可确认。'));
        return;
      }
      const candidate = pick.item;
      const versions = pick.versions;
      const appliedVersions = versions.filter(v => v.activation_state === 'applied');
      target = (version ? versions.find(v => v.version === Number(version)) : null) || appliedVersions[0] || versions[0];
      work.target_name = candidate.name; work.target_version = target.version;
      bound.append(field('镜像配置修订', select(versions.map(v => [String(v.version), '修订 ' + v.version + (v.activation_state === 'pending' ? '（待生效）' : '')]), String(target.version), guarded(async value => {
        version = Number(value); selection = {}; await bind();
      }))));
      const pendingVersions = versions.filter(v => v.activation_state === 'pending');
      if (pendingVersions.length) {
        bound.append(el('p', {class: 'notice'}, '⚠ 已发布待生效的修订：' + pendingVersions.map(v => v.version).join('、')
          + (target.activation_state === 'pending'
            ? '。当前选中修订未生效——请到「镜像管理」打开该镜像详情，点「确认保存并生效」后再绑定模板。'
            : '。模板默认仍使用已生效的修订 ' + target.version + '；如需改用新清单，请到「镜像管理」该镜像详情点「确认保存并生效」。')));
      }
      if(!target.catalog){servicesArea.append(el('p',{class:'notice'},'此镜像仍使用旧服务定义。请在镜像详情中确认新服务清单后，再新建或升级模板。原有模板与部署继续使用原实现。'));return;}
      if(!work.service_selection&&original){const old=new Set((original.services||[]).map(s=>s.name));selection={};for(const service of target.catalog.services)for(const mode of service.modes)if(old.has('imgmode-'+service.id+'-'+mode.id)||mode.implementation&&old.has(mode.implementation))selection[service.id]=mode.id;}
      renderServices();
    }
    async function validate(){if(!target?.catalog)return;const token=++validationToken;try{const result=await api('/image-services/'+(target.catalog.catalog_id||'template')+'/validate','POST',{services:target.catalog.services,selection});if(token!==validationToken||!modal.dialog.open)return;const errors=result.errors||[],warnings=result.warnings||[];P.localMessage(message,(errors.length?errors.join('；'):'启用组合检查通过')+(warnings.length?'。'+warnings.join('；'):''),!!errors.length);}catch(error){if(token===validationToken)P.localMessage(message,error.message,true);}}

    function renderServices(){
      /* 声明对齐（2026-12-23 inn 复盘）：面板只列清单声明引用的条目——编目里的历史残留
       * 折叠进「未声明条目」，默认收起，数据不动、语义不再骗人。无声明时保持全列（兼容旧形态）。 */
      const declared=new Set(((target.manifest||{}).services||[]).map(s=>s.service_id).filter(Boolean));
      const listed=declared.size?target.catalog.services.filter(s=>declared.has(s.id)):target.catalog.services;
      const extra=declared.size?target.catalog.services.filter(s=>!declared.has(s.id)):[];
      const controls=listed.map(service=>{const enabled=!!selection[service.id],mode=select([['','请选择模式'],...service.modes.map(m=>[m.id,m.name])],selection[service.id]||'',value=>{selection[service.id]=value||'__choose__';validate();});mode.disabled=!enabled;return [checkbox(enabled,value=>{if(value)selection[service.id]=service.modes.find(m=>m.default)?.id||'__choose__';else delete selection[service.id];renderServices();validate();}),service.name,mode,'当前镜像'];});
      const children=[el('h3',{},'模板默认服务'),table(['启用','服务','启动模式','来源'],controls)];
      if(extra.length)children.push(el('details',{class:'muted'},el('summary',{},'未声明条目（'+extra.length+'）——历史编目残留，模板不使用'),
        el('ul',{},extra.map(s=>el('li',{},(s.name||'未命名服务')+(selection[s.id]?'（已启用；建议到镜像详情清理声明）':''))))));
      servicesArea.replaceChildren(...children);
      validate();
    }
    function renderNative() {
      servicesArea.replaceChildren(el('h3', {}, 'CORE 原生服务'),
        NativeServices.editor({catalog:native, names:(work.services || []).map(s => s.name), configs:work.service_configs,
          previewContext:() => ({model:work.model || 'bare'}),
          changed:(names, configs) => {
            work.services = names.map(name => ({name}));
            work.service_configs = Object.fromEntries(Object.entries(configs).filter(([,value]) => value));
            userDirty = true;
          }}));
    }
    function render() {
      const name = input(work.name, value => work.name = value);
      name.disabled = !!original;
      const runtime = original ? field('运行时', select(runtimeOptions, Object.hasOwn(typeNames, work.runtime_type) ? work.runtime_type : '', guarded(async value => {
        work.runtime_type = value; selection = {}; work.services = []; version = null;
        delete work.service_configs;
        render(); await bind();
      }))) : null;
      let configuration = null;
      if (work.runtime_type === 'docker') {
        const options = [['','请选择镜像'], ...images.map(image => [image.ref, image.ref])];
        configuration = field('镜像', select(options, work.image_tag || '', guarded(async value => {
          work.image_tag = value; version = null; selection = {}; await bind();
        })));
      } else if (work.runtime_type === 'netns') {
        if (!nodeModels.some(([id]) => id === work.model)) work.model = 'bare';
        configuration = field('节点型号', select(nodeModels, work.model, value => work.model = value));
      }
      P.replace(content,
        el('div', {class:'form-grid'}, field('模板名称', name), runtime || configuration),
        original ? configuration : null,
        field('说明', input(typeof work.notes === 'string' ? work.notes : '', value => work.notes = value)));
    }
    modal.footer.append(button('取消', modal.close), button('保存模板', guarded(async () => {
      if (work.runtime_type === 'docker') {
        if (!work.image_tag) throw Error('请选择镜像');
        if (!target?.catalog) throw Error('请先在镜像管理中完成服务模式清单确认');
        const result = await api('/image-services/template/validate', 'POST', {services:target.catalog.services, selection});
        if (result.errors?.length) throw Error(result.errors.join('；'));
        work.service_selection = selection; work.services = [];
      } else if (work.runtime_type === 'netns') {
        work.image_tag = ''; delete work.target_name; delete work.target_version; delete work.service_selection;
      } else throw Error('请选择运行时');
      if (original) work.base_version = original.version;
      await api('/instances' + (original ? '/' + encodeURIComponent(original.name) : ''), 'POST', work);
      modal.finish(); P.notice('模板已保存；现有拓扑继续使用其固定修订。'); await load();
    }), true));
    render(); await bind();
  }
  load().catch(error=>P.notice(error.message,true));
})();
