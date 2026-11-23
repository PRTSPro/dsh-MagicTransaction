# crypto_bear_rally_fade_d1 —— 归档记录（2026-11-22）

**结论**：风险线两倍（MDD 42.25%）+ 声明的出场语义实测不成立 + 现有 run 与声明参数不同

- 归档依据：老板 2026-11-22 令（「对策略的实际绩效和代码实现进行核查，有问题的策略直接归档，归档要附带详细的问题描述」）+ `工作区\策略review_20261122\_criteria.md`。
- 归档方式：`git mv`/move 进 `examples/crypto/_retired/`，**不改一个字节**（sha 是准入证据绑定键，保留原字节便于追溯），声明文件与本记录同放。
- 原位置：`apps/strategy/examples/crypto/bear_rally_fade/crypto_bear_rally_fade_d1.py`

## 1 绩效证据（读数 / 证据有效性）

- 最长全窗（1763 天）：夏普 1.0812 / MDD **42.25%**（超线 21.84pp）/ 同池 alpha 54.84%。
- 该 run 的 `params_override={"sl":0.25,"lev":2.0}` ⇒ 记录的是 **2× 杠杆 + 25% 止损**，不是文件声明的「15% 硬止损 × 1×」。
- **文件声明的现行默认（1× + 15% 止损）没有任何 run** ⇒ 正式版本本身无证据。

## 2 代码实现问题（逐条带行号）

- DEF-20261103-19（`exit_semantics=span_union`）：`sl=0.20` 的止损线会被连续触发的 span 并集一路抬高 ⇒ **声明的那条止损线在实际路径上不触发**，单笔最差 −55.7%；回归判据 `test_bear_rally_fade_consecutive.py` 的 `DECLARED_SEMANTICS_HOLDS=False` 就是这件事。
- HEAD blob 与当前文件的 `_signal_sql` **逐字节相同（3432 B）** ⇒ sha 不符只是新增 3 个声明键；但旧扁平路径**从未进 git**，三个 sha 互异、run 字节不可复原 ⇒ 读数无法与任一版本严格绑定。

## 3 为什么归档（而不是留着修）

- 风险线两倍 + 声明的止损不可依赖 + 声明默认无证据，三条同时成立。

## 4 复活条件（要做什么才能重新注册）

- 修 span 并集下的止损语义（或在文件里明确写「无止损、靠到期」）→ 用声明默认重跑全窗 → MDD 进线 + verdict 三线全过 → 补 NOTES。

## 5 未验证（本轮没做的核查）

- 2× override 那档的逐笔路径（只有汇总数）；span 并集下真实止损触发率（只有单笔最差值）。

## 6 追溯

- 详细核查底稿：`工作区\策略review_20261122\findings_*.md`、`_evidence.json`、`_history.json`。
- 同批归档的策略见 `_retired/README.md`（2026-11-22 段）。
