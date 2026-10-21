# -*- coding: utf-8 -*-
"""把"中证调样公告链"的**源数据**落进原始层（域 `pool`）—— 7 个 csi 池的重建输入。

背景（2026-10-18 老板拍板执行）：
  `index_cons_history`（7 个 csi 池的规则 SQL 依赖）由 `中证成分区间重建.py` 从
  `元数据/中证调样公告/{详情,附件,锚点}` 重建。而该目录被 **`.gitignore:114` 整目录忽略**、
  也不在原始层、也不在备份口径内 ⇒ 一旦丢失，这 7 个池（含 A 股主力 `csi800_pit`）**永久不可重建**，
  而门禁全绿。

本脚本：
  · 详情 217 份 JSON → `raw/pool/<publishDate>/ann_<id>.json.gz`（目录日用公告的 publishDate）
  · 附件 84 份（xls/pdf/…） → `raw/pool/<publishDate>/att_<文件名>.gz`（日期继承所属公告）
  · **逐字节核对**：gunzip 后 sha256 必须等于原文件
  · 幂等：重复跑只覆盖、不重复追加索引

用法：python -u _补落调样公告.py [--dry-run]
"""
import gzip
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, r"E:\A-data\scripts\v2")
from 原始层 import write as raw_write  # noqa: E402

META = Path(r"E:\A-data\元数据\中证调样公告")
# ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
# -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
# `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
_KNOWN_FLAGS = ('--dry-run',)
_VALUE_FLAGS = ()
import os as _os_q, sys as _sys_q
_here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
    if _d_q not in _sys_q.path:
        _sys_q.path.insert(0, _d_q)
from _cli import guard_argv as _guard_q
_guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
          command="补落调样公告", allow_positional=False)
DRY = "--dry-run" in sys.argv


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def land(day: str, ident: str, body: bytes, url: str, note: str) -> bool:
    """落一份并逐字节核对；返回是否一致。"""
    if DRY:
        print(f"  [dry] {day} {ident} {len(body)}B")
        return True
    r = raw_write("pool", day, ident, body, url=url, note=note)
    got = gzip.decompress(Path(r["path"]).read_bytes())
    ok = sha(got) == sha(body)
    if not ok:
        print(f"  ✗ 逐字节不符 {ident}")
    return ok


# ── ① 详情（publishDate 作目录日）────────────────────────────────────────────
ann_day: dict[str, str] = {}
ok1 = bad1 = 0
for f in sorted((META / "详情").glob("*.json")):
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except Exception as e:                                   # noqa: BLE001
        print(f"  ⚠️ 跳过（解析失败）{f.name}: {e}")
        bad1 += 1
        continue
    aid = str(d.get("id") or f.stem)
    pub = str(d.get("publishDate") or "")
    day = (f"{pub[:4]}-{pub[4:6]}-{pub[6:8]}"
           if len(pub) >= 8 and pub[:8].isdigit()
           else datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d"))
    ann_day[aid] = day
    body = f.read_bytes()
    ok = land(day, f"ann_{aid}.json", body, "csindex:announcement",
              "csindex 调样公告详情（原件 JSON）")
    ok1 += ok
    bad1 += (not ok)
print(f"详情：{ok1} 成功 / {bad1} 失败（共 {len(list((META / '详情').glob('*.json')))} 份）", flush=True)

# ── ② 附件（日期继承所属公告；文件名形如 <aid>__<原名>）──────────────────────
ok2 = bad2 = 0
for f in sorted((META / "附件").iterdir()):
    if not f.is_file():
        continue
    aid = f.name.split("__")[0]
    day = ann_day.get(aid) or datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d")
    body = f.read_bytes()
    ok = land(day, f"att_{f.name}", body, "csindex:attachment",
              f"csindex 调样公告附件（原样字节；公告 id={aid}）")
    ok2 += ok
    bad2 += (not ok)
print(f"附件：{ok2} 成功 / {bad2} 失败（共 {len(list((META / '附件').iterdir()))} 份）", flush=True)

total_ok = ok1 + ok2
print(f"==> 合计 {total_ok} 份逐字节一致；失败 {bad1 + bad2}")
sys.exit(0 if bad1 + bad2 == 0 else 1)
