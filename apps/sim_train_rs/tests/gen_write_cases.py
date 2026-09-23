# -*- coding: utf-8 -*-
"""写命令黄金生成器 v2（多命令链）：seed -> Python 版顺序执行 -> 归一 stdout 数组 + 终态文件集。

用法：F:/A-data/.venv/Scripts/python.exe tests/gen_write_cases.py [case...]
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


def run_py(args, work):
    env = dict(os.environ)
    env["SIM_TRAIN_DATA"] = str(work)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([PY, "-m", "sim_train", *args],
                          cwd=str(APPS), env=env, capture_output=True)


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


def build_seed_eng():
    """在隔离目录用 Python 版 new 生成干净初始会话（不污染 seed 的 journal/current）"""
    tmp = WORK / "_seedgen"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    r = run_py(["new", "-c", "600519.SH", "-f", "day", "-s", "20240603",
                "-e", "20240628", "-k", "5000000", "--name", "seed_eng", "--json"], tmp)
    if r.returncode != 0:
        raise SystemExit(f"seed_eng gen failed: {r.stderr.decode('utf-8', 'replace')}")
    shutil.copy(tmp / "sessions" / "seed_eng.json",
                SEED / "sessions" / "seed_eng.json")
    shutil.rmtree(tmp, ignore_errors=True)
    print("[seed_eng] generated (isolated tmp, seed journal untouched)")


def gen(case, cmds, expect_rc=0):
    work = WORK / case
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(SEED, work)
    outs = []
    rcs = []
    for args in cmds:
        r = run_py(args, work)
        rcs.append(r.returncode)
        out = r.stdout.decode("utf-8", errors="replace")
        if r.returncode != expect_rc and not (expect_rc == 1 and r.returncode == 1):
            raise SystemExit(
                f"[{case}] rc={r.returncode} (expect {expect_rc}) args={args} "
                f"stdout={out} stderr={r.stderr.decode('utf-8', 'replace')}")
        outs.append(json.loads(out))
    d = CASES / case
    d.mkdir(parents=True, exist_ok=True)
    (d / "args.txt").write_text(
        chr(10).join(" ".join(a) for a in cmds), encoding="utf-8")
    (d / "stdout.golden").write_text(canon(outs), encoding="utf-8")
    (d / "files.golden").write_text(canon(build_state(work)), encoding="utf-8")
    print(f"[{case}] OK rcs={rcs} cmds={len(cmds)} "
          f"stdout={len(canon(outs))}B files={len(canon(build_state(work)))}B")


CHAIN = ["--name", "seed_eng", "--json"]
CASES_DEF = [
    ("rm", [["rm", "seed_rm", "-y", "--json"]], 0),
    ("new", [["new", "-c", "600519.SH", "-f", "day", "-s", "20240603",
              "-e", "20240628", "-k", "2000000", "--name", "seed_new", "--json"]], 0),
    ("next", [["next", "-n", "3", *CHAIN]], 0),
    ("trade", [
        ["next", "-n", "2", *CHAIN],
        ["buy", "100", *CHAIN],
        ["buy", "--amount", "1500000", *CHAIN],
        ["next", "-n", "3", *CHAIN],
        ["sell", "100", *CHAIN],
        ["finish", *CHAIN],
    ], 0),
    ("replay", [
        ["next", "-n", "1", *CHAIN],
        ["replay", *CHAIN],
        ["replay", *CHAIN],
    ], 0),
    ("conflict", [["next", "--if-rev", "999", *CHAIN]], 1),
]

if __name__ == "__main__":
    only = sys.argv[1:]
    build_seed_eng()
    for case, cmds, rc in CASES_DEF:
        if only and case not in only:
            continue
        gen(case, cmds, rc)