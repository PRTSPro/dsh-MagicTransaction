> **老板 2026-11-22 12:20 决定：拉回策略库保留（「这几个我准备后续改造迭代」）。**
> 本文件保留当日 review 记录，供改造时对照；`.spec.json` 的 registration.status 已恢复 `registered`。

# crypto_lsr_step_reversal_1h —— 归档记录（2026-11-22）

**结论**：绩效不差但**实现不可交付**：运行期不自包含 + 逻辑参数全在库外

- 归档依据：老板 2026-11-22 令（「对策略的实际绩效和代码实现进行核查，有问题的策略直接归档，归档要附带详细的问题描述」）+ `工作区\策略review_20261122\_criteria.md`。
- 归档方式：`git mv`/move 进 `examples/crypto/_retired/`，**不改一个字节**（sha 是准入证据绑定键，保留原字节便于追溯），声明文件与本记录同放。
- 原位置：`apps/strategy/examples/crypto/lsr/crypto_lsr_step_reversal_1h.py`

## 1 绩效证据（读数 / 证据有效性）

- 最长全窗（1782 天，任意 sha）：夏普 1.2538 / MDD 17.86% / 同池 alpha 32.07% —— 三线本身是过的。
- 但当前字节**零同版 run**（唯一 run 的 sha 与当前文件不同）⇒ 这组读数不能算「当前代码的证据」。
- 无 NOTES.md。

## 2 代码实现问题（逐条带行号）

- **运行期不自包含**：`signals()` 里 `FROM read_parquet('{fp}')`（`:105`），`fp` 来自 `CONFIG["params"]["signal_path"]`，`DEFAULT_SIGNAL=""`（`:81`）且为空时直接 `raise ValueError`（`:92-98`）⇒ 策略库里的文件单独拿去跑必然失败。
- 依赖的外部文件 `_state\LSR信号\signal_lsr_step_reversal.parquet`（~1.17MB）有**无指纹绑定**（没有 sha/version 字段）⇒ 换了信号表，回测结果会静默变化。
- **逻辑参数不可调**：分位 0.90/0.10、平仓 0.55/0.45、持有 6/72 根、止损 3.5×ATR14 等全部固化在 `工作区/研究工场_多币赛道_20261119/_export_signals.py`；引擎侧只剩 `weight` / `leverage` / `signal_path` 三个键。
- 门禁「策略契约」的 `judge_selfcontained` 只做 AST 检查、**不扫 SQL 字符串** ⇒ 这条违规在门禁里是绿的（判据盲区，已登记）。

## 3 为什么归档（而不是留着修）

- 一份正式策略必须能「单独拷出去就跑、参数在文件里可调、结果可复算」。LSR 三支三条都不满足：离开 `_state` 目录跑不了、调参要回研究工作区、信号表变了无感知。绩效再好看也不是可部署资产。

## 4 复活条件（要做什么才能重新注册）

- 把信号计算搬进策略（`metrics` 全史进 lake 后可直接算）或把信号表纳入策略库并加指纹校验；把 6 个逻辑参数提升进 `CONFIG["params"]`；补 NOTES 与同版 run。

## 5 未验证（本轮没做的核查）

- 把 LSR 逻辑改写进 SQL 后的性能/口径是否与外部 parquet 一致（未实现、未对拍）。

## 6 追溯

- 详细核查底稿：`工作区\策略review_20261122\findings_*.md`、`_evidence.json`、`_history.json`。
- 同批归档的策略见 `_retired/README.md`（2026-11-22 段）。
