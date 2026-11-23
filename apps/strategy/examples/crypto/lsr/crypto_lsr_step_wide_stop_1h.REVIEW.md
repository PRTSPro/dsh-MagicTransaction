> **老板 2026-11-22 12:20 决定：拉回策略库保留（「这几个我准备后续改造迭代」）。**
> 本文件保留当日 review 记录，供改造时对照；`.spec.json` 的 registration.status 已恢复 `registered`。

# crypto_lsr_step_wide_stop_1h —— 归档记录（2026-11-22）

**结论**：同 step_reversal：三线过但实现不可交付（外部 parquet + 参数在库外）

- 归档依据：老板 2026-11-22 令（「对策略的实际绩效和代码实现进行核查，有问题的策略直接归档，归档要附带详细的问题描述」）+ `工作区\策略review_20261122\_criteria.md`。
- 归档方式：`git mv`/move 进 `examples/crypto/_retired/`，**不改一个字节**（sha 是准入证据绑定键，保留原字节便于追溯），声明文件与本记录同放。
- 原位置：`apps/strategy/examples/crypto/lsr/crypto_lsr_step_wide_stop_1h.py`

## 1 绩效证据（读数 / 证据有效性）

- 最长全窗（1782 天）：夏普 1.2145 / MDD 15.36% / 同池 alpha 28.02% —— 三线过。
- 当前字节零同版 run；无 NOTES.md。

## 2 代码实现问题（逐条带行号）

- `FROM read_parquet('{fp}')` 依赖 `_state\LSR信号\signal_lsr_step_wide_stop.parquet`；`DEFAULT_SIGNAL=""`、`:62/:72/:75` 为空即 raise ⇒ 单独不可运行。
- 止损带宽（6.0×ATR 等）与分位阈值全在 `工作区/研究工场_多币赛道_20261119/_export_signals.py`，引擎侧不可调。
- 与 `step_reversal` 的差异只在止损带宽 → 两者共用同一份外部依赖，坏一起坏。

## 3 为什么归档（而不是留着修）

- 同 step_reversal：不是「读数不合格」，而是「不是可部署的资产」。

## 4 复活条件（要做什么才能重新注册）

- 同 step_reversal（信号进策略 + 参数进 CONFIG + 补 NOTES/同版 run）。

## 5 未验证（本轮没做的核查）

- 同 step_reversal。

## 6 追溯

- 详细核查底稿：`工作区\策略review_20261122\findings_*.md`、`_evidence.json`、`_history.json`。
- 同批归档的策略见 `_retired/README.md`（2026-11-22 段）。
