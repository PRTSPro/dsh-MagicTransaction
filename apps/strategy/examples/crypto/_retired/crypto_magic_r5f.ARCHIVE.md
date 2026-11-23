# crypto_magic_r5f —— 归档记录（2026-11-22）

**结论**：零 run、零报告目录，且头注/文档自述与代码事实不符

- 归档依据：老板 2026-11-22 令（「对策略的实际绩效和代码实现进行核查，有问题的策略直接归档，归档要附带详细的问题描述」）+ `工作区\策略review_20261122\_criteria.md`。
- 归档方式：`git mv`/move 进 `examples/crypto/_retired/`，**不改一个字节**（sha 是准入证据绑定键，保留原字节便于追溯），声明文件与本记录同放。
- 原位置：`apps/strategy/examples/crypto/magic/crypto_magic_r5f.py`

## 1 绩效证据（读数 / 证据有效性）

- `报告\回测\crypto_magic_r5f` **目录不存在**，零 run。
- 文件内 A/B 表自报 MDD 21.82%（破线 1.41pp）——即按它自己的数也不合格。

## 2 代码实现问题（逐条带行号）

- docstring 首行抄成 `crypto_magic_r5e.py —— Magic R5 E 版…`（自称 r5e，实为 r5f）。
- 头注称「与 R5E 差异只有 `CONFIG['name']`」→ 实测不成立：1468 行 vs 1608 行、39 个差异块，含 `stop_px` 列与 `bar_path`（r5e 0 处 / r5f 19 处）、SQL 列差异；池 58 vs 57（r5e 少 ICPUSDT）。
- 无 NOTES.md。

## 3 为什么归档（而不是留着修）

- 零证据 + 自述失真：读者无法从文件本身判断它是什么、和 r5e 差在哪。

## 4 复活条件（要做什么才能重新注册）

- 先修文档（docstring/头注/差异表），再重跑全窗 + verdict；否则只作研究变体留在 versions。

## 5 未验证（本轮没做的核查）

- r5f 与 r5e 的逐笔差异归因（只做了结构级 diff，没跑双版本对拍）。

## 6 追溯

- 详细核查底稿：`工作区\策略review_20261122\findings_*.md`、`_evidence.json`、`_history.json`。
- 同批归档的策略见 `_retired/README.md`（2026-11-22 段）。
