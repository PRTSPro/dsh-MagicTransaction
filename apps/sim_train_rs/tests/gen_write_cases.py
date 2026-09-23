# -*- coding: utf-8 -*-
"""写命令黄金生成器（批次 2）：seed -> Python 版执行 -> 归一化 stdout + 终态文件集。

归一化：抹除时间字段（updated_at / created_at / finished_at / ts）后 sort_keys canonical ——
Rust 侧 test 对同一 work 流程跑真实二进制，比对时 golden 经 serde roundtrip 统一数值格式。
用法：F:/A-data/.venv/Scripts/python.exe tests/gen_write_cases.py
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

FX = Path("F:/A-data/apps/sim_train_rs/tests/fixtures")
SEED = FX / "seed"
CASES = FX / "cases"
WORK = FX / "work"
APPS = Path("F:/A-data/apps")
PY = sys.executable

TIME_KEYS = {"updated_at", "created_at", "finished_at", "ts"}


def norm(o):
    if isinstance(o, dict):
        return {k: ("" if k in TIME_KEYS else norm(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [norm(x) for x in o]
    return o


def canon(o):
    return json.dumps(norm(o), sort_keys=True, ensure_ascii=False)


def build_state(work: Path):
    sess = {}
    sd = work / "sessions"
    if sd.is_dir():
        for p in sorted(sd.glob("*.json")):
            sess[p.name] = json.loads(p.read_text(encoding="utf-8"))
    cur_p = work / "current.txt"
    current = cur_p.read_text(encoding="utf-8") if cur_p.exists() else None
    jp = work / "journal.jsonl"
    entries = []
    if jp.exists():
        for line in jp.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    sp = work / "journal.jsonl.seq"
    seq = sp.read_text(encoding="utf-8").strip() if sp.exists() else None
    return {"sessions": sess, "current": current, "journal": entries, "seq": seq}


def gen(case, args):
    work = WORK / case
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(SEED, work)
    env = dict(os.environ)
    env["SIM_TRAIN_DATA"] = str(work)
    env["PYTHONIOENCODING"] = "utf-8"
    r = subprocess.run([PY, "-m", "sim_train", *args],
                       cwd=str(APPS), env=env, capture_output=True)
    out = r.stdout.decode("utf-8", errors="replace")
    err = r.stderr.decode("utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit(f"[{case}] exit={r.returncode} stdout={out} stderr={err}")
    stdout_obj = json.loads(out)
    state = build_state(work)
    d = CASES / case
    d.mkdir(parents=True, exist_ok=True)
    (d / "args.txt").write_text(" ".join(args), encoding="utf-8")
    (d / "stdout.golden").write_text(canon(stdout_obj), encoding="utf-8")
    (d / "files.golden").write_text(canon(state), encoding="utf-8")
    print(f"[{case}] OK  stdout={len(canon(stdout_obj))}B  files={len(canon(state))}B")
    return stdout_obj, state


if __name__ == "__main__":
    so1, st1 = gen("rm", ["rm", "seed_rm", "-y", "--json"])
    so2, st2 = gen("new", ["new", "-c", "600519.SH", "-f", "day",
                           "-s", "20240603", "-e", "20240628", "-k", "2000000",
                           "--name", "seed_new", "--json"])
    print("rm stdout:", json.dumps(so1, ensure_ascii=False)[:300])
    print("rm journal tail:", json.dumps(st1["journal"][-1], ensure_ascii=False)[:400])
    print("rm seq:", st1["seq"], " current:", st1["current"], " sessions:", list(st1["sessions"]))
    print("new stdout:", json.dumps(so2, ensure_ascii=False)[:400])
    print("new journal tail:", json.dumps(st2["journal"][-1], ensure_ascii=False)[:400])
    print("new seq:", st2["seq"], " current:", st2["current"], " sessions:", list(st2["sessions"]))