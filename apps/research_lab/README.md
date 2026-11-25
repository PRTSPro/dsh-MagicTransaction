# 研究工场（research_lab）· 假说产能流水线

> **一句话**：把「加密日频面板 → agent 提假说/写因子实现 → 自家口径评价 → OOS 守门 → 淘汰理由 → 报告」这条链
> 固化成可重跑的资产。后端自报的读数一律**不进结论**。
>
> 🔴 **2026-11-23 起默认后端 = 原生栈**（OpenCode 免费模型直驱，去 Docker / LiteLLM / rdagent）；
> 下文 §4~§6 的 Docker/RD-Agent 栈原位保留作**回退与历史证据**。两套栈命令见 §3。

正本口径（为什么要这么设计、判据怎么定、L0/L1 实测与事故复盘）→ `.agents\docs\研究工场.md` §12（原生栈）。

---

## 1 它解决什么 / 不解决什么

**解决**：把「从数据里提出新假说」这件事变成有账本、有成本核算、有淘汰理由的流水线。
一次 2 轮的实测产出 = 7 个因子 + 每个的 dev/OOS 横截面读数 + 逐条淘汰理由 + 因子源码，
成本 $0.099 / 22 分钟。

**不解决**：它不是 alpha 机器。2026-11-18 的实测里，模型产出的因子几乎全是教科书因子
（3 日反转、MAX 效应、Amihud 非流动性、资金费 carry），扣掉 5bp 成本后没有一个 dev 净年化为正。
⇒ 它的价值是**把「想假设」这一步自动化并留痕**，不是替代验证。

🔴 **边界（写死）**：
- 不许自动改策略库、不许自动进候选池、不许上线（与 DEF-20261117-04 一致）；
- 候选 ≠ 可上线：还要 `strategy backtest` + `verdict`，再过策略研发方法论 §7 六级阶梯、§8.1 上线六条
  （其中「人显式确认」—— **Agent 不得自签上线**）。

## 2 目录与数据落点

代码在仓库（本目录），**过程数据全在 `工作区\研究工场\`**（`工作区/` 在 `.gitignore` 内）：

```
工作区\研究工场\
├─ _panel\               panel_crypto.py 的 parquet（daily_pv.parquet + debug\）
├─ _panel_h5\full\       parquet_to_h5.py 转出的 h5（容器读这个）
├─ _panel_h5\debug\
└─ runs\<YYYYMMDD-HHMMSS>\
   ├─ runner_metrics.jsonl    ★ 逐因子读数账本（报告的唯一读数来源）
   ├─ llm_calls.jsonl         ★ 逐次 LLM 调用账本（token / 额度 / 按量价）
   ├─ fin_factor.log
   ├─ git_ignore_folder\factor_implementation_source_data\{daily_pv,daily_pv_debug}.h5 + README.md
   └─ git_ignore_folder\RD-Agent_workspace\<hash>\{factor.py,result.h5}
```

## 3 命令（从零到报告）

### 3.1 🔴 原生栈（默认推荐，本机登录态、无需 Docker/密钥）
```powershell
$py = "E:\A-data\.venv\Scripts\python.exe"
& $py apps\research_lab\cli.py native-doctor   # 只读体检（opencode/面板/新资产齐不齐），不花钱
& $py apps\research_lab\cli.py panel           # ① 从加密 lake 导全窗口面板 parquet（含 OOS 段）
& $py apps\research_lab\cli.py native-parity   # ② 评价口径逐位对拍（可证伪），不花钱
# >5min，必须后台跑；run 自动落 工作区\研究工场\runs\<时间戳>\（可用环境变量 ADATA_RESEARCH_WORK 改根）
& $py apps\research_lab\cli.py native-run --rounds 2 --timeout 1200  # 单轮超时秒；失败轮跳过不毁整批
& $py apps\research_lab\cli.py native-verify --run latest --panel <全窗口面板> --dedup-mode cross_section  # 全口径终验 + 马甲去重
& $py apps\research_lab\cli.py gate --run latest  # ④ OOS 守门判档：全过=候选，★去重后独立候选才是"发现几个"
```

**🔴 进程内存硬闸（2026-11-24 整机崩溃事故后加，缺省生效）**：2026-11-24 11:16 agent 自写脚本请求
**9.22 GiB** 宽表，把系统 commit 打满 99.9%（上限 87.87 GiB）⇒ dwm/sshd 全挂、只能按电源键重启。
三道闸：① `serve_bridge` 给 `opencode serve` 套 Windows **Job Object** 提交内存上限（单进程 4096 MB /
整 job 8192 MB，**子孙进程继承**，超限即 `MemoryError` 让脚本失败而不是拖垮整机）；② 每 5 秒采样 commit，
连续 3 次越界就 `interrupt` 该轮（**不杀 serve**，记 `memkill` 落 `run\mem_guard.jsonl`）；③ `TASK_TMPL`
写死内存纪律（一次只算一个候选、禁 `groupby.transform(lambda)`、算完 `del`+`gc.collect()`）。
验证命令（都不花钱）：`serve_bridge.py --probe-guard`（硬闸真套上了吗）/ `mem_guard.py --show`（commit 快照）
/ `mem_guard.py --self-test`（限 256 MB 申请 512 MB 必须 MemoryError）。参数环境变量
`ADATA_RESEARCH_MEM_PER_PROC_MB` / `ADATA_RESEARCH_MEM_JOB_MB`。细节 → `.agents\docs\研究工场.md` §18。

**OOS 守门（新增判据变严点）**：agent 只看 dev 面板（2021-2024）自循环，OOS 段（2025-2026）由 driver 独占；
四门 G1 dev 统计 / G2 OOS 有样本 / G3 OOS IC 同号 / **G4 OOS 扣成本净年化>0（不过直接淘汰）**。
根因 = L1 实测 agent 拿 dev 当测试集反复挑权重 ⇒ dev 漂亮但 OOS 净年化 −50%/−44%（过拟合铁证）。

**2026-11-23 九缺陷升级要点**（细节 → `.agents\docs\研究工场.md` §13）：单轮超时跳过不毁整批；候选相关去重
（`dedup.py`，逐 bar 横截面 Spearman≥0.90 归同组，只标注不改四门）；盲评（prompt 不给阈值、反馈只给机制签名）；
三腿收益自证 `eval_core.decompose_factor()` + 成本敏感性 `cost_sensitivity()`（maker 仅对照，主判据仍 taker）；
自验 oracle key 强校验（跑错 oracle 判该轮无效）。自检：`eval_core.py --self-test` / `dedup.py --self-test`。

### 3.1b 🔴 时序多空栈（第二赛道，2026-11-23 扶正归位；与横截面完全正交）
> 代码 `apps\research_lab\ts\`，产物 `工作区\研究工场_时序栈\runs\`（不进 apps）；面板 = 多币赛道 1h `_panel2`。
```powershell
& $py apps\research_lab\cli.py ts-native-doctor     # 归位资产/面板/两赛道零耦合体检，不花钱
& $py apps\research_lab\cli.py ts-native-selftest   # 四控+driver 自检（含缺陷9 key 校验回归），不烧 OpenCode
# >5min，必须后台跑
& $py apps\research_lab\cli.py ts-native-run --rounds 6 --panel <1h全窗口面板>
& $py apps\research_lab\cli.py ts-native-verify --run latest --panel <1h全窗口面板>  # 全窗口 + ts_gate 四门
& $py apps\research_lab\cli.py ts-gate --run latest  # 时序四门判档汇总
```
两赛道绝不互用 oracle：横截面 METRICS 含 `IC/days`（`native_driver.py::ORACLE_KEYS`），时序含 `TS_score/TS_ann/TS_pass_seg`（`ts\ts_native_driver.py::TS_ORACLE_KEYS`）；跑错即判该轮自验无效。真实多轮未起（交生产模式错开起轮）。

### 3.2 回退栈（Docker/RD-Agent，旧栈原位保留，判据 F1/F6/F8 依赖）
```powershell
& $py apps\research_lab\cli.py doctor              # 体检：镜像 / 密钥 / 面板 / 文件齐不齐
& $py apps\research_lab\cli.py h5                  # parquet → h5（容器内）
& $py apps\research_lab\cli.py run --loops 2       # 跑 2 轮（容器内，花钱，约 22 分钟 / $0.10）
& $py apps\research_lab\cli.py report              # 出报告 → runs\<ts>\报告.md
```

另两条（不花钱，改代码后必跑）：

```powershell
& $py apps\research_lab\cli.py selftest            # 契约自检：方向 / 随机 / 5 键 / 对齐不变
& $py apps\research_lab\cli.py parity              # 对拍：账本读数 ⇄ 从 result.h5 重算
```

## 4 密钥与镜像（仅回退栈需要；原生栈用本机 opencode 登录态，无需密钥文件/镜像）

- 密钥只从 `--env-file`（默认 `%USERPROFILE%\.dsh\storages\research-lab\opencode.env`，含
  `OPENAI_API_KEY=oc_...`）注入容器，**不落仓库、不落镜像**。可用 `ADATA_RESEARCH_ENV` 覆盖。
- 后端 = OpenCode Go 订阅（`https://opencode.ai/inference/go/v1`），模型 `deepseek-v4.1-flash`；
  网关强制 `x-opencode-session` 头 ⇒ 由容器内的 `llm_shim.py` 补齐（顺带记账）。
- 镜像：`docker build -t adata-rdagent:1.0.0 apps/research_lab/docker`（两层 slim，不含 qlib）。
  **升级 rdagent / pandas 前先跑 selftest** —— `docker/Dockerfile` 里钉了两处必踩的版本坑。

## 5 契约（改代码前先读）

| 位置 | 约束 | 违反的后果 |
|:--|:--|:--|
| `crypto_runner.evaluate_factor()` | 返回 `pd.Series(..., name="0")`，含 5 个必键 | 官方 feedback `KeyError: 'Current Result'` / `UndefinedError` |
| `crypto_runner._stats()` | **必须按标签对齐算 IC**（`pd.concat(join="inner")` + `rank().corr()`） | `np.corrcoef` 按位置算 ⇒ 静默假 IC（2026-11-18 事故） |
| `docker/loop.sh` | 两个数据目录 × 两个文件名全部指向**同一份全量面板** | debug 子集会残留 ⇒ dev 窗口全 NaN |
| `oc_backend.py` | embedding = 本地哈希向量（非语义） | 语义检索质量降级（已知） |

## 6 这一版没做什么（诚实清单）

- 只做**日频**加密横截面；`alpha` 引擎与 `strategy backtest` 的接入还没写（现在只用自家面板口径）；
- 面板只有 `kline 1d` + `funding` 派生列；`open_interest` / `long_short` / `taker_ratio` 只有 2026-09-03 起
  的 1h 数据，**没进面板**（长历史因子用不了）；
- 没有 walk-forward / 邻域 / 多重检验 / 组合增量（这些属于验证阶梯，不在这条流水线里）；
- 没有 DSH 插件形态（`apps\dsh_research_lab` 未建；本资产是 `apps\` 下的 Python 运行器）。
