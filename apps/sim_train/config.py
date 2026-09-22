"""路径、频率映射、费用与常量"""
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SIM_TRAIN_DATA", str(APP_DIR / "data")))
SESSION_DIR = DATA_DIR / "sessions"
CURRENT_FILE = DATA_DIR / "current.txt"
TRAIN_LOG = DATA_DIR / "ind_training.jsonl"

DB_V2 = Path(r"F:\A-data\minute_v2.duckdb")
DB_IND = Path(r"F:\A-data\indicators.duckdb")

# freq -> (库, 表_或_视图, 时间列)
FREQ_SRC = {
    "1min": (DB_V2, "minute_1_adj", "trade_time"),
    "5min": (DB_V2, "minute_5_adj", "trade_time"),
    "15min": (DB_V2, "minute_15_adj", "trade_time"),
    "30min": (DB_V2, "minute_30_adj", "trade_time"),
    "60min": (DB_V2, "minute_60_adj", "trade_time"),
    "day": (DB_V2, "day_adj", "trade_date"),
}
FREQS = tuple(FREQ_SRC)

# 指标训练可用频率（指标库当前只物化 day/30min）
IND_SRC = {
    "day": (DB_IND, "ind_day", "trade_date"),
    "30min": (DB_IND, "ind_30min", "trade_time"),
}
IND_COLS = ["macd_dif", "macd_dea", "macd_hist",
            "kdj_k", "kdj_d", "kdj_j",
            "rsi_6", "rsi_12", "rsi_24", "atr_14"]

# A 股费用简化模型（默认值）
DEFAULT_FEES = {
    "commission_rate": 0.00025,   # 佣金 万 2.5（双边）
    "min_commission": 5.0,        # 单笔最低 5 元
    "stamp_tax": 0.0005,          # 印花税 卖出 千 0.5
    "slippage_bp": 1.0,           # 滑点 1bp（单边，买入抬价/卖出压价）
    "lot": 100,                   # 一手 = 100 股
}

# 交易约束（v0.2 起默认开启；new 时可用 --ignore-suspension / --ignore-price-limit 关闭）
DEFAULT_RULES = {
    "zero_vol": True,      # 零成交（停牌）不可成交
    "limit": True,         # 涨跌停封板不可成交（买@涨停 / 卖@跌停）
    "limit_tol": 0.002,    # 限幅判定容差（真实限价按 0.01 元取整）
}
