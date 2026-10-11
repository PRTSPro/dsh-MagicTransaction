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

sys.path.insert(0, "E:/A-data/apps")

from strategy import cli  # noqa: E402
from strategy.sources import materialize_ind_lake  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SINGLE = os.path.join(HERE, "fixtures", "t_cli_single.py")
MANAGED = os.path.join(HERE, "fixtures", "t_cli_managed.py")

PASS = FAIL = 0


def ok(desc: str, cond: bool, detail: object = '') -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'  [PASS] {desc}')
    else:
        FAIL += 1
        print(f'  [FAIL] {desc}  {detail}')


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
                      ('--capital 0', '非正 --capital'), ('--converge 0', '非法 --converge')):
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
            print('  [SKIP] 端到端未跑通 —— 跳过后续断言（避免 None==None 的假绿）')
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
                           '--end', '20260930', '--out-dir', out1, '--json'])
        ok('manage 策略不给 --ind 也能跑（ind 由管线自建）', rc == 0, out.strip()[-400:])
        if rc != 0:
            print('  [SKIP] [3]/[4] 依赖端到端，已跳过')
        else:
            ind_auto = os.path.join(out1, 'inputs', 'ind.day.parquet')
            ok('自建 ind 快照落盘', os.path.exists(ind_auto), ind_auto)
            d1 = _env(out).get('data') or {}
            rc2, out2 = run_cli(['backtest', '--strategy', MANAGED, '--start', '20260901',
                                 '--end', '20260930', '--out-dir', os.path.join(root, 'w_explicit'),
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
            print('  [SKIP] [7] 依赖端到端回测')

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

    print(f'\n结果：PASS={PASS} FAIL={FAIL}')
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
