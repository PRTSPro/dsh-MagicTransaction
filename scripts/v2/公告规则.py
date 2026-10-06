# -*- coding: utf-8 -*-
r"""公告域口径层（Python 侧，纯规则；正本 = 本文件）。

为什么单开一层：公告域现在有两个消费方 ——
  · `scripts\v2\落地\公告日更.py`（拉全量 → ducklake_ann.ann_master）
  · `scripts\v2\落地\公告事件派生.py`（ann_master → ducklake_fin.ann_forecast/express/disclosure）
两侧必须用**同一套**标题口径，否则"派生结果与源不一致"会说不清是谁的错。
按项目分层原则：口径在 Python、长期计算在 Rust；本文件只放纯函数与常量（无 IO、无网络）。
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------- 代码 / 文本
def suffix(code: str) -> str:
    """6 位代码 → ts_code 后缀。

    北交所 920 段必须**先于**「9 开头 → SH」判断（沪 B 也是 9 开头，实测会串）。
    """
    if not code:
        return ""
    if code.startswith("92"):
        return "BJ"
    return "SH" if code.startswith(("6", "9")) else ("BJ" if code.startswith(("4", "8")) else "SZ")


def clean_title(t: str) -> str:
    """剥巨潮标题里的 <em> 高亮标签（全文检索接口会带）。"""
    return re.sub(r"</?em>", "", t or "").strip()


# ---------------------------------------------------------------- 报告期解析
_PERIOD_RE = re.compile(r"(20\d{2})年?(第[一二三四]季度|半年度|中期|年度)")


def parse_period(title: str):
    """标题 → 报告期 end_date：2026年半年度报告 → ('20260630', '半年报')。

    ⚠️ 2026-10-05 修复（沿用 财务公告流.py 的 FIX-VERIFY-01）：原实现只认 一/半/三，
    「第二季度」落到 else 被标成「年报 20261231」。二季度=0630、四季度=1231。
    """
    m = _PERIOD_RE.search(title or "")
    if not m:
        return None, None
    y, kw = m.group(1), m.group(2)
    if "一" in kw:
        return f"{y}0331", "一季报"
    if "二" in kw:
        return f"{y}0630", "半年报"
    if "半" in kw or "中期" in kw:
        return f"{y}0630", "半年报"
    if "三" in kw:
        return f"{y}0930", "三季报"
    if "四" in kw:
        return f"{y}1231", "年报"
    return f"{y}1231", "年报"


_FTYPE_RE = re.compile(r"(扭亏为盈|预增|预减|扭亏|首亏|续盈|续亏|略增|略减)")


def ftype_of(title: str) -> str | None:
    """标题 → 业绩预告类型（标题里没有就返回 None，数值以 PDF/东财源为准）。"""
    m = _FTYPE_RE.search(title or "")
    return m.group(1) if m else None


# ---------------------------------------------------------------- 投影规则（→ fin 三表）
# 与旧 `财务公告流.py` 的 KEYWORDS 一一对应（下游契约不变）：
#   业绩预告 → ann_forecast / 业绩快报 → ann_express / 四类定期报告 → ann_disclosure
FORECAST_KEY = "业绩预告"
EXPRESS_KEY = "业绩快报"
REGULAR_KEYS = ("第一季度报告", "半年度报告", "第三季度报告", "年度报告")

#: 标题噪音：说明会/英文版/取消/撤回 —— 都不是事件本体（沿用旧口径）
NOISE = re.compile(r"说明会|英文|取消了?|撤回")

#: 独立「业绩预告公告」判定：巨潮上大量"预告信息"藏在招股说明书/半年报里，
#: 关键词流抓不到（实测 2026 前三季度预告：东财口径 50 家、关键词流只命中 4 家）。
FORECAST_TITLE = re.compile(r"业绩预告")


def is_regular_report(title: str) -> bool:
    return any(k in (title or "") for k in REGULAR_KEYS)


def regular_report_row(title: str):
    """定期报告标题 → (end_date, report_type)；不满足「披露日 > 报告期」的不变量时返回 None。

    🔴 不变量：ann_date > end_date —— 定期报告不可能在报告期结束前披露。
    实测库内曾有 32 条违反（发行保荐书/中期报告被错标成「年报 20261231」），
    接替 tsh_disclosure_date 就是 PIT 前视 ⇒ 一律丢弃（宁缺勿错）。
    """
    end, name = parse_period(title)
    if not end:
        return None
    return end, name


# ---------------------------------------------------------------- 正文 markdown 范围
#: 默认（scope='key'）要抽正文的：定期报告 + 事件类公告 —— AI 真正会读的东西。
#: `all` = 全量（高峰日 1,463 份定期报告 × 数 MB PDF，抓取成本按小时计）；
#: `none` = 只建索引不抽正文。
MD_KEY = re.compile(
    r"(年度报告|半年度报告|季度报告|业绩预告|业绩快报|业绩预增|业绩预减|"
    r"分红|派息|利润分配|回购|股权激励|员工持股|重大合同|中标|框架协议|"
    r"诉讼|仲裁|退市风险|要约|重组|收购|停牌|复牌)")
#: 噪音：不是事件本体的（英文版/摘要/取消/说明会…），建索引但不抽正文
#: 2026-10-05 实测补充（21 天 2.7 万条真实公告上量化）：命中里 **回购类占 45%**，
#: 其中「前十名股东持股信息」109 条、「回购…进展」504 条、「法律意见书」153 条
#: 都是**例行/衍生披露** —— 全收进来会让 md 层 18% 的抓取预算花在没人读的文书上。
#: 排除后剩下的是「回购方案/报告书、业绩预告/快报、定期报告正文、诉讼/重组/收购」等真事件。
MD_NOISE = re.compile(r"(英文|English|摘要|已取消|取消|撤回|补充更正|更正公告|问询函的回复|"
                      r"说明会|路演|网络投票|提示性公告$|"
                      r"前十名股东|回购(?:股份)?[^，。]{0,6}进展|法律意见书)")


def md_wanted(title: str, scope: str = "key") -> bool:
    """标题是否属于 markdown 抽取范围（scope ∈ key|all|none）。"""
    if scope == "none":
        return False
    if scope == "all":
        return True
    t = title or ""
    return bool(MD_KEY.search(t)) and not bool(MD_NOISE.search(t))
