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


class ConflictError(SimError):
    """并发冲突：会话已被其他通道（Web / CLI / 控制台）改过，本次操作未写盘

    触发条件（v0.5.0 一致性加固）：
    - save() 的 CAS 发现盘上 rev ≠ 本次加载基线（别人先写了）；
    - 或 --if-rev / Web 请求里带的 rev 已过期（前置校验）；
    - 或会话已被删除。
    """
    code = "conflict"


class UnauthorizedError(SimError):
    """令牌缺失或错误（Web 控制台 API 鉴权）"""
    code = "unauthorized"
