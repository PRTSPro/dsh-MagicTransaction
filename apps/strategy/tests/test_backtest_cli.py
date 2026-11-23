# -*- coding: utf-8 -*-
r'''回测 CLI（python -m strategy backtest）与管线自建 ind 快照的验收（2026-10-07 新增）。

落地背景（用户设计意图）：成熟框架 + 策略体系应当做到**一条 CLI 命令 + 传参**直接出回测，
而不是每次让 Agent 写 runner 脚本（2026-10-07 B2 两月窗口实测：为一次回测写了 6 个脚本，
其中 5 个是在补框架本该给的东西）。本套件钉死三件事：
  ① CLI 门面：参数校验 / 退出码 / envelope / help / 人读视图；
  ② 端到端：CLI → 管线 → 引擎 → 九件套产物（含 window_perf / benchmarks / funnel 新块）；
  ③ manage 两遍路径的 **ind 快照由管线自建**（消灭调用侧 prep_ind），且与显式 --ind 逐位一致；
  ④ 权益反馈轮（sizing_ref，2026-10-11）：opt-in、真跑两轮、反馈非惰性、产物可自证；
  ⑤ manage 买入契约（契约 v5，2026-10-11）：目标权重再平衡能表达（等权 HHI ≈ 1/K）；
  ⑥ 六道闸 checklist（gates，P3.2）：缺闸/空实测/机械判据（池引用/窗口数/跑赢基准/笔数）能红。

⚠️ 本套件要真业务库（2 只裸代码 × 1 个月窗口），与 test_crypto_manage 同属「真跑一次」档。
跑法：python apps/strategy/tests/test_backtest_cli.py
'''
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout

# 🔴 stdout/stderr 强制 UTF-8（2026-10-21，与各兄弟套件同款）：本文件打印 ⇒/⚠ 等非 GBK
# 字符，**单独跑**（不经 run_all 的 PYTHONIOENCODING=utf-8）时 GBK 管道会
# `UnicodeEncodeError` 崩在打印上（真绿变 rc=1）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, "E:/A-data/apps")

from strategy import cli  # noqa: E402
from strategy.sources import materialize_ind_lake  # noqa: E402

# 🔴 **断源**（2026-10-28）：本套件原先往 `工作区\回测\runs` 写 run（一次 1 个、0 字节），
#    累积 53 个把门禁「磁盘水位」顶红（692 > 600）。`runs_lifecycle.runs_root()` 认
#    `ADATA_RUNS_ROOT` ⇒ 导入时改到临时目录，本套件的 run 从此不落生产中间件区。
#    （守 `报告\回测` 的 `_prod_dirs()` 只盯**正式产物区**，盯不到这里 —— 两处都要守。）
import tempfile as _tempfile  # noqa: E402

_RUNS_TMP = _tempfile.mkdtemp(prefix="bt_cli_runs_")
os.environ["ADATA_RUNS_ROOT"] = _RUNS_TMP

HERE = os.path.dirname(os.path.abspath(__file__))
SINGLE = os.path.join(HERE, "fixtures", "t_cli_single.py")
MANAGED = os.path.join(HERE, "fixtures", "t_cli_managed.py")
#: 逐笔仓位夹具（DEF-20261016-05：单遍路径 frac 透传）
FRAC = os.path.join(HERE, "fixtures", "t_cli_frac.py")
#: 逐笔仓位 × **两遍路径（有 manage）** 夹具（DEF-20261016-07：merge 环节的 frac 直通）
FRAC_MANAGED = os.path.join(HERE, "fixtures", "t_cli_frac_managed.py")
#: 真策略（缺陷现场：按波动率定仓、frac 由策略自己算）
#: ⚠️ 2026-10-20：它因「funding 表覆盖不足」跑不进统一窗口，已归档到 `_retired/`
#: （老板 2026-10-20 令「把跑不通的删掉」）。**F5 仍用它**——该用例是**短窗口**、
#: funding 覆盖够，且它是 `frac` 列契约的唯一现场样本。见 `_retired/README.md`。
SHORT_VOL = os.path.join(HERE, "..", "examples", "crypto", "_retired", "crypto_short_vol15m.py")

PASS = FAIL = 0
SKIP = 0        # 2026-10-21（D3）：依赖前一步的断言不可执行时**计数**（原为裸 `print('[SKIP] …')`
                # ⇒ 汇总行看不见"有判据没跑"，与 test_d7_spill.py 同一口径）

#: 正式产物区（`报告\回测`）—— 本套件**一个目录都不许往这里添**（DEF-20261023-08 ①）。
#: 修复前：[3]/[6] 那几处只传了 `--out-dir`（临时）而**没传 `--report-root`** ⇒
#: `reports.write_run_artifacts` 走缺省根，往真产物区写 `t_cli_managed` / `t_cli_sizing_ref`，
#: 实测一次套件新增 16 个目录；而 `报告\回测` 正是"正式交付产物"的检索面 ⇒
#: 任何"取最新 run"的脚本都可能取到测试产物，**读数错且方向随机**。
PROD_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", "报告", "回测"))


def _prod_dirs() -> set[str]:
    """`报告\回测` 下的**递归目录相对路径**集合（不存在 ⇒ 空集，不报错）。

    ⚠️ **必须递归**：只数一级目录是不够的 —— 首次污染已经建出 `t_cli_managed/` 之后，
    后续每次跑都往**同一个一级目录**里新增 `<时刻>_<区间>_full/` 子目录 ⇒ 一级计数不变、
    判据恒绿（实测：只用一级目录集时，把 4 处 `--report-root` 全去掉这条仍 PASS）。
    递归集合能抓到每次新增的那个 run 目录。
    """
    out: set[str] = set()
    try:
        for root, dirs, _files in os.walk(PROD_ROOT):
            rel = os.path.relpath(root, PROD_ROOT)
            if rel != ".":
                out.add(rel)
    except OSError:
        return out
    return out


#: 中间件区（`工作区\回测\runs`）——本套件**一个目录都不许往这里添**（2026-10-28）。
RUNS_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", "工作区", "回测", "runs"))


def _runs_dirs() -> set[str]:
    """`工作区\回测\runs` 下的一级目录集（不存在 ⇒ 空集，不报错）。"""
    try:
        return {e.name for e in os.scandir(RUNS_ROOT) if e.is_dir()}
    except OSError:
        return set()


def ok(desc: str, cond: bool, detail: object = '') -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'  [PASS] {desc}')
    else:
        FAIL += 1
        print(f'  [FAIL] {desc}  {detail}')


def skip(what: str) -> None:
    """显式 SKIP：**打印原因**并计数（不计 PASS/FAIL，绝不把判据放宽成永真）。"""
    global SKIP
    SKIP += 1
    print(f'  ⚠ SKIP {what}')


def run_cli(args: list):
    """进程内跑一次 CLI，返回 (rc, stdout)。"""
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(list(args))
    return rc, buf.getvalue()


def _env(out: str) -> dict:
    try:
        return json.loads(out)
    except Exception:
        return {}


def main() -> int:
    # DEF-20261023-08 ①：**跑前快照**真产物区的一级目录集；末尾比对 ⇒ 一处不漏地钉住
    # "测试不许往 `报告\回测` 里添目录"（比逐个调用点加 `--report-root` 更抗回归：
    # 以后新加一个忘记传参的用例，这条立刻红）。
    _prod_before = _prod_dirs()
    _runs_before = _runs_dirs()
    print('[0] 中间件 run 目录唯一性（2026-11-01 实测：同秒并发撞名 ⇒ 两进程写同一目录）')
    import tempfile as _tf
    _uroot = _tf.mkdtemp(prefix="bt_uniq_")
    _u1 = cli._unique_run_dir(_uroot, "s", "20261101_120000")
    ok('首次命名 = <root>/<策略>_<时刻>（命名口径不变）',
       os.path.basename(_u1) == "s_20261101_120000", _u1)
    os.makedirs(_u1)
    _u2 = cli._unique_run_dir(_uroot, "s", "20261101_120000")
    ok('同秒第二次 ⇒ 自动加 _2（修前：两进程写同一目录，互写产物 + IO Error）',
       os.path.basename(_u2) == "s_20261101_120000_2" and _u2 != _u1, _u2)
    os.makedirs(_u2)
    _u3 = cli._unique_run_dir(_uroot, "s", "20261101_120000")
    ok('第三次 ⇒ _3（递增，不覆盖已有目录）',
       os.path.basename(_u3) == "s_20261101_120000_3" and _u3 not in (_u1, _u2), _u3)
    print('[0b] 组合器漂移检测（compose.py：腿改了没重生成 ⇒ 必须判红）')
    import subprocess as _sp
    _cdir = _tf.mkdtemp(prefix="bt_compose_")
    _r4 = os.path.join(_cdir, "r4.py")
    _c = [sys.executable, os.path.join(os.path.dirname(HERE), "compose.py")]
    _p1 = _sp.run(_c + ["--out", _r4], capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok('① compose --out 成功生成组合文件（含腿 SQL）',
       _p1.returncode == 0 and os.path.exists(_r4) and os.path.getsize(_r4) > 5000,
       (_p1.returncode, (_p1.stdout or "")[-120:], (_p1.stderr or "")[-120:]))
    _p2 = _sp.run(_c + ["--check", "--target", _r4], capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok('② 刚生成就 --check ⇒ rc=0（腿文件与组合一致）', _p2.returncode == 0, (_p2.returncode, (_p2.stdout or "")[-120:], (_p2.stderr or "")[-120:]))
    with open(_r4, "a", encoding="utf-8") as _f:
        _f.write("\n# 人为改脏（模拟「腿改了没重生成」）\n")
    _p3 = _sp.run(_c + ["--check", "--target", _r4], capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok('③ 组合文件被改脏 ⇒ --check rc=1（这就是"复制后不同步"的替代判据）',
       _p3.returncode == 1, (_p3.returncode, (_p3.stdout or "")[-120:], (_p3.stderr or "")[-120:]))
    print('[1] CLI 门面：参数校验 / 退出码 / envelope / help')
    rc, _ = run_cli(['backtest', '--json'])
    ok('缺 --strategy → rc=2', rc == 2, rc)
    rc, out = run_cli(['backtest', '--strategy', 'no_such.py', '--json'])
    e = _env(out)
    ok('策略文件不存在 → bad_args（rc=2）',
       rc == 2 and e.get('ok') is False and (e.get('error') or {}).get('code') == 'bad_args',
       out.strip()[:120])
    rc, out = run_cli(['backtest', '--strategy', SINGLE, '--wat', '1', '--json'])
    ok('未知参数 → rc=2（不静默忽略）', rc == 2, out.strip()[:100])
    for bad, desc in (('--mode nope', '非法 --mode'), ('--start 2026-9-1', '非法 --start'),
                      ('--universe-mode xx', '非法 --universe-mode'),
                      ('--capital 0', '非正 --capital'), ('--converge 0', '非法 --converge'),
                      # DEF-20261022-13（D3）：锚点取值 fail-closed —— 拼错不许静默当缺省 trial 跑
                      ('--manage-state-mode nope', '非法 --manage-state-mode'),
                      ('--crypto-anchor nope', '非法 --crypto-anchor')):
        rc, out = run_cli(['backtest', '--strategy', SINGLE] + bad.split() + ['--json'])
        ok(f'{desc} → rc=2', rc == 2, out.strip()[:100])
    # 🔴 2026-10-08 review L7-03：以下四类此前逃逸成 **rc=3（内部错误）**，
    # 而它们全是**用户输入错**（rc=2）—— 按 rc 分流的调用方会把"参数写错"当"程序崩溃"。
    with tempfile.TemporaryDirectory() as _td:
        _badjson = os.path.join(_td, 'bad.json')
        with open(_badjson, 'w', encoding='utf-8') as _f:
            _f.write('{bad')
        for args, desc in (
            (['--params-file', os.path.join(_td, 'no_such.json')], '--params-file 不存在'),
            (['--params-file', _badjson], '--params-file 非法 JSON'),
            (['--start', '20260931'], '日历非法日期（8 位数字但非日历日）'),
            (['--end', '20260230'], '日历非法结束日'),
            (['--ind', os.path.join(_td, 'no_such.parquet')], '--ind 指向不存在'),
        ):
            rc, out = run_cli(['backtest', '--strategy', SINGLE] + args + ['--json'])
            ok(f'{desc} → rc=2（不是 rc=3 内部错误）', rc == 2, f'rc={rc} {out.strip()[:90]}')
    rc, out = run_cli(['--help'])
    ok('--help 列出 backtest 用法', rc == 0 and 'strategy backtest --strategy' in out)
    # DEF-20261022-13（D3）：`--crypto-anchor` 必须有 --help 入口（此前只能走库内 pl 键）
    ok('--help 列出 --crypto-anchor（加密/期货锚点模式的唯一 CLI 入口）',
       '--crypto-anchor' in out and 'trial|prev' in out, out[-500:])
    # 传错域 ⇒ **不许静默忽略**（A股/ETF 根本不读 crypto_anchor）
    _ash = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "..", "examples", "ashare", "etf_risk_parity.py")
    rc, out = run_cli(['backtest', '--strategy', _ash, '--crypto-anchor', 'prev', '--json'])
    _e = (_env(out).get('error') or {})
    ok('A股/ETF 策略带 --crypto-anchor → rc=2 且点名「锚点式域」',
       rc == 2 and '锚点式域' in str(_e.get('message') or ''), out.strip()[:200])
    # paper 侧：接受参数但**明确拒跑**（加密模拟盘未实现 ⇒ 收下不改行为才是静默降级）
    rc, out = run_cli(['paper', '--strategy', _ash, '--start', '20260901', '--end', '20260930',
                       '--dir', os.path.join(tempfile.gettempdir(), '_adata_paper_anchor'),
                       '--crypto-anchor', 'prev', '--json'])
    _e2 = (_env(out).get('error') or {})
    ok('paper 带 --crypto-anchor → rc=2 且说明「模拟盘未实现」',
       rc == 2 and '模拟盘' in str(_e2.get('message') or ''), out.strip()[:200])

    # ---------------------------------------------------------------- [mode]
    # 🔴 DEF-20261022-05（2026-10-22，high）：`--mode rolling` 曾是**空壳** —— 能过值域校验、
    # 产物目录也叫 `_rolling`，但 pipeline 里零命中（行为与 `--mode full` 完全一致），
    # 而名字让人以为系统支持滚动验证。生产模式据此把 W2（完全落在 W1 内部的第二窗口）当样本外，
    # 产出"定稿 v2"→ 事后 sweep 正规切分发现 IS 段夏普 0.4762 vs 基线 0.6197 ⇒ 定稿撤回。
    # 本轮选择**诚实标注**（`cli.ROLLING_IS_LABEL_ONLY=True`）+ 三处文档明写 + CLI 每跑出声。
    # 判据：① 文档与实现必须一致（按那个布尔分两支，**两种状态可机械区分** —— 验收②）；
    #       ② 行为不变：rolling 与 full 的 rc 与产物语义都不受影响；③ 提示只在 rolling 时出现。
    print('[mode] --mode rolling 的实现状态 × 文档一致性（DEF-20261022-05）')
    _repo = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))   # HERE=apps\strategy\tests
    ok('cli.ROLLING_IS_LABEL_ONLY 是布尔（唯一开关，两支判据都读它）',
       isinstance(cli.ROLLING_IS_LABEL_ONLY, bool), cli.ROLLING_IS_LABEL_ONLY)
    _usage = cli.USAGE
    _doc_path = os.path.join(_repo, '.agents', 'docs', '回测产物规范.md')
    _list_path = os.path.join(_repo, '.agents', 'docs', 'CLI清单.md')
    _pipe_path = os.path.join(_repo, 'apps', 'strategy', 'pipeline.py')
    _t = [open(p, encoding='utf-8').read() for p in (_doc_path, _list_path, _pipe_path)]
    _doc, _list, _pipe_src = _t
    if cli.ROLLING_IS_LABEL_ONLY:
        ok('① USAGE 明写「只是目录标签」（--help 是第一发现点）',
           '只是目录标签' in _usage, _usage[:80])
        ok('① 回测产物规范.md 有专节 + 明写', '★ 模式 `rolling`' in _doc
           and '只是目录标签' in _doc, '缺专节或文案')
        ok('① CLI清单.md 明写（生成源 = CLI体检.py，手改会被 --write-doc 覆盖）',
           '只是目录标签' in _list, [x for x in _list.splitlines() if 'rolling' in x][:1])
        ok('① 实现侧**无** rolling 分支（标注态的机械判据：两种状态可区分）',
           'rolling' not in _pipe_src,
           [x for x in _pipe_src.splitlines() if 'rolling' in x][:2])
    else:
        ok('① 实现态：pipeline.py 有折叠实现的落点（--folds / --oos-days）',
           '--folds' in _pipe_src and '--oos-days' in _pipe_src, '翻成 False 却没实现')
        ok('① 实现态：USAGE 不得再自称"只是目录标签"',
           '只是目录标签' not in _usage, _usage[:80])

    def _run_err(args: list):
        """进程内跑 CLI，同时捕获 stdout 与 stderr（警告走 stderr，别只抓 stdout）。"""
        _o, _e = io.StringIO(), io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stdout(_o), redirect_stderr(_e):
            _rc = cli.main(list(args))
        return _rc, _o.getvalue(), _e.getvalue()

    # 行为判据用**退役源**当刹车（`--bars kline` 在装配前 fail fast）：
    # 这样能在**不跑真回测**的前提下验证"提示在跑之前出声"且"mode 本身不改 rc"。
    _rc_r, _o_r, _e_r = _run_err(['backtest', '--strategy', SINGLE, '--bars', 'kline',
                                  '--mode', 'rolling', '--json'])
    _rc_f, _o_f, _e_f = _run_err(['backtest', '--strategy', SINGLE, '--bars', 'kline',
                                  '--mode', 'full', '--json'])
    ok('② rolling 的 rc 与 full **相同**（提示不改退出码语义；此处两者都由 bars 刹车定 rc=2）',
       _rc_r == _rc_f == 2, f'rolling={_rc_r} full={_rc_f}')
    if cli.ROLLING_IS_LABEL_ONLY:
        ok('③ rolling 时 stderr 出声（"只是目录标签" + 指向 sweep）',
           '只是目录标签' in _e_r and 'strategy sweep' in _e_r, _e_r.strip()[:200])
        ok('③ 对照：full 时**不**出声（不是无条件打印）',
           '只是目录标签' not in _e_f, _e_f.strip()[:200])

    # 🔴 2026-10-11 XD-03（全项目深度review）：引擎已分好的错误类**不许压平** ——
    # 修复前 _run_exe 对引擎 rejected/db_locked/internal 一律 raise BadArgs ⇒ rc=2，
    # 调用方（loop/CLI/技能）把"业务拒绝/内部错"当"参数写错"分流。
    print('[1b] _run_exe 按 error.code 同类重抛（XD-03）')
    import subprocess as _sp
    from strategy import pipeline as _pipe
    from strategy.errors import BadArgs, Rejected
    _orig_run = _sp.run
    for _code, _exc in (('rejected', Rejected), ('db_locked', Rejected),
                        ('bad_args', BadArgs), ('error', RuntimeError)):
        _env_fail = {'ok': False, 'error': {'code': _code, 'message': ' XD03 测试'}}
        try:
            _sp.run = lambda *a, **k: type('R', (), {
                'stdout': json.dumps(_env_fail), 'stderr': ''})()  # noqa: E731
            try:
                _pipe._run_exe('exe', 'bars', 'dec', 'close', '3')
                ok(f'引擎 code={_code} → {_exc.__name__}', False, '未抛异常')
            except _exc:
                ok(f'引擎 code={_code} → {_exc.__name__}（rc 口径不被压平）', True)
            except Exception as _e:  # noqa: BLE001
                ok(f'引擎 code={_code} → {_exc.__name__}', False, repr(_e))
        finally:
            _sp.run = _orig_run

    with tempfile.TemporaryDirectory() as root:
        print('[2] 端到端（单遍路径；真业务库，2 只裸代码 × 1 个月）')
        rc, out = run_cli(['backtest', '--strategy', SINGLE, '--start', '20260901',
                           '--end', '20260930', '--out-dir', os.path.join(root, 'w_single'),
                           '--report-root', root, '--json'])
        ok('端到端 rc=0（CLI → 管线 → 引擎 → 九件套）', rc == 0, out.strip()[-400:])
        if rc != 0:
            skip('端到端未跑通 —— 跳过后续断言（避免 None==None 的假绿）')
        else:
            d = _env(out).get('data') or {}
            ok('JSON 回报 run_dir / perf / window_perf / funnel / benchmarks',
               all(k in d for k in ('run_dir', 'perf', 'window_perf', 'funnel', 'benchmarks')),
               list(d.keys())[:14])
            ok('缺省五件套记进 cli_defaulted（可审计，不冒充显式传参）',
               sorted(d.get('cli_defaulted') or []) ==
               ['capital', 'converge', 'defer_max', 'fill_mode', 'sell_fill'], d.get('cli_defaulted'))
            ep = d.get('effective_params') or {}
            ok('实生效口径 = 文档五件套',
               ep.get('fill_mode') == 'next_open' and ep.get('sell_fill') == 'close'
               and str(ep.get('defer_max')) == '3' and ep.get('capital') == 100000.0, ep)
            # 🔴 2026-10-08 review L7-04：**产物**也要能回答"哪些走了缺省" ——
            # 修复前 CLI 显式注入五件套 ⇒ pipeline 的 None 判据不成立 ⇒ run.json 的
            # defaults_applied 恒 `[]`（反向声称"没用到缺省"），与 stdout 的 cli_defaulted 矛盾。
            _rj = json.load(open(os.path.join(d['run_dir'], 'run.json'), encoding='utf-8'))
            ok('run.json defaults_applied 非空且与 cli_defaulted 同源',
               sorted(_rj.get('defaults_applied') or []) == sorted(d.get('cli_defaulted') or [])
               and bool(_rj.get('defaults_applied')),
               f"run.json={_rj.get('defaults_applied')} cli={d.get('cli_defaulted')}")
            wp, pf, fn = d.get('window_perf') or {}, d.get('perf') or {}, d.get('funnel') or {}
            ok('window_perf 与 engine 口径分列（obs = 整段 bars 长度）',
               wp.get('engine_scope_days') == pf.get('obs') and wp.get('days') is not None,
               (wp.get('engine_scope_days'), pf.get('obs')))
            ok('窗口收益 == 引擎总收益（稀释只影响年化/夏普，不动收益）',
               wp.get('total_return') is not None
               and abs(wp['total_return'] - pf['total_return']) < 2e-6,   # 引擎 perf 为 6 位舍入
               (wp.get('total_return'), pf.get('total_return')))
            ok('funnel 自洽（物化码 2；成交数 = stats.trades）',
               fn.get('codes_materialized') == 2
               and fn.get('trades') == (d.get('stats') or {}).get('trades'), fn)
            rd = d.get('run_dir')
            files = sorted(os.listdir(rd)) if rd and os.path.isdir(rd) else []
            for name in ('metrics.json', 'run.json', 'report.md', 'trades.json',
                         'equity_curve.csv', 'benchmark_curve.csv', 'decisions_final.parquet'):
                ok(f'产物 {name}', name in files, files)
            m = {}
            if rd and os.path.exists(os.path.join(rd, 'metrics.json')):
                m = json.load(open(os.path.join(rd, 'metrics.json'), encoding='utf-8'))
            ok('metrics.json 三新块齐', all(k in m for k in ('window_perf', 'funnel', 'benchmarks')),
               list(m.keys())[:16])
            # ---- DEF-20261022-08（2026-10-22）：输入并发写探测 ----
            # 无写入时跑一次 ⇒ inputs_dirty=false 且**探测真的做成了**（verified=true）；
            # 修复前产物里没有任何字段能回答"本次 run 的输入在跑动过程中是否变过"。
            _inp = m.get('inputs') or {}
            ok('① metrics.inputs_dirty 存在且为 false（无写入时）',
               m.get('inputs_dirty') is False, m.get('inputs_dirty'))
            ok('① 探测真的执行了（verified=true / probe=ducklake_snapshot），不是"没做也说干净"',
               _inp.get('verified') is True and _inp.get('probe') == 'ducklake_snapshot'
               and isinstance(_inp.get('snapshot_before'), int)
               and _inp.get('snapshot_before') == _inp.get('snapshot_after'), _inp)
            ok('① 输入指纹落盘（bars sha256 + 行数，跨 run 对比前可核对）',
               bool((_inp.get('bars') or {}).get('sha256')) and (_inp.get('bars') or {}).get('rows'),
               _inp.get('bars'))
            ok('① report.md 无写入时**不**出现脏告警（不是无条件打印）',
               '输入在跑动期间被写过' not in open(os.path.join(rd, 'report.md'),
                                                   encoding='utf-8').read(),
               '出现了告警')
            # ② 注入桩：装配窗口内"发生了一次提交" ⇒ dirty=true + 报告顶部告警 + runs list 打标
            _pipe = __import__('strategy.pipeline', fromlist=['x'])
            _orig_probe = _pipe._lake_snapshot
            _calls = {'n': 0}

            def _stub_probe(lake):
                _calls['n'] += 1
                _r = _orig_probe(lake)
                if _r.get('snapshot_id') is not None:
                    _r['snapshot_id'] += (_calls['n'] - 1)      # 第 2 次调用起"多了一次提交"
                return _r

            _pipe._lake_snapshot = _stub_probe
            try:
                rc2, out2 = run_cli(['backtest', '--strategy', SINGLE, '--start', '20260901',
                                     '--end', '20260930',
                                     '--out-dir', os.path.join(root, 'w_dirty'),
                                     '--report-root', root, '--json'])
            finally:
                _pipe._lake_snapshot = _orig_probe
            _d2 = _env(out2).get('data') or {}
            _rd2 = _d2.get('run_dir') or ''
            _m2 = (json.load(open(os.path.join(_rd2, 'metrics.json'), encoding='utf-8'))
                   if _rd2 and os.path.exists(os.path.join(_rd2, 'metrics.json')) else {})
            ok('② 注入桩（窗口内有提交）⇒ inputs_dirty=true（验收②）',
               rc2 == 0 and _m2.get('inputs_dirty') is True, (_m2.get('inputs_dirty'), rc2))
            _rep2 = (open(os.path.join(_rd2, 'report.md'), encoding='utf-8').read()
                     if _rd2 and os.path.exists(os.path.join(_rd2, 'report.md')) else '')
            ok('② report.md 顶部出现脏告警（在绩效表之前）',
               '输入在跑动期间被写过' in _rep2
               and _rep2.index('输入在跑动期间被写过') < _rep2.index('## 绩效摘要'), _rep2[:200])
            _rows2 = __import__('strategy.reports', fromlist=['x']).list_runs(root)
            _hit = [r for r in _rows2 if r.get('inputs_dirty') is True]
            ok('② runs list 给 dirty 的 run 打标（inputs_dirty 进检索记录）',
               bool(_hit) and any(r.get('inputs_dirty') is False for r in _rows2), _rows2[:2])
            _buf2 = io.StringIO()
            with redirect_stdout(_buf2):
                rc3 = cli.main(['runs', 'list', '--root', root])
            ok('② 人读 runs list 打出「⚠输入并发写」标记',
               rc3 == 0 and '⚠输入并发写' in _buf2.getvalue(), _buf2.getvalue()[:200])
            ok('基准口径随 universe_mode 标注（无 in_universe ⇒ 并集口径）',
               '并集' in ((m.get('benchmarks') or {}).get('pool_equal_weight') or {}).get('basis', ''),
               m.get('benchmarks'))
            rep = ''
            if rd and os.path.exists(os.path.join(rd, 'report.md')):
                rep = open(os.path.join(rd, 'report.md'), encoding='utf-8').read()
            ok('report.md 三新章齐（窗口口径 / 基准对照 / 信号漏斗）',
               all(s in rep for s in ('## 窗口口径绩效（本区间）', '## 基准对照（区间累计收益）', '## 信号漏斗')),
               [ln for ln in rep.splitlines() if ln.startswith('## ')])
        rc, out = run_cli(['backtest', '--strategy', SINGLE, '--start', '20260901', '--end', '20260930',
                           '--out-dir', os.path.join(root, 'w_single_h'),
                           '--report-root', os.path.join(root, 'rep_h')])
        ok('人读视图（非 --json）含窗口口径 / 漏斗 / 缺省提示',
           rc == 0 and '窗口口径' in out and '漏斗' in out and '五件套缺省' in out, out.strip()[:240])

        print('[3] manage 两遍路径：管线自建 ind 快照（消灭调用侧 prep_ind）')
        out1 = os.path.join(root, 'w_auto')
        rc, out = run_cli(['backtest', '--strategy', MANAGED, '--start', '20260901',
                           '--end', '20260930', '--out-dir', out1,
                           # 🔴 DEF-20261023-08 ①：**必须**显式给 `--report-root`。
                           # 只传 `--out-dir`（临时）时，产物落盘走 `reports` 的缺省根
                           # = 真产物区 `报告\回测\t_cli_managed\` ⇒ 污染正式交付检索面。
                           # 🔴 `--keep-inputs`（DEF-20261027-04 同族）：本段判据要读
                           # `inputs/ind.day.parquet` 与 `inputs/bars.day.parquet`，
                           # 而成功 run 后 `_prune_run_inputs` 会删 bars/ind/entries
                           # （DEF-20261026-17）⇒ 不开就跑成"文件不存在"的崩溃。
                           '--keep-inputs',
                           '--report-root', os.path.join(root, 'rep_auto'), '--json'])
        ok('manage 策略不给 --ind 也能跑（ind 由管线自建）', rc == 0, out.strip()[-400:])
        if rc != 0:
            skip('[3]/[4] 依赖端到端，已跳过')
        else:
            ind_auto = os.path.join(out1, 'inputs', 'ind.day.parquet')
            ok('自建 ind 快照落盘', os.path.exists(ind_auto), ind_auto)
            d1 = _env(out).get('data') or {}
            rc2, out2 = run_cli(['backtest', '--strategy', MANAGED, '--start', '20260901',
                                 '--end', '20260930', '--out-dir', os.path.join(root, 'w_explicit'),
                                 '--report-root', os.path.join(root, 'rep_explicit'),
                                 '--ind', ind_auto, '--json'])
            ok('显式 --ind 同样 rc=0', rc2 == 0, out2.strip()[-300:])
            d2 = _env(out2).get('data') or {}
            ok('自建 ind 与显式 --ind **逐位一致**（perf 全等且非空）',
               bool(d1.get('perf')) and (d1.get('perf') or {}) == (d2.get('perf') or {}),
               (d1.get('perf'), d2.get('perf')))
            print('[4] materialize_ind_lake 单元（列契约 / 行数守恒）')
            bars = os.path.join(out1, 'inputs', 'bars.day.parquet')
            from strategy.loader import load
            ind2 = materialize_ind_lake(load(MANAGED), bars, os.path.join(root, 'ind_unit'))
            import duckdb
            con = duckdb.connect()
            cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{ind2}')").fetchall()]
            nb = con.execute(f"SELECT count(*) FROM read_parquet('{bars}')").fetchone()[0]
            ni = con.execute(f"SELECT count(*) FROM read_parquet('{ind2}')").fetchone()[0]
            con.close()
            ok('列契约齐（close / ma5 / pct_chg / kdj_j / atr_14）',
               all(c in cols for c in ('close', 'ma5', 'pct_chg', 'kdj_j', 'atr_14')), cols)
            ok('行数守恒（整表 COPY，不截断）', nb == ni, (nb, ni))
            print('[5] 财务类 fin_sql 的环境装配（与 ctx 同源；2026-10-07 修的潜伏缺口）')
            # 初版 materialize_ind_lake 只挂指标库 ⇒ 引用 fin_ttm_ev 的 fin_sql 直接 CatalogException。
            # 判据：**不能是「表不存在」**（表在 = 环境装配生效）；财务事件表水位过期属数据侧、不算本项失败。
            pe = os.path.abspath(os.path.join(HERE, '..', 'examples', 'ashare', 'pe_gap_np_growth2.py'))
            from strategy.loader import load as _load
            try:
                p5 = materialize_ind_lake(_load(pe), bars, os.path.join(root, 'ind_fin'))
                ok('财务类 fin_sql 物化成功（fin_ttm_ev 可见）', os.path.exists(p5), p5)
            except Exception as e:                       # noqa: BLE001
                msg = f'{type(e).__name__}: {e}'
                ok('财务类 fin_sql：至少不是「表不存在」（环境装配已生效）',
                   'does not exist' not in msg, msg[:200])

    with tempfile.TemporaryDirectory() as root2:
        print('[6] 权益反馈轮（sizing_ref：opt-in / 非惰性 / 产物可自证）')
        # 2026-10-11 新增能力：策略声明 CONFIG["sizing_ref"]="equity" 后，管线先跑一轮取
        # **实际权益**、再按实际权益定股数（qty 协议的目标金额口径）。三条判据：
        #   ① 真跑两轮；② **反馈真的改变了 qty**（两轮决策指纹不同）—— 防"注入写进
        #   `strat.params` 副本"这类**惰性注入**（实测踩到：机制跑了、轮次也记了，qty 逐值不变）；
        #   ③ 关闭开关（--sizing-ref-rounds 1）时机制完全不介入。
        SR = os.path.join(HERE, 'fixtures', 't_cli_sizing_ref.py')
        rc, out = run_cli(['backtest', '--strategy', SR, '--start', '20260901', '--end', '20260930',
                           '--out-dir', os.path.join(root2, 'w_sr'),
                           '--report-root', os.path.join(root2, 'rep_sr'),
                           '--sizing-ref-rounds', '2', '--json'])
        ok('声明 sizing_ref 的策略可跑（rc=0）', rc == 0, out.strip()[-300:])
        if rc == 0:
            dsr = _env(out).get('data') or {}
            sr = dsr.get('sizing_ref') or {}
            ok('权益反馈轮跑了两轮', sr.get('rounds') == 2, sr)
            log = sr.get('log') or []
            ok('反馈真的改变了 qty（两轮决策指纹不同）—— 防惰性注入',
               len(log) == 2 and log[0].get('digest') != log[1].get('digest'), log)
            rd = dsr.get('run_dir')
            rj = {}
            if rd:
                with open(os.path.join(rd, 'run.json'), encoding='utf-8') as fh:
                    rj = json.load(fh)
            ok('产物自证用了哪一轮权益（run.json 有 sizing_ref）',
               bool(rj.get('sizing_ref')), list(rj.keys())[:6])
        rc, out = run_cli(['backtest', '--strategy', SR, '--start', '20260901', '--end', '20260930',
                           '--out-dir', os.path.join(root2, 'w_sr1'),
                           '--report-root', os.path.join(root2, 'rep_sr1'),
                           '--sizing-ref-rounds', '1', '--json'])
        ok('--sizing-ref-rounds 1 ⇒ 机制完全不介入（无 sizing_ref，既有 run 逐位不变）',
           rc == 0 and (_env(out).get('data') or {}).get('sizing_ref') is None, out.strip()[-200:])

    with tempfile.TemporaryDirectory() as root3:
        print('[7] 结果归因（diagnose：四步 + 自检）')
        rc, out = run_cli(['diagnose', '--self-test'])
        ok('diagnose --self-test 通过（合成数据给出已知答案）', rc == 0, out.strip()[-160:])
        rc, out = run_cli(['diagnose'])
        ok('缺 --run → rc=2', rc == 2, out.strip()[:120])
        rc, out = run_cli(['diagnose', '--run', os.path.join(root3, 'no_such'), '--json'])
        ok('run 目录不存在 → bad_args（rc=2）', rc == 2, out.strip()[:140])
        wd = os.path.join(root3, 'w_diag')
        rc, out = run_cli(['backtest', '--strategy', SINGLE, '--start', '20260901',
                           '--end', '20260930', '--out-dir', wd,
                           '--report-root', os.path.join(root3, 'rep_diag'), '--json'])
        if rc == 0:
            rd = (_env(out).get('data') or {}).get('run_dir')
            rc2, out2 = run_cli(['diagnose', '--run', rd, '--json'])
            dj = _env(out2).get('data') or {}
            ok('diagnose 在真 run 上可跑（rc=0 + 四段齐）',
               rc2 == 0 and all(k in dj for k in ('holdings', 'residual', 'equity', 'weights')),
               list(dj.keys()))
            rs = dj.get('residual') or {}
            ok('逐日残差口径正确（基准列是累计收益 ⇒ 必须还原成净值；越界值 |resid| < 1）',
               bool(rs.get('days')) and all(abs(x['resid']) < 1.0 for x in (rs.get('top') or [])),
               (rs.get('bench_col'), (rs.get('top') or [])[:2]))
            hh = dj.get('holdings') or {}
            ok('持仓段含 orphan 判据（持仓 vs 信号）与持有期分布',
               'orphan_days' in hh and 'hold_p50' in hh, list(hh.keys())[:8])
            rc3, out3 = run_cli(['diagnose', '--run', rd])
            ok('人读视图含四步标题', rc3 == 0 and '①' in out3 and '②' in out3 and '④' in out3,
               out3.strip()[:120])
        else:
            skip('[7] 依赖端到端回测')

    with tempfile.TemporaryDirectory() as root4:
        print('[8] manage 买入契约（目标权重再平衡：ctx.target_weight/target_value/target_qty）')
        # 2026-10-11 契约 v5：此前 manage **只有卖** ⇒ 目标权重在框架里表达不了。
        # 判据：① 有买入成交（不是只卖不买）；② K 只等权 ⇒ HHI ≈ 1/K、top3 占比高；
        #       ③ 未持有码也能定价（冷码读取，否则 target_value 直接 bad_args）。
        MT = os.path.join(HERE, 'fixtures', 't_manage_target.py')
        # ⚠️ 必须放大本金：3×30% 的目标里 600519 一手就要 13 万，1e5 本金下**整手约束**让它建不了仓
        #    （实测：1e5 只成交 2 只；1e6 三只齐）—— 这是真实的整手约束，不是缺陷。
        rc, out = run_cli(['backtest', '--strategy', MT, '--start', '20260901', '--end', '20260930',
                           '--capital', '1000000',
                           '--out-dir', os.path.join(root4, 'w_mt'),
                           # 下面 `_w(...)` 要读 `w_mt/inputs/bars.day.parquet`（权重段需要 bars）
                           # ⇒ DEF-20261027-04 同族：必须 `--keep-inputs`，否则文件被 pruner 删掉。
                           '--keep-inputs',
                           '--report-root', os.path.join(root4, 'rep_mt'), '--json'])
        ok('目标权重夹具可跑（rc=0）', rc == 0, out.strip()[-300:])
        if rc == 0:
            dmt = _env(out).get('data') or {}
            st = dmt.get('stats') or {}
            ok('产生了买入成交（manage 买入原语生效）', int(st.get('trades') or 0) >= 3, st)
            from strategy.diagnose import weights as _w
            import json as _json
            _rd = dmt.get('run_dir')
            with open(os.path.join(_rd, 'trades.json'), encoding='utf-8') as fh:
                _tr = _json.load(fh)
            # 判据落在**成交金额**上（不依赖持仓重建的价格对齐）：3 只目标各 30% 本金 ⇒
            # 各码累计买入金额应彼此接近（±35%；高价码受整手约束，600519 一手 = 13 万）。
            _val: dict = {}
            for _t in _tr:
                if _t.get('side') == 'buy':
                    _val[_t['ts_code']] = _val.get(_t['ts_code'], 0.0) + _t['qty'] * _t['price']
            ok('三只都被建仓（目标权重覆盖全 universe）', len(_val) == 3, _val)
            if _val:
                _mean = sum(_val.values()) / len(_val)
                _dev = max(abs(v - _mean) / _mean for v in _val.values())
                ok('各码买入金额接近等权（±35%；高价码受整手约束）', _dev <= 0.35,
                   f"金额={ {k: round(v) for k, v in _val.items()} } 最大偏离={_dev:.1%}")
            w = _w(_rd, _tr, os.path.join(root4, 'w_mt', 'inputs', 'bars.day.parquet'))
            ok('diagnose 权重段可用（HHI < 1 ⇒ 非单资产）',
               bool(w) and (w.get('last') or {}).get('hhi', 1.0) < 0.8, w.get('last'))
            # manage 参考态模式（2026-10-11）：目标仓位原语的差额必须对着**当前轮状态**算；
            # 缺省"冻结首轮幻想态"会让差额按幻想持仓算 ⇒ 真实账户买不进（实测现金 78 万/100 万）。
            rc_t, out_t = run_cli(['backtest', '--strategy', MT, '--start', '20260901',
                                   '--end', '20260930', '--capital', '1000000',
                                   '--out-dir', os.path.join(root4, 'w_mt_trial'),
                                   '--report-root', os.path.join(root4, 'rep_mt_t'),
                                   '--json'])
            rc_p, out_p = run_cli(['backtest', '--strategy', MT, '--start', '20260901',
                                   '--end', '20260930', '--capital', '1000000',
                                   '--manage-state-mode', 'prev',
                                   '--out-dir', os.path.join(root4, 'w_mt_prev'),
                                   '--report-root', os.path.join(root4, 'rep_mt_p'),
                                   '--json'])
            st_t = ((_env(out_t).get('data') or {}).get('stats') or {}) if rc_t == 0 else {}
            st_p = ((_env(out_p).get('data') or {}).get('stats') or {}) if rc_p == 0 else {}
            _cash_t = (st_t.get('cash_final') or 0) / max(st_t.get('equity_final') or 1, 1)
            _cash_p = (st_p.get('cash_final') or 0) / max(st_p.get('equity_final') or 1, 1)
            # ⚠️ 本夹具"只调仓一次"⇒ 两种模式部署率相同（都 0.01），**对比判据在这里测不出来**：
            #    幻想态问题只在"反复对着变化的目标调仓"时暴露（实测 ETF 目标权重变体：trial 模式
            #    现金比 0.76 vs prev 0.003）⇒ 语义效果由策略级 A/B 留痕（报告\回测\etf_asset_trend*
            #    与 工作区\优化升级_20261011\），本套件只钉**接线**（两种模式都能跑、非法值拒绝）。
            ok('两种 manage_state_mode 都能跑（接线正确）',
               rc_t == 0 and rc_p == 0 and isinstance(st_p.get('trades'), int),
               f"trial rc={rc_t} prev rc={rc_p} trades={st_p.get('trades')}")
            ok('--manage-state-mode 非法值 → rc=2',
               run_cli(['backtest', '--strategy', MT, '--manage-state-mode', 'x', '--json'])[0] == 2)
            ok('持仓比接近目标（3×30% ⇒ ≥0.5 的资金在仓）',
               bool(w) and (w.get('invested_avg') or 0) >= 0.5, w)
        else:
            print('  [SKIP] [8] 依赖端到端回测')

    with tempfile.TemporaryDirectory() as root5:
        print('[9] 六道闸 checklist（gates：缺闸 / 空实测 / 机械判据都能红）')
        rc, out = run_cli(['gates', '--self-test'])
        ok('gates --self-test 通过（三种台账分类落在已知档）', rc == 0, out.strip()[-140:])
        rc, out = run_cli(['gates'])
        ok('缺 --strategy → rc=2', rc == 2, out.strip()[:100])
        # 夹具策略没有台账/报告区 ⇒ 闸 0~6 全缺行；闸 0 无 pool: 引用 ⇒ 硬性 fail
        rc, out = run_cli(['gates', '--strategy', os.path.join(HERE, 'fixtures', 't_cli_single.py'),
                           '--report-root', os.path.join(root5, 'rep_g'), '--json'])
        j = _env(out).get('data') or {}
        s = j.get('summary') or {}
        # 闸 0 因"无 pool: 引用"被机械判据升为 fail ⇒ 其余 6 闸 missing（状态优先级 fail > missing）
        ok('无台账 ⇒ 6 闸 missing + 闸 0 fail，rc=1',
           rc == 1 and len(s.get('missing') or []) == 6 and s.get('fail') == ['0'], s)
        ok('闸 0 无 pool: 引用 ⇒ fail（裸代码列表 = 手挑）',
           (j.get('gates') or {}).get('0', {}).get('status') == 'fail',
           (j.get('gates') or {}).get('0', {}))
        rc, out = run_cli(['gates', '--strategy',
                           os.path.join(HERE, '..', 'examples', 'ashare', 'etf_asset_trend.py'),
                           '--report-root', os.path.join(root5, 'rep_g2'), '--json'])
        ok('真策略 + 空报告区仍可跑（不炸）', rc in (0, 1) and 'gates' in (_env(out).get('data') or {}),
           rc)

    # ---------------------------------------------------------------- [crypto-env]
    # 🔴 2026-10-16（生产模式验收 P1-2 修 + 开发模式补**能红的回归**）：
    # CLI 的 `--json` envelope 必须带 `crypto` 口径块。
    # 根因不是管线丢了它（`metrics.json` 里一直有），而是 **CLI 没透传**（`res["crypto"]`
    # 没进 envelope 的 data）⇒ 走 CLI 的人拿不到 `funding_mode` / `funding_paid` /
    # `funding_interval_mode` / `liq_fee_source` / `maint_tiers` 这几个**口径守门字段**，
    # 只能去翻磁盘上的 metrics.json —— 而 AGENTS.md 明确要求"跨 run 比年化前先看这三个字段"。
    # 判据三层：① 字段齐；② **与磁盘 metrics.json 的 crypto 段逐位一致**（证明是透传，
    # 不是重算/编造）；③ 覆盖计数落在本 run 的符号上（口径字段不许是空壳）。
    # 反向对照：A 股 run 的 envelope 里 `crypto` 必须是 **None**（它不是恒填的占位物）。
    # 能红：把 cli.py 里 `"crypto": res.get("crypto"),` 一行摘掉 ⇒ 本段全 FAIL
    # （变异证明留痕：工作区\MMR扩覆盖_20261016\_mut_test_run.py）。
    print('[crypto-env] CLI envelope 必须透传加密口径块（2026-10-16 P1-2 回归）')
    # ⚠️ 五个字段**不在同一层**：三个在 `crypto.*` 顶层，两个在 `crypto.costs.*`
    #（本轮首写把五个都当顶层键 ⇒ 假红；档位/费率是引擎 costs 块的子字段）
    _CK_TOP = ('funding_mode', 'funding_paid', 'funding_interval_mode')
    _CK_COSTS = ('liq_fee_source', 'maint_tiers')
    with tempfile.TemporaryDirectory() as _tc:
        rc, out = run_cli(['backtest', '--strategy',
                           os.path.join(HERE, '..', 'examples', 'crypto', 'demo', 'versions', 'crypto_momentum.py'),
                           '--bars', 'crypto:1h', '--start', '20260901', '--end', '20261010',
                           '--out-dir', os.path.join(_tc, 'work'),
                           '--report-root', os.path.join(_tc, 'rep'), '--json'])
        _d = _env(out).get('data') or {}
        _c = _d.get('crypto')
        _costs = (_c or {}).get('costs') or {}
        ok('加密 run 走 CLI rc=0（真跑一次，不是打桩）', rc == 0, out.strip()[-200:])
        ok('envelope.data.crypto 存在且非空', isinstance(_c, dict) and bool(_c), str(_c)[:120])
        _miss = [k for k in _CK_TOP if k not in (_c or {})]
        _miss += [f"costs.{k}" for k in _CK_COSTS if k not in _costs]
        ok('五个口径字段全在 envelope 里（3 个顶层 + 2 个 costs 子字段）', not _miss, f'缺 {_miss}')
        _mt = _costs.get('maint_tiers') or {}
        ok('costs.maint_tiers.mode = per_symbol_progressive（逐符号档位链路真接上）',
           _mt.get('mode') == 'per_symbol_progressive', _mt)
        ok('costs.maint_tiers.symbols_used ≥ 1（本 run 的符号有真实档位，不是空壳）',
           isinstance(_mt.get('symbols_used'), int) and _mt.get('symbols_used', 0) >= 1, _mt)
        ok('costs.liq_fee_source 非空（强平费来源可判读）',
           bool(_costs.get('liq_fee_source')), _costs.get('liq_fee_source'))
        _mp = os.path.join(_d.get('run_dir') or '', 'metrics.json')
        if os.path.exists(_mp):
            with open(_mp, encoding='utf-8') as _f:
                _mj = json.load(_f)
            ok('envelope.crypto **逐位等于** metrics.json 的 crypto 段（透传而非重算）',
               _mj.get('crypto') == _c,
               f'env={str(_c)[:70]}… disk={str(_mj.get("crypto"))[:70]}…')
        else:
            ok('run_dir 下的 metrics.json 存在（产物可定位）', False, _mp)
        # 反向对照：非加密 run 不许凭空长出一个 crypto 段
        rc2, out2 = run_cli(['backtest', '--strategy', SINGLE, '--start', '20260901',
                             '--end', '20260930', '--out-dir', os.path.join(_tc, 'w_a'),
                             '--report-root', os.path.join(_tc, 'rep2'), '--json'])
        ok('反向对照：A 股 run 的 envelope.crypto 为 None（不是恒填占位）',
           rc2 == 0 and (_env(out2).get('data') or {}).get('crypto') is None,
           f'rc={rc2} crypto={(_env(out2).get("data") or {}).get("crypto")}')

    # ---------------------------------------------------------------- [frac 透传]
    # 🔴 缺陷单 DEF-20261016-05（2026-10-16，老板直接指示最高优先）：
    # 策略 `signals()` 输出的**逐笔仓位列 `frac` 在单遍路径被丢弃** ⇒ 标准入口
    # `python -m strategy backtest` 只能表达"每笔仓位相同"，而引擎侧本来就支持
    # `frac`（= **保证金占可用现金比例**；名义 = frac × 现金 × leverage）——
    # 修法 = `runner.run_to_parquet` 与 qty/prio 同构地透传，**缺列时不加列**
    # （既有 run 的 decisions 逐字节不变）。
    # 五条判据（每条都对应一类真实失效）：
    #   F1 逐笔值真的到了产物（修前：列都不存在）
    #   F2 **主判据**：frac=c ≡ `--size-fraction c`（引擎口径：两条都是 `cash × c`）逐位一致
    #      ⇒ 顺手证明"语义没错位"（若把 frac 当名义比例实现，F2 必红）
    #   F3 逐笔**不同**真的生效（bysym 0.04/0.09 vs const 0.05 结果必须不同）
    #   F4 缺列不误伤（none 模式 decisions **没有** frac 列 ⇒ 既有 run 逐字节不变）
    #   F5 真策略现场（crypto_short_vol15m 按波动率定仓：frac 值域 ⊂ (0,1]、去重值多）
    print('[frac] 单遍路径透传逐笔仓位（DEF-20261016-05）')
    import duckdb as _dq
    with tempfile.TemporaryDirectory() as _tf:
        def _frac_run(tag, params):
            rc, out = run_cli(['backtest', '--strategy', FRAC, '--start', '20260901',
                               '--end', '20261010', '--params', json.dumps(params),
                               '--out-dir', os.path.join(_tf, tag, 'w'),
                               '--report-root', os.path.join(_tf, tag, 'rep'), '--json'])
            d = _env(out).get('data') or {}
            rd = d.get('run_dir') or ''
            m = (json.load(open(os.path.join(rd, 'metrics.json'), encoding='utf-8'))
                 if rd and os.path.exists(os.path.join(rd, 'metrics.json')) else {})
            dec = os.path.join(rd, 'decisions_final.parquet')
            cols, st = [], (0, 0, None, None)
            if os.path.exists(dec):
                pq = dec.replace('\\', '/')
                c = _dq.connect()
                cols = [r[0] for r in c.execute(
                    f"DESCRIBE SELECT * FROM read_parquet('{pq}')").fetchall()]
                if 'frac' in cols:
                    st = c.execute(
                        f"SELECT count(frac), count(DISTINCT frac), min(frac), max(frac) "
                        f"FROM read_parquet('{pq}')").fetchone()
                c.close()
            return rc, m, cols, st
        # F1 + F2：常数 frac vs size_fraction（逐位）
        rc1, m1, c1, s1 = _frac_run('frac_const', {'frac_mode': 'const', 'frac_val': 0.05})
        rc2, m2, c2, s2 = _frac_run('frac_none_sf', {'frac_mode': 'none', 'size_fraction': 0.05})
        ok('F1 单遍路径 decisions 含 frac 列且值 = 0.05（只挂开仓行）',
           rc1 == 0 and 'frac' in c1 and s1[0] == 2 and s1[1] == 1 and s1[2] == s1[3] == 0.05,
           f'rc={rc1} cols={c1} frac={s1}')
        _keys = [('perf', 'total_return'), ('perf', 'sharpe'), ('perf', 'max_drawdown'),
                 ('stats', 'trades'), ('stats', 'rejects'), ('stats', 'equity_final'),
                 ('stats', 'cash_final'), ('stats', 'total_fees')]
        _diff = [(k, (m1.get(a) or {}).get(k), (m2.get(a) or {}).get(k)) for a, k in _keys
                 if (m1.get(a) or {}).get(k) != (m2.get(a) or {}).get(k)]
        ok('F2 🔴 frac=0.05 与 size_fraction=0.05 逐位一致（frac 的语义没被实现成"名义比例"）',
           rc1 == 0 and rc2 == 0 and not _diff, f'差异={_diff}')
        ok('F4 缺列不误伤：none 模式 decisions **没有** frac 列（既有 run 逐字节不变的前提）',
           rc2 == 0 and 'frac' not in c2, f'cols={c2}')
        # F3：逐笔不同真的生效
        rc3, m3, c3, s3 = _frac_run('frac_bysym', {'frac_mode': 'bysym'})
        ok('F3 逐笔不同真的生效：bysym(0.04/0.09) 的产物 frac 去重 2 值、绩效与 const 不同',
           rc3 == 0 and s3[1] == 2 and s3[2] == 0.04 and s3[3] == 0.09
           and (m3.get('perf') or {}).get('total_return') != (m1.get('perf') or {}).get('total_return'),
           f'frac={s3}｜bysym={ (m3.get("perf") or {}).get("total_return") }｜'
           f'const={(m1.get("perf") or {}).get("total_return")}')
        # F5：真策略（缺陷现场）
        rc5, out5 = run_cli(['backtest', '--strategy', SHORT_VOL, '--bars', 'crypto:15m',
                             '--start', '20260401', '--end', '20260630',
                             '--out-dir', os.path.join(_tf, 'vol_w'),
                             '--report-root', os.path.join(_tf, 'vol_rep'), '--json'])
        d5 = _env(out5).get('data') or {}
        rd5 = d5.get('run_dir') or ''
        dec5 = os.path.join(rd5, 'decisions_final.parquet')
        cols5, st5, open5 = [], (0, 0, None, None), 0
        if rc5 == 0 and os.path.exists(dec5):
            pq5 = dec5.replace('\\', '/')
            c = _dq.connect()
            cols5 = [r[0] for r in c.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{pq5}')").fetchall()]
            if 'frac' in cols5:
                st5 = c.execute(
                    f"SELECT count(frac), count(DISTINCT frac), min(frac), max(frac) "
                    f"FROM read_parquet('{pq5}')").fetchone()
                open5 = c.execute(
                    f"SELECT count(*) FROM read_parquet('{pq5}') "
                    f"WHERE frac IS NOT NULL AND note <> 'sig:open'").fetchone()[0]
            c.close()
        ok('F5 真策略 crypto_short_vol15m：frac 列在、只挂开仓行、⊂(0,1]、逐笔值多（>50 种）',
           rc5 == 0 and 'frac' in cols5 and open5 == 0
           and st5[0] > 100 and st5[1] > 50 and st5[2] is not None and 0 < st5[2] <= st5[3] <= 1.0,
           f'rc={rc5} cols={cols5} frac={st5} 非开仓行带 frac={open5}')
        # F6：**显式 frac=0 ⇒ 不开仓 + 计数**（2026-10-16 老板口径，加密引擎侧实现）
        #   判据两条：① 不开仓（trades=0、权益=初始现金）；② **必须计数**（`stats.frac_zero_n`=2）
        #   —— 后半条才是要害：否则"策略算错给出 0"会静默变成"没信号"。
        rc6, m6, c6, s6 = _frac_run('frac_zero', {'frac_mode': 'const', 'frac_val': 0.0})
        st6 = m6.get('stats') or {}
        ok('F6 🔴 显式 frac=0 ⇒ 不开仓且**计数可见**（trades=0 / frac_zero_n=2 / equity=初始）',
           rc6 == 0 and 'frac' in c6 and st6.get('trades') == 0
           and st6.get('frac_zero_n') == 2 and st6.get('equity_final') == 100000.0,
           f'rc={rc6} stats={ {k: st6.get(k) for k in ("trades", "frac_zero_n", "rejects", "equity_final")} }')
        # F6b：被跳过的那两条开仓，其**配对平仓腿**（reduce_only、空仓）仍照常拒 —— 说明"跳过的只是开仓"
        ok('F6b 配对的 reduce_only 平仓腿仍照常拒（rejects=2，不是 0 —— 跳过的只是开仓）',
           rc6 == 0 and st6.get('rejects') == 2,
           f'rejects={st6.get("rejects")}')
        # F7：**越界（>1）仍 fail-closed 进 rejects**（口径未放宽 —— 与 F6 配对才说明"改的是 0，不是校验"）
        #   4 = 2 条 frac 非法（开仓腿）+ 2 条 reduce_only 空仓（配对平仓腿）
        rc7, m7, c7, s7 = _frac_run('frac_bad', {'frac_mode': 'const', 'frac_val': 1.5})
        st7 = m7.get('stats') or {}
        ok('F7 越界 frac=1.5 仍逐条拒（rejects=4=2 非法+2 配对腿 / frac_zero_n=0 / trades=0）—— 口径未放宽',
           rc7 == 0 and st7.get('rejects') == 4 and st7.get('frac_zero_n') == 0
           and st7.get('trades') == 0,
           f'rc={rc7} stats={ {k: st7.get(k) for k in ("trades", "rejects", "frac_zero_n")} }')

    # ---------------------------------------------------------- [frac-merge 两遍路径]
    # 🔴 缺陷单 DEF-20261016-07（2026-10-16，生产模式出单 / 开发模式修）：
    #    `runner.run_to_parquet` 已透传 `frac` 到 **entries**（= DEF-20261016-05 修的那层），
    #    但 `managed.merge()`（entries + manage 决策 → `decisions_final`）**无条件
    #    `df["frac"] = pd.NA`** ⇒ 只要策略带 `manage` 就走两遍路径、逐笔仓位在合并时被
    #    **静默抹平**，引擎退回全局 `size_fraction`（每笔相同）。
    #    ⚠️ 与本段的 [frac] 段（单遍路径）**互补**：那条路上 runner 直接落盘、不经过 merge。
    #    五条判据（每条对应一类真实失效）：
    #      G1 逐笔值真的到了两遍路径的产物（修前：**列在、值全 NULL** —— 比缺列更隐蔽）
    #      G2 **主判据**：与 entries 的 frac **IEEE-754 位级**一致（不是"抽样看几个"）
    #      G3 **语义没错位**：frac=c ≡ `--size-fraction c` 逐位（两遍路径同样成立）
    #      G4 缺列不误伤：none 模式 frac 列**全空**且绩效 = size_fraction 口径（与 G3 不同）
    #      G5 逐笔**不同**真的生效（bysym 0.04/0.09 vs const 0.05 结果必须不同）
    print('[frac-merge] 两遍路径（有 manage）透传逐笔仓位（DEF-20261016-07）')
    import duckdb as _dq2

    def _bit_diff(dec_pq, ent_pq) -> tuple:
        """entries(去掉 hold 行) 与 decisions_final 按 (码,时刻,action,note) 对齐后比 float64 位。

        ⚠️ 单边缺 frac 列（`frac_mode="none"`：runner 的"缺列不加列"）⇒ 返回 None（不适用，
        该形态由 G4 判）—— 别在这里把"缺列"与"值不等"混成一件事。
        """
        import numpy as np
        c = _dq2.connect()

        def _cols(p):
            return [r[0] for r in c.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{p}')").fetchall()]

        ep, dp = ent_pq.replace('\\', '/'), dec_pq.replace('\\', '/')
        if 'frac' not in _cols(ep) or 'frac' not in _cols(dp):
            c.close()
            return None
        sql = ("SELECT ts_code, CAST(time AS VARCHAR) AS t, action, note, frac "
               "FROM read_parquet('{}') {} ORDER BY ts_code, t, action, note")
        a = c.execute(sql.format(ep, "WHERE action <> 'hold'")).fetchdf()
        b = c.execute(sql.format(dp, "")).fetchdf()
        c.close()
        if len(a) != len(b):
            return (-1, len(a), len(b))
        ka = (a['ts_code'] + '|' + a['t'] + '|' + a['action'] + '|' + a['note'].astype(str)).tolist()
        kb = (b['ts_code'] + '|' + b['t'] + '|' + b['action'] + '|' + b['note'].astype(str)).tolist()
        if ka != kb:
            return (-2, len(a), len(b))
        fa = a['frac'].to_numpy(dtype='float64', na_value=np.nan)
        fb = b['frac'].to_numpy(dtype='float64', na_value=np.nan)
        both_nan = np.isnan(fa) & np.isnan(fb)
        bad = int(((fa.view(np.uint64) != fb.view(np.uint64)) & ~both_nan).sum())
        return (bad, len(fa), len(fb))

    with tempfile.TemporaryDirectory() as _tf2:
        def _fm_run(tag, params):
            rc, out = run_cli(['backtest', '--strategy', FRAC_MANAGED, '--start', '20260901',
                               '--end', '20261010', '--params', json.dumps(params),
                               '--out-dir', os.path.join(_tf2, tag, 'w'),
                               # G2 要读 `entries.parquet`（与 decisions_final 的 frac 逐位比）
                               # ⇒ DEF-20261027-04 同族：必须 `--keep-inputs`。
                               '--keep-inputs',
                               '--report-root', os.path.join(_tf2, tag, 'rep'), '--json'])
            d = _env(out).get('data') or {}
            rd = d.get('run_dir') or ''
            m = (json.load(open(os.path.join(rd, 'metrics.json'), encoding='utf-8'))
                 if rd and os.path.exists(os.path.join(rd, 'metrics.json')) else {})
            dec = os.path.join(rd, 'decisions_final.parquet')
            ent = os.path.join(d.get('out_dir') or '', 'entries.parquet')
            cols, st = [], (0, 0, None, None)
            if os.path.exists(dec):
                pq = dec.replace('\\', '/')
                c = _dq2.connect()
                cols = [r[0] for r in c.execute(
                    f"DESCRIBE SELECT * FROM read_parquet('{pq}')").fetchall()]
                if 'frac' in cols:
                    st = c.execute(
                        f"SELECT count(frac), count(DISTINCT frac), min(frac), max(frac) "
                        f"FROM read_parquet('{pq}')").fetchone()
                c.close()
            bits = _bit_diff(dec, ent) if (os.path.exists(dec) and os.path.exists(ent)) else None
            import hashlib as _hl
            dec_sha = (_hl.sha256(open(dec, 'rb').read()).hexdigest()
                       if os.path.exists(dec) else None)
            return rc, m, cols, st, bits, dec_sha

        # G1 + G2：常数 frac 的两遍路径产物
        rc1, m1, c1, s1, b1, d1 = _fm_run('fm_const', {'frac_mode': 'const', 'frac_val': 0.05})
        ok('G1 🔴 两遍路径（有 manage）decisions_final 含 frac 列且**非全 NULL**'
           '（修前：列在、值全 NULL）',
           rc1 == 0 and 'frac' in c1 and s1[0] == 2 and s1[1] == 1 and s1[2] == s1[3] == 0.05,
           f'rc={rc1} cols={c1} frac={s1}')
        ok('G2 🔴 与 entries 的 frac **逐位一致**（IEEE-754 位级，0 行不等）',
           b1 is not None and b1[0] == 0, f'bits={b1}')
        # G3：语义等价（frac=c ≡ --size-fraction c）—— 两遍路径同样成立
        rc2, m2, c2, s2, b2, d2 = _fm_run('fm_none_sf',
                                           {'frac_mode': 'none', 'size_fraction': 0.05})
        _keys2 = [('perf', 'total_return'), ('perf', 'sharpe'), ('perf', 'max_drawdown'),
                  ('stats', 'trades'), ('stats', 'rejects'), ('stats', 'equity_final'),
                  ('stats', 'cash_final'), ('stats', 'total_fees')]
        _diff2 = [(k, (m1.get(a) or {}).get(k), (m2.get(a) or {}).get(k)) for a, k in _keys2
                  if (m1.get(a) or {}).get(k) != (m2.get(a) or {}).get(k)]
        ok('G3 🔴 两遍路径 frac=0.05 与 size_fraction=0.05 **逐位一致**（语义没被实现成"名义比例"）',
           rc1 == 0 and rc2 == 0 and not _diff2, f'差异={_diff2}')
        # G4：缺列不误伤（两遍路径的 merge 恒输出该列 ⇒ 断言"**值全空**、不凭空填值"）
        #   ⚠️ 与 G3 配对才说明问题：G3 证明"值来了就生效"，G4 证明"没值就不编"
        #   （若把修复做成"给所有策略恒填一列"—— 缺陷单 §5 明令禁止的形态 —— G4 会红：
        #    那种实现下 none 模式的 frac 不会是 0 个值。）
        ok('G4 缺列不误伤：none 模式 frac 列**全空**（0 个值）且文件与 const 版不同'
           '（不是"恒填 NULL 的占位列"、也不是"大家一样"）',
           rc2 == 0 and 'frac' in c2 and s2[0] == 0 and s2[1] == 0 and d2 != d1,
           f'cols={c2} frac={s2} sha_none={str(d2)[:16]} sha_const={str(d1)[:16]}')
        # G5：逐笔不同真的生效
        rc3, m3, c3, s3, b3, d3 = _fm_run('fm_bysym', {'frac_mode': 'bysym'})
        ok('G5 逐笔不同真的生效：bysym(0.04/0.09) 的产物 frac 去重 2 值、绩效与 const 不同',
           rc3 == 0 and s3[1] == 2 and s3[2] == 0.04 and s3[3] == 0.09
           and (m3.get('perf') or {}).get('total_return') != (m1.get('perf') or {}).get('total_return'),
           f'frac={s3}｜bysym={(m3.get("perf") or {}).get("total_return")}｜'
           f'const={(m1.get("perf") or {}).get("total_return")}｜bits={b3}')

    # ---- DEF-20261023-08 ①：本套件跑完，正式产物区**一个目录都不许多** ----
    _prod_after = _prod_dirs()
    _runs_after = _runs_dirs()
    _added = sorted(_prod_after - _prod_before)
    ok('🔴 产物区未被污染：跑完 `报告\\回测` **递归目录集**不变'
       '（负例：去掉任一处 --report-root ⇒ 这里必红）',
       not _added, f'新增 {len(_added)} 个目录：{_added[:6]}'
                   f'（产物区 {PROD_ROOT}）')

    # 🔴 第二处：**中间件区**也要守（2026-10-28）。`报告\回测` 是正式产物区，
    #    `工作区\回测\runs` 是 run 中间件区 —— 后者的膨胀把门禁「磁盘水位」顶红过
    #    （692 > 600 个目录，其中 53 个是本套件留下的 0 字节夹具）。
    #    负例：把 `ADATA_RUNS_ROOT` 那行删掉 ⇒ 这里必红。
    _radd = sorted(_runs_after - _runs_before)
    ok('🔴 中间件区未被污染：跑完 `工作区\回测\runs` 一级目录集不变'
       '（负例：删掉 ADATA_RUNS_ROOT 改道 ⇒ 这里必红）',
       not _radd, f'新增 {len(_radd)} 个目录：{_radd[:6]}（中间件区 {RUNS_ROOT}）')

    print(f'\n结果：PASS={PASS} FAIL={FAIL} SKIP={SKIP}')
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
