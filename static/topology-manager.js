/* A topology stays in one workspace from composition through execution. */
(() => {
  'use strict';
  const P = Platform, {el, api, button, field, input, select, checkbox, table, menu} = P;
  const app = document.getElementById('app');
  const stateNames = {1:'未启动', 2:'配置中', 3:'启动中', 4:'运行中', 5:'停止中', 6:'已关闭'};
  const historyNames = {defined:'未启动', running:'曾运行', stopped:'已停止', closed:'已结束', interrupted:'已中断', superseded:'已被新运行替代', failed:'启动失败'};
  let data = {topologies:[], deployments:[], sessions:[], history_counts:{}, native_models:{}}, templates = [], nativeCatalog = [];
  let current = null, definition = null, dirty = false, selected = null, selectedLink = null;
  let view = 'edit', context = null, connect = false, firstEndpoint = null, optionsToken = 0;
  let query = '', filter = 'all', paletteQuery = '', auxiliary = false, opening = 0;
  // 接入网段占用清单（GET /realhosts/settings 的 reserved）：画布给新画的网段选缺省地址时避开。
  // 异步加载，失败或没加载完按空清单处理——退回"从 10.90.0.0/24 起"的现状，不阻断画图。
  let reservedEntries = [];
  const historyCountFor = tid => {
    if (!tid) return 0;
    if (data.history_counts && Object.hasOwn(data.history_counts, tid)) return data.history_counts[tid];
    return data.deployments.filter(r => !r.live && topologyRef(r) === tid).length;
  };
  function liveSessionsForTopology(tid) {
    const matched = new Map();
    for (const run of data.deployments) {
      if (!run.live || topologyRef(run) !== tid) continue;
      const session = data.sessions.find(s => s.id === run.core_sid && s.drill_id === run.drill_id);
      if (session && !matched.has(session.id)) matched.set(session.id, {session, run});
    }
    return [...matched.values()];
  }
  async function deleteHistoryGroup(run) {
    const tid = topologyRef(run);
    if (tid) {
      const r = await api('/deployments/prune', 'POST', {topology_id:tid});
      if (r.kept_ids?.length) {
        throw Error('已清理 ' + (r.removed || []).length + ' 条历史，另有 ' + r.kept_ids.length + ' 条因真机宿主资源未回收被保留');
      }
      return r;
    }
    return api('/deployments/' + encodeURIComponent(run.deployment_id), 'DELETE');
  }
  // 拓扑列表批量删除（2026-12-08）：已保存配置 + 历史记录可勾选；活动会话请直接点卡片「停止并移除」。
  // batcher 在模块级创建——列表刷新/筛选重渲不清空勾选；逐项走单删接口，活跃部署 409 失败并保留。
  const listBatcher = P.batchDeleter({
    keyOf:item => item.kind + ':' + (item.kind === 'history' ? (topologyRef(item.run) || item.run?.deployment_id) : item.record?.topology_id),
    labelOf:item => item.name + (item.kind === 'history' ? '（历史）' : ''),
    // 列表里只有"未保存的活动会话"时同样没有可勾选行——按可删项计数（配置 + 历史卡片）
    rowCount:() => cards().filter(item => item.kind !== 'session').length,
    deletable:item => item.kind === 'session' ? '未保存的活动会话请直接点卡片上的「停止并移除」' : '',
    deleteOne:item => item.kind === 'history'
      ? deleteHistoryGroup(item.run)
      : api('/topologies/' + encodeURIComponent(item.record.topology_id) + '?delete_history=true', 'DELETE'),
    done:refresh,
    hint:'删除已保存拓扑时会同时清理该拓扑已结束的运行历史（关联活动会话不受影响，需先停止或在单删弹窗勾选一并停止）；历史卡片会清空该拓扑名下全部已结束历史。'});
  const paletteGroups = [
    {kind:'docker', label:'Docker 模板', state:{open:true, scrollTop:0}},
    {kind:'netns', label:'原生模板', state:{open:true, scrollTop:0}},
  ];
  const camera = {x:0, y:0, scale:1};
  P.navigation('topologies.html');
  const message = () => el('div', {'aria-live':'polite'});
  const allNodes = () => [...(definition?.nodes || []), ...(definition?.wlans || [])];
  // 真机接入（docs/真机接入拓扑-开发方案.md）：real_hosts 是想定的独立段，不是 CORE 节点——
  // 永不参与建会话/ID 分配/连线校验（那些走 allNodes()），只在画布上以"外部节点"呈现（canvasNodes()）。
  const realHosts = () => definition?.real_hosts || [];
  // 画布视图 id：想定里的真机 id 本来就是 rh-N（addRealHost 这么发号，后端与实测脚本都按这个形态），
  // 这里只在缺前缀时补——此前无条件再拼一层，节点 data-node-id 成了 rh-rh-1（12-16 走查发现）
  const realHostViewId = host => String(host.id || '').startsWith('rh-') ? String(host.id) : 'rh-' + host.id;
  const realHostViews = () => realHosts().map(host => ({...host, id: realHostViewId(host), _real: true, type: 'real_host'}));
  const canvasNodes = () => [...allNodes(), ...realHostViews()];
  const isRealHost = node => !!node?._real;
  const realHostSource = node => realHosts().find(host => realHostViewId(host) === node?.id);
  // 切到路由模式时定义里不能带凭据（路由模式不用），但用户切回隧道时要把原选择还回去——寄存在编辑会话内存里，
  // 不进定义/导出。此前只是不刷新下拉（界面仍显示已选），定义里其实已经没了，整页重绘后选择悄悄消失、保存后部署缺凭据
  const parkedCredentials = new Map();   // 真机 id -> 切到路由模式前选的凭据名
  const addressNodes = () => [...definition.nodes, ...definition.wlans.map(node => ({...node,type:'wlan'}))];
  const topologyRef = run => run?.saved_topology_id || run?.topology_id || run?.captured_topology_id;
  const runName = run => run?.display_name || run?.topology_name || run?.source?.name || run?.snapshot?.name || '历史拓扑';
  const editable = () => !!definition && view === 'edit';
  const stateLabel = session => stateNames[session.state] || '未知状态';
  const stamp = text => text ? new Date(text).toLocaleString('zh-CN', {hour12:false}) : '—';
  function panelHeader(title, actions) {
    return el('header', {class:'topology-panel-header'}, el('h2', {}, title), actions);
  }
  function propertyGroup(title, ...contents) {
    return el('section', {class:'topology-group'}, el('h3', {}, title),
      el('div', {class:'topology-group-body'}, ...contents));
  }
  function historyPanel(title, scope = {}, onMutated = null) {
    const body = el('div', {class:'topology-panel-body'});
    const panel = el('details', {class:'topology-panel topology-history'}, el('summary', {}, title), body);
    const scopedTid = scope.topology_id || null;
    let offset = 0, loading = false;
    async function show(page) {
      if (loading) return;
      loading = true;
      const targetPage = Math.max(0, page);
      const params = new URLSearchParams({...scope,limit:'25',offset:String(targetPage)});
      try {
        const history = await api('/deployment-history?' + params);
        offset = targetPage;
        const previous = button('上一页', () => show(offset - 25));
        const next = button('下一页', () => show(offset + 25));
        previous.disabled = !offset;
        next.disabled = !history.has_more;
        const pruneLabel = scopedTid ? '清空本拓扑已结束历史' : '清空全部已结束历史';
        const pruneConfirm = scopedTid
          ? '清理当前拓扑全部已结束（终态）的运行历史？活跃部署与拓扑配置不受影响。'
          : '清理全部已结束（终态）的历史部署记录？活跃部署与已保存拓扑不受影响。';
        const prune = button(pruneLabel, async () => {
          if (!confirm(pruneConfirm)) return;
          try {
            const r = await api('/deployments/prune', 'POST', scopedTid ? {topology_id:scopedTid} : {});
            const kept = r.kept_ids?.length || 0;
            P.notice('已清理 ' + (r.removed || []).length + ' 条历史' + (kept ? '，另有 ' + kept + ' 条因真机宿主资源未回收被保留' : ''), !!kept);
            await refresh(false);
            if (typeof onMutated === 'function') onMutated();
            show(0);
          } catch (error) { P.notice(error.message, true); }
        });
        body.replaceChildren(runTable(history.items, () => {
          if (typeof onMutated === 'function') onMutated();
          return show(offset);
        }), el('div', {class:'actions'},
          prune, previous, el('span', {}, '第 ' + (offset / 25 + 1) + ' 页'), next));
      } catch (error) {
        body.replaceChildren(el('p', {class:'notice error'}, error.message), button('重试', () => show(targetPage)));
      } finally {loading = false;}
    }
    panel.addEventListener('toggle', () => {if (panel.open && !loading && !body.hasChildNodes()) show(0);});
    return panel;
  }
  function changed() {
    dirty = true;
    const marker = document.getElementById('saveState');
    if (marker) marker.textContent = '有未保存修改';
  }
  function disabled(control, reason) { control.disabled = true; control.title = reason; return control; }
  function discard() { return !dirty || confirm('放弃当前尚未保存的拓扑修改？'); }
  async function refresh(renderPage = true) {
    const result = await api('/topology-workspace?summary=true');
    data = result;
    if (renderPage) render();
  }
  function newDefinition(name = '新拓扑') { return {schema_version:2, name, nodes:[], links:[], wlans:[]}; }
  function normalize(def) {
    const result = P.clone(def);
    if (result.format !== 'core-xml') {
      result.nodes ??= []; result.links ??= []; result.wlans ??= [];
      for (const node of [...result.nodes, ...result.wlans]) {
        const x = Number(node.x ?? node.position?.x ?? 100), y = Number(node.y ?? node.position?.y ?? 100);
        node.x = Number.isFinite(x) ? x : 100;
        node.y = Number.isFinite(y) ? y : 100;
      }
    }
    return result;
  }
  function setDefinition(def, record = null, mode = 'edit', runContext = null) {
    Object.assign(camera, {x:0, y:0, scale:1});
    definition = normalize(def); current = record; view = mode; context = runContext;
    dirty = false; selected = allNodes()[0]?.id ?? null; selectedLink = null;
    connect = false; firstEndpoint = null; auxiliary = false;
    const session = mode === 'live' ? contextSession() : null;
    P.workspaceContext(session ? {sid:session.id, identity:session.identity, drill_id:session.drill_id, name:current?.name || definition.name} : null);
    render();
  }
  function open(record) {
    if (!discard()) return;
    opening++;
    setDefinition(record?.definition || newDefinition(), record ? P.clone(record) : null);
  }
  async function openSession(session, run = null) {
    if (!discard()) return;
    const token = ++opening;
    if (!session.identity) throw Error('会话身份暂不可用，请刷新后再打开。');
    const def = await api('/topology-workspace/sessions/' + session.id + '?identity=' + encodeURIComponent(session.identity));
    if (token !== opening) return;
    const record = data.topologies.find(r => r.topology_id === topologyRef(run)) || null;
    setDefinition(def, record, 'live', {sid:session.id, identity:session.identity, deployment_id:run?.deployment_id, topology_id:topologyRef(run)});
  }
  async function openHistory(summary) {
    if (!discard()) return;
    const token = ++opening;
    const run = await api('/deployments/' + encodeURIComponent(summary.deployment_id));
    if (token !== opening) return;
    const def = P.clone(run.native_xml ? {format:'core-xml', name:'历史拓扑', xml_text:run.native_xml} : run.execution_definition || run.snapshot || run.source);
    if (!def) throw Error('此旧记录没有保存拓扑配置，请从原文件导入。');
    def.name = summary.display_name || runName(run);
    setDefinition(def, data.topologies.find(r => r.topology_id === topologyRef(run)) || null, 'history',
      {deployment_id:run.deployment_id, topology_id:topologyRef(run), drill_id:run.drill_id});
  }
  function associated(session) {
    return data.deployments.find(r => r.live && r.core_sid === session.id && r.drill_id === session.drill_id);
  }
  function contextSession() {
    return context?.sid ? data.sessions.find(s => s.id === context.sid && s.identity === context.identity) : null;
  }
  function render() {
    optionsToken++;
    // 页头只留两个高频入口（导入 / 新建拓扑），刷新状态与动作映射收进「更多」（2026-12-15 定稿，低频操作不再平铺）
    const heading = el('header', {class:'page-heading'}, el('div', {},
      el('div', {class:'eyebrow'}, '环境构建'), el('h1', {}, '拓扑管理'),
      el('p', {class:'muted'}, '编排拓扑、启动运行并回看运行记录。')),
      el('div', {class:'actions'}, button('导入', importFile), button('新建拓扑', () => open(), true),
        menu([['刷新状态', async () => {
          const [workspace, services] = await Promise.allSettled([refresh(false), NativeServices.readCatalog()]);
          if (workspace.status === 'rejected') throw workspace.reason;
          if (services.status === 'fulfilled') nativeCatalog = services.value;
          if (view === 'live' && contextSession()) {
            const def = await api('/topology-workspace/sessions/' + context.sid + '?identity=' + encodeURIComponent(context.identity));
            definition = normalize(def);
          }
          render();
        }], ['动作映射', showActionMappings]])));
    app.replaceChildren(heading);
    if (data.runtime_error) app.append(el('p', {class:'notice error'}, data.runtime_error));
    if (!definition) renderList(); else renderWorkspace();
  }
  async function stopSessionInPlace(session, label) {
    if (!session?.identity) throw Error('会话身份暂不可用，请刷新状态。');
    if (!confirm('停止“' + label + '”的运行并清理会话？容器与真机资源将回收，拓扑配置与运行历史继续保留。')) return false;
    await api('/topology-workspace/sessions/' + session.id + '/delete', 'POST', {identity:session.identity});
    await refresh();
    P.notice('已停止“' + label + '”的运行。');
    return true;
  }
  function confirmDeleteTopology(record, {fromWorkspace = false} = {}) {
    const tid = record.topology_id;
    const liveList = liveSessionsForTopology(tid);
    const historyCount = historyCountFor(tid);
    let stopSessions = liveList.length > 0;
    let deleteHistory = true;
    const content = [el('p', {}, '确认删除拓扑配置“' + record.name + '”？')];
    if (liveList.length) {
      const sids = liveList.map(x => '会话 ' + x.session.id + '（' + stateLabel(x.session) + '）').join('、');
      content.push(el('p', {class:'notice'}, '当前存在 ' + liveList.length + ' 个关联活动会话：' + sids));
      content.push(checkbox(stopSessions, value => { stopSessions = value; }, '同时停止并删除关联会话（回收容器与真机资源）'));
    }
    const historyLabel = historyCount
      ? '同时清理该拓扑的运行历史（当前已有 ' + historyCount + ' 条）'
      : '同时清理停止会话后生成的运行历史';
    if (historyCount || liveList.length) {
      content.push(checkbox(deleteHistory, value => { deleteHistory = value; }, historyLabel));
    }
    const feedback = el('div', {role:'status'});
    content.push(feedback);
    const popup = P.modal('删除拓扑', el('div', {}, ...content));
    popup.footer.append(button('取消', popup.close), button('确认删除', async () => {
      try {
        const qs = new URLSearchParams();
        if (stopSessions) qs.set('stop_sessions', 'true');
        if (deleteHistory) qs.set('delete_history', 'true');
        const result = await api('/topologies/' + encodeURIComponent(tid) + (qs.toString() ? '?' + qs : ''), 'DELETE');
        popup.finish();
        if (fromWorkspace) {
          definition = null; current = null; context = null; dirty = false;
          P.workspaceContext(null);
        }
        await refresh();
        const parts = ['已删除拓扑“' + record.name + '”'];
        if (result.stopped_sessions?.length) parts.push('停止会话 ' + result.stopped_sessions.length + ' 个');
        if (result.removed_history?.length) parts.push('清理历史 ' + result.removed_history.length + ' 条');
        if (result.kept_history?.length) parts.push('另有 ' + result.kept_history.length + ' 条历史因真机宿主资源未回收被保留');
        P.notice(parts.join('，') + '。', !!(result.kept_history?.length));
      } catch (error) {
        P.localMessage(feedback, error.message, true);
      }
    }, true));
  }
  async function stopAndEdit(session, run) {
    if (!confirm('停止当前拓扑运行并回到编辑模式？容器与真机资源将回收，本次运行记录保留在下方历史中。')) return;
    let fallbackDef = null;
    if (!current) {
      const detail = run?.has_native_xml ? await api('/deployments/' + encodeURIComponent(run.deployment_id)) : run;
      fallbackDef = detail?.native_xml
        ? {schema_version:2, format:'core-xml', name:definition.name || '会话拓扑', xml_text:detail.native_xml}
        : normalize(definition);
      if (fallbackDef.real_hosts) {
        for (const host of fallbackDef.real_hosts) delete host.takeover;
      }
    }
    await sessionAction('delete');
    const savedId = current?.topology_id || context?.topology_id || null;
    const lastDrill = session.drill_id || context?.drill_id || null;
    await refresh(false);
    const latestRecord = savedId ? data.topologies.find(r => r.topology_id === savedId) : null;
    if (latestRecord) {
      setDefinition(latestRecord.definition, P.clone(latestRecord), 'edit', null);
      P.notice('运行已停止，已回到编辑模式；本次运行记录保留在下方历史中。');
    } else if (fallbackDef) {
      setDefinition(fallbackDef, null, 'edit', lastDrill ? {drill_id:lastDrill} : null);
      changed();
      P.notice('运行已停止，已转为可编辑配置；修改后可保存或直接启动。');
    } else {
      definition = null; current = null; context = null; dirty = false;
      P.workspaceContext(null);
      render();
      P.notice('运行已停止。');
    }
  }
  function cards() {
    const items = data.topologies.map(record => {
      const running = data.deployments.filter(r => topologyRef(r) === record.topology_id && r.live);
      const live = running.find(r => r.current_state === 4) || running[0];
      const sessions = live && data.sessions.find(s => s.id === live.core_sid && s.drill_id === live.drill_id);
      return {name:record.name, kind:'saved', record, session:sessions, run:live,
        historyCount:historyCountFor(record.topology_id),
        status:data.runtime_error ? '运行状态待确认' : live ? live.current_status : '未运行',
        nodes:record.definition?.nodes?.length + (record.definition?.wlans?.length || 0) || 0,
        time:record.updated_at};
    });
    for (const session of data.sessions) {
      const run = associated(session);
      if (topologyRef(run) && data.topologies.some(r => r.topology_id === topologyRef(run))) continue;
      items.push({name:run ? runName(run) : '会话 ' + session.id, kind:'session', session, run,
        status:stateLabel(session), nodes:session.nodes, time:run?.created_at});
    }
    // A historical topology must remain discoverable even when its session and saved definition are gone.
    const archived = new Set();
    for (const run of data.deployments.slice().reverse()) {
      const tid = topologyRef(run);
      const key = tid || run.deployment_id;
      if (archived.has(key) || run.live || data.topologies.some(r => r.topology_id === tid)) continue;
      archived.add(key);
      items.push({name:runName(run), kind:'history', run, historyCount:tid ? historyCountFor(tid) : 1,
        status:'历史记录 · 会话已结束', nodes:run.node_count ?? 0, time:run.created_at});
    }
    return items;
  }
  function renderList() {
    const search = input(query, value => { query = value; updateCards(); }); search.placeholder = '按名称搜索';
    const choice = select([['all','全部拓扑'],['saved','已保存配置'],['session','未保存的活动会话'],['history','历史拓扑']], filter, value => {filter = value; updateCards();});
    const container = el('div', {class:'topology-cards'});
    const batchArea = el('div');
    const summaryCount = el('span', {class:'muted'});
    app.append(el('section', {class:'topology-panel'},
      panelHeader('拓扑列表', summaryCount),
      el('div', {class:'topology-list-controls'},
        el('div', {class:'form-grid topology-list-filters'}, field('搜索拓扑', search), field('显示范围', choice)),
        el('small', {class:'muted'}, '状态更新 ' + stamp(data.updated_at)),
        batchArea),
      el('div', {class:'topology-panel-body'}, container)));
    function updateCards() {
      const entries = cards();
      summaryCount.textContent = data.topologies.length + ' 个保存配置 · ' + data.sessions.length + ' 个活动会话';
      const visible = entries.filter(item => (filter === 'all' || item.kind === filter) && item.name.toLowerCase().includes(query.toLowerCase()));
      container.replaceChildren(...visible.map(item => {
        const pickable = item.kind !== 'session';
        const meta = item.kind === 'saved'
          ? '已保存配置 · ' + item.nodes + ' 个节点' + (item.historyCount ? ' · ' + item.historyCount + ' 条历史' : '')
          : item.kind === 'session'
            ? '未保存配置 · 会话 ' + item.session.id + ' · ' + item.nodes + ' 个节点'
            : '历史配置 · ' + item.nodes + ' 个节点' + (item.historyCount > 1 ? ' · 共 ' + item.historyCount + ' 条运行记录' : '');
        // 卡片分区固定（标题行 / 两行说明 / 两列按钮）：内容长短只影响省略号，不影响卡片长宽与按钮位置
        const card = el('article', {class:'topology-card'}, el('div', {class:'page-heading'},
          pickable ? listBatcher.cell(item, updateCards) : null,
          el('h3', {title:item.name}, item.name),
          el('span', {class:'tag ' + (item.session?.state === 4 ? 'ok' : 'ot'),
            title:item.kind === 'session' ? '当前会话尚未归入保存的拓扑。打开后可另存配置，或直接停止并移除。' : undefined}, item.status)),
          el('div', {class:'topology-card-meta'},
            el('p', {class:'muted', title:meta}, meta),
            el('p', {class:'muted'}, '更新于 ' + stamp(item.time))));
        const actions = el('div', {class:'actions'});
        if (item.record) actions.append(button('打开配置', () => open(item.record), true));
        if (item.session) {
          actions.append(button('查看' + (item.session.state === 4 ? '运行' : '会话'), () => openSession(item.session, item.run), !item.record));
          actions.append(button(item.kind === 'session' ? '停止并移除' : (item.session.state === 4 ? '停止运行' : '清理会话'),
            () => stopSessionInPlace(item.session, item.name)));
        }
        if (item.record) actions.append(button('删除', () => confirmDeleteTopology(item.record, {fromWorkspace:false})));
        if (item.kind === 'history') actions.append(
          button('查看历史配置', () => openHistory(item.run), true),
          button('删除历史', async () => {
            const tid = topologyRef(item.run);
            const prompt = tid && item.historyCount > 1
              ? '删除“' + item.name + '”的全部 ' + item.historyCount + ' 条已结束运行历史？'
              : '删除该条历史记录？活跃部署会被拒绝，不影响已保存的拓扑。';
            if (!confirm(prompt)) return;
            try { await deleteHistoryGroup(item.run); await refresh(); P.notice('历史记录已清理。'); }
            catch (error) { P.notice(error.message, true); }
          }));
        // 按钮区补齐到两行四格：隐藏占位与真按钮同尺寸，按钮少的卡片空行高度与有按钮的卡片一致（首行按钮 y 不漂移）
        for (let i = actions.children.length; i < 4; i++) actions.append(el('span', {'aria-hidden':'true', class:'btn topology-card-placeholder'}, '占'));
        card.append(actions); return card;
      }));
      if (!visible.length) container.append(el('div', {class:'empty'}, entries.length ? '没有匹配的拓扑，请调整筛选。' : '点击“新建拓扑”添加节点，或导入已有文件。'));
      P.replace(batchArea, listBatcher.bar(updateCards));
    }
    updateCards();
    const history = historyPanel('全部运行历史', {}, updateCards);
    history.open = new URLSearchParams(location.search).get('history') === '1';
    app.append(history);
  }
  function renderWorkspace() {
    const session = contextSession(), run = session ? associated(session) : null;
    if(view === 'live' && !session)P.workspaceContext(null);
    const status = view === 'edit' ? (dirty ? '有未保存修改' : current ? '已保存 · 修订 ' + current.revision : '尚未保存') :
      view === 'history' ? '历史运行 · 只读' : session ? (run?.current_status || stateLabel(session)) + ' · 实际配置' : '会话已结束或被替换 · 当前保留最后查看的配置';
    const back = button('返回列表', () => {
      if (!discard()) return; opening++; definition = null; current = null; context = null; dirty = false; render();
    });
    const actions = el('div', {class:'actions'});
    if (view === 'edit') {
      actions.append(button('保存', save, true), button('导出', exportFile),
        allNodes().length || definition.format === 'core-xml' ? button('启动', start) : disabled(button('启动', start), '请先添加节点'));
      if (current) actions.append(button('删除拓扑', () => confirmDeleteTopology(current, {fromWorkspace:true})));
    } else {
      const toEditable = async () => {
        const run = data.deployments.find(r => r.deployment_id === context?.deployment_id);
        const detail = run?.has_native_xml ? await api('/deployments/' + encodeURIComponent(run.deployment_id)) : run;
        const def = detail?.native_xml ? {schema_version:2, format:'core-xml', xml_text:detail.native_xml} : normalize(definition);
        def.name = current?.name || definition.name || '会话拓扑';
        const capture = view === 'live' && !current && contextSession() ? {...context, capture:true} : null;
        setDefinition(def, null, 'edit', capture); changed(); P.notice('已转为可编辑配置。保存后出现在拓扑列表，原会话不变。');
      };
      actions.append(button('导出', exportFile));
      if (view === 'live' && !session && current) {
        actions.append(button('回到编辑模式', () => open(current), true));
      } else if (view === 'history' || !current) {
        actions.append(button(view === 'live' && !current ? '保存为拓扑' : '复制为可编辑拓扑', toEditable, true));
      }
      if (current && !(view === 'live' && !session)) {
        actions.append(button(view === 'history' ? '打开当前配置' : '编辑配置', () => open(current)));
      }
      if ((run || context?.deployment_id) && definition.network_activity) actions.append(
        button('网络任务与 Snort 告警', () => NetworkActivity.show(run?.deployment_id || context.deployment_id)));
      if ((run || context?.deployment_id) && definition.nodes?.some(node => node.validation_source)) actions.append(
        button('序列验证记录', () => showValidation(run?.deployment_id || context.deployment_id)));
      if (session?.state === 1) {
        actions.append(
          button(run?.status === 'stopped' ? '再次运行' : '启动会话', resume, true),
          button('进入编辑', () => stopAndEdit(session, run)),
          button('删除会话', async () => {
            if (!confirm('删除此会话及其运行资源？保存的拓扑和运行历史继续保留。')) return;
            await sessionAction('delete');
            for (const host of definition.real_hosts || []) if (host.takeover) host.takeover = {ok:false, released:true};
            await refresh(); P.notice('会话已删除。');
          }));
      }
      if (session?.state === 4) actions.append(button('环境预检', precheckDialog), button('检查联通', async () => {
        const result = await sessionAction('connectivity');
        const labels = {reachable:'可达',unreachable:'不可达',unsupported:'当前环境不支持'};
        P.modal('联通检查结果', el('div', {}, el('p', {class:'notice'}, result.all_reachable ? '全部探测可达' : '部分探测未通过，请查看下方结果'),
          table(['源节点','目标地址','结果','详情'], result.results.map(r => [nodeName(r.source),r.target,labels[r.result] || r.result,r.detail]))));
      }), button('停止运行', () => stopAndEdit(session, run), true));
      if (session && session.state !== 1 && session.state !== 4) {
        actions.append(button('删除会话', () => stopAndEdit(session, run)));
      }
    }
    app.append(el('section', {class:'topology-panel topology-toolbar'},
      el('div', {class:'topology-titlebar'},
        view === 'edit' ? field('拓扑名称', input(definition.name, value => {definition.name = value; changed();})) : el('h2', {}, definition.name || current?.name),
        el('div', {class:'topology-view-state'},
          el('span', {class:'tag ' + (view === 'edit' ? 'dk' : 'lock')}, {edit:'编辑配置', live:'会话视图', history:'历史配置'}[view]),
          el('span', {id:'saveState', class:'muted', role:'status'}, status))),
      el('div', {class:'topology-actionbar'}, back, actions)));
    const networkStatus = run?.network_activity_start;
    if (session?.state === 4 && networkStatus?.error) {
      app.append(el('p', {class:'notice error'}, networkStatus.error));
    } else if (session?.state === 4 && networkStatus?.failed_items?.length) {
      app.append(el('p', {class:'notice error'}, networkStatus.failed_items.length +
        ' 项网络任务启动失败。打开「网络任务与 Snort 告警」查看具体原因。'));
    }
    if (definition.format === 'core-xml') {
      app.append(el('section', {class:'surface'}, el('h2', {}, '原生 XML 拓扑'), el('p', {class:'notice'},
        '原始 XML 配置完整保留，可导出、保存并启动。启动后在此查看实际节点和链路。修改原始 XML 请使用外部编辑器后重新导入。')));
    } else {
      const palette = nodePalette();
      const center = el('section', {class:'topology-panel topology-center'});
      const connectButton = button(connect ? '退出连线' : '连线', () => {connect = !connect; firstEndpoint = null; render();}, connect);
      connectButton.setAttribute('aria-pressed', String(connect));
      if (!editable() || allNodes().length < 2) disabled(connectButton, editable() ? '至少添加两个节点后可连线' : '实际运行与历史配置为只读，请编辑下次运行配置');
      const networkActions = editable() ? [
        button('背景流量', () => editNetwork('traffic')),
        button('Snort 监测点', () => editNetwork('probes')),
        button('添加真机', addRealHost)
      ] : [];
      center.append(panelHeader('拓扑画布', el('div', {class:'actions'}, connectButton, networkActions,
        button(auxiliary ? '收起节点与链路表' : '节点与链路表', () => {auxiliary = !auxiliary; render();}))),
        el('div', {class:'topology-panel-body'}, el('p', {class:'canvas-hint', role:'status'}, connect ? firstEndpoint === null ? '连线模式：点击第一个节点，Esc 取消。' : '已选择 ' + nodeName(firstEndpoint) + '，点击另一个节点完成连接。' :
          editable() ? '拖动节点调整位置，点击节点或链路编辑属性。' : '点选节点或链路查看属性。'), canvas()));
      const link = selectedLink === null ? null : definition.links[selectedLink];
      const node = canvasNodes().find(n => n.id === selected);
      const properties = el('div', {class:'topology-panel-body topology-properties', role:'region',
        'aria-label':'属性内容', tabIndex:0});
      const inspector = el('aside', {class:'topology-panel topology-inspector', 'aria-label':'属性面板'},
        panelHeader(link ? '链路属性' : node ? '节点属性' : '属性'), properties);
      if (link) linkInspector(properties, link);
      else if (isRealHost(node)) realHostInspector(properties, node);
      else if (node) {
        const name = field('节点名称', input(node.name, value => {node.name = value; changed(); updateNodeLabel(node);}));
        const details = el('fieldset', {class:'topology-properties', disabled:!editable()}, propertyGroup('基本信息', name));
        properties.append(details);
        if (definition.nodes.includes(node) && !node.firewall
          && ['default','router','host','pc','docker'].includes(node.type || 'default')) {
          const source = checkbox(node.validation_source, enabled => {
            for (const item of definition.nodes) delete item.validation_source;
            if (enabled) {
              node.validation_source = true;
              delete node.validation_http_port;
            }
            changed(); render();
          }, '序列执行节点');
          const port = input(node.validation_http_port || '', value => {
            const number = Number(value);
            if (value && (!Number.isInteger(number) || number < 1 || number > 65535)) {
              P.notice('HTTP 验证端口须为 1–65535', true); return;
            }
            if (value) {
              for (const item of definition.nodes) delete item.validation_http_port;
              delete node.validation_source;
              source.querySelector('input').checked = false;
              node.validation_http_port = number;
            } else delete node.validation_http_port;
            changed();
          }, 'number');
          details.append(propertyGroup('序列验证', source, field('HTTP 验证目标端口（留空关闭）', port)));
        }
        nodeEditor(details).catch(error => {if (details.isConnected) P.localMessage(details, error.message, true);});
        if (node.firewall) {
          if (view === 'live' && session?.state === 4) properties.append(firewallPanel(node, session));
          else properties.append(propertyGroup('防火墙', el('p', {class:'muted'},
            (view === 'live' ? '会话启动后在这里封禁/开放端口。'
              : '防火墙节点:会话启动后在这里封禁/开放端口。')
            + (node.firewall_rules?.length ? '已保存 ' + node.firewall_rules.length + ' 条默认规则，重启自动生效。' : ''))));
        }
        if (editable()) properties.append(el('div', {class:'topology-property-actions'}, button('删除节点', () => removeNode(node.id))));
        else if (view === 'live' && session?.state === 4 && ['default','router','host','PC','pc','docker','podman'].includes(node.type)) properties.append(nodeOperations(node, session));
      } else properties.append(el('p', {class:'muted'}, '点击节点或链路查看属性。'));
      app.append(el('div', {class:'topology-workspace'}, palette, center, inspector));
      if (auxiliary) app.append(auxiliaryTables());
    }
    const drill = session?.drill_id || context?.drill_id;
    if (current || drill) app.append(historyPanel('当前拓扑的运行记录',
      current ? {topology_id:current.topology_id} : {drill_id:drill}));
  }
  // ── 防火墙规则(防火墙节点设计-20261224 §3.3):属性面板只留入口;规则弹窗 = 表格+「增加规则」按钮,
  //    增/改走独立二级弹窗表单(成功即关,失败留在表单上),撤除在表格行内 ──
  function firewallPanel(node, session) {
    return propertyGroup('防火墙规则',
      el('p', {class:'muted'}, '会话运行期间在这里封禁/开放端口。重启后恢复默认规则。'),
      el('div', {class:'topology-property-actions'}, button('规则配置…', () => firewallRulesDialog(node, session))));
  }
  function ruleFormDialog(node, session, rule, onChanged) {
    // rule=null → 新增(POST);rule=规则对象 → 修改(PATCH,序号不变)
    const base = '/api/sessions/' + session.id + '/nodes/' + node.id + '/firewall';
    const editing = rule ? rule.seq : null;
    const feedback = el('div', {role:'status'});
    const aSelect = select([['block','封禁'],['allow','开放']], rule && rule.action === 'allow' ? 'allow' : 'block', () => {});
    const dSelect = select([['forward','转发'],['in','入站'],['out','出站']], rule ? rule.direction : 'forward', () => {});
    const pSelect = select([['tcp','tcp'],['udp','udp'],['any','任意']],
      rule ? (rule.proto === 'udp' ? 'udp' : rule.proto === 'any' ? 'any' : 'tcp') : 'tcp', () => {});
    const portInput = input(rule ? String(rule.port ?? '') : '', () => {}, 'number');
    const ifaceInput = input(rule ? rule.iface || '' : '', () => {});
    const srcInput = input(rule ? rule.src || '' : '', () => {});
    const dstInput = input(rule ? rule.dst || '' : '', () => {});
    let logOn = rule ? rule.log === true : false;
    const logCheck = el('input', {type:'checkbox', checked:logOn,
      onchange:event => {logOn = event.target.checked;}, 'aria-label':'记录日志'});
    const doSubmit = async () => {
      const portRaw = portInput.value.trim();
      let port;
      if (portRaw) {
        port = Number(portRaw);
        if (!Number.isInteger(port) || port < 1 || port > 65535) {P.localMessage(feedback, '端口须为 1-65535 的整数,留空=不限端口。', true); return;}
      }
      const payload = {action:aSelect.value, direction:dSelect.value, proto:pSelect.value, port,
        iface:ifaceInput.value.trim() || undefined,
        src:srcInput.value.trim() || undefined, dst:dstInput.value.trim() || undefined,
        log:logOn || undefined};
      try {
        const result = editing ? await api(base, 'PATCH', {...payload, seq: editing})
          : await api(base, 'POST', payload);
        P.notice((editing ? '已修改(序号 ' : '已下发(序号 ') + result.seq + ')'
          + (pSelect.value === 'any' ? (portRaw ? '，tcp 和 udp 各一条' : '，所有协议一条') : '')
          + (logOn ? '，含日志' : ''));
        popup.finish();
        if (onChanged) onChanged();
      } catch (error) {P.localMessage(feedback, (editing ? '修改失败：' : '下发失败：') + error.message, true);}
    };
    // 分组 + 字段下方提示（2026-12-25 布局优化）：解释文字跟着字段走,不再堆弹窗开头两大段
    const fwField = (label, control, hint) => {
      control.setAttribute('aria-label', label);
      return el('label', {class:'form-field'}, el('span', {}, label), control,
        hint ? el('small', {}, hint) : null);
    };
    const popup = P.modal(editing ? '修改规则（序号 ' + editing + '）' : '增加规则', el('div', {class:'firewall-form'},
      feedback,
      el('div', {class:'form-grid'},
        fwField('动作', aSelect, '封禁=拦下匹配的流量，开放=放行'),
        fwField('方向', dSelect, '转发=穿过防火墙；入站/出站=进、出节点本身'),
        fwField('协议', pSelect, '选「任意」时 tcp 和 udp 各下发一条'),
        fwField('端口', portInput, '1-65535，不填=不限端口')),
      el('div', {class:'form-section'}, '限定范围（都可以不填）'),
      el('div', {class:'form-grid'},
        fwField('来源地址', srcInput, 'IP 或网段（如 10.0.22.0/24），不填=不限'),
        fwField('目标地址', dstInput, 'IP 或网段，不填=不限'),
        fwField('网卡', ifaceInput, '节点里的网卡名，如 eth0；不填=所有网卡')),
      el('label', {class:'check-field'}, logCheck, '记录日志',
        el('small', {}, '命中的流量写进宿主系统日志（dmesg 可查）'))), [], () => {});
    popup.dialog.classList.add('firewall-rule-dialog');  // 窄版弹窗(表格弹窗保持宽版)
    popup.footer.append(button('取消', popup.close), button(editing ? '保存修改' : '下发规则', () => doSubmit(), true));
    return popup;
  }
  function firewallRulesDialog(node, session) {
    const base = '/api/sessions/' + session.id + '/nodes/' + node.id + '/firewall';
    const listWrap = el('div', {class:'firewall-rules'});
    let timer = null;
    const sync = () => {listWrap.dataset.sig = null; refresh();};
    const refresh = async () => {
      if (!listWrap.isConnected) {if (timer) clearInterval(timer); return;}
      try {
        const data = await api(base);
        const rules = data.rules || [];
        const sig = JSON.stringify(rules);
        if (sig === listWrap.dataset.sig) return;
        listWrap.dataset.sig = sig;
        // 按 seq 合并:LOG 伴生条目并入动作格「·日志」,同 seq 双 proto(any 展开)显示 tcp+udp
        const groups = new Map();
        for (const r of rules) {
          const g = groups.get(r.seq) || {base: null, log: false, entries: []};
          if (!groups.has(r.seq)) groups.set(r.seq, g);
          g.entries.push(r);
          if (r.action === 'log') g.log = true;
          else if (!g.base) g.base = r;
        }
        const rows = [...groups.values()].map(g => {
          const r = g.base || g.entries[0];
          const protos = [...new Set(g.entries.filter(e => e.action !== 'log').map(e => e.proto || 'any'))];
          // 编辑预填的协议还原组语义:双 proto=any 展开,无 proto 键=全协议——否则保存会静默丢 udp 半条/把全协议缩成单协议
          const editProto = protos.length > 1 ? 'any' : (protos[0] || 'any');
          return [
            r.direction === 'in' ? '入' : r.direction === 'out' ? '出' : '转发',
            (r.action === 'block' ? '封禁' : r.action === 'allow' ? '开放' : '日志')
              + (g.log && r.action !== 'log' ? ' ·日志' : ''),
            protos.length > 1 ? protos.join('+') : (protos[0] || 'any'),
            r.port ?? '—', String(r.seq),
            el('div', {class:'actions'},
              button('编辑', () => ruleFormDialog(node, session, {...r, log: g.log, proto: editProto}, sync)),
              button('撤除', async () => {
                try {await api(base, 'DELETE', {seq: r.seq}); P.notice('已撤除序号 ' + r.seq + ' 的规则'); sync();}
                catch (error) {P.notice('撤除失败：' + error.message, true);}
              })),
          ];
        });
        P.replace(listWrap, rules.length
          ? table(['方向','动作','协议','端口','序号','操作'], rows, 'firewall-rules')
          : el('p', {class:'muted'}, '还没有规则（当前全部放行）。'));
      } catch (error) {P.replace(listWrap, el('p', {class:'notice error'}, '规则读取失败：' + error.message));}
    };
    const exportBaseline = async () => {
      try {
        const result = await api(base + '/export', 'POST');
        if (result.topology_revision && current) current.revision = result.topology_revision;
        P.notice('已保存 ' + result.rules + ' 条默认规则'
          + (result.topology_saved ? '，重启或重新部署后自动生效' : '，仅对当前这次运行生效'));
        sync();
      } catch (error) {P.notice('导出失败：' + error.message, true);}
    };
    const popup = P.modal('防火墙规则 · ' + node.name, el('div', {},
      el('p', {class:'muted'}, '这里的规则立即生效。重启会话后，只有「保存为默认规则」的会自动恢复，其余清空。'),
      el('div', {class:'actions'}, button('增加规则', () => ruleFormDialog(node, session, null, sync)),
        button('保存为默认规则', exportBaseline)),
      listWrap),
      [], () => {if (timer) clearInterval(timer);});
    popup.footer.append(button('关闭', popup.close));
    refresh();               // 弹窗已挂载,首次拉取即时进行
    timer = setInterval(refresh, 5000);   // 就地刷新(签名没变不重绘)
    return popup;
  }
  function nodeName(id) { return canvasNodes().find(n => n.id === id)?.name || '#' + id; }
  async function showActionMappings() {
    const route = '/validation/action-mappings';
    // 执行方式判定（2026-12-01 更新）：九个 CybORG 动作已接入引擎真执行——
    // 有 judge_hook=钩子调度；有 command_template=命令模板；ExploitCsle*=内部选择器
    // （经 ExploitRemoteService 的 exploit_id 路由，不进接口词表）；无模板=legacy 预置验证。
    const HOOKS = {privesc:'三层调度（判先→枚举→向量）', deception_scan:'诱饵探测（错配比对）',
      degrade_probe:'降质+探活对比', impact_probe:'中断+探活确认'};
    const execution = item => {
      if (item.judge_hook) return HOOKS[item.judge_hook] || item.judge_hook;
      if (item.action_name === 'ExploitRemoteService') return '按 exploit_id 路由内部选择器';
      if (item.action_name.startsWith('ExploitCsle')) return '内部选择器（供 exploit_id 引用）';
      if (item.command_template) return '命令模板';
      return '预置 HTTP 服务验证';
    };
    const judge = item => {
      if (item.judge_hook && !/^re:|[A-Za-z{]/.test(item.success_judge || '')) return item.success_judge || '钩子内置';
      return item.success_judge ? el('code', {}, item.success_judge) : '—';
    };
    const columns = ['动作编码','显示名称','仿真步数','执行方式','成功判据','ATT&CK'];
    const row = item => [el('code', {}, item.action_name), item.label, item.simulation_steps || '—',
      execution(item), judge(item), item.attck || '—'];
    const content = el('div');
    const version = el('span', {class:'muted'});
    const feedback = message();

    async function showMappings() {
      const {items, dictionary_version} = await api(route);
      version.textContent = '字典版本 ' + dictionary_version + '（只读）';
      // 词表固定原则（用户定稿）：映射表主表只呈现固定九动作；按白名单取行，
      // 其余（Exploit* 选择器/legacy）一律归入"内部选择器"组——新增选择器永不漏进词表
      const NINE = ['DiscoverRemoteSystems', 'ServiceDiscovery', 'DiscoverDeception', 'ExploitRemoteService',
        'PrivilegeEscalate', 'DegradeServices', 'Impact', 'Withdraw', 'Sleep'];
      const byName = {};
      for (const i of items) byName[i.action_name] = i;
      const core = NINE.map(n => byName[n]).filter(Boolean);
      const legacy = items.filter(i => i.action_name === 'HttpServiceCheck');
      content.replaceChildren(
        el('h4', {}, '接口动作（CybORG 红方词表，固定 9 个，IF-01 直接受理）'),
        core.length === 9 ? table(columns, core.map(row)) : el('p', {class:'muted'}, '词表异常：' + core.length + '/9。'),
        legacy.length ? el('div', {}, el('h4', {style:'margin-top:14px'}, '预置动作'), table(columns, legacy.map(row))) : null,
        el('p', {class:'muted', style:'margin-top:14px'},
          '漏洞利用能力（exploit_id）不在动作字典中：按靶标查询清单（镜像详情 / GET /targets/manifest/{name}），services[].exploit_id 即 ExploitRemoteService 参数取值。'));
    }

    // 编辑功能已关闭（字典只读）：IF-01 受理语义依赖稳定的字典版本, 线上不接受运行期增删。
    // 后端 POST/PUT/DELETE 均返回 403; 此处仅保留只读列表。
    await showMappings();
    P.modal('动作映射（只读）', el('div', {}, el('div', {class:'actions'}, button('刷新', showMappings), version),
    el('p', {class:'muted'}, '动作字典为只读。九个 CybORG 动作由执行引擎真执行（命令在源节点 Kali 容器内运行，判据为输出匹配）；成功判据中 re: 前缀为正则、| 分隔任一命中。'), feedback, content));
  }

  async function showValidation(deploymentId) {
    const route = '/deployments/' + encodeURIComponent(deploymentId) + '/validation-sequences';
    const state = {accepted:'已受理', executing:'执行中', finished:'已归档', pending:'待发送',
      confirmed:'已确认', blocked:'需处理', SUCCESS:'成功', FAIL:'失败', SKIPPED:'跳过', running:'执行中'};
    const actionNames = {DiscoverRemoteSystems:'远端主机发现', ServiceDiscovery:'服务发现', DiscoverDeception:'诱饵探测',
      ExploitRemoteService:'漏洞利用', PrivilegeEscalate:'权限提升', DegradeServices:'服务降级',
      Impact:'影响破坏', Withdraw:'清理现场', Sleep:'等待'};
    const badge = s => s === 'SUCCESS' ? '✅ 成功' : s === 'FAIL' ? '❌ 失败' : s === 'SKIPPED' ? '⏭️ 跳过'
      : s === 'running' ? '⏳ 执行中' : s === 'pending' ? '待执行' : (state[s] || s);
    const content = el('div');
    async function refreshValidation() {
      const {items} = await api(route);
      content.replaceChildren();
      if (!items.length) content.append(el('p', {class:'muted'}, '暂无序列验证记录。'));
      for (const item of items) {
        const steps = item.steps || [];
        // 输出列：关键行平铺（最多 3 行），完整输出折叠展开（pre-wrap 防溢出）
        const outputCell = s => {
          const lines = (s.summary || []).slice(0, 3);
          const full = s.output || '';
          const fold = full && full.trim() !== lines.join('\n').trim() ? el('details', {style:'margin-top:3px'},
            el('summary', {class:'muted', style:'cursor:pointer'}, '展开完整输出（' + full.length + ' 字符）'),
            el('div', {style:'white-space:pre-wrap;word-break:break-all;max-height:260px;overflow:auto;' +
              'font-family:monospace;font-size:12px;background:rgba(127,127,127,.08);padding:6px;border-radius:4px'}, full)) : null;
          return el('div', {style:'max-width:420px'},
            lines.length ? lines.map((l, i) => el('div', {class:'muted',
              style:'font-family:monospace;font-size:12px;white-space:pre-wrap;word-break:break-all'}, (i ? '' : '') + l)) : null,
            lines.length ? null : el('span', {class:'muted'}, '—'), fold,
            s.reason && s.state === 'FAIL' ? el('div', {class:'muted', style:'margin-top:2px'},
              '失败原因：' + String(s.reason).split('\n')[0]) : null);
        };
        content.append(propertyGroup(item.sequence_id,
          el('p', {class:'muted', style:'margin:2px 0 6px'}, (item.created_at || '') + ' · ' + (state[item.state] || item.state)),
          table(['序号', '动作编码', '名称', '结果', '输出'], steps.map(s => [
            String(s.seq),
            s.action_name + (s.exploit_id ? '\n(' + s.exploit_id + ')' : ''),
            actionNames[s.action_name] || s.action_name || '—',
            badge(s.state),
            outputCell(s)]))));
      }
    }
    await refreshValidation();
    P.modal('序列验证记录', el('div', {}, button('刷新', refreshValidation), content));
  }
  function updateNodeLabel(node) {
    const control = document.querySelector('[data-node-id="' + node.id + '"]');
    if (control) {control.querySelector('strong').textContent = node.name; control.setAttribute('aria-label', '选择节点 ' + node.name);}
  }
  function nodeKind(node) {
    if (isRealHost(node)) return '外部真机';
    if (node.firewall) return '防火墙';
    if (definition.wlans?.includes(node)) return '无线网络';
    if (node.instance) return templates.find(t => t.name === node.instance)?.runtime_type === 'netns' ? '原生模板' : 'Docker 模板';
    return {switch:'交换机', hub:'集线器', wlan:'无线网络', default:'原生节点', router:'原生路由器', host:'原生主机', docker:'Docker 节点'}[node.type] || '原生节点';
  }
  function nodePalette() {
    const body = el('div', {class:'topology-panel-body'});
    const area = el('aside', {class:'topology-panel topology-palette', 'aria-label':'节点库'}, panelHeader('节点库'), body);
    if (!editable()) {body.append(el('p', {class:'muted'}, '当前为只读视图。编辑配置后可添加节点。')); return area;}
    const contents = el('div', {class:'topology-palette-groups'});
    const search = input(paletteQuery, value => {
      const changedQuery = value.trim().toLowerCase() !== paletteQuery.trim().toLowerCase();
      paletteQuery = value;
      if (!changedQuery) return;
      for (const group of paletteGroups) group.filtered = null;
      fill();
    }, 'search');
    search.placeholder = '搜索模板';
    search.setAttribute('aria-label', '搜索节点库');
    const quickAdd = (label, action) => {
      const control = button(label, action);
      control.setAttribute('aria-label', '添加' + label);
      return control;
    };
    const nativeControls = [['原生主机',[]],['原生路由器',['IPForward']]].map(([label, services]) =>
      quickAdd(label, () => addNative(label, {type:'default', model:'bare', services:services.filter(s => nativeCatalog.some(item => item.name === s))})));
    // 防火墙构件（防火墙节点设计-20261224 §3）：netns + IPForward + firewall 标记;基线 iptables 在会话启动钩子下发
    const firewallControl = quickAdd('防火墙', () => addNative('防火墙', {type:'default', model:'router',
      services:['IPForward'].filter(s => nativeCatalog.some(item => item.name === s)), firewall:true}));
    const networkControls = [['switch','交换机'],['hub','集线器'],['wlan','无线网络']].map(([type, label]) =>
      quickAdd(label, () => addNative(label, {type, model:'bare', ...(type === 'wlan' ? {range:'275', bandwidth:'54000000', delay:'5000', jitter:'0', error:'0'} : {})})));
    const quick = propertyGroup('常用节点', [...nativeControls, firewallControl], networkControls);
    quick.classList.add('topology-palette-quick');
    body.append(search, quick, contents);
    function fill() {
      const keyword = paletteQuery.trim().toLowerCase();
      const groups = paletteGroups.map(group => {
        const {kind, label} = group;
        const available = templates.filter(t => t.runtime_type === kind);
        const items = available.filter(t => t.name.toLowerCase().includes(keyword));
        const state = keyword ? (group.filtered ??= {open:items.length > 0, scrollTop:0}) : group.state;
        const list = el('div', {id:'topology-palette-' + kind, class:'topology-group-body topology-palette-list',
          role:'region', 'aria-label':label + '列表', tabIndex:0, hidden:!state.open});
        const controls = items.map(template => {
          const control = button(template.name, () => {
            state.scrollTop = list.scrollTop;
            addNode(template);
          });
          control.setAttribute('aria-label', '添加模板 ' + template.name);
          return el('div', {}, control, el('small', {class:'muted'}, '修订 ' + template.version + (template.image_tag ? ' · ' + template.image_tag : '')));
        });
        list.append(...(controls.length ? controls : [el('p', {class:'muted'}, available.length ? '没有匹配模板' : '暂无此类模板')]));
        const restoreScroll = () => {if (state.open && list.isConnected) list.scrollTop = state.scrollTop;};
        const toggle = el('button', {type:'button', class:'topology-palette-toggle',
          'aria-expanded':String(state.open), 'aria-controls':list.id, onclick:() => {
          state.open = !state.open;
          toggle.setAttribute('aria-expanded', String(state.open));
          list.hidden = !state.open;
          restoreScroll();
        }}, el('span', {class:'topology-palette-caret', 'aria-hidden':'true'}), label + '（' + items.length + '）');
        list.addEventListener('scroll', () => {if (state.open && list.isConnected) state.scrollTop = list.scrollTop;});
        requestAnimationFrame(restoreScroll);
        return el('section', {class:'topology-group topology-palette-group'}, toggle, list);
      });
      contents.replaceChildren(...groups);
    }
    fill(); return area;
  }
  function nextId() { return Math.max(0, ...allNodes().map(n => Number(n.id))) + 1; }
  function addNode(template) {
    if (!editable()) return;
    const id = nextId();
    definition.nodes.push({id, name:template.name + ' ' + id, instance:template.name, instance_version:template.version,
      x:50 + ((id - 1) % 3) * 180, y:60 + Math.floor((id - 1) / 3) * 100});
    selected = id; selectedLink = null; changed(); render();
  }
  function addNative(label, fields) {
    if (!editable()) return;
    const id = nextId(), node = {id, name:label + ' ' + id, x:50 + ((id - 1) % 3) * 180, y:60 + Math.floor((id - 1) / 3) * 100, ...P.clone(fields)};
    (fields.type === 'wlan' ? definition.wlans : definition.nodes).push(node);
    selected = id; selectedLink = null; changed(); render();
  }
  function removeNode(id) {
    const plan = definition.network_activity;
    if (plan && !removeNetworkReferences(
      flow => flow.source_id === id || flow.target_id === id || flow.target_link.includes(id),
      probe => probe.node_id === id || probe.link.includes(id))) return;
    definition.nodes = definition.nodes.filter(n => n.id !== id); definition.wlans = definition.wlans.filter(n => n.id !== id);
    definition.links = definition.links.filter(l => l.node1_id !== id && l.node2_id !== id);
    const detached = [];
    for (const host of realHosts()) {
      if (host.attach_node === id) {host.attach_node = undefined; detached.push(host.name || host.id);}
    }
    selected = null; selectedLink = null; firstEndpoint = null; changed(); render();
    if (detached.length) P.notice('已移除该交换机，请为真机重新选择接入交换机：' + detached.join('、'), true);
  }
  function editNetwork(kind, link) {
    const nodes = definition.nodes.map(node => {
      const template = templates.find(item => item.name === node.instance);
      const type = template ? template.runtime_type === 'docker' ? 'docker' : 'default' : (node.type || 'default').toLowerCase();
      return {...node,type};
    });
    NetworkActivity.editor(kind, definition, nodes, () => {changed(); render();}, link);
  }
  function removeNetworkReferences(traffic, probes) {
    const plan = definition.network_activity;
    if (!plan) return true;
    const next = {
      traffic:(plan.traffic || []).filter(flow => !traffic(flow)),
      probes:(plan.probes || []).filter(probe => !probes(probe))
    };
    if (next.traffic.length === (plan.traffic || []).length && next.probes.length === (plan.probes || []).length) return true;
    if (!confirm('同时移除依赖该节点或链路的背景流量与 Snort 监测点？')) return false;
    definition.network_activity = next;
    return true;
  }
  function chooseNode(id) {
    if (!connect || !editable()) {selected = id; selectedLink = null; render(); return;}
    if (isRealHost(canvasNodes().find(item => item.id === id))) {
      P.notice('外部真机通过右侧属性面板选择「接入交换机」连接，不使用画布连线模式。', true);
      return;
    }
    if (firstEndpoint === null) {firstEndpoint = id; selected = id; selectedLink = null; render(); return;}
    if (firstEndpoint === id) {P.notice('请选择另一个节点；按 Esc 可取消连线。', true); return;}
    if (definition.links.some(l => [l.node1_id,l.node2_id].includes(firstEndpoint) && [l.node1_id,l.node2_id].includes(id))) {
      P.notice('这两个节点已有链路。点击画布上的链路即可修改。', true); return;
    }
    const link = {node1_id:firstEndpoint, node2_id:id};
    const warning = TopologyAddressing.assign(link, definition.links, addressNodes(), TopologyAddressing.ranges(reservedFor()));
    definition.links.push(link); selectedLink = definition.links.length - 1; selected = null;
    connect = false; firstEndpoint = null; changed(); render();
    P.notice(warning || '链路已添加，可在右侧调整接口地址和参数。', !!warning);
  }
  function canvas() {
    const nodes = canvasNodes();
    const byId = new Map(nodes.map(node => [node.id, node]));
    const controls = new Map();
    const area = el('div', {class:'topology-canvas', role:'region', tabIndex:0,
      'aria-label':'拓扑画布', 'aria-describedby':'canvas-controls-hint'});
    const stage = el('div', {class:'topology-stage'});
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('width', '1');
    svg.setAttribute('height', '1');
    stage.append(svg);

    const zoomLabel = el('output', {class:'topology-zoom-label', 'aria-label':'缩放比例'});
    const minZoom = 0.05, maxZoom = 3;
    function updateCamera() {
      stage.style.transform = 'translate(' + camera.x + 'px, ' + camera.y + 'px) scale(' + camera.scale + ')';
      area.style.backgroundPosition = camera.x + 'px ' + camera.y + 'px';
      const grid = Math.max(6, 18 * camera.scale);
      area.style.backgroundSize = grid + 'px ' + grid + 'px';
      zoomLabel.value = Math.round(camera.scale * 100) + '%';
    }
    function zoomAt(x, y, scale) {
      scale = Math.max(minZoom, Math.min(maxZoom, scale));
      const ratio = scale / camera.scale;
      camera.x = x - (x - camera.x) * ratio;
      camera.y = y - (y - camera.y) * ratio;
      camera.scale = scale;
      updateCamera();
    }
    function zoomBy(factor) {
      zoomAt(area.clientWidth / 2, area.clientHeight / 2, camera.scale * factor);
    }
    function resetCamera() {
      Object.assign(camera, {x:0, y:0, scale:1});
      updateCamera();
    }
    function fitNodes() {
      if (!nodes.length) {resetCamera(); return;}
      const left = Math.min(...nodes.map(node => node.x));
      const top = Math.min(...nodes.map(node => node.y));
      const width = Math.max(...nodes.map(node => node.x + controls.get(node.id).offsetWidth)) - left;
      const height = Math.max(...nodes.map(node => node.y + controls.get(node.id).offsetHeight)) - top;
      camera.scale = Math.min(1, Math.max(1, area.clientWidth - 48) / width, Math.max(1, area.clientHeight - 48) / height);
      camera.x = (area.clientWidth - width * camera.scale) / 2 - left * camera.scale;
      camera.y = (area.clientHeight - height * camera.scale) / 2 - top * camera.scale;
      updateCamera();
    }
    const zoomButton = (label, text, action) => el('button', {type:'button', class:'btn', title:label, 'aria-label':label, onclick:action}, text);
    const toolbar = el('div', {class:'topology-view-controls', role:'group', 'aria-label':'画布视图'},
      zoomButton('缩小', '−', () => zoomBy(1 / 1.2)), zoomLabel,
      zoomButton('放大', '+', () => zoomBy(1.2)),
      zoomButton('适应画布', '适应画布', fitNodes), zoomButton('重置视图', '重置视图', resetCamera));

    let gesture = null;
    function beginGesture(event, node = null) {
      if (gesture || !event.isPrimary) return;
      const target = event.currentTarget;
      gesture = {id:event.pointerId, target, x:event.clientX, y:event.clientY, node,
        offsetX:camera.x, offsetY:camera.y, scale:camera.scale, nodeX:node?.x, nodeY:node?.y, moved:false};
      target.setPointerCapture(event.pointerId);
      if (!node) {
        event.preventDefault();
        area.focus({preventScroll:true});
      }
    }
    area.addEventListener('pointerdown', event => {
      if (event.button === 1 || (event.button === 0 && !event.target.closest('.canvas-node, svg path'))) beginGesture(event);
    });
    area.addEventListener('pointermove', event => {
      if (gesture?.id !== event.pointerId) return;
      const dx = event.clientX - gesture.x, dy = event.clientY - gesture.y;
      if (!gesture.moved && Math.hypot(dx, dy) < 4) return;
      gesture.moved = true;
      if (gesture.node) {
        const {node, target, nodeX, nodeY, scale} = gesture;
        node.x = Math.round(nodeX + dx / scale);
        node.y = Math.round(nodeY + dy / scale);
        target.style.left = node.x + 'px';
        target.style.top = node.y + 'px';
        drawEdges();
      } else {
        area.classList.add('panning');
        camera.x = gesture.offsetX + dx;
        camera.y = gesture.offsetY + dy;
        updateCamera();
      }
    });
    function finishGesture(event, cancelled) {
      if (gesture?.id !== event.pointerId) return;
      const {node, target, nodeX, nodeY, moved} = gesture;
      gesture = null;
      area.classList.remove('panning');
      if (!node || !moved) return;
      if (cancelled) {
        node.x = nodeX; node.y = nodeY;
        target.style.left = node.x + 'px'; target.style.top = node.y + 'px';
        drawEdges();
      } else {
        const moved = node.x !== nodeX || node.y !== nodeY;
        if (moved && isRealHost(node)) {
          // 真机视图是 real_hosts 源对象的浅拷贝——位置改动写回源，保存才不丢
          const source = realHostSource(node);
          if (source) {source.x = node.x; source.y = node.y;}
        }
        if (moved) changed();
        selected = node.id; selectedLink = null; render();
      }
    }
    area.addEventListener('pointerup', event => finishGesture(event, false));
    area.addEventListener('pointercancel', event => finishGesture(event, true));
    area.addEventListener('lostpointercapture', event => finishGesture(event, true));
    area.addEventListener('dragstart', event => event.preventDefault());
    area.addEventListener('wheel', event => {
      const mode = event.deltaMode;
      if (!event.deltaY) return;
      event.preventDefault();
      if (gesture) return;
      const rect = area.getBoundingClientRect();
      const unit = mode === 1 ? 16 : mode === 2 ? area.clientHeight : 1;
      const delta = Math.max(-250, Math.min(250, event.deltaY * unit));
      zoomAt(event.clientX - rect.left - area.clientLeft, event.clientY - rect.top - area.clientTop, camera.scale * Math.exp(-delta / 500));
    }, {passive:false});
    area.addEventListener('keydown', event => {
      if (event.target !== area || gesture) return;
      const direction = {ArrowLeft:[40,0], ArrowRight:[-40,0], ArrowUp:[0,40], ArrowDown:[0,-40]}[event.key];
      if (direction) {
        camera.x += direction[0]; camera.y += direction[1]; updateCamera();
      } else if (event.key === '+' || event.key === '=') zoomBy(1.2);
      else if (event.key === '-') zoomBy(1 / 1.2);
      else if (event.key === '0') resetCamera();
      else return;
      event.preventDefault();
    });
    function drawEdges() {
      svg.replaceChildren();
      definition.links.forEach((link, index) => {
        const a = byId.get(link.node1_id), b = byId.get(link.node2_id);
        if (!a || !b) return;
        const ax = a.x + 65, ay = a.y + 29, bx = b.x + 65, by = b.y + 29;
        const line = document.createElementNS(svg.namespaceURI, 'line');
        for (const [key, value] of Object.entries({x1:ax, y1:ay, x2:bx, y2:by, 'stroke-width':selectedLink === index ? 5 : 3, stroke:selectedLink === index ? 'var(--accent)' : '#94a3b8'})) line.setAttribute(key, value);
        const hit = document.createElementNS(svg.namespaceURI, 'path');
        hit.setAttribute('d', 'M' + ax + ',' + ay + ' L' + bx + ',' + by);
        hit.setAttribute('stroke', 'transparent'); hit.setAttribute('stroke-width', '16'); hit.setAttribute('fill', 'none');
        hit.setAttribute('vector-effect', 'non-scaling-stroke');
        hit.setAttribute('role', 'button'); hit.setAttribute('tabindex', '0'); hit.setAttribute('aria-label', '链路 ' + a.name + ' — ' + b.name);
        const choose = () => {selectedLink = index; selected = null; connect = false; firstEndpoint = null; render();};
        hit.addEventListener('click', choose); hit.addEventListener('keydown', e => {if (e.key === 'Enter' || e.key === ' ') {e.preventDefault(); choose();}});
        svg.append(line, hit);
      });
      // 真机 → attach 交换机的接入示意（虚线、只读）：表达"真机流量从此接入"，不是 CORE 链路
      for (const host of realHosts()) {
        const a = byId.get(realHostViewId(host)), b = byId.get(host.attach_node);
        if (!a || !b) continue;
        const line = document.createElementNS(svg.namespaceURI, 'line');
        for (const [key, value] of Object.entries({x1:a.x + 65, y1:a.y + 29, x2:b.x + 65, y2:b.y + 29,
            'stroke-width':2, stroke:'#38bdf8', 'stroke-dasharray':'6 5'})) line.setAttribute(key, value);
        line.setAttribute('aria-hidden', 'true');
        svg.append(line);
      }
    }
    // 真机接入状态徽标：取 snapshot 合并进来的 takeover 结果（RUNTIME 才有）
    function realHostBadge(node) {
      const state = node.takeover || {};
      if (!Object.keys(state).length) return el('span', {class:'real-host-badge', title:'外部真机（部署后接入）'}, '外部');
      if (state.ok) return el('span', {class:'real-host-badge ok', title:'已接入：双向可达'}, '已接入');
      if (state.taking_over) return el('span', {class:'real-host-badge', title:'真机接入执行中，请稍候刷新'}, '接入中');
      if (state.released) return el('span', {class:'real-host-badge', title:'会话已停止，真机接入已回收'}, '未接入');
      if (state.teardown_error) return el('span', {class:'real-host-badge fail', title:'宿主资源回收未完成：' + state.teardown_error}, '回收未完成');
      return el('span', {class:'real-host-badge fail', title:'接入失败：' + (state.error || state.step || '未知')}, '接入失败');
    }
    for (const node of nodes) {
      const real = isRealHost(node);
      const movable = editable() && !connect;
      const badge = real ? realHostBadge(node) : '';
      const control = el('button', {type:'button', class:'canvas-node' + (real ? ' real-host' : '') + (movable ? ' movable' : '') + (selected === node.id ? ' selected' : '') + (firstEndpoint === node.id ? ' endpoint' : ''),
        'data-node-id':node.id, 'aria-label':'选择节点 ' + node.name, 'aria-pressed':String(selected === node.id), style:'left:' + node.x + 'px;top:' + node.y + 'px'},
        el('strong', {}, node.name), el('small', {}, nodeKind(node) +
          (definition.network_activity?.probes?.some(probe => probe.node_id === node.id) ? ' · Snort' : '')), badge);
      control.addEventListener('pointerdown', event => {
        if (movable && event.button === 0) beginGesture(event, node);
      });
      control.addEventListener('click', () => chooseNode(node.id));
      controls.set(node.id, control);
      stage.append(control);
    }
    drawEdges();
    if (!nodes.length) stage.append(el('p', {class:'canvas-empty'}, '从左侧添加模板、原生主机或网络构件，再点击“连线”连接两个节点。'));
    area.append(stage);
    updateCamera();
    return el('div', {class:'topology-canvas-view'}, toolbar,
      el('p', {id:'canvas-controls-hint', class:'muted topology-view-hint'}, '拖动空白处平移，滚轮缩放。聚焦画布后可用方向键、+、− 和 0。'), area);
  }
  // ── 真机接入（docs/真机接入拓扑-开发方案.md §4）──────────────────────────
  // 接入网段的占用（§2.5）：别的已存想定里真机的接入网段、在跑的会话、宿主自身网络、隧道地址池。
  // 本想定自己的条目不算——它已存过，那个接入网段本来就是它的。
  function loadReserved() {
    api('/realhosts/settings').then(result => {reservedEntries = result.reserved || [];})
      .catch(() => {reservedEntries = [];});
  }
  const reservedFor = () => (reservedEntries || []).filter(entry => !current || entry.topology_id !== current.topology_id);
  // 各台真机接入网段的现状 → [{host, range, entry}]：range 为空表示接入交换机的链路还没配地址；
  // entry 是占用清单里命中它网段的那条
  function accessNotes() {
    return realHosts().filter(host => host.attach_node !== undefined).map(host => {
      const range = TopologyAddressing.segmentSubnet(definition.links, addressNodes(), host.attach_node);
      const entry = range && reservedFor().find(item => {
        const other = TopologyAddressing.ranges([item])[0];
        return other && other.first <= range.last && range.first <= other.last;
      });
      return {host, range, entry};
    });
  }
  const ACCESS_TEXT = {
    topology: (text, entry) => '接入网段 ' + text + ' 与' + entry.label + '的真机相同——两个想定同时部署时，后部署的一份会被拒',
    deployment: (text, entry) => '接入网段 ' + text + ' 已被' + entry.label + '的真机占用——现在启动会被拒',
    host: (text, entry) => '接入网段 ' + text + ' 与' + entry.label + '所在网络重叠——真机接入会被拒，请更换接入网段',
    pool: (text, entry) => '接入网段 ' + text + ' 与' + entry.label + '重叠——保存时会被拒',
  };
  const accessText = note => ACCESS_TEXT[note.entry.kind](TopologyAddressing.cidr(note.range), note.entry);
  function realHostInspector(area, node) {
    const source = realHostSource(node);
    if (!source) {area.append(el('p', {class:'notice error'}, '真机声明已不存在，请刷新。')); return;}
    const feedback = el('div', {role:'status'});
    const switches = allNodes().filter(peer => ['switch', 'hub'].includes(peer.type) || peer.type === 4 || peer.type === 5);
    const name = field('真机名称', input(source.name, value => {source.name = value; node.name = value; changed(); updateNodeLabel(node);}));
    const address = field('真机地址', input(source.address || '', value => {source.address = value.trim(); changed();}));
    // 没有交换机时给一键新建——真机必须挂网桥，省得用户来回找（不自动改拓扑，避免静默改编址）
    const attachOptions = [['', '请选择交换机'], ...switches.map(peer => [String(peer.id), peer.name + '（' + (peer.type === 'hub' || peer.type === 5 ? '集线器' : '交换机') + '）'])];
    if (editable() && !switches.length) attachOptions.push(['__new__', '＋ 新建交换机']);
    const attachSelect = select(attachOptions, source.attach_node === undefined ? '' : String(source.attach_node), value => {
      if (value === '__new__') {
        const id = nextId();
        definition.nodes.push({id, name: '交换机 ' + id, type: 'switch', x: Math.round(source.x ?? 200), y: Math.round((source.y ?? 200) + 140)});
        source.attach_node = id; changed(); render();
        P.notice('已新建交换机「交换机 ' + id + '」并接入，请把它与靶标连成链路');
        return;
      }
      source.attach_node = value ? Number(value) : undefined; changed(); render();
    });
    const attach = field('接入交换机（接入目标）', attachSelect);
    const subnet = field('转发网段（留空自动推导）', input(source.forward_subnet || '', value => {
      value.trim() ? (source.forward_subnet = value.trim()) : delete source.forward_subnet; changed();
    }));
    subnet.append(el('small', {class:'muted'}, '留空取接入交换机链路的网段；宿主网关自动取网段内首个空闲地址（优先 .1，被节点占用则顺延）。两个想定同时部署且都接真机时，接入网段不能相同；真机地址不得落在拓扑编址网段内，保存时会校验'));
    // 接入网段的现状与出路（§2.5）：链路没配地址 → 可一键自动分配；已被别的想定、在跑的会话或宿主
    // 自己的网络占用 → 可一键换一个空闲网段。两件事都会改写这一段节点接口的地址，必须用户确认——
    // 引用了这些地址的服务配置、验证序列、演练命令要人工核对。RUNTIME 冻结时不出现。
    const access = el('div', {role:'status'});
    function accessButton(label, network, target, count) {
      return button(label, () => {
        const candidate = TopologyAddressing.free(definition.links, TopologyAddressing.ranges(reservedFor()));
        if (!candidate) {P.localMessage(access, '缺省编址范围里已没有空闲网段，请手动调整接入链路的地址。', true); return;}
        const text = TopologyAddressing.cidr(candidate);
        if (!confirm('把' + (target ? '「' + target.name + '」' : '接入交换机') + '所在网段改为 ' + text + '？\n这一段里 ' +
          count + ' 个节点接口的地址会被改写；引用了这些地址的服务配置、验证序列与演练命令需自行核对。')) return;
        TopologyAddressing.readdress(definition.links, addressNodes(), network, candidate, realHosts());
        changed(); render();
        P.notice('接入网段已改为 ' + text + '，请核对引用了旧地址的配置。');
      });
    }
    function renderAccess() {
      const note = accessNotes().find(item => item.host === source);
      if (!note || !editable()) {P.replace(access); return;}
      const network = source.attach_node, target = switches.find(peer => peer.id === network);
      const count = TopologyAddressing.segmentHosts(definition.links, addressNodes(), network).length;
      if (!note.range) {
        P.replace(access, count
          ? [el('p', {class:'notice'}, '接入交换机的链路还没配地址，真机接入会失败。'), accessButton('自动分配网段', network, target, count)]
          : el('p', {class:'muted'}, '接入交换机还没有连节点；连上后画布会自动分配一个未被占用的网段。'));
        return;
      }
      const text = TopologyAddressing.cidr(note.range);
      P.replace(access, el('p', {class: note.entry ? 'notice error' : 'muted'},
        note.entry ? accessText(note) : '当前接入网段：' + text + '（转发网段留空即用它）'),
        note.entry ? accessButton('换一个空闲网段', network, target, count) : null);
    }
    renderAccess();
    // select 单独持有：field() 返回的是 <label>，对 label 做 replaceChildren 会连标签文字一起替换掉
    const credentialSelect = select([], source.credential || '', value => {source.credential = value; changed();});
    const credential = field('凭据（隧道模式，须已生成）', credentialSelect);
    const credentialRow = el('div', {class:'real-host-mode-only'}, credential);
    function refreshCredentials() {
      api('/realhosts/credentials').then(result => {
        if (!credentialSelect.isConnected) return;
        const options = [['', '请选择凭据'], ...(Array.isArray(result) ? result : result.data || []).map(item => [item.name, item.name + (item.address ? '（' + item.address + '）' : '')])];
        credentialSelect.replaceChildren(...options.map(([value, label]) => el('option', {value}, label)));
        credentialSelect.value = source.credential || '';
      }).catch(error => {if (feedback.isConnected) P.localMessage(feedback, '凭据列表加载失败：' + error.message, true);});
    }
    refreshCredentials();

    // ── 隧道承载（2026-12-24）：ssh=平台代配隧道（Linux 真机）；wireguard=客户端自理（Windows 真机）——
    // 平台零真机控制，conf 下发后人工导入，接入成功后从部署面板下载。切换承载只更新局部，不整页 render ──
    const parkedCredentialForTransport = new Map();  // 真机 id -> 切到 wireguard 前选的凭据名（寄存，切回不丢）
    const transportRow = el('div', {class:'real-host-mode-only'});
    const transportSelect = select(
      [['ssh', 'SSH 隧道（平台代配，Linux 真机）'], ['wireguard', 'WireGuard（客户端自理，Windows 真机）']],
      source.transport || 'ssh', value => {
        if (value === 'wireguard') {
          parkedCredentialForTransport.set(source.id, source.credential || '');
          delete source.credential; delete source.ssh_user;
        } else {
          source.ssh_user = source.ssh_user || 'root';
          if (!source.credential && parkedCredentialForTransport.has(source.id)) source.credential = parkedCredentialForTransport.get(source.id);
        }
        source.transport = value;
        credentialRow.hidden = value !== 'ssh';            // 凭据仅 SSH 承载需要
        modeHelp.textContent = modeHelpText();             // 局部更新说明
        changed();
      });
    transportRow.append(field('隧道承载', transportSelect));
    // os 仅装件指引（不改变引擎行为）：Windows 真机配 wireguard 承载 + 人工导入 conf
    const osRow = field('真机系统（装件指引，不改变接入行为）',
      select([['', '未指定'], ['linux', 'Linux'], ['windows-7', 'Windows 7'], ['windows-10', 'Windows 10']],
        source.os || '', value => {value ? (source.os = value) : delete source.os; changed();}));

    // ── 模式相关区：说明文字 + 承载/凭据行。切换模式只更新这一块，不整页 render（避免面板重建/滚动跳顶/焦点丢失）──
    const modeHelpText = () => {
      if ((source.mode || 'tunnel') !== 'tunnel') {
        return '路由模式：内网直连转发，不建隧道（须真机与平台宿主 IP 互通）。无需凭据，但要在真机上加一条回程路由：ip route add <转发网段> via <平台宿主IP>。';
      }
      if ((source.transport || 'ssh') === 'wireguard') {
        return 'WireGuard 承载：平台在宿主侧为该真机建独立 wg 接口/端口；真机侧配置全人工——装 WireGuard 客户端、导入平台下发的 conf 即可，平台不登录真机（零控制）。接入成功后从部署面板下载该真机的 conf。';
      }
      return '隧道模式：经 SSH 隧道接入（走 22 端口，跨公网可用）。需先生成密钥凭据（本面板下方「真机接入设置」），并把公钥装到真机的 root ~/.ssh/authorized_keys。部署时平台自动起隧道并配好真机侧路由。仿真节点访问真机：地址在真机网卡上时用真实地址直达；云主机 EIP 型公网地址不在网卡上，节点侧走隧道对端地址（见接入状态 tunnel_remote）。';
    };
    const modeHelp = el('p', {class:'muted real-host-mode-help'}, modeHelpText());
    const modeSelect = select([['tunnel', '隧道（跨网）'], ['routed', '路由（内网，直连转发）']], source.mode || 'tunnel', value => {
      source.mode = value;
      if (value === 'routed') {
        parkedCredentials.set(source.id, source.credential || '');   // 显式清空也如实寄存，切回不复活旧选择
        delete source.credential; delete source.ssh_user;
      } else if ((source.transport || 'ssh') === 'ssh') {
        source.ssh_user = source.ssh_user || 'root';
        if (!source.credential && parkedCredentials.has(source.id)) source.credential = parkedCredentials.get(source.id);
      }
      modeHelp.textContent = modeHelpText();             // 局部更新说明
      const tunnel = value === 'tunnel';
      transportRow.hidden = !tunnel;
      credentialRow.hidden = !tunnel || (source.transport || 'ssh') !== 'ssh';
      changed();
    });
    const mode = field('接入模式', modeSelect);
    const tunnelNow = (source.mode || 'tunnel') === 'tunnel';
    transportRow.hidden = !tunnelNow;
    credentialRow.hidden = !tunnelNow || (source.transport || 'ssh') !== 'ssh';

    const remove = button('移除真机', () => {
      if (!confirm('从拓扑移除真机“' + source.name + '”？不影响真机本身，仅取消接入声明。')) return;
      definition.real_hosts = realHosts().filter(host => host !== source);
      if (!definition.real_hosts.length) delete definition.real_hosts;
      selected = allNodes()[0]?.id ?? null; changed(); render();
    });
    area.append(el('fieldset', {class:'topology-properties', disabled:!editable()},
      propertyGroup('基本信息', name, address, attach, subnet, access),
      propertyGroup('接入方式', mode, modeHelp, transportRow, credentialRow, osRow)),
      editable() ? el('div', {class:'actions'}, remove, button('真机接入设置', () => showCredentials(refreshCredentials))) : null, feedback);
    if (node.takeover && Object.keys(node.takeover).length) {
      const state = node.takeover;
      const liveText = state.ok ? '已接入'
        : state.taking_over ? '正在接入真机，请稍候刷新…'
        : state.released ? '已停止，真机接入已回收'
        : state.teardown_error ? '宿主资源回收未完成：' + state.teardown_error
        : '接入失败：' + (state.error || state.step || '未知');
      const live = el('p', {class: (state.ok || state.released || state.taking_over) ? 'notice' : 'notice error', role:'status'}, liveText);
      area.append(propertyGroup('接入状态', live));
      if (context?.deployment_id && state.ok) {
        // 实时可达性来自状态端点（后端 ping 真机/隧道对端），比部署时快照更可信
        api('/deployments/' + encodeURIComponent(context.deployment_id) + '/realhosts').then(result => {
          const item = (Array.isArray(result) ? result : result.data || []).find(entry => entry.name === source.name);
          if (!item || !live.isConnected) return;
          // 节点侧配置（网关邻居项/回程路由）的下发结果只在状态端点里：失败要让人看见；早于修复的部署如实提示
          const neighbors = item.node_neighbors || [];
          const failures = neighbors.concat(item.return_routes || []).filter(entry => entry.rc !== 0).length;
          const unreachableHint = (item.mode || source.mode) === 'routed'
            ? '已接入，但当前不可达（请检查宿主与真机互通及真机侧回程路由）'
            : '已接入，但当前不可达（隧道可能断线，会自动重连）';
          let text = item.reachable ? '已接入，真机可达（' + (item.tunnel_remote || item.address) + '）'
                                    : unreachableHint;
          let error = !item.reachable;
          if (item.reachable && failures) {
            text += '；' + failures + ' 条节点侧配置（网关记录/回程路由）下发失败，节点经网关访问真机可能不通';
            error = true;
          } else if (item.reachable && (item.return_routes || []).length && !neighbors.length) {
            text += '；网关记录未固定（该部署早于此修复，重新部署后生效）';
          }
          // 接入前预检的提醒（如隧道对端地址落在宿主直连网段内）：不拦，但要让人看见
          if ((item.warnings || []).length) text += '；提醒：' + item.warnings.join('；');
          if (item.transport === 'wireguard' && item.handshake_age != null) {
            text += '；最后握手 ' + item.handshake_age + ' 秒前';   // 客户端防火墙可能拦 ICMP，握手比 ping 可靠
          }
          live.textContent = text;
          live.className = error ? 'notice error' : 'notice';
          if (item.ok && item.veth_host) {
            // 一键体检(2026-12-30 计划第一阶段项 5):只读探测,把矩阵脚本的角度变成界面按钮
            live.append(' ', button('一键体检', () => realhostCheckupDialog(context, source)));
          }
          if (item.transport === 'wireguard') {
            // conf 含真机客户端私钥材料——下载走后端审计端点留痕，前端只负责落盘
            live.append(' ', button('下载客户端 conf', async () => {
              try {
                const result = await api('/deployments/' + encodeURIComponent(context.deployment_id)
                  + '/realhosts/' + encodeURIComponent(source.name) + '/wireguard-conf');
                const payload = result && result.data ? result.data : result;
                const link = el('a', {href: URL.createObjectURL(new Blob([payload.conf || ''], {type: 'text/plain'})),
                  download: payload.filename || (source.name + '-wireguard.conf')});
                document.body.append(link); link.click(); link.remove();
                URL.revokeObjectURL(link.href);
                P.notice('已下载 ' + (payload.filename || 'conf') + '，在真机的 WireGuard 客户端导入该文件即可接入。');
              } catch (err) {P.notice('conf 下载失败：' + err.message, true);}
            }));
          }
        }).catch(() => {});
      }
    }
  }
  function realhostCheckupDialog(context, source) {
    // 体检单弹窗:打开即 POST 只读体检,分组渲染 ✓/⚠/✗ + 关键值 + 白话建议
    const base = '/deployments/' + encodeURIComponent(context.deployment_id)
      + '/realhosts/' + encodeURIComponent(source.name) + '/checkup';
    const feedback = el('div', {role:'status'});
    const content = el('div', {}, el('p', {class:'muted'}, '正在体检…'));
    const popup = P.modal('真机体检 · ' + source.name, el('div', {},
      el('p', {class:'muted'}, '体检只读，不改动任何配置；真机侧状态通过节点连通性间接反映。'),
      feedback, content), [], () => {});
    const mark = ok => ok === true ? '✓' : ok === false ? '✗' : '⚠';
    api(base, 'POST').then(report => {
      const sections = [];
      for (const g of report.groups || []) {
        sections.push(el('h4', {class:'checkup-title'}, g.label));
        for (const it of g.items || []) {
          sections.push(el('div', {class:'checkup-row' + (it.ok === false ? ' checkup-fail' : '')},
            el('span', {class:'checkup-mark'}, mark(it.ok)),
            el('span', {class:'checkup-label'}, it.label),
            el('span', {class:'muted checkup-value'}, it.value || ''),
            it.hint ? el('div', {class:'muted checkup-hint'}, '建议：' + it.hint) : null));
        }
      }
      const bad = (report.failed || []).length;
      content.replaceChildren(
        el('p', {class: bad ? 'notice error' : 'notice', role:'status'},
          bad ? '总评：发现 ' + bad + ' 项异常（见 ✗ 行）。' : '总评：接入正常。'),
        ...sections);
    }).catch(error => {
      content.replaceChildren();
      P.localMessage(feedback, '体检失败：' + error.message, true);
    });
    return popup;
  }
  function nextRealHostNumber() {
    const existing = realHosts();
    const usedIds = new Set(existing.map(host => String(host.id || '')));
    let n = Math.max(0, ...existing.map(host => {
      const m = /^rh-(\d+)$/.exec(String(host.id || ''));
      return m ? Number(m[1]) : 0;
    })) + 1;
    while (usedIds.has('rh-' + n)) n++;
    return n;
  }
  function addRealHost() {
    if (!editable()) return;
    definition.real_hosts ??= [];
    const n = nextRealHostNumber();
    const id = 'rh-' + n;
    const host = {id, name: '真机 ' + n, attach_node: undefined, address: '', mode: 'tunnel',
      x: 220 + realHosts().length * 40, y: 520};
    // 缺省落点在画布下方，1366×900 下常在可视区外（画布 overflow:clip，滚不进来）——点了「添加真机」却看不到节点。
    // 缺省点不在当前视野里就改放到视野下部居中（按相机换算世界坐标）；渲染后再把窗口滚到能看见它
    const area = app.querySelector('.topology-canvas');
    if (area) {
      const left = -camera.x / camera.scale, top = -camera.y / camera.scale;
      const width = area.clientWidth / camera.scale, height = area.clientHeight / camera.scale;
      if (host.x < left || host.x + 130 > left + width || host.y < top || host.y + 58 > top + height) {
        host.x = Math.round(left + width / 2 - 65);
        host.y = Math.round(top + height - 150);
      }
    }
    definition.real_hosts.push(host);
    selected = realHostViewId(host); selectedLink = null; changed(); render();
    app.querySelector('.topology-canvas .canvas-node.real-host.selected')?.scrollIntoView({block:'nearest', inline:'nearest'});
  }
  async function showCredentials(onChanged = null) {
    const body = el('div'), list = el('div'), feedback = el('div', {role:'status'});
    // 段零：隧道地址池（2026-12-11）——当前值、在用部署、重叠报告；有隧道部署在运行时后端拒绝修改
    const poolView = el('div'), poolEdit = el('div', {class:'form-grid'}), poolBar = el('div', {class:'actions'});
    const poolInput = input('', () => {});
    poolInput.placeholder = '如 10.251.0.0/16';
    poolEdit.append(field('新的隧道地址池', poolInput), button('保存地址池', async () => {
      try {
        const data = await api('/realhosts/settings', 'PUT', {tunnel_pool: poolInput.value.trim()});
        P.notice('隧道地址池已改为 ' + data.tunnel_pool);
        poolEdit.hidden = true; poolBar.hidden = false; renderPool(data);
      } catch (error) {P.localMessage(feedback, error.message, true);}
    }, true));
    poolEdit.hidden = true;
    function renderPool(data) {
      const findings = data.findings || [], inUse = data.in_use || [];
      reservedEntries = data.reserved || reservedEntries;  // 改池后占用清单跟着变（隧道地址池是其中一类）
      P.replace(poolView,
        el('p', {class:'muted'}, '隧道模式的点对点地址从这个池里按 /30 分配，每台真机一个；缺省 ' + data.default + '。宿主与真机所在网络不要与它重叠。'),
        el('p', {}, '当前地址池：', el('b', {}, data.tunnel_pool), data.tunnel_pool === data.default ? el('span', {class:'muted'}, '（缺省值）') : null),
        inUse.length ? el('p', {class:'notice'}, '正在使用（' + inUse.length + ' 个隧道部署）：' + inUse.map(item => '会话 ' + item.core_sid + '（' + item.name + '，' + (item.tunnel_net || '分配中') + '）').join('、') + '。停止这些部署后才能修改。') : null,
        el('div', {role:'status'}, findings.length ? findings.map(finding => el('p', {class: finding.level === 'error' ? 'notice error' : 'notice'}, (finding.level === 'error' ? '需处理：' : '提醒：') + finding.message)) : el('p', {class:'muted'}, '重叠检查：未发现问题。')));
    }
    P.replace(poolBar, button('修改地址池', () => {
      poolEdit.hidden = false; poolBar.hidden = true; poolInput.value = ''; poolInput.focus();
    }));
    api('/realhosts/settings').then(renderPool).catch(error => P.localMessage(feedback, '地址池信息加载失败：' + error.message, true));
    // 段一：只生成密钥对（公钥自己装）
    const name = input('', () => {});
    const address = input('', () => {});
    name.placeholder = '如 rh-kali-01'; address.placeholder = '可选，备注用';
    // 段二：有 root 密码 → 一键装公钥（密码只在请求内使用，不落盘）
    const bName = input('', () => {}), bAddress = input('', () => {}), bUser = input('root', () => {});
    const bPassword = input('', () => {}, 'password');   // 构造即 password 类型，不让明文有渲染窗口
    bPassword.autocomplete = 'new-password';
    bName.placeholder = '如 rh-kali-01'; bAddress.placeholder = '真机 IP 或域名';
    const popup = P.modal('真机接入设置', el('div', {},
      propertyGroup('隧道地址池', poolView, poolBar, poolEdit),
      el('p', {class:'muted'}, '真机走 SSH 密钥接入（隧道无人值守，不能用密码常驻）。两种方式二选一：'),
      propertyGroup('方式 A · 有 root 密码，一键装公钥（推荐）',
        el('p', {class:'muted'}, '填真机地址与 SSH 密码，平台登录一次把公钥装进 authorized_keys。密码只在本次请求内使用，不保存、不进日志。'),
        el('div', {class:'form-grid'}, field('凭据名', bName), field('真机地址', bAddress), field('SSH 用户', bUser), field('SSH 密码', bPassword)),
        el('div', {class:'actions'}, button('装公钥并生成凭据', async () => {
          if (!bName.value.trim() || !bAddress.value.trim() || !bPassword.value) {P.localMessage(feedback, '请填凭据名、真机地址和 SSH 密码。', true); return;}
          try {
            const created = await api('/realhosts/credentials/bootstrap', 'POST', {name:bName.value.trim(), address:bAddress.value.trim(), user:bUser.value.trim() || 'root', password:bPassword.value});
            bPassword.value = '';
            P.localMessage(feedback, '已把公钥装到 ' + created.address + '（' + (created.created ? '新建凭据' : '复用已有凭据') + '「' + created.name + '」），可以直接在真机属性里选它。');
            load(); if (typeof onChanged === 'function') onChanged();
          } catch (error) {bPassword.value = ''; P.localMessage(feedback, error.message, true);}
        }, true))),
      propertyGroup('方式 B · 只生成密钥对',
        el('p', {class:'muted'}, '私钥只存在平台宿主。生成后点「查看公钥」拿安装命令，到真机上以 root 执行一次。'),
        el('div', {class:'form-grid'}, field('凭据名', name), field('真机地址（备注）', address)),
        el('div', {class:'actions'}, button('生成新凭据', async () => {
          // 本地先拦空名（与方式 A 一致）：此前空名直接发请求，靠后端 400 报错，提示慢且不聚焦到输入框
          if (!name.value.trim()) {P.localMessage(feedback, '请填凭据名（如 rh-kali-01）。', true); name.focus(); return;}
          try {
            const created = await api('/realhosts/credentials', 'POST', {name:name.value.trim(), address:address.value.trim()});
            P.localMessage(feedback, '已生成凭据「' + created.name + '」，点「查看公钥」获取安装命令。');
            name.value = ''; address.value = ''; load(); if (typeof onChanged === 'function') onChanged();
          } catch (error) {P.localMessage(feedback, error.message, true);}
        }, true))),
      feedback, list));
    // 凭据批量删除（2026-12-08）：勾选 + 一次确认；被活跃部署引用的凭据删除失败并保留
    const credentialBatch = P.batchDeleter({keyOf:item => item.name, labelOf:item => item.name,
      deleteOne:item => api('/realhosts/credentials/' + encodeURIComponent(item.name), 'DELETE'),
      done:() => { load(); if (typeof onChanged === 'function') onChanged(); },
      hint:'被活跃部署引用的凭据会被拒绝并保留；删除后引用它的真机需重新选择凭据。'});
    async function load() {
      try {
        const result = await api('/realhosts/credentials');
        const items = (Array.isArray(result) ? result : result.data || []);
        const renderRows = () => {
          const rows = items.map(item => {
            const drop = button('删除', async () => {
              if (!confirm('删除凭据“' + item.name + '”？被活跃部署引用时会拒绝。')) return;
              try { await api('/realhosts/credentials/' + encodeURIComponent(item.name), 'DELETE'); P.notice('已删除'); load(); if (typeof onChanged === 'function') onChanged(); }
              catch (error) { P.notice(error.message, true); }
            });
            return [credentialBatch.cell(item, renderRows), item.name, item.address || '—',
              el('div', {class:'actions'}, button('查看公钥', () => showKey(item)), drop)];
          });
          P.replace(list, el('h3', {}, '已登记凭据'),
            credentialBatch.bar(renderRows),
            table([credentialBatch.headCell(items, renderRows), '凭据', '地址', '操作'], rows));
        };
        renderRows();
      } catch (error) {P.localMessage(feedback, error.message, true); }
    }
    function showKey(item) {
      const area = el('div');
      const popup = P.modal('公钥与安装命令', area, [], () => {});
      const box = el('textarea', {readonly:true, rows:3, class:'install-command'}, item.install_command);
      const copy = async () => {
        try {
          if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(item.install_command); }
          else { box.focus(); box.select(); document.execCommand('copy'); }
          P.notice('已复制安装命令。');
        } catch {
          box.focus(); box.select();
          P.notice(document.execCommand?.('copy') ? '已复制安装命令。' : '请手动复制文本框中的命令。', false);
        }
      };
      area.append(el('p', {class:'muted'}, '在真机上以 root 执行下面这条命令，即完成公钥安装：'),
        box, el('div', {class:'actions'}, button('复制安装命令', copy)));
    }
    popup.footer.append(button('关闭', popup.close));
    load();
  }
  function nativeEditor(area, node) {
    const wlan = definition.wlans.includes(node);
    if (wlan) {
      const fields = [['range','无线范围 m'],['bandwidth','无线带宽 bps'],['delay','无线时延 µs'],['jitter','无线抖动 µs'],['error','无线错误率 %']]
        .map(([key, label]) => field(label, input(node[key], value => {node[key] = value; changed();}, 'number')));
      area.append(propertyGroup('无线设置', fields));
    } else if (node.firewall) {
      // 防火墙节点:型号与服务是构件固定形态(路由器 + IPForward),序列验证也不适用——面板只留防火墙相关项,这里不渲染任何原生节点配置
    } else if (['default','router','host','PC'].includes(node.type || 'default')) {
      const model = field('节点型号', select([['bare','裸节点（服务完全按下方选择）'],['PC','PC'],['host','主机'],['router','路由器'],['mdr','无线多播路由器']], node.model || 'bare', value => {
        node.model = value; const defaults = data.native_models[value] || [];
        const available = new Set(nativeCatalog.map(item => item.name));
        node.services = defaults.filter(name => available.has(name));
        node.service_configs = Object.fromEntries(Object.entries(node.service_configs || {}).filter(([name]) => node.services.includes(name)));
        node.external_service_files = Object.fromEntries(Object.entries(node.external_service_files || {}).filter(([name]) => node.services.includes(name)));
        const missing = defaults.filter(name => !available.has(name));
        changed(); render();
        if (missing.length) P.notice('当前环境未提供这些型号默认服务：' + missing.join('、') + '。已跳过，请检查下方启用项。', true);
      }));
      area.append(propertyGroup('原生节点设置', model));
      const services = propertyGroup('CORE 原生服务',
        editable() ? el('p', {class:'muted'}, '需关闭全部服务时请选择“裸节点”型号。') : null,
        NativeServices.editor({catalog:nativeCatalog, names:node.services || [], configs:node.service_configs,
          external:node.external_service_files, editable:editable(), previewContext:() => nativePreviewContext(node,node.model),
          changed:(names, configs) => {
            node.services = names;
            node.service_configs = Object.fromEntries(Object.entries(configs).filter(([,value]) => value));
            if (node.external_service_files) node.external_service_files = Object.fromEntries(
              Object.entries(node.external_service_files).filter(([name]) => names.includes(name)));
            changed();
          }}));
      (editable() ? area : area.parentElement).append(services);
    } else area.append(propertyGroup('节点类型', el('p', {}, nodeKind(node))));
  }
  function nativePreviewContext(node, model) {
    const peerTypes = Object.fromEntries(allNodes().filter(peer => ['switch','hub','wlan'].includes(peer.type))
      .map(peer => [peer.id, peer.type]));
    return {node_id:node.id, model:model || 'bare', links:definition.links, peer_types:peerTypes};
  }
  async function nodeEditor(area){const token=optionsToken,node=allNodes().find(n=>n.id===selected);if(!node)return;if(!node.instance){nativeEditor(area,node);return;}
    const result=await api('/instances/'+encodeURIComponent(node.instance)+'/service-options?version='+node.instance_version);if(token!==optionsToken||!area.isConnected)return;
    const templatePicker=select(templates.map(t=>[t.name,t.name+' · '+(t.runtime_type==='docker'?'Docker':'原生')]),node.instance,async value=>{try{const template=templates.find(t=>t.name===value);node.instance=value;node.instance_version=template.version;for(const key of ['service_overrides','service_configs','external_service_files','services','image','image_ref','target_name','target_version','effective_services','service_selection','model','type'])delete node[key];changed();render();}catch(error){P.notice(error.message,true);}});
    const templateFields = el('div', {}, field('节点模板', templatePicker),
      el('p', {class:'muted'}, '固定修订 ' + node.instance_version + '；模板更新不会自动改变此节点。'));
    area.append(propertyGroup('模板配置', templateFields));
    const latest=templates.find(t=>t.name===node.instance);if(latest?.version>node.instance_version)templateFields.append(button('查看并采用模板新修订',async()=>{const newer=await api('/instances/'+encodeURIComponent(node.instance)+'/service-options?version='+latest.version);const comparison=el('section',{class:'surface'},el('h3',{},'模板更新差异'),P.fields({原默认服务:result.template.services,新默认服务:newer.template.services,节点覆盖将被清除:node.service_overrides!==undefined||node.service_configs!==undefined}),button('取消',()=>comparison.remove()),button('采用新默认',()=>{node.instance_version=latest.version;for(const key of ['service_overrides','service_configs','external_service_files','services','image','image_ref','target_name','target_version','effective_services','service_selection','model','type'])delete node[key];changed();render();},true));templateFields.append(comparison);}));
    if (result.catalog?.origin === 'core') {nativeTemplateEditor(area, node, result); return;}
    if(!result.catalog){area.append(el('p',{class:'notice'},'旧模板按原有实现执行。迁移服务清单并保存新模板后可配置节点覆盖。'));return;}
    let chosen=P.clone(node.service_overrides??result.selection),custom=node.service_overrides!==undefined&&node.service_overrides!==null;const serviceArea=el('div'),checks=message();
    async function validate(){try{const validated=await api('/image-services/node/validate','POST',{services:result.catalog.services,selection:chosen});if(token!==optionsToken||!area.isConnected)return;P.localMessage(checks,[...(validated.errors||[]),...(validated.warnings||[]),...(validated.errors?.length?[]:['启动顺序：'+validated.order.map(id=>result.catalog.services.find(s=>s.id===id)?.name).join(' → ')])].join('；'),!!validated.errors?.length);}catch(error){if(token===optionsToken&&area.isConnected)P.localMessage(checks,error.message,true);}}
    function update(){node.service_overrides=P.clone(chosen);delete node.services;delete node.effective_services;delete node.service_selection;changed();validate();}
    // 漏洞标注标签（纯声明元数据, 平台不验证）：选靶标模式时一眼区分漏洞态/基线态
    const vulnTag=mode=>{if(!mode)return '';if(mode.vulnerable===true)return ' ['+(mode.cve||[]).join(' ')+']';if(mode.vulnerable===false)return ' [无漏洞]';return '';};
    function renderServices(){serviceArea.replaceChildren(table(['启用','服务','有效模式','来源'],result.catalog.services.map(service=>{const mode=select([['','请选择模式'],...service.modes.map(m=>[m.id,m.name+vulnTag(m)])],chosen[service.id]||'',value=>{chosen[service.id]=value||'__choose__';update();});mode.disabled=!custom||!chosen[service.id];const enabled=checkbox(!!chosen[service.id],value=>{chosen[service.id]=value?(service.modes.find(m=>m.default)?.id||'__choose__'):null;update();renderServices();});enabled.querySelector('input').disabled=!custom;return [enabled,service.name,mode,custom?'此节点覆盖':'模板默认'];})));}
    const source = field('配置来源', select([['inherit','使用模板默认'],['custom','自定义此节点']], custom ? 'custom' : 'inherit', value => {
      custom = value === 'custom'; chosen = P.clone(result.selection);
      if (custom) node.service_overrides = P.clone(chosen); else delete node.service_overrides;
      delete node.services; changed(); renderServices(); validate();
    }));
    const restore = button('恢复模板默认', () => {delete node.service_overrides;delete node.services;changed();render();});
    area.append(propertyGroup('服务与启动模式', source, restore, serviceArea, checks));
    renderServices(); if (view !== 'edit') area.disabled = true; else validate();
  }
  function nativeTemplateEditor(area, node, result) {
    const writable = editable();
    const templateNames = Object.keys(result.selection);
    const selection = node.service_overrides ?? result.selection;
    const inherited = result.template.service_configs || {};
    const names = !writable && node.services ? node.services :
      Object.keys(selection).filter(name => selection[name]);
    const configs = writable ? {...inherited,...node.service_configs} : node.service_configs || {};
    const editor = NativeServices.editor({catalog:nativeCatalog, names, configs, inherited, external:node.external_service_files,
      editable:writable, previewContext:() => nativePreviewContext(node,result.template.model),
      changed:(next, values, service) => {
        if (next.length === templateNames.length && next.every(name => templateNames.includes(name))) delete node.service_overrides;
        else node.service_overrides = Object.fromEntries(next.map(name => [name,'native']));
        delete node.services;
        const own = {...node.service_configs};
        if (service && next.includes(service) && Object.hasOwn(values,service)) own[service] = values[service];
        node.service_configs = Object.fromEntries(Object.entries(own).filter(([name]) => next.includes(name)));
        if (node.external_service_files) node.external_service_files = Object.fromEntries(
          Object.entries(node.external_service_files).filter(([name]) => next.includes(name)));
        changed();
      }});
    const restore = writable ? button('恢复模板默认', () => {
      delete node.service_overrides; delete node.service_configs; delete node.services;
      changed(); render();
    }) : null;
    (writable ? area : area.parentElement).append(propertyGroup('CORE 原生服务', restore, editor));
  }
  function linkInspector(area, link) {
    const form = el('fieldset', {class:'topology-properties', disabled:!editable()});
    for (const [key, label, endpoint] of [['iface1','端点 A','node1_id'],['iface2','端点 B','node2_id']]) {
      const name = nodeName(link[endpoint]);
      // Rendering imported data must not introduce empty overrides or erase automatic IP assignment.
      const legacy = property => link[key]?.[property] ?? link[key + '_' + property];
      function write(property, value) {
        link[key] ??= {}; link[key][property] = value;
        delete link[key + '_' + property]; changed();
      }
      const ip4 = input(legacy('ip4') || '', value => write('ip4', value.trim() || null));
      ip4.placeholder = '留空使用自动分配';
      const fields = [field('IPv4 · ' + name, ip4),
        field('IPv4 掩码位 · ' + name, input(legacy('ip4_mask') ?? 24, value => write('ip4_mask', Number(value)), 'number')),
        field('IPv6 · ' + name, input(link[key]?.ip6 || '', value => write('ip6', value.trim() || null))),
        field('IPv6 掩码位 · ' + name, input(link[key]?.ip6_mask ?? 64, value => write('ip6_mask', Number(value)), 'number'))];
      const extra = el('details', {}, el('summary', {}, '接口高级参数'));
      for (const [property, label, type] of [['id','接口 ID','number'],['name','接口名称','text'],['mac','MAC 地址','text'],['mtu','MTU（留空自动）','number']]) {
        extra.append(field(label + ' · ' + name, input(property === 'mtu' && !link[key]?.mtu ? '' : link[key]?.[property] ?? '', value => write(property, value === '' ? null : type === 'number' ? Number(value) : value), type)));
      }
      form.append(propertyGroup(label + ' · ' + name, fields, extra));
    }
    const parameters = [];
    const advanced = el('details', {}, el('summary', {}, '更多链路参数'));
    for (const [key, label] of [['delay','时延 µs'],['bandwidth','带宽 bps'],['loss','丢包率 %'],['jitter','抖动 µs'],['dup','重复率 %'],['buffer','缓冲队列'],['burst','突发大小']]) {
      const control = field(label, input(link.options?.[key] ?? link[key] ?? 0, value => {
        link.options ??= {}; link.options[key] = Number(value); delete link[key]; changed();
      }, 'number'));
      if (key === 'delay' || key === 'bandwidth') parameters.push(control); else advanced.append(control);
    }
    form.append(propertyGroup('链路参数', parameters, advanced)); area.append(form);
    const probes = (definition.network_activity?.probes || []).filter(probe => NetworkActivity.sameLink(probe.link,link));
    if (probes.length) area.append(propertyGroup('Snort 监测点', probes.map(probe => el('p',{},probe.name + ' · ' + nodeName(probe.node_id)))));
    if (editable()) area.append(el('div', {class:'topology-property-actions actions'},
      button('监测此链路', () => editNetwork('probes',[link.node1_id,link.node2_id])),
      button('删除链路', () => {
        if (!removeNetworkReferences(flow => NetworkActivity.sameLink(flow.target_link,link), probe => NetworkActivity.sameLink(probe.link,link))) return;
        definition.links.splice(selectedLink, 1); selectedLink = null; changed(); render();
      })));
  }
  function auxiliaryTables() {
    const nodes = table(['节点','类型','模板','操作'], allNodes().map(node => [node.name, nodeKind(node), node.instance || '无需模板',
      button('选择节点', () => {selected = node.id; selectedLink = null; render();})]));
    const links = table(['端点 A','端点 B','操作'], definition.links.map((link, index) => [nodeName(link.node1_id), nodeName(link.node2_id),
      button('选择链路', () => {selectedLink = index; selected = null; render();})]));
    return el('section', {class:'topology-panel topology-auxiliary'}, panelHeader('节点与链路表'),
      el('div', {class:'topology-panel-body topology-properties'}, propertyGroup('节点', nodes), propertyGroup('链路', links)));
  }
  function runTable(runs, onDeleted = null) {
    return table(['拓扑','运行时间','状态','操作'], runs.map(summary => {
      const run = data.deployments.find(item => item.deployment_id === summary.deployment_id && item.live) || summary;
      const session = run.live && data.sessions.find(s => s.id === run.core_sid && s.drill_id === run.drill_id);
      const actions = el('div', {class:'actions'}, button('查看本次配置', () => openHistory(run)),
        button('删除历史', async () => {
          if (!confirm('删除该条历史记录？活跃部署会被拒绝。')) return;
          try {
            await api('/deployments/' + encodeURIComponent(run.deployment_id), 'DELETE');
            await refresh(false);
            if (typeof onDeleted === 'function') await onDeleted();
            else render();
            P.notice('已删除该条运行历史。');
          } catch (error) { P.notice(error.message, true); }
        }));
      if (session) actions.append(button('查看会话', () => openSession(session, run)));
      if (run.has_network_activity)
        actions.append(button('网络任务与告警', () => NetworkActivity.show(run.deployment_id)));
      return [runName(run), stamp(run.created_at),
        el('div', {}, run.current_status || (data.runtime_error ? '状态待确认' : '历史记录'),
          el('small', {class:'muted'}, session ? '会话 ' + session.id : '最后记录：' + (historyNames[run.status] || run.status)),
          run.error ? el('p', {class:'notice error'}, run.error.length > 180 ? run.error.slice(0,180) + '…' : run.error) : null,
          run.diagnostics?.length || run.error?.length > 180 ? el('details', {}, el('summary', {}, '启动诊断'), el('pre', {class:'topology-diagnostics'}, (run.diagnostics || [run.error]).join('\n'))) : null), actions];
    }));
  }
  async function sessionAction(action) {
    const session = contextSession();
    if (!session) throw Error('会话已结束或被替换，请刷新状态。');
    return api('/topology-workspace/sessions/' + session.id + '/' + action, 'POST', {identity:session.identity});
  }
  async function checkedRuntime(expected, states = [4]) {
    const fresh = await api('/topology-workspace?summary=true');
    const session = fresh.sessions.find(s => s.id === expected.sid && s.identity === expected.identity);
    if (!session) throw Error('会话已结束或被替换，请刷新状态。');
    if (!states.includes(session.state)) throw Error('会话状态已变化，请刷新后操作。');
    data = fresh;
    return session;
  }
  function nodeOperations(node, session) {
    const expected = {sid:session.id, identity:session.identity};
    const terminalUrl = '/static/term.html?' + new URLSearchParams({sid:session.id,nid:node.id,name:node.name,identity:session.identity});
    const terminal = el('a', {href:terminalUrl,target:'_blank',rel:'noopener',class:'btn'}, '终端');
    return propertyGroup('节点操作',
      el('div', {class:'actions'}, terminal, button('执行命令', () => commandDialog(node, expected))));
  }
  function commandDialog(node, expected) {
    const output = el('pre', {class:'node-command-output','aria-live':'polite'}), message = el('div', {role:'status'});
    const command = input('', () => {}); command.placeholder = '输入节点内执行的命令';
    const modal = P.modal(node.name + ' · 执行命令', el('div', {}, field('节点命令', command), message, output));
    const execute = button('执行', async () => {
      const text = command.value.trim(); if (!text) {P.localMessage(message,'请先输入命令',true); return;}
      try {
        await checkedRuntime(expected);
        const actual = await api('/topology-workspace/sessions/' + expected.sid + '?identity=' + encodeURIComponent(expected.identity));
        if (!actual.nodes.some(n => n.id === node.id)) throw Error('节点已不存在，请刷新拓扑。');
        P.localMessage(message, '正在执行…');
        const result = await api('/api/sessions/' + expected.sid + '/nodes/' + node.id + '/command', 'POST', {command:text,wait:true,shell:true});
        output.textContent = '$ ' + text + '\n' + (result.output || '') + '\n退出码：' + result.return_code;
        P.localMessage(message, result.return_code === 0 ? '执行完成' : '命令返回非零退出码', result.return_code !== 0);
      } catch (error) {P.localMessage(message,error.message,true);}
    }, true);
    command.addEventListener('keydown', event => {if(event.key === 'Enter'){event.preventDefault();execute.click();}});
    modal.footer.append(execute); command.focus();
  }
  // ── 环境就绪度预检（A1）：POST /precheck。检查项全部来自声明（服务 validate + 清单端口），
  //    平台不窥探镜像内容，也不回答漏洞是否可利用。入口原在 index.html 画布工具条，11-18 画布
  //    迁入本页时遗漏，12-10 恢复到本动作栏（后端接口与审计一直都在）。
  async function precheckDialog() {
    const session = contextSession();
    if (!session) throw Error('会话已结束或被替换，请刷新状态。');
    P.notice('正在预检：容器存活 / 声明服务校验 / 清单端口，刚启动的服务会等待其就绪…');
    const result = await api('/precheck?session_id=' + session.id, 'POST', {});
    P.notice(result.verdict === 'READY' ? '环境预检完成：环境与声明一致。' : '环境预检完成：存在未就绪项，请查看结果。', result.verdict !== 'READY');
    P.modal('环境就绪度预检 · 会话 ' + session.id, precheckReport(result));
  }
  function precheckReport(result) {
    const ready = result.verdict === 'READY';
    const serviceLabels = {ok:'通过', missing:'未通过', 'no-validate':'无校验命令', unknown:'未注册', error:'执行出错'};
    const serviceTone = value => value === 'ok' ? 'ok' : value === 'no-validate' ? 'warn' : 'fail';
    const portTone = value => value === 'open' ? 'ok' : 'fail';
    const rows = (result.nodes || []).map(node => {
      const services = node.services?.length ? node.services.map(service => el('div', {class:'precheck-item'},
        el('span', {class:'tag ' + serviceTone(service.result), title:'result=' + service.result}, serviceLabels[service.result] || service.result),
        ' ' + service.name,
        service.validate?.length ? el('span', {class:'mono muted'}, ' ' + service.validate.join(' && ')) : null)) : el('span', {class:'muted'}, '无服务声明');
      const ports = node.ports?.length ? node.ports.map(port => el('span', {class:'tag ' + portTone(port.result), title:port.port + ' ' + port.result},
        port.port + (port.result === 'open' ? ' 开放' : ' 未开放'))) : el('span', {class:'muted'}, '—');
      return [
        el('div', {}, node.name, el('span', {class:'muted'}, ' #' + node.node_id)),
        node.runtime === 'docker' ? 'Docker 节点' : '原生节点',
        node.runtime === 'docker' ? (node.container || '未运行') : '—',
        services, el('div', {class:'precheck-item'}, ports),
        el('div', {class:'muted'}, (node.notes || []).join('；') || '—'),
      ];
    });
    return el('div', {},
      el('p', {class:'notice ' + (ready ? 'ok' : 'error'), role:'status'},
        ready ? 'READY：各节点的存活、声明服务与清单端口均与声明一致。'
              : 'NOT_READY：存在未就绪项（未通过的校验、未开放的端口或未运行的容器）。'),
      table(['节点', '类型', '容器', '声明服务（校验命令）', '清单端口', '备注'], rows),
      el('p', {class:'muted'}, '预检只核对"环境与声明是否一致"，不代表拓扑联通，也不判断漏洞是否可利用；联通性请执行「检查联通」。'));
  }
  async function resume() {
    const expected = {...context};
    if (!confirm('按当前会话配置再次运行？不会自动采用模板的新修订，也不会创建新的 CORE 会话。')) return;
    await checkedRuntime(expected, [1]);
    const result = await api('/api/sessions/' + expected.sid + '/start', 'POST', {});
    if (!result.result) {
      P.modal('运行诊断', el('pre', {class:'topology-diagnostics'}, (result.exceptions || ['启动未完成']).join('\n')));
      throw Error('启动未完成，请查看运行诊断。');
    }
    await refresh(false);
    const session = data.sessions.find(s => s.id === expected.sid && s.identity === expected.identity);
    if (!session) throw Error('会话身份已变化，请刷新状态。');
    await openSession(session, associated(session)); P.notice('已恢复运行。');
  }
  function validateLocal() {
    if (!definition.name?.trim()) throw Error('请填写拓扑名称');
    if (definition.format === 'core-xml') return;
    for (const node of allNodes()) {
      if (!node.name?.trim()) throw Error('请填写节点 #' + node.id + ' 的名称');
      if (!node.instance && ['PC','host','router','mdr'].includes(node.model) && !node.services?.length) {
        throw Error(node.name + ' 未选择服务。关闭全部原生服务时，请将节点型号改为“裸节点”。');
      }
    }
  }
  async function save() {
    if (!editable()) throw Error('请先打开可编辑配置');
    validateLocal();
    const record = !current && context?.capture ?
      await api('/topology-workspace/sessions/' + context.sid + '/capture', 'POST', {identity:context.identity, definition}) :
      await api(current ? '/topologies/' + current.topology_id : '/topologies', current ? 'PUT' : 'POST', {definition, revision:current?.revision});
    current = record; definition = normalize(record.definition); dirty = false;
    // 后端的同网段提醒（非阻断）：撞上别的想定、在跑的会话或宿主自己的网络时提前说一声
    const warnings = record.warnings || [];
    P.notice('拓扑已保存。' + (warnings.length ? '提醒：' + warnings.join('；') : ''));
    loadReserved();  // 刚存的想定从此也是"别的想定"：新建下一个想定时画布缺省要避开它的接入网段
    await refresh(); return record;
  }
  async function start() {
    if (!editable()) return;
    validateLocal();
    const active = current && data.deployments.filter(run => topologyRef(run) === current.topology_id && run.live).length;
    const warnings = definition.format === 'core-xml' ? [] : TopologyAddressing.warnings(definition.links, addressNodes());
    const addressNotice = warnings.length ? '\nIPv4 检查\n' + warnings.slice(0, 8).join('\n') +
      (warnings.length > 8 ? '\n另有 ' + (warnings.length - 8) + ' 项。' : '') + '\n仍要启动？' : '';
    // 接入网段已被别的会话占着时，启动会被拒：确认框里先说（保存后的提示会被"拓扑已启动"盖掉）
    const taken = definition.format === 'core-xml' ? [] : accessNotes().filter(item => item.entry);
    const accessNotice = taken.length ? '\n接入网段提醒\n' + taken.map(accessText).join('\n') + '\n仍要启动？' : '';
    const source = definition.nodes?.find(node => node.validation_source);
    const target = definition.nodes?.find(node => node.validation_http_port);
    const validationNotice = source && target ? '序列验证由 ' + source.name + ' 执行，目标为 ' +
      target.name + ' 的 HTTP 端口 ' + target.validation_http_port + '。\n' : '';
    if (!confirm('启动“' + definition.name + '”？\n' + allNodes().length + ' 个节点，' + (definition.links?.length || 0) + ' 条链路。\n' +
      (dirty || !current ? '当前修改会先保存。\n' : '') + (active ? '此拓扑已有 ' + active + ' 个活动会话。\n' : '') +
      validationNotice + '将创建新的 CORE 会话，已有运行不变。' + addressNotice + accessNotice)) return;
    if (dirty || !current) await save();
    try {
      const run = await api('/topologies/' + current.topology_id + '/deploy', 'POST', {revision:current.revision, start:true});
      await refresh(false);
      const session = data.sessions.find(s => s.id === run.core_sid && s.drill_id === run.drill_id);
      if (!session) {render(); throw Error('已提交启动，但会话状态尚未确认，请刷新状态。');}
      // This is a deliberate transition after saving, so no unsaved-change prompt is needed.
      await openSession(session, run); P.notice('拓扑已启动，当前显示会话 ' + run.core_sid + ' 的实际配置。');
    } catch (error) {await refresh(); throw error;}
  }
  function importFile() {
    const control = el('input', {type:'file', accept:'.json,.xml', onchange:async event => {
      try {
        const file = event.target.files[0]; if (!file) return;
        const text = await file.text();
        let def = file.name.toLowerCase().endsWith('.xml') ? {schema_version:2, format:'core-xml', name:file.name.replace(/\.xml$/i, ''), xml_text:text} : JSON.parse(text);
        def = def?.definition || def;
        if (!def || typeof def !== 'object' || Array.isArray(def) || (def.format !== 'core-xml' && !Array.isArray(def.nodes))) throw Error('文件中没有有效的拓扑节点列表');
        const preview = await api('/topologies/import-check', 'POST', {definition:def});
        if (!discard()) return;
        if (preview.same_name) {
          let suffix = 1;
          const used = new Set(data.topologies.map(record => record.name));
          let name;
          do {name = def.name + '（副本' + (suffix === 1 ? '' : ' ' + suffix) + '）'; suffix++;} while (used.has(name));
          if (!confirm('已有同名拓扑，是否以“' + name + '”导入为新拓扑？')) return;
          def.name = name;
        }
        const taken = preview.warnings || [];  // 接入网段撞上别的想定/会话/宿主网络：导入时一并提醒
        opening++; setDefinition(def); changed();
        P.notice('本机引用检查通过。检查节点和链路后保存。' + (taken.length ? '提醒：' + taken.join('；') : ''));
      } catch (error) {P.notice(error.message, true);}
    }}); control.click();
  }
  function exportFile() {
    if (!definition) return;
    const xml = definition.format === 'core-xml';
    P.download(new Blob([xml ? definition.xml_text : JSON.stringify(definition, null, 2)], {type:xml ? 'application/xml' : 'application/json'}),
      (current?.name || definition.name || 'topology') + (xml ? '.xml' : '.json'));
  }
  P.guardNavigation(() => dirty, '放弃当前尚未保存的拓扑修改？');
  window.addEventListener('keydown', event => {if (event.key === 'Escape' && connect) {connect = false; firstEndpoint = null; render();}});
  async function load() {
    loadReserved();  // 接入网段占用清单：不参与首屏等待，晚到也只是头几条链路按缺省分配
    const results = await Promise.allSettled([api('/topology-workspace?summary=true'), api('/instances'), NativeServices.readCatalog()]);
    if (results[0].status === 'rejected') throw results[0].reason;
    data = results[0].value;
    templates = results[1].status === 'fulfilled' ? results[1].value : [];
    nativeCatalog = results[2].status === 'fulfilled' ? results[2].value : [];
    const requested = new URLSearchParams(location.search);
    const deployment = requested.get('deployment');
    if (deployment) {
      const live = data.deployments.find(run => run.deployment_id === deployment && run.live);
      const session = live && data.sessions.find(item => item.id === live.core_sid && item.drill_id === live.drill_id);
      try {
        if (session?.identity) await openSession(session, live);
        else await openHistory({deployment_id:deployment});
      } catch (error) {
        render();
        P.notice(error.message, true);
        return;
      }
    } else {
      const session = data.sessions.find(item => item.id === Number(requested.get('session')));
      if (session?.identity) await openSession(session, associated(session)); else render();
    }
    if (results[1].status === 'rejected' || results[2].status === 'rejected') P.notice('部分节点库暂不可用，已保存的拓扑仍可查看，请稍后刷新页面。', true);
  }
  load().catch(error => P.notice(error.message, true));
})();
