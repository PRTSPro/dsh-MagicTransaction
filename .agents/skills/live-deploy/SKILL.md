---
name: live-deploy
description: A-data **实盘策略部署到服务器 + 远端运维**手册（腾讯云两容器：A 股伪实盘 / 加密实盘）。本技能应在用户要求"部署策略/上线策略/把策略部署到服务器/更新服务器上的策略/切换到某个策略/这个策略上线跑一下"、"实盘服务器状态/服务器上跑了什么/容器起来了吗"、"策略为什么没有信号/实盘没信号/一直不开仓"、"容器 unhealthy/健康检查不过/对账报错"、"重启实盘/回滚版本/发版"、"币安 key 属于哪个环境/testnet 还是实盘/代理通不通"、"服务器地址账号密码/连不上服务器"时使用，或提到 远端实盘.py、远端部署.py、docker compose、adata-ashare、adata-crypto、ADATA_CRYPTO_MODE、intraday、live_crypto、live_core、_state\远端实盘.json、mihomo、192.0.2.12 时使用。**策略文件本身怎么写**走 strategy-dev；**回测怎么跑**走 backtest-cli；**A 股当日操作单**走 live-cli。
whenToUse: '当用户说「部署策略/上线/发版/更新服务器上的策略/换策略/服务器状态/容器/容器没起来/unhealthy/没信号/一直不开仓/对账报错/重启/回滚/key 是哪个环境/代理/连不上服务器」等，或 Agent 要把一个策略真正跑在服务器上、要诊断远端实盘为什么不动、要确认部署是否生效时。'
---

# 实盘部署与远端运维（live-deploy）

> 架构正本 `.agents\docs\实盘容器化.md`；日常 A 股操作单 → 技能 `live-cli`。
> 🔴 **凭据已在 `_state\远端实盘.json`（gitignored，含 password 兜底）** —— 不需要用户再发一次。

## 0. 铁律

1. **部署 = 改配置 + 重建镜像 + 传 + load + up + 验证**，五步缺一不可；只 `up -d` 不重建镜像 =
   改的代码根本没进容器。
2. **`ADATA_CRYPTO_EXEC=off` 是默认安全态**：不是 `on` 就**不下单**。开 `on` 前必须确认老板已同意。
3. **验证不听容器"Up"，要看三样**：`health` 的 H1~H5、日志里有没有本轮 bar、`reconcile.json` 的 `zero_anomaly`。
4. **不许为了让检查变绿去改判据** —— 判据红了先查是不是真故障（本轮实测：H5 红是忘了传 `symbols`）。

## 1. 30 秒上手（新会话从这里开始）

```bash
%PY% scripts\v2\远端实盘.py status          # 两容器 + 版本 + 健康，一次看全
%PY% scripts\v2\远端部署.py ssh -- 'docker logs --tail 20 adata-crypto'
```

🔴 **凭据已在 User 级系统环境变量里**（2026-10-24 老板令）—— **不要问用户要密码/IP**：
`ADATA_REMOTE_HOST` / `ADATA_REMOTE_USER` / `ADATA_REMOTE_PORT` / `ADATA_REMOTE_KEY` /
`ADATA_REMOTE_PASSWORD`（兜底）/ `ADATA_REMOTE_DIR` / `BINANCE_API_KEY` / `BINANCE_API_SECRET` /
`ADATA_CRYPTO_PROXY`。优先级 **环境变量 > `_state\远端实盘.json`**（文件缺了照样能跑，实测过）。

📋 **明文台账 = `_state\实盘凭据.md`**（本地私有、**永不进远端**）：所有地址/账号/密码/key +
换机器时一条命令恢复环境变量。**要查具体值就读它**，别在对话里问老板。

**连不上时**（rc=255/1）按顺序查：
① 环境变量在不在（`[Environment]::GetEnvironmentVariable('ADATA_REMOTE_HOST','User')`）；
② `ssh-keygen -R <ip>` 清旧 host key（**实测踩过**：host key 变了会 `Host key verification failed`）；
③ 用户要不在 `docker` 组（`sudo usermod -aG docker ubuntu`，**需重连生效**）；
④ `远端实盘.py` 走 `BatchMode=yes` **不支持密码** ⇒ 首次部署用 `远端部署.py`（paramiko，支持密码）。

## 2. 部署/换策略（最常见的活）

```bash
# ① 改服务器配置（策略/风控/开关都在这里）
%PY% scripts\v2\远端部署.py ssh -- 'cd /srv/adata && sudo nano .env'
#    关键键：ADATA_CRYPTO_MODE=intraday|daily · ADATA_CRYPTO_STRATEGY · ADATA_CRYPTO_STRATEGY_FILE
#            ADATA_CRYPTO_EXEC=on|off · ADATA_RISK_PROFILE · ADATA_RISK_MAX_{NOTIONAL,GROSS,LEVERAGE}

# ② 改代码了才重建镜像（只改 .env 可跳过这步）
docker build --pull=false -q -f docker/Dockerfile.crypto -t adata-live-crypto:dev .
docker save adata-live-crypto:dev | gzip -6 > _img.tar.gz

# ③ 传 + load + 起
%PY% scripts\v2\远端部署.py put _img.tar.gz --remote-dir /srv/adata
%PY% scripts\v2\远端部署.py load _img.tar.gz
%PY% scripts\v2\远端部署.py ssh -- 'cd /srv/adata && docker compose up -d --force-recreate crypto'

# ④ 验证（别只看 Up）
%PY% scripts\v2\远端部署.py ssh -- 'docker exec adata-crypto python -m live_core.health --role crypto'
%PY% scripts\v2\远端部署.py ssh -- 'docker logs --tail 15 adata-crypto | grep -v 已处理'
```

**镜像里必须有的**（缺一个就起不来）：`元数据/交易日历.csv`（A 股 fail-closed 依赖）、
`apps/strategy`（加密 `strategy_bridge` 要物化 bars）、Linux 版 `strategy`/`md_tools`。

## 3. 「策略没有信号」怎么查（按顺序，别跳）

| 步 | 命令 | 判据 |
|:--|:--|:--|
| ① 它在跑吗 | `docker logs --tail 20 adata-crypto \| grep -v 已处理` | 有 `=== <策略> 5m · bar <时间> ===` = 真的在处理 bar |
| ② 行情到位吗 | 同上日志 | `行情 40/40 只到位（错误 0）` |
| ③ bar 在推进吗 | `cat /srv/adata/state/crypto/intraday_last_bar` | 每 5 分钟应前进 |
| ④ 条件满足吗 | 见下 | 用库里历史算**触发频率** |
| ⑤ 被挡了吗 | 日志 `事件仓 开N 平N` / 台账 `risk_events` | 有开仓但被拒 ⇒ 风控/资金 |
| ⑥ 对账红吗 | `cat /srv/adata/state/crypto/reconcile.json` | `zero_anomaly:false` 会拖垮 H5 |

**④ 的算法（本轮实战）**：直接查库算策略完整条件的历史触发数——
`crypto_panic_rev_5m_2layer` 实测近 12 天 55 次、但**12 天里 5 天完全零触发** ⇒
**几小时没信号是正常的**（等暴跌抄底的策略大部分时间该空仓）。
🔴 不要用"别的策略每天都有信号"来推断这个策略坏了。

## 4. 已知故障与处置

| 症状 | 根因 | 处置 |
|:--|:--|:--|
| 容器 `unhealthy`，H5 红 | 对账误报（本地全历史 vs 交易所只查 N 天；或没传 `symbols` ⇒ 已平仓标的不查成交） | 已修（`intraday.py`/`tick.py` 套同一时间窗 + 传 `_all_syms`）；再红就看 `reconcile` 表 detail |
| 日志 `[skip] bar … 已处理` 刷屏 | 5m bar 未切换（正常快路径） | 等下一根；`intraday_last_bar` 可查 |
| `Could not set lock on file "/state/ledger.duckdb"` | 调度器正在写台账（**正常**） | 等下一轮，别手动抢 |
| 服务器直连币安超时 | 境内节点出不去 | 走 mihomo（`ADATA_CRYPTO_PROXY=http://host.docker.internal:7890`）；`远端部署.py proxy-install` 装 |
| 改了代码但行为没变 | 只 `up -d` 没重建镜像 | 走 §2 的 ②③ |

## 5. 边界

- **不碰生产台账**（`/srv/adata/state/*/live.duckdb` 的成交/信号/持仓是事实）；
- **不开 `EXEC=on`** 除非老板明确同意（它意味着真下单，testnet 也是真账户）；
- **不放宽风控**（`ADATA_RISK_*` 调松属红线，需老板表态）；
- 服务器 **3.7GB 内存**是两容器并存的硬上限，重活前 `free -m`。
