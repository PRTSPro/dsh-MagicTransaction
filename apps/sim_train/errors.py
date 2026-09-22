"""带错误码的异常：CLI --json 与 TUI 据此分流

全部继承 ValueError —— 既有调用方（含测试里的 except ValueError）行为不变，
新代码可 except SimError 拿到稳定的 code。
"""


class SimError(ValueError):
    """训练器业务错误基类"""
    code = "error"


class NoSessionError(SimError):
    """没有当前会话（也没用 --name 指定）"""
    code = "no_session"


class SessionFinishedError(SimError):
    """本尝试已结算（finish 终态锁）"""
    code = "finished"


class NotStartedError(SimError):
    """尚未 next 揭示第一根 K 线"""
    code = "not_started"


class TradeRejectedError(SimError):
    """下单被拒（资金不足 / T+1 / 停牌 / 涨跌停封板）"""
    code = "rejected"


class BadArgsError(SimError):
    """参数或用法错误"""
    code = "bad_args"
