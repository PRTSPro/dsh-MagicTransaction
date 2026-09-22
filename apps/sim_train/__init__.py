"""sim_train — 基于 A-data 分钟库的交易模拟训练（CLI + TUI + Python 库）

设计底线：
- 只读访问生产库（minute_v2.duckdb / indicators.duckdb），绝不写入
- 所有行情读取强制 asof 截止，杜绝未来数据泄漏（防前视）
- 交易约束：停牌（零成交）不可成交、涨跌停封板不可成交（v0.2 起默认开启）
- 双接口（AGENTS.md「产品方向」）：CLI 人读表格 / --json 机器接口 / TUI 面板，
  三者共用同一 Session 核心与同一份会话状态
- 会话状态存本目录 data/（不入库），同一行情可反复重练对比
- 一致性/安全/感知（v0.5）：state.rev + save() 的 CAS + locking 文件锁；
  Web API 令牌鉴权（auth.py）；台账 seq + watch 推送（人操作 → Agent 被唤醒）
"""
__version__ = "0.5.0"

from .config import DATA_DIR, DB_IND, DB_V2, DEFAULT_FEES, DEFAULT_RULES
from .market import MarketData
from .portfolio import Portfolio
from .rules import bar_flags, block_reason, limit_pct
from .session import Session, SimConfig

__all__ = ["DATA_DIR", "DB_IND", "DB_V2", "DEFAULT_FEES", "DEFAULT_RULES",
           "MarketData", "Portfolio", "Session", "SimConfig",
           "bar_flags", "block_reason", "limit_pct", "__version__"]
