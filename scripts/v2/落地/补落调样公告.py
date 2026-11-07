# -*- coding: utf-8 -*-
"""把"中证调样公告链"的**源数据**落进原始层（域 `pool`）—— 7 个 csi 池的重建输入。

背景（2026-10-18 老板拍板执行）：
  `index_cons_history`（7 个 csi 池的规则 SQL 依赖）由 `中证成分区间重建.py` 从
  `元数据/中证调样公告/{详情,附件,锚点}` 重建。而该目录被 **`.gitignore:114` 整目录忽略**、
  也不在原始层、也不在备份口径内 ⇒ 一旦丢失，这 7 个池（含 A 股主力 `csi800_pit`）**永久不可重建**，
  而门禁全绿。

本脚本（幂等）：
  · 详情 → `raw/pool/<publishDate>/ann_<id>.json.gz`
  · 附件 → `raw/pool/<publishDate>/att_<文件名>.gz`（日期继承所属公告）
  · 锚点 → `raw/pool/<文件 mtime 自然日>/<code>cons.xls.gz`
    （`中证成分区间重建.py` 下载锚点时**自己也会落**一份；这里补的是"它落了以后本地才有的"那类）
  · **逐字节核对**：gunzip 后 sha256 必须等于原文件
  · 落完**自校验**「本地份数 ≤ 原始层份数」（= `池库体检.csi_rebuild_inputs_check` 的硬断言口径）
    ⇒ 本脚本退出码 0 就意味着那条硬断言成立

🔴 **为什么必须有 `--only-missing`（2026-11-05，DEF-20261105-04 根因修）**：
  写 `元数据/中证调样公告/` 的链路（`落地/中证调样公告落地.py`，由凌晨 `rawbackfill/b1` 的
  `原始层规则.BACKFILL["pool"]` 驱动）**只写本地、不落原始层**（其 docstring §原始层 第 1 条
  的既有口径："元数据目录本身就是原件存档，不重复落"）——而 2026-10-18 老板拍的判据要求
  "本地有的重建输入，原始层必须有副本" ⇒ 两条口径互斥，每晚 03:5x 落地完就**必然新增缺口**
  （实测 2026-11-05 03:52 新增 详情 20 + 附件 12）。现在补落已挂进该链路（`BACKFILL["pool"]`
  第 2 条命令），用 `--only-missing` 每次只补"原始层还没有的"（2026-11-05 实测全量 782 份
  逐字节核对 22.8s；`--only-missing` 无缺口时 <1s），免得占掉补拉窗口的预算。

用法：
    python 补落调样公告.py                 # 全量逐字节核对（审计用；782 份 ≈ 23s）
    python 补落调样公告.py --only-missing  # 只补原始层还没有的（幂等；日更链用这个）
    python 补落调样公告.py --dry-run       # 只报不写
退出码：0 = 全部一致且落完无缺口 / 1 = 有字节不符或有本地文件落不进原始层 / 2 = 用法错
"""
import gzip
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, r"E:\\A-data\\scripts\\v2")
import 原始层 as RAW                     # noqa: E402  （RAW.RAW_ROOT 作幂等判定，跟随开关/注入）
from 原始层 import write as raw_write    # noqa: E402

META = Path(r"E:\\A-data\\元数据\\中证调样公告")
DOMAIN = "pool"
# ── CLI 守卫（.agents\\docs\\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
# -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
# `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
_KNOWN_FLAGS = ('--dry-run', '--only-missing')
_VALUE_FLAGS = ()
import os as _os_q, sys as _sys_q
_here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
    if _d_q not in _sys_q.path:
        _sys_q.path.insert(0, _d_q)
from _cli import guard_argv as _guard_q   # noqa: E402
_guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
         command="补落调样公告", allow_positional=False)
DRY = "--dry-run" in sys.argv
ONLY_MISSING = "--only-missing" in sys.argv


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def raw_idents() -> set[str]:
    """原始层 `pool` 域里**已存在**的标识集合（`foo.gz` → `foo`）。"""
    root = Path(RAW.RAW_ROOT) / DOMAIN
    out: set[str] = set()
    if not root.is_dir():
        return out
    for f in root.rglob("*.gz"):
        out.add(f.name[:-3])
    return out


def _mtime_day(p: Path) -> str:
    return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d")


def collect() -> tuple[list[dict], list[str]]:
    """列出"本地有、应当落原始层"的条目。返回 `(items, problems)`。

    item = `{kind, day, ident, path, url, note}`；**不读字节**（`--only-missing` 时要能跳过）。
    `day=None` 的条目 = 本地文件解析不出日期 ⇒ 落不了，进 `problems`（判据会红，别静默吞）。
    """
    items: list[dict] = []
    problems: list[str] = []
    ann_day: dict[str, str] = {}

    # ① 详情（publishDate 作目录日）
    for f in sorted((META / "详情").glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:                                   # noqa: BLE001
            problems.append(f"详情 {f.name} 解析失败（落不了）：{type(e).__name__}: {e}")
            continue
        aid = str(d.get("id") or f.stem)
        pub = str(d.get("publishDate") or "")
        day = (f"{pub[:4]}-{pub[4:6]}-{pub[6:8]}"
               if len(pub) >= 8 and pub[:8].isdigit()
               else _mtime_day(f))
        ann_day[aid] = day
        items.append({"kind": "详情", "day": day, "ident": f"ann_{aid}.json", "path": f,
                      "url": "csindex:announcement",
                      "note": "csindex 调样公告详情（原件 JSON）"})

    # ② 附件（日期继承所属公告；文件名形如 <aid>__<原名>）
    if (META / "附件").is_dir():
        for f in sorted((META / "附件").iterdir()):
            if not f.is_file():
                continue
            aid = f.name.split("__")[0]
            day = ann_day.get(aid) or _mtime_day(f)
            items.append({"kind": "附件", "day": day, "ident": f"att_{f.name}", "path": f,
                          "url": "csindex:attachment",
                          "note": f"csindex 调样公告附件（原样字节；公告 id={aid}）"})

    # ③ 锚点（cons.xls；`中证成分区间重建.py` 自己也会落，这里补它漏的）
    if (META / "锚点").is_dir():
        for f in sorted((META / "锚点").glob("*.xls")):
            items.append({"kind": "锚点", "day": _mtime_day(f), "ident": f.name, "path": f,
                          "url": "csindex:autofile/cons.xls",
                          "note": "csindex 官方样本名单锚点（原样字节）"})
    return items, problems


def counts_of(meta: Path | None = None) -> dict:
    """本地份数（口径与 `池库体检.csi_rebuild_inputs_check` 一致；权威判据在那边，这里只自校验）。"""
    m = META if meta is None else meta
    return {
        "详情": len(list((m / "详情").glob("*.json"))) if (m / "详情").is_dir() else 0,
        "附件": len([p for p in (m / "附件").iterdir() if p.is_file()])
                if (m / "附件").is_dir() else 0,
        "锚点": len(list((m / "锚点").glob("*.xls"))) if (m / "锚点").is_dir() else 0,
    }


def counts_raw() -> dict:
    """原始层份数（按文件名前缀判定，与 `池库体检.csi_rebuild_inputs_check` 同口径）。"""
    root = Path(RAW.RAW_ROOT) / DOMAIN
    c = {"详情": 0, "附件": 0, "锚点": 0}
    if root.is_dir():
        for f in root.rglob("*.gz"):
            n = f.name
            if n.startswith("ann_"):
                c["详情"] += 1
            elif n.startswith("att_"):
                c["附件"] += 1
            elif n.endswith("cons.xls.gz"):
                c["锚点"] += 1
    return c


def land(day: str, ident: str, body: bytes, url: str, note: str) -> bool:
    """落一份并逐字节核对；返回是否一致。"""
    if DRY:
        print(f"  [dry] {day} {ident} {len(body)}B")
        return True
    r = raw_write(DOMAIN, day, ident, body, url=url, note=note)
    if r.get("error"):
        print(f"  ✗ 原始层写入失败 {ident}: {r.get('error')}")
        return False
    if r.get("skipped"):
        print(f"  ✗ 原始层开关关闭，{ident} 没落（{r.get('skipped')}）")
        return False
    got = gzip.decompress(Path(r["path"]).read_bytes())
    ok = sha(got) == sha(body)
    if not ok:
        print(f"  ✗ 逐字节不符 {ident}")
    return ok


def main() -> int:
    items, problems = collect()
    have = raw_idents() if ONLY_MISSING else set()
    n_ok = n_skip = n_bad = 0
    per_kind = {"详情": [0, 0], "附件": [0, 0], "锚点": [0, 0]}
    for it in items:
        if ONLY_MISSING and it["ident"] in have:
            n_skip += 1
            continue
        body = it["path"].read_bytes()
        ok = land(it["day"], it["ident"], body, it["url"], it["note"])
        n_ok += ok
        n_bad += 0 if ok else 1
        per_kind[it["kind"]][0 if ok else 1] += 1
    for p in problems:
        print(f"  ⚠️ {p}")
    print(f"落盘：{n_ok} 成功 / {n_bad} 失败"
          + (f" / --only-missing 跳过 {n_skip} 份（原始层已有）" if ONLY_MISSING else "")
          + f"（本清单共 {len(items)} 份）", flush=True)
    for k, (o, b) in per_kind.items():
        print(f"  {k}：{o} 成功 / {b} 失败", flush=True)

    # ── 自校验：「本地份数 ≤ 原始层份数」—— 与 池库体检 硬断言同口径 ──────────────
    local, have2 = counts_of(), counts_raw()
    gaps = {k: local[k] - have2[k] for k in ("详情", "附件", "锚点") if local[k] > have2[k]}
    if DRY:
        print(f"==> [dry] 未写盘，跳过自校验（本地 {local} / 原始层 {have2}）")
        return 0 if not problems else 1
    print(f"==> 自校验：本地 {local} / 原始层 {have2}"
          + ("（≤ 全部成立）" if not gaps else f" ⇒ **仍缺 {gaps}**"))
    bad_total = n_bad + len(problems) + len(gaps)
    if bad_total:
        print(f"判读：FAIL（{bad_total} 项：字节不符/落不了/仍缺）")
        return 1
    if n_ok == 0 and n_skip:
        # ⚠️ 别把"没核"说成"一致"：`--only-missing` 跳过 = 只判了覆盖，没复核字节。
        print(f"判读：PASS（`--only-missing` 跳过 {n_skip} 份：原始层已有；"
              f"本次**未逐字节复核**，要复核跑不带该旗标的全量档）")
    else:
        print(f"判读：PASS（本次落 {n_ok} 份全部逐字节一致；"
              f"本地持有的重建输入在原始层都有副本）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
