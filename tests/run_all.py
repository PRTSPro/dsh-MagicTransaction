# -*- coding: utf-8 -*-
r"""策略层测试总入口（2026-10-01 新增，全项目 review 发现）。

**问题**：`run_tests.py`（技能与文档里被当作"策略层测试=26 例"的入口）只跑自身定义的用例，
**完全不覆盖** `test_manage.py` / `test_universe.py` / `test_loop.py` / `test_reports.py` ——
实测这四个文件另有 119 例（31+51+15+22），其中 `test_manage.py` 长期存在 1 个 FAIL
（拒单剪枝时间键与 merge 判据分裂 → pruned 静默为 0）无人知晓。

**用法**：`python tests\run_all.py [--only manage,universe] [--full]`
退出码：0 全过 / 1 有失败（可直接作门禁）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

# 🔴 **stdout/stderr 强制 UTF-8**（2026-10-02 交付评估）：本文件汇总行打印 `✓`/`✗`，
# 而 Windows 管道/重定向下 Python 默认 stdout 是 **GBK** ⇒ `UnicodeEncodeError`
# （实测 rc=1 + traceback，而各套件其实全绿）⇒ 门禁的"策略层测试"域**假红**。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable

# (键, 文件名, 说明)
SUITES = [
    ("core", "run_tests.py", "阶段 2 验收：防前视/性能/契约"),
    ("manage", "test_manage.py", "manage 契约与两遍管线"),
    ("universe", "test_universe.py", "universe 解析/池/逐日成分"),
    ("loop", "test_loop.py", "研发循环状态机"),
    ("reports", "test_reports.py", "回测产物 9 件套/复现"),
    ("crypto", "test_crypto.py", "加密域：源判定/universe/装配口径/市场路由/两域守卫"),
    # 2026-10-13 期货域接线轮：把当轮手工验过的三件事转成**永久钉子** ——
    # 市场路由（年化 244 而非加密的 365）、`trading_day` 必须 8 位 YYYYMMDD、
    # 真实合约的 `in_universe` 覆盖守卫（`fut_main` 只有单日快照 ⇒ 覆盖不到就静默全错）。
    ("fut", "test_fut.py", "期货域：源判定/universe/域目录/装配口径/三道守卫/引擎路由"),
    ("crypto_xcheck", "test_crypto_xcheck.py",
     "加密收益路径跨实现对拍（returns_oracle ↔ 引擎；无成本口径）"),
    ("crypto_manage", "test_crypto_manage.py",
     "加密 manage(ctx) 两遍路径（managed_crypto：列契约/方向语义/target 反手/端到端）"),
    # 2026-10-03 全项目 review §8「结构性」第 11 条：A 股 engine.rs ↔ returns_oracle 的
    # 跨实现差分从**一次性脚本**（工作区\回测复权口径_20260929\_oracle_duel.py）转正。
    # 加密域靠同一形态的网抓出 4 个真 bug，而 A 股此前只有自证式单测。
    ("ashare_xcheck", "test_ashare_xcheck.py",
     "A 股跨实现差分（撮合引擎 ↔ 收益率路径 oracle；单标的买入持有，逐点 1e-9）"),
    # 2026-10-07：把「跑一次回测」从"写脚本"变成"一条 CLI 命令"的那一轮 —— 门面/端到端/自建 ind 快照。
    ("backtest", "test_backtest_cli.py",
     "回测 CLI（参数校验/退出码/envelope/人读）+ 端到端九件套 + manage 自建 ind 快照逐位一致"),
    # 2026-10-10：ETF 域接入策略层（bars="etf" + etf_ind.sql + etf_rotation 策略）——
    # 源判定 / 双视图列契约 / raw x adj_factor 自洽 / ind 快照列齐（含沪深300 MA30 闸门列）。
    ("etf_source", "test_etf_source.py",
     "ETF 数据源（bars=etf：列契约/口径自洽/ind 快照/gate_ok）"),
    # 2026-10-10（B1）：策略层 fin_sql 与因子系统 zoo DSL 的**口径对拍** ——
    # 同一因子两套实现必须排序等价；数值差异（zscore）显式验等式，防止跨系统串口径。
    ("etf_factor_parity", "test_etf_factor_parity.py",
     "B1 口径对拍：策略层 fin_sql ↔ zoo DSL（排序等价 + zscore 等式）"),
    # 2026-10-11：移植 CHESHI（D:CHESHI）bt/ 工具箱的后处理验证集 verify ——
    # 指标口径（Sortino/Calmar/Sterling/盈亏比）/ FIFO 逐笔配对 / 显著性（含退化零分布守门）/
    # 换手容量；含与引擎 perf 的真实 run 对账（总收益、最大回撤逐位一致）。
    ("verify", "test_verify.py",
     "后处理验证集（verify：指标/配对/显著性/换手 + CLI 契约 + 真实 run 对账）"),
    # 2026-10-12：参数寻优（sweep）—— 网格→平坦区稳健推荐→OOS 只验证。
    # 编排用**打桩管线**（不跑真回测），平坦区含「负指标恒为单点」的原版 bug 回归。
    # 2026-10-12：A 股成本开关（此前费率写死 ⇒ 成本敏感性只能事后摊派估算）。
    # 钉「不传=逐位不变」/ 单变量可算 / 零成本 ≡ 无摩擦 oracle / 异域 fail-closed。
    ("ashare_costs", "test_ashare_costs.py",
     "A 股成本开关（佣金/印花/滑点覆盖 + 零成本对拍 + 异域拒跑）"),
    # 2026-10-12：成本压力测试（真引擎重放；与 verify 的"只读不重跑"两条纪律）。
    ("stress", "test_stress.py",
     "成本压力测试（run 元数据/场景表/编排/判读/产物/CLI 契约）"),
    ("sweep", "test_sweep.py",
     "参数寻优（spec 校验/网格/平坦区符号回归/类别与布尔/编排/OOS 只验证/CLI 契约）"),
    # 2026-10-15：D7 DuckDB 溢写堆积（上一会话实测一次回测在 apps\.tmp 堆 47.5GB）。
    # 判据：策略执行连接必须显式设 temp_directory/memory_limit/threads（与 sources.py 六处同口径）、
    # 溢写必须落在**指定目录**（真的触发一次溢写再看）、仓库内 apps\.tmp 新增 = 0。
    ("spill", "test_d7_spill.py",
     "D7 溢写（策略连接资源三项 + 溢写落点 + apps\\.tmp 零新增 + fail-closed 负例）"),
]


def main() -> int:
    argv = sys.argv[1:]
    only = None
    if "--only" in argv:
        i = argv.index("--only")
        only = {s.strip() for s in (argv[i + 1] if i + 1 < len(argv) else "").split(",") if s.strip()}
    extra = [a for a in argv if a == "--full"]

    picked = [s for s in SUITES if only is None or s[0] in only]
    if not picked:
        print(f"--only 未匹配任何套件；可选：{', '.join(s[0] for s in SUITES)}")
        return 2

    rows, failed = [], []
    for key, fn, desc in picked:
        path = os.path.join(HERE, fn)
        t0 = time.time()
        r = subprocess.run([PY, path] + extra, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=HERE,
                           # 子套件也钉 UTF-8：它们同样打印 `✓`/`⚠`（同上，防 GBK 假红）
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        el = time.time() - t0
        out = (r.stdout or "") + (r.stderr or "")
        tail = [ln.strip() for ln in out.splitlines()
                if ("结果" in ln or "合计" in ln) and ln.strip()][-1:] or ["（无汇总行）"]
        rows.append((key, r.returncode, el, tail[0]))
        if r.returncode != 0:
            failed.append((key, fn, out))

    print("=" * 78)
    print(f"{'套件':<10} {'退出码':<6} {'耗时':<8} 汇总")
    print("-" * 78)
    for key, rc, el, tail in rows:
        flag = "✓" if rc == 0 else "✗"
        print(f"{key:<10} {flag} {rc:<4} {el:>6.1f}s  {tail}")
    print("=" * 78)

    if failed:
        print(f"\n失败套件 {len(failed)} 个 —— 下面是各自的输出尾部：")
        for key, fn, out in failed:
            print(f"\n--- {key} ({fn}) ---")
            print("\n".join(out.splitlines()[-25:]))
        return 1
    print("全部套件通过 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
