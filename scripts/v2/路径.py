# -*- coding: utf-8 -*-
r"""三层架构路径 **单一来源**（2026-10-17 老板令：原始层 / 事实层迁 D 盘）。

分层与落盘位置（写死）
=======================
    E:\A-data\           仓根 —— 代码 / 文档 / 技能 / 元数据 / **业务层 ducklake\*** /
                         正文存档（ann_md·rep_md）/ 日志 / 报告 / 工作区
    D:\A-data\raw\       **原始层** —— 源返回的原样字节（.gz）。任何数据第一步只能落这里
    D:\A-data\fact\      **事实层** —— 从原始层初步清洗出来的 parquet（1min/etf/xdxr/财务…）
    E:\A-data\ducklake*  **业务层** —— 从事实层进一步清洗/计算，**计算直接取自此处**

为什么要这个模块（而不是各脚本各写一份字面量）
===============================================
2026-10-17 迁移时全仓清点：**39 个源码文件 / 78 处**直接写死了事实层或原始层的路径
（`ROOT / "parquet_v2" / ...`、`Path(r"E:\A-data\parquet_v2\...")`、SQL 里的
`read_parquet('E:/A-data/parquet_v2/...')`）。各写一份 = 78 个盘符耦合点，改一次盘要动
78 处且必然漏 —— 漏一处就是「读到别处的数据还一路绿灯」。单一来源之后：改盘只改本文件。

覆盖（环境变量）
=================
`ADATA_ROOT` / `ADATA_RAW_ROOT` / `ADATA_FACT_ROOT` —— 灾难恢复、恢复演练、异路径加载用
（把仓库或数据放到别处时不必改代码）。**fail-closed**：显式设了环境变量而目标不是目录 ⇒
**立刻抛错**，绝不静默退到默认值（静默退 = 最危险的失败形态：读错数据却不报错）。

判据
=====
`check()` 给门禁与自检用：
  · 三层目录存在；
  · **终态要求：`E:\A-data\parquet_v2` 不得是 junction**（迁移过渡态用过 junction，
    终态是代码直接指向 D —— 留着 junction 就等于"代码没改也能跑"，把漏改藏起来）。
"""
from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_RAW = r"D:\A-data\raw"
_DEFAULT_FACT = r"D:\A-data\fact"


def _resolve(env: str, default: str) -> Path:
    v = os.environ.get(env)
    p = Path(v) if v else Path(default)
    if v and not p.is_dir():
        raise RuntimeError(
            f"{env}={v!r} 不是已存在的目录 —— 拒绝启动（fail-closed，见 scripts\\v2\\路径.py）"
        )
    return p


def _resolve_root() -> Path:
    """仓库根：缺省 = 本文件的上两级（scripts\\v2\\路径.py → E:\\A-data）。
    用推导而非字面量 —— 从快照恢复到别处时推导值自动跟着走；真正写死盘符的只有
    下面的两个数据层常量（D:\\A-data\\raw / fact），它们由环境变量提供逃生通道。
    """
    return _resolve("ADATA_ROOT", str(Path(__file__).resolve().parents[2]))


#: 仓库根（代码 / 文档 / 业务层 / 正文存档 / 日志）
ROOT: Path = _resolve_root()


#: 原始层：源原样字节（D 盘）
RAW_ROOT: Path = _resolve("ADATA_RAW_ROOT", _DEFAULT_RAW)
#: 事实层：初步清洗后的 parquet（D 盘）
FACT_ROOT: Path = _resolve("ADATA_FACT_ROOT", _DEFAULT_FACT)

#: 过渡期旧位置（E 侧 junction / 旧目录）—— 只给判据与迁移脚本用，**业务代码不要引用**。
LEGACY_FACT_DIR: Path = ROOT / "parquet_v2"
LEGACY_FACT_DIR_BAK: Path = ROOT / "_old_parquet_v2_20261017"

#: 业务层九个在役 lake 仍在仓根下（**2026-10-17 迁移不动**；catalog.db 里硬绑绝对路径）
LAKE_KEYS = ("biz", "fin", "idx", "pools", "ind", "crypto", "ann", "rep", "fut")


def lake_dir(key: str) -> Path:
    """业务层 lake 目录（`biz` → `E:\\A-data\\ducklake`，其余 `ducklake_<key>`）。"""
    return ROOT / ("ducklake" if key == "biz" else f"ducklake_{key}")


#: 正文存档（老板 2026-10-17：公告/研报等特殊数据仍留 E 盘、保持高新鲜度）
ANN_MD_ROOT: Path = ROOT / "ann_md"
REP_MD_ROOT: Path = ROOT / "rep_md"


def is_junction(p: Path) -> bool:
    """Windows 目录 junction（reparse point MOUNT_POINT）判定。

    注意 `os.path.islink()` 对 junction 返回 **False**（它不是符号链接），所以必须看
    reparse tag —— 2026-10-17 迁移期用 junction 做过过渡态，判据必须能认出它。
    """
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) == 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT


def check() -> dict:
    """三层就位自检（门禁 / 自检用）。返回 dict，`ok` 为总判。"""
    r = {
        "root": str(ROOT),
        "raw_root": str(RAW_ROOT),
        "fact_root": str(FACT_ROOT),
        "raw_exists": RAW_ROOT.is_dir(),
        "fact_exists": FACT_ROOT.is_dir(),
        "raw_is_junction": is_junction(RAW_ROOT),
        "fact_is_junction": is_junction(FACT_ROOT),
        "legacy_junction_dirs": [],
        "ducklake_present": [k for k in LAKE_KEYS if lake_dir(k).is_dir()],
    }
    if LEGACY_FACT_DIR.is_dir():
        for c in sorted(LEGACY_FACT_DIR.iterdir()):
            if is_junction(c):
                r["legacy_junction_dirs"].append(c.name)
    r["ok"] = bool(
        r["raw_exists"]
        and r["fact_exists"]
        and not r["raw_is_junction"]
        and not r["fact_is_junction"]
        and not r["legacy_junction_dirs"]
        and len(r["ducklake_present"]) >= 9
    )
    return r


def _main() -> int:
    import json
    import sys

    # 🔴 GBK 控制台护栏（2026-10-19 修，已知陷阱 14 的同型复发）：人读分支要打印 ✓/✗，
    # 而 Windows 计划任务与管道重定向下 stdout 是 cp936（不带 PYTHONIOENCODING）⇒
    # 直接 UnicodeEncodeError 崩在打印行上，表现为「三层架构唯一自检入口 rc=1 且无结论」。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    r = check()
    if "--json" in sys.argv:
        print(json.dumps({"schema": 1, "cmd": "路径.check", "ok": r["ok"], "data": r}, ensure_ascii=False))
    else:
        print("[路径] 三层架构单一来源自检")
        print(f"  仓根     {r['root']}")
        print(f"  原始层   {r['raw_root']}  存在={'✓' if r['raw_exists'] else '✗'}  junction={'是(✗)' if r['raw_is_junction'] else '否(✓)'}")
        print(f"  事实层   {r['fact_root']}  存在={'✓' if r['fact_exists'] else '✗'}  junction={'是(✗)' if r['fact_is_junction'] else '否(✓)'}")
        print(f"  业务层   {len(r['ducklake_present'])}/9 个 lake 在仓根下")
        if r["legacy_junction_dirs"]:
            print(f"  ✗ E 侧遗留 junction {len(r['legacy_junction_dirs'])} 个（终态不得有）：{r['legacy_junction_dirs'][:5]}")
        print(f"  结论 {'OK' if r['ok'] else 'FAIL'}")
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(_main())
