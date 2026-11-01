#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""D3 探针（**判据自证的夹具**，不是命令、不是入口）—— `跨域写登记.py::D3_PROBES` 的唯一样本。

## 它为什么存在（DEF-20261028-11）

`跨域写登记.py` 的 D3 判「私有 JSON envelope 副本」的**份数**。2026-10-31 之前它按**函数名**
认（`emit_json|emit_envelope|emit_verdict`）⇒ 换个名字就静默绕过：同批交付的
`落地/加密重建.py::emit` 既不被点名也不进基线，而把它改名为 `emit_json` 立刻被"看见"。
2026-11-01 起改成**按行为认**（AST：信封 dict 是否真的进了输出调用），与函数名无关。

本文件 = 那个口径的**活样本**：函数名故意叫 `emit`（旧白名单里没有它），
信封 dict 真的被 `print` 出去 ⇒ 行为口径**必须**看得见它。

    改回「按函数名认」 ⇒ 本文件从 D3 清单里消失 ⇒ `D3_PROBES` 断言失效
                      ⇒ **门禁「跨域写登记」域当场判红**（不必等谁记得跑 `--self-test`）。

⇒ **别把它当范例抄**：它是一份真实的"私有 envelope"副本，只是被 `D3_PROBES` 排除在棘轮之外
   （正本是 `_cli.py::emit_envelope`）。新脚本要打机器接口，一律用 `_cli.emit_envelope`。
⇒ `_` 前缀的原因：不进 `CLI注册表` 的命令面（`CLI体检.py::collect_entries` 跳过 `_` 前缀），
   也不是任何入口。本文件**不得**被 import、不得加 `main()` / `--json`。
"""
from __future__ import annotations

import json


def emit(ok, command, data=None):
    """一份**私有** envelope 实现（故意不叫 `emit_json`）—— D3 行为识别的样本。"""
    print(json.dumps({"schema": 1, "ok": ok, "command": command, "data": data or {}}))
