"""sim_train — 基于 A-data 分钟库的交易模拟训练（CLI + Python 库）

设计底线：
- 只读访问生产库（minute_v2.duckdb / indicators.duckdb），绝不写入
- 所有行情读取强制 asof 截止，杜绝未来数据泄漏（防前视）
- 会话状态存本目录 data/（不入库），同一行情可反复重练对比
"""
__version__ = "0.1.0"

from .config import DATA_DIR, DB_IND, DB_V2, DEFAULT_FEES
from .market import MarketData
from .portfolio import Portfolio
from .session import Session, SimConfig

__all__ = ["DATA_DIR", "DB_IND", "DB_V2", "DEFAULT_FEES",
           "MarketData", "Portfolio", "Session", "SimConfig", "__version__"]
