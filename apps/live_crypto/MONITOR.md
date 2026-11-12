# 本机仪表台·加密监测（`live_crypto.monitor`）的 code 语义（2026-11-12）

> 适用：老板本机仪表台「实盘·加密」的监测轮（`python -m live_crypto.monitor ...`），不是服务器容器。
> 记录落在 `<root>\monitor.jsonl` + `monitor_status.json`；一轮 `record` 的 `ok / computed / code / cache_ok` 是判读入口。

## 1. 四个 code 的语义（别混）

| code | 含义 | 能不能等它自己变绿 | 判读 |
|:--|:--|:--|:--|
| `null`（code 为空） | 本轮真算完：引擎 `ok=true`、`computed=true` | — | `targets` 才是可信目标；`cache_ok=true` 表示缓存窗口过 `need` |
| `SEEDING` | 缓存不足，**但本轮确实补进了数据**（`pages/bars>0` 或 `min_after>0`） | 能：下一轮继续补，补够即转 `null` | 看 `seed.pages/bars/min_after`；连续多轮 `SEEDING` 且 `bars` 递增属正常 |
| `SEED_FAILED` | 缓存不足且**零进展**（`pages=0 && bars=0 && min_after=0`），或补完仍不达标 | 不能：查 `reason` 的首个错误（常见 `-1121 BAD_SYMBOL`、网络/代理、权限） | `seed.errors` 会带原始错误；`blocked` 与 `why.summary` 都写 `SEED_FAILED` |
| `UNSUPPORTED_UNIVERSE` | 策略声明全池（`crypto:ALL` / `crypto:*`），实盘 magic 引擎没有可执行的全池解析 | 不能：必须改策略或做「全池实盘化」专项 | `reason` 会点名 `CONFIG.universe='crypto:ALL'`；`monitor` 与 `magic --json` 都返回这个 code（`rc=1`） |

补充：`BARS_UNAVAILABLE` 是引擎侧（`magic.run_round`）自己的 fail-closed code，表示缓存窗口没通过 `read_window`（缺标的 / 根数不足 / 水位落后）；监测层会原样透传。

## 2. `live.symbols` 覆盖口（策略侧显式列表）

`apps/live_crypto/intraday.py::load_spec` 的解析顺序：

1. `CONFIG.live.symbols` 非空 ⇒ 用它（**必须是 `"crypto:SYM1,SYM2,..."` 形式**，与 `CONFIG.universe` 同语法）；
2. 否则用 `CONFIG.universe`（此时 `crypto:ALL` 会触发 `UNSUPPORTED_UNIVERSE`）。

`live.warmup_bars`（可选，整数）会进 `load_spec()["warmup_bars"]`，再传给 `bars_cache.need_for_live`：**它精确决定每标的至少多少根缓存**（1d 缺省 10；写了 210 就必须有 210 根，否则 `read_window` fail-closed）。缓存保留期由 `merge/seed` 按 need 自动扩，不需要另配 `KEEP_DAYS`。

示例（`crypto_trend_daily_v3.py`）：`CONFIG.universe` 保持 `"crypto:ALL"`（回测当窗展开语义不变），只加：

```python
"live": {"symbols": "crypto:BTCUSDT,ETHUSDT,...", "warmup_bars": 210},
```

⚠️ 清单不会自动跟新上架/下架同步；维护 = 重跑 `工作区\仪表台_实盘启动_20261112\_gen_live_symbols.py` 后替换字符串。

### 2.1 预 seed 与引擎必须用同一个 universe（2026-11-12 D1）

`monitor.ensure_cache_ready()` 在 seed 前会按**执行 env**（通常 `testnet`）的 `exchangeInfo` 过滤标的（`magic._filter_tradable` 同源）；本交易所不存在/非 TRADING 的标的**不补缓存**，只在返回的 `n_dropped / dropped_symbols` 里记账。

原因：`magic.run_round` 会把不可交易标的从 `spec["symbols"]` 剔除，随后 `bars_cache.merge(..., symbols=...)` 又把该标的从缓存裁掉。若 monitor 先补了它，下一轮又从 0 根重拉 —— 实测 `ICPUSDT`（主网 `TRADING`、测试网 `exchangeInfo` 无此标的）每轮白拉 38,400 根 15m，`min_before` 恒 0。修复后缓存保持 57 只，连续 3 轮 `needed=false`，轮耗时 40~47s。

## 3. 监测靠什么活着（本机）

- 唯一内建管理器 = `apps/dsh_adata_console/engine.js::startMonitor`：DSH 控制台把 `python -m live_crypto.monitor ...` 作为**子进程**拉起，`stopMonitor` 用 `taskkill /T /F` 杀整树。
- **没有** monitor 的 Windows 计划任务；`A-data *` 计划任务全 Disabled 是预期态。⇒ 机器重启 / DSH 控制台重启后**不会自动恢复**；要长期在跑必须加一个计划任务或外部 supervisor（属另行拍板的系统改动）。
- 直接 `Start-Process` 起也能跑，但同样没有自动重启；`monitor_status.json` 的 `running/pid` 是判断它在不在的唯一依据（`monitor.lock` 只做单例，陈旧锁会自动接管）。
