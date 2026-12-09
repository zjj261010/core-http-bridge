# 项目协作约定

## 文件持久化

- 用户会重启 WSL。后续仍需使用的代码、依赖、浏览器、运行库、脚本、报告、截图、追踪和恢复资料不得只放在 `/tmp`、`/var/tmp`、`/dev/shm` 或易被清理的缓存目录。
- 代码与正式文档保存在本仓库。当前账户维护工具统一使用 `~/.local/share/core-http-bridge/tools/`，完整验收工件使用 `~/.local/share/core-http-bridge/acceptance/`。
- 使用 `scripts/dev-tools.py` 加载固定依赖并准备新验收路径。历史目录带 `ARCHIVED` 标记时不要重启旧 bootstrap、控制器或测试进程；需重新准备新的隔离环境。
- 业务数据继续使用 `/opt/artifacts/core-drill`，CORE 服务定义使用 `/opt/core/etc/custom_services`，系统备份使用 `/var/backups/core-http-bridge`。凭据只保存到当前账户的私有配置目录，不提交到仓库。
- 一次性请求文件、可重新生成且不作为交付结果的测试临时文件可以使用临时目录，并及时清理。历史日志里的旧路径只作为事实保留，不作为当前操作入口。

## 测试规则

在代码任务中，不要反复运行测试或进行循环验证。默认只做最小必要验证，优先通过阅读代码、静态检查、类型检查来确认。同一个测试最多运行一次，除非用户明确要求，或环境变化导致上次结果无效。测试失败后先分析根因并集中修复，不要连续重跑同一测试命令；不要为微小改动反复跑全套测试。若确实需要多轮测试，先说明原因并征得用户同意。任务结束时简要报告：已运行的测试、未运行的测试、剩余风险。此规则优先于“尽量多测试”的默认倾向，但不要跳过用户已明确要求的测试。

## 开发约定（2026-12-09 立约；同日风格统一完成，"接触即清"升级为"闸门固化"）

**风格基线**：`.editorconfig`（py 4 空格 / js·html·css 2 空格 / LF / 末行换行）+ `ruff.toml`（正确性类 E9/F + import 排序 I + `[format]` 单引号/行宽 100；`docs` 与 `*.md` 排除在 format 外——ruff 0.17 的 format 会格式化 markdown 内 python 代码块，文档示例排版不入代码闸门）。检查入口统一走 `scripts/lint.sh`（= `ruff check` + `ruff format --check`，ruff 未装时降级为语法编译检查）。**提交前 lint.sh 必须全绿**；py 排版漂移直接 `ruff format <file>` 修复。历史追溯用 `git config blame.ignoreRevsFile .git-blame-ignore-revs`（仓库级已开）——两笔纯排版提交（03f7b26 import 排序 / 273b642 全量格式化）不污染 blame；旧排版快照见 tag `pre-style-unify`。

**响应信封**：统一返回 `{ok, data}` / `{ok:false, error{code,message}}`；域层校验失败抛 `ValueError`（含 `RealhostError` 等子类），由路由层转 HTTPException——**异常三层（域 ValueError → 路由 HTTPException）是刻意分层**，前端 `errorText` 同时认 `data.error` 与 `data.detail`。不要在域层直接抛 HTTPException。

**循环依赖**：`topologies`/`target_admin`/`image_services` 顶层 `import app`（取 TopologyInput 模型与 bridge 实例）采用**函数内延迟 import**，属刻意设计而非疏漏——新增反向引用时同样放函数内并注明"取 app.X，避免循环导入"。

**前端**：新代码一律 `let/const` + 单引号 + 不用 emoji（按钮/菜单文字纯文本，旧 Chromium 字形缺字）；HTML 走 `_no_cache_html` 中间件，引用的 js/css 变更后必须翻新 `?v=` 版本参数；页面交互改动必须过对应 mock-DOM 测试（tests/frontend/，vm.runInThisContext 捆绑加载）。容器页（containers.html）为独立风格页（非 Platform），改动保持其自包含形态。

**文案语言**：面向现场的 UI 文案（按钮/菜单/弹窗/提示）一律中文；协议与状态等术语（RUNTIME、WS、SSH、drill_id）保留原文。
