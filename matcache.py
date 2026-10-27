"""物化缓存（DEF-20261026-16）：bars / ind / entries 内容寻址、run 目录只存指针、LRU 淘汰。

为什么要有它
------------
物化产物（`inputs/bars.*.parquet` / `ind.*.parquet`）是「业务层表 → 引擎宽表」的装配结果：
双视图（`raw_* = 后复权 ÷ adj_factor`）、逐日池成员 `in_universe`、窗口裁剪 + 预热前伸。
它**必须存在**（引擎只吃 parquet，manage 的 ctx 跨连接读不到视图），但**不该每个 run 各存一份**：

    A 股日线 2 个月一份 89.9 MB；加密 1m 一份可达 4.66 GB；
    同参数连跑 5 次 = 5 份**逐字节相同**的副本（缺陷单 §1 实测）。

本模块把「存在哪」与「是什么」分开：**内容寻址 + 引用**。run 目录里留下
`inputs/<原名>.ref.json` 指针（含整份 spec，缓存被淘汰后仍可确定性重建），实体只存一份。

口径与边界（**先读再改**）
--------------------------
1. **不改物化路径**：`sources.materialize_*` 与 `pipeline` 的装配流程**一动不动** ——
   本模块只在 run **跑完之后**接管"已落盘的中间件"（去重 / 落指针 / 记账）。
   所以**命中不会改变任何绩效**：产物里的 `bars_sha256` 仍由 `reports` 在删文件之前算好。
   ⚠️ 由此推论：本模块**不做**"跳过一次物化"的加速 —— 那要改 pipeline 的装配入口，
   属另一张单（DEF-20261026-13 的 C 项：一次载入 bars 跑 N 份 decisions 更直接）。
2. **失败 run 一律不动**（`pack_run` 只在成功路径被调用；`--keep-inputs` 之外
   `pipeline._prune_run_inputs` 已先删过一轮，见下一条）。
3. **数据水位 fail-closed**：`data_epoch` 取不到（无 lake / 探测失败 / 跑动期间 lake 被写
   ⇒ `inputs.dirty=true`）⇒ **不入缓存**（宁可不缓存，也不留一份"说不清是哪天水"的 bars）。
   ETF 事实层 / 显式 parquet 快照路径没有 lake 水位 ⇒ 该域当前**不缓存**，回落旧行为。
4. **指纹 miss 的正确性靠内容兜底**：`key` 由 spec 决定（改池/窗口/fin_sql/口径/水位 ⇒ 换 key），
   但**落盘/复用前一律再比一次 `sha256`**：spec 撞车（key 相同而字节不同）⇒ **不复用**、
   保留本地副本、并在 ref 里记 `sha_mismatch=true`（判据见 `tests/test_matcache.py`）。

逃生口
------
`ADATA_MAT_CACHE` 三档（**缺省 `off` = 旧行为，一个字节都不碰**）：

| 取值 | 行为 | 适用 |
|:--|:--|:--|
| 未设 / `off` | 每 run 一份实体，`inputs/` 里**没有** `*.ref.json` | **缺省**（零风险） |
| `pointer` | 实体搬进缓存，run 目录只留指针（省盘最多） | 只做归档/统计的批量扫描 |
| `link` | 缓存与 run 目录**硬链接同一 inode**（物理 1 份，文件照常可读） | 想省盘又不想改消费方 |

`ADATA_MAT_CACHE_ROOT=<dir>` ⇒ 换缓存根（测试用临时目录；生产缺省 `<仓根>/_cache/mat`）。

⚠️ `pointer` 会把 `inputs/` 从实体变指针 —— 读 `inputs/*.parquet` 的消费方（人工复现、
"拿上一次 run 的 bars 当本轮 `--ind`/`--bars`"这类用法）必须先 `mat restore`。缺省不给这个
坑，是**有证据的决定**（见 `ENV_MODE` 注释）。

人机双接口
----------
机器接口 = `python -m strategy mat <list|prune|verify|restore> --json`（envelope schema=1）；
人读 = 同命令不带 `--json` 的表格输出。两者共用本模块的同一份数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

#: 指针 / 缓存条目的 schema 版本（**只增不改义**；改结构先 bump 并与 `mat verify` 对齐）
MAT_SCHEMA = 1

#: 模式开关（**缺省 off = 旧行为**）。取值：
#:   · `off`（缺省/`0`）  —— 完全不碰盘：每 run 一份，`inputs/` 里没有 `*.ref.json`；
#:   · `pointer`（`1`）   —— 实体**搬进**缓存，run 目录只留指针（省盘最多；用前要 `mat restore`）；
#:   · `link`             —— 缓存与 run 目录**硬链接同一 inode**（物理仍 1 份，但
#:                           `inputs/` 里的文件照常可读 ⇒ 对消费方**透明**）。
#:
#: 🔴 **为什么缺省是 off（2026-10-27 现场改口径，证据在案）**：缺省开 pointer 会**静默改变
#: `--keep-inputs` 的语义** —— 实测 `tests\test_backtest_cli.py` 的既有用法是"跑完把
#: `inputs/ind.day.parquet` / `inputs/bars.day.parquet` 当**下一轮的 `--ind`/`--bars`** 用"
#: （DEF-20261027-04 同族），指针化之后那一步直接 `No files found`。缺陷单 §5 早就警告过
#: "缓存命中会把 inputs 从实体变指针 ⇒ 所有读 `inputs/*.parquet` 的消费方都要改"，而全场
#: 消费方清单与逐点判据**没有**随本轮交付 ⇒ 缺省开就是开洞。
#: ⇒ 本轮交付：机制 + 两个模式 + 判据齐备，**缺省不动**；要不要把缺省翻成 `link`
#: （透明、省物理盘）由老板/Lead 拍板（`ADATA_MAT_CACHE=link` 即可试点）。
ENV_MODE = "ADATA_MAT_CACHE"
#: 缓存根（缺省 `<仓根>/_cache/mat`；测试用临时目录，别指到工作区里）
ENV_ROOT = "ADATA_MAT_CACHE_ROOT"

#: 🔴 **物化口径版本串**：装配口径（双视图定义 / in_universe 展开 / 预热规则 / ind SQL 语义）
#: 一变就必须 bump —— 否则老缓存会被当成"同 spec"复用（那是本单 §6「复用旧 bars 即判红」）。
#: 口径变更点：`sources.materialize_bars_lake` 的列契约、`materialize_ind_lake` 的视图环境。
PRICE_VIEW = "lake2/mat-v1"

#: run 目录里**可缓存**的中间件（basename 前缀）—— 与 `pipeline._INPUT_BIG_PREFIXES`
#: **逐字同族**（`bars` / `ind` / `entries`）。
#:
#: 🔴 为什么**不含 `funding`**（2026-10-27 现场修正）：`funding.parquet` 不在
#: `pipeline._prune_run_inputs` 的清理族里 ⇒ 缺省路径下它是**常驻**的。缓存若接管它，
#: 就等于**改变了缺省路径的落盘形态**（`inputs/funding.parquet` 变指针），而本模块的边界是
#: "只接管本来就会被删的可重建中间件"。边界一旦放宽，读 `inputs/funding.parquet` 的消费方
#: （人工复现 / 未来可能加的校验）会静默断链 —— 这正是缺陷单 §5 警告的那类洞。
#: ⇒ **缓存接管集合 ⊆ pruner 清理集合**，这条等式就是本模块的安全边界。
CACHEABLE_PREFIXES: tuple[str, ...] = ("bars", "ind", "entries")

#: 指针文件后缀：`bars.day.parquet` → `bars.day.ref.json`
REF_SUFFIX = ".ref.json"

_REPO_ROOT = Path(__file__).resolve().parents[2]

_DISABLED_VALUES = ("", "0", "false", "no", "off", "disabled")


# ---------------------------------------------------------------- 基础设施


def mode() -> str:
    """当前模式：`off` / `pointer` / `link`（未知取值 ⇒ 按 `off` 处理并告警一次）。

    `off` 是**缺省**：不设环境变量时本模块一行盘都不碰（旧行为逐位不变）。
    """
    v = os.environ.get(ENV_MODE, "").strip().lower()
    if v in _DISABLED_VALUES:
        return "off"
    if v in ("1", "true", "yes", "on", "pointer"):
        return "pointer"
    if v in ("link", "hardlink"):
        return "link"
    if not _WARNED.get("mode"):
        _WARNED["mode"] = True
        print(f"[warn] {ENV_MODE}={v!r} 不是已知取值（off/pointer/link）⇒ 按 off 处理"
              f"（旧行为，不碰盘）", file=sys.stderr)
    return "off"


#: 只告警一次的闸（避免每个 run 刷一行）
_WARNED: dict[str, bool] = {}


def enabled() -> bool:
    """缓存是否启用（= 模式不是 `off`）。"""
    return mode() != "off"


def cache_root() -> str:
    """缓存根目录（绝对路径）。生产 = `<仓根>/_cache/mat`；测试用 `ADATA_MAT_CACHE_ROOT`。"""
    p = os.environ.get(ENV_ROOT, "").strip()
    return os.path.abspath(p) if p else str(_REPO_ROOT / "_cache" / "mat")


def _sha256_file(path: str, *, chunk: int = 4 * 1024 * 1024) -> str:
    """流式 sha256（**与 `reports._sha256_file` 同算法**；大文件不整读进内存）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _canon(obj: Any) -> str:
    """规范化 JSON（键排序 + 无多余空白）—— 指纹的唯一字符串化口径。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha_of_obj(obj: Any) -> str:
    return hashlib.sha256(_canon(obj).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _write_json_atomic(path: str, obj: Any) -> None:
    """原子写 JSON（`.tmp` → `os.replace`）—— 半截 meta 会让 prune/verify 读到假条目。"""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_json(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- spec / 指纹


@dataclass(frozen=True)
class MatSpec:
    r"""决定物化内容**全部**输入的指纹（进 key 的每一项都必须"变了就该重建"）。

    字段来源（**全部取自 run 自己的产物**，不重查库 —— 见 `spec_from_run`）：

    | 字段 | 来源 | 变了会怎样 |
    |:--|:--|:--|
    | `domain` | `metrics.bars_source.market/source` | 换域 ⇒ 换 key（不同域不可能共用 bars） |
    | `codes_sha` | `run.pool.members[*].sha256` 归并 | 改池 / 池成分刷新 ⇒ 换 key |
    | `intervals_sha` | `run.pool.intervals_sha256` | 逐日成分区间变 ⇒ 换 key（`universe_mode=daily`） |
    | `start` / `end` | `run.start` / `run.end` | 换窗口 ⇒ 换 key |
    | `freq` | `bars_source.freq` | 换频率 ⇒ 换 key |
    | `universe_mode` | `run.pool.universe_mode` | union ↔ daily 的 bars 列不同 ⇒ 换 key |
    | `warmup_sha` | `bars_source.bars_warmup` 等装配参数 | 改预热前伸 ⇒ 换 key |
    | `ind_sql_sha` | `fin_sql` 文件内容 | 改衍生视图 SQL ⇒ 换 key |
    | `price_view` | `PRICE_VIEW` 常量 | **改口径必须 bump** |
    | `data_epoch` | `metrics.inputs.snapshot_*`（lake 快照号） | 数据水位变 ⇒ 换 key |
    | `role` | `bars` / `ind` / `entries`（**不含 `funding`**，见 `CACHEABLE_PREFIXES`） | 同一 spec 的不同产物互不覆盖 |

    ⚠️ `codes_sha` / `intervals_sha` / `warmup_sha` 存的是**指纹**而不是原表：
    池成分表可能几千行，把原表塞进每个 ref 会把指针文件撑成实体（本单要消灭的正是这个）。
    """

    domain: str
    role: str
    codes_sha: str
    intervals_sha: str
    start: str
    end: str
    freq: str
    universe_mode: str
    warmup_sha: str
    ind_sql_sha: str
    price_view: str
    data_epoch: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def key_of(spec: MatSpec) -> str:
    """`sha256(canonical_json(spec))[:32]` —— 缓存条目的主键。"""
    return _sha_of_obj(spec.as_dict())[:32]


def _role_of(basename: str) -> str | None:
    """`bars.day.parquet` → `bars`；不可缓存的返回 None。"""
    low = basename.lower()
    if not low.endswith(".parquet"):
        return None
    for pre in CACHEABLE_PREFIXES:
        if low.startswith(pre):
            return pre
    return None


# ---------------------------------------------------------------- spec 取证


def _fin_sql_sha(strategy_path: str | None) -> str:
    """策略 `CONFIG.fin_sql` 指定 SQL 的**内容** sha（取不到 ⇒ 空串，不是伪造值）。

    `ind` / `entries` 的内容依赖衍生视图 SQL：同一份 bars + 改过的 fin_sql 会产出不同 ind
    ⇒ 必须进 key。取不到就记空串 —— key 会退化成"fin_sql 未声明"，靠 `sha256` 内容兜底兜住。
    """
    if not strategy_path:
        return ""
    try:
        from .loader import load as _load

        cfg = (_load(strategy_path).config or {})
        name = str(cfg.get("fin_sql") or "")
        if not name:
            return ""
        p = Path(__file__).parent / "fin_sql" / name
        if not p.exists():
            return f"missing:{name}"
        return _sha256_file(str(p))
    except Exception:                             # noqa: BLE001 —— 取证失败不阻断回测
        return ""


def _pool_evidence(run_meta: dict) -> tuple[str, str, str]:
    """从 `run.json` 的 `pool` 块取 (codes_sha, intervals_sha, universe_mode)。

    `pool.members` 是**已解析**的成员块（`{source, pit, n, sha256}`），`intervals_sha256` 是
    逐日成分区间的指纹（`universe_mode=daily` 时非空）—— 这两者正是本单要的"改池/改区间"判据。
    """
    pool = (run_meta or {}).get("pool") or {}
    mem = pool.get("members") or []
    norm = [{k: m.get(k) for k in ("source", "pit", "n", "sha256")} for m in mem
            if isinstance(m, dict)]
    codes_sha = _sha_of_obj(sorted(norm, key=lambda m: str(m.get("source")))) if norm else ""
    intervals_sha = str(pool.get("intervals_sha256") or "")
    if not intervals_sha and pool.get("intervals_n"):
        intervals_sha = f"n:{pool.get('intervals_n')}"
    return codes_sha, intervals_sha, str(pool.get("universe_mode") or "union")


def epoch_of_inputs(inputs_block: dict | None) -> tuple[str, str]:
    """数据水位串 + 取不到时的原因（fail-closed）。

    口径（比"重算 bars 指纹"便宜、且**严格更敏感**）：DuckLake 每次提交都会在
    `catalog.db` 的 `ducklake_snapshot` 加一行，装配前后各探一次号 —— 两次相等才叫"这一份 bars
    对应一个确定水位"。

    - 两次相等 ⇒ `"<lake>:<snapshot_id>"`；
    - 探不成 / 无 lake（ETF 事实层、显式 parquet 快照）⇒ `""` + 原因；
    - **跑动期间被写过**（`dirty=true`）⇒ `""` + `dirty` 原因（这份 bars 是"跨水位拼的"，
      给它一个 epoch 就是撒谎）。
    """
    ib = inputs_block or {}
    lake = ib.get("lake")
    before, after = ib.get("snapshot_before"), ib.get("snapshot_after")
    if ib.get("dirty"):
        return "", "inputs_dirty（装配窗口内该 lake 有提交 ⇒ 无法给这份 bars 一个确定水位）"
    if not lake:
        return "", "no_lake（ETF 事实层 / 显式 parquet 快照无水位可证）"
    if before is None or after is None:
        return "", f"no_epoch（探测失败：{ib.get('probe_error') or '无快照号'}）"
    if before != after:
        return "", "snapshot_moved"
    return f"{lake}:{after}", ""


def _norm_domain(raw: str) -> str:
    """把产物里的**源名**归一到**域 key**（`lake`/`lake2` → `ashare`；`crypto` → `crypto`…）。

    为什么要归一：`bars_source.market/source` 记的是源名（`lake2` 是 A 股业务层的别名），
    而缓存目录按**域**分桶（`<domain>/<key[:2]>/`）。不归一的话同一个 A 股域会散在
    `lake` / `lake2` / `ashare` 三个桶里，按域统计与按域淘汰就都做不了。
    解析不出来的源名（显式 parquet 快照等）**原样保留** —— 不猜。
    """
    try:
        from .sources import resolve_domain

        d = resolve_domain(raw)
        if d is not None and getattr(d, "key", None):
            return str(d.key)
    except Exception:                             # noqa: BLE001 —— 取证失败按原名保留
        pass
    return str(raw)


def spec_from_run(run_meta: dict, bars_source: dict | None, inputs_block: dict | None,
                  *, role: str, strategy_path: str | None = None) -> tuple[MatSpec | None, str]:
    """从 run 自己的产物取证出 `MatSpec`；取证不全 ⇒ `(None, 原因)`（**不入缓存**）。

    `run_meta` = `run.json` 的内容（`start`/`end`/`pool`…），`bars_source` = `metrics.bars_source`，
    `inputs_block` = `metrics.inputs`。三个都在产物里，**不重查库、不重新解析池**。
    """
    rm = run_meta or {}
    bs = bars_source or {}
    domain = _norm_domain(str(bs.get("market") or bs.get("source") or "").strip())
    freq = str(bs.get("freq") or "").strip()
    if not domain:
        return None, "no_domain（产物里没有 bars_source.market/source）"
    if not freq:
        # 域内可能不写 freq（A 股日线）：退回 bars 文件名里的频率段
        # `bars.day.parquet` → `day`；`bars.crypto.5m.parquet` → `5m`（取 `.parquet` 前那一段）
        bn = str(rm.get("bars") or "")
        parts = bn.split(".")
        freq = parts[-2] if len(parts) >= 2 else "day"
    epoch, why = epoch_of_inputs(inputs_block)
    if not epoch:
        return None, f"{why} ⇒ 按 fail-closed 不入缓存"
    codes_sha, intervals_sha, umode = _pool_evidence(rm)
    warm = {k: bs.get(k) for k in ("bars_warmup", "adjust", "calendar", "extra_cols",
                                   "partial_tail_cut", "period") if k in bs}
    spec = MatSpec(
        domain=domain, role=str(role),
        codes_sha=codes_sha, intervals_sha=intervals_sha,
        start=str(rm.get("start") or ""), end=str(rm.get("end") or ""),
        freq=freq, universe_mode=umode,
        warmup_sha=_sha_of_obj(warm) if warm else "",
        ind_sql_sha=_fin_sql_sha(strategy_path),
        price_view=PRICE_VIEW, data_epoch=epoch)
    return spec, ""


# ---------------------------------------------------------------- 缓存条目


def _entry_dir(root: str, domain: str, key: str) -> str:
    return os.path.join(root, domain, key[:2])


def _entry_paths(root: str, domain: str, key: str, role: str) -> tuple[str, str]:
    d = _entry_dir(root, domain, key)
    return (os.path.join(d, f"{key}.{role}.parquet"),
            os.path.join(d, f"{key}.{role}.meta.json"))


def load_entries(root: str | None = None) -> list[dict]:
    """列全部缓存条目（读 `*.meta.json`；坏条目跳过并计数，不让一条坏 JSON 打死 prune）。"""
    root = root or cache_root()
    out: list[dict] = []
    if not os.path.isdir(root):
        return out
    for dp, _dn, fs in os.walk(root):
        for f in fs:
            if not f.endswith(".meta.json"):
                continue
            p = os.path.join(dp, f)
            try:
                d = _read_json(p)
                if not isinstance(d, dict) or "key" not in d:
                    continue
                d["_meta"] = p
                if os.path.exists(d.get("path") or ""):
                    out.append(d)
            except Exception:                     # noqa: BLE001 —— 坏条目跳过
                continue
    return out


def find_by_sha(root: str, sha: str) -> dict | None:
    """按**内容**找已有条目（跨 spec 的精确去重：水位漂移导致的 key 噪声不算重复拷贝）。"""
    for d in load_entries(root):
        if d.get("sha256") == sha:
            return d
    return None


def _touch(meta_path: str) -> None:
    """命中/复用时更新 `last_used` + `uses`（LRU 淘汰的排序键）。"""
    try:
        d = _read_json(meta_path)
        d["last_used"] = _now()
        d["uses"] = int(d.get("uses") or 0) + 1
        _write_json_atomic(meta_path, d)
    except Exception:                             # noqa: BLE001 —— 记账失败不影响主流程
        pass


def store_file(path: str, spec: MatSpec, *, root: str | None = None,
               extra: dict | None = None, keep_local: bool = False) -> dict:
    """把 `path` 收进缓存，返回**指针体**（不落指针文件，由 `write_ref` 写）。

    四种结局（都写进返回的 `mode`）：
      - `stored`        ：缓存里没有同内容条目 ⇒ 搬进去（pointer 模式：源文件被移走，
                          `inputs/` 立刻瘦身；link 模式：**硬链接**进缓存，本地文件照旧可读）；
      - `cache` / `link`：已有**逐字节相同**的条目 ⇒ pointer 模式删本地副本、link 模式把本地
                          换成指向同一 inode 的硬链接；
      - `sha_mismatch`  ：key 撞车但字节不同（spec 漏项 = 本模块的 bug）⇒ **不搬不删**，
                          指针 `mode=sha_mismatch`，让判据能当场看见；
      - `local`         ：进不了缓存（跨卷硬链接失败 / 搬不动）⇒ 保留本地副本 + 原因。
    """
    root = root or cache_root()
    sha = _sha256_file(path)
    size = os.path.getsize(path)
    key = key_of(spec)
    hit = find_by_sha(root, sha)
    if hit is not None:
        _touch(hit["_meta"])
        ref = _ref_body(spec=spec, key=str(hit["key"]), path=str(hit["path"]), sha=sha,
                        size=size, reused=True, extra=extra)
        if keep_local:
            if _relink(hit["path"], path):
                ref["mode"] = "link"
                ref["note"] = "同内容命中 ⇒ 本地换成硬链接（物理仍 1 份，文件照常可读）"
            else:
                ref["mode"] = "local"
                ref["note"] = "同内容命中但本地无法换成硬链接（跨卷？）⇒ 保留本地副本"
        else:
            try:
                os.remove(path)
            except OSError as e:                      # noqa: BLE001 —— 删不掉就留着（不假绿）
                ref["local_remove_error"] = f"{type(e).__name__}: {e}"
        return ref
    dest, meta_path = _entry_paths(root, spec.domain, key, spec.role)
    if os.path.exists(meta_path):
        try:
            old = _read_json(meta_path)
        except Exception:                         # noqa: BLE001
            old = {}
        if old.get("sha256") and old.get("sha256") != sha:
            return _ref_body(spec=spec, key=key, path=os.path.abspath(path), sha=sha, size=size,
                             reused=False, extra=extra,
                             mode="sha_mismatch",
                             note=(f"缓存里同 key 条目字节不同（旧 {str(old.get('sha256'))[:12]}…"
                                   f" / 新 {sha[:12]}…）⇒ spec 漏项，不复用也不覆盖"),
                             local_only=True)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if keep_local:
        # link 模式：**不搬数据**，只给同一 inode 再起一个名字（跨卷会 OSError ⇒ 保本地）
        tmp = dest + f".tmp.{os.getpid()}"
        try:
            os.link(path, tmp)
            os.replace(tmp, dest)
        except OSError as e:                       # noqa: BLE001 —— 跨卷 / 无权限
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            return _ref_body(spec=spec, key=key, path=os.path.abspath(path), sha=sha,
                             size=size, reused=False, extra=extra, mode="local",
                             note=f"硬链接失败（{type(e).__name__}）⇒ 保留本地副本，不入缓存")
    else:
        tmp = dest + f".tmp.{os.getpid()}"
        try:
            shutil.move(path, tmp)
            os.replace(tmp, dest)                 # 原子换名（并发下后者覆盖同内容，无害）
        except Exception as e:                    # noqa: BLE001 —— 搬不动就别搬（保留原文）
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            return _ref_body(spec=spec, key=key, path=os.path.abspath(path), sha=sha,
                             size=size, reused=False, extra=extra, mode="local",
                             note=f"入缓存失败（{type(e).__name__}: {e}）⇒ 保留本地副本")
    meta = {**_ref_body(spec=spec, key=key, path=dest, sha=sha, size=size, reused=False,
                        extra=extra),
            "schema": MAT_SCHEMA, "created_at": _now(), "last_used": _now(), "uses": 1,
            "mode": "stored", "links_retained": bool(keep_local)}
    _write_json_atomic(meta_path, meta)
    body = _ref_body(spec=spec, key=key, path=dest, sha=sha, size=size, reused=False,
                     extra=extra)
    body["mode"] = "link" if keep_local else "stored"
    if keep_local:
        body["note"] = "硬链接入缓存（物理 1 份，run 目录里的文件照常可读）"
    return body


def _relink(src: str, dest: str) -> bool:
    """把 `dest` 换成指向 `src` 同一 inode 的硬链接（原子：先建临时名再 `os.replace`）。"""
    tmp = dest + f".linktmp.{os.getpid()}"
    try:
        os.link(src, tmp)
        os.replace(tmp, dest)
        return True
    except OSError:                               # noqa: BLE001 —— 跨卷/不支持/权限
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        return False


def _ref_body(*, spec: MatSpec, key: str, path: str, sha: str, size: int, reused: bool,
              extra: dict | None = None, mode: str = "cache", note: str = "",
              local_only: bool = False) -> dict:
    """指针体（= `inputs/<原名>.ref.json` 的内容；`spec` **整份存**，缓存被淘汰也能重建）。"""
    spec_key = key_of(spec)
    body = {
        "schema": MAT_SCHEMA,
        "mode": mode if not reused else "cache",
        "role": spec.role, "domain": spec.domain,
        # `key` = **实际条目**的主键（内容命中时是别人的 key）；`spec_key` = 本 run 的 spec 指纹。
        # 两者不同 = 内容相同但 spec 不同（例如两次 run 之间 lake 快照号动过）—— 这不是 bug，
        # 但必须看得见（`alias_of`），否则"指纹 miss 却复用了旧 bars"这件事无从判读。
        "key": key, "spec_key": spec_key, "alias_of": (key if key != spec_key else None),
        "path": path, "sha256": sha, "bytes": int(size),
        "freq": spec.freq, "start": spec.start, "end": spec.end,
        "universe_mode": spec.universe_mode, "price_view": spec.price_view,
        "data_epoch": spec.data_epoch, "ind_sql_sha": spec.ind_sql_sha,
        "reused": bool(reused), "spec": spec.as_dict(),
        "created_at": _now(),
        "note": note or ("同内容命中 ⇒ 复用既有条目，本地副本已删除" if reused else ""),
    }
    if local_only:
        body["local_only"] = True
    if extra:
        for k, v in extra.items():
            body.setdefault(k, v)
    return body


def ref_path_for(path: str) -> str:
    """`inputs/bars.day.parquet` → `inputs/bars.day.ref.json`"""
    p = Path(path)
    return str(p.with_name(p.name[: -len(".parquet")] + REF_SUFFIX)) if p.name.lower().endswith(
        ".parquet") else str(p) + REF_SUFFIX


def write_ref(path: str, ref: dict) -> str:
    """把指针落到 run 目录（原子写），返回指针路径。"""
    rp = ref_path_for(path)
    _write_json_atomic(rp, ref)
    return rp


def refs_of(run_dir: str) -> list[dict]:
    """读一个 run 目录里所有 `*.ref.json`（含可读性校验）。"""
    out: list[dict] = []
    d = os.path.join(run_dir, "inputs")
    if not os.path.isdir(d):
        return out
    for f in sorted(os.listdir(d)):
        if not f.endswith(REF_SUFFIX):
            continue
        p = os.path.join(d, f)
        try:
            ref = _read_json(p)
            ref["_ref"] = p
            ref["_basename"] = f[: -len(REF_SUFFIX)] + ".parquet"
            out.append(ref)
        except Exception as e:                    # noqa: BLE001
            out.append({"_ref": p, "_basename": f, "error": f"{type(e).__name__}: {e}"})
    return out


# ---------------------------------------------------------------- 编排：跑完之后接管中间件


def _candidates(run_dir: str) -> list[tuple[str, str]]:
    """run 目录里可缓存的实体清单 `[(绝对路径, role)]`（只扫 `inputs/`，一层）。"""
    d = os.path.join(run_dir, "inputs")
    out: list[tuple[str, str]] = []
    if not os.path.isdir(d):
        return out
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if not os.path.isfile(p):
            continue
        role = _role_of(f)
        if role:
            out.append((p, role))
    return out


def pack_run(run_dir: str | None, *, run_meta: dict, bars_source: dict | None,
             inputs_block: dict | None, strategy_path: str | None = None,
             root: str | None = None) -> dict:
    """**成功回测之后**：把 run 目录里可缓存的中间件收进缓存，原位置只留指针。

    调用点 = `cli.py` 的回测后置钩子（唯一调用方）。三条纪律：

    1. **不阻断回测**：任何异常都被调用方捕获成告警（产物已经落盘，缓存只是治理）；
    2. **只碰 `inputs/` 下可缓存前缀的 parquet**：`*.source.json` / `metrics.json` /
       `decisions*` / `manage_state*` 一件不动；
    3. `ADATA_MAT_CACHE=0` 或取证不全 ⇒ **什么都不做**（旧行为逐位不变）。
    """
    info: dict[str, Any] = {"schema": MAT_SCHEMA, "enabled": enabled(),
                            "mode": "disabled", "reason": "", "refs": [],
                            "stored": 0, "reused": 0, "freed_mb": 0.0,
                            "anchored": False, "cache_mode": mode()}
    if not info["enabled"]:
        info["reason"] = (f"{ENV_MODE} 未设/为 off（**缺省** = 旧行为：每 run 一份，无指针）；"
                          f"要启用：{ENV_MODE}=pointer（搬走+指针）或 =link（硬链接，透明）")
        return info
    if not run_dir or not os.path.isdir(run_dir):
        info["reason"] = "no_run_dir"
        return info
    cands = _candidates(run_dir)
    if not cands:
        # 缺省路径（成功即 `_prune_run_inputs` 删过一轮）在这里落地：没有实体可缓存
        info["mode"] = "no_entity"
        info["reason"] = ("run 目录里没有可缓存的实体（`_prune_run_inputs` 已删或本次未保留）；"
                          "同参数再跑不会再增一份")
        return info
    root = root or cache_root()
    # 单份 spec 的"共享部分"：每份实体按 role 拆出不同 key（overlay 同 > 分叉由 role 表达）
    specs: dict[str, MatSpec] = {}
    reasons: list[str] = []
    for _p, role in cands:
        spec, why = spec_from_run(run_meta, bars_source, inputs_block, role=role,
                                  strategy_path=strategy_path)
        if spec is None:
            reasons.append(f"{role}: {why}")
        else:
            specs[role] = spec
    if not specs:
        info["mode"] = "no_epoch"
        info["reason"] = "；".join(reasons) or "取证失败"
        return info
    freed = 0.0
    keep_local = (info["cache_mode"] == "link")
    for p, role in cands:
        spec = specs.get(role)
        if spec is None:                          # 该 role 取证不成 ⇒ 原样保留（不搬）
            continue
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        ref = store_file(p, spec, root=root, keep_local=keep_local,
                         extra={"source_basename": os.path.basename(p)})
        write_ref(p, ref)
        info["refs"].append({"basename": os.path.basename(p), "role": role,
                             "key": ref.get("key"), "mode": ref.get("mode"),
                             "sha256": ref.get("sha256"), "bytes": ref.get("bytes")})
        if ref.get("mode") in ("stored", "cache", "link"):
            info["stored" if ref.get("mode") == "stored" else "reused"] += 1
            # 省下的空间 = 本地**不再占第二份**的字节（pointer 模式文件被移走；
            # link 模式是同一 inode 的第二/第三个名字 —— 物理上同样只 1 份）
            freed += size / 1024 / 1024
    info["mode"] = "packed"
    info["freed_mb"] = round(freed, 1)
    info["anchored"] = True
    if reasons:
        info["skipped"] = reasons
    return info


# ---------------------------------------------------------------- 自愈 / 核验


def restore_run(run_dir: str, *, root: str | None = None) -> dict:
    """把 `inputs/*.ref.json` 指的实体**拷回** run 目录（自愈：缓存被淘汰 ⇒ 报缺失，不造数据）。

    为什么是"拷贝"而不是"硬链接"：硬链接会让 `du` 双算，且缓存 `mat prune` 之后语义变得更绕；
    中间件本来就不该长期留在 run 目录 —— 需要时拷出来、用完再删，行为最好预测。
    """
    root = root or cache_root()
    info: dict[str, Any] = {"run_dir": os.path.abspath(str(run_dir)), "root": root,
                            "restored": [], "missing": [], "sha_mismatch": [],
                            "skipped": []}
    for ref in refs_of(str(run_dir)):
        base = ref.get("_basename") or ""
        dest = os.path.join(str(run_dir), "inputs", base)
        if os.path.exists(dest):
            info["skipped"].append({"basename": base, "why": "实体已存在"})
            continue
        src = ref.get("path") or ""
        if not ref.get("key") or ref.get("mode") not in ("cache", "stored"):
            info["skipped"].append({"basename": base, "why": f"指针 mode={ref.get('mode')}"})
            continue
        if not os.path.exists(src):
            info["missing"].append({"basename": base, "key": ref.get("key"),
                                    "why": "缓存条目已被淘汰/不存在（可按 spec 重建）"})
            continue
        tmp = dest + f".tmp.{os.getpid()}"
        shutil.copy2(src, tmp)
        got = _sha256_file(tmp)
        if got != ref.get("sha256"):
            os.remove(tmp)
            info["sha_mismatch"].append({"basename": base, "key": ref.get("key"),
                                         "want": ref.get("sha256"), "got": got})
            continue
        os.replace(tmp, dest)
        info["restored"].append({"basename": base, "bytes": os.path.getsize(dest)})
        try:
            _touch(os.path.join(_entry_dir(root, str(ref.get("domain")),
                                           str(ref.get("key"))),
                                f"{ref.get('key')}.{ref.get('role')}.meta.json"))
        except Exception:                         # noqa: BLE001
            pass
    return info


def verify_run(run_dir: str, *, root: str | None = None) -> dict:
    """核验一个 run 目录的输入状态：`实体` / `指针可用` / `指针失效`（**判据用**）。

    三种状态必须可区分（这是本单与 DEF-20261022-15 的共同教训："没有字段"≠"字段说干净"）：
      - `entity`：`inputs/<原名>.parquet` 在（老行为 / `--keep-inputs` 未启用缓存）；
      - `cached`：无实体，但指针对应的缓存条目在且 sha 一致 ⇒ 可 `mat restore`；
      - `broken`：无实体且缓存缺失/sha 不一致 ⇒ **不可复现**，必须报出来。
    """
    root = root or cache_root()
    d = os.path.join(str(run_dir), "inputs")
    out: dict[str, Any] = {"run_dir": os.path.abspath(str(run_dir)), "root": root,
                           "entity": [], "cached": [], "broken": [], "refs_n": 0}
    if not os.path.isdir(d):
        return out
    names = sorted(os.listdir(d))
    refs = {r.get("_basename"): r for r in refs_of(str(run_dir))}
    out["refs_n"] = len(refs)
    for f in names:
        p = os.path.join(d, f)
        if not os.path.isfile(p) or not _role_of(f):
            continue
        out["entity"].append({"basename": f, "bytes": os.path.getsize(p),
                              "sha256": _sha256_file(p)})
    for base, ref in refs.items():
        if base in {e["basename"] for e in out["entity"]}:
            continue
        src = ref.get("path") or ""
        if ref.get("key") and os.path.exists(src) and _sha256_file(src) == ref.get("sha256"):
            out["cached"].append({"basename": base, "key": ref.get("key"),
                                  "bytes": ref.get("bytes")})
        else:
            out["broken"].append({"basename": base, "key": ref.get("key"),
                                  "why": "缓存条目不存在或 sha 不一致"})
    return out


# ---------------------------------------------------------------- 淘汰


def prune(*, max_gb: float | None = None, min_age_days: float | None = None,
          apply_: bool = False, root: str | None = None) -> dict:
    """按 LRU（`last_used` 升序）淘汰缓存条目；**缺省只出计划**（`--apply` 才删）。

    语义：缓存是**派生数据**（删了按 spec 重建即可），所以这里 `--apply` 是真删；
    但 CLI 缺省仍然是 `--plan`（与 `runs prune` 同一纪律：删东西先给人看一眼）。
    """
    root = root or cache_root()
    entries = load_entries(root)
    now = datetime.now().timestamp()

    def _ts(d: dict) -> float:
        for k in ("last_used", "created_at"):
            v = d.get(k)
            if not v:
                continue
            try:
                return datetime.fromisoformat(str(v)).timestamp()
            except ValueError:
                continue
        return 0.0

    entries.sort(key=_ts)
    total = sum(int(d.get("bytes") or 0) for d in entries)
    cand: list[dict] = []
    kept: list[dict] = []
    for d in entries:
        age_days = (now - _ts(d)) / 86400
        drop = False
        if min_age_days is not None and age_days >= float(min_age_days):
            drop = True
        if max_gb is not None:
            # 超预算 ⇒ 从最老的开始淘汰，直到落回预算内
            used_gb = (total - sum(int(c.get("bytes") or 0) for c in cand)) / 1024 ** 3
            if used_gb > float(max_gb):
                drop = True
        (cand if drop else kept).append(d)
    payload = {"root": root, "apply": bool(apply_), "entries": len(entries),
               "entries_bytes_mb": round(total / 1024 ** 2, 1),
               "max_gb": max_gb, "min_age_days": min_age_days,
               "candidates": len(cand),
               "reclaim_mb": round(sum(int(c.get("bytes") or 0) for c in cand) / 1024 ** 2, 1),
               # `link` 模式下 run 目录里还有同一 inode 的名字 ⇒ 删缓存**不回收物理空间**
               # （删的是同一个文件的一个名字）。这一条必须在读数里说出来，否则"回收了多少"是假账。
               "linked_entries": sum(1 for c in cand if c.get("links_retained")),
               "reclaim_mb_effective": round(
                   sum(int(c.get("bytes") or 0) for c in cand
                       if not c.get("links_retained")) / 1024 ** 2, 1),
               "top": [{"key": c.get("key"), "role": c.get("role"),
                        "bytes_mb": round(int(c.get("bytes") or 0) / 1024 ** 2, 1),
                        "last_used": c.get("last_used")} for c in cand[:20]],
               "removed": 0, "failed": []}
    if not apply_:
        return payload
    removed = 0
    for c in cand:
        try:
            for p in (c.get("path"), c.get("_meta")):
                if p and os.path.exists(p):
                    os.remove(p)
            removed += 1
        except OSError as e:                      # noqa: BLE001
            payload["failed"].append({"key": c.get("key"), "error": f"{type(e).__name__}: {e}"})
    payload["removed"] = removed
    return payload


def stats(root: str | None = None) -> dict:
    """缓存现状（人读/机器接口共用）。"""
    root = root or cache_root()
    entries = load_entries(root)
    total = sum(int(d.get("bytes") or 0) for d in entries)
    by_domain: dict[str, int] = {}
    by_role: dict[str, int] = {}
    for d in entries:
        by_domain[str(d.get("domain"))] = by_domain.get(str(d.get("domain")), 0) + int(
            d.get("bytes") or 0)
        by_role[str(d.get("role"))] = by_role.get(str(d.get("role")), 0) + int(
            d.get("bytes") or 0)
    return {"schema": MAT_SCHEMA, "root": root, "enabled": enabled(),
            "cache_mode": mode(),
            "entries": len(entries), "bytes": total,
            "bytes_mb": round(total / 1024 ** 2, 1),
            "by_domain_mb": {k: round(v / 1024 ** 2, 1) for k, v in by_domain.items()},
            "by_role_mb": {k: round(v / 1024 ** 2, 1) for k, v in by_role.items()},
            "price_view": PRICE_VIEW}
