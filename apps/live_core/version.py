# -*- coding: utf-8 -*-
r"""version.py —— 版本清单：回答"**这台机器跑的是哪个版本**"。

为什么必须有（2026-10-23）：Docker 化之后，"容器里是什么"和"git 里是什么"会分家。
老板要求「保留、预留更新的系统和更新的通道」⇒ 更新的前提是**能说清当前版本**。

落盘：`<state>/version.json`（`/state` 是卷 ⇒ 容器重建不丢）

    {
      "image": "adata-live-ashare:2108809-20261023",
      "git_sha": "2108809",
      "git_dirty": true,
      "built_at": "2026-10-23T14:17:25",
      "started_at": "2026-10-23T14:20:01",     # 本次启动写入
      "role": "ashare",
      "python": "3.12.13",
      "schema": 1
    }

同时**保留上一版**：`version.prev.json`（本次启动前那一份）——
回滚判据要能回答"上一版是什么"，只留当前版等于没有回滚依据。
"""
from __future__ import annotations

import json
import os
import platform
import sys
import time
from pathlib import Path
SCHEMA = 1

#: 「可变标签」= 名字固定、内容会变 ⇒ **不能作为回滚目标**
#: （DEF-20261031-13：`version.prev.json.image = adata-live-crypto:dev`，与当前**同一个**可变标签，
#: 今天 07:59:55 被新构建覆盖过 ⇒ "回滚" = 重新部署当前镜像）。真实上一版 `a532f96-1028` 还在
#: images 里，系统却不知道它。判据 = 标签里必须带**不可变标识**（短 sha 或日期）。
MUTABLE_TAGS = frozenset({"latest", "dev", "stable", "main", "master", "current", "prod", "test",
                          "nightly", "edge", ""})


def tag_of(image: str | None) -> str:
    """`adata-live-crypto:dev-4fb3630c-20261031` → `dev-4fb3630c-20261031`（无 tag ⇒ `""`）。"""
    s = str(image or "").strip()
    if ":" not in s.rsplit("/", 1)[-1]:
        return ""
    return s.rsplit(":", 1)[1]


def is_immutable_tag(image: str | None) -> bool:
    """这个镜像标签能不能当**回滚目标**（不可变 = 不会被下一次构建悄悄覆盖）。

    判据两条**都要**满足：① 不是 `MUTABLE_TAGS` 里的名字；② 带不可变标识
    —— 8 位日期（`YYYYMMDD`）或 ≥7 位十六进制 sha。`unknown` / 空 ⇒ False（不许当回滚目标）。
    """
    import re

    tag = tag_of(image).strip().lower()
    if not tag or tag in MUTABLE_TAGS:
        return False
    if re.search(r"\d{8}", tag):
        return True
    return re.search(r"(^|[-_.])([0-9a-f]{7,})($|[-_.])", tag) is not None


def state_dir(env: str = "ADATA_STATE_DIR", default: str = "/state") -> Path:
    """状态目录（容器里 = `/state` 卷；本机测试可覆盖）。"""
    return Path(os.environ.get(env) or default)


def _read(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_atomic(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def record_start(role: str, *, image: str | None = None, git_sha: str | None = None,
                 git_dirty: bool | None = None, built_at: str | None = None,
                 state: Path | None = None) -> dict:
    """启动时调用一次：把当前版本写进 `<state>/version.json`，旧的滚到 `version.prev.json`。"""
    st = state or state_dir()
    cur = st / "version.json"
    old = _read(cur)
    if old:
        _write_atomic(st / "version.prev.json", old)
    rec = {
        "schema": SCHEMA,
        "role": role,
        # 🔴 镜像名来源（2026-10-28）：`ADATA_IMAGE` 优先；否则用 `ADATA_VERSION` 按角色拼
        #    （compose 里 `image: adata-live-<role>:${ADATA_VERSION}`）。都没有才是 `unknown`。
        #    实测：容器里原先只传了 `ADATA_VERSION` 给 compose、**没传进容器**
        #    ⇒ `version.json` 一直写 `unknown`，而这文件的唯一用途就是"回答跑的是哪版"。
        "image": (image or os.environ.get("ADATA_IMAGE")
                  or (f"adata-live-{role}:{os.environ['ADATA_VERSION']}"
                      if os.environ.get("ADATA_VERSION") else "unknown")),
        "git_sha": git_sha or os.environ.get("ADATA_GIT_SHA", "unknown"),
        "git_dirty": git_dirty if git_dirty is not None
                     else os.environ.get("ADATA_GIT_DIRTY", "").lower() in ("1", "true", "yes"),
        "built_at": built_at or os.environ.get("ADATA_BUILT_AT", ""),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "python": platform.python_version(),
        "platform": sys.platform,
    }
    # 🔴 DEF-20261031-13（2026-11-01）：把"这个标签能不能当回滚目标"写进清单本身。
    #    旧清单只有 `image` 一个字符串，而 `adata-live-crypto:dev` 与上一次部署**同一个标签**
    #    ⇒ 清单在说谎（它回答不了"回到哪一版"）。现在标签可变这件事**被记下来**并告警。
    rec["image_immutable"] = is_immutable_tag(rec.get("image"))
    _write_atomic(cur, rec)
    if not rec["image_immutable"]:
        print(f"[warn] 版本清单的镜像标签不可用于回滚：image={rec.get('image')!r}"
              f"（可变标签）⇒ 构建请用 `<sha>-<YYYYMMDD>`（`live_core.release.image_tag`）；"
              f"本版**不会**成为下次回滚的目标", file=sys.stderr)
    return rec


def rollback_target(state: Path | None = None) -> dict:
    """上一版**可回滚的目标** → `{"ok", "image", "tag", "immutable", "reason", "current"}`。

    判据（DEF-20261031-13）：`version.prev.json.image` 存在 **且** 标签不可变。
    否则如实说"回不去"——**不许**给出一个"回滚 = 重新部署当前镜像"的假命令。
    """
    st = state or state_dir()
    cur = _read(st / "version.json") or {}
    prev = _read(st / "version.prev.json") or {}
    img = str(prev.get("image") or "").strip()
    out = {"ok": False, "image": img or None, "tag": tag_of(img) or None,
           "immutable": bool(img and is_immutable_tag(img)),
           "current": str(cur.get("image") or "") or None, "role": cur.get("role") or prev.get("role"),
           "prev_started_at": prev.get("started_at"), "reason": ""}
    if not prev:
        out["reason"] = f"{st / 'version.prev.json'} 不存在 ⇒ 首次启动，没有上一版"
    elif not img:
        out["reason"] = "上一版清单里没有 image 字段 ⇒ 不知道回滚到哪个镜像"
    elif not out["immutable"]:
        out["reason"] = (f"上一版镜像 {img!r} 是**可变标签** ⇒ 它可能已被新构建覆盖，"
                         f"回滚到它 = 重新部署当前镜像（假回滚）")
    elif img == out["current"]:
        out["reason"] = f"上一版与当前是**同一个镜像**（{img!r}）⇒ 回滚没有意义"
    else:
        out["ok"] = True
        out["reason"] = f"可回滚：{out['current']} → {img}"
    return out


def current(state: Path | None = None) -> dict | None:
    return _read((state or state_dir()) / "version.json")


def previous(state: Path | None = None) -> dict | None:
    return _read((state or state_dir()) / "version.prev.json")


def main(argv: list[str] | None = None) -> int:
    """`python -m live_core.version [--json]` —— 人读/机器双接口（硬性约定一）。"""
    import argparse

    ap = argparse.ArgumentParser(description="实盘容器版本清单")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--state", default=None, help="状态目录（缺省 /state 或 ADATA_STATE_DIR）")
    a = ap.parse_args(argv)
    st = Path(a.state) if a.state else state_dir()
    cur, prev = current(st), previous(st)
    rb = rollback_target(st)
    if a.json:
        print(json.dumps({"schema": SCHEMA, "ok": cur is not None, "current": cur,
                          "previous": prev, "rollback": rb,
                          "state_dir": str(st)}, ensure_ascii=False))
    else:
        if not cur:
            print(f"（无版本清单：{st / 'version.json'} 不存在 —— 容器还没启动过一次？）")
            return 1
        print(f"当前版本  {cur.get('image')}")
        print(f"  role    {cur.get('role')}   启动 {cur.get('started_at')}")
        print(f"  git     {cur.get('git_sha')}{'-dirty' if cur.get('git_dirty') else ''}"
              f"   构建 {cur.get('built_at') or '—'}")
        print(f"  python  {cur.get('python')} on {cur.get('platform')}")
        if prev:
            print(f"上一版本  {prev.get('image')}（启动于 {prev.get('started_at')}）")
        else:
            print("上一版本  —（首次启动，无回滚依据）")
        print(f"回滚判定  {'✓ ' if rb['ok'] else '✗ '}{rb['reason']}")
    return 0 if cur else 1


if __name__ == "__main__":
    sys.exit(main())
