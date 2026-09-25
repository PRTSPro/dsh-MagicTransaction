---
name: data-cli
description: A-data 数据层 CLI 驱动手册 — 日更九步管线、md_tools 五子命令(build-biz/build-ind/query-ind/archive-month/status)、查询三路径、质检的命令、成败判据与失败处置。当任务涉及跑日更、补数据、检查数据新鲜度、查询行情/指标、跑质检,或解析这些 CLI 的 --json/退出码时使用。
whenToUse: "当用户说「跑日更/数据更新/补数据/查数据/算指标/数据状态/健康检查/质检」时,或 Agent 需要驱动 F:\\A-data 数据层时。"
---

# A-data 数据层 CLI 驱动手册

> 契约正本 `.agents/docs/CLI接口规范.md`（envelope schema=1 / 退出码 / data 字段）；
> 命令正本 `.agents/docs/高频任务配方.md`；坑集 `.agents/docs/已知陷阱.md`。
> 本技能 = 三者的驱动视角串联：任务 → 命令 → 成败判据 → 失败处置。

## 0. 铁律（违反必翻车）

1. **退出码是成败判据**：0 成功 / 1 业务失败（部分拉取失败、校验不过、库锁）/ 2 用法错误 / 3 内部错误。
   **禁止用 `| tail` 等管道收尾**（吞退出码，2026-09-24 fmt 门破防实锤）——单独跑看 `$?`，或 `${PIPESTATUS[0]}`。
2. **写入窗口互斥双向**：`build-biz`/`派生频率落地`/`build-ind` 运行期间其他进程**连只读都打不开**；
   反向：常驻只读连接（Python 版 serve）会挡住写入方。跑写入步前确认无锁；**被锁不杀他人进程**，
   记「未入库」——幂等自愈：下次跑 `P = D ∪ (事实层有 − import_log 缺)` 自动补做。
3. **幂等可重跑**：`build-biz`/`build-ind`/各落地脚本重复跑自动跳过已入库日（import_log/ind_log/hash 拦截）；
   `--force` 才重导。日更步失败后**直接重跑同一命令**即可，不要手工修数据。
4. **参数名零臆造**：`复权因子落地.py` 是 `--日期`（传 `--date` 会**误触全量逐只拉取**，踩过）；
   其余中文参数（`--期/--回填/--重建视图/--起/--止`）同样不可英译。
5. 查询库一律 `read_only=True`；glob 用 `?????????.parquet`（禁 `*.parquet`，会撞 `.tmp` 半成品）。
6. 解释器恒为 `F:\A-data\.venv\Scripts\python.exe`（下称 `%PY%`）。

## 1. 机器接口解析规则

- `--json` 时：成功末尾（stdout）一行 `{"schema":1,"ok":true,"command":...,"data":{...}}`；
  失败 `{"ok":false,"error":{"code","message"}}`。**Python 脚本人读日志也在 stdout**，
  逐行扫描取最后一行以 `{` 开头者；md_tools 的人读日志在 stderr（2>/dev/null 后 stdout 只剩 JSON）。
- 退出码优先于 JSON 判断成败；`error.code`：`bad_args`(2) / `rejected`·`partial_fail`·`no_data`·
  `period_fail`·`db_locked`(1) / `error`(3)。

## 2. md_tools 五子命令（`F:\A-data\scripts\md_tools\target\release\md_tools.exe`）

| 子命令 | 关键参数 | 幂等载体 | data 关键字段 |
|:--|:--|:--|:--|
| `build-biz` | `--date YYYYMMDD`（日更）/ `--full`（32 分钟）/ `--force` | import_log | mode、rows、coverage{fact,biz,delta}（delta=NULL价占位+无因子，非错误） |
| `build-ind` | `--freq day\|30min\|15min\|5min\|1min --date D`；全量 `--full` | ind_log | stocks、out_rows、booked_days |
| `query-ind` | `--codes A,B --date/--start+--end --out x.parquet`（现算不进库） | —（无副作用） | rows、out；⚠ `--json` 必须配 `--out` |
| `archive-month` | `--ym YYYY-MM`（次月首个交易日跑；当月拒绝） | 月文件存在性 | files、rows、deleted |
| `status` | 无参（只读，秒级） | — | sections[{name,status,latest}]、summary |

## 3. `md_tools status` 判读（日更前先跑，一命令看全链路）

| status | 含义 | 动作 |
|:--|:--|:--|
| ok | 不落后基准 | 继续 |
| stale | 该层落后上游（基准=事实层最新日） | 跑对应日更步（biz→build-biz；indicators→build-ind；index→指数日线腾讯；channel→通道巡检） |
| busy | 库被占用（日更写入中？） | **不算失败**，等写入步结束再查 |
| missing | 库/文件/状态文件不存在 | 查库路径与上游是否跑过；v2_health/channel missing → 补跑健康检查/通道巡检 |
| finance stale | fin_import_log 有 fail 期文件 | 重跑 财务免费源日更.py（hash 幂等）或排查网络 |

退出码：0 全新鲜；1 有 stale/missing（busy 不计）。

## 4. 日更九步驱动（每步：命令 → 成败判据 → 失败处置）

| # | 命令（`%PY% scripts/v2/落地/…` 或 md_tools） | 判 rc=0 为成功；处置 rc=1 |
|:--|:--|:--|
| ① | `分钟腾讯日更.py` | `rejected`=缺口>8 天超腾讯深度 → TDX 攻坚或代理；`partial_fail`=部分标的失败 → 重跑（幂等） |
| ② | `../质检/通道巡检.py` | rc=1 = 主通道（腾讯 m1）失活 → 启用备用通道（分钟备用通道.py），巡检 JSON 在 `_state\分钟\通道健康.json` |
| ③ | `复权因子落地.py --日期 20260918` | 代理到期降级 `复权因子xdxr.py`（延续模式；10 月起作降级源用前先复核） |
| ④ | `md_tools.exe build-biz --date 20260918` | rejected=切片不存在（①没跑成）；db_locked=有写入/常驻只读 → 排除后重跑 |
| ⑤ | `派生频率落地.py`（无参=对账自动补缺） | dry-run 看计划；漏跑会被 T5/健康检查告警 |
| ⑥ | `指数日线腾讯.py`（独立库，与分钟链路无锁冲突） | `--验证 sh000001` 抽查 250 根 |
| ⑦ | `md_tools.exe build-ind --freq day --date …` + `--freq 30min --date …` | 幂等跳过=正常 |
| ⑧ | 财务域四步：`财务免费源日更.py` → `财务指标工厂.py` → `财务公告流.py` → `公告PDF归档.py` | `period_fail`=累计 fail 期待补 → 重跑/排查 TCP 7709 |
| ⑨ | `../质检/run_all.py`（T1~T7 约 80s）+ `../质检/健康检查.py`（3s） | FAIL 项按输出处置；健康检查 JSON 在 `_state\v2_health.json` |

收尾再跑 `md_tools status`：全 ok 才算日更闭环。

## 5. 查询三路径（性能口径，选错慢 10 倍以上）

1. **单只/短窗口 → 业务库** `minute_v2.duckdb`（快 2~34 倍）：`minute_1_adj / minute_5_adj / minute_15_adj / minute_30_adj / day_adj`
2. **大时间窗全市场 → 事实层** parquet（快 ~10 倍，月/日分区天然剪枝）：`parquet_v2\1min\<YYYY-MM>\`
3. **指标现算 → `query-ind`**（不进指标库、不记账，区间值 900 根预热接力与全量差 ≤1e-9）；
   全市场 1min 长区间可达数亿行，**务必 `--out` 落盘**

## 6. 新增/修改本域 CLI 时

照 `.agents/docs/CLI接口规范.md` 全文执行：envelope schema=1、退出码 0/1/2/3、
`bad_args:`/`rejected:` 前缀分类、参数名只加不改、成功收尾构造 data。
md_tools 新子命令照 `build-biz` 模式（手写 argv + take_val + classify）；改完四环必过（build.py check/test/clippy/fmt/build）。
