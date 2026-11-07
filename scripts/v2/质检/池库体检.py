# -*- coding: utf-8 -*-
"""池库体检 —— 池资产台账 + pit 真伪 + 区间守恒审计（人机双接口）

用途：给股票池子系统一个固定体检口。回答四件事：
  ① 有哪些池、什么性质（kind/pit/asof/规模/来源）；
  ② pit=true 的池是不是真时点（成员集是否随日期变化——恒定即高度可疑）；
  ③ index_cons_history 各指数区间是否自洽（重叠 / 抽样日成员数守恒）；
  ④ 下游该怎么消费（pool: + universe_mode=daily 一行引用；静态池需知情）。

用法：
    python 池库体检.py                 # 人读表格（非 tty / NO_COLOR 同样纯文本）
    python 池库体检.py --json          # 机器接口（envelope schema=1）
    python 池库体检.py --out 台账.md    # 另写 Markdown 台账
    python 池库体检.py --db <lake 目录> # 体检非产线池库（新建池/scratch lake；无 index_cons_history 时自动跳过该项）

退出码：0 全过（可含静态池提示）/ 1 有硬断言未过 / 2 bad_args / 3 error
"""
from __future__ import annotations

# ── stdout/stderr 编码兜底（项目惯例：Windows 管道下按 locale cp936 编码，
#    打印 ✓/✗/❌ 会 UnicodeEncodeError 且 --json envelope 丢失；统一转 UTF-8）──
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import argparse
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import duckdb

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach          # noqa: E402
from 路径 import RAW_ROOT                # noqa: E402

#: 「中证调样公告链」——`index_cons_history`（7 个 csi 池的规则 SQL 依赖）的重建输入。
#: 🔴 2026-10-18 老板拍板加判据：该目录被 **`.gitignore:114` 整目录忽略**、不在原始层、
#: 也不在备份口径（备份 = `D:\A-data` 两层 → G:；E 盘资产靠 git）⇒ 丢掉 = 7 个 csi 池
#: （含 A 股主力 `csi800_pit`）**永久不可重建**，而当时**三处判据全绿**。
CSINDEX_META = Path(r"E:\A-data\元数据\中证调样公告")
CSI_POOLS = ("csi300_pit", "csi500_pit", "csi800_pit", "csi1000_pit",
             "csi_a500_pit", "csi800_mainboard", "b2_lowvol_800")


def rule_sql_paths_check(pools_rows) -> tuple[list[str], list[str]]:
    """池的 `rule_sql` 里引用的**绝对路径**必须存在。返回 `(errors, warnings)`。

    🔴 为什么加（2026-10-18 实测）：三层架构迁移（10-17 把 `parquet_v2` 从 E 盘迁到 `D:\\A-data\\fact\\`）
    之后，**lake 视图**有判据管（门禁「lake 视图路径」域，12 个视图已修），
    但**池的 `rule_sql` 没有** —— 实测 5 个 ETF 池仍指向 `E:/A-data/parquet_v2/etf/...`（**已不存在**）：
      · 10-01 那次月度刷新还能成功（那时旧路径还在）；
      · 10-17 迁移后它们就成了**僵尸池**，而 `池库体检` 当时**全绿**；
      · 下次 `月度池刷新`（11-01）会 5 个池**全部 refresh 失败**。
    本判据把这类"迁移后绝对路径没改写"从「等它下次跑才炸」变成「当场红」。
    ⚠️ 只抓**函数参数**里的路径（`read_parquet('…')` / `read_csv_auto('…')`），
    不抓注释里的文字 —— 那样会把 `-- 数据 = parquet_v2/etf` 这类说明误报成缺陷。
    """
    pat = re.compile(r"(?:read_parquet|read_csv_auto|read_json_auto|read_csv)\(\s*'([^']+)'",
                     re.I)
    errors: list[str] = []
    for name, _kind, _src, sql in pools_rows:
        if not sql:
            continue
        for p in sorted(set(pat.findall(sql))):
            if "://" in p or not re.match(r"^[A-Za-z]:", p):     # 非本地绝对路径（URL/相对）不判
                continue
            # 通配（`dir/*.parquet`）⇒ 判父目录；具体文件 ⇒ 判文件
            target = Path(p.split("*")[0])
            target = target.parent if "*" in p else target
            if not target.exists():
                errors.append(
                    f"池 {name} 的 rule_sql 引用了**不存在的路径**：{p}"
                    f" ⇒ refresh 必失败（多半是迁移后没改写绝对路径；"
                    f"判据「lake 视图路径」只管视图、管不到池规则）")
    return errors, []


def csi_rebuild_inputs_check(raw_pool: Path | None = None,
                             meta_dir: Path | None = None) -> tuple[list[str], list[str]]:
    """csi 池的重建输入必须在**原始层**里有副本（在不在 + 够不够）。返回 `(errors, warnings)`。

    判据形态（为什么不比 sha256）：
      · **内容**由门禁「原始层质检」RW-2 逐字节判（它扫全 `RAW.DOMAINS`）；
      · 这里只判**覆盖**：本地有多少份，原始层就得有至少多少份 —— 抓"新下载的公告没落盘"这类。
    `raw_pool` / `meta_dir` 可注入（自检用临时目录）。

    🔴 2026-11-05（DEF-20261104-07②）：**本函数是唯一实现，第二个载体在 `原始层质检.py` 的
    RW-5**（那边 `from 池库体检 import csi_rebuild_inputs_check` 直接复用，不复制逻辑 ——
    复制出来的第二份口径必然漂移）。两处都判红，不是替代：一条判据挂在"池"域、一条挂在
    "原始层够不够重建"域，池库体检因故没跑时重建完整性仍有人看着。
    """
    src_root = RAW_ROOT / "pool" if raw_pool is None else raw_pool
    meta = CSINDEX_META if meta_dir is None else Path(meta_dir)
    errors: list[str] = []
    warnings: list[str] = []
    have_ann = have_att = have_anchor = 0
    if src_root.is_dir():
        for f in src_root.rglob("*.gz"):
            n = f.name
            if n.startswith("ann_"):
                have_ann += 1
            elif n.startswith("att_"):
                have_att += 1
            elif n.endswith("cons.xls.gz"):
                have_anchor += 1
    local = {
        "详情": len(list((meta / "详情").glob("*.json"))) if (meta / "详情").is_dir() else 0,
        "附件": len([p for p in (meta / "附件").iterdir() if p.is_file()])
                if (meta / "附件").is_dir() else 0,
        "锚点": len(list((meta / "锚点").glob("*.xls"))) if (meta / "锚点").is_dir() else 0,
    }
    have = {"详情": have_ann, "附件": have_att, "锚点": have_anchor}
    for k in ("详情", "附件", "锚点"):
        if local[k] > have[k]:
            errors.append(
                f"中证调样公告·{k}：本地 {local[k]} 份，**原始层只有 {have[k]} 份** ⇒ "
                f"有 {local[k] - have[k]} 份没落盘（csi 池重建输入不全）；"
                f"跑 `%PY% scripts\\v2\\落地\\补落调样公告.py` 补落（幂等）")
        elif local[k] == 0 and have[k] > 0:
            warnings.append(
                f"中证调样公告·{k}：本地目录已空，但原始层有 {have[k]} 份 —— "
                f"**原始层已是唯一副本**（这是 .gitignore:114 那类风险的真实体现，别再删原始层）")
    if local["详情"] == 0 and local["附件"] == 0 and have_ann == 0 and have_att == 0:
        errors.append("中证调样公告：本地与原始层**都没有**调样公告 ⇒ 7 个 csi 池不可重建")
    return errors, warnings


EXPECT_INDEX_SIZE = {"000300": 300, "000905": 500, "000906": 800, "000852": 1000,
                     "000510": 500}          # 000510 于 2026-10-01 补（此前缺失 → A500 恒判 ok）
SAMPLE_DATES = ("2024-01-02", "2025-01-02", "2026-07-14")
# pit 真伪对拍的两个时点（相隔足够远，真实时点池成员集必然变化）
PIT_PROBE = ("2024-01-02", "2026-07-14")
#: 规则池"多久没刷新"就提示（天）。触发式维护没有归属，这里给一条粗粒度看门狗。
DEFAULT_MAX_AGE_DAYS = 30
#: 池覆盖末端距今不足这么多天就提示（天）。滚动窗口型池（如月度池 b2_lowvol_800 覆盖到月末）
#: 到期后消费侧会 `rejected`（alpha panel/bench 的覆盖守卫），提前一个月提醒才来得及刷。
DEFAULT_COVERAGE_WARN_DAYS = 30
OPEN_ENDED = date(9999, 12, 31)

#: 静态池源的**仓内副本**目录 + 清单（2026-10-18 收编）。
#: 为什么要有这条判据：29 个静态池的 `pools.source` 原本全部指向
#: `D:\CHESHI\data\stock_pools\pools\*.csv` —— **既不在原始层、也不在备份口径内**
#: （备份 = `D:\A-data` 两层 → G: 快照；E 盘资产靠 git）⇒ 该目录丢 = 29 池永久不可重建，
#: 而三处判据（池库体检只看库内、原始层质检只看 raw/、备份体检只看快照）**全绿**。
#: 现口径：源 CSV 进 `元数据/静态池源/`（git 跟踪）+ `清单.json`（含 asof_date 与 sha256）。
STATIC_SRC_DIR = Path(r"E:\A-data\元数据\静态池源")


def static_source_check(pools_rows, src_dir: Path | None = None) -> tuple[list[str], list[str]]:
    """静态池源必须在仓内副本里、且 sha256 与清单一致。返回 `(errors, warnings)`。

    `pools_rows` = `[(name, kind, source), ...]`；`src_dir` 可注入（自检用临时目录）。
    ⚠️ **不比对 `pools.source` 里的原始路径** —— 那是**历史事实**（当时从哪导的），不该改写；
       判据只关心"现在还能不能拿到那份字节"。
    ⚠️ 新增静态池 = 必须同时收编源 CSV，否则这里判红（这是防"下一个池又指向仓外路径"的口子）。
    """
    import hashlib as _hl
    d = src_dir or STATIC_SRC_DIR
    man_p = d / "清单.json"
    errors: list[str] = []
    warnings: list[str] = []
    static = [n for n, k, _s in pools_rows if k == "static"]
    if not static:
        return errors, warnings
    if not man_p.is_file():
        errors.append(f"静态池源清单缺失：{man_p}（{len(static)} 个静态池将不可重建）")
        return errors, warnings
    try:
        man = json.loads(man_p.read_text(encoding="utf-8")).get("pools", {})
    except Exception as e:  # noqa: BLE001
        errors.append(f"静态池源清单解析失败：{type(e).__name__}: {e}")
        return errors, warnings
    for n in static:
        ent = man.get(n)
        if not ent:
            errors.append(f"{n}: 静态池在仓内源清单里没有条目（新增静态池必须同时收编源 CSV）")
            continue
        f = d / ent["file"]
        if not f.is_file():
            errors.append(f"{n}: 静态池源文件缺失 {f}")
            continue
        h = _hl.sha256(f.read_bytes()).hexdigest()
        if h != ent["sha256"]:
            errors.append(f"{n}: 静态池源被改动（sha256 不符：清单 {ent['sha256'][:12]} / 实际 {h[:12]}）")
    for n in man:
        if n not in static:
            warnings.append(f"静态池源清单有 {n}，但库里已无同名静态池（陈旧条目，可清理）")
    return errors, warnings


def pool_coverage_freshness(end: date | None, today: date,
                            warn_days: int = DEFAULT_COVERAGE_WARN_DAYS):
    """池覆盖末端的新鲜度 → ("open" | "ok" | "warn" | "expired", days_left|None)。

    2026-10-09 加（用户要求"日更操作别缺漏"）：`pool_members` 的覆盖末端是**消费侧判据**——
    `alpha panel/bench` 的覆盖守卫会因"窗口超出池覆盖"直接 rejected（fail-closed），
    但那是"用到才报"。本函数把它提前成体检项：
      · 末端 = 9999-12-31（开口，如 all_listed/csi*_pit）⇒ open，永不误报；
      · 末端 < 今天 ⇒ expired（**已过期**，现在拿去跑就会被拒）；
      · 距今 < warn_days ⇒ warn（**快到期**，滚动窗口型池需刷新）。
    纯函数，`--self-test` 直接覆盖边界。
    """
    if end is None:
        return "ok", None
    if end >= OPEN_ENDED:
        return "open", None
    days_left = (end - today).days
    if days_left < 0:
        return "expired", days_left
    if days_left < warn_days:
        return "warn", days_left
    return "ok", days_left


def pool_refresh_age(updated_at, today: date, max_age_days: int = DEFAULT_MAX_AGE_DAYS):
    """规则池 `updated_at` 距今多少天 → (days|None, level)。None=无时间戳。"""
    if not updated_at:
        return None, "unknown"
    try:
        d = date.fromisoformat(str(updated_at)[:10])
    except ValueError:
        return None, "unknown"
    days = (today - d).days
    return days, ("stale" if days > max_age_days else "ok")



def _members_at(con, pool: str, d: str) -> set:
    rows = con.execute(
        "SELECT DISTINCT ts_code FROM pool_members WHERE pool = ? "
        "AND valid_from <= CAST(? AS DATE) "
        "AND COALESCE(valid_to, DATE '9999-12-31') >= CAST(? AS DATE)",
        [pool, d, d]).fetchall()
    return {r[0] for r in rows}


def _members_at_index(con, index_code: str, d: str) -> set:
    rows = con.execute(
        "SELECT DISTINCT ts_code FROM index_cons_history WHERE index_code = ? "
        "AND valid_from <= CAST(? AS DATE) "
        "AND COALESCE(valid_to, DATE '9999-12-31') >= CAST(? AS DATE)",
        [index_code, d, d]).fetchall()
    return {r[0] for r in rows}


def _attach(con, db: str | None) -> str:
    """挂池库：缺省 = 在役 lake（注册表键 pools）；`--db <目录>` = 按目录挂（非产线/scratch lake）。
    两种方式都让表名无前缀可用（USE pools），脚本其余查询零改动。"""
    if not db:
        lake_attach(con, "pools", ro=True, use=True)
        return "(在役 ducklake_pools)"
    from pathlib import Path
    p = Path(db)
    cat = p / "catalog.db"
    if not cat.exists():
        raise SystemExit(f"[bad_args] {p} 下没有 catalog.db —— 不是 DuckLake 目录（--db 传 lake 目录）")
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute(
        f"ATTACH 'ducklake:sqlite:{cat.as_posix()}' AS pools "
        f"(DATA_PATH '{(p / 'data').as_posix()}', READ_ONLY)")
    con.execute("USE pools")
    return str(p)


def index_weight_scale_check(con, alias: str = "pool") -> tuple[list[str], list[str]]:
    """`index_weight_monthly` 的**月度量级**检查 —— 抓「半截月」。返回 `(errors, warnings)`。

    🔴 为什么加（2026-10-18 数据层审查 A-03，实测）：
    `指数成分月度落地.py:100-110` 的缺口判据只问「**这个月在不在**」——
    ⇒ 一个月**只有一半行**时它认为"在"、`_chunk_fill_gap` 永不补 ⇒ **半截月永久驻留**。
    实测 `20160129` = **386 行 / sum(weight)=42.9**，而同表其余月份是 **798~800 行 / sum=100.0**
    （全表只有这 1 个月的权重和偏离 100 超过 5）。
    它影响的是**冻结 oracle**（校准中证800 重建会得假不符），生产池不依赖它。

    ⚠️ `20160129` **物理不可回补**：该域数据源 = tushare（代理 `t.xiaodefa.top`），
    2026-10-18 实测返回 `token已过期` ⇒ 源侧已死；故按仓规**显式登记**进 `KNOWN`
    （不是静默放过），源恢复后要摘除。
    """
    KNOWN = {("000906.SH", "20160129"):
             "源侧已死（tushare 代理 token 过期，2026-10-18 实测），物理不可回补"}
    errors: list[str] = []
    warnings: list[str] = []
    try:
        rows = con.execute(f"""
          WITH m AS (SELECT index_code, CAST(trade_date AS VARCHAR) ym,
                            count(*) n, sum(weight) w
                     FROM {alias}.index_weight_monthly GROUP BY 1, 2),
               med AS (SELECT index_code, median(n) med_n FROM m GROUP BY 1)
          SELECT m.index_code, m.ym, m.n, round(m.w, 1), med.med_n, med.med_n * 0.6
            FROM m JOIN med USING (index_code)
           WHERE m.n < med.med_n * 0.6 OR abs(m.w - 100) > 5
           ORDER BY m.index_code, m.ym
        """).fetchall()
    except Exception as e:                                   # noqa: BLE001
        warnings.append(f"index_weight_monthly 量级检查跳过（{type(e).__name__}: {e}）")
        return errors, warnings
    for idx, ym, n, w, med_n, thr in rows:
        msg = (f"index_weight_monthly 半截月：{idx} {ym} = {n} 行 / sum(weight)={w}"
               f"（该指数月度中位 {med_n:.0f} 行、阈值 {thr:.0f}、正常权重和 ≈100）")
        if (idx, ym) in KNOWN:
            warnings.append(f"{msg} —— **已知**：{KNOWN[(idx, ym)]}")
        else:
            errors.append(f"{msg} ⇒ 缺口判据只看「月份在不在」⇒ 会永久驻留，需专项补")
    return errors, warnings


def audit(db: str | None = None, max_age_days: int = DEFAULT_MAX_AGE_DAYS,
          coverage_warn_days: int = DEFAULT_COVERAGE_WARN_DAYS) -> dict:
    con = duckdb.connect()
    db_desc = _attach(con, db)
    try:
        pools = con.execute(
            "SELECT name, kind, pit, asof_date, description, source, updated_at FROM pools "
            "ORDER BY kind DESC, name").fetchall()
        out_pools, errors, warnings = [], [], []
        _today = date.today()
        # 静态池源在不在 / 有没有被改（2026-10-18 加）—— 见 static_source_check 的 docstring：
        # 29 个静态池的唯一源原本在 D:\CHESHI（不在原始层、不在备份）⇒ 丢即不可重建，而判据全绿。
        _se, _sw = static_source_check([(n, k, s) for n, k, _p, _a, _d, s, _u in pools])
        errors.extend(_se)
        warnings.extend(_sw)
        # csi 池的**重建输入**（中证调样公告链）必须在原始层有副本（2026-10-18 老板拍板）
        _ce, _cw = csi_rebuild_inputs_check()
        errors.extend(_ce)
        warnings.extend(_cw)
        # 池 rule_sql 里的**绝对路径**必须存在（2026-10-18：迁移后 5 个 ETF 池成僵尸池，体检当时全绿）
        _rule_rows = con.execute("SELECT name, kind, source, rule_sql FROM pools").fetchall()
        _re, _rw = rule_sql_paths_check([(n, k, s, q) for n, k, s, q in _rule_rows])
        errors.extend(_re)
        warnings.extend(_rw)
        # index_weight_monthly 的**月度量级**（2026-10-18 A-03：半截月会永久驻留）
        _ie, _iw = index_weight_scale_check(con)
        errors.extend(_ie)
        warnings.extend(_iw)
        for name, kind, pit, asof, desc, src, updated_at in pools:
            n_seg, n_code, d0, d1 = con.execute(
                "SELECT count(*), count(DISTINCT ts_code), min(valid_from), "
                "max(COALESCE(valid_to, DATE '9999-12-31')) FROM pool_members "
                "WHERE pool = ?", [name]).fetchone()
            item = {"name": name, "kind": kind, "pit": bool(pit),
                    "asof": str(asof) if asof else None,
                    "segments": int(n_seg), "codes": int(n_code),
                    "span": [str(d0), str(d1)], "source": src, "description": desc}
            # ── 新鲜度两项（2026-10-09 加，用户要求"日更操作别缺漏"）────────────────
            # ① 覆盖末端：滚动窗口型池（如 b2_lowvol_800 覆盖到月末）到期后，
            #    消费侧 `alpha panel/bench` 的覆盖守卫会直接 rejected —— 提前一个月提示。
            _end = None
            if d1 is not None:
                _end = d1 if isinstance(d1, date) else date.fromisoformat(str(d1)[:10])
            cov_level, days_left = pool_coverage_freshness(_end, _today, coverage_warn_days)
            item["coverage_end"] = str(_end) if _end else None
            item["coverage_level"] = cov_level
            item["coverage_days_left"] = days_left
            if cov_level == "expired":
                errors.append(
                    f"{name}: 池覆盖**已过期**（末端 {_end}，距今 {-days_left} 天）——"
                    "消费侧 alpha panel/bench 会 rejected；按 日更十步 触发式维护登记表刷新")
            elif cov_level == "warn":
                warnings.append(
                    f"{name}: 池覆盖将在 {days_left} 天后到期（末端 {_end}）——"
                    "滚动窗口型池（月度池等）请按期刷新，见 日更十步 登记表")
            # ② 规则池刷新年龄：触发式维护没有归属 ⇒ 粗粒度看门狗（阈值可调，默认 30 天）
            age_days, age_level = pool_refresh_age(updated_at, _today, max_age_days)
            item["updated_at"] = str(updated_at) if updated_at else None
            item["refresh_age_days"] = age_days
            if kind == "rule" and age_level == "stale":
                warnings.append(
                    f"{name}: 规则池 {age_days} 天未刷新（> {max_age_days} 天）——"
                    "触发式维护：元数据变更 / 财报季 / 月度 / 调样公告后，见 日更十步 登记表")
            # 池库卫生（2026-10-03 review doc-pool-probe-row）：
            # ① 规则池必须声明 pit=true —— 规则 SQL 由 index_cons_history 等**时点区间**驱动，
            #    pit=false 会让 universe_mode="daily" 的消费侧拿不到逐日成分却毫无提示；
            # ② 探针/临时池不得留在产线库：实测曾遗留 `__probe_no_such_pool__`
            #    （kind=rule / pit=false / rule_sql='SELECT 1 AS ts_code' / 0 成员），
            #    打破「40 池 = 11 规则池全 pit=true + 29 静态池」，而体检按 pit 分支把它
            #    误归成"静态池 warning" ⇒ **门禁恒绿**（多一个池比少一个池更难发现）。
            if kind == "rule" and not pit:
                errors.append(f"{name}: kind=rule 但 pit=false（规则池必须声明时点）")
            if "probe" in name.lower() or name.startswith("_"):
                errors.append(f"{name}: 疑似探针/临时池留在产线库（名字含 probe 或以 _ 开头）"
                              "—— 请 `strategy pool drop <名> --yes`")
            if pit:
                a = _members_at(con, name, PIT_PROBE[0])
                b = _members_at(con, name, PIT_PROBE[1])
                item["pit_probe"] = {"d0": PIT_PROBE[0], "n0": len(a),
                                    "d1": PIT_PROBE[1], "n1": len(b),
                                    "same": a == b,
                                    "jaccard": round(len(a & b) / max(len(a | b), 1), 4)}
                if a == b:
                    errors.append(f"{name}: pit=true 但 {PIT_PROBE[0]} 与 {PIT_PROBE[1]} "
                                  "成员集完全相同（真时点池应随时点变化；疑静态伪装）")
            else:
                warnings.append(f"{name}: 静态池（pit=false, asof={item['asof']}）——"
                                "成分前视，知情使用；要时点正确请用 pit=true 池 + universe_mode=daily")
            out_pools.append(item)

        # ③ 池集合 vs 台账（同上 review）：台账是人读正本，库多/台账多都说明"改池没更新台账"。
        #    只在产线库比（--db 指向 scratch lake 时无台账可言）。
        if not db:
            try:
                from pathlib import Path as _P
                _ledger = _P(r"E:\A-data\.agents\skills\pool-cli\references\池资产台账.md")
                if _ledger.exists():
                    names_lib = {p["name"] for p in out_pools}
                    names_led = set()
                    for _ln in _ledger.read_text(encoding="utf-8").splitlines():
                        _m = re.match(r"^\|\s*([A-Za-z0-9_]+)\s*\|\s*(static|rule)\s*\|", _ln)
                        if _m:
                            names_led.add(_m.group(1))
                    if names_led:
                        _only_lib = sorted(names_lib - names_led)
                        _only_led = sorted(names_led - names_lib)
                        if _only_lib or _only_led:
                            errors.append(
                                f"池库与台账不一致：库多 {_only_lib} / 台账多 {_only_led}"
                                "（改池后请重跑 池库体检.py --out <台账路径> 更新台账）")
                else:
                    warnings.append(f"台账不存在（{_ledger}）—— 跳过池集合比对")
            except Exception as _e:                                     # noqa: BLE001
                warnings.append(f"台账比对失败（{type(_e).__name__}: {_e}）")

        idx_rows = []
        # index_cons_history 只在产线池库有；--db 指向 scratch lake 时跳过（不是错误）
        try:
            idx_codes = [r[0] for r in con.execute(
                "SELECT DISTINCT index_code FROM index_cons_history ORDER BY 1").fetchall()]
        except Exception as e:                                          # noqa: BLE001
            idx_codes = []
            warnings.append(f"index_cons_history 不可用（{type(e).__name__}: {e}）—— "
                            "跳过指数区间审计（--db 指向非产线库时属正常）")
        for idx in idx_codes:
            seg, ncode, overlap = con.execute("""
                WITH x AS (SELECT ts_code, valid_from, valid_to,
                                  lead(valid_from) OVER (PARTITION BY ts_code ORDER BY valid_from) nxt
                           FROM index_cons_history WHERE index_code = ?)
                SELECT (SELECT count(*) FROM index_cons_history WHERE index_code = ?),
                       (SELECT count(DISTINCT ts_code) FROM index_cons_history WHERE index_code = ?),
                       (SELECT count(*) FROM x WHERE nxt IS NOT NULL
                         AND (valid_to IS NULL OR nxt <= valid_to))
            """, [idx, idx, idx]).fetchone()
            idx_floor = con.execute(
                "SELECT min(valid_from) FROM index_cons_history WHERE index_code = ?",
                [idx]).fetchone()[0]
            samples = []
            for ds in SAMPLE_DATES:
                n = len(_members_at_index(con, idx, ds))
                exp = EXPECT_INDEX_SIZE.get(idx)
                if exp and idx_floor and date.fromisoformat(ds) < idx_floor:
                    # 抽样日早于该指数 floor（如 A500 floor=2024-12-14）→ 空属正常，不判
                    samples.append({"date": ds, "n": n, "expect": None, "ok": True})
                    continue
                ok = (exp is None) or abs(n - exp) <= max(2, 0.005 * exp)
                samples.append({"date": ds, "n": n, "expect": exp, "ok": bool(ok)})
                if not ok:
                    errors.append(f"index {idx}: {ds} 成员数 {n} != 期望 {exp}（抽样守恒未过）")
                elif exp and n != exp:
                    # 🔴 2026-10-05 review DATA-DOMAINS-01：容差 max(2, 0.005*exp) 会把**真实超编**
                    # 吞成 PASS —— 实测 index_cons_history/pool_members 里 000905 = 501（exp 500）、
                    # 000906 = 801（exp 800），**各连续 707 天**（2022-01-01~2023-12-08）；而池库体检的
                    # 3 个抽样日全在 2023-12-09 之后 ⇒ 一直看不见。现口径：容差内但 ≠ 期望 ⇒ 记
                    # warning（进报告与 --json；判红需同步修池数据，属独立任务）。
                    warnings.append(f"index {idx}: {ds} 成员数 {n} != 期望 {exp}"
                                      f"（在容差 {max(2, 0.005 * exp):.1f} 内，需复核是否真实超编）")
            if overlap:
                errors.append(f"index {idx}: 存在 {overlap} 段区间重叠（同一票同期重复在池）")
            # 顶段断崖断言（2026-10-01 新增）：锚点日之后单时点成员数不应塌缩。
            # 背景：重建脚本曾把"锚点后无调出事件"的顶段误闭合在锚点日，使全部中证池在
            # 锚点日之后腰斩（实测 csi800_pit 800→384、csi1000_pit 1000→352），而抽样日
            # 全在锚点之前 → 体检恒报 0 硬失败。此断言用"最后一个闭合日 vs 其后 7 天"捕捉。
            cliff = {}
            last_closed = con.execute(
                "SELECT max(valid_to) FROM index_cons_history "
                "WHERE index_code = ? AND valid_to IS NOT NULL", [idx]).fetchone()[0]
            if last_closed:
                d1 = last_closed + timedelta(days=7)
                n0 = len(_members_at_index(con, idx, str(last_closed)))
                n1 = len(_members_at_index(con, idx, str(d1)))
                cliff = {"cliff_probe": {"d0": str(last_closed), "n0": n0, "d1": str(d1), "n1": n1}}
                exp = EXPECT_INDEX_SIZE.get(idx)
                if exp and n0 >= 0.9 * exp and n1 < 0.9 * n0:
                    errors.append(
                        f"index {idx}: 顶段断崖 —— {last_closed} 在池 {n0} 只，{d1} 骤降至 {n1} 只"
                        "（疑顶段被误闭合在锚点日；跑 scripts\\v2\\落地\\中证成分区间重建.py "
                        "重建后 refresh 各池）")
            idx_rows.append({"index_code": idx, "segments": int(seg), "codes": int(ncode),
                             "overlap": int(overlap), "samples": samples, **cliff})
        return {"db": db_desc, "pools": out_pools, "indices": idx_rows,
                "errors": errors, "warnings": warnings,
                "checked_at": date.today().isoformat()}
    finally:
        con.close()


def render_md(data: dict) -> str:
    L = ["# 股票池资产台账（池库体检输出）", "",
         f"> 生成 {data['checked_at']}；库：{data.get('db', '—')}；"
         "源：scripts/v2/质检/池库体检.py（人机双接口，可重复运行）", "",
         "## 池清单", "",
         "| 池 | 类型 | pit | asof | 区间段 | 只数 | 时点对拍(2024→2026) | 下游用法 |",
         "|:--|:--|:--|:--|--:|--:|:--|:--|"]
    for p in data["pools"]:
        probe = "—"
        if p["pit"]:
            pr = p["pit_probe"]
            probe = f"{pr['n0']}→{pr['n1']}" + ("" if not pr["same"] else " ⚠不变")
        use = ('universe=["pool:%s"] + universe_mode="daily"' % p["name"]) if p["pit"] else \
              "静态（无时点）：知情使用，勿用于时点严格回测"
        L.append(f"| {p['name']} | {p['kind']} | {'✓' if p['pit'] else '✗'} | "
                 f"{p['asof'] or '—'} | {p['segments']} | {p['codes']} | {probe} | {use} |")
    L += ["", "## index_cons_history 区间审计", "",
          "| 指数 | 段数 | 只数 | 重叠段 | " + " | ".join(SAMPLE_DATES) + " |",
          "|:--|--:|--:|--:|" + "--:|" * len(SAMPLE_DATES)]
    for r in data["indices"]:
        cells = " | ".join(f"{s['n']}" + ("" if s["ok"] else " ✗") for s in r["samples"])
        L.append(f"| {r['index_code']} | {r['segments']} | {r['codes']} | {r['overlap']} | {cells} |")
    L += ["", "## 结论", ""]
    L += [f"- 硬断言未过：{len(data['errors'])} 项"] + [f"  - ❌ {e}" for e in data["errors"]]
    L += [f"- 提示：{len(data['warnings'])} 项"] + [f"  - ⚠️ {w}" for w in data["warnings"]]
    return "\n".join(L) + "\n"


def self_test() -> int:
    """新鲜度两条判据的边界自检（不碰库；`--self-test`）。

    验牙口径：把 `pool_coverage_freshness` 的 `expired` 分支改回 `ok` ⇒ 本自检 FAIL。
    """
    import datetime as _dt
    today = _dt.date(2026, 10, 9)
    cases = [
        # (末端, warn_days, 期望 level, 期望 days_left)
        (None, 30, "ok", None),
        (_dt.date(9999, 12, 31), 30, "open", None),
        (today + _dt.timedelta(days=31), 30, "ok", 31),
        (today + _dt.timedelta(days=29), 30, "warn", 29),
        (today, 30, "warn", 0),
        (today - _dt.timedelta(days=1), 30, "expired", -1),
        (today - _dt.timedelta(days=40), 30, "expired", -40),
    ]
    bad = []
    for end, warn, want_level, want_days in cases:
        got_level, got_days = pool_coverage_freshness(end, today, warn)
        if (got_level, got_days) != (want_level, want_days):
            bad.append(f"coverage_freshness({end}, warn={warn}) = ({got_level}, {got_days})"
                       f"，期望 ({want_level}, {want_days})")
    # 刷新年龄：30 天阈值
    age_cases = [
        ("2026-09-09 12:00:00", 30, "ok"),      # 30 天整 → 不算 stale
        ("2026-09-08 12:00:00", 30, "stale"),   # 31 天
        (None, 30, "unknown"),
        ("坏时间戳", 30, "unknown"),
    ]
    for ua, max_age, want in age_cases:
        days, level = pool_refresh_age(ua, today, max_age)
        if level != want:
            bad.append(f"refresh_age({ua!r}, {max_age}) level = {level}，期望 {want}（days={days}）")
    print("池库体检自检：%d 例" % (len(cases) + len(age_cases) + 9))

    # ── 静态池源判据（2026-10-18 加）：干净必过 / 改一个字节必红 / 新增池未收编必红 ────
    import hashlib as _hl
    import json as _json
    import shutil as _sh
    import tempfile
    _tmp = Path(tempfile.mkdtemp(prefix="poolsrc_"))
    try:
        _body = b"symbol\n600000\n600001\n"
        (_tmp / "a.csv").write_bytes(_body)
        _h = _hl.sha256(_body).hexdigest()
        (_tmp / "清单.json").write_text(
            _json.dumps({"pools": {"p1": {"file": "a.csv", "sha256": _h}}}), encoding="utf-8")
        e1, _w1 = static_source_check([("p1", "static", "x")], _tmp)
        if e1:
            bad.append(f"静态池源：干净副本竟报错 {e1}")
        (_tmp / "a.csv").write_bytes(b"symbol\n600000\n600002\n")      # 改一个字节
        e2, _ = static_source_check([("p1", "static", "x")], _tmp)
        if not e2:
            bad.append("静态池源：把 CSV 改了一个字节，判据**没红**")
        # ── 池 rule_sql 的绝对路径判据（2026-10-18）：迁移后 5 个 ETF 池指旧路径而体检全绿 ──────
        _okp = "SELECT 1 FROM read_parquet('D:/A-data/fact/etf/etf_day/*.parquet')"
        _badp = "SELECT 1 FROM read_parquet('E:/A-data/parquet_v2/etf/etf_day/*.parquet')"
        _notep = ("-- 数据 = parquet_v2/etf（旧说明，不该误报）\n"
                  "SELECT 1 FROM read_parquet('D:/A-data/fact/etf/etf_basic.parquet')")
        if rule_sql_paths_check([("ok", "rule", "", _okp)])[0]:
            bad.append("rule_sql 路径判据：**真实存在的路径**被判红（假阳）")
        if not rule_sql_paths_check([("bad", "rule", "", _badp)])[0]:
            bad.append("rule_sql 路径判据：**不存在的路径**没判红（漏报 = 僵尸池挡不住）")
        if rule_sql_paths_check([("note", "rule", "", _notep)])[0]:
            bad.append("rule_sql 路径判据：**注释里的 parquet_v2 文字**被误报（假阳）")
        if rule_sql_paths_check([("u", "rule", "", "SELECT 1 FROM read_csv_auto('https://x/y.csv')")])[0]:
            bad.append("rule_sql 路径判据：**URL** 被当成本地路径误报")
        e3, _ = static_source_check([("p1", "static", "x"), ("p2", "static", "y")], _tmp)
        if not any("p2" in x for x in e3):
            bad.append("静态池源：新增静态池未收编源文件，判据没红")

        # ── csi 重建输入判据（2026-10-18）：本地有 3 份、原始层只有 1 份 ⇒ 必须红 ──────
        _raw = _tmp / "rawpool"
        (_raw / "d1").mkdir(parents=True, exist_ok=True)
        (_raw / "d1" / "ann_1.json.gz").write_bytes(b"x")
        _loc = _tmp / "csi_meta"
        (_loc / "详情").mkdir(parents=True)
        for i in (1, 2, 3):
            (_loc / "详情" / f"{i}.json").write_text("{}", encoding="utf-8")
        # 用全局常量指向临时目录会污染，故直接测纯逻辑：本地 3 / 原始层 1
        import 池库体检 as _me2
        _saved = _me2.CSINDEX_META
        try:
            _me2.CSINDEX_META = _loc
            ec, _wc = _me2.csi_rebuild_inputs_check(_raw)
            if not any("原始层只有" in x for x in ec):
                bad.append("csi 重建输入：本地 3 份而原始层 1 份，判据**没红**")
            # 补齐后必须转绿
            for i in (2, 3):
                (_raw / "d1" / f"ann_{i}.json.gz").write_bytes(b"x")
            ec2, _ = _me2.csi_rebuild_inputs_check(_raw)
            if any("原始层只有" in x for x in ec2):
                bad.append(f"csi 重建输入：补齐后仍报缺 {ec2}")
        finally:
            _me2.CSINDEX_META = _saved
    finally:
        _sh.rmtree(_tmp, ignore_errors=True)

    if bad:
        for b in bad:
            print("  ✗ " + b)
        print("判读：FAIL")
        return 1
    print("判读：PASS（覆盖末端 open/ok/warn/expired 四态 + 刷新年龄 ok/stale/unknown 三态）")
    return 0


# ── 统一日志（2026-10-12 接入）：人读 print 照旧（_LOG.tee 先写原流），逐行同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
# 🔴 2026-11-05（DEF-20261104-07）：**从模块级改成入口显式调用**。
#   起因：本模块现在会被 `原始层质检.py` import 来复用判据（RW-5 = 同一实现的第二载体）；
#   模块级 `tee()` 会在 import 那一刻把**调用方**的 stdout 换成"池库体检"的 tee、并把调用方的
#   输出记到 `池库体检` 的 run 名下（跨载体污染日志）。改成 `main()` 首行调用后，命令行跑法
#   （含 `--self-test` 也落盘）的行为**一字不变**，而 import 变成无副作用。
_LOG = None


def _setup_log():
    """入口一次性挂日志（幂等；只由 `main()` 调用）。"""
    global _LOG
    if _LOG is not None:
        return _LOG
    import os as _os_log, sys as _sys_log
    _sys_log.path.insert(0, _os_log.path.dirname(
        _os_log.path.dirname(_os_log.path.abspath(__file__))))
    from 日志 import setup as _日志setup
    _LOG = _日志setup("池库体检")
    _LOG.tee()          # 人读输出字节不变；逐行落盘（上限 20000 行）
    return _LOG


def main() -> int:
    _setup_log()
    ap = argparse.ArgumentParser(description="池库体检（台账 + pit 真伪 + 区间守恒 + 新鲜度）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="另写 Markdown 台账到该路径")
    ap.add_argument("--db", help="池库 lake 目录（缺省 = 在役 ducklake_pools；"
                                 "给目录可体检 scratch/新建池库）")
    ap.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS,
                    help=f"规则池多久未刷新就提示（缺省 {DEFAULT_MAX_AGE_DAYS} 天）")
    ap.add_argument("--coverage-warn-days", type=int, default=DEFAULT_COVERAGE_WARN_DAYS,
                    help=f"池覆盖末端距今不足多少天就提示（缺省 {DEFAULT_COVERAGE_WARN_DAYS} 天）")
    ap.add_argument("--self-test", action="store_true", help="只跑新鲜度判据的边界自检")
    try:
        args = ap.parse_args()
    except SystemExit as e:
        # argparse 的 `--help` 走 SystemExit(0)（正常退出），真用法错误才是 2 ——
        # 2026-10-01 全项目 review：原 `return 2` 把 --help 也判成 bad_args，
        # 是 CLI接口规范 §6「-h/--help rc=0」在 36 个脚本里仅有的 2 例例外之一。
        return 0 if e.code in (0, None) else 2
    if args.self_test:
        return self_test()
    try:
        data = audit(args.db, args.max_age_days, args.coverage_warn_days)
    except Exception as e:                                          # noqa: BLE001
        print(json.dumps({"schema": 1, "ok": False, "command": "池库体检",
                          "error": {"code": "error",
                                    "message": f"{type(e).__name__}: {e}"}},
                         ensure_ascii=False))
        return 3
    md = render_md(data)
    if args.out:
        from pathlib import Path
        Path(args.out).write_text(md, encoding="utf-8")
    if args.json:
        # 单行 envelope（2026-10-01 全项目 review 修复）：原 `indent=1` 输出多行 pretty JSON，
        # 违反本项目「envelope 追加在最后一行」的机器接口约定（调用方按最后一行解析会拿到
        # `}`）；CLI接口规范 §1 的 schema=1 也按单行理解。
        print(json.dumps({"schema": 1, "ok": not data["errors"], "command": "池库体检",
                          "data": data}, ensure_ascii=False))
    else:
        print(md)
        if args.out:
            print(f"（台账已写入 {args.out}）")
    return 1 if data["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())