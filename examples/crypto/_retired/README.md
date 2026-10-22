# `_retired/` —— 归档的加密策略（2026-10-20 建立，11 个；2026-10-22 曾恢复 1 个、同日再次归档 ⇒ 仍 11 个）

老板 2026-10-20 指示「把跑不通的删掉」。这里保留的是**归档副本**（不是硬删），
目的有二：① 可追溯（git 历史 + 文件都在）；② 符合「不自动删、保留作反面证据」的既定口径。

## 为什么它们跑不通（2026-10-20 统一窗口 2024-02-01 ~ 2026-10-18 实测）

| 策略 | 根因 |
|:--|:--|
| `crypto_b2_dual_5m` | 内存上限：`--emit-state` 预计 308 万行持仓（8 标的 × 386208 bar）超限 |
| `crypto_scalp_bracket_wide_5m` | 内存上限：决策涉及 1707 万行 bar > 1500 万 |
| `crypto_funding_carry_1h` | funding 表覆盖不足（`funding` 指向工作区临时 parquet） |
| `crypto_funding_neutral` | funding 表覆盖不足（universe 含 2024 后才上市标的） |
| `crypto_funding_short` | 🔴 **池前视**（2026-10-22 查实）：显式 193 只池 **+95.67% / 夏普 1.4718**，换当前 CONFIG 全池 528 只同窗口 **−95.74% / −1.9549 / MDD 97.36%** ⇒ 归档根因「funding 覆盖不足」只是表象 |
| `crypto_scalp_bracket_5m` | funding 表覆盖不足（指向工作区临时 parquet） |
| `crypto_scalp_dip_bounce` | funding 表覆盖不足 |
| `crypto_scalp_dual_lev_1m` | funding 表覆盖不足 |
| `crypto_scalp_dual_lev_5m` | funding 表覆盖不足 |
| `crypto_short_vol15m` | funding 表覆盖不足（指向工作区临时 parquet）**⚠️ 见下** |
| `crypto_rev_dual_5m` | **跑 20 分钟超时**（5m × 6 标的 × 20 个月；原因未查明） |

## 🔁 曾恢复、已再次归档（2026-10-22 同日）

| 策略 | 过程 | 结论 |
|:--|:--|:--|
| `crypto_funding_short` | 10-22 老板令**恢复现役** → 现场按当前 CONFIG 全池重跑 ⇒ **−95.74% / 夏普 −1.9549 / MDD 97.36%**（vs 显式 193 只池 +95.67%）→ 老板裁定「**不要留**」→ **同日 `git mv` 归档** | 「三项全过」是**池前视**的产物；`tests/test_crypto.py` 的前视判据路径已随之改回本目录（只改路径、不改判据），复跑 **PASS=95 / FAIL=0** |

（原「已恢复现役」表已作废，保留于 git 历史。）

## ⚠️ `crypto_short_vol15m` 的特殊性

它是 **`frac` 列契约的唯一现场样本**（`tests/test_backtest_cli.py` 的 F5 用例）。
归档后 F5 的路径已改为指向本目录（`_retired/crypto_short_vol15m.py`）——
**测试仍跑它**（F5 用的是短窗口，funding 覆盖够），所以它在本目录里**有活用途**，别删。

## 恢复方法

```powershell
# 单个恢复（在 apps\strategy 下）
git -c safe.directory="E:/A-data/apps/strategy" mv examples/crypto/_retired/<名>.py examples/crypto/<名>.py
```

恢复正常跑之前通常要先解决它那一行写的原因（例如把 `funding` 改成 `"live"` 或缩窗口）。

## 不要做的事

- **不要**拿它们的历史 `NOTES.md` 读数当"统一口径结果"——它们**连一次统一窗口的回测都没跑过**；
- **不要**为了让它们能跑就放宽引擎的 fail-closed（内存上限 / funding 覆盖检查都是防"静默错"的）。