/* mock-DOM 测试：static/audit.html 动作与会话下拉中文映射。
   覆盖：
   ① 页面脚本加载与初始化零运行时错
   ② 动作下拉分组渲染 + value 保留后端英文编码 + 后端字面量动作全覆盖校验
   ③ 会话下拉走 /drills?display_names=true，中文状态映射与重复名去重
   ④ 审计表格动作列中文展示（title 保留原码）、未知动作平滑回退、空输出命令保留显示
   ⑤ 筛选请求保持英文 action 与 drill_id 传参 */
import {readdirSync, readFileSync} from 'fs';
import {join} from 'path';
import assert from 'assert';

const ROOT = '/opt/core-http-bridge';
const html = readFileSync(join(ROOT, 'static/audit.html'), 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
assert.ok(scripts.length >= 2, 'audit.html 应包含内联主脚本');
const mainScript = scripts[scripts.length - 1];

// 1. 构造轻量 mock DOM 与 fetch
const els = {
  actionSel: {value: '', innerHTML: ''},
  drillSel: {value: '', innerHTML: ''},
  limitSel: {value: '100'},
  total: {textContent: ''},
  audList: {innerHTML: ''},
};
const fetches = [];
const mockFetch = async url => {
  fetches.push(url);
  if (url.startsWith('/drills')) {
    return {
      json: async () => ({
        data: [
          {drill_id: 'd-20261214-aaa', core_sid: 1, display_name: '新拓扑', created_at: '2026-12-14 15:58:57', status: 'active'},
          {drill_id: 'd-20261214-bbb', core_sid: 2, display_name: '会话 2', created_at: '2026-12-14 09:05:00', status: 'closed'},
          {drill_id: 'd-20261213-ccc', core_sid: 3, display_name: null, created_at: '2026-12-13 18:00:00', status: 'interrupted'},
          {drill_id: 'd-20261213-ddd', core_sid: 1, display_name: '演练B', created_at: '2026-12-13 17:00:00', status: 'superseded'},
        ],
      }),
    };
  }
  return {
    json: async () => ({
      data: {
        total: 3,
        entries: [
          {ts: '2026-12-14 15:59:00', action: 'term.node', target: 'node1', session_id: 1, ok: true, detail: {input: 'touch /tmp/a', output: ''}},
          {ts: '2026-12-14 15:58:58', action: 'realhost.takeover', target: 'rh1', session_id: 1, ok: false, detail: {step: 'preflight'}},
          {ts: '2026-12-14 15:50:00', action: 'custom.future', target: 'x', session_id: null, detail: {}},
        ],
      },
    }),
  };
};

const doc = {
  getElementById: id => els[id] || null,
  querySelector: () => null,
  createElement: () => {
    let text = '';
    return {
      set textContent(v) {
        text = String(v)
          .replace(/&/g, '&amp;')
          .replace(/</g, '&lt;')
          .replace(/>/g, '&gt;')
          .replace(/"/g, '&quot;');
      },
      get innerHTML() { return text; },
    };
  },
};
const win = {};
win.self = win;
win.top = win;
const Platform = {describe: v => String(v)};

const run = new Function(
  'window', 'document', 'fetch', 'Platform', 'console',
  mainScript + '\nreturn {ACTION_LABELS, DRILL_STATUS_LABELS, loadAudit, loadDrills, formatDrillLabel};',
);
const api = run(win, doc, mockFetch, Platform, console);

// 等待初始化的两个 async 任务完成
await new Promise(r => setTimeout(r, 20));

// 2. 动作下拉分组 + value 保持英文码
assert.ok(els.actionSel.innerHTML.includes('<optgroup label="运行与节点">'), '缺少运行与节点分组');
assert.ok(els.actionSel.innerHTML.includes('<optgroup label="真机接入">'), '缺少真机接入分组');
assert.ok(els.actionSel.innerHTML.includes('<option value="term.node">节点终端命令</option>'), 'term.node 选项应保留英文 value 与中文展示');
assert.ok(els.actionSel.innerHTML.includes('<option value="realhost.takeover">真机接管</option>'), 'realhost.takeover 选项缺失');

// 3. 后端代码中的所有审计动作字面量都必须在 ACTION_LABELS 中有映射
const codeActions = new Set();
for (const name of readdirSync(ROOT)) {
  if (!name.endsWith('.py')) continue;
  const src = readFileSync(join(ROOT, name), 'utf8');
  for (const m of src.matchAll(/(?:_audit|write_audit)\(\s*['"]([a-z0-9._-]+)['"]/g)) {
    codeActions.add(m[1]);
  }
}
const unmapped = [...codeActions].filter(a => !api.ACTION_LABELS[a]).sort();
assert.deepStrictEqual(unmapped, [], '后端审计动作存在未映射中文项: ' + unmapped.join(', '));

// 4. 会话下拉走 display_names=true，中文状态 + 重复标题去重
assert.ok(fetches.includes('/drills?display_names=true'), '会话列表应请求 /drills?display_names=true');
assert.ok(
  els.drillSel.innerHTML.includes('<option value="d-20261214-aaa" title="d-20261214-aaa">会话 1 · 新拓扑 · 12-14 15:58（运行中）</option>'),
  'active 会话格式不对: ' + els.drillSel.innerHTML,
);
assert.ok(
  els.drillSel.innerHTML.includes('<option value="d-20261214-bbb" title="d-20261214-bbb">会话 2 · 12-14 09:05（已关闭）</option>'),
  'display_name 与 会话 N 重复时应去重: ' + els.drillSel.innerHTML,
);
assert.ok(
  els.drillSel.innerHTML.includes('<option value="d-20261213-ccc" title="d-20261213-ccc">会话 3 · 12-13 18:00（已中断）</option>'),
  '无 display_name 且 interrupted 时格式不对: ' + els.drillSel.innerHTML,
);
assert.ok(
  els.drillSel.innerHTML.includes('<option value="d-20261213-ddd" title="d-20261213-ddd">会话 1 · 演练B · 12-13 17:00（已替换）</option>'),
  'superseded 会话格式不对: ' + els.drillSel.innerHTML,
);

// 5. 表格动作列中文展示 + title 保留英文码 + 空输出命令仍显示 + 未知动作回退
assert.ok(
  els.audList.innerHTML.includes('<td title="term.node">节点终端命令 <span class="tag ok">会话1</span></td>'),
  '表格动作列未显示中文与会话标签: ' + els.audList.innerHTML,
);
assert.ok(
  els.audList.innerHTML.includes('$ touch /tmp/a</div>'),
  '零输出命令仍应展示命令行',
);
assert.ok(
  els.audList.innerHTML.includes('<td title="realhost.takeover">真机接管 <span class="tag ok">会话1</span></td>'),
  '真机接管中文渲染不对',
);
assert.ok(
  els.audList.innerHTML.includes('<td title="custom.future">custom.future</td>'),
  '未知动作应平滑回退显示原码',
);

// 6. 筛选传参保持英文码
els.actionSel.value = 'realhost.takeover';
els.drillSel.value = 'd-20261214-aaa';
await api.loadAudit();
assert.strictEqual(
  fetches[fetches.length - 1],
  '/audit?limit=100&action=realhost.takeover&drill_id=d-20261214-aaa',
  '筛选参数应保持英文动作码与 drill_id',
);

console.log(`PASS test_audit_dom (${Object.keys(api.ACTION_LABELS).length} actions, ${codeActions.size} backend literals covered)`);
