# 离线包级联（换锚重打）

把一版提交打成「单体总成 + 纯代码全量覆盖包」并复验。2026-12-17 之前这套脚本只存在于 `/tmp`（按锚复制改名），
现在入库并由环境变量驱动；每轮的"本轮内容"写在 `notes/<YYYYMMDD>.md`，随提交进历史。

## 每轮固定顺序（总成只打一遍）

```bash
export NEW=<新锚 7 位> OLD=<上一交付锚> DATE=<YYYY-MM-DD>     # 三者必填；NEW 必须等于仓库 HEAD
vi scripts/offline/notes/${DATE//-/}.md                       # 本轮说明：见下方字段（同一天第二轮直接覆盖当天那份，上一轮的在 git 历史里）
/opt/core/venv/bin/python scripts/offline/cascade_docs.py     # ① 文档对齐 + 交付总清单机械替换 + 本轮内容
/opt/core/venv/bin/python scripts/offline/docs_drift_check.py # ② 漂移检查（严格，无例外）
bash scripts/offline/refresh_stage.sh                         # ③ staging 刷新到 HEAD + 打包副本测试 + 版本标 + 改名 + 内清单
bash scripts/offline/build_final_bundle.sh                    # ④ 总成（两道闸：主包目录唯一、image-imports 无暂存残留）
bash scripts/offline/build_full_package.sh                    # ⑤ 全量覆盖包 + 旧包迁档 + 外层哈希三件
bash scripts/offline/verify_final.sh                          # ⑥ 复验（逐文件校验 / 版本标 / 全树锚 / src≡HEAD / 自检 / 对账 / 哈希）
```

然后人工：`node tests/frontend/test_*.mjs` 八套在 HEAD 跑一遍（mock-DOM 读的是仓库文件，等价于包内 src），
更新记忆里的交付态锚。推送由用户授权。

## 级联说明 `notes/<YYYYMMDD>.md`

```
# <日期> 级联说明
@pytest 468            # 打包副本 pytest 期望数（refresh_stage 以此为闸）
@mock 八套             # 交付总清单 / 升级说明里的 mock-DOM 口径
@deps unchanged        # 或 changed:<说明>——清单里的"依赖零变化"措辞随之改写
@openapi 145           # 包内自检期望的 openapi 路径数
@manifest 本轮内容一段话（进交付总清单「含 …」）
@code - **主包代码 = commit `{NEW}`**（功能累计列表…，{pytest} 项测试 + mock-DOM 八套 …）   # 整行替换
@entries
> - MM-DD：**条目标题**——说明……      # 每行一条，插进升级说明（保持时间顺序，自动放在 install.sh 那行之前）
```

占位符 `{NEW}` `{OLD}` `{DATE}` 在读取时替换（`str.replace`，正文里的其它花括号不受影响）。
`python3 scripts/offline/round_notes.py <notes> --check` 只做字段检查；`<notes> <键>` 打印某字段。

## 规矩（都是踩过的坑）

- **先改交付总清单再打包**，总成只打一遍；清单类文档不写件数（"全数 OK，件数以清单行数为准"）。
- 改包内文档先入库再切 staging，否则"包内 src ≡ commit"等式不成立；仓库文档原件不做包级 sed。
- staging 里不跑 pytest（残留 pyc 让清单与实物错位）；测试在临时副本跑，`PYTHONDONTWRITEBYTECODE=1`。
- `docs_drift_check.py` 严格口径：offline/docs 任一副本与权威源不同即失败；包内比源多行更要先人工裁定（不能反向覆盖）。
  11-25～12-16 的"构建指导包内版多 6 行"例外已在 12-17 回填仓库后取消。
- 全树（md/sh/txt）写死的主包目录锚只允许当前锚；手册 / README 用 `bridge-v1.3-*` 通配符。
- 新旧全量包对账差异必须恰等于 `git diff OLD..NEW` + 三个版本标文件（install.sh / 升级说明.md / SHA256SUMS.txt）；
  wheels 逐字节未变才能在清单里写"依赖零变化"。
- `grep -c` 计数为 0 时退出码 1，校验脚本一律 `|| true` 兜底；数值先落变量再比对，不嵌字符串判通过。
- 旧包只迁 `_archived/` 不删；`refresh_stage.sh` 发现新主包目录已存在、归档区已有同名旧包时直接中止。
- 上传测试会往 image-imports（=打包源目录）落暂存文件，打包前 `ls | grep -v tar.gz$` 必须为空（build 脚本有闸）。

## 文件

| 文件 | 作用 |
|:----|:----|
| `round_notes.py` / `refresh_notes.py` | 级联说明读取；升级说明版本标与条目 |
| `cascade_docs.py` | 文档副本对齐 + 交付总清单（锚 / 包名 / 日期 / 口径机械替换 + 本轮内容） |
| `docs_drift_check.py` | offline/docs 与权威源逐份比对（打包前漂移检查） |
| `refresh_stage.sh` | git archive 重切 src → 临时副本 pytest → 版本标 → 改名 `bridge-v1.3-<NEW>` → 内清单 → 校验 |
| `build_final_bundle.sh` / `build_full_package.sh` | 总成 / 全量覆盖包 + 迁档 + 外层哈希 |
| `verify_final.sh` / `stage_selfcheck.py` / `check_src_equals_head.py` / `cmp_full_packages.py` | 复验链 |
| `notes/` | 每轮级联说明（按日期） |

路径默认：仓库 `/opt/core-http-bridge`、交付树 `/opt/artifacts/core-drill/offline`、镜像包 `/opt/artifacts/core-drill/image-imports`、
归档 `/opt/artifacts/core-drill/_archived`；均可用环境变量 `REPO` / `OFF` / `IMG` / `ARC` 覆盖。
历史脚本（各轮按锚复制的旧版、真机批次 2～3、一次性探针与诊断）12-17 迁至
`~/.local/share/core-http-bridge/legacy/tmp-scripts-20261217/`，只供追溯，不再是入口。
