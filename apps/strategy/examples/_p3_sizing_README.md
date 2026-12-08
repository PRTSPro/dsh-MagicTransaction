# P3/P4 仓位协议迁移台账（`p3_sizing_ledger.json` 的说明）

> 缺陷单：`DEF-20261110-94`（weight 协议迁移率）。**本目录的策略文件不靠"读一眼"判迁移**，
> 一律以台账为准：`apps\strategy\p3_sizing_ledger.json`。

## 怎么查

```powershell
# 1) 重新扫描 + 生成台账（行为分类，不是 rg 字面命中）
E:\A-data\.venv\Scripts\python.exe 工作区\缺陷单清理_20261130\_gen_p4_ledger.py

# 2) 只校验：台账 ↔ 实测逐条一致 + 100% 文件都有显式结论
E:\A-data\.venv\Scripts\python.exe 工作区\缺陷单清理_20261130\_gen_p4_ledger.py --check
```

分类真相 = `工作区\功能与实现盘点_20261110\_工具\scan_p4_sizing.py`（看 `CONFIG.params` /
signals 列 / manage 是否调 `target_weight`）。**不要用 `rg -l "size_fraction"` 当迁移率**：
命中的多数是注释、ARCHIVE.md、`.spec.json` 或 `_retired\`/`versions\` 里的归档。

## 台账里的结论（每份策略都有且只有一条）

| decision | 含义 | 处理 |
|:--|:--|:--|
| `migrated` | 已按 P4 weight 表达（`target_weight()` 或 signals 产出 `weight` 列） | 无需动作 |
| `kept_qty` / `kept_frac` | 显式 `qty`（整手/股数）或 `frac`（现金比例）——**有意的定仓语义** | 保持，不算"未迁" |
| `retired` / `version_snapshot` | `_retired\` 归档 / `versions\` 历史快照 | 不迁 |
| `p3_not_migrate` | 本域无 weight 能力（期货 `FutDecision` 5 字段；`10-95` 已登记不做） | 继续用 `qty`/`frac` |
| `pending_signature` | **迁移会改变全部历史读数**（逐笔 `size_fraction` 扣减 → `权益×target_weight`）⇒ 属口径变更 | 等老板签字；未签前保持原样，且**不得**拿两种口径的读数做跨口径比较 |

## 当前读数（台账生成时）

`71` 个 `examples\**\*.py`：`_retired` 21 ⇒ 在役 50（其中 `versions\` 快照 16）。
在役 weight **29/50**（再排除版本快照 = 20/34）；`pending_signature` 9 份（A 股三大生产策略
`b2_managed` / `b2_lowvol` / `payoff_short_ashare` 都在内 —— 迁移=改口径，需签字）。
**分母漂移**：出单时是 60/49，之后 examples 新增；acceptance 文字不改（D6），读数以台账为准。
