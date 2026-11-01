# -*- coding: utf-8 -*-
r"""test_deploy_rollback.py —— 回滚可用性 + 版本清单可信度 + 单飞锁（DEF-20261031-13）。

三件"出事时救不回来"的缺陷（2026-10-31 实盘自查出单）：

| 条 | 旧状（实测） | 现在必须 |
|:--|:--|:--|
| ① 回滚 | `version.prev.json.image = adata-live-crypto:dev`，与当前**同一个可变标签**（今天 07:59:55 被新构建覆盖）⇒ "回滚"= 重新部署当前镜像；`cmd_rollback` **只打印命令不执行** | 只认**不可变**标签；`release rollback` 真的执行 compose（rc 进结果）；目标镜像不在本机 ⇒ 拒 |
| ② 版本清单 | `git_sha=unknown` / `built_at=""` / `git_dirty=false`，而工作树有 14 个未提交改动 | 三项由 compose 透传真值（`ADATA_GIT_*` / `ADATA_BUILT_AT` / `ADATA_IMAGE`）；`version.json` 记 `image_immutable` |
| ③ 单飞锁 | round log 里 15:36:46 有 `dry=true`，而同 state 的 `scheduler.log` 里 `dry-run` **0 次** ⇒ 外部进程并发跑过同一 `/state` | 同一 state 目录并发跑 ⇒ **第二个被拒**（跨进程，崩溃自动释放） |

## 判据自查（哪一行改回去会红）

* `version.is_immutable_tag` 里把 `MUTABLE_TAGS` 判据去掉 ⇒ **A2/A3** 变红；
* `version.rollback_target` 的 `immutable` 分支去掉（可变标签也当回滚目标）⇒ **B1/B2** 变红；
* `release.rollback` 的 `apply` 分支退回"只 print"（不调 `runner`）⇒ **C2/C3** 变红；
* `release.rollback` 去掉 `image_probe` 检查 ⇒ **C4** 变红；
* `state_lock.FileLock._os_lock` 恒返回 True（不真加锁）⇒ **D1/D2** 变红。

## 沙箱边界（硬要求）

**绝不对真实 state 目录做回滚**：本文件所有 state 都是 `tempfile.TemporaryDirectory()`，
`docker` 命令一律被**注入的假 runner** 接住（只记录、不执行），不碰真实容器/镜像/服务器。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "apps"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from live_core import release as R                                   # noqa: E402
from live_core import state_lock as SL                               # noqa: E402
from live_core import version as V                                   # noqa: E402

PASS = FAIL = 0


def _check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _mkstate(st: Path, *, cur_img: str, prev_img: str | None, role: str = "crypto") -> None:
    """在沙箱目录里造一对 version.json / version.prev.json（**不动真实 state**）。"""
    st.mkdir(parents=True, exist_ok=True)
    (st / "version.json").write_text(json.dumps(
        {"schema": 1, "role": role, "image": cur_img, "git_sha": "4fb3630c",
         "git_dirty": True, "built_at": "2026-10-31T07:59:55", "started_at": "2026-10-31T08:01:00"}),
        encoding="utf-8")
    if prev_img is not None:
        (st / "version.prev.json").write_text(json.dumps(
            {"schema": 1, "role": role, "image": prev_img, "git_sha": "a532f96",
             "git_dirty": False, "built_at": "2026-10-28T06:00:00",
             "started_at": "2026-10-28T06:10:00"}), encoding="utf-8")


# ─────────────────── A：不可变标签判据（版本清单可信度）───────────────────

def test_immutable_tag():
    print("=== A 标签不可变性：`dev`/`latest` 不许当回滚目标 ===")
    bad = ["adata-live-crypto:dev", "adata-live-crypto:latest", "adata-live-crypto:stable",
           "adata-live-crypto:unknown", "adata-live-crypto", "x:", ""]
    for img in bad:
        _check(f"A1 {img!r} ⇒ 不可变=False", V.is_immutable_tag(img) is False, str(img))
    good = ["adata-live-crypto:4fb3630c-20261031", "adata-live-crypto:a532f96-1028",
            "adata-live-crypto:dev-4fb3630c-dirty-20261031"]
    for img in good:
        _check(f"A2 {img!r} ⇒ 不可变=True", V.is_immutable_tag(img) is True, str(img))
    _check("A3 image_tag 带 sha+日期（构建口径与回滚判据同源）",
           V.is_immutable_tag(f"adata-live-crypto:{R.image_tag('4fb3630c')}") is True,
           R.image_tag("4fb3630c"))
    _check("A4 脏构建的 tag 带 -dirty（内容与任何 commit 都对不上，必须留在名字里）",
           "-dirty-" in R.image_tag("4fb3630c", dirty=True), R.image_tag("4fb3630c", dirty=True))


def test_record_start_marks_immutability():
    print("=== A5 record_start 把「这标签能不能回滚」写进清单 ===")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        rec = V.record_start("crypto", image="adata-live-crypto:dev", state=st)
        _check("A5a 可变标签 ⇒ image_immutable=False 且如实记录",
               rec["image_immutable"] is False and rec["image"] == "adata-live-crypto:dev",
               json.dumps(rec, ensure_ascii=False))
        rec2 = V.record_start("crypto", image="adata-live-crypto:4fb3630c-20261031", state=st)
        _check("A5b 不可变标签 ⇒ image_immutable=True", rec2["image_immutable"] is True, str(rec2))
        _check("A5c 旧的滚动到 version.prev.json（回滚依据）",
               (V.previous(st) or {}).get("image") == "adata-live-crypto:dev",
               str(V.previous(st)))
        # 真值三项：env 给了就必须原样落进去（不许再变成 unknown/false 空）
        os.environ.update({"ADATA_GIT_SHA": "4fb3630c", "ADATA_GIT_DIRTY": "true",
                           "ADATA_BUILT_AT": "2026-10-31T07:59:55",
                           "ADATA_IMAGE": "adata-live-crypto:4fb3630c-20261031"})
        try:
            rec3 = V.record_start("crypto", state=st)
        finally:
            for k in ("ADATA_GIT_SHA", "ADATA_GIT_DIRTY", "ADATA_BUILT_AT", "ADATA_IMAGE"):
                os.environ.pop(k, None)
        _check("A5d git_sha/git_dirty/built_at 取真值（compose 透传口径）",
               rec3["git_sha"] == "4fb3630c" and rec3["git_dirty"] is True
               and rec3["built_at"] == "2026-10-31T07:59:55", str(rec3))
        _check("A5e image 取 ADATA_IMAGE（不是靠 ADATA_VERSION 拼猜）",
               rec3["image"] == "adata-live-crypto:4fb3630c-20261031", str(rec3["image"]))


# ─────────────────── B：回滚目标判定（可变标签 ⇒ 拒绝）───────────────────

def test_rollback_target():
    print("=== B 回滚目标：可变上一版必须判「回不去」===")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        _mkstate(st, cur_img="adata-live-crypto:dev", prev_img="adata-live-crypto:dev")
        rb = V.rollback_target(st)
        _check("B1 复现事故现场（prev=当前=dev）⇒ ok=False", rb["ok"] is False, rb["reason"])
        _check("B2 原因里点名「可变标签 / 假回滚」",
               "可变" in rb["reason"] or "假回滚" in rb["reason"], rb["reason"])
        _mkstate(st, cur_img="adata-live-crypto:8bb1234-20261101",
                 prev_img="adata-live-crypto:a532f96-1028")
        rb2 = V.rollback_target(st)
        _check("B3 不可变上一版 ⇒ ok=True 且给出目标镜像",
               rb2["ok"] is True and rb2["image"] == "adata-live-crypto:a532f96-1028",
               json.dumps(rb2, ensure_ascii=False))
        _mkstate(st, cur_img="adata-live-crypto:a532f96-1028", prev_img=None)
        rb3 = V.rollback_target(st)
        _check("B4 没有上一版 ⇒ ok=False（首次启动没有回滚依据）", rb3["ok"] is False, rb3["reason"])
        _mkstate(st, cur_img="adata-live-crypto:a532f96-1028",
                 prev_img="adata-live-crypto:a532f96-1028")
        rb4 = V.rollback_target(st)
        _check("B5 上一版与当前同一个镜像 ⇒ ok=False（回滚没有意义）", rb4["ok"] is False, rb4["reason"])


# ─────────────────── C：回滚**真执行**（注入 fake docker）───────────────────

def test_rollback_executes():
    print("=== C 回滚必须真执行（旧实现只 print 命令）===")
    calls: list[dict] = []

    def fake_runner(cmd, env):
        calls.append({"cmd": list(cmd), "env": dict(env)})
        return 0, "compose up ok"

    def ok_probe(image):
        return 0, f"[]  # image {image} 存在"

    with tempfile.TemporaryDirectory() as td:
        st = Path(td) / "state"
        _mkstate(st, cur_img="adata-live-crypto:8bb1234-20261101",
                 prev_img="adata-live-crypto:a532f96-1028")
        calls.clear()
        plan = R.rollback_plan(st)
        _check("C1 计划：目标=不可变上一版、命令用 ADATA_VERSION 选 tag",
               plan["ok"] and plan["tag"] == "a532f96-1028"
               and plan["env"] == {"ADATA_VERSION": "a532f96-1028"}, json.dumps(plan, default=str))
        r0 = R.rollback(st, apply=False, runner=fake_runner, image_probe=ok_probe)
        _check("C2 计划模式 ⇒ **不执行**（runner 一次都没被调）",
               r0["applied"] is False and calls == [], str(calls))
        r1 = R.rollback(st, apply=True, runner=fake_runner, image_probe=ok_probe)
        _check("C3 --apply ⇒ 真的执行了 compose（runner 被调用一次、rc=0）",
               r1["applied"] is True and r1["rc"] == 0 and len(calls) == 1, json.dumps(
                   {k: r1.get(k) for k in ("applied", "rc")}, ensure_ascii=False))
        _check("C3b 执行时真的把 ADATA_VERSION 传给了 compose",
               bool(calls) and calls[0]["env"].get("ADATA_VERSION") == "a532f96-1028",
               str(calls[0]["env"].get("ADATA_VERSION") if calls else None))
        _check("C3c 命令里点名 service 与 --force-recreate",
               bool(calls) and "crypto" in calls[0]["cmd"] and "--force-recreate" in calls[0]["cmd"],
               " ".join(calls[0]["cmd"]) if calls else "")

        def bad_probe(image):                     # 目标镜像不在本机
            return 1, f"Error: No such image: {image}"

        calls.clear()
        r2 = R.rollback(st, apply=True, runner=fake_runner, image_probe=bad_probe)
        _check("C4 目标镜像不在本机 ⇒ 拒绝执行（不许 compose 去 pull 一个不存在的 tag）",
               r2["applied"] is False and calls == [] and "不在本机" in str(r2["detail"]),
               str(r2["detail"])[:160])

        # 可变标签的上一版：连计划都不该给出
        st2 = Path(td) / "state_dev"
        _mkstate(st2, cur_img="adata-live-crypto:dev", prev_img="adata-live-crypto:dev")
        calls.clear()
        r3 = R.rollback(st2, apply=True, runner=fake_runner, image_probe=ok_probe)
        _check("C5 复现事故现场（prev=当前=dev）⇒ 拒绝执行且命令为 None",
               r3["applied"] is False and r3["command"] is None and calls == [],
               str(r3["detail"])[:160])

        # 失败也要如实回报（不是"执行了就当成功"）
        def fail_runner(cmd, env):                # noqa: ARG001
            return 17, "compose: port conflict"

        r4 = R.rollback(st, apply=True, runner=fail_runner, image_probe=ok_probe)
        _check("C6 compose 失败 ⇒ applied=False 且 rc/输出如实带回",
               r4["applied"] is False and r4["rc"] == 17 and "port conflict" in str(r4.get("out")),
               json.dumps({k: r4.get(k) for k in ("applied", "rc")}))


def test_release_cli_rollback():
    print("=== C7 CLI 接线：`-m live_core.release rollback` 走同一条代码路径 ===")
    with tempfile.TemporaryDirectory() as td:
        st = Path(td)
        _mkstate(st, cur_img="adata-live-crypto:dev", prev_img="adata-live-crypto:dev")
        p = subprocess.run([sys.executable, "-m", "live_core.release", "rollback",
                            "--state", str(st), "--json"], cwd=str(_REPO / "apps"),
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        _check("C7a 可变上一版 ⇒ CLI rc=1（拒绝）", p.returncode == 1,
               (p.stdout + p.stderr)[:160])
        _check("C7b 输出是 JSON envelope 且含 reason",
               '"ok": false' in p.stdout and "reason" in p.stdout, p.stdout[:200])
        _mkstate(st, cur_img="adata-live-crypto:8bb1234-20261101",
                 prev_img="adata-live-crypto:a532f96-1028")
        p2 = subprocess.run([sys.executable, "-m", "live_core.release", "rollback",
                             "--state", str(st), "--json"], cwd=str(_REPO / "apps"),
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        _check("C7c 计划模式（不带 --apply）⇒ rc=0 且没动任何东西",
               p2.returncode == 0 and '"applied": false' in p2.stdout, p2.stdout[:200])


# ─────────────────── D：单飞锁（两个进程抢同一 state）───────────────────

_CHILD = r'''
import sys
sys.path.insert(0, r"{apps}")
sys.path.insert(0, r"{repo}")
from live_core.state_lock import FileLock, lock_path
lk = FileLock(lock_path(sys.argv[1], sys.argv[2]), key=sys.argv[2])
got = lk.acquire()
# ⚠️ 必须 flush：管道是块缓冲，不 flush 父进程要等到子进程**退出**才读到这行，
#    那时锁已经释放了 ⇒ 用例会假绿（D2 实测踩到过：子进程先退出，第二个进程自然抢到）。
print("GOT" if got else "DENIED", flush=True)
if got and len(sys.argv) > 3 and sys.argv[3] == "hold":
    import time; time.sleep(3.0)
lk.release()
'''


def test_single_flight():
    print("=== D 单飞锁：同一 state 目录两个进程抢 ⇒ 第二个被拒 ===")
    with tempfile.TemporaryDirectory() as td:
        child = _CHILD.format(apps=str(_REPO / "apps"), repo=str(_REPO))
        p1 = subprocess.Popen([sys.executable, "-c", child, td, "magic", "hold"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        try:
            # 等第一个进程真的抢到锁（读到 GOT 就说明锁生效；不用 sleep 硬等）
            line1 = p1.stdout.readline().strip()
            _check("D1 第一个进程抢到锁", line1 == "GOT", line1)
            p2 = subprocess.run([sys.executable, "-c", child, td, "magic"],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
            _check("D2 第二个进程被拒（同一 state 目录并发跑 magic ⇒ 拒跑）",
                   p2.stdout.strip().splitlines()[-1:] == ["DENIED"], p2.stdout.strip()[:120])
            p3 = subprocess.run([sys.executable, "-c", child, td, "other"],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
            _check("D3 不同 key 互不阻塞（锁是 per-key 的）",
                   p3.stdout.strip().splitlines()[-1:] == ["GOT"], p3.stdout.strip()[:120])
        finally:
            p1.wait(timeout=60)
        p4 = subprocess.run([sys.executable, "-c", child, td, "magic"],
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
        _check("D4 持有者退出后锁自动释放（不靠 pid 猜，内核释放）",
               p4.stdout.strip().splitlines()[-1:] == ["GOT"], p4.stdout.strip()[:120])

    # 持锁进程被 kill ⇒ 仍然可抢（崩溃不留死锁）
    with tempfile.TemporaryDirectory() as td:
        child = _CHILD.format(apps=str(_REPO / "apps"), repo=str(_REPO))
        p5 = subprocess.Popen([sys.executable, "-c", child, td, "magic", "hold"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
        try:
            _ = p5.stdout.readline()
            p5.kill()
            p5.wait(timeout=30)
            p6 = subprocess.run([sys.executable, "-c", child, td, "magic"],
                                capture_output=True, text=True, encoding="utf-8", timeout=60)
            _check("D5 持锁进程被 kill ⇒ 锁自动释放（无陈旧锁）",
                   p6.stdout.strip().splitlines()[-1:] == ["GOT"], p6.stdout.strip()[:120])
        finally:
            if p5.poll() is None:
                p5.kill()


def test_single_flight_api():
    print("=== D6 single_flight 上下文：抢不到抛 LockHeld（fail-closed）===")
    with tempfile.TemporaryDirectory() as td:
        lk = SL.FileLock(SL.lock_path(td, "magic"), key="magic")
        _check("D6a 第一次抢到", lk.acquire() is True)
        raised = None
        try:
            with SL.single_flight(td, key="magic"):
                pass
        except SL.LockHeld as e:
            raised = e
        _check("D6b 同进程第二次 ⇒ 抛 LockHeld（不是静默放行）", raised is not None,
               str(raised)[:120])
        _check("D6c LockHeld 消息里点名持有者（pid/key），值班能查是谁占着",
               "pid=" in str(raised) and "magic" in str(raised), str(raised)[:160])
        lk.release()
        ok = True
        try:
            with SL.single_flight(td, key="magic"):
                pass
        except SL.LockHeld:
            ok = False
        _check("D6d 前一个释放后可以再抢", ok is True)


def main() -> int:
    print(f"=== 回滚 / 版本清单 / 单飞锁 · python {sys.version.split()[0]} ===\n")
    test_immutable_tag()
    test_record_start_marks_immutability()
    test_rollback_target()
    test_rollback_executes()
    test_release_cli_rollback()
    test_single_flight()
    test_single_flight_api()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
