# -*- coding: utf-8 -*-
r"""DEF-20261026-16 判据：物化缓存（内容寻址 + run 目录只存指针 + LRU 淘汰）。

每条都能变红（把实现改回去/改坏即红）：

| # | 判据 | 对应验收条款 |
|:--|:--|:--|
| ① | 同 spec ⇒ 同 key；改池 / 窗口 / fin_sql / 口径 / 数据水位**任一** ⇒ key 必变 | 指纹 miss（能变红的负例） |
| ② | 同参数连跑 5 次 ⇒ 缓存里**只有 1 份**实体，5 个 run 目录各 ≤ 5 MB | 复用 / 体积 |
| ③ | 不同内容 + 撞 key ⇒ **不复用**、本地保留、`sha_mismatch` 留痕 | "复用旧 bars 即判红"的兜底 |
| ④ | 算不出数据水位（无 lake / `dirty`）⇒ **不入缓存**（fail-closed，实体原样留着） | 数据水位 fail-closed |
| ⑤ | **不设** `ADATA_MAT_CACHE`（缺省 off）⇒ 完全不碰盘（无指针、实体仍在）= 旧行为 | 回滚 |
| ⑤b | `link` 模式 ⇒ 物理 1 份（同一 inode）且文件照常可读（对消费方透明） | 可选启用档 |
| ⑥ | 缓存被淘汰 ⇒ `verify` 判 `broken`；`restore` 报 missing；条目在 ⇒ 拷回且 sha 一致 | 自愈 + 不可复现要能判红 |
| ⑦ | `mat prune` 缺省只出计划；`--apply` 后条目与体积下降 | 淘汰 |

用法：`E:\A-data\.venv\Scripts\python.exe apps\strategy\tests\test_matcache.py`
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

_HERE = Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[2]))          # apps/  → import strategy.*

from strategy import matcache as MC                 # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


# ---------------------------------------------------------------- 夹具


def _env_mode(v: str | None) -> None:
    """切缓存模式（`None` = 不设 = 缺省 off）。每个用例自己声明，避免互相污染。"""
    if v is None:
        os.environ.pop(MC.ENV_MODE, None)
    else:
        os.environ[MC.ENV_MODE] = v


def _base_spec(**kw) -> MC.MatSpec:
    body = dict(domain="ashare", role="bars", codes_sha="c1", intervals_sha="i1",
                start="20260101", end="20260201", freq="day", universe_mode="daily",
                warmup_sha="w1", ind_sql_sha="s1", price_view=MC.PRICE_VIEW,
                data_epoch="biz:100")
    body.update(kw)
    return MC.MatSpec(**body)


def _bars_source(**kw) -> dict:
    d = {"market": "ashare", "source": "ashare", "freq": "day", "rows": 100,
         "codes": 3, "bars_warmup": {"requested_bars": 60}, "adjust": "none",
         "calendar": "cn"}
    d.update(kw)
    return d


def _run_meta(**kw) -> dict:
    d = {"start": "20260101", "end": "20260201", "bars": "bars.day.parquet",
         "pool": {"members": [{"source": "pool:p1", "pit": True, "n": 3,
                               "sha256": "m1"}],
                  "intervals_sha256": "iv1", "universe_mode": "daily"}}
    d.update(kw)
    return d


def _inputs(**kw) -> dict:
    d = {"lake": "biz", "snapshot_before": 100, "snapshot_after": 100,
         "verified": True, "dirty": False, "probe": "ducklake_snapshot",
         "probe_error": None}
    d.update(kw)
    return d


def _mk_run(root: Path, name: str, payload: bytes, *, extra: dict | None = None) -> Path:
    """造一个 run 目录：`inputs/bars.day.parquet`（payload）+ decisions/manage_state。"""
    d = root / name
    (d / "inputs").mkdir(parents=True)
    (d / "inputs" / "bars.day.parquet").write_bytes(payload)
    (d / "inputs" / "bars.day.source.json").write_text("{}", encoding="utf-8")
    (d / "manage_state").mkdir()
    (d / "decisions.parquet").write_bytes(b"d" * 64)
    (d / "manage_state" / "equity.parquet").write_bytes(b"e" * 64)
    for k, v in (extra or {}).items():
        p = d / "inputs" / k
        p.write_bytes(v)
    return d


def _dir_bytes(p: Path) -> int:
    tot = 0
    for dp, _dn, fs in os.walk(p):
        for f in fs:
            tot += os.path.getsize(os.path.join(dp, f))
    return tot


def _pack(d: Path, cache: Path, *, run_meta=None, bars=None, inputs=None,
          strategy=None, payload_name="bars.day.parquet") -> dict:
    # 夹具里只有 bars 一件实体（其余是 .source.json / decisions 等，不该被碰）
    return MC.pack_run(str(d), run_meta=run_meta or _run_meta(),
                       bars_source=bars or _bars_source(),
                       inputs_block=inputs if inputs is not None else _inputs(),
                       strategy_path=strategy, root=str(cache))


# ---------------------------------------------------------------- ① 指纹


def case1_fingerprint() -> None:
    print("[1] 指纹（同 spec ⇒ 同 key；任一输入变 ⇒ miss）")
    base = _base_spec()
    ok("① 同 spec 两次 ⇒ 同 key（幂等）", MC.key_of(base) == MC.key_of(_base_spec()))
    fields = {
        "改池（codes_sha）": {"codes_sha": "c2"},
        "改池区间（intervals_sha）": {"intervals_sha": "i2"},
        "改窗口 start": {"start": "20260102"},
        "改窗口 end": {"end": "20260202"},
        "改频率 freq": {"freq": "5m"},
        "改 universe_mode": {"universe_mode": "union"},
        "改预热参数": {"warmup_sha": "w2"},
        "改 fin_sql": {"ind_sql_sha": "s2"},
        "改口径串 price_view": {"price_view": MC.PRICE_VIEW + "-bump"},
        "改数据水位": {"data_epoch": "biz:101"},
        "改域": {"domain": "crypto"},
        "改 role": {"role": "ind"},
    }
    for label, kw in fields.items():
        k2 = MC.key_of(replace(base, **kw))
        ok(f"① {label} ⇒ 指纹 miss", k2 != MC.key_of(base), k2[:12])

    # 取证侧：产物里的证据变 ⇒ spec 变（不是只有手构造的 dataclass 才敏感）
    sp0, why0 = MC.spec_from_run(_run_meta(), _bars_source(), _inputs(), role="bars")
    ok("① 取证成功", sp0 is not None, why0)
    sp_pool, _ = MC.spec_from_run(
        _run_meta(pool={"members": [{"source": "pool:p1", "pit": True, "n": 3,
                                     "sha256": "m2"}],
                        "intervals_sha256": "iv1", "universe_mode": "daily"}),
        _bars_source(), _inputs(), role="bars")
    ok("① 换池（成员指纹变）⇒ 指纹 miss", MC.key_of(sp_pool) != MC.key_of(sp0))
    sp_win, _ = MC.spec_from_run(_run_meta(start="20251201"), _bars_source(), _inputs(),
                                 role="bars")
    ok("① 换窗口 ⇒ 指纹 miss", MC.key_of(sp_win) != MC.key_of(sp0))
    sp_iv, _ = MC.spec_from_run(
        _run_meta(pool={"members": [{"source": "pool:p1", "pit": True, "n": 3,
                                     "sha256": "m1"}],
                        "intervals_sha256": "iv2", "universe_mode": "daily"}),
        _bars_source(), _inputs(), role="bars")
    ok("① 换逐日成分区间 ⇒ 指纹 miss", MC.key_of(sp_iv) != MC.key_of(sp0))
    sp_ep, _ = MC.spec_from_run(_run_meta(), _bars_source(),
                                _inputs(snapshot_before=101, snapshot_after=101),
                                role="bars")
    ok("① 换数据水位 ⇒ 指纹 miss", MC.key_of(sp_ep) != MC.key_of(sp0))


def case1b_fin_sql() -> None:
    print("[1b] fin_sql 内容进 key（取两份声明了不同 fin_sql 的真实策略文件）")
    ex = _HERE.parents[1] / "examples" / "ashare"
    pairs = [(ex / "b2_lowvol.py", "b2_ind.sql"),
             (ex / "b2_managed.py", "b2_managed_ind.sql")]
    if not all(p.exists() for p, _ in pairs):
        ok("①b 夹具前提：两个真实策略文件在", False, str([str(p) for p, _ in pairs]))
        return
    sql_dir = _HERE.parents[1] / "fin_sql"
    vals = [MC._fin_sql_sha(str(p)) for p, _ in pairs]
    ok("①b 不同 fin_sql 文件 ⇒ 不同 sha（内容进 key）",
       bool(vals[0]) and bool(vals[1]) and vals[0] != vals[1],
       f"{vals[0][:10]} vs {vals[1][:10]}")
    want = MC._sha256_file(str(sql_dir / pairs[0][1]))
    ok("①b sha 就是 fin_sql 文件内容的 sha（与读文件同源）", vals[0] == want,
       f"{vals[0][:10]} vs {want[:10]}")
    ok("①b 取不到策略文件 ⇒ 空串（不伪造）", MC._fin_sql_sha(None) == "")


# ---------------------------------------------------------------- ② 复用 / 体积


def case2_five_runs_one_copy(tmp: Path) -> None:
    print("[2] 同参数连跑 5 次 ⇒ 缓存只 1 份、run 目录 ≤ 5 MB（pointer 模式）")
    _env_mode("pointer")
    runs = tmp / "runs"
    cache = tmp / "cache"
    payload = b"B" * (2 * 1024 * 1024)        # 2 MB 假 bars
    infos = []
    for i in range(5):
        d = _mk_run(runs, f"t_{20260101 + i}", payload)
        infos.append(_pack(d, cache))
    entries = MC.load_entries(str(cache))
    ok("② 缓存里只有 1 份实体", len(entries) == 1, f"{len(entries)} 条")
    ok("② 后 4 次都是 reused（同内容命中）",
       [i["refs"][0]["mode"] for i in infos[1:]] == ["cache"] * 4,
       str([i["refs"][0]["mode"] for i in infos]))
    if len(entries) == 1:
        ok("② 缓存实体字节 = 原始 2 MB", int(entries[0]["bytes"]) == len(payload),
           str(entries[0]["bytes"]))
    sizes = [_dir_bytes(runs / f"t_{20260101 + i}") for i in range(5)]
    ok("② 5 个 run 目录各 ≤ 5 MB（大件已搬走，只剩指针）",
       all(s <= 5 * 1024 * 1024 for s in sizes), str(sizes))
    ok("② run 目录里留的是 `bars.day.ref.json`（不是实体）",
       all((runs / f"t_{20260101 + i}" / "inputs" / "bars.day.ref.json").exists()
           for i in range(5))
       and not any((runs / f"t_{20260101 + i}" / "inputs" / "bars.day.parquet").exists()
                   for i in range(5)))
    ref = json.loads((runs / "t_20260101" / "inputs" / "bars.day.ref.json").read_text(
        encoding="utf-8"))
    ok("② 指针里 spec 整份存（缓存淘汰后可按 spec 重建）",
       isinstance(ref.get("spec"), dict) and ref["spec"].get("data_epoch") == "biz:100",
       str(ref.get("spec"))[:120])
    ok("② 指针指向缓存实体且 sha256 有值",
       os.path.isfile(str(ref.get("path"))) and len(str(ref.get("sha256"))) == 64)
    ok("② `.source.json` / decisions / manage_state 一件没动",
       (runs / "t_20260101" / "inputs" / "bars.day.source.json").exists()
       and (runs / "t_20260101" / "decisions.parquet").exists()
       and (runs / "t_20260101" / "manage_state" / "equity.parquet").exists())


def case2b_boundary(tmp: Path) -> None:
    print("[2b] 边界：可缓存集合 ⊆ pruner 清理集合（`funding` 绝不被接管）")
    _env_mode("pointer")
    from strategy.pipeline import _INPUT_BIG_PREFIXES

    ok("②b CACHEABLE_PREFIXES 与 `pipeline._INPUT_BIG_PREFIXES` 同族",
       tuple(MC.CACHEABLE_PREFIXES) == tuple(_INPUT_BIG_PREFIXES),
       f"{MC.CACHEABLE_PREFIXES} vs {_INPUT_BIG_PREFIXES}")
    cache = tmp / "cache2b"
    d = _mk_run(tmp / "r2b", "z1_20260101", b"Z" * 1024,
                extra={"funding.parquet": b"F" * 2048})
    info = _pack(d, cache)
    names = [r["basename"] for r in info["refs"]]
    ok("②b bars 被接管", "bars.day.parquet" in names, str(names))
    ok("②b funding.parquet **没有**被接管（实体仍在、无指针）",
       (d / "inputs" / "funding.parquet").exists()
       and not (d / "inputs" / "funding.ref.json").exists(), str(names))


def case2c_link_mode(tmp: Path) -> None:
    print("[2c] link 模式：5 次同参数 ⇒ 物理 1 份（同一 inode）且文件照常可读")
    _env_mode("link")
    try:
        runs = tmp / "runs2c"
        cache = tmp / "cache2c"
        payload = b"L" * (1024 * 1024)
        infos = []
        for i in range(5):
            d = _mk_run(runs, f"l_{20260101 + i}", payload)
            infos.append(_pack(d, cache))
        entries = MC.load_entries(str(cache))
        ok("②c 缓存里 1 份实体", len(entries) == 1, f"{len(entries)} 条")
        ok("②c 5 个 run 目录**都还有实体**（透明：消费方照旧能读）",
           all((runs / f"l_{20260101 + i}" / "inputs" / "bars.day.parquet").exists()
               for i in range(5)))
        inodes = {os.stat(str(runs / f"l_{20260101 + i}" / "inputs" / "bars.day.parquet")).st_ino
                  for i in range(5)}
        inodes.add(os.stat(str(entries[0]["path"])).st_ino)
        ok("②c 5 个 run 目录 + 缓存 = **同一个 inode**（物理 1 份）",
           len(inodes) == 1, f"inodes={len(inodes)}")
        ok("②c 内容可读且一致（硬链接没破坏文件）",
           (runs / "l_20260101" / "inputs" / "bars.day.parquet").read_bytes() == payload)
        ok("②c 指针记 mode=link（不是 pointer 的搬走）",
           all(i["refs"][0]["mode"] == "link" for i in infos),
           str([i["refs"][0]["mode"] for i in infos]))
        ok("②c verify 判为 entity（本地就有文件，不需要 restore）",
           len(MC.verify_run(str(runs / "l_20260101"), root=str(cache))["entity"]) == 1)
    finally:
        _env_mode(None)


# ---------------------------------------------------------------- ③ 撞 key 不复用


def case3_sha_mismatch(tmp: Path) -> None:
    print("[3] 同 key 不同字节 ⇒ 不复用（本地保留 + sha_mismatch 留痕）")
    _env_mode("pointer")
    cache = tmp / "cache3"
    a = _mk_run(tmp / "r3a", "a_20260101", b"A" * 1024)
    _pack(a, cache)
    b = _mk_run(tmp / "r3b", "b_20260101", b"B" * 1024)      # 同 spec、不同内容
    info = _pack(b, cache)
    ok("③ 第二次的 mode=sha_mismatch", info["refs"][0]["mode"] == "sha_mismatch",
       str(info["refs"][0].get("mode")))
    ok("③ 本地实体**仍在**（宁可不缓存，也不给错数据）",
       (tmp / "r3b" / "b_20260101" / "inputs" / "bars.day.parquet").exists())
    ok("③ 指针记 local_only 并写明原因",
       json.loads((tmp / "r3b" / "b_20260101" / "inputs" / "bars.day.ref.json").read_text(
           encoding="utf-8")).get("local_only") is True)
    ok("③ 缓存仍只有 1 份（旧的没被覆盖）", len(MC.load_entries(str(cache))) == 1)


# ---------------------------------------------------------------- ④ 水位 fail-closed


def case4_epoch_failclosed(tmp: Path) -> None:
    print("[4] 数据水位算不出 ⇒ 不入缓存（fail-closed）")
    _env_mode("pointer")
    cache = tmp / "cache4"
    d1 = _mk_run(tmp / "r4", "d1_20260101", b"D" * 1024)
    i1 = _pack(d1, cache, inputs=_inputs(dirty=True))
    ok("④ dirty=true ⇒ mode=no_epoch", i1["mode"] == "no_epoch", str(i1.get("reason"))[:60])
    ok("④ dirty 时实体原样留着", (d1 / "inputs" / "bars.day.parquet").exists())
    ok("④ dirty 时不写指针", not (d1 / "inputs" / "bars.day.ref.json").exists())
    d2 = _mk_run(tmp / "r4", "d2_20260101", b"D2" * 1024)
    i2 = _pack(d2, cache, inputs={"lake": None, "snapshot_before": None,
                                 "snapshot_after": None, "verified": False, "dirty": False})
    ok("④ 无 lake ⇒ mode=no_epoch", i2["mode"] == "no_epoch", str(i2.get("reason"))[:60])
    ok("④ 无 lake 时缓存里 0 条", len(MC.load_entries(str(cache))) == 0)
    # 取证函数本身的三态
    ok("④ epoch_of_inputs：等号 ⇒ 有水位",
       MC.epoch_of_inputs(_inputs())[0] == "biz:100")
    ok("④ epoch_of_inputs：探测失败 ⇒ 空串 + 原因",
       MC.epoch_of_inputs({"lake": "biz", "snapshot_before": None,
                           "snapshot_after": None})[0] == "")


# ---------------------------------------------------------------- ⑤ 逃生口


def case5_disabled(tmp: Path) -> None:
    print("[5] 缺省 = 旧行为（不设环境变量时一个字节都不碰）；显式 off 同")
    cache = tmp / "cache5"
    d = _mk_run(tmp / "r5", "e1_20260101", b"E" * 4096)
    before = _dir_bytes(d)
    _env_mode(None)                                  # 缺省
    try:
        info = _pack(d, cache)
    finally:
        _env_mode(None)
    ok("⑤ 缺省（不设变量）⇒ mode=disabled", info["mode"] == "disabled", str(info)[:120])
    ok("⑤ 实体还在、体积不变", (d / "inputs" / "bars.day.parquet").exists()
       and _dir_bytes(d) == before)
    ok("⑤ 没有指针、缓存里 0 条",
       not (d / "inputs" / "bars.day.ref.json").exists()
       and len(MC.load_entries(str(cache))) == 0)


# ---------------------------------------------------------------- ⑥ 自愈 / 核验


def case6_verify_restore(tmp: Path) -> None:
    print("[6] verify 三态 + restore 自愈")
    _env_mode("pointer")
    cache = tmp / "cache6"
    d = _mk_run(tmp / "r6", "f1_20260101", b"F" * 4096)
    _pack(d, cache)
    v = MC.verify_run(str(d), root=str(cache))
    ok("⑥ 刚 pack 完：cached=1 / entity=0 / broken=0",
       len(v["cached"]) == 1 and not v["entity"] and not v["broken"], str(v)[:120])
    ent = MC.load_entries(str(cache))
    os.remove(str(ent[0]["path"]))                       # 缓存被淘汰
    v2 = MC.verify_run(str(d), root=str(cache))
    ok("⑥ 缓存被淘汰 ⇒ 判 broken（不可复现要能变红）", len(v2["broken"]) == 1, str(v2["broken"]))
    r1 = MC.restore_run(str(d), root=str(cache))
    ok("⑥ 条目缺失 ⇒ restore 报 missing（不造数据）",
       len(r1["missing"]) == 1 and not r1["restored"], str(r1)[:120])
    # 按**指针里的 spec** 重建一份（这正是"缓存被淘汰后老 run 仍可复现"的路径）
    ref = json.loads((d / "inputs" / "bars.day.ref.json").read_text(encoding="utf-8"))
    src = tmp / "rebuild.parquet"
    src.write_bytes(b"F" * 4096)
    got = MC.store_file(str(src), MC.MatSpec(**ref["spec"]), root=str(cache))
    ok("⑥ 按 ref 里的 spec 重建 ⇒ key 与指针一致（确定性重建）",
       got.get("key") == ref.get("key"), f"{got.get('key')} vs {ref.get('key')}")
    r2 = MC.restore_run(str(d), root=str(cache))
    ok("⑥ 条目回来了 ⇒ restore 拷回且 sha 一致",
       len(r2["restored"]) == 1 and not r2["sha_mismatch"], str(r2)[:120])
    ok("⑥ 拷回的实体字节与原始一致",
       (d / "inputs" / "bars.day.parquet").read_bytes() == b"F" * 4096)


# ---------------------------------------------------------------- ⑦ 淘汰


def case7_prune(tmp: Path) -> None:
    print("[7] mat prune：缺省只出计划，--apply 后体积下降")
    _env_mode("pointer")
    cache = tmp / "cache7"
    # 两条不同 spec 的条目（同内容 ⇒ 会被 sha 去重，所以用不同内容）
    for i in range(2):
        src = tmp / f"p{i}.parquet"
        src.write_bytes(bytes([65 + i]) * (1024 * (i + 1)))
        MC.store_file(str(src), _base_spec(data_epoch=f"biz:{200 + i}"), root=str(cache))
    n0 = len(MC.load_entries(str(cache)))
    pl_ = MC.prune(min_age_days=0, apply_=False, root=str(cache))
    ok("⑦ 计划里两条都是候选", pl_["candidates"] == n0 and n0 == 2, str(pl_)[:160])
    ok("⑦ --plan 不删（条目数不变）", len(MC.load_entries(str(cache))) == n0)
    res = MC.prune(min_age_days=0, apply_=True, root=str(cache))
    ok("⑦ --apply 后条目清空且体积归零",
       res["removed"] == n0 and len(MC.load_entries(str(cache))) == 0,
       f"removed={res['removed']}")
    st = MC.stats(str(cache))
    ok("⑦ stats 读数为 0 条 0 MB", st["entries"] == 0 and st["bytes"] == 0)


def case8_cli(tmp: Path) -> None:
    print("[8] CLI 面：mat list / verify / restore（envelope schema=1）")
    from strategy.cli import main as cli_main
    cache = tmp / "cache8"
    _env_mode("pointer")
    os.environ[MC.ENV_ROOT] = str(cache)
    try:
        d = _mk_run(tmp / "r8", "g1_20260101", b"G" * 2048)
        _pack(d, cache)
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["mat", "list", "--json"])
        env = json.loads(buf.getvalue().strip().splitlines()[-1])
        ok("⑧ mat list rc=0 且 envelope ok", rc == 0 and env.get("ok") is True, str(rc))
        ok("⑧ mat list 报 1 条条目", (env.get("data") or {}).get("entries") == 1,
           str((env.get("data") or {}).get("entries")))
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["mat", "verify", "--run", str(d), "--json"])
        env = json.loads(buf.getvalue().strip().splitlines()[-1])
        ok("⑧ mat verify 干净 ⇒ rc=0 / broken 0",
           rc == 0 and not (env.get("data") or {}).get("broken"), str(rc))
        for e in MC.load_entries(str(cache)):
            os.remove(str(e["path"]))
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["mat", "verify", "--run", str(d), "--json"])
        env = json.loads(buf.getvalue().strip().splitlines()[-1])
        ok("⑧ 缓存被淘汰 ⇒ mat verify rc=1（判据能变红）",
           rc == 1 and len((env.get("data") or {}).get("broken") or []) == 1, str(rc))
    finally:
        os.environ.pop(MC.ENV_ROOT, None)
        _env_mode(None)


def main() -> int:
    print("== DEF-20261026-16 判据：物化缓存 ==")
    case1_fingerprint()
    case1b_fin_sql()
    with tempfile.TemporaryDirectory(prefix="_adata_matcache_") as td:
        tmp = Path(td)
        case2_five_runs_one_copy(tmp)
        case2b_boundary(tmp)
        case2c_link_mode(tmp)
        case3_sha_mismatch(tmp)
        case4_epoch_failclosed(tmp)
        case5_disabled(tmp)
        case6_verify_restore(tmp)
        case7_prune(tmp)
        case8_cli(tmp)
    print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
