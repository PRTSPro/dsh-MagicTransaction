# -*- coding: utf-8 -*-
"""策略库布局 —— **单一真相**（谁在哪个位置 = 正式注册 / 迭代 / 退役）。

🔴 老板 2026-11-22 令：
  策略分**迭代版本**与**正式注册版本**，两种都放在策略库里；
  **一类策略一个文件夹**，根目录放正式注册版本，其下再建一个文件夹放迭代版本；
  正式版本要有**明确声明**（逻辑 / 入场 / 出场 / 参数），方便部署与监控对接；
  所有必要参数都要**可传参调参**。

目录形态（`apps/strategy/examples/` 之下）::

    <domain>/<family>/<name>.py              正式注册版本（root）
    <domain>/<family>/<name>.spec.json       正式版本的声明（sidecar，见下）
    <domain>/<family>/versions/<name>.py     迭代版本（研究 / 变体 / 已证伪 / 框架示例）
    <domain>/_retired/<name>.py              退役（反面证据；门禁不扫、loader 可读）
    <domain>/<name>.py                       扁平遗留（legacy；新判据判红，迁移窗口内放行）

为什么声明放 **sidecar** 而不是策略文件里（这一条别改，改了会毁证据）：
  策略文件的 sha256 是**准入证据的绑定键** —— `apps/live_crypto/admission.py::find_run`
  只认 `run.json.strategy_sha256 == 当前文件 sha`。在 `.py` 里加任何字节（哪怕只改注释）
  都会让线上策略的准入证据立刻失效（要么重跑回测、要么部署被 G2 拒）。
  sidecar 是**零副作用**的扩展点：加声明不动文件字节 ⇒ sha 不变 ⇒ 证据继续有效。

位置 ⇔ 身份：**根目录 = 正式注册**，`versions/` = 迭代。挪文件就是升降级，
所以升降级必须同时改 `SPEC.registration`（见 `validate_spec`）与策略库 README。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import BadArgs
from .loader import DOMAIN_DIRS

#: 策略库根（`apps/strategy/examples`）
EXAMPLES: Path = Path(__file__).resolve().parent / "examples"
#: 迭代版本目录名（家族文件夹之下）
VERSIONS_DIR = "versions"
#: 退役目录名（域目录之下，不按家族分）
RETIRED_DIR = "_retired"

FORMAL = "formal"       # 正式注册版本（家族根）
VERSION = "version"     # 迭代版本（家族 versions/）
RETIRED = "retired"     # 退役（反面证据）
LEGACY = "legacy"       # 扁平遗留（域目录直下，旧的扁平结构）
OTHER = "other"         # 认不出的形态（判红，别默默放过）
OUTSIDE = "outside"     # 不在策略库内（工作区脚本、loop 副本 —— 放行）

#: 正式版本声明（`<name>.spec.json`）的必填键
SPEC_REQUIRED = ("logic", "entry", "exit", "params")
#: 每个参数的必填字段
SPEC_PARAM_REQUIRED = ("type", "default", "desc")
#: 参数类型白名单（与 `CONFIG["params"]` 的取值形态对应）
SPEC_PARAM_TYPES = ("int", "float", "str", "bool", "list")
#: 声明里可选但推荐的键（类型不对 ⇒ 报错）
SPEC_OPTIONAL = {
    "registration": dict,   # {"status": "live|registered|retired", "date": "...", "note": "..."}
    "data": list,           # 依赖的数据字段/表（如 ["crypto.kline", "funding_3d"]）
    "risk": dict,           # 资金口径（杠杆 / 单笔保证金 / 止损口径 / 强平假设）
    "monitor": dict,        # 监控口径（预期持有根数 / 预期成交频率 / 关键告警）
    "notes": str,           # 版本史 / 已知缺陷 / 复现入口
}


@dataclass(frozen=True)
class Place:
    """一个策略文件在策略库里的位置与身份。"""

    path: Path
    domain: str
    family: str | None
    kind: str

    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def rel(self) -> str:
        try:
            return self.path.relative_to(EXAMPLES.parents[1]).as_posix()
        except ValueError:  # pragma: no cover —— 只在非常规根下发生
            return self.path.as_posix()

    @property
    def is_formal(self) -> bool:
        return self.kind == FORMAL


def _root(root: Path | str | None) -> Path:
    return Path(root).resolve() if root else EXAMPLES.resolve()


def classify(path: Path | str, root: Path | str | None = None) -> Place:
    """按**路径**判定身份（不读文件内容，纯结构）。"""
    p = Path(path).resolve()
    base = _root(root)
    try:
        rel = p.relative_to(base)
    except ValueError:
        return Place(p, "", None, OUTSIDE)
    parts = rel.parts
    if len(parts) < 2 or parts[0] not in DOMAIN_DIRS:
        return Place(p, parts[0] if parts else "", None, OUTSIDE)
    domain, rest = parts[0], parts[1:]
    if rest[0] == RETIRED_DIR:
        return Place(p, domain, None, RETIRED)
    if len(rest) == 1:
        return Place(p, domain, None, LEGACY)
    if len(rest) == 2:
        return Place(p, domain, rest[0], FORMAL)
    if len(rest) == 3 and rest[1] == VERSIONS_DIR:
        return Place(p, domain, rest[0], VERSION)
    return Place(p, domain, rest[0], OTHER)


def discover(root: Path | str | None = None, domain: str | None = None) -> list[Place]:
    """列出策略库里的全部 `.py`（跳过 `__pycache__` 与 `*.spec.json`）。"""
    base = _root(root)
    out: list[Place] = []
    for p in sorted(base.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        ph = classify(p, base)
        if domain and ph.domain != domain:
            continue
        out.append(ph)
    return out


def find(name: str, domain: str = "crypto", root: Path | str | None = None) -> Path:
    """名字（或路径）→ 策略文件。**递归**找，`_retired` 不参与；0 个/多个都 fail-closed。

    这是 monitor / 部署 / 工具链的统一解析口径 —— 别再各自拼
    `examples/crypto/<name>.py` 这种扁平路径（2026-11-22 布局重构后那会找不到）。
    """
    raw = Path(name)
    if raw.is_file():
        return raw.resolve()
    base = _root(root) / domain
    stem = name[:-3] if name.endswith(".py") else name
    hits = [p for p in sorted(base.rglob(f"{stem}.py")) if RETIRED_DIR not in p.parts]
    if len(hits) == 1:
        return hits[0].resolve()
    if not hits:
        raise BadArgs(f"策略不存在：{name}（在 {base} 下递归查找 {stem}.py）")
    raise BadArgs(f"策略名重名：{name} 命中 {len(hits)} 个文件 —— " +
                  "、".join(str(h.relative_to(base)) for h in hits) +
                  "（正式版与迭代版不许同名）")


def family_dir(domain: str, family: str, root: Path | str | None = None) -> Path:
    return _root(root) / domain / family


def spec_path(strategy: Path | str) -> Path:
    """正式版本的声明文件路径（sidecar，与策略文件同目录同名）。"""
    p = Path(strategy)
    return p.with_suffix(".spec.json")


def spec_digest(strategy: Path | str) -> str:
    """声明文件的 sha256 前 16 位；不存在返回空串（部署审计/日志用）。"""
    sp = spec_path(strategy)
    try:
        return hashlib.sha256(sp.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def load_spec(strategy: Path | str) -> dict[str, Any] | None:
    """读声明；不存在返回 None，解析失败抛 BadArgs（fail-closed，不静默当"没有声明"）。"""
    sp = spec_path(strategy)
    if not sp.is_file():
        return None
    try:
        obj = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise BadArgs(f"声明解析失败 {sp.name}: {e}") from e
    if not isinstance(obj, dict):
        raise BadArgs(f"声明须为 JSON 对象：{sp}")
    return obj


def _same_value(a: Any, b: Any) -> bool:
    """参数默认值比对（浮点容差 1e-12；bool 与数字不互认 —— True==1 会掩盖类型错）。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= 1e-12 * max(1.0, abs(float(a)), abs(float(b)))
    return a == b


def _type_ok(tname: str, value: Any) -> bool:
    """声明类型 ↔ 实际值类型是否一致。

    ⚠️ `bool` 必须**先于** `int` 判：`isinstance(True, int)` 为真，顺序反了会把布尔开关当整数放过。
    """
    if tname == "bool":
        return isinstance(value, bool)
    if tname == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if tname == "float":
        return isinstance(value, float)
    if tname == "str":
        return isinstance(value, str)
    if tname == "list":
        return isinstance(value, (list, tuple))
    return True


def validate_spec(spec: dict[str, Any], cfg: dict[str, Any], *, name: str = "") -> list[str]:
    """校验正式版本声明；返回中文错误列表（空 = 通过）。

    `cfg` = 策略的 `CONFIG`（调用方已从源码解析出来）。契约：
    - 必填 `logic/entry/exit/params`，`logic` 须写人话（≥30 字），`entry/exit` 各 ≥1 条；
    - `params` 必须与 `CONFIG["params"]` **一一对应**（多一个 = 幽灵旋钮，少一个 = 没写清）；
    - 每个参数 `{type, default, desc}`，`default` 必须与 CONFIG 实际默认值一致（防声明漂移）；
    - 可选 `registration/data/risk/monitor/notes` 类型要对。
    """
    errs: list[str] = []
    if not isinstance(spec, dict):
        return ["声明须为 JSON 对象"]

    for k in SPEC_REQUIRED:
        if k not in spec:
            errs.append(f"缺必填键 `{k}`")
    logic = spec.get("logic")
    if not isinstance(logic, str) or len(logic.strip()) < 30:
        errs.append("`logic` 须为 ≥30 字的策略逻辑说明（谁在什么状态下被迫做什么，为什么有超额）")
    for k in ("entry", "exit"):
        v = spec.get(k)
        if not isinstance(v, list) or not v or not all(isinstance(x, str) and x.strip() for x in v):
            errs.append(f"`{k}` 须为非空字符串列表（逐条写入场/出场条件，能直接对着代码核）")

    params = spec.get("params")
    cfg_params = (cfg or {}).get("params") or {}
    if not isinstance(params, dict):
        errs.append("`params` 须为对象（键 = 参数名）")
    else:
        missing = sorted(set(cfg_params) - set(params))
        extra = sorted(set(params) - set(cfg_params))
        if missing:
            errs.append(f"`params` 漏声明 CONFIG 里的参数：{missing}")
        if extra:
            errs.append(f"`params` 多出 CONFIG 里没有的参数（幽灵旋钮）：{extra}")
        for k, v in sorted(params.items()):
            if not isinstance(v, dict):
                errs.append(f"`params.{k}` 须为对象")
                continue
            for f in SPEC_PARAM_REQUIRED:
                if f not in v:
                    errs.append(f"`params.{k}` 缺 `{f}`")
            t = v.get("type")
            if t is not None and t not in SPEC_PARAM_TYPES:
                errs.append(f"`params.{k}.type` 非法：{t!r}（可选 {'/'.join(SPEC_PARAM_TYPES)}）")
            if isinstance(v.get("desc"), str) and not v["desc"].strip():
                errs.append(f"`params.{k}.desc` 不能为空")
            if k in cfg_params and "default" in v and not _same_value(v["default"], cfg_params[k]):
                errs.append(f"`params.{k}.default` 与 CONFIG 不一致："
                            f"声明 {v['default']!r} vs 实际 {cfg_params[k]!r}")
            # 声明的 type 也要与 CONFIG 实际值对得上（`default` 相等 ≠ 类型写对：2 vs 2.0、True vs 1）
            if t in SPEC_PARAM_TYPES and k in cfg_params and not _type_ok(t, cfg_params[k]):
                errs.append(f"`params.{k}.type` 与 CONFIG 实际值类型不一致："
                            f"声明 {t!r} vs 实际 {type(cfg_params[k]).__name__}"
                            f"（{cfg_params[k]!r}）")

    for k, typ in SPEC_OPTIONAL.items():
        if k in spec and not isinstance(spec[k], typ):
            errs.append(f"`{k}` 须为 {typ.__name__}")
    if name and spec.get("registration", {}).get("strategy") not in (None, name):
        errs.append(f"`registration.strategy` 与文件名不一致："
                    f"{spec['registration']['strategy']!r} vs {name!r}")
    return errs


_NUM = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")
_SQL_KEY = re.compile(r"\b(?:SELECT|WITH)\b", re.IGNORECASE)
#: SQL 里的**结构性数字**（不是阈值旋钮）——只在特定上下文里放行，见 `sql_literals`。
_STRUCT_CTX = re.compile(
    r"\b(?:ROWS|RANGE|GROUPS)\s+(?:BETWEEN\s+)?\d+(?:\s+AND\s+\d+)?\s+PRECEDING"
    r"|\b(?:ROWS|RANGE|GROUPS)\s+(?:BETWEEN\s+)?(?:CURRENT ROW|\d+\s+FOLLOWING)"
    r"|\bINTERVAL\s+'?\d+"
    r"|\bLIMIT\s+\d+"
    r"|\bOFFSET\s+\d+",
    re.IGNORECASE)


def sql_literals(sql: str) -> list[float]:
    """SQL 模板里**不可调的数字常量**（阈值嫌疑），用于"参数是否可传"判据。

    先剔除 `.format()` 占位符 `{...}` 与结构性窗口（ROWS/RANGE/INTERVAL/LIMIT/OFFSET），
    再收剩下的数字；`0/1` 视为布尔/存在性哨兵，不算旋钮。
    判据用它的**数量**做棘轮（存量登记、只许减少），因为"某个 2 到底是 σ 倍数还是
    结构常数"必须人看一眼 —— 机器只负责把可疑点摆出来，不替人下结论。
    """
    if not _SQL_KEY.search(sql):
        return []
    t = re.sub(r"\{[^{}]*\}", " ", sql)
    t = _STRUCT_CTX.sub(" ", t)
    out: list[float] = []
    for m in _NUM.finditer(t):
        v = float(m.group(1))
        if v in (0.0, 1.0):
            continue
        out.append(v)
    return out


def sql_templates(src: str) -> list[str]:
    """策略源码里的 SQL 字符串（AST 取字符串常量，含 f-string 的静态片段）。"""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and _SQL_KEY.search(node.value):
            out.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            txt = "".join(v.value for v in node.values
                          if isinstance(v, ast.Constant) and isinstance(v.value, str))
            if _SQL_KEY.search(txt):
                out.append(txt)
    return out


def unparameterized_sql_numbers(src: str) -> list[float]:
    """源码里所有 SQL 模板的"不可调数字"合并（升序去重）。"""
    vals: set[float] = set()
    for t in sql_templates(src):
        vals.update(sql_literals(t))
    return sorted(vals)
