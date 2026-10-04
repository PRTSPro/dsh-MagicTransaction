# -*- coding: utf-8 -*-
"""写命令黄金生成器 v3：每 case 双模式 —— JSON（--json，隔离 work）+ human（人读文本，
隔离 work/<case>_h）；另生成只读命令的人读黄金（expect/<cmd>.human）。
时间戳归一：文本中 ISO 时间 -> <TS>（双侧同抹，结算时间/动态 ts 不参与逐字节）。
用法：E:/A-data/.venv/Scripts/python.exe tests/gen_write_cases.py [case...]
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

FX = Path("E:/A-data/apps/sim_train_rs/tests/fixtures")
SEED = FX / "seed"
CASES = FX / "cases"
WORK = FX / "work"
APPS = Path("E:/A-data/apps")
PY = sys.executable

TIME_KEYS = {"updated_at", "created_at", "finished_at", "ts"}
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def norm_ts(text: str) -> str:
    # 双层 CR：print 管道翻译 + 文本写入翻译 —— 剥掉全部 CR 统一到 LF
    text = text.replace(chr(13), "")
    return TS_RE.sub("<TS>", text)


def norm(o):
    if isinstance(o, dict):
        return {k: (0.0 if k == "waited_s" else ("" if k in TIME_KEYS else norm(v)))
                for k, v in o.items()}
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
    print("[seed_eng] regenerated")


def fresh(case: str, suffix: str = "") -> Path:
    work = WORK / (case + suffix)
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(SEED, work)
    return work


def gen(case, cmds, expect_rc=0):
    # --- JSON 模式（隔离 work）---
    work = fresh(case)
    outs = []
    rcs = []
    for args in cmds:
        r = run_py(args, work)
        rcs.append(r.returncode)
        out = r.stdout.decode("utf-8", errors="replace")
        if r.returncode != expect_rc:
            raise SystemExit(
                f"[{case}] rc={r.returncode} (expect {expect_rc}) args={args} "
                f"stdout={out} stderr={r.stderr.decode('utf-8', 'replace')}")
        # 多行输出（watch NDJSON）逐行收集；裸文本行（⚠️ 提示）记 __raw
        for ln in out.splitlines():
            if not ln.strip():
                continue
            try:
                outs.append(json.loads(ln))
            except json.JSONDecodeError:
                outs.append({"__raw": ln})
    d = CASES / case
    d.mkdir(parents=True, exist_ok=True)
    (d / "args.txt").write_text(chr(10).join(" ".join(a) for a in cmds), encoding="utf-8")
    (d / "stdout.golden").write_text(canon(outs), encoding="utf-8")
    (d / "files.golden").write_text(canon(build_state(work)), encoding="utf-8")
    # --- human 模式（独立 work/<case>_h，命令去 --json，文本拼接 + 时间戳归一）---
    hw = fresh(case, "_h")
    buf = ""
    hrcs = []
    for args in cmds:
        ha = [x for x in args if x != "--json"]
        r = run_py(ha, hw)
        hrcs.append(r.returncode)
        buf += r.stdout.decode("utf-8", errors="replace")
        buf += r.stderr.decode("utf-8", errors="replace")
    golden_h = norm_ts(buf)
    (d / "stdout.human.golden").write_text(golden_h, encoding="utf-8")
    print(f"[{case}] OK json(rcs={rcs}) human(rcs={hrcs}) "
          f"goldens={len(canon(outs))}B/{len(golden_h)}B")


READ_HUMAN = [
    ("list", ["list"]),
    ("journal", ["journal"]),
    ("status", ["status", "--name", "smoke_sus_off"]),
    ("report", ["report", "--name", "smoke"]),
    ("curve", ["curve", "-c", "601138.SH,601398.SH", "-f", "day",
               "-s", "20260101", "-e", "20260921", "--smooth", "5"]),
]


def gen_read_human():
    """只读命令人读黄金（fixture data；曲线记账被只读锁拦截，双侧同语义）"""
    for name, args in READ_HUMAN:
        r = run_py(args, FX / "data")
        if r.returncode != 0:
            raise SystemExit(f"[human:{name}] rc={r.returncode} "
                             f"stderr={r.stderr.decode('utf-8', 'replace')}")
        text = r.stdout.decode("utf-8", errors="replace")
        (FX / "expect" / f"{name}.human").write_text(norm_ts(text), encoding="utf-8")
        print(f"[human:{name}] OK {len(text)}B")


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
    ("watch", [["watch", "--once", "--since-seq", "45",
                "--json", "--cursor", "cw", "--timeout", "2"]], 0),
    ("tui", [["tui", "--name", "seed_eng"]], 0),
]

if __name__ == "__main__":
    only = sys.argv[1:]
    build_seed_eng()
    for case, cmds, rc in CASES_DEF:
        if only and case not in only:
            continue
        gen(case, cmds, rc)
    gen_read_human()
    print("ALL DONE")