# -*- coding: utf-8 -*-
r"""文本完整性：仓内**文本文件**不许含控制字符 / 孤立 CR / 非法 UTF-8（2026-10-22 新增）。

## 为什么需要（不是"洁癖"，是**已发生过三次**的静默损坏）

已知陷阱「用非 raw 字符串拼 Windows 路径 ⇒ `\v` 变垂直制表符」（2026-10-20，差点交付）
与「跨盘一致性 R14/R15：写入时逃逸字符被吃掉」是同一族：**文件写成功 + `py_compile` 通过 + `--help` 正常**，
但**内容已经被静默改坏**。编译器看不见（控制字符在字符串字面量里合法），`git diff` 也常常看不出
（一行里少一个字母，看起来像正常修改）。

2026-10-22 建本判据时**当场扫出 3 处真损坏**（都在库里，靠人眼从未发现）：

| 文件 | 现状 | 原本应该是 |
|:--|:--|:--|
| `apps\strategy\tests\test_crypto_xcheck.py:215` | `（\x0cmt::round_n）` | `（fmt::round_n）` —— `\f` 吃掉了 `f` |
| `apps\strategy_rs\src\engine_crypto.rs:2196` | `\x0crac/缺省` | `frac/缺省` |
| `.agents\docs\已知陷阱.md:1890` | `target\release`（`\r` 变成回车） | `target\release` |

⇒ 三次全是 **`\v` / `\f` / `\r` 这三个前缀**（`scripts\v2`、`fmt::`、`frac/`、`target\release`）。
它们**恰好都是本仓的高频写法**，所以这类损坏**只会反复发生**，靠"下次注意"没用。

## 判据

    R1 控制字符（0x00–0x08 / 0x0B / 0x0C / 0x0E–0x1F；不含 TAB/LF/CR）⇒ FAIL，逐条点名 文件:行 + 该字符
    R2 **孤立 CR**（后面不跟 LF）⇒ **代码/配置类**（.py .rs .sql .json .yml .toml .ps1 .bat .sh …）FAIL，
       **文档/文本类**（.md .txt .csv）只 WARN —— 理由见下
    R3 **非法 UTF-8**（解码失败）⇒ FAIL（乱码的另一半：`Get-Content|Set-Content` 往返的产物）
    R4 扫描**必须报分母**：`已扫 N 个 / 跳过 M 个（>MAX_BYTES）/ 命中 K`（"只读一部分"必须说出分母）

## 为什么 R2（孤立 CR）按扩展名分档

建域当天真跑：23,269 个文本文件里 **16 处孤立 CR 全在 `报告\复盘\2026-10-13\证据.md`** ——
那是**贴进去的控制台输出**（进度条式重绘天然带 CR），不是损坏。若一刀判红 ⇒ 每天 16 条假红，
判据会被训练成噪音（本仓铁律：假红和漏报一样伤）。
而 `.py/.rs/.sql/...` 里的孤立 CR **只可能是 `\r` 转义被吃掉**（`target\release` → `target␍elease`）
⇒ 对代码/配置类判红，对文档类只告警。**这不是放宽**：文档类的 CR 仍逐条点名，只是不阻断。

## 棘轮（只减不增）

`ALLOW` 里的条目 = **已确认可接受**的存量（相对路径 + 该行内容 sha256[:12] + 字符 + 理由）：
命中已登记 ⇒ 只 **WARN**（不判红，但必须在报告里点名）；**新出现 ⇒ FAIL**；
登记了却已扫不到 ⇒ WARN「可收紧」（提示删掉过期豁免）。

## 内存红线

逐文件读、单文件上限 `MAX_BYTES`（默认 3 MB），**不做无界扫描**；实测全仓 1,071 个文本文件 / 20.2 MB
⇒ 约 4 秒。

## 用法

    %PY% scripts\v2\质检\文本完整性.py [--json] [--self-test] [--root DIR]

退出码：0 PASS/WARN · 1 FAIL · 2 bad_args
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

COMMAND = "文本完整性"
ROOT = Path(r"E:\A-data")

#: 参与扫描的文本扩展名（二进制/数据文件一律不看）
SCAN_EXT = {".py", ".rs", ".md", ".json", ".jsonl", ".yml", ".yaml", ".toml", ".sql",
            ".ps1", ".bat", ".sh", ".txt", ".csv", ".ini", ".cfg", ".ts", ".js", ".cjs",
            ".html", ".css", ".gitignore", ".gitattributes", ".gitmodules"}
#: 不扫的目录（数据/第三方/过程产物）。**理由写在这里，避免"为什么跳过"变成口口相传**
SKIP_DIRS = {
    "dsh_sessions",   # 会话归档（机器生成，且已由 回看.py 自己的判据管）
    "工作区",          # 过程文件（硬边界 1：一任务一目录，可整体清理）
    "logs",           # 统一日志（JSONL 由 日志质检 L2 管粘连/丢记录）
    "_state",         # 运行状态
    "node_modules", "target", ".git", ".venv", "__pycache__",
    "ann_md", "rep_md", "ann_pdf", "rep_sum",   # 正文存档（源字节/PDF，非我方文本）
    "fixtures",       # 测试夹具（可能故意含异常字节）
    ".tmp_build", ".zcode", ".pytest_cache",
}
#: 单文件上限（超过只计数不读，避免无界扫描）
MAX_BYTES = 3_000_000

#: 逐目录**收窄扩展名**：`报告\` 下 22,169 个文本文件绝大多数是回测产物 CSV/JSON（机器生成、
#: 可再生），全扫实测要 **30 秒** ⇒ 只扫它的 `.md`（交付叙述 / 复盘证据包才是人写的）。
#: 这是**性能取舍**，不是放宽：回测产物坏了由「回测产物规范」与各域对拍管。
DIR_EXT_LIMIT: dict[str, set[str]] = {"报告": {".md"}}

#: 代码/配置类扩展名 —— 这里出现孤立 CR **只可能是 `\r` 转义被吃掉** ⇒ 判红
CODE_EXT = {".py", ".rs", ".sql", ".json", ".jsonl", ".yml", ".yaml", ".toml", ".ps1",
            ".bat", ".sh", ".ini", ".cfg", ".ts", ".js", ".cjs", ".html", ".css"}

#: 控制字符（不含 0x09 TAB / 0x0A LF / 0x0D CR —— CR 由 R2 单独判）
BAD_BYTES = frozenset([*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20)])

#: 棘轮白名单：{rel, sha12, kind, reason}。**新增即红**；扫不到 ⇒ WARN 可收紧。
ALLOW: list[dict] = [
    # 目前为空：2026-10-22 建域时扫出的 3 处真损坏已全部修好（见 docstring 表）。
    # 将来若确有合法控制字符（例如故意造的坏样本），在这里登记并写清理由与到期。
]


def _sha12(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def _line_text(raw: bytes, pos: int) -> str:
    s = raw.rfind(b"\n", 0, pos) + 1
    e = raw.find(b"\n", pos)
    if e < 0:
        e = len(raw)
    return raw[s:e].decode("utf-8", "replace").strip()


def scan(root: Path) -> dict:
    """扫文本文件。返回**原始事实**（不做判读，便于自检喂合成数据）。"""
    hits: list[dict] = []
    scanned = 0
    skipped_big = 0
    skipped_ext = 0
    unreadable = 0
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith("ducklake")]
        top = os.path.relpath(dirpath, root).split(os.sep)[0]
        limit = DIR_EXT_LIMIT.get(top)
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.suffix.lower() not in SCAN_EXT and p.name not in SCAN_EXT:
                skipped_ext += 1
                continue
            if limit is not None and p.suffix.lower() not in limit:
                skipped_ext += 1
                continue
            try:
                size = p.stat().st_size
            except OSError:
                unreadable += 1
                continue
            if size > MAX_BYTES:
                skipped_big += 1
                continue
            try:
                raw = p.read_bytes()
            except OSError:
                unreadable += 1
                continue
            scanned += 1
            rel = str(p.relative_to(root))
            is_code = p.suffix.lower() in CODE_EXT
            # R1 控制字符
            for i, byte in enumerate(raw):
                if byte in BAD_BYTES:
                    txt = _line_text(raw, i)
                    hits.append({"rel": rel, "line": raw.count(b"\n", 0, i) + 1,
                                 "kind": f"控制字符 0x{byte:02X}", "sha12": _sha12(txt),
                                 "sev": "fail", "src": txt[:120]})
            # R2 孤立 CR（代码/配置 ⇒ fail；文档/文本 ⇒ warn，见 docstring「为什么按扩展名分档」）
            j = raw.find(b"\r")
            while j >= 0:
                if raw[j + 1:j + 2] != b"\n":
                    txt = _line_text(raw, j)
                    hits.append({"rel": rel, "line": raw.count(b"\n", 0, j) + 1,
                                 "kind": "孤立 CR", "sha12": _sha12(txt),
                                 "sev": "fail" if is_code else "warn", "src": txt[:120]})
                j = raw.find(b"\r", j + 1)
            # R3 非法 UTF-8
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as e:
                hits.append({"rel": rel, "line": raw.count(b"\n", 0, e.start) + 1,
                             "kind": f"非法 UTF-8（{e.reason}）", "sha12": _sha12(rel),
                             "sev": "fail",
                             "src": raw[max(0, e.start - 20):e.start + 20].decode("utf-8", "replace")})
            # R4 Python 源文件的**无效转义**（`\`` / `\A` / `\d` …）
            #   为什么归到这里：它每次 import 都往 **stderr** 打一条 SyntaxWarning + 源码那一行，
            #   而门禁「结论」列取的是"合并输出里最靠后的结论行" ⇒ **结论列被源码片段顶掉**
            #   （已知陷阱「判据的结论列会被 stderr 顶掉」；2026-10-22 实测 `因子统计.py:347` 命中）。
            if p.suffix.lower() == ".py":
                import warnings as _w
                with _w.catch_warnings(record=True) as rec:
                    _w.simplefilter("always")
                    try:
                        src_txt = raw.decode("utf-8-sig", "replace")
                        compile(src_txt, str(p), "exec")
                    except SyntaxError:
                        rec = []                     # 语法错归别的域管，这里只认 warning
                for w in rec:
                    msg = str(w.message)
                    if "invalid escape" in msg:
                        ln = getattr(w, "lineno", 0) or 0
                        hits.append({"rel": rel, "line": ln,
                                     "kind": "无效转义（SyntaxWarning 会顶掉门禁结论列）",
                                     "sha12": _sha12(_line_text(raw, 0) if not ln else
                                                     src_txt.split("\n")[ln - 1].strip()),
                                     "sev": "fail",
                                     "src": (src_txt.split("\n")[ln - 1].strip()[:120]
                                             if ln and ln <= src_txt.count("\n") else msg[:120])})
    return {"root": str(root), "scanned": scanned, "skipped_big": skipped_big,
            "skipped_ext": skipped_ext, "unreadable": unreadable, "hits": hits}


def judge(facts: dict, allow: list[dict] | None = None) -> dict:
    """判读（纯函数）。allow 里登记过的命中 ⇒ WARN；未登记 ⇒ FAIL。"""
    allow = ALLOW if allow is None else allow
    key = {(a["rel"], a["sha12"], a["kind"]) for a in allow}
    fails: list[str] = []
    warns: list[str] = []
    registered = 0
    unregistered: list[dict] = []
    for h in facts.get("hits", []):
        if (h["rel"], h["sha12"], h["kind"]) in key:
            registered += 1
        else:
            unregistered.append(h)
    hard = [h for h in unregistered if h.get("sev", "fail") == "fail"]
    soft = [h for h in unregistered if h.get("sev", "fail") != "fail"]
    if hard:
        for h in hard[:8]:
            fails.append(f"R1/R2/R3 {h['rel']}:{h['line']} {h['kind']} —— {h['src']}")
        if len(hard) > 8:
            fails.append(f"… 另有 {len(hard) - 8} 处未登记命中（见 --json）")
    if soft:
        warns.append(f"R2 文档类孤立 CR {len(soft)} 处（多为贴入的控制台输出；"
                     f"逐条点名不阻断）：" + ", ".join(f"{h['rel']}:{h['line']}" for h in soft[:5])
                     + (" …" if len(soft) > 5 else ""))
    if registered:
        warns.append(f"有 {registered} 处命中已登记在 ALLOW（棘轮存量，不算红）")
    hit_keys = {(h["rel"], h["sha12"], h["kind"]) for h in facts.get("hits", [])}
    stale = [a for a in allow if (a["rel"], a["sha12"], a["kind"]) not in hit_keys]
    if stale:
        warns.append(f"ALLOW 里 {len(stale)} 条已扫不到（可收紧删除）："
                     + ", ".join(f"{a['rel']}" for a in stale[:5]))
    if facts.get("unreadable"):
        warns.append(f"有 {facts['unreadable']} 个文件读不了（跳过，未判）")
    verdict = "FAIL" if fails else ("WARN" if warns else "PASS")
    return {"verdict": verdict, "fails": fails, "warns": warns,
            "n_hits": len(facts.get("hits", [])), "n_registered": registered}


def _self_test() -> int:
    """判据自证：**9 例**（该红的必红 / 不该红的不误报 / 棘轮 / 分母）。"""
    import tempfile
    checks: list[tuple[str, bool, str]] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "clean.py").write_text("x = 1\n", encoding="utf-8")
        (root / "vt.py").write_bytes("a = '\x0b'\n".encode("utf-8"))
        (root / "ff.md").write_bytes("# t\n`（\x0cmt::round_n）`\n".encode("utf-8"))
        (root / "cr.py").write_bytes(b"p = 'target\release'\n")
        (root / "cr.txt").write_bytes(b"progress\rdone\n")
        (root / "bad_utf8.py").write_bytes(b"x = '\xff\xfe'\n")
        (root / "escape.py").write_bytes("doc = '\x60x\x60'\nbad = '\\`y\\`'\n".encode("utf-8"))
        (root / "ok_big.md").write_bytes(b"y" * 10)
        (root / "sub").mkdir()
        (root / "sub" / "skip.parquet").write_bytes(b"\x00\x01")

        facts = scan(root)
        j = judge(facts)
        chk("① 干净文件不误报（clean.py 不算命中）",
            all(h["rel"] != "clean.py" for h in facts["hits"]),
            f"命中={[h['rel'] for h in facts['hits']]}")
        chk("② 垂直制表符 0x0B ⇒ FAIL",
            any("0x0B" in f for f in j["fails"]) and j["verdict"] == "FAIL", f"判读={j['verdict']}")
        chk("③ 换页符 0x0C（`\\fmt` 被吃）⇒ FAIL",
            any("ff.md" in f and "0x0C" in f for f in j["fails"]), "ff.md 未点名")
        chk("④ 代码文件孤立 CR（`\\release` 被吃）⇒ FAIL",
            any("cr.py" in f and "孤立 CR" in f for f in j["fails"]), "cr.py 未点名")
        chk("⑤ 非法 UTF-8 ⇒ FAIL",
            any("bad_utf8.py" in f and "UTF-8" in f for f in j["fails"]), "bad_utf8.py 未点名")
        chk("⑥ 文档类孤立 CR（贴入的控制台输出）⇒ 只 WARN，不判红",
            any("cr.txt" in w for w in j["warns"]), f"warns={j['warns'][:1]}")
        chk("⑦ 分母：已扫/跳过都要报（且非文本扩展名不计入已扫）",
            facts["scanned"] >= 6 and facts["skipped_ext"] >= 1,
            f"scanned={facts['scanned']} skipped_ext={facts['skipped_ext']}")
        chk("⑧ Python 无效转义（`\\`` 家族）⇒ FAIL（它会顶掉门禁结论列）",
            any("escape.py" in f and "无效转义" in f for f in j["fails"]), "escape.py 未点名")

        # ⑧ 棘轮：登记后同一命中降 WARN
        vt = next(h for h in facts["hits"] if h["rel"] == "vt.py")
        j2 = judge(facts, allow=[{"rel": vt["rel"], "sha12": vt["sha12"],
                                  "kind": vt["kind"], "reason": "自检用例"}])
        chk("⑨ 登记进 ALLOW ⇒ 该条降 WARN，其余仍红",
            j2["verdict"] == "FAIL" and j2["n_registered"] == 1
            and any("ALLOW" in w for w in j2["warns"]), f"registered={j2['n_registered']}")

    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="判据自证（9 例）")
    ap.add_argument("--root", default=str(ROOT), help="扫描根（默认 E:\\A-data）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    facts = scan(Path(a.root))
    res = judge(facts)

    if a.json:
        print(json.dumps({"schema": 1, "ok": res["verdict"] in ("PASS", "WARN"),
                          "command": COMMAND,
                          "data": {"verdict": res["verdict"], "fails": res["fails"],
                                   "warns": res["warns"], "n_hits": res["n_hits"],
                                   "n_registered": res["n_registered"],
                                   "scanned": facts["scanned"],
                                   "skipped_big": facts["skipped_big"],
                                   "unreadable": facts["unreadable"],
                                   "hits": facts["hits"]}},
                         ensure_ascii=False))
        return 0 if res["verdict"] in ("PASS", "WARN") else 1

    print(f"[{COMMAND}] 根 {facts['root']}")
    print(f"  已扫 {facts['scanned']} 个文本文件"
          f"（跳过 >{MAX_BYTES // 1000000} MB 的 {facts['skipped_big']} 个 / "
          f"非文本 {facts['skipped_ext']} 个）⇒ 命中 {res['n_hits']} 处"
          + (f"（其中 {res['n_registered']} 处已登记）" if res["n_registered"] else ""))
    for f in res["fails"]:
        print(f"  ✗ {f}")
    for w in res["warns"]:
        print(f"  ⚠ {w}")
    if res["fails"]:
        print("  处置：① 用**二进制**读回该行，把控制字符换成它本该是的两字符（`\\v` `\\f` `\\r`）；"
              "② 修的是源码就别手打，用脚本 `open(p,'rb')` → replace → `open(p,'wb')`；"
              "③ 确认合法（如故意造的坏样本）⇒ 登记进本文件 `ALLOW` 并写理由")
    print(f"==> {COMMAND} {res['verdict']}")
    return 0 if res["verdict"] in ("PASS", "WARN") else 1


if __name__ == "__main__":
    raise SystemExit(main())
