# -*- coding: utf-8 -*-
r"""config.py —— 路径、常量、环境（实盘信号台的唯一"位置真相"）。

与 apps/strategy 的差异：策略层是"跑回测"，本应用是"跑实盘台账"，故：
  · 自有数据目录 `apps/live/data/`（gitignore，不入库）—— 台账、报告、物化产物都在这里；
  · 行情只读（`READ_ONLY` 挂 lake），台账只写自己的库（`live.duckdb`）；
  · 默认策略文件：可从注册表按名字取（`data/registry.json`），也可直接给路径。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

#: 库根（**必须定义在下面那次 `sys.path.insert` 之前**；不能下移 —— 移动它会再次打断导入链）
ROOT = Path(r"E:\A-data")

# --- 2026-10-17 三层架构迁移：事实层(D:\A-data\fact)/原始层(D:\A-data\raw) 单一来源 ---
# ⚠️ 2026-10-18 事故（本行修复）：这段曾被插在 `ROOT` 定义**之前** ⇒ 模块级 `NameError`
#   ⇒ `python -m live --help` 直接崩、**实盘信号台整体不可导入**（run/signals/report/doctor
#   /freeze/reconcile 与 live 侧 34 个用例全跑不了）；而门禁 48 域**全绿** ——
#   因为「未定义名检查」只扫 `scripts\v2` + `apps\strategy`（`门禁.py:178-179`），
#   `apps\live` 不在覆盖目录里。判据缺口见 `门禁.py` 同域参数的注释与
#   `.agents\docs\已知陷阱.md`（NW-01 同族第二次）。
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("LIVE_DATA", str(APP_DIR / "data")))
DB_PATH = DATA_DIR / "live.duckdb"
REGISTRY = DATA_DIR / "registry.json"          # 策略名 → 策略文件路径（首次使用自动登记）
REPORT_DIR = DATA_DIR / "reports"              # Markdown 报告（按策略/日期）
WORK_DIR = DATA_DIR / "work"                   # 物化产物（bars/ind/state，可整体清理）
STATE_DIR = DATA_DIR / "state"                 # 合成给 run_manage 的 state 三件套

PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
V2 = ROOT / "scripts" / "v2"                    # lakedb 等共享层
APPS = ROOT / "apps"                            # strategy 包所在（import 语义）
STRATEGY_EXAMPLES = APPS / "strategy" / "examples" / "ashare"

#: 让 `import strategy` / `import lakedb` 在任何 cwd 下都成立（与 python -m strategy 的 cwd 约定解耦）
for _p in (str(APPS), str(V2)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

#: 交易日历/水位判据用的 lake（读只读）
#: `IDX_KEY` = 指数库（`market.py` 的市场状态要读指数/行业指数；2026-10-13 加）
BIZ_KEY, IND_KEY, POOL_KEY, IDX_KEY = "biz", "ind", "pools", "idx"

#: 默认初始资金（与策略层五件套缺省一致：10 万）
DEFAULT_CAPITAL = 100_000.0

SCHEMA = 1                                       # CLI envelope 版本（.agents/docs/CLI接口规范.md）


def ensure_dirs() -> None:
    for d in (DATA_DIR, REPORT_DIR, WORK_DIR, STATE_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_registry() -> dict:
    if REGISTRY.exists():
        try:
            return json.loads(REGISTRY.read_text(encoding="utf-8"))
        except Exception:                        # noqa: BLE001 —— 坏注册表按空处理，不阻断
            return {}
    return {}


def save_registry(reg: dict) -> None:
    ensure_dirs()
    tmp = REGISTRY.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, REGISTRY)


def resolve_strategy(spec: str) -> str:
    """把 --strategy 的取值解析为策略文件路径。

    接受：① 存在的文件路径；② 注册表里的名字；③ examples\\ashare 下的裸名字（如 b2_lowvol）。
    """
    p = Path(spec)
    if p.exists():
        return str(p)
    reg = load_registry()
    if spec in reg and Path(reg[spec]).exists():
        return str(reg[spec])
    cand = STRATEGY_EXAMPLES / (spec if spec.endswith(".py") else spec + ".py")
    if cand.exists():
        return str(cand)
    raise FileNotFoundError(f"策略不存在：{spec}（既不是文件，也不在注册表，也不在 {STRATEGY_EXAMPLES}）")


def lake_attach(con, key: str, alias: str | None = None, ro: bool = True):
    """只读挂载共享层 lake（唯一正本 = scripts\\v2\\lakedb.py）。"""
    import sys
    v2 = str(V2)
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    from lakedb import lake_attach as _attach
    return _attach(con, key, alias=alias, ro=ro, use=False)
