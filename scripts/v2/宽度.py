# -*- coding: utf-8 -*-
r"""显示宽度 —— **全仓唯一的 Python 实现**（DEF-20261110-67 / 硬性约定三）。

为什么必须单一实现（出单证据）
------------------------------
2026-11-10 盘点（`工作区\功能与实现盘点_20261110\_工具\06_width_byte_parity.py`）实测：
全仓 12 份 Python 宽度函数 + 8 个 Rust `fn`，对同一组 24 条探针**只有 1 份**与终端真值全等；
其余三种错法各错一类：
· 不剥 ANSI ⇒ `\x1b[31m红色\x1b[0m` 算成 13 列（真值 4，多 9 —— 1 个转义序列被当 9 个可见字符）；
· 不判 combining ⇒ `e+U+0301` 算成 2（真值 1）；
· Rust 手写 EAW 区间摘要漏 U+2705 `✅`（EAW=W）⇒ 算 1（真值 2）。
同一张表在两个界面报出不同列宽比"列没对齐"更糟：读数不可复现。

口径（**冻结**：等于盘点脚本 `ref()`；改口径 = 改判据 = 需老板签字，整改方无权自改）
----------------------------------------------------------------------------------
1. ANSI CSI 序列 `ESC [ 参数 终止字母` **不占列** ⇒ 先剥除；
2. 组合字符（`unicodedata.combining(ch) != 0`）占 **0** 列（判断在 3 之前 ——
   存在既是 W/F 又是组合字符的码位，真值取 0）；
3. 东亚宽 / 全角（`unicodedata.east_asian_width(ch)` ∈ {`W`, `F`}）占 **2** 列；
4. 其余一律 **1** 列（含 Cf 格式符 `ZWJ`/`ZWSP`、变体选择符 `VS16`、区域指示符）。

⚠️ 已知限制（登记，不自行放宽）：本口径是**逐字符 EAW**，不是字素簇（UAX #51）口径 ——
`⚠️`(U+26A0+VS16) / `❤️` / `🇨🇳` 在真终端占 2 列，这里算 1/1/2；
`👨‍👩‍👧`（ZWJ 族）真终端 2 列，这里算 12（2+1+2+1+2+2+2）。
要改必须同时改 Rust 侧并对 4 条探针金标签字（`宽度对拍.py` 的 `GRAPHEME_GAP` 会打印这 4 条），
属"改判据"，见 `工作区\缺陷单清理_20261111\报告_B3_WIDTH.md` §已知限制。
本机 `unicodedata.unidata_version` = **15.1.0**；Rust 侧区间表由同一份数据生成（`宽度对拍.py --emit-tables`），
**两侧逐字节同源**，换 Python/Unicode 版本必须重生成表（对拍脚本会报表过期）。

用法
----
    from 宽度 import disp_width, pad, ljust, rjust, center, truncate, fit, strip_ansi

    print(f"{ljust('域', 14)}{rjust('文件', 8)}")   # 按列宽补空格；**不要**再写 f"{'域':<14}"
    print(truncate(长串, 40))                        # 超宽截断 + `…`（`…` 真值 1 列）

判据：`%PY% scripts\v2\质检\宽度对拍.py`（24 探针 · Python ⟷ Rust 逐字节相等且等于金标；
`--self-test` 含 4 条旧实现反例，反例必须红）。
"""

from __future__ import annotations

import re
import unicodedata

__all__ = [
    "ANSI_CSI",
    "strip_ansi",
    "char_width",
    "disp_width",
    "pad",
    "ljust",
    "rjust",
    "center",
    "truncate",
    "fit",
]

#: ANSI CSI（颜色/光标）：`ESC [ 参数 终止字母`。**与盘点脚本 `ref()` 逐字一致**（不改口径）。
ANSI_CSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

#: 东亚"宽/全角"两档（`A` 歧义宽按 1 算 —— 终端默认不吃歧义宽，见口径 4）。
_WIDE = frozenset(("W", "F"))

#: 口径版本号：Rust 侧区间表头写同一个值，对拍脚本比对（表与算法必须同代）。
WIDTH_SPEC = "eaw-wf2-combining0-ansi-strip/unidata-15.1.0"


def strip_ansi(s: str) -> str:
    """剥掉 ANSI CSI 序列（不占列）。无 `ESC` 时零拷贝返回。"""
    return ANSI_CSI.sub("", s) if "\x1b" in s else s


def char_width(ch: str) -> int:
    """单个码位的列宽：combining→0，EAW ∈ {W,F}→2，其余→1。"""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in _WIDE else 1


def disp_width(s: str) -> int:
    """字符串在终端占的列数（硬性约定三：中文按显示宽度对齐，不能用 `len()`）。"""
    if not s:
        return 0
    return sum(char_width(ch) for ch in strip_ansi(s))


def pad(s: str, width: int, align: str = "<") -> str:
    """按**列宽**补空格到 `width` 列；`align` ∈ `{"<", ">", "^"}`（语义同 `str.ljust/rjust/center`）。"""
    gap = int(width) - disp_width(s)
    if gap <= 0:
        return s
    if align == ">":
        return " " * gap + s
    if align == "^":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def ljust(s: str, width: int) -> str:
    """左对齐补到 `width` 列（替代 `f"{s:<N}"` 与 `s.ljust(N)`）。"""
    return pad(s, width, "<")


def rjust(s: str, width: int) -> str:
    """右对齐补到 `width` 列（替代 `f"{s:>N}"` 与 `s.rjust(N)`）。"""
    return pad(s, width, ">")


def center(s: str, width: int) -> str:
    """居中补到 `width` 列（替代 `s.center(N)`；余数偏左，同 `str.center`）。"""
    return pad(s, width, "^")


def truncate(s: str, width: int, ellipsis: str = "…") -> str:
    """按列宽截断；超宽时保留 `width - 宽(ellipsis)` 列再接 `ellipsis`（默认 `…` 占 1 列）。"""
    if width <= 0:
        return ""
    if disp_width(s) <= width:
        return s
    keep = width - disp_width(ellipsis)
    if keep <= 0:
        return ellipsis
    out: list[str] = []
    acc = 0
    for ch in strip_ansi(s):
        cw = char_width(ch)
        if acc + cw > keep:            # 宽字符越界就整字丢弃（不留半个字）
            break
        out.append(ch)
        acc += cw
    return "".join(out) + ellipsis


def fit(s: str, width: int, align: str = "<") -> str:
    """先截断到 `width` 列，再按 `align` 补齐 —— 表格单元格的常用组合。"""
    return pad(truncate(s, width), width, align)
