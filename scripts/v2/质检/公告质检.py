# -*- coding: utf-8 -*-
r"""
公告域质检（ducklake_ann，2026-10-05 新增）
==============================================
与 A 股 T 系列、加密 C 系列**并列成域**（已挂 `门禁.py`）。契约同源：

    --json → {"verdict": "PASS|WARN|FAIL", "checks": [...], "failed": N, "notes": [...]}
    FAIL → 退出码 1（可作门禁）；WARN → 退出码 0 但列出

检查项（全离线，不打网络）：

    A1 表齐备与非空        ann_master / ann_import_log / ann_md_index 都在且有行
    A2 ann_id 唯一性       全表 count(*) == count(distinct ann_id)
                          （DuckLake 无 PK/UNIQUE ⇒ 唯一性只能在应用层判，这条是防线）
    A3 逐日账本完整性      import_log 中最近 N 天的 ok 比例；partial/fail 逐日列出
                          （基准是**库内最新公告日**，不是"今天"——假期/静默期不误报）
    A4 正文 markdown 落地  索引里 status='ok' 的行必须真有非空文件且带 front-matter；
                          关键范围公告未生成 md 的积压数**进判读**（DEF-20261103-16）：
                          > `A4_PENDING_WARN`(500) ⇒ WARN；> `A4_PENDING_FAIL`(5,000) ⇒ FAIL；
                          积压算不出来（异常）⇒ WARN（**不许静默当绿**）。
                          两条线的出处 = 生成预算 / 净追赶速率实测，见下面常量注释。
                          ❌ 旧文案「重跑 --md 会重试」是**错的**：`--md` 开关 2026-10-06 已删
                          （`公告日更.py` 头注释，传了 rc=2）；补正文用
                          `公告日更.py --起 D --止 D --md-scope key --md-limit N`（按日期窗口）。
    A5 派生一致性          以 ann_master 重放投影规则，与 fin 三表在**有覆盖的窗口**比对：
                          fin 有而投影无 ⇒ FAIL（不可复现的行）；投影有而 fin 无 ⇒ WARN（未跑派生）
    A6 基线对账            ann_forecast/express 的公告日命中 tsh_forecast/express 冻结基线
                          （提示级；口径本身不同，低命中只说明该窗口基线未覆盖）
    A7 注册表同构          lakedb.LAKES / main.rs::LakeSpec / backup.rs::LAKE_DIRS **三处都要有 ann**
                          （漏 backup.rs 最隐蔽：数据层锚点看不见公告库 ⇒ 不触发自动备份）
                          + A7b 用 release 二进制端到端确认（制品陈旧只记 WARN）
    A8 PDF 归档覆盖率     `land\公告PDF归档.py`（深度解析源料层）**零载体** ⇒ 至少让"跑没跑"看得见：
                          索引条数 / 状态分布 / 磁盘实存份数 / 近 30 天公告的归档覆盖率。
                          **只报不判**（存储按季滚动 ⇒ 全库覆盖率天然低，硬判就是恒红假阳）；
                          唯一软线 = 近 30 天一份都没归档 ⇒ WARN（工具已停跑）。DEF-20261110-86

用法：
    python 公告质检.py                 # 全检（秒级）
    python 公告质检.py --days 60       # 账本判据回看天数（缺省 30）
    python 公告质检.py --json
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

V2 = Path(__file__).resolve().parent.parent            # scripts\v2
sys.path.insert(0, str(V2))
sys.path.insert(0, str(V2 / "落地"))

from _cli import guard_argv                            # noqa: E402
from lakedb import lake_attach                         # noqa: E402  （A7 已改走 注册表同构判据.probe_key，不再直接摸 LAKES）
from 路径 import ROOT as _ROOT                          # noqa: E402

_KNOWN_FLAGS = ("--json", "--help", "--days", "--self-test")
CMD = "公告质检"
MD_ROOT = Path(r"E:\A-data\ann_md")


def out(s: str) -> None:
    """诊断走 stderr；envelope 走 stdout（与加密质检同约定）。"""
    print(s, file=sys.stderr, flush=True)


class Report:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, cid: str, name: str, status: str, detail: str = "") -> None:
        self.checks.append({"id": cid, "name": name, "status": status, "detail": detail})
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}.get(status, "?")
        out(f"  {mark} {cid} {name}" + (f" —— {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "FAIL")

    @property
    def warned(self) -> int:
        return sum(1 for c in self.checks if c["status"] == "WARN")

    @property
    def verdict(self) -> str:
        if self.failed:
            return "FAIL"
        return "WARN" if self.warned else "PASS"


def connect():
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    lake_attach(con, "ann", alias="ann", ro=True, use=False)
    lake_attach(con, "fin", alias="fin", ro=True, use=False)   # A5/A6 要与派生结果对账
    return con


def q1(con, sql, params=None):
    return con.execute(sql, params or []).fetchone()


# ---------------------------------------------------------------- A1
def a1_tables(con, rep: Report) -> None:
    want = ["ann_master", "ann_import_log", "ann_md_index"]
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_catalog='ann'").fetchall()}
    missing = [t for t in want if t not in have]
    if missing:
        rep.add("A1", "表齐备与非空", "FAIL",
                f"缺表 {missing}（先跑 落地\\公告日更.py 建库）")
        return
    empty = [t for t in want if q1(con, f"SELECT count(*) FROM ann.{t}")[0] == 0]
    if empty:
        rep.add("A1", "表齐备与非空", "FAIL",
                f"空表 {empty} —— 表在但零行（先跑 落地\\公告日更.py）")
    else:
        n = q1(con, "SELECT count(*) FROM ann.ann_master")[0]
        rep.add("A1", "表齐备与非空", "PASS", f"3 张表均有数据（ann_master {n:,} 行）")


# ---------------------------------------------------------------- A2
def a2_unique(con, rep: Report) -> None:
    n, nu = q1(con, "SELECT count(*), count(DISTINCT ann_id) FROM ann.ann_master")
    if n != nu:
        rep.add("A2", "ann_id 唯一性", "FAIL",
                f"重复 {n - nu} 条（{n:,} 行 / {nu:,} 唯一）—— 重跑对应窗口自愈")
    else:
        rep.add("A2", "ann_id 唯一性", "PASS", f"{n:,} 行全部唯一")


# ---------------------------------------------------------------- A3
#: 源侧可回补窗口（天）：巨潮只保留 ~11 天（`.agents\docs\投资系统总纲.md` 的
#: 「ann 历史不可重建」实测 7.52%）⇒ 早于这个窗口的缺口**物理不可回补**，
#: 再写「重跑自愈」就是骗人（DEF-20261026-24 §3）。取 14 = 11 + 余量。
ANN_RECOVER_DAYS = 14


def a3_ledger(con, rep: Report, days: int = 0) -> None:
    """A3 逐日账本完整性 —— **全历史**，只对**未登记**缺口报警。

    🔴 2026-10-26 重写（DEF-20261026-24）：旧实现 `LIMIT days`（缺省 30）⇒ **只覆盖最近 30 天**，
    8 月那 5 天（合计永久缺 3,282 条）**完全不进判据**；而且它对所有非 ok 日一视同仁地
    写「重跑 公告日更.py 对应窗口自愈」—— 对源侧窗口外的日子，那句话**物理不可兑现**。

    新口径（三条，全部是**变严**）：
      1. **覆盖全历史**：不再按天数截断（`--days` 保留只为兼容，语义变成"仅用于文案"）；
      2. **按可回补性分档**：公告日 ≥ 今天−`ANN_RECOVER_DAYS` ⇒ 可回补（重跑自愈**成立**）⇒ WARN；
         更早 ⇒ **不可回补** ⇒ 必须登记进 `_state\缺口账本\ann.json`，未登记/open/过期 ⇒ **FAIL**；
      3. **只对未登记的红**：已登记（accepted/known 且在复核期内）⇒ 报数不判红；
         登记了但本次测不到该缺口 ⇒ **陈旧登记**（WARN，提示摘除，防账本变永久静音开关）。
    """
    from _缺口账本 import judge, summary                      # noqa: PLC0415

    last = q1(con, "SELECT max(ann_date) FROM ann.ann_import_log")[0]
    if not last:
        rep.add("A3", "逐日账本完整性", "FAIL", "ann_import_log 没有任何记录")
        return
    n_all = q1(con, "SELECT count(*) FROM ann.ann_import_log")[0]
    rows = con.execute(
        """SELECT CAST(ann_date AS VARCHAR), status, src_total, n_rows, note
           FROM ann.ann_import_log WHERE status <> 'ok' ORDER BY ann_date""").fetchall()
    if not rows:
        # ⚠️ **不许在这里提前返回**：账本里的"陈旧登记"恰恰只在**没有缺口**时才能被发现
        # （2026-10-26 自检 ⑤ 当场抓到过这个 bug：全 ok 时直接 PASS ⇒ 陈旧条目永远没人清）。
        lg0 = judge("ann", [])
        if lg0["stale"]:
            rep.add("A3", "逐日账本完整性", "WARN",
                    f"全历史 {n_all:,} 天账本**全部 ok**，但缺口账本里有 **{len(lg0['stale'])} 条陈旧登记**"
                    f"（{lg0['stale'][:6]}）—— 缺口已补上就**摘除**条目，"
                    f"否则账本会变成永久静音开关")
        else:
            rep.add("A3", "逐日账本完整性", "PASS",
                    f"全历史 {n_all:,} 天账本**全部 ok**（基准=库内最新日 {last}）")
        return
    today = time.strftime("%Y%m%d")
    recover_lo = time.strftime("%Y%m%d", time.localtime(
        time.mktime(time.strptime(today, "%Y%m%d")) - ANN_RECOVER_DAYS * 86400))

    hard, soft = [], []          # hard = 物理不可回补（进账本）；soft = 可回补（WARN）
    for d, st, src, n, note in rows:
        d8 = str(d or "").replace("-", "")[:8]
        miss = (int(src or 0) - int(n or 0)) if src is not None and n is not None else None
        item = (d8, str(st), (n or 0), (src or 0), miss)
        (hard if d8 and d8 < recover_lo else soft).append(item)
    lg = judge("ann", [x[0] for x in hard])
    bad = list(lg["unregistered"]) + list(lg["open"]) + [k for k, _ in lg["expired"]]
    n_hard_miss = sum((x[4] or 0) for x in hard)
    det = (f"全历史 {n_all:,} 天账本：ok {n_all - len(rows):,} / 非 ok {len(rows)}"
           f"（其中**不可回补** {len(hard)} 天、合计缺 {n_hard_miss:,} 条；"
           f"可回补 {len(soft)} 天）")
    if soft:
        det += ("；可回补（源侧窗口内，重跑 公告日更.py 对应窗口**真的**会自愈）："
                + "、".join(f"{d}({n}/{s})" for d, _st, n, s, _m in soft[-5:]))
    if lg["error"]:
        det += f"；⚠ 缺口账本不可用（{lg['error']}）⇒ 按未登记处理"
    if bad:
        rep.add("A3", "逐日账本完整性", "FAIL",
                det + "；**不可回补且未登记/过期**：" + "、".join(bad[:8])
                + f"（合计 {n_hard_miss:,} 条）—— 源侧只留 ~11 天，这些日子**补不回来**；"
                  f"处置：① 若确认永久丢失 → 登记进 `_state\\缺口账本\\ann.json`（域 ann，键=公告日，"
                  f"须填 理由/可回补窗口=不可回补/复核日/判据=公告质检A3）；"
                  f"② 登记后 A3 只报数不判红；③ 缺口真被补上后**必须摘除**条目（否则 A3 报陈旧登记）")
    elif lg["stale"]:
        rep.add("A3", "逐日账本完整性", "WARN",
                det + f"；⚠ **陈旧登记** {len(lg['stale'])} 天（账本里有、本次不缺口）："
                + "、".join(lg["stale"][:6]) + " —— 已补上就**摘除**该条目（否则账本变成永久静音开关）")
    elif soft:
        rep.add("A3", "逐日账本完整性", "WARN", det + " —— 重跑 公告日更.py 对应窗口自愈")
    else:
        rep.add("A3", "逐日账本完整性", "PASS",
                det + "；" + summary(lg) + " —— 缺口已登记（登记不等于可修，见账本理由）")


# ---------------------------------------------------------------- A4
#: A4「关键范围正文积压」的判读线（DEF-20261103-16）。**两条线的出处都是实测，不是拍脑袋**：
#:
#: WARN `A4_PENDING_WARN = 500` —— 出处 = **单次生成预算**：
#:   `公告日更.py` 的 `--md-limit` 默认 **300 条/次**（`公告日更.py:1699` 的 `val("--md-limit",
#:   "300")`），且正文生成**按日期窗口**跑（`do_markdown(con, days, …)`，取候选按新→旧）。
#:   积压 > 500 ⇒ **一次满预算跑清不掉**（>1.6 次）⇒ 已经构成**跨天欠账**，人该看一眼。
#:
#: FAIL `A4_PENDING_FAIL = 5000` —— 出处 = **净追赶速率**（实测 2026-11-04）：
#:   · 关键范围正常公告日新增 **100~170 条/日**（实测 2026-10-12~10-22 九个公告日：
#:     105/124/131/121/32/163/126/171 = 均值 ~122；10-23~10-31 的 800~1,466 是回填期，不计入稳态）；
#:   · 生成预算 = 日更一天一次 × 300 条 ⇒ 净追赶 ≈ 300 − 130 ≈ **170 条/天**；
#:   · 5,000 条 ÷ 170/天 ≈ **29 天**（且 = 16.7 次满预算）⇒ 一个月都清不完 = **结构性落后**，
#:     新数据永远排不到正文 ⇒ 判红（此时下游事件派生/知识库对这批公告**没有正文可读**）。
#: 当前实测（2026-11-04）：关键范围 21,857 条 / 已生成 17,124 / 待生成 **4,733（21.7%）**
#: ⇒ 落在 WARN 带（未过 FAIL 线）。⚠️ **趋势判据（连续 N 天不减 ⇒ 升一级）未实现**：
#: 它要一份积压台账（有状态），本轮只做无状态的绝对线；缺口登记在缺陷单回执里。
A4_PENDING_WARN = 500
A4_PENDING_FAIL = 5000


def a4_level(*, n_pending: int, n_fail: int) -> str:
    """**纯函数**（`--self-test` 覆盖）：A4 的三态规则 —— 让积压真正进判读。

    🔴 为什么单独提成纯函数（DEF-20261103-16）：旧实现的 `n_pending` **只进 detail 字符串**，
    verdict 恒 PASS（docstring 写着 WARN，实现给 PASS ⇒ 文案与判读相反）。提成纯函数后，
    规则本体可被 `--self-test` 用夹具钉住 —— 谁把积压从判读里摘掉，自检当场红。

    规则（只许加严，不许放宽）：
      · `n_fail > 0`  ⇒ WARN（既有语义：有失败项，可重试；**不改**）
      · `n_pending < 0`（积压算不出来）⇒ **WARN**（fail-closed：算不出**不许**当绿）
      · `n_pending > A4_PENDING_FAIL`  ⇒ FAIL
      · `n_pending > A4_PENDING_WARN`  ⇒ WARN
      · 否则 PASS
    """
    if n_fail:
        return "WARN"
    if n_pending < 0:
        return "WARN"
    if n_pending > A4_PENDING_FAIL:
        return "FAIL"
    if n_pending > A4_PENDING_WARN:
        return "WARN"
    return "PASS"


def a4_markdown(con, rep: Report) -> None:
    n_ok, n_fail, n_empty, n_gone = q1(con, """SELECT count(*) FILTER (WHERE status='ok'),
                                             count(*) FILTER (WHERE status='failed'),
                                             count(*) FILTER (WHERE status='empty'),
                                             count(*) FILTER (WHERE status='gone')
                                      FROM ann.ann_md_index""")
    missing, bad_fm = [], []
    # 🔴 **全量核**（2026-10-06 修）：原先 `LIMIT 200` ⇒ 2,500 条 ok 只核 8%，与文案
    # "索引里 status='ok' 的行**必须**真有非空文件"不符（抽样冒充全量是判据撒谎）。
    # 2,500 次 stat ≈ 1~2 秒，代价可忽略。
    for aid, path in con.execute(
            "SELECT ann_id, md_path FROM ann.ann_md_index WHERE status='ok'").fetchall():
        p = Path(path) if path else None
        if not p or not p.exists() or p.stat().st_size == 0:
            missing.append(aid)
            continue
        if len(missing) + len(bad_fm) < 5:
            head = p.read_bytes()[:64].decode("utf-8", "replace")
            if not head.startswith("---"):
                bad_fm.append(aid)
    if missing or bad_fm:
        rep.add("A4", "正文 markdown 落地", "FAIL",
                f"索引称 ok 但文件缺失/空 {len(missing)} 个{missing[:3]}；"
                f"front-matter 异常 {len(bad_fm)} 个{bad_fm[:3]}")
        return
    # 范围内的 md 积压（关键范围 = 公告规则.md_wanted）
    # 🔴 2026-11-04（DEF-20261103-16）：积压数**从「只印详情」改成「进判读」** —— 判词由
    # `a4_level()` 决定，阈值常量出处见上面 `A4_PENDING_WARN/FAIL` 的注释。
    # 同时把**积压按公告日**列出来：正文生成按日期窗口跑（`--起/--止`），
    # 不列日子就只给一个总数，处置时还得自己反查（实测今天积压集中在 13 个公告日）。
    sys.path.insert(0, str(V2))
    n_key_total, pend_days = -1, []
    try:
        from 公告规则 import md_wanted
        cand = con.execute(
            """SELECT m.ann_id, m.title, CAST(m.ann_date AS VARCHAR) AS d
               FROM ann.ann_master m
               LEFT JOIN ann.ann_md_index i ON i.ann_id = m.ann_id
               WHERE i.ann_id IS NULL OR i.status NOT IN ('ok', 'empty', 'gone')""").fetchdf()
        n_pending = sum(1 for t in cand["title"] if md_wanted(t, "key"))
        # 比重需要分母（关键范围**全部**公告，含已生成的）—— 157k 标题跑一遍实测 0.07 秒
        n_key_total = sum(1 for (t,) in con.execute(
            "SELECT title FROM ann.ann_master").fetchall() if md_wanted(t, "key"))
        day_hit: dict[str, int] = {}
        for t, d in zip(cand["title"], cand["d"]):
            if md_wanted(t, "key"):
                k = str(d or "").replace("-", "")[:8]      # ann_date 有 8 位与带横线两种写法
                day_hit[k] = day_hit.get(k, 0) + 1
        pend_days = sorted(day_hit.items())
    except Exception as e:                            # noqa: BLE001
        n_pending = -1
        out(f"  · A4 积压计算跳过：{str(e)[:80]}")
    # `empty` = PDF 无文本层（扫描件）：文件在、front-matter 在，正文需 OCR。
    # **单列出来报**（2026-10-05 实测发现）：旧实现把空抽取记 ok ⇒ 正文是空的却一路绿灯。
    # `gone` = 源侧 404（2026-10-06 实测：3 条资产评估报告被更正版替换/撤回）——
    # **不算失败、也不重试**，单独报数；否则 A4 会永远 WARN 并宣称"重跑会重试"（骗人）。
    empty_note = (f"；另有 **{n_empty} 条扫描件**（无文本层，需 OCR 才能补正文）" if n_empty else "")
    gone_note = (f"；**{n_gone} 条源侧已不存在**（HTTP 404，不再重试）" if n_gone else "")
    head = f"已生成 {n_ok:,}（失败 {n_fail}）{empty_note}{gone_note}"
    if n_pending < 0:
        detail = head + "；**关键范围积压算不出来**（md_wanted/查询异常）⇒ 按 WARN 处理，不许当绿"
    else:
        pct = (n_pending / n_key_total) if n_key_total > 0 else 0.0
        detail = (f"{head}；**关键范围待生成 {n_pending:,} 条**"
                  f"（关键范围共 {n_key_total:,} 条，积压占 {pct:.1%}；"
                  f"WARN 线 {A4_PENDING_WARN:,} / FAIL 线 {A4_PENDING_FAIL:,}）")
        if pend_days:
            detail += (f"；积压集中在 {len(pend_days)} 个公告日"
                       f"（{pend_days[0][0]}~{pend_days[-1][0]}，最多的 {max(pend_days, key=lambda x: x[1])[0]}"
                       f" 待 {max(v for _d, v in pend_days):,} 条）")
    level = a4_level(n_pending=n_pending, n_fail=n_fail)
    if level == "PASS":
        rep.add("A4", "正文 markdown 落地", "PASS", detail)
        return
    # 处置必须**可执行**：`--md` 开关 2026-10-06 已删（传了 rc=2），补正文只能按日期窗口跑；
    # 且候选是**按新→旧**取的 ⇒ 陈旧积压靠日更永远轮不到，必须**点名日子**跑窗口。
    if pend_days:
        worst_d, worst_n = max(pend_days, key=lambda x: x[1])
        tip = (f"处置：`python scripts\\v2\\落地\\公告日更.py --起 {worst_d} --止 {worst_d} "
               f"--md-scope key --md-limit {max(worst_n, 300)}` 逐日清（积压覆盖 {len(pend_days)} 天）")
    else:
        tip = "处置：先确认 公告规则.md_wanted / ann_md_index 可读（积压算不出来时不许当绿）"
    if n_pending < 0:
        # 算不出来**不许**套用"超 WARN 线"的文案（那是在骗人：我们根本不知道积压是多少）
        rep.add("A4", "正文 markdown 落地", "WARN",
                detail + f" —— fail-closed：积压算不出来就**不许当绿**；{tip}")
    elif n_fail:
        rep.add("A4", "正文 markdown 落地", "WARN",
                detail + " —— 有失败项，重跑对应日期窗口的 --md-scope key 会重试")
    elif level == "FAIL":
        rep.add("A4", "正文 markdown 落地", "FAIL",
                detail + f" —— **积压已过 FAIL 线 {A4_PENDING_FAIL:,}**（净追赶约 170 条/天，"
                        f"即一个月都清不完 = 结构性落后）。{tip}")
    else:  # WARN
        rep.add("A4", "正文 markdown 落地", "WARN",
                detail + f" —— 积压超 WARN 线 {A4_PENDING_WARN:,}（单次预算 300 条/次，"
                        f"一次跑清不掉）。{tip}")


# ---------------------------------------------------------------- A5
def a5_daily_diff(fin_days: dict, dv_days: dict) -> list:
    """**纯函数**（`--self-test` 覆盖）：逐日行数对拍 → 不一致的日期（升序）。

    🔴 2026-10-27（DEF-20261026-25 ③）：把 A5 的"逐日"部分从内联代码里**提成可离线证伪的
    纯函数**。缺陷单要求"把 fin 删一天再跑派生 ⇒ A5 必须红"，而那条回归在真库上做要**写生产湖**
    ⇒ 改成"纯函数 + 夹具"，同一规则在不碰生产数据的前提下被钉住。
    方向要**双向**：`set | set`（左边有/右边有都算），不是 `set & set` ——
    只比交集会漏掉"整天多出来"与"整天没了"这两种漂移。
    """
    out = []
    for d in set(fin_days) | set(dv_days):
        if int(fin_days.get(d, 0) or 0) != int(dv_days.get(d, 0) or 0):
            out.append(str(d))
    return sorted(out)


def a5_level(*, n_fin: int, n_dv: int, only_fin: int, only_dv: int,
             diff_days: list) -> str:
    """**纯函数**（`--self-test` 覆盖）：A5 的三态**规则**。

    FAIL = 行数不等 / 有不可复现残留（fin 有而投影无）/ 逐日行数不齐；
    WARN = **只有**"投影有、fin 无"（= 派生没跑，重跑即可，不动一行数据）；
    PASS = 全一致。

    🔴 规则写死在这里，**不许降级**：`only_fin > 0` 必须是 FAIL（DEF-20261026-25 的核心 ——
    残留行意味着 fin 不是任何一次重跑的纯函数，重建/对拍永远对不上）；
    逐日行数不齐即使**总数相等**也必须是 FAIL（行在两日之间挪动同样是漂移）。
    负例化身 = `--self-test` ②a/②b/②c：把这三条降成 WARN/PASS ⇒ 自检当场红。
    """
    if n_fin != n_dv or only_fin > 0 or diff_days:
        return "FAIL"
    if only_dv > 0:
        return "WARN"
    return "PASS"


#: 当日派生的时点 —— `apps\dsh_data_daily\tasks.json` 的 `derive-1830`（cron `30 18 * * *`）。
#: 判据只借用它的**时点**（不读 tasks.json：公告质检不该因为调度器配置改动而改判）。
A5_DERIVE_DUE = "18:30"
A5_DERIVE_GRACE_MIN = 5


def a5_pending_split(fin_days: dict, dv_days: dict, *, today: str, now_hhmm: str,
                     due: str = A5_DERIVE_DUE,
                     grace_min: int = A5_DERIVE_GRACE_MIN) -> tuple:
    """**纯函数**：把「当日待派生」的日期从逐日差异里摘出来 → `(pending, 其余差异日)`。

    🔴 2026-11-18（DEF-20261113-13，老板批准）：A5 过去把「今天还没到 18:30 派生时点」的
    投影行算成不一致 ⇒ **白天跑门禁必红**（出单时 2026-11-13 17:02 就是 1 行差异恒红）。
    这不是数据错，是判据把"还没到点"当成了"派生失败"。

    当日待派生必须**四条全中**（缺一条都照旧 FAIL，防止把它当成万能豁免）：
      ① 该日 == 今天（Asia/Shanghai 自然日）；
      ② 该日 fin **0 行**、投影 >0 行 —— 若有部分 fin 行（漏插/写一半）⇒ 不是"没到点"，照旧 FAIL；
      ③ 现在早于 `due + grace_min`（默认 18:35，给 cron 留 5 分钟余量）；
      ④ 该日确实出现在 `a5_daily_diff` 里（两边行数不等）。

    返回的 `pending` 只含满足上述四条的日期（升序）；其余差异日照旧进 FAIL 分支。

    🔴 2026-12-02（DEF-20261129-01 顺带发现）：**日期一律按紧凑 `YYYYMMDD` 归一后比较**。
       生产调用原先传 `date.today().isoformat()`（`2026-12-01`，带横线），而逐日表的键是
       `20261201`（紧凑）⇒ 条件①「该日 == 今天」**永不成立** ⇒ 本条豁免自 2026-11-18
       上线起在生产中从未生效（自检用紧凑 today 所以全绿）——12-01 04:06 门禁 A5 假红的根因。
       `today`/`d` 两侧都做 `replace("-", "")`，两种写法都认（调用点也改传紧凑格式）。
    """
    from datetime import date, datetime, timedelta

    try:
        hh, mm = (int(x) for x in due.split(":"))
    except Exception:                                    # noqa: BLE001
        return [], a5_daily_diff(fin_days, dv_days)      # 时点写坏了 ⇒ 退回原口径（更严）
    deadline = datetime.combine(date.today(), datetime.min.time()).replace(hour=hh, minute=mm) \
        + timedelta(minutes=int(grace_min))
    try:
        now = datetime.strptime(str(now_hhmm)[:5], "%H:%M").replace(
            year=date.today().year, month=date.today().month, day=date.today().day)
    except Exception:                                    # noqa: BLE001
        return [], a5_daily_diff(fin_days, dv_days)
    diffs = a5_daily_diff(fin_days, dv_days)
    if now >= deadline:
        return [], diffs
    _today_c = str(today).replace("-", "").strip()       # 紧凑口径（逐日表键 = YYYYMMDD）
    pending, rest = [], []
    for d in diffs:
        n_fin = int(fin_days.get(d, 0) or 0)
        n_dv = int(dv_days.get(d, 0) or 0)
        if str(d).replace("-", "") == _today_c and n_fin == 0 and n_dv > 0:
            pending.append(str(d))
        else:
            rest.append(str(d))
    return sorted(pending), rest


def a5_level_with_pending(*, n_fin: int, n_dv: int, only_fin: int, only_dv: int,
                          diff_days: list, pending: list,
                          pend_fin: int = 0, pend_dv: int = 0) -> str:
    """**纯函数**：把「当日待派生」那天的行数从总数里摘掉后再定三态（`--self-test` ⑦f/⑦g 钉住）。

    `pending` 为空 ⇒ 完全等价于 `a5_level`（= 到点后/历史缺日，原口径不变）。
    有 pending ⇒ 先用"摘掉那天"的总数算一次：结果 PASS 才抬成 WARN（**明写理由由调用方补**），
    其余结论（FAIL）原样保留 —— 当日待派生**不能**替别的表/别的日子背锅。
    """
    if not pending:
        return a5_level(n_fin=n_fin, n_dv=n_dv, only_fin=only_fin,
                        only_dv=only_dv, diff_days=diff_days)
    eff = a5_level(n_fin=n_fin - int(pend_fin), n_dv=n_dv - int(pend_dv),
                   only_fin=only_fin, only_dv=only_dv - int(pend_dv),
                   diff_days=diff_days)
    return "WARN" if eff == "PASS" else eff


def a5_derivation(con, rep: Report, days: int = 3) -> None:
    """以 ann_master 重放投影，与 fin 三表在**有覆盖的窗口**比对（见文件头判据说明）。"""
    import duckdb
    sys.path.insert(0, str(V2 / "落地"))
    try:
        import 公告事件派生 as derive
    except Exception as e:                            # noqa: BLE001
        rep.add("A5", "派生一致性", "FAIL", f"派生器不可加载：{str(e)[:120]}")
        return

    # 🔴 判据语义（2026-10-05 修）：**只判"公告域已覆盖的那些日"**，不是判一个区间。
    # 旧实现取"最近 3 天的 min~max"当窗口 —— 回填是逐日推进的，这个区间会**跨越尚未回填的日**，
    # 那些日的投影必然为空 ⇒ 旧关键词口径的历史行全被报成"不可复现"（假红，且随回填进度乱跳）。
    # 正解：以 `ann_master` 的**日期集合**为准（事实源在哪些日有权威），逐日比对。
    covered = [r[0] for r in con.execute(
        "SELECT DISTINCT ann_date FROM ann.ann_master ORDER BY ann_date").fetchall() if r[0]]
    if not covered:
        rep.add("A5", "派生一致性", "SKIP", "ann_master 无数据")
        return
    ws, we = covered[0], covered[-1]
    in_list = ",".join(f"'{d}'" for d in covered)

    con2 = duckdb.connect()
    con2.execute("SET threads=4")
    con2.execute("SET memory_limit='4GB'")
    con2.execute("SET temp_directory='" + (_ROOT / "_state" / "tmp").as_posix() + "'")
    lake_attach(con2, "ann", alias="ann", ro=True, use=True)     # USE ann：投影函数用无前缀名
    lake_attach(con2, "fin", alias="fin", ro=True, use=False)
    parts = derive.project(con2, ws, we)

    msgs, levels, broken = [], [], False
    for table in ("ann_forecast", "ann_express", "ann_disclosure"):
        df = parts.get(table)
        con2.register("dv", df if df is not None else
                      __import__("pandas").DataFrame(columns=derive.TABLE_COLS[table]))
        # 🔴 **先断言行数相等**（2026-10-06 补）：原判据只比 (ts_code, ann_date, title)
        # 三个键 ⇒ **列级差异**（end_date/ftype/pdf/is_correction/report_type）与
        # **重复行**都测不出，却宣称"逐行一致"。行数相等能立刻抓到漏插/重复这类硬伤。
        n_fin, n_dv = q1(con2, f"""SELECT count(*) FROM fin.{table} WHERE ann_date IN ({in_list})""")[0], \
            q1(con2, f"""SELECT count(*) FROM dv WHERE ann_date IN ({in_list})""")[0]
        if n_fin != n_dv:
            msgs.append(f"{table}: 行数不等（fin {n_fin:,} vs 投影 {n_dv:,}）—— 疑漏插或重复")
        # 🔴 2026-10-26 新增（DEF-20261026-25）：**逐日行数表** —— 只给总数看不出
        # "漂移集中在哪些日子"。漂移的典型成因是**增量派生**：`公告事件派生.py` 只重刷
        # 「上次成功日-1 ~ 今天」，而 `ann_master` 会被后续回填改写旧日期 ⇒
        # 旧日期的投影永远不刷新（本题的 139 行就是这么来的）。
        # 逐日点名后，一眼能看出是"集中在老日子"（增量窗口没覆盖）还是"最新一天"（派生没跑）。
        fd, vd, pending = {}, {}, []
        try:
            fd = {str(r[0]): int(r[1]) for r in con2.execute(
                f"SELECT CAST(ann_date AS VARCHAR), count(*) FROM fin.{table} "
                f"WHERE ann_date IN ({in_list}) GROUP BY 1").fetchall()}
            vd = {str(r[0]): int(r[1]) for r in con2.execute(
                f"SELECT CAST(ann_date AS VARCHAR), count(*) FROM dv "
                f"WHERE ann_date IN ({in_list}) GROUP BY 1").fetchall()}
            # 逐日对拍走**纯函数**（`--self-test` ②/⑦ 用它做夹具回归），不在这里另写一份口径。
            # 「当日待派生」的日期先摘出去（DEF-20261113-13，2026-11-18 老板批准）：
            # 今天还没到 18:30 派生时点 ⇒ 那天的投影行不算"不一致"，但必须**明写理由与行数**。
            pending, diff_days = a5_pending_split(
                fd, vd, today=date.today().strftime("%Y%m%d"),
                now_hhmm=datetime.now().strftime("%H:%M"))
            if diff_days:
                msgs.append(f"{table}: 逐日不等 {len(diff_days)} 天（{ws}~{we}）"
                            + "、".join(f"{d}(fin {fd.get(d, 0)}/投影 {vd.get(d, 0)})"
                                        for d in diff_days[:6])
                            + (" …" if len(diff_days) > 6 else ""))
        except Exception as e:                                    # noqa: BLE001
            diff_days = []
            broken = True          # 算不出 ≠ 一致（fail-closed：不许静默当通过）
            msgs.append(f"{table}: 逐日行数表算不出（{type(e).__name__}: {str(e)[:60]}）")
        only_fin = q1(con2, f"""SELECT count(*) FROM fin.{table} f
            WHERE f.ann_date IN ({in_list})
              AND NOT EXISTS (SELECT 1 FROM dv d WHERE d.ts_code=f.ts_code
                              AND d.ann_date=f.ann_date AND d.title=f.title)""")[0]
        only_dv = q1(con2, f"""SELECT count(*) FROM dv d
            WHERE d.ann_date IN ({in_list})
              AND NOT EXISTS (SELECT 1 FROM fin.{table} f WHERE f.ts_code=d.ts_code
                              AND f.ann_date=d.ann_date AND f.title=d.title)""")[0]
        # 「fin 独有行」= **源侧重建不出来的残留**（投影 = ann_master 的纯函数，投影里没有
        # 而有 ⇒ 那行不是任何一次重跑的产物）。除计数外**点名到行**，否则没法定位。
        resid = ""
        if only_fin:
            try:
                rs = con2.execute(f"""SELECT ts_code, CAST(ann_date AS VARCHAR), title
                    FROM fin.{table} f WHERE f.ann_date IN ({in_list})
                      AND NOT EXISTS (SELECT 1 FROM dv d WHERE d.ts_code=f.ts_code
                                      AND d.ann_date=f.ann_date AND d.title=f.title)
                    ORDER BY ann_date LIMIT 5""").fetchall()
                resid = "；例：" + "、".join(f"{a}@{b}《{str(c)[:24]}》" for a, b, c in rs)
            except Exception:                                     # noqa: BLE001
                resid = ""
        con2.unregister("dv")
        if only_fin:
            msgs.append(f"{table}: fin 有 {only_fin} 行不在投影里（**不可复现残留**）{resid}")
        if only_dv:
            msgs.append(f"{table}: 投影有 {only_dv} 行未派生进 fin")
        # 「当日待派生」那天的行数先从总数里摘掉再判三态（2026-11-18，DEF-20261113-13）：
        # 那天 fin 0 行 ⇒ 它的投影行**必然**全落在 only_dv 里，也只有这一天会让 n_fin != n_dv。
        # 摘掉是"把还没到点的部分排除出判据"，**不是**放宽 —— 18:35 后 pending 为空、原样 FAIL。
        if pending:
            pend_dv = sum(int(vd.get(d, 0) or 0) for d in pending)
            pend_fin = sum(int(fd.get(d, 0) or 0) for d in pending)
            lvl = a5_level_with_pending(n_fin=n_fin, n_dv=n_dv, only_fin=only_fin,
                                        only_dv=only_dv, diff_days=diff_days,
                                        pending=pending, pend_fin=pend_fin, pend_dv=pend_dv)
            msgs.append(
                f"{table}: 当日待派生 {'、'.join(pending)}（投影 {pend_dv} 行 / fin 0 行；"
                f"`derive-1830` 未到点）⇒ 该日不计入 A5 不一致，本表判 {lvl}；"
                f"{A5_DERIVE_DUE} + {A5_DERIVE_GRACE_MIN} 分钟余量后仍缺 ⇒ 照旧 FAIL")
            levels.append(lvl)
            continue
        # 三态由**纯函数**定（规则与夹具回归同源，见 `a5_level` docstring）
        levels.append(a5_level(n_fin=n_fin, n_dv=n_dv, only_fin=only_fin,
                               only_dv=only_dv, diff_days=diff_days))
    con2.close()
    scope = f"{ws}~{we} 已覆盖 {len(covered)} 天"
    fix = ("修复：`%PY% scripts\\v2\\落地\\公告事件派生.py --full-window --json`（**全窗重投影**，"
           "把 ann_master 的当前状态整段写回 fin；幂等，带覆盖门与写后读回）")
    if broken or "FAIL" in levels:
        rep.add("A5", "派生一致性", "FAIL",
                f"{scope}：" + "；".join(msgs[:6]) + "；" + fix
                + ("；⚠ 逐日判据未算全 ⇒ 按不通过处理（fail-closed）" if broken else ""))
    elif "WARN" in levels:
        rep.add("A5", "派生一致性", "WARN",
                f"{scope}：" + "；".join(msgs[:6]) + "；" + fix)
    else:
        rep.add("A5", "派生一致性", "PASS", f"{scope}：三表与 ann_master 投影**逐日逐行**一致")


# ---------------------------------------------------------------- A6
def a6_baseline(con, rep: Report) -> None:
    msgs, any_hit = [], False
    for table, base in (("ann_forecast", "tsh_forecast"), ("ann_express", "tsh_express")):
        n, hit = q1(con, f"""
            SELECT COUNT(*), COUNT(*) FILTER (WHERE EXISTS (
                SELECT 1 FROM fin.{base} t WHERE t.ts_code = d.ts_code AND t.ann_date = d.ann_date))
            FROM fin.{table} d""")
        if not n:
            msgs.append(f"{table}: 无事件")
            continue
        any_hit = True
        msgs.append(f"{table} {hit}/{n}（{hit / n:.0%}）")
    if not any_hit:
        rep.add("A6", "冻结基线对账", "SKIP", "；".join(msgs) or "无数据")
    else:
        rep.add("A6", "冻结基线对账", "PASS",
                "；".join(msgs) + "（基线只覆盖至 2026-09，命中率低属口径期差）")


def a7_registry(con, rep: Report) -> None:
    """A7 注册表同构：**三处**都要有 `ann`，且**值级一致**（目录名 / 别名）—— 不查字面量。

    为什么单列一条（2026-10-05）：三处漏一处的后果各不相同、且都不报错 ——
    · 漏 `main.rs` → Rust 侧 `md_tools`/`strategy` 挂不上公告库（`lake_spec` 报未知库）；
    · 漏 `backup.rs::LAKE_DIRS` → **数据层锚点看不见公告库** ⇒ 公告数据变了**不会**触发
      `backup auto`，快照悄悄落后（最隐蔽的一种）；
    · 漏 `lakedb.py` → 所有 Python 落地/质检脚本挂不上。
    另外用 release 二进制做一次**端到端**确认，但只记 WARN（制品可能正当陈旧，制品新鲜度域另有专责）。

    🔴 2026-11-12（gate-reds-1112）：原实现是本函数**私有复制**的路径字面量检查
    （`"ducklake_ann/catalog.db" in main.rs 文本`、`'("ann", "ducklake_ann")' in backup.rs`）。
    `1f32fb6` 的 DSN 收敛（`DEF-20261110-68`）把 `LakeSpec` 改成只存 `dir`、DSN/DATA 由
    `LakeSpec::catalog()`/`data()` 从 `paths::lake_root()` 现拼 ⇒ 源码里再没有
    `ducklake_ann/catalog.db` 这种串：**A7 恒红**（假红）；反过来把 `dir` 写成
    `ducklake_idx` 它**也看不出来**（`"ducklake_ann"` 这个串在别处仍在）。
    现在改为调用门禁「注册表同构」域的**正本探针** `注册表同构判据.probe_key("ann")`：
    期望值只来自 `lakedb.py::LAKES`（权威）+ `路径.py::lake_dir`（目录名约定），副本用同一套
    解析器读 ⇒ **零私有字面量**，且从"字符串在不在"升级为**值级**（指错库也红）。
    """
    try:
        import 注册表同构判据 as RJ
        probe = RJ.probe_key("ann", _ROOT)
    except Exception as e:                                    # noqa: BLE001
        # 探针自身异常**不降级**成 WARN（"解析不了 ≠ 干净"）
        rep.add("A7", "注册表同构（三处）", "FAIL",
                f"探针自身异常（**不降级**）：{type(e).__name__}: {str(e)[:180]}")
        return
    if probe["problems"]:
        rep.add("A7", "注册表同构（三处）", "FAIL", "；".join(probe["problems"])[:300])
    else:
        rep.add("A7", "注册表同构（三处）", "PASS",
                f"lakedb.py / main.rs / backup.rs 三处**值级**一致"
                f"（dir={probe['expected_dir']}、alias={probe['authority']['alias']}；"
                f"DSN 由 `LakeSpec::catalog()` 现拼，已无字面量可查）")
    # 端到端确认（二进制实际认不认这个 key）——只记 WARN
    exe = _ROOT / "scripts" / "md_tools" / "target" / "release" / "md_tools.exe"
    if exe.exists():
        import subprocess
        try:
            p = subprocess.run([str(exe), "lake-maintain", "--dry-run", "--key", "ann", "--json"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=60)
            if (p.stdout or "").strip().startswith("{"):
                rep.add("A7b", "二进制认 ann（端到端）", "PASS", "md_tools lake-maintain --key ann 可解析")
            else:
                rep.add("A7b", "二进制认 ann（端到端）", "WARN",
                        f"输出非 envelope（可能制品陈旧，跑 build.py build --release）："
                        f"{(p.stdout or p.stderr or '')[:80]}")
        except Exception as e:                                    # noqa: BLE001
            rep.add("A7b", "二进制认 ann（端到端）", "WARN", f"调用失败：{str(e)[:80]}")
    else:
        rep.add("A7b", "二进制认 ann（端到端）", "SKIP", "release 二进制不存在")


def a8_pdf_archive(con, rep: Report) -> None:
    """**A8** 公告 PDF 归档覆盖率 —— **只报不判**（唯一软线：近 30 天一份都没归档 ⇒ WARN）。

    🔴 2026-11-11（`DEF-20261110-86`）：`落地\\公告PDF归档.py` 是"深度解析源料层"
    （审计意见 / 主营构成 / 预告数值区间的 PDF 原文），但**零载体** ——
    不在 `日更机械.py` 的 step 表、不在 `apps\\dsh_data_daily\\tasks.json`、
    `公告日更.py` 也不调它（它只内联 `fetch_pdf()` 抽正文）⇒ **跑没跑没有任何判据看得见**。
    本仓同族病已复发多次（news 域静默 18 天 / 判据写了没人跑 ×4）。

    为什么**不做成硬判据**：存储口径是**按季滚动**
    （`--清理 --止 <上季末>` 删老文件、索引永久留、`status=purged`）⇒
    "全库覆盖率"天然很低，拿它判红就是恒红假阳。能判的只有**近期**：
    近 30 天公告里已有归档索引的条数 + 索引状态分布 + 磁盘实存份数。
    （载体处置见缺陷单：手工/批处理工具，不挂日更链；本判据只负责"跑没跑看得见"。）
    """
    disk = MD_ROOT.parent / "ann_pdf"   # 2026-11-11：不写死盘符（门禁「跨盘一致性」D1）
    n_disk = sum(1 for _ in disk.rglob("*.PDF")) if disk.is_dir() else 0
    try:
        n_idx = int(q1(con, "SELECT count(*) FROM fin.ann_pdf_files")[0] or 0)
        by_st = {str(k): int(v) for k, v in con.execute(
            "SELECT status, count(*) FROM fin.ann_pdf_files GROUP BY 1").fetchall()}
        _d0 = (date.today() - timedelta(days=30)).strftime("%Y%m%d")
        n_m, n_p = q1(con, """
            SELECT count(DISTINCT m.ann_id), count(DISTINCT p.ann_id)
            FROM ann.ann_master m
            LEFT JOIN fin.ann_pdf_files p ON p.ann_id = m.ann_id
            WHERE replace(CAST(m.ann_date AS VARCHAR), '-', '') >= ?""", [_d0])
        n_m, n_p = int(n_m or 0), int(n_p or 0)
    except Exception as e:                                        # noqa: BLE001
        rep.add("A8", "公告 PDF 归档覆盖率（只报）", "WARN",
                f"索引表 `fin.ann_pdf_files` 读不到（{type(e).__name__}: {str(e).splitlines()[0][:60]}）"
                f"｜磁盘 `{disk}` 实存 {n_disk:,} 份 ⇒ 工具可能从未跑过（载体见 DEF-20261110-86）")
        return
    cover = (n_p / n_m) if n_m else 0.0
    detail = (f"索引 {n_idx:,} 条（{by_st}）｜磁盘实存 {n_disk:,} 份｜"
              f"近 30 天公告 {n_m:,} 条里已归档 {n_p:,}（{cover:.1%}）"
              f"｜存储口径 = 按季滚动（purged 是设计，不是缺口）")
    if not n_idx:
        rep.add("A8", "公告 PDF 归档覆盖率（只报）", "WARN",
                detail + " ⇒ 索引表为空：工具一次都没跑过")
    elif n_m and not n_p:
        rep.add("A8", "公告 PDF 归档覆盖率（只报）", "WARN",
                detail + " ⇒ 近 30 天一份都没归档：工具已停跑（载体 = 手工/批处理，见单）")
    else:
        rep.add("A8", "公告 PDF 归档覆盖率（只报）", "PASS", detail)


# ---------------------------------------------------------------- 离线判据自证
def _self_test() -> int:
    """A3 的**能变红**回归（DEF-20261026-24）。内存 DuckDB + 临时账本，不连 lake、不联网、秒级。

    负例化身（改回旧行为立刻红）：
      · A3 改回 `LIMIT 30` ⇒ ① 的老日子（2026-01-05）被藏掉 ⇒ FAIL 变 PASS ⇒ ① 红；
      · 去掉"不可回补 ⇒ 必须登记" 的分档 ⇒ ① 又变 PASS ⇒ ① 红；
      · 账本过期不重新变红 ⇒ ③ 变 PASS ⇒ ③ 红；
      · 登记了不再核对实际缺口（陈旧登记不报）⇒ ⑤ 变 PASS ⇒ ⑤ 红。
    """
    import json as _json
    import shutil as _shutil
    import tempfile

    import duckdb

    from 公告规则 import md_wanted          # 模块级只在 a4_markdown 内 import，自检需显式再引

    ok = True

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok
        print(("  [OK]   " if cond else "  [FAIL] ") + name + ("" if cond else f"  {extra}"))
        ok = ok and cond

    def _con(rows) -> "duckdb.DuckDBPyConnection":
        c = duckdb.connect()
        c.execute("CREATE SCHEMA ann")
        c.execute("CREATE TABLE ann.ann_import_log (ann_date DATE, status VARCHAR, "
                  "src_total BIGINT, n_rows BIGINT, note VARCHAR)")
        for d, st, src, n in rows:
            d = str(d)
            d = f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 and d.isdigit() else d
            c.execute("INSERT INTO ann.ann_import_log VALUES (CAST(? AS DATE),?,?,?,NULL)",
                      [d, st, src, n])
        return c

    def _run(rows, ledger_items=None, today=None) -> dict:
        d = tempfile.mkdtemp(prefix="annlg_")
        p = Path(d) / "ann.json"
        p.write_text(_json.dumps({"items": ledger_items or []}, ensure_ascii=False),
                     encoding="utf-8")
        c = _con(rows)
        rep = Report()
        try:
            # 打桩：a3_ledger 里的 judge 走 ADATA_STATE_DIR —— 这里直接换 path
            import _缺口账本 as _lg
            _orig = _lg.path_of
            _lg.path_of = lambda dom: p                        # noqa: ARG005
            try:
                a3_ledger(c, rep)
            finally:
                _lg.path_of = _orig
        finally:
            c.close()
            # 2026-11-04：**收走夹具目录**。旧实现把 `tempfile.mkdtemp(prefix="annlg_")` 留在
            # `_state\tmp` 里 ⇒ 实测积到 **402 个**（本轮 `门禁.py --only 自检覆盖` 实测 82 个
            # 还因 ACL 拒绝删不掉，变成 `磁盘水位` 域的长期 WARN）。夹具只活在本函数里，删了不影响判据。
            _shutil.rmtree(d, ignore_errors=True)
        return rep.checks[0]

    _old = ("2026-01-05", "partial", 6000, 5000)         # 远早于 14 天窗口 ⇒ 不可回补
    _recent = (time.strftime("%Y%m%d"), "partial", 900, 850)   # 今天 ⇒ 可回补
    _good = ("2026-01-06", "ok", 6000, 6000)

    r1 = _run([_old, _good, _recent])
    ck("①🔴 全历史：2026-01-05 的不可回补缺口**未登记** ⇒ FAIL 且点名（旧实现 LIMIT 30 会藏掉它）",
       r1["status"] == "FAIL" and "20260105" in r1["detail"], f"{r1['status']}｜{r1['detail'][:120]}")

    r2 = _run([_old, _good, _recent], ledger_items=[
        {"键": "2026-01-05", "现象": "永久缺", "理由": "源侧窗口外", "可回补窗口": "不可回补",
         "复核日": "2099-01-01", "判据": "公告质检A3", "状态": "known"}])
    ck("② 同一条**已登记且复核期内** ⇒ 不再报红（只报数）",
       r2["status"] != "FAIL" and "2026-01-05" not in str(r2["detail"].split("已登记")[-1]),
       f"{r2['status']}｜{r2['detail'][:140]}")

    r3 = _run([_old, _good], ledger_items=[
        {"键": "2026-01-05", "现象": "永久缺", "理由": "r", "可回补窗口": "不可回补",
         "复核日": "2020-01-01", "判据": "公告质检A3", "状态": "known"}])
    ck("③🔴 登记**已过期**（复核日 2020-01-01）⇒ 到期重新变红（FAIL）",
       r3["status"] == "FAIL", f"{r3['status']}｜{r3['detail'][:140]}")

    r4 = _run([_good, _recent])
    ck("④ 只有**可回补**缺口（今天）⇒ WARN 且文案仍是「重跑自愈」（这句此时是**真的**）",
       r4["status"] == "WARN" and "重跑" in r4["detail"], f"{r4['status']}｜{r4['detail'][:140]}")

    r5 = _run([_good], ledger_items=[
        {"键": "2026-01-05", "现象": "永久缺", "理由": "r", "可回补窗口": "不可回补",
         "复核日": "2099-01-01", "判据": "公告质检A3", "状态": "known"}])
    ck("⑤ 缺口已消失而条目还在 ⇒ **陈旧登记** WARN 提示摘除（防账本变永久静音开关）",
       r5["status"] == "WARN" and "陈旧登记" in r5["detail"], f"{r5['status']}｜{r5['detail'][:140]}")

    r6 = _run([_good])
    ck("⑥ 全 ok ⇒ PASS", r6["status"] == "PASS", f"{r6['status']}｜{r6['detail'][:100]}")

    # ── ⑦ A5 **逐日对拍**的离线回归（2026-10-27，DEF-20261026-25 ③）────────────────
    #   缺陷单要求的"把 fin 删一天再跑派生 ⇒ A5 必须红"在真库上做要**写生产湖**；
    #   这里用**纯函数 + 夹具**把同一条规则钉住（规则本体 = `a5_daily_diff` / `a5_level`，
    #   生产路径 `a5_derivation` 调的就是同一对函数）。
    #   负例化身：把 `a5_level` 的 `only_fin > 0` 或 `diff_days` 从那行 `if` 里删掉 ⇒ ⑦b/⑦c 红。
    ck("⑦ A5 逐日对拍：某日 fin 少 139 行 ⇒ 点名该日（DEF-20261026-25 的现场形态）",
       a5_daily_diff({"20260828": 5474}, {"20260828": 6613}) == ["20260828"],
       str(a5_daily_diff({"20260828": 5474}, {"20260828": 6613})))
    ck("⑦a A5 逐日对拍：某日 fin **整日没有**（删一天夹具）⇒ 也点名",
       a5_daily_diff({"20260827": 6057}, {"20260827": 6057, "20260828": 6537}) == ["20260828"],
       str(a5_daily_diff({"20260827": 6057}, {"20260827": 6057, "20260828": 6537})))
    ck("⑦b A5 三态：逐日全一致 ⇒ PASS",
       a5_level(n_fin=100, n_dv=100, only_fin=0, only_dv=0, diff_days=[]) == "PASS")
    ck("⑦c🔴 A5 三态：fin 独有残留行 ⇒ **必须 FAIL**（不许降成 WARN —— 那是不可复现行）",
       a5_level(n_fin=100, n_dv=100, only_fin=1, only_dv=0, diff_days=[]) == "FAIL")
    ck("⑦d🔴 A5 三态：总数相等但行在两日之间挪动 ⇒ **仍 FAIL**（总数会掩盖逐日漂移）",
       a5_level(n_fin=100, n_dv=100, only_fin=0, only_dv=0, diff_days=["20260828"]) == "FAIL")
    ck("⑦e A5 三态：只有「投影有、fin 无」（派生没跑）⇒ WARN，重跑即可",
       a5_level(n_fin=100, n_dv=103, only_fin=0, only_dv=3, diff_days=["20260828"]) == "WARN"
       or a5_level(n_fin=100, n_dv=100, only_fin=0, only_dv=3, diff_days=[]) == "WARN")

    # ── ⑦f/⑦g A5「当日待派生」的三条硬约束（2026-11-18，DEF-20261113-13）──────────────
    #   现场：白天跑门禁时今天 18:30 派生还没跑 ⇒ 投影多 1 行 ⇒ A5 恒 FAIL（17:02 出单实测）。
    #   规则 = `a5_pending_split` 四条件；负例化身：放宽成"任何日期 fin 0/投影>0 都算待派生"
    #   （去掉 ① today 或 ③ 时点闸）⇒ ⑦f2/⑦f3 立刻红。
    _p1, _r1 = a5_pending_split({"20261112": 5}, {"20261112": 5, "20261113": 1},
                                today="20261113", now_hhmm="17:02")
    ck("⑦f A5 当日待派生：今天 17:02（18:30 未到点）fin 0/投影 1 ⇒ 摘成 pending，不当 FAIL",
       _p1 == ["20261113"] and _r1 == [], f"pending={_p1} rest={_r1}")
    _p2, _r2 = a5_pending_split({"20261112": 5}, {"20261112": 5, "20261113": 1},
                                today="20261113", now_hhmm="18:36")
    ck("⑦f2🔴 A5 当日待派生：过了 18:35 仍未派生 ⇒ **不许再摘**（必须退回逐日不等 ⇒ FAIL）",
       _p2 == [] and _r2 == ["20261113"], f"pending={_p2} rest={_r2}")
    _p3, _r3 = a5_pending_split({"20261110": 3}, {"20261110": 3, "20261111": 2},
                                today="20261113", now_hhmm="17:02")
    ck("⑦f3🔴 A5 当日待派生：**不是今天**的日子 fin 0/投影>0 ⇒ 不许摘（历史缺日是真缺口）",
       _p3 == [] and _r3 == ["20261111"], f"pending={_p3} rest={_r3}")
    _p5, _r5 = a5_pending_split({"20261201": 0}, {"20261201": 1},
                                today="2026-12-01", now_hhmm="04:06")
    ck("⑦f4🔴 A5 当日待派生：**带横线 today**（生产旧口径）也必须认 —— 2026-12-02 修："
       "date.isoformat() 与逐日表紧凑键永不相等 ⇒ 该豁免自 11-18 起在生产中从未生效"
       "（12-01 04:06 门禁 A5 假红）；改回严格相等即红",
       _p5 == ["20261201"] and _r5 == [], f"pending={_p5} rest={_r5}")
    _p4, _r4 = a5_pending_split({"20261113": 2}, {"20261113": 3},
                                today="20261113", now_hhmm="17:02")
    ck("⑦g🔴 A5 当日待派生：今天 fin 有**部分**行（写一半/漏插）⇒ 不许摘",
       _p4 == [] and _r4 == ["20261113"], f"pending={_p4} rest={_r4}")
    _lvl = a5_level_with_pending(n_fin=100, n_dv=101, only_fin=0, only_dv=1,
                                 diff_days=[], pending=["20261113"],
                                 pend_fin=0, pend_dv=1)
    ck("⑦g2 A5 当日待派生：摘掉那天的行数后三态回到 PASS ⇒ 整体抬成 WARN（不是 PASS、更不是 FAIL）",
       _lvl == "WARN", _lvl)
    _lvl2 = a5_level_with_pending(n_fin=100, n_dv=101, only_fin=1, only_dv=1,
                                  diff_days=[], pending=["20261113"],
                                  pend_fin=0, pend_dv=1)
    ck("⑦g3🔴 A5 当日待派生：**别的**病因（fin 独有残留）仍在 ⇒ 不许被待派生糊成 WARN",
       _lvl2 == "FAIL", _lvl2)

    # ── ⑧ A4 **积压进判读**的回归（2026-11-04，DEF-20261103-16）──────────────────────
    #   缺陷单要求「把积压数造到阈值以上 ⇒ 判词必须变」—— 这里造真积压（内存 ann 夹具：
    #   N 条关键范围公告 + 零 md_index 行），**真跑 a4_markdown 本体**，不是只测纯函数。
    #   负例化身（改回旧行为立刻红）：把 verdict 改回 `"PASS" if not n_fail else "WARN"`
    #   ⇒ ⑧c（5,200 条）立刻由 FAIL 变 PASS ⇒ 红；把算不出积压当绿 ⇒ ⑧e 红。
    _probe = md_wanted("某某公司2026年年度报告", "key")
    ck("⑧ 夹具前置：'年度报告' 标题确实落在关键范围（md_wanted 口径没变）", _probe)

    def _ann_con(n_key: int, *, n_ok: int = 0, n_fail: int = 0, md_dir: str = ""):
        """内存 ann 夹具：`n_key` 条关键范围公告（无 md）+ `n_ok`/`n_fail` 条索引行。"""
        c = duckdb.connect()
        c.execute("CREATE SCHEMA ann")
        c.execute("CREATE TABLE ann.ann_master (ann_id VARCHAR, title VARCHAR, ann_date VARCHAR)")
        c.execute("CREATE TABLE ann.ann_md_index (ann_id VARCHAR, md_path VARCHAR, status VARCHAR)")
        c.execute("INSERT INTO ann.ann_master SELECT 'M'||i, '某某公司2026年年度报告',"
                  " '20261104' FROM range(?) t(i)", [n_key])
        for k in range(n_ok):
            p = Path(md_dir) / f"ok{k}.md"
            p.write_text("---\ntitle: 某某公司2026年年度报告\n---\n正文", encoding="utf-8")
            c.execute("INSERT INTO ann.ann_md_index VALUES (?,?,'ok')", [f"OK{k}", str(p)])
        for k in range(n_fail):
            c.execute("INSERT INTO ann.ann_md_index VALUES (?,NULL,'failed')", [f"F{k}"])
        return c

    def _a4(con) -> dict:
        rep = Report()
        try:
            a4_markdown(con, rep)
        finally:
            con.close()
        return rep.checks[0]

    def _a4_nomaster():
        """积压算不出来的形态（ann_master 读不到）⇒ 不许当绿。"""
        c = duckdb.connect()
        c.execute("CREATE SCHEMA ann")
        c.execute("CREATE TABLE ann.ann_md_index (ann_id VARCHAR, md_path VARCHAR, status VARCHAR)")
        rep = Report()
        try:
            a4_markdown(c, rep)
        finally:
            c.close()
        return rep.checks[0]

    _tmp = tempfile.mkdtemp(prefix="annqc_a4_")
    r8a = _a4(_ann_con(400, n_ok=2, md_dir=_tmp))
    ck("⑧a 积压 400（< WARN 线 500）⇒ PASS（正常态不假黄）",
       r8a["status"] == "PASS", f"{r8a['status']}｜{r8a['detail'][:140]}")
    r8b = _a4(_ann_con(A4_PENDING_WARN + 1, n_ok=2, md_dir=_tmp))
    ck("⑧b🔴 积压 501（> WARN 线）⇒ **WARN**（旧实现这里恒 PASS）",
       r8b["status"] == "WARN" and "WARN 线" in r8b["detail"],
       f"{r8b['status']}｜{r8b['detail'][:160]}")
    r8c = _a4(_ann_con(A4_PENDING_FAIL + 200, n_ok=2, md_dir=_tmp))
    ck("⑧c🔴 积压 5,200（> FAIL 线 5,000）⇒ **FAIL** 且点名日子可执行处置",
       r8c["status"] == "FAIL" and "公告日更.py --起 20261104" in r8c["detail"],
       f"{r8c['status']}｜{r8c['detail'][:200]}")
    r8d = _a4(_ann_con(0, n_ok=2, n_fail=1, md_dir=_tmp))
    ck("⑧d 有失败行、零积压 ⇒ 仍是 WARN（既有语义不变，文案改对：不再指向已删的 --md）",
       r8d["status"] == "WARN" and "--md-scope key" in r8d["detail"],
       f"{r8d['status']}｜{r8d['detail'][:180]}")
    r8e = _a4_nomaster()
    ck("⑧e🔴 积压**算不出来** ⇒ WARN（fail-closed：算不出不许当绿 —— 旧实现静默 PASS）",
       r8e["status"] == "WARN" and "算不出来" in r8e["detail"],
       f"{r8e['status']}｜{r8e['detail'][:160]}")
    ck("⑧f 纯函数边界：500 恰好不过线 ⇒ PASS；5000 不过 FAIL 线 ⇒ WARN；5001 ⇒ FAIL",
       (a4_level(n_pending=A4_PENDING_WARN, n_fail=0) == "PASS"
        and a4_level(n_pending=A4_PENDING_FAIL, n_fail=0) == "WARN"
        and a4_level(n_pending=A4_PENDING_FAIL + 1, n_fail=0) == "FAIL"))
    _shutil.rmtree(_tmp, ignore_errors=True)    # 自检不留残骸（每次跑门禁都会执行）

    print("公告质检自检：%s" % ("通过（A3 六例 + A5 十二例 + A4 七例）" if ok else "不通过"))
    return 0 if ok else 1


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("公告质检")
_LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）


def main(argv: list) -> int:
    if "--self-test" in argv:
        return _self_test()
    as_json = "--json" in argv
    days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 30
    t0 = time.time()
    rep = Report()
    try:
        con = connect()
    except Exception as e:                            # noqa: BLE001
        rep.add("A0", "库可挂载", "FAIL", str(e)[:200])
        return emit(as_json, rep, t0)
    a1_tables(con, rep)
    a2_unique(con, rep)
    a3_ledger(con, rep, days)
    a4_markdown(con, rep)
    a5_derivation(con, rep)
    a6_baseline(con, rep)
    a7_registry(con, rep)
    a8_pdf_archive(con, rep)          # DEF-20261110-86：零载体工具至少"跑没跑"看得见
    con.close()
    return emit(as_json, rep, t0)


def emit(as_json: bool, rep: Report, t0: float) -> int:
    rc = 1 if rep.failed else 0
    notes = [f"{c['id']} {c['name']}: {c['detail']}"
             for c in rep.checks if c["status"] in ("FAIL", "WARN")]
    skip = sum(1 for c in rep.checks if c["status"] == "SKIP")
    out(f"结论 {rep.verdict}（FAIL {rep.failed} / WARN {rep.warned} / SKIP {skip}）"
        f" 耗时 {time.time() - t0:.1f}s")
    out(f"判读：{'PASS —— 公告域 8 条判据通过（A1~A7 + A7b）' if rc == 0 and not rep.warned else 'WARN/FAIL 见上'}"
        + (f"（{skip} 条 SKIP 未验）" if skip else ""))
    if as_json:
        # 2026-12-01（DEF-20261110-37）：envelope 只有**一份实现**（共享层 `_cli.emit_envelope`）。
        # `extra=` 保住 `elapsed_s` 的**顶层位置与顺序**，`ensure_ascii=True` 保住历史字节形态
        # （本脚本 stdout 一直是 `\uXXXX` 转义）⇒ 改动前后 stdout **逐字节一致**（有对拍）。
        from _cli import emit_envelope                                # noqa: PLC0415
        emit_envelope(CMD, rc == 0,
                      data={"verdict": rep.verdict, "checks": rep.checks,
                            "failed": rep.failed, "warned": rep.warned, "notes": notes},
                      extra={"elapsed_s": round(time.time() - t0, 1)},
                      ensure_ascii=True)
    return rc


if __name__ == "__main__":
    guard_argv(_KNOWN_FLAGS, __doc__, value_flags=("--days",), command=CMD,
               allow_positional=False)
    sys.exit(main(sys.argv[1:]))
