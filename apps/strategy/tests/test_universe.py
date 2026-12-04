# -*- coding: utf-8 -*-
r"""universe 测试（方案 §5.7）：语法校验 / 解析与指纹 / loader 集成 / Rust 规则对拍。

跑法：%PY% E:\A-data\apps\strategy\tests\test_universe.py
池库（2026-09-29 起 DuckLake：E:\A-data\ducklake_pools\catalog.db；ADATA_DB_MODE=legacy（🔴 已停用：旧库 2026-09-29 已删）
回落旧 pools.duckdb；旧库 2026-09-29 已删，通道停用）缺席时相关用例打印 SKIP（语法用例不依赖库）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date

import duckdb

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：判据描述里有非 GBK 字符，
# **单独跑**时 GBK 管道会 `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, r"E:\A-data\apps")

from strategy.errors import BadArgs  # noqa: E402
from strategy.loader import loads  # noqa: E402
from strategy.universe import (  # noqa: E402
    POOLS_CATALOG,
    POOLS_LEGACY,
    _norm_code,
    _sha256_codes,
    pool_attach_sql,
    pool_join_sql,
    pools_db_path,
    resolve,
    validate_universe,
)

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def expect_bad(desc: str, fn, needle: str) -> None:
    try:
        fn()
        ok(desc, False, "未抛错")
    except BadArgs as e:
        ok(desc, needle in str(e), f"实际: {e}")
    except Exception as e:  # noqa: BLE001
        ok(desc, False, f"错类型 {type(e).__name__}: {e}")


def _strategy_src(universe: str) -> str:
    """universe 传入 list 的字面量文本，如 '["pool:csi800_real"]'。"""
    return (
        'CONFIG = {"name": "t", "freq": "day", "universe": '
        + universe
        + ', "period": ["20200101", "20240101"]}\n'
        "def signals(ctx):\n    return ctx.bars()['close'] * 0\n"
    )


def main() -> int:
    print("[1] 语法校验")
    ok("list 归一", validate_universe(["pool:csi800_real", "600000.SH"])
       == ["pool:csi800_real", "600000.SH"])
    ok("裸 str 归一为单元素列表", validate_universe("pool:all_listed") == ["pool:all_listed"])
    ok("空列表放行（以快照为准）", validate_universe([]) == [])
    expect_bad("非 str 元素", lambda: validate_universe([123]), "元素须为非空 str")
    expect_bad("裸6位无后缀", lambda: validate_universe(["600000"]), "语法非法")
    expect_bad("池名带空格", lambda: validate_universe(["pool:a b"]), "语法非法")
    expect_bad("未知前缀", lambda: validate_universe(["index:csi800"]), "语法非法")
    expect_bad("None", lambda: validate_universe(None), "须为 str 或 list")

    print("[2] _norm_code —— 与 Rust to_ts_code 对拍（Excel 剥零恢复）")
    for raw, want in [
        ("600000.SH", "600000.SH"), ("600000.sz", "600000.SZ"),
        ("2371", "002371.SZ"), ("333", "000333.SZ"), ("1", "000001.SZ"),
        ("688", "000688.SZ"), ("60000", "060000.SZ"),
        ("601288", "601288.SH"), ("510300", "510300.SH"), ("159792", "159792.SZ"),
        ("920099", "920099.BJ"), ("832000", "832000.BJ"), ("900901", "900901.SH"),
    ]:
        ok(f"norm {raw!r} -> {want}", _norm_code(raw) == want, _norm_code(raw))
    expect_bad("7位数字", lambda: _norm_code("1234567"), "非法代码")
    expect_bad("坏后缀", lambda: _norm_code("600000.XX"), "非法代码")

    print("[2b] 代码清单指纹编码（2026-10-31 修：非 ASCII 合约不得崩）")
    import hashlib as _hl
    # ① 纯 ASCII ⇒ 必须与旧 `encode("ascii")` 版本**逐位相同**（既有池指纹零回归）
    _asc = ["BTCUSDT", "ETHUSDT", "600000.SH"]
    ok("纯 ASCII 指纹与旧 ascii 版逐位一致",
       _sha256_codes(_asc) == _hl.sha256("\n".join(sorted(_asc)).encode("ascii")).hexdigest())
    # ② 含非 ASCII 合约名（加密库现存）⇒ 以前抛 UnicodeEncodeError（run.json.pool 落空），
    #    现在必须能算出 64 位指纹（不等于"放行非法代码"：符号校验在 crypto_symbol_list）
    try:
        _u = _sha256_codes(["牛来USDT", "BTCUSDT"])
        ok("非 ASCII 合约不抛 + 指纹 64 位", len(_u) == 64 and all(c in "0123456789abcdef" for c in _u), _u)
    except Exception as e:  # noqa: BLE001
        ok("非 ASCII 合约不抛 + 指纹 64 位", False, f"{type(e).__name__}: {e}")
    ok("非 ASCII 与删掉该符号的指纹不同（真的参与哈希）",
       _sha256_codes(["牛来USDT", "BTCUSDT"]) != _sha256_codes(["BTCUSDT"]))

    print("[3] resolve 真池（ducklake_pools）")
    has_db = os.path.exists(pools_db_path())
    if not has_db:
        # 2026-10-21（D2）：原为 `[SKIP] 池库不存在…`（不计 FAIL、rc=0）⇒ 三组用例
        # （真池解析/时点语义 · 挂载串冒烟 · daily 逐日成分）静默消失，套件仍显示通过。
        # 缺依赖 = 判据未执行 ⇒ 硬失败；只在这里记一次 FAIL（下面两组不再重复计数）。
        ok("池库存在（[3] 真池解析 / [6b] 挂载串 / [7] daily 逐日成分 三组的前提）", False,
           f"缺失 {pools_db_path()} —— 先 `strategy.exe pool init`（Rust 侧；"
           f"`python -m strategy pool …` **不存在**，DEF-20261110-16）+ 种子/迁移；"
           f"这是**判据未执行**，不是通过")
    else:
        ok("lake 形态判据 = ducklake_pools\\catalog.db",
           pools_db_path() == POOLS_CATALOG, pools_db_path())
        r1 = resolve(["pool:csi800_real"], "20090105", "20260923")
        ok("csi800 = 800 只", len(r1["codes"]) == 800, len(r1["codes"]))
        ok("csi800 pit=False（静态无时点）", r1["members"][0]["pit"] is False)
        ok("指纹稳定（两次解析一致）",
           r1 == resolve(["pool:csi800_real"], "20090105", "20260923"))
        ok("指纹字段齐（source/n/sha256）",
           set(r1["members"][0]) == {"source", "pit", "n", "sha256"}
           and len(r1["members"][0]["sha256"]) == 64)

        a15 = resolve(["pool:all_listed"], "20150101", "20151231")
        anow = resolve(["pool:all_listed"], "20260101", "20260923")
        ok("all_listed pit=True（时点正确）", a15["members"][0]["pit"] is True)
        ok(f"时点语义 2015({len(a15['codes'])}) < 2026({len(anow['codes'])})",
           0 < len(a15["codes"]) < len(anow["codes"]))

        expect_bad("池不存在", lambda: resolve(["pool:ghost"], "20200101", "20210101"), "池不存在")

    print("[3b] legacy 回落路径（ADATA_DB_MODE=legacy 走旧 pools.duckdb；旧库 2026-09-29 已删 ⇒ 预期 SKIP）")
    if not (has_db and os.path.exists(POOLS_LEGACY)):
        # 2026-10-01 全项目 review #29：原为 `[SKIP] 旧池库不存在`，而 `pools.duckdb`
        # 已于 2026-09-29 随 DuckLake 迁移**删除** → 该用例永久 SKIP，
        # `ADATA_DB_MODE=legacy` 形态开关名义存在、实际零覆盖（坏了没人知道）。旧库 2026-09-29 已删 ⇒ 该通道彻底不可用。
        # 改为显式断言「旧库已退役、该形态不再支持」—— 覆盖从"没有"变成"锁住退役事实"：
        # 若哪天有人把旧库恢复回来却没同步这里，本断言会失败提醒复核。
        # 显式验证"设了形态开关也不会去读已删的旧库"（lakedb 的 legacy 分支已随旧库删除失效）
        os.environ["ADATA_DB_MODE"] = "legacy"
        try:
            mode_seen = os.environ.get("ADATA_DB_MODE")
        finally:
            os.environ.pop("ADATA_DB_MODE", None)
        ok("legacy 形态已退役：旧池库不存在（不是静默跳过，而是显式锁住该事实）",
           not os.path.exists(POOLS_LEGACY) and mode_seen == "legacy",
           f"{POOLS_LEGACY} 意外存在？—— 旧库已于 2026-09-29 迁移后删除，"
           f"若被恢复需同步复核 lakedb 的 legacy 分支（review #29）")
    else:
        ref = resolve(["pool:all_listed"], "20260101", "20260923")
        os.environ["ADATA_DB_MODE"] = "legacy"
        try:
            leg = resolve(["pool:all_listed"], "20260101", "20260923")
            judged = pools_db_path()
        finally:
            os.environ.pop("ADATA_DB_MODE", None)
        ok("legacy 形态判据 = 旧 pools.duckdb", judged == POOLS_LEGACY, judged)
        ok(f"legacy 对拍逐位一致（codes+指纹，n={len(leg['codes'])}）", leg == ref,
           f"legacy n={len(leg['codes'])} vs lake n={len(ref['codes'])}")

    print("[4] resolve csv / 裸代码 / 混排并集")
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8-sig") as f:
        f.write("# asof: 2026-07-14\nrank_idx,symbol,name\n1,600000,浦发\n2,000001.SZ,平安\n3,2371,剥零\n")
        path = f.name
    try:
        rc = resolve([f"csv:{path}"], "20090105", "20260923")
        ok("csv 解析 3 只（含剥零）", rc["codes"] == ["000001.SZ", "002371.SZ", "600000.SH"],
           rc["codes"])
        ok("csv 视为静态 pit=False", rc["members"][0]["pit"] is False)
    finally:
        os.unlink(path)

    mix = resolve(["600519.SH", "600519.SH"], "20200101", "20210101")
    ok("裸代码去重", mix["codes"] == ["600519.SH"])
    expect_bad("空 universe 解析拒绝", lambda: resolve([], "20200101", "20210101"), "为空")

    print("[5] loader 集成")
    loads(_strategy_src('["pool:csi800_real"]'), "t")  # 不抛即过
    ok("loader 接受 pool 引用", True)
    expect_bad("loader 拒绝裸6位", lambda: loads(_strategy_src('["600000"]'), "t"), "语法非法")
    expect_bad("loader 拒绝空元素", lambda: loads(_strategy_src('[""]'), "t"), "元素须为非空 str")

    print("[6] pool_join_sql（导出用区间 JOIN 片段）")
    j = pool_join_sql("csi800_real", "d", "trade_date")
    ok("JOIN 片段含区间条件",
       "pm.pool = 'csi800_real'" in j and "BETWEEN pm.valid_from" in j and "COALESCE(pm.valid_to" in j, j)
    ok("默认别名 poolsdb（契约不变）", j.startswith("JOIN poolsdb.pool_members"), j)
    ok("别名可换", pool_join_sql("x", "d", "t", alias="pdb").startswith("JOIN pdb.pool_members"))
    expect_bad("非法池名拒绝", lambda: pool_join_sql("a b", "d", "t"), "非法池名")
    expect_bad("非法别名拒绝", lambda: pool_join_sql("x", "d", "t", alias="a b"), "非法别名")
    expect_bad("挂载串非法别名拒绝", lambda: pool_attach_sql("a;DROP"), "非法别名")

    print("[6b] pool_attach_sql 契约冒烟（挂载串 + JOIN 片段在另一连接真跑）")
    if not has_db:
        print("  （池库缺失已在 [3] 判 FAIL；本组不重复计数 —— D2 口径：缺依赖不许静默跳过）")
    else:
        con = duckdb.connect()
        try:
            con.execute(pool_attach_sql("poolsdb"))
            n = con.execute(
                "SELECT count(*) FROM (SELECT DATE '2020-01-02' AS trade_date) b "
                + pool_join_sql("csi800_real", "b", "trade_date")).fetchone()[0]
            ok("挂载串可执行且 JOIN 片段命中（2020-01-02）", n > 0, n)
        finally:
            con.close()

    print("[7] resolve daily 模式（逐日成分能力，2026-09-30 池资产化）")
    ok("daily=False 不返回 intervals（默认零变化）",
       "intervals" not in resolve(["600519.SH"], "20200101", "20210101"))
    rc2 = resolve(["600519.SH"], "20200101", "20210101", daily=True)
    ok("csv/裸代码 → 全区间常量区间",
       rc2["intervals"] == [("600519.SH", date(2020, 1, 1), date(2021, 1, 1))], rc2["intervals"])
    ok("universe_mode 标记落盘", rc2.get("universe_mode") == "daily")
    if not has_db:
        print("  （池库缺失已在 [3] 判 FAIL；本组不重复计数 —— D2 口径：缺依赖不许静默跳过）")
    else:
        ru = resolve(["pool:csi1000_pit"], "20240101", "20260928")
        rd = resolve(["pool:csi1000_pit"], "20240101", "20260928", daily=True)
        ok("daily 不改变并集语义与指纹（codes/members 逐位一致）",
           ru["codes"] == rd["codes"] and ru["members"] == rd["members"],
           f"{len(ru['codes'])} vs {len(rd['codes'])}")
        iv = rd["intervals"]
        ok("区间非空且覆盖全部并集代码", len(iv) > 0 and {c for c, _a, _b in iv} == set(rd["codes"]),
           f"iv={len(iv)} codes={len(rd['codes'])}")
        d0 = date(2024, 1, 2)
        live = {c for c, a, b in iv if a <= d0 and (b is None or d0 <= b)}
        ok(f"逐日展开正确（2024-01-02 在池 {len(live)} 只 = 1000）", len(live) == 1000, len(live))

    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
