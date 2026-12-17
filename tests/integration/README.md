# 真实功能验收

使用专用 CORE daemon、Bridge 端口及数据/服务/临时目录。禁止指向生产 8080。所有请求以 run_id / case_id / request_id 独立留证；测试仅清理本次创建的会话、容器及镜像 tag。

用户会重启 WSL。维护依赖和完整验收工件使用 `~/.local/share/core-http-bridge/`；通过 `scripts/dev-tools.py` 设置固定路径，详细说明见 `docs/platform/WSL持久化与维护.md`。已标记 `ARCHIVED` 的目录只供追溯，不能再次启动旧环境。

`real_acceptance.py --url http://127.0.0.1:18080 --run-dir <目录>` 读取 `<目录>/context.json` 的 fixture 与控制器参数，执行一次真实 API/CORE/Docker/WebSocket/SSE 验收。它不会替换产品函数。浏览器使用 `tests/e2e/real_browser.cjs`，需要 Playwright 与 Chromium，可通过 `PLAYWRIGHT_MODULE` 指向已安装包。请在一个验收批次中各运行一次；失败先保留证据并分析，不自动循环重跑。

context 的 fixture 必须包含合法 Docker 归档、服务定义及模板；不将大镜像、浏览器或依赖目录提交到仓库。EMANE 不可用时明确标记 BLOCKED。控制器仅绑定本机并使用随机令牌，提供专用环境的 daemon/Bridge 重启和退出能力。

准备示例（镜像需包含 bash、httpd；Redis 矩阵另需本机 `target-inn-base:v3`）：

```bash
CORE_BRIDGE_RUN_DIR=$(python3 scripts/dev-tools.py new-run acceptance)
python3 scripts/dev-tools.py python tests/integration/prepare_environment.py --run-dir "$CORE_BRIDGE_RUN_DIR" --start-via-core
python3 scripts/dev-tools.py python tests/integration/real_acceptance.py --url http://127.0.0.1:18080 --run-dir "$CORE_BRIDGE_RUN_DIR"
```

`--start-via-core` 显式通过本机 CORE 的 ExecuteScript 启动专用环境；不修改或重启生产 daemon。不指定时仅准备文件，可由管理员运行生成的 bootstrap.py。完成后运行 `cleanup_environment.py --run-dir <目录>`。supervisor 是生产 CORE 启动的子进程，结束后可由同一父进程 waitpid 回收；本轮具体记录见工件 `reaped.json`。

`focused_acceptance.py` 和 `focused_browser.cjs` 是已征得用户同意的定向补验，不应默认自动循环执行。`closure_acceptance.py` 覆盖 XML 绑定、两个真实实现版本并行、直连/交换机 ICMP/HTTP/Redis 与吞吐量。每份结果和原始失败证据分别保留。

单测依赖列在根目录 `requirements-dev.txt`。通过固定工具入口加载持久目录中的 pytest/httpx，未把测试依赖安装进生产虚拟环境。浏览器版本为 Playwright 1.65.1，浏览器二进制也保存在持久工具目录；历史 environment.json/基线记录保留具体版本。以上示例会实际启动验收，仅在授权批次中运行，不因路径调整自动重跑。

## 拓扑交互流程（2026-11-18）

新的真实流程入口是 `tests/e2e/topology_flow.cjs`。准备专用环境后先运行 `topology_flow_fixture.py --run-dir <目录>`，只准备 HTTP 镜像与服务目录，不创建模板、拓扑或会话；浏览器负责完成实际交互并启动资源。通过 `scripts/dev-tools.py browser --run-dir <目录> --url http://127.0.0.1:18080 tests/e2e/topology_flow.cjs` 运行。

覆盖无模板原生主机/交换机、多 Docker 和原生模板、同画布连线与接口参数、保存重开、真实 ICMP 和跨节点 HTTP、未保存活动会话另存及状态关联、历史恢复、文件往返、WLAN 删除级联、导航保护和窄屏。`BRIDGE_TOPOLOGY_FOCUS=1` 仅用于明确授权后的前三条补验，不自动执行。

CORE 的原生节点使用 Unix socket，运行路径不能过长。准备脚本将 `coretmp` 链接到当前账户 `~/.local/share/core-http-bridge/run/<短标识>/`，supervisor 使用解析后的短路径。它与验收证据一样持久保存，不使用系统临时目录。应用将原生节点运行名与用户显示名分开，避免中文、空格、斜杠和同名标签破坏底层命令及路径。

`real_browser.cjs`、`focused_browser.cjs` 和 `remaining_plan_browser.cjs` 保留旧版本的验收事实，其会话画布和 JSON 表单选择器已不适用于新的拓扑工作区，不应作为当前 UI 验收入口。当前拓扑流程以上述新用例为准；其他模块按各自最新的浏览器用例验收，不把历史用例失败当成自动重复测试的理由。

## 用户习惯问题修复验收

`tests/e2e/user_workflow_repairs.cjs` 覆盖本轮R1–R6，业务配置和启动全部由真实页面完成，不需要运行会通过API预建目录/模板的旧fixture。输入准备只生成镜像归档和两个脚本文件：

```bash
CORE_BRIDGE_RUN_DIR=$(python3 scripts/dev-tools.py new-run user-workflow-repairs)
python3 scripts/dev-tools.py python tests/integration/prepare_environment.py --run-dir "$CORE_BRIDGE_RUN_DIR" --image python:3.10-slim --start-via-core
python3 scripts/dev-tools.py python tests/integration/user_workflow_fixture_files.py --run-dir "$CORE_BRIDGE_RUN_DIR"
python3 scripts/dev-tools.py browser --run-dir "$CORE_BRIDGE_RUN_DIR" --url http://127.0.0.1:18080 tests/e2e/user_workflow_repairs.cjs
python3 scripts/dev-tools.py python tests/integration/cleanup_environment.py --run-dir "$CORE_BRIDGE_RUN_DIR"
```

上述命令是维护入口，不因文档更新自动执行。每批仅运行授权范围，失败先分析并定向修复，不能覆盖旧失败报告。`tests/test_user_workflow_repairs.py` 是CORE默认MTU、历史名称及镜像旧size字段兼容回归；`tests/e2e/monitor_context_unit.cjs` 是身份/演练范围的名称映射检查。

`topology_navigation_smoke.cjs` 用于部署后读取真实页面并验证临时编辑的取消/放弃。它不保存、不启动资源，结果要求HTTP写请求为0，必须使用独立浏览器上下文和持久证据目录，不能作为常驻任务自动运行。

## 全 Docker 拓扑的背景流量和 Snort

使用新建的隔离环境和 `python:3.10-slim`。先运行 `topology_flow_fixture.py` 准备 HTTP 镜像配置，再用 `scripts/dev-tools.py browser --run-dir <目录> --url http://127.0.0.1:18080 tests/e2e/docker_network_activity.cjs` 进行一次验收。用例从页面添加并连接两个 Docker 节点，配置 HTTP、TCP、UDP 和 Snort，验证统计、无害规则命中、停止清理和容器退出后的任务状态。结束后运行 `cleanup_environment.py`。

## 拓扑列表卡片布局（只读量测，2026-12-15）

`topology_list_layout.cjs` 与 `topology_navigation_smoke.cjs` 同类：只读页面检查，所有非 GET/HEAD/OPTIONS 请求在浏览器层直接中止，不点击任何改变状态的控件。它在 1366 与 1920 两个视口下量测每张 `.topology-card` 的 bounding box 与标题行 / 状态标签 / 说明两行 / 按钮网格的相对位置，断言长名字、按钮数、历史条数不同的卡片长宽一致、文字与按钮位置一致，并把截图和 `topology-list-layout.json` 写入运行目录。列表至少要有两张卡片。

```bash
CORE_BRIDGE_RUN_DIR=$(python3 scripts/dev-tools.py new-run topology-list-layout) && mkdir -p "$CORE_BRIDGE_RUN_DIR"
/opt/core/venv/bin/python tests/integration/topology_list_layout_fixtures.py      # 可选：在生产 8080 建两张 layout-check-* 卡片（其中一张启动一个原生会话）
python3 scripts/dev-tools.py browser --run-dir "$CORE_BRIDGE_RUN_DIR" --url http://127.0.0.1:8080 tests/e2e/topology_list_layout.cjs
/opt/core/venv/bin/python tests/integration/topology_list_layout_fixtures.py --cleanup   # 按 layout-check- 前缀停会话、删配置、清历史
```

夹具脚本只建两个裸原生节点加一条链路（无 Docker 容器），量测完必须清理。浏览器依赖（Playwright 1.65.1、Chromium、私有运行库 libgbm1、文泉驿字体）已于 2026-12-15 安装在本机 `~/.local/share/core-http-bridge/tools/`，入口仍是 `scripts/dev-tools.py browser`；主机内存 1.6 GB，一次只跑一个浏览器脚本。

## 终端页体检（节点终端 / 独立容器终端，2026-12-15）

`terminal_pages_check.cjs` 打开 `term.html`（CORE 节点终端）与 `cterm.html`（独立容器终端）：自动连接 → 等 PTY 提示符 → 中文 echo → `stty size` 与 xterm 网格比对 → 改视口验证 PTY 跟随重排 → Ctrl+C 打断 sleep 后提示符恢复 → 断开。页面 HTTP 仍只允许 GET；键盘输入经 WS 进入 PTY，是被测对象（节点终端会留 term.node 审计）。夹具 `terminal_check_fixtures.py` 建一个两裸节点会话 + 一个 `ubuntu:22.04` 保活独立容器，`--cleanup` 全部清理。

```bash
CORE_BRIDGE_RUN_DIR=$(python3 scripts/dev-tools.py new-run terminal-check) && mkdir -p "$CORE_BRIDGE_RUN_DIR"
/opt/core/venv/bin/python tests/integration/terminal_check_fixtures.py > "$CORE_BRIDGE_RUN_DIR/fixture.json"
python3 scripts/dev-tools.py browser --run-dir "$CORE_BRIDGE_RUN_DIR" --url http://127.0.0.1:8080 tests/e2e/terminal_pages_check.cjs "$CORE_BRIDGE_RUN_DIR/fixture.json"
/opt/core/venv/bin/python tests/integration/terminal_check_fixtures.py --cleanup
```

本用例抓到过容器终端中文输入被 readline 吞行的缺陷（镜像无 LANG → POSIX locale），修复为 `docker_exec.INTERACTIVE_SHELL` 统一带 `LANG/LC_ALL=C.UTF-8`，由 `tests/test_docker_exec.py` 守住。2026-12-15 起还断言终端主题跟随 workbench 控制台色板（X4）：`termTheme.background` 等于 `--console`、`.xterm-viewport` 底色与页面底色同为 `rgb(18, 20, 31)`，不再是黑客绿；主题不跟随直接判失败。

同目录的 `pages_audit.cjs`（全页面只读体检：错误/溢出/无名控件/截图）与 `pages_consistency_probe.cjs`（全站一致性**断言**：主按钮深色、删除选中红字描边、空列表批量条隐藏、眉题中文与标题后缀、审计列不折行、监测页占位与主机卡列数、概览链接点击区、模板计数同行；审计页终端输出默认折叠且「展开输出 / 收起输出」生效（A5）；拓扑页头部只平铺 导入 / 新建拓扑、「更多」菜单含 刷新状态 / 动作映射、Esc 与点外部关闭（T3）；失败置退出码）不需要夹具。A5 / T3 的假 DOM 用例分别在 `test_audit_dom.mjs` 与 `test_topology_lifecycle_dom.mjs`。

## 容器列表轮询刷新（只读观察，2026-12-15）

`container_list_refresh.cjs` 针对用户报障「容器管理里有容器时刷新会闪烁」。页面每 5 秒轮询列表，脚本在首屏渲染后观察 11.5 秒（≥ 2 个周期）：表体新增节点含「加载中」的次数、`<tr>` 增删、首屏行打标记后是否仍是同一批节点、预先聚焦的复选框是否保持焦点、行集合与状态首词是否与 `/containers/standalone` 一致。修复前实测每轮表体被整体重建（占位闪现、焦点丢失），修复后行节点复用、只改内容变化的单元格。页面只允许 GET；需要列表至少两行，由夹具 `container_list_fixtures.py` 建三个 `standalone-list-check-*` 保活容器（`ubuntu:22.04`），`--toggle <名>` 可翻转其中一个的运行状态以观察就地更新，`--cleanup` 按名精确删除。

```bash
CORE_BRIDGE_RUN_DIR=$(python3 scripts/dev-tools.py new-run container-list-refresh) && mkdir -p "$CORE_BRIDGE_RUN_DIR"
/opt/core/venv/bin/python tests/integration/container_list_fixtures.py
python3 scripts/dev-tools.py browser --run-dir "$CORE_BRIDGE_RUN_DIR" --url http://127.0.0.1:8080 tests/e2e/container_list_refresh.cjs
/opt/core/venv/bin/python tests/integration/container_list_fixtures.py --cleanup
```

就地更新的单元格级行为（顺序变化移动节点、状态翻转只改两格、消失的容器只删自己那行）另由 `tests/frontend/test_batch_delete_dom.mjs` 的假 DOM 用例守住。

## 容器行级操作进行中状态（2026-12-15）

`docker stop` 对不理 SIGTERM 的镜像要等满宽限期，期间重复点停止或点到启动/删除/终端会互相打架。宽限期已由 docker 默认 10s 缩短为 `stop -t 3`（`_CONTAINER_STOP_TIMEOUT`，2026-12-15 用户定稿：独立容器是验证用途，没必要等 10s）。前端把行级操作统一走 `ctRun`：进行中该行状态显示「停止中…」、操作全部置灰、不重复发起；后端 `target_admin._container_lifecycle` 按容器名互斥（stop/start/rm 互斥、exec 与终端只检查不登记），并发操作返回 409 `CONTAINER_BUSY`，docker 失败返回带原因的 `STOP_FAILED` 等错误（`tests/test_standalone_container_ops.py`，含列表路由注册守卫）。

- `container_actions_busy.cjs`：真实浏览器检查前端状态机。停止请求在浏览器层拦截并延迟 6s（模拟慢停止），**不落到后端**，其余请求只允许 GET：点停止后状态变「停止中…」且四个操作置灰无 `href`；再点停止位置 / 调 `ctStop` / `openExec` / `openTerm` 不发第二个请求只提示；6s 内必经一次 5s 轮询仍保持；响应回来后恢复；模拟后端 409 时文案进提示、行恢复。需要列表至少一行（同上夹具）。
- `container_busy_probe.py`：真实慢停止实测。起一个 PID 1 忽略 SIGTERM 的 `standalone-busy-probe` 容器，停止进行中并发 start / exec / 删除 → 全部 409 `CONTAINER_BUSY`；停止耗时 2–8s 证明确实在 3s 宽限期里等待（缩短前实测 10.3s）；结束后 `Exited (137)`、互斥释放可再启动；容器随后删除，只动这一个名字。会真实调用 docker，按授权批次执行。

```bash
CORE_BRIDGE_RUN_DIR=$(python3 scripts/dev-tools.py new-run container-busy) && mkdir -p "$CORE_BRIDGE_RUN_DIR"
/opt/core/venv/bin/python tests/integration/container_list_fixtures.py
python3 scripts/dev-tools.py browser --run-dir "$CORE_BRIDGE_RUN_DIR" --url http://127.0.0.1:8080 tests/e2e/container_actions_busy.cjs
/opt/core/venv/bin/python tests/integration/container_list_fixtures.py --cleanup
/opt/core/venv/bin/python tests/integration/container_busy_probe.py
```

## 其余轮询列表的「不整表重建」复查（只读，2026-12-17）

`polling_lists_probe.cjs` 照容器页 12-15 的口径查其余带轮询的列表，全部只允许 GET；现网没有容器 / 进行中任务时用 `page.route` 在浏览器侧把
`GET /monitor/containers`、`/jobs`、`/image-services/exports`、`/deployment-history`、`network-activity/batches|alerts` 换成固定假数据（不写后端）。
断言：监测页三个下拉（30s 刷新）选项未变 → 零 DOM 变动；三张容器表（3s）集合不变 → 表体零增删、行节点身份保持、指标只改单元格文字，
集合一删一增 → 恰两条记录其余行不移动；镜像页导入任务区数据未变 → 零变动、阶段变化 → 恰重绘一次；运行面板（2s）指标每拍变 → 任务表不重建、
「停止任务」仍是原节点，告警没变不重画、多一条重画一次，任务状态变化才重建。通用件 `Platform.keyedRows / syncSelect`（platform-ui.js），
容器页自己的那份实现（含复选框属性同步）暂未并入。

```bash
CORE_BRIDGE_RUN_DIR=$(python3 scripts/dev-tools.py new-run polling-lists) && mkdir -p "$CORE_BRIDGE_RUN_DIR"
python3 scripts/dev-tools.py browser --run-dir "$CORE_BRIDGE_RUN_DIR" --url http://127.0.0.1:8080 tests/e2e/polling_lists_probe.cjs
```

`realhost_panel_check.cjs` 是真机接入面板的只读走查（12-16 首做于验收目录，12-17 入库）：新建拓扑（不保存）→ 添加真机 → 节点 id 单前缀 `rh-1`、落点在视野内、
真实点击可选中 → 凭据 / 模式切换不丢凭据 → 设置弹窗「生成新凭据」空名本地拦截（不发请求、聚焦凭据名）→「查看公钥」文本框样式来自 `.install-command`
（无内联样式；等宽 12px——resource-editor.css 的 `.resource-page :is(…,textarea){font:inherit}` 特异性 0,2,1 且在后，样式表里的覆盖要写到 0,2,2）。
全程零写请求，结果 `realhost-panel.json` + 四张截图。

```bash
python3 scripts/dev-tools.py browser --run-dir "$CORE_BRIDGE_RUN_DIR" --url http://127.0.0.1:8080 tests/e2e/realhost_panel_check.cjs
```

## 真机接入运行态矩阵（2026-12-11 起，12-17 入库）

`realhost_matrix.py`（公共函数在 `realhost_e2e_lib.py`）与 `realhost_round6.py` 会**真实接管真机**（SSH 隧道 + 宿主路由 / 邻居项），所以是本目录里唯一按设计指向**生产 8080** 的入口（`BRIDGE_URL` 可改）：隧道与网关落在宿主网络栈上，专用 daemon 环境复现不了。它们只建自己的会话（用完即 `cleanup`），会在宿主上短暂出现 `tunN` 与临时 netns / 网卡（round6 结束时清理）；只在授权批次运行，不自动循环。状态文件与结果默认落在 `~/.local/share/core-http-bridge/acceptance/`（`RH_STATE` / `RH_RESULTS` 可改）；`realhost_e2e_lib.TOPO` 是本机平台里「新拓扑」记录的 ID，换环境先核对。

```bash
/opt/core/venv/bin/python tests/integration/realhost_matrix.py <角度>      # validate / planning / hub / multinode / lifecycle / heal / multisubnet / failure / routed / restart-stopped / multihost / concurrent（文末 ANGLES）
/opt/core/venv/bin/python tests/integration/realhost_matrix.py summary      # 汇总累计结果；cleanup 兜底清理本脚本建的对象
/opt/core/venv/bin/python tests/integration/realhost_round6.py              # 第六轮：占用清单 / 保存提醒 / R9 / 换网段并发 / 宿主网络重叠预检
```

`multihost`（R8：同一想定两处写同一台真机 → 建想定 400；两处地址不同则放行，只建想定不部署）与 `concurrent`（同一台真机跨会话：第二个会话建会话前 409、先部署的不受影响、停掉后下一个会话才能接管）在 12-17 改写为第五轮语义的回归——此前是"两处都接管成功"的旧写法，按现行设计必被拒。`concurrent` 会真实接管两次（A → 拒 B → 停 A → B）。12-16 的真实接管五角度 75 项复验（61 通过 / 14 观察 / 0 失败）就是用这套脚本跑的。
