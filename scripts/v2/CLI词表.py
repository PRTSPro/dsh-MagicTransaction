# -*- coding: utf-8 -*-
r"""CLI 词表与别名表（2026-10-20 CLI 升级轮批 C）。

## 它管什么 / 不管什么

- **管**：新增旗标的**词形**（英文、小写、连字符）与**词根**；把中文旗标登记为 `LEGACY`（**永不改名**，
  见 `CLI接口规范` §5 只加不改）；给中文旗标提供**英文别名**（加法，不删旧的）。
- **不管**：不解析命令行、不校验取值 —— 那是 `_cli.guard` 与各脚本的事。本模块只有数据 + 判定函数，
  **无副作用**（stdin/stdout/文件都不碰），可被判据、文档生成器与脚本安全 import。

## 为什么需要它

存量 16 个入口有中文旗标（`--日期` `--起` `--止` `--补漏` `--只做md` `--引擎` `--忽略锁` …），
契约冻结**不许改名**；但如果不约束新增，词表只会越来越乱。判据 F14 因此这样定：

  1. **存量**：出现在 `LEGACY_CJK` / `RETIRED_CJK` 里的中文旗标 → 不判（登记即豁免，理由=冻结）；
  2. **新增**：任何**不在**上面两张表里的中文旗标 → **红**（要么改英文，要么先登记进本表并由老板拍板）；
  3. 英文旗标必须是 `[a-z][a-z0-9-]*`（不许下划线/大写/中英混拼）→ 红；
  4. 别名（`ALIASES`）里的英文名 → 只做**文档提示**，不强制脚本实现（实现由批 C 的采纳清单推进）。

## 怎么加

- 新增中文旗标（几乎总是错的）⇒ 先说服老板，再往 `LEGACY_CJK` 加条目（带说明）；
- 新增别名 ⇒ 往 `ALIASES` 加 `中文旗标: 英文别名`；脚本实现别名时**两个都要进白名单**。
"""
from __future__ import annotations

import re

#: 规范旗标词形：小写英文字母开头，只含小写字母/数字/连字符（`--dry-run` / `--no-raw` / `--start`）
CANON = re.compile(r"--[a-z][a-z0-9-]*\Z")

#: 中文旗标（含汉字即算；用于 F14 判"新增了非登记的中文旗标"）
CJK = re.compile(r"--[^\s]*[\u4e00-\u9fa5]")

#: 存量中文旗标登记（**冻结**：契约"只加不改"，改名属于破坏性变更，需老板拍板）
#: 键 = 旗标；值 = 所属入口（多入口用 `、` 连接）
LEGACY_CJK: dict[str, str] = {
    "--日期": "分钟腾讯日更、复权因子落地、指数日线腾讯",
    "--起": "公告事件派生、公告日更、财务公告流、财务数据落地、A股制度与流动性实测",
    "--止": "公告PDF归档、公告事件派生、公告日更、财务公告流、财务数据落地、A股制度与流动性实测",
    "--补漏": "公告PDF归档、公告日更、复权因子落地、研报日更、财务数据落地",
    "--清理": "公告PDF归档",
    "--允许缺日": "公告事件派生",
    "--验证": "公告事件派生、分钟腾讯日更、指数日线腾讯、财务公告流",
    "--只做md": "公告日更",
    "--只索引": "公告日更",
    "--间隔": "公告日更",
    "--校准": "复权因子xdxr",
    "--样本数": "复权因子xdxr",
    "--每标的": "复权因子xdxr",
    "--落地事件": "复权因子xdxr",
    "--重算自": "复权因子xdxr",
    "--限": "复权因子xdxr",
    "--回补": "指数日线腾讯",
    "--引擎": "知识库入库",
    "--忽略锁": "知识库入库",
    "--排除": "知识库入库",
    "--摘要字数": "知识库入库",
    "--更新": "知识库入库",
    "--源": "知识库入库",
    "--目标": "知识库入库",
    "--名称": "知识库源存档",
    "--存档目录": "知识库源存档",
    "--最小字数": "知识库源存档",
    "--超时": "知识库源存档",
    "--回填": "财务免费源日更",
    "--期": "财务免费源日更",
    "--重建视图": "财务免费源日更",
    "--报表": "财务指标工厂",
}

#: **退役词条**（2026-11-11，DEF-20261110-27）：所属入口**全部已退役**的中文旗标。
#:
#: 为什么单列而不是直接删：这些脚本还在树上（默认 rc=2 拒跑），它们的 `_KNOWN_FLAGS` 里还写着这些
#: 汉字 —— 直接删词条会让 F14 把退役脚本判成"新增中文旗标"。所以口径是**跟着入口一起退场**：
#:   · 词条留在这里 ⇒ F14 仍视为"已登记"，不产生假红；
#:   · 判据 F22 盯着「词条所属入口必须都 `retired=True`」+「在役入口不许用这些旗标」
#:     + 「LEGACY_CJK 里不许留全退役的词条」⇒ 退场是**搬一次、有判据**，不是靠记忆。
#: 新增方式：脚本退休时把它的词条从 `LEGACY_CJK` **搬**到这里（值填入口名，与注册表 `verb` 一致）。
RETIRED_CJK: dict[str, str] = {
    "--回溯天数": "日切片落地",
    "--强制日": "日切片落地",
    "--增量": "财务数据落地",
    "--注册视图": "财务数据落地",
    "--表": "财务数据落地",
}

#: 中文旗标 → 英文别名（**加法**：两个都接受才算实现；只为让 Agent 少踩坑）
ALIASES: dict[str, str] = {
    "--日期": "--date",
    "--起": "--start",
    "--止": "--end",
    "--补漏": "--backfill",
    "--清理": "--prune",
    "--允许缺日": "--allow-gap-days",
    "--验证": "--verify",
    "--间隔": "--interval",
    "--回溯天数": "--back-days",
    "--强制日": "--force-day",
    "--引擎": "--engine",
    "--忽略锁": "--ignore-lock",
    "--排除": "--exclude",
    "--摘要字数": "--summary-chars",
    "--源": "--src",
    "--目标": "--dst",
    "--存档目录": "--archive-dir",
    "--超时": "--timeout",
    "--回填": "--refill",
    "--期": "--period",
    "--报表": "--report",
    "--增量": "--incremental",
    "--表": "--table",
}

#: 推荐词根（**新**旗标尽量从这里选；判据只做提示，不强制 —— 语义要贴业务）
CANON_ROOTS: tuple[str, ...] = (
    "--json", "--dry-run", "--yes", "--force", "--limit", "--days", "--date", "--start", "--end",
    "--only", "--out", "--db", "--codes", "--symbols", "--market", "--freqs", "--verify",
    "--no-verify", "--self-test", "--max-files", "--budget", "--pause", "--allow-partial",
)


def is_canonical(flag: str) -> bool:
    """英文旗标是否合规（小写 + 连字符）。"""
    return bool(CANON.match(flag))


def owners(entry_names: str) -> list[str]:
    """把 `LEGACY_CJK` / `RETIRED_CJK` 的"所属入口"值拆成名字列表（`、` 分隔）。"""
    return [s.strip() for s in str(entry_names).split("、") if s.strip()]


def classify(flag: str) -> str:
    """`canonical` / `legacy-cjk` / `new-cjk` / `bad-shape`。

    `RETIRED_CJK` 里的词条也归 `legacy-cjk`：它们**已登记**（所属入口确用过），只是入口退役了 ——
    F14 因而不产生假红，退场由 F22 单独判（词条必须跟着入口走，别留在 LEGACY_CJK）。
    """
    if CJK.match(flag):
        return "legacy-cjk" if (flag in LEGACY_CJK or flag in RETIRED_CJK) else "new-cjk"
    return "canonical" if is_canonical(flag) else "bad-shape"


def violations(flags) -> list[tuple[str, str]]:
    """给定一批旗标，返回 [(flag, 分类)] 里的**硬违规**（new-cjk / bad-shape）。"""
    return [(f, classify(f)) for f in flags if classify(f) in ("new-cjk", "bad-shape")]


def alias_of(flag: str) -> str:
    return ALIASES.get(flag, "")
