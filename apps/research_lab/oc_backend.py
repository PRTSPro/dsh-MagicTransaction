"""研究工场 · RD-Agent 的 LLM 后端适配器（OpenCode Go 专用）。

两件事：
1) chat 走 LiteLLM（沿用父类），真正打到 `llm_shim.py` → OpenCode Go 网关；
2) embedding 走**本地确定性哈希向量**（char 3-gram → 512 维，L2 归一），不联网。

为什么 embedding 要自备：实测 OpenCode Go 网关没有 `/v1/embeddings`（404），而 RD-Agent 的
知识管理（CoSTEER KnowledgeBase 去重/检索）必须拿到向量。哈希向量在「近似重复检测」上够用
（同一段代码改几个字 → 相似度高：实测 0.9258），但**不是语义向量** —— 这是已知降级，
接语义模型（本地 bge-m3 或他源）前不要指望它在语义检索上有效。

启用方式：`BACKEND=oc_backend.OCGoAPIBackend`（模块需在 PYTHONPATH 上）
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from rdagent.log import rdagent_logger as logger
from rdagent.oai.backend.litellm import LiteLLMAPIBackend

DIM = 512
_TOKEN = re.compile(r"[A-Za-z0-9_]+")


def _grams(text: str) -> list[str]:
    toks = _TOKEN.findall(text.lower())
    grams: list[str] = []
    for t in toks:
        if len(t) <= 3:
            grams.append(t)
        else:
            grams.extend(t[i : i + 3] for i in range(len(t) - 2))
    return grams or ["<empty>"]


def hash_embed(text: str) -> list[float]:
    vec = [0.0] * DIM
    for g in _grams(text):
        h = hashlib.blake2b(g.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % DIM
        sign = 1.0 if h[4] & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return vec
    return [v / norm for v in vec]


class OCGoAPIBackend(LiteLLMAPIBackend):
    """chat 用 LiteLLM→shim；embedding 用本地哈希向量。"""

    _logged = False

    def _create_embedding_inner_function(self, input_content_list: list[str]) -> list[list[float]]:
        if not self.__class__._logged:
            # ⚠️ 这个 logger 不吃 %-args（实测 `warning() takes 2 positional arguments but 3 were given`）⇒ 必须 f-string
            logger.warning(
                f"OCGoAPIBackend: embedding 使用本地哈希向量（dim={DIM}），非语义向量 —— 仅用于近似重复检测。"
            )
            self.__class__._logged = True
        return [hash_embed(s) for s in input_content_list]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
