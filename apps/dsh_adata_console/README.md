# @local/dsh-adata-console — A-data 仪表台（Host 半）

在 DSH 里给整个 A-data 投资系统开一个**仪表台**：Agent 能操控的功能，老板能在界面里查、看、展示。
P0 只做「**策略研发**」这一页（策略清单 / 版本链 / 回测可视化 / 画布）。

本包是 **Host 半**：进程内**只读**扫描 `报告\回测` 产物、建索引缓存、经 `/adata-console` 路由供数。
界面（会话顶部「仪表台」tab）在独立包 `@local/dsh-adata-console-ui`（原因见 `ui/README.md`）。

## 它做什么 / 不做什么

| 做 | 不做 |
|:--|:--|
| 扫 `报告\回测\<策略>\<run>\` 的 `run.json` + `metrics.json` 建索引（落 `$DSH_HOME/storages/adata-console/index.json`） | ❌ 不写 `报告\回测` 下任何文件（零写入，实测 sha256 对拍） |
| 提供策略清单 / 版本链 / 单 run 详情 / 曲线 / 画布文件清单的 JSON | ❌ 不跑回测、不改策略文件、不动生产台账 |
| 服务端渲染一份**降级页**（没有 GUI 也能人读，硬性约定「非交互可降级」） | ❌ 不做在线编辑器（P0 画布只读展示） |

## 路由（全部同源、走 `ctx.connection.requestRejection` 栅栏）

| 路由 | 用途 |
|:--|:--|
| `GET /adata-console` | 降级页：最近活跃 60 个策略的 HTML 表（含 run 数 / 最新 run / 五个指标） |
| `GET /adata-console/api/status` | 索引状态 + **建索引进度**（`progress.{building,phase,done,total}`） |
| `GET /adata-console/api/strategies?q=&sort=&limit=` | 策略清单；`sort ∈ active\|name\|runs\|return\|sharpe` |
| `GET /adata-console/api/versions?strategy=` | 版本链：按 `run.json.strategy_sha256` 分组 + **实时**策略文件 sha256 |
| `GET /adata-console/api/run?strategy=&run=` | 单 run 详情：perf/stats/window_perf/benchmarks + 权益 + 基准 + 回撤 + `report.md` + 9 件套存在性 |
| `GET /adata-console/api/compare?strategy=&a=&b=` | **两个 run 并排对比**：六项指标两侧值 + Δ(B−A)、决策/成交/拒单/卖出计数差、`run.json.params` 逐键 diff、两侧权益曲线（各自归一到 1）与基准 |
| `GET /adata-console/api/canvas` | 画布目录文件清单（`svg` / `png` / `md` / `json` / `other`） |
| `GET /adata-console/api/raw?path=` | 受栅栏的只读文件（只允许 `报告\回测` 与 `报告\仪表台` 两个根下的真实文件） |
| `GET /adata-console/api/page.html` | 与降级页**同一个渲染函数**的 HTML（供 CLI/审计存档，令牌可取） |
| `GET /adata-console/api/uigraph` | 自证：Client 半在不在浏览器模块图里 + **真取一次浏览器会拿到的 bundle** 看有没有 tab 注册代码 |
| `POST /adata-console/api/reindex` | 重建索引（增量；签名未变的 run 直接复用） |

鉴权：浏览器侧用同源 cookie（与官方插件同一道栅栏）；CLI/Agent 侧用
`$DSH_HOME/storages/adata-console/control.token`（请求头 `x-adata-console-token`），
与 `@local/dsh-data-daily` 同一套做法。**令牌文件不进仓、只在用户目录**。

## 口径（为什么数字能和 CLI 逐值对上）

索引的每个字段都**照抄** `apps\strategy\reports.py::list_runs` 的口径，不做任何二次换算：

- 跳过 `_` 前缀的策略目录与 run 目录（CLI 同规则）；
- run 目录名必须匹配 `^\d{8}_\d{6}_(\d{8})-(\d{8})_(full|rolling|signal)$`（兼容旧式 `<时刻>_<模式>`）；
- 指标 = `metrics.json` 的 `perf.{total_return,annualized,max_drawdown,sharpe}`、`stats.trades`、
  `manage.converged`、`inputs_dirty`。

⇒ 页面显示的「run 数 / 最新 run 总收益 / 年化 / 回撤 / 夏普」与
`python -m strategy runs list <策略> --json` **逐值一致（0 差）**，对拍脚本见
`工作区\仪表台P0_20261105\_c2_c3.py`。

## fail-closed（读不到就是读不到）

`metrics.json` 缺失 / 读不到 / 解析失败 ⇒ `metricsState ∈ {missing,unreadable,invalid}`，
所有数值字段返回 `null`，前端显示「**未验证**」并列出错误原因。
**绝不填 0、绝不复用上一次的值** —— 免得把"没跑成"看成"跑成 0 收益"。

## 性能（实测，见 `工作区\仪表台P0_20261105\_c5_*.mjs`）

- 首屏（有缓存）：`status`+`strategies`+`versions`+`run` 四段合计 **~73 ms**；
- 首建索引：**~4 s**（306 策略 / 5094 run），期间 `/api/status` 照常回话（**每 40 个 run 让出一次事件循环**），
  前端显示「建索引中 N/M」而不是白屏；
- 索引过期（默认 15 分钟）后台增量重建，签名 = 目录 mtime + `run.json` mtime + `metrics.json` mtime。

## 装 / 停 / 卸

```powershell
# 装（bundle 是 junction，不拷贝；挪目录要先 remove_bundle）
plugin_manager action=install_bundle target=E:\A-data\apps\dsh_adata_console
plugin_manager action=install_bundle target=E:\A-data\apps\dsh_adata_console\ui

# 停用 / 恢复（Host 半）
plugin_manager action=set_bundle target=@local/dsh-adata-console    enabled=false
plugin_manager action=set_bundle target=@local/dsh-adata-console    enabled=true

# 停用 / 恢复（Client 半 = 会话顶部那个 tab）
plugin_manager action=set_bundle target=@local/dsh-adata-console-ui enabled=false
plugin_manager action=set_bundle target=@local/dsh-adata-console-ui enabled=true

# 卸（连包一起删）
plugin_manager action=remove_bundle target=@local/dsh-adata-console-ui
plugin_manager action=remove_bundle target=@local/dsh-adata-console
```

改完代码**不用重启 DSH**：`index.js` 用 cache-buster（`./engine.js?v=<ts>`）装载 `engine.js`，
「停用→启用」即热更新。⚠️ 但**停用后立刻启用**偶尔会带着上一次的失败状态（`changed:false` + 旧诊断），
再点一次「停用」→「启用」即可。

## 已知陷阱（都踩过）

1. **`ctx.clientModules` 不能直接取**：没写进 `inject` 的 Host 服务，任何属性访问都抛
   `cannot get property "clientModules" without inject`（Cordis 反射代理），`ctx.get()` 也救不了 ⇒
   本包**不读**该服务；Client 半是否进浏览器模块图由独立渲染自测证明。
2. **增量签名必须含 `run.json` 的 mtime**：只签目录 mtime + `metrics.json` 时，改写 `run.json`
   （比如补 `strategy_sha256`）在缓存里"看不见"（夹具实测踩到）。
3. **`benchmark_curve.csv` 有两种表头**：`date,equal_weight,index_000300.SH`（2749 个 run）与
   `date,return`（2347 个 run，加密域）；`#` 注释行数不定，且**一行一根 bar（同一日期多行）**⇒
   按表头通用解析 + 按日期取末值，不假设列名。
4. **`perf.max_drawdown` 存正幅值**（0.212028 = 回撤 21.20%），与 CLI 一致；页面按惯例显示负号，
   原值放 `title` 里以便逐值核对。
5. **策略文件定位**：先信 `run.json.strategy_file`（3349/5100 个 run 是 `null`），再按文件名在
   `工作区`（限深 3、跳过 junction）与 `apps\strategy`（限深 6）里搜；都找不到就如实说"未定位"。
6. **中文一律 UTF-8**：`readFileSync(..., 'utf8')` + 去 BOM；CLI 侧一律 `PYTHONIOENCODING=utf-8`。

## 怎么验（不装浏览器也能验）

**验法 A：仓内静态自检（不依赖任何工作区脚本，推荐先跑）**

```powershell
cd E:\A-data\apps\dsh_adata_console
node --check index.js; node --check engine.js; node --check ui\index.js; node --check ui\client.js
python -c "import json;[json.load(open(p,encoding='utf-8')) for p in ('package.json','ui/package.json','locale/zh.json','locale/en.json','ui/locale/zh.json','ui/locale/en.json')];print('json ok')"
```

**验法 B：活体渲染（需要装好的 DSH + 浏览器）**：打开仪表台 →「策略研发」页能列出 `报告\回测` 的 run、点开有曲线与指标；这是 Client 半真渲染的判据。

**验法 C：历史工作区脚本（P0 期一次性资产，不随 app 打包、可整体清理）**：
`E:\A-data\工作区\仪表台P0_20261105\` 下有 `_selftest.mjs` / `_c5_cold.mjs` / `_c5_timing.mjs` / `_rendertest.mjs` / `_c2_c3.py` / `_zero_write.py` 等。
运行前提：`node` 可用；`_rendertest.mjs` 需**活着的 DSH**（它打真实服务）；夹具服务由 `_fixture_server.mjs` 起。
这些文件按「需要第二次运行吗？」判据属过程资产 —— **删掉不会让 app 失效**；要长期保留须先迁成正式资产（DEF-20261110-35）。
