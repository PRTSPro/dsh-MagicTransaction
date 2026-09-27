"""strategy — A-data 策略层（Python 运行器，阶段 2 打样；Rust 转正走阶段 3）。

设计契约：工作区/策略层设计_20260923/策略层设计方案_20260923.md（v2 已批准）。

三条骨架：
- loader：策略 = Python 文件（CONFIG + REQUIRES + signals(ctx)），exec 到受限命名空间，
  加载期校验（bad_args），算 sha256 指纹（可复现，§5.5）；
- ctx：向量化原语（bars/ind/sql），数据一律来自调用方的快照/内存，**零业务库连接**（§4.4）；
- runner：signals → 决策序列（边沿触发，shift 只向后看）；**撮合不在这里**（阶段 3 Rust + sim_core）。
"""
from .ctx import SqlSignal, StrategyContext
from .errors import BadArgs, Rejected, StrategyError
from .loader import LoadedStrategy, apply_params_override, load, loads
from .runner import run, run_to_parquet

__all__ = [
    "StrategyContext",
    "SqlSignal",
    "StrategyError",
    "BadArgs",
    "Rejected",
    "LoadedStrategy",
    "load",
    "loads",
    "apply_params_override",
    "run",
    "run_to_parquet",
]
