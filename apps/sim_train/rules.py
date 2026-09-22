"""A 股交易约束：停牌（零成交）与涨跌停封板不可成交

判定口径（简化模型，与训练器「按当根收盘成交」的假设一致）：
- 零成交（vol 为空或 0）→ 停牌，买卖都不可成交
- 收盘涨幅 >= 限幅 → 涨停封板，买不到（卖仍可，排队能成交）
- 收盘跌幅 <= -限幅 → 跌停封板，卖不出（买仍可）
- 限幅按板块推断：主板 10%、创业板/科创板 20%、北交所 30%；ST 的 5% 未建模
  （stock_universe 只有当前名称，训练区间的历史 ST 状态不可得，误判风险大于收益）
- 价格为后复权价：除权日比值含分红效应，极端情况可能误判（概率极低）
- tol 容忍真实限价按 0.01 元取整带来的比值偏差
"""

BOARD_LIMIT = {"主板": 0.10, "中小板": 0.10, "创业板": 0.20,
               "科创板": 0.20, "北交所": 0.30}
LIMIT_TOL = 0.002


def limit_pct(code, market=None):
    """涨跌幅限制（0.10 / 0.20 / 0.30）：优先 stock_universe.market，缺失时按代码段推断"""
    if market in BOARD_LIMIT:
        return BOARD_LIMIT[market]
    num = str(code).split(".")[0]
    if str(code).upper().endswith(".BJ") or num.startswith(("43", "83", "87", "88", "92")):
        return 0.30
    if num.startswith(("300", "301", "688", "689")):
        return 0.20
    return 0.10


def bar_flags(bar, prev_close=None, limit=0.10, tol=LIMIT_TOL):
    """该根 K 线的约束标签：['停牌'] / ['涨停'] / ['跌停'] / []（停牌可与涨跌停叠加）"""
    flags = []
    if not bar.get("vol"):
        flags.append("停牌")
    close = bar.get("close")
    if prev_close and close is not None:
        ret = close / prev_close - 1
        if ret >= limit - tol:
            flags.append("涨停")
        elif ret <= -(limit - tol):
            flags.append("跌停")
    return flags


def block_reason(side, flags):
    """按方向给出拒单原因；可成交返回 None"""
    if "停牌" in flags:
        return "零成交（停牌/无成交），无法成交"
    if side == "buy" and "涨停" in flags:
        return "收盘涨停封板，买不到"
    if side == "sell" and "跌停" in flags:
        return "收盘跌停封板，卖不出"
    return None
