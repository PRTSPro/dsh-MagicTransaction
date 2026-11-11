"""策略层错误 —— code 对齐 sim_train 契约（errors.py 的 code 子集）。

退出码语义同 sim_train：0 成功 / 1 业务拒绝 / 2 用法错误（bad_args）/ 3 内部错误。
策略定义、参数、字段缺失、非法表达式一律 bad_args（2），供 Agent 判别。
"""
from __future__ import annotations


class StrategyError(Exception):
    """策略层错误基类：带机器可读 code，进 --json 契约的 error.code。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_json(self) -> dict:
        return {"code": self.code, "message": self.message}


class BadArgs(StrategyError):
    """策略定义/参数/字段非法 —— 退出码 2。"""

    def __init__(self, message: str):
        super().__init__("bad_args", message)


class Rejected(StrategyError):
    """业务拒绝（如区间无数据）—— 退出码 1。"""

    def __init__(self, message: str):
        super().__init__("rejected", message)
