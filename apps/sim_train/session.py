"""训练会话引擎：时钟推进、下单、结算、反复重练、JSON 持久化

交易约束（v0.2，见 rules.py）：零成交（停牌）不可成交、涨停封板买不到、跌停封板卖不出；
默认开启，可在 new 时用 --ignore-suspension / --ignore-price-limit 关闭。
结算终态：finish 后本尝试锁定（next/buy/sell 拒绝），replay 重练解锁。
一致性（v0.5.0 加固）：每次落盘 rev +1；save() 做 CAS —— 盘上 rev 与本次加载基线不一致
即拒绝写入（别的通道先改了这份会话），写入走 .tmp + os.replace 原子替换；
读/写的瞬间用 locking 的文件锁串行化，杜绝「同时保存互相覆盖」。
异常均为 errors.SimError 子类（同时是 ValueError），带稳定 code 供 --json 分流。
"""
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import errors, locking, market
from .config import CURRENT_FILE, DEFAULT_FEES, DEFAULT_RULES, FREQ_SRC, SESSION_DIR
from .market import MarketData, iso_time, norm_time
from .portfolio import Portfolio
from .rules import LIMIT_TOL, bar_flags, block_reason, limit_pct


@dataclass
class SimConfig:
    code: str
    freq: str
    start: str
    end: str
    capital: float
    fees: dict = field(default_factory=lambda: dict(DEFAULT_FEES))
    rules: dict = field(default_factory=lambda: dict(DEFAULT_RULES))
    note: str = ""

    def to_dict(self):
        return asdict(self)


def _iso(v):
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def _iso_date(v):
    """YYYYMMDD / YYYY-MM-DD / date 统一为 YYYY-MM-DD"""
    if isinstance(v, (date, datetime)):
        return v.isoformat()[:10]
    s = str(v).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def _safe(name):
    for ch in '\\/:*?"<>| ':
        name = name.replace(ch, "_")
    return name


class Session:
    # Web 控制台进程置 True：行情连接走 market.shared()（只开一次），close() 不再真关连接
    shared_market = False

    def __init__(self, name, cfg: SimConfig, state: dict, base_rev=None):
        self.name = name
        self.cfg = cfg
        self.state = state
        self._md = None
        self._portfolio = None
        # 一致性基线：加载时的盘上版本，save() 据此做 CAS；"new" = 新建，不做基线校验
        self._base_rev = base_rev

    # ---------- 一致性（rev / CAS） ----------
    @property
    def rev(self):
        """会话内容版本号：每次落盘 +1（老会话无 rev 字段时按 0 计）"""
        return int(self.state.get("rev") or 0)

    @staticmethod
    def path_of(name):
        return SESSION_DIR / f"{_safe(name)}.json"

    @staticmethod
    def _disk_rev(path):
        """盘上现状（锁内调用）：是否存在 + rev"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"exists": False, "rev": 0}
        except (OSError, ValueError):
            raise errors.ConflictError(f"会话文件不可读（可能正被写入）：{path}")
        return {"exists": True, "rev": int((data.get("state") or {}).get("rev") or 0)}

    def check_rev(self, expected):
        """前置版本校验：expected 为 None / "" 时跳过

        这不提供保证，只让冲突**早一点**被发现（真正保证在 save() 的 CAS）。
        """
        if expected is None or str(expected) == "":
            return
        try:
            want = int(expected)
        except (TypeError, ValueError):
            raise errors.BadArgsError(f"rev 必须是整数：{expected!r}")
        if want != self.rev:
            raise errors.ConflictError(
                f"会话 {self.name} 已被其他通道修改（你基于 rev {want}，当前 rev {self.rev}）："
                f"请刷新后重试")

    # ---------- 构造/加载/保存 ----------
    @classmethod
    def create(cls, name, cfg: SimConfig):
        if cfg.freq not in FREQ_SRC:
            raise errors.BadArgsError(f"未知频率 {cfg.freq}（可用: {sorted(FREQ_SRC)}）")
        cfg.start, cfg.end = _iso_date(cfg.start), _iso_date(cfg.end)
        if cfg.start > cfg.end:
            raise errors.BadArgsError(f"起始日 {cfg.start} 晚于结束日 {cfg.end}")
        if cls.path_of(name).exists():
            raise errors.BadArgsError(f"会话 {name} 已存在：新建会覆盖旧会话，先 rm {name} -y 或换名")
        if cls.path_of(name).exists():
            raise errors.BadArgsError(f"会话 {name} 已存在：新建会覆盖旧会话，先 rm {name} -y 或换名")
        md = MarketData()
        try:
            n = md.count(cfg.code, cfg.freq, asof=norm_time(cfg.end, cls._tcol(cfg.freq)),
                         start=norm_time(cfg.start, cls._tcol(cfg.freq)))
        finally:
            md.close()
        if n == 0:
            raise errors.BadArgsError(f"{cfg.code} 在 {cfg.start}~{cfg.end} 无 {cfg.freq} 数据")
        state = {"attempt": 1, "clock": None, "revealed": 0,
                 "first_close": None, "last_close": None,
                 "equity_curve": [], "history": [], "finished": False,
                 "rev": 1,
                 "created_at": datetime.now().isoformat(timespec="seconds")}
        s = cls(name, cfg, state, base_rev="new")
        s.save()
        s.set_current()
        return s

    @classmethod
    def load(cls, name):
        path = cls.path_of(name)
        with locking.exclusive("sessions"):
            if not path.exists():
                raise FileNotFoundError(f"会话不存在: {name}（用 list 查看）")
            data = json.loads(path.read_text(encoding="utf-8"))
        state = data["state"]
        return cls(name, SimConfig(**data["config"]), state,
                   base_rev=int(state.get("rev") or 0))

    @classmethod
    def delete(cls, name):
        """删除会话文件；若删的是当前会话则一并清空 current"""
        path = cls.path_of(name)
        with locking.exclusive("sessions"):
            if not path.exists():
                raise FileNotFoundError(f"会话不存在: {name}（用 list 查看）")
            path.unlink()
            if cls.current_name() == name:
                CURRENT_FILE.unlink(missing_ok=True)
        return path

    def save(self):
        """落盘 = 一次内容变更（rev +1）；CAS 失败即拒绝覆盖别人的改动"""
        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        path = self.path_of(self.name)
        with locking.exclusive("sessions"):
            disk = self._disk_rev(path)
            if self._base_rev == "new":
                if disk["exists"]:                 # 新建=覆盖旧会话 → 拒绝（不破坏 CAS 承诺）
                    raise errors.ConflictError(
                        f"会话 {self.name} 已存在：新建被拒（不会覆盖旧会话，先 rm -y 或换名）")
                self.state["rev"] = 1
            else:
                if not disk["exists"]:
                    raise errors.ConflictError(
                        f"会话 {self.name} 已被删除（本次操作未写盘）")
                if int(disk["rev"]) != int(self._base_rev or 0):
                    raise errors.ConflictError(
                        f"会话 {self.name} 已被其他通道修改（基线 rev {self._base_rev or 0}，"
                        f"盘上 rev {disk['rev']}）：本次操作未写盘，请刷新后重试")
                self.state["rev"] = max(int(disk["rev"]), self.rev) + 1
            data = {"name": self.name, "config": self.cfg.to_dict(), "state": self.state,
                    "updated_at": datetime.now().isoformat(timespec="seconds")}
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, path)
            self._base_rev = self.rev
        return self.rev

    def set_current(self):
        CURRENT_FILE.parent.mkdir(parents=True, exist_ok=True)
        with locking.exclusive("sessions"):
            CURRENT_FILE.write_text(self.name, encoding="utf-8")

    @staticmethod
    def current_name():
        if CURRENT_FILE.exists():
            return CURRENT_FILE.read_text(encoding="utf-8").strip() or None
        return None

    @staticmethod
    def list_sessions():
        """会话名列表

        用 os.listdir 而**不用** Path.glob —— 2026-09-22 实测：Web 控制台多线程轮询下，
        glob/os.scandir 路径出现过原生访问冲突（0xC0000005，faulthandler 栈顶即 glob.select_wildcard）。
        listdir 是单次系统调用，且不产生迭代器对象。
        """
        try:
            names = os.listdir(SESSION_DIR)
        except OSError:
            return []
        return sorted(n[:-5] for n in names if n.endswith(".json"))

    @staticmethod
    def _tcol(freq):
        return FREQ_SRC[freq][2]

    def close(self):
        if self._md is not None and not type(self).shared_market:
            self._md.close()
        self._md = None

    # ---------- 运行时 ----------
    @property
    def md(self):
        if self._md is None:
            self._md = market.shared() if type(self).shared_market else MarketData()
        return self._md

    @property
    def code_name(self):
        """标的简称（stock_universe；market.info 内部有缓存，表缺失时回空串）

        2026-09-22 用户反馈：界面不要只给代码，要带名字。
        """
        try:
            return self.md.info(self.cfg.code).get("name") or ""
        except Exception:
            return ""

    @property
    def finished(self):
        """本尝试是否已结算（老会话无 finished 字段时按 history 推断）"""
        if "finished" in self.state:
            return bool(self.state["finished"])
        hist = self.state.get("history") or []
        return bool(hist and hist[-1].get("attempt") == self.state["attempt"])

    def _require_active(self):
        if self.finished:
            raise errors.SessionFinishedError(
                f"第 {self.state['attempt']} 次尝试已结算"
                f"（replay 可同行情重练，report 可看对比）")

    def clock_dt(self):
        c = self.state["clock"]
        if c is None:
            return None
        return norm_time(c, self._tcol(self.cfg.freq))

    # ---------- 交易约束 ----------
    def bar_flags(self, bar):
        """该根 K 线的约束标签（停牌/涨停/跌停），供展示与下单校验"""
        if bar is None:
            return []
        market = self.md.info(self.cfg.code).get("market")
        prev = self.md.prev_close(self.cfg.code, self.cfg.freq, bar["time"])
        return bar_flags(bar, prev, limit_pct(self.cfg.code, market),
                         self.cfg.rules.get("limit_tol", LIMIT_TOL))

    def _check_tradable(self, bar, side):
        flags = self.bar_flags(bar)
        if not self.cfg.rules.get("zero_vol", True):
            flags = [f for f in flags if f != "停牌"]
        if not self.cfg.rules.get("limit", True):
            flags = [f for f in flags if f not in ("涨停", "跌停")]
        reason = block_reason(side, flags)
        if reason:
            raise errors.TradeRejectedError(f"{iso_time(bar['time'])} {reason}")

    def _mark(self, close, at):
        eq = self.md_position_equity(close)
        curve = self.state["equity_curve"]
        if curve and curve[-1][0] == _iso(at):
            curve[-1][1] = round(eq, 2)
        else:
            curve.append([_iso(at), round(eq, 2)])
        self.state["last_close"] = close

    def md_position_equity(self, close):
        return self._pf().equity({self.cfg.code: close})

    def _pf(self):
        if self._portfolio is None:
            self._portfolio = Portfolio.from_snapshot(
                self.state["portfolio"], self.cfg.fees) if "portfolio" in self.state \
                else Portfolio(self.cfg.capital, self.cfg.fees)
        return self._portfolio

    def _flush_pf(self):
        self.state["portfolio"] = self._pf().snapshot()

    def trades(self):
        """成交明细（只读副本，供视图/导出使用）"""
        return list(self._pf().trades)

    # ---------- 引擎 ----------
    def next(self, n=1):
        """推进 n 根 K 线（逐根揭示），返回揭示的 K 线列表"""
        self._require_active()
        out = []
        for _ in range(n):
            bar = self.md.next_bar(self.cfg.code, self.cfg.freq, after=self.clock_dt(),
                                   start=norm_time(self.cfg.start, self._tcol(self.cfg.freq)),
                                   until=norm_time(self.cfg.end, self._tcol(self.cfg.freq)))
            if bar is None:
                break
            self.state["clock"] = _iso(bar["time"])
            self.state["revealed"] += 1
            if self.state["first_close"] is None:
                self.state["first_close"] = bar["close"]
            self._mark(bar["close"], bar["time"])
            out.append(bar)
        if out:                      # 未推进到新 K 线：状态未变，不写盘（避 rev 空转）
            self._flush_pf()
            self.save()
        return out

    def _require_clock(self):
        if self.state["clock"] is None:
            raise errors.NotStartedError("尚未开始：先 next 揭示第一根 K 线")
        return self.md.bar_at(self.cfg.code, self.cfg.freq, self.clock_dt())

    def buy(self, qty, note=""):
        self._require_active()
        bar = self._require_clock()
        self._check_tradable(bar, "buy")
        tr = self._pf().buy(self.cfg.code, bar["close"], qty, bar["time"], note)
        self._mark(bar["close"], bar["time"])
        self._flush_pf()
        self.save()
        return tr

    def buy_amount(self, amount, note=""):
        """按金额买入：自动折算整手数量（后复权价偏高时更方便）"""
        self._require_active()
        bar = self._require_clock()
        self._check_tradable(bar, "buy")
        lot = self.cfg.fees.get("lot", 100)
        eff = bar["close"] * (1 + self.cfg.fees.get("slippage_bp", 0.0) / 10000.0)
        qty = int(amount / eff / lot) * lot
        if qty <= 0:
            raise errors.TradeRejectedError(
                f"金额 {amount:,.0f} 不足以买入 1 手（现价约 {eff:,.2f}）")
        return self.buy(qty, note)

    def sell(self, qty, note=""):
        self._require_active()
        bar = self._require_clock()
        self._check_tradable(bar, "sell")
        tr = self._pf().sell(self.cfg.code, bar["close"], qty, bar["time"], note)
        self._mark(bar["close"], bar["time"])
        self._flush_pf()
        self.save()
        return tr

    def recent_bars(self, limit=20):
        """已揭示窗口内的最近 limit 根（asof=时钟，防前视）"""
        if self.state["clock"] is None:
            return []
        return self.md.bars(self.cfg.code, self.cfg.freq, asof=self.clock_dt(),
                            start=norm_time(self.cfg.start, self._tcol(self.cfg.freq)),
                            limit=limit, ascending=False)[::-1]

    # ---------- 结算 ----------
    @staticmethod
    def _mdd(curve):
        peak, mdd = -1e18, 0.0
        for _, v in curve:
            peak = max(peak, v)
            if peak > 0:
                mdd = max(mdd, (peak - v) / peak)
        return mdd

    def _result(self):
        pf = self._pf()
        curve = self.state["equity_curve"]
        final = curve[-1][1] if curve else self.cfg.capital
        first, last = self.state["first_close"], self.state["last_close"]
        bh = (last / first - 1) if first else 0.0
        sells = [t for t in pf.trades if t["side"] == "sell"]
        wins = [t for t in sells if t.get("pnl", 0) > 0]
        return {
            "attempt": self.state["attempt"],
            "period": [self.state["equity_curve"][0][0] if curve else None,
                       self.state["clock"]],
            "bars": self.state["revealed"],
            "capital": self.cfg.capital,
            "final_equity": round(final, 2),
            "total_return": round(final / self.cfg.capital - 1, 6),
            "buy_hold_return": round(bh, 6),
            "excess": round(final / self.cfg.capital - 1 - bh, 6),
            "max_drawdown": round(self._mdd(curve), 6),
            "trades": len(pf.trades),
            "round_trips": len(sells),
            "win_rate": round(len(wins) / len(sells), 4) if sells else None,
            "realized_pnl": round(pf.realized_pnl, 2),
            "total_fees": round(pf.total_fees, 2),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }

    def finish(self):
        """结算本尝试并锁定（幂等：重复调用返回同一份记录；尚未推进则拒绝）

        尚未推进（0 根）时结算会产生空壳记录（收益/基准全 0），故直接拒绝 ——
        replay() 对此另有容忍（见下）。
        """
        hist = self.state["history"]
        if self.finished and hist and hist[-1].get("attempt") == self.state["attempt"]:
            return hist[-1]
        if self.state["revealed"] == 0:
            raise errors.NotStartedError("本次尝试尚未推进（0 根 K 线），先 next 再 finish")
        res = self._result()
        if hist and hist[-1].get("attempt") == self.state["attempt"]:
            hist[-1] = res
        else:
            hist.append(res)
        self.state["finished"] = True
        self.save()
        return res

    def replay(self):
        """同一行情重练：有进展则结算入历史，然后重置、尝试次数 +1

        未推进过（0 根）时不产生结算记录，返回 settled=False 的占位信息。
        """
        hist = self.state["history"]
        if self.finished and hist and hist[-1].get("attempt") == self.state["attempt"]:
            prev = hist[-1]
        elif self.state["revealed"] > 0:
            prev = self.finish()
        else:
            prev = {"attempt": self.state["attempt"], "total_return": 0.0,
                    "buy_hold_return": 0.0, "trades": 0, "settled": False}
        self.state.update({"attempt": self.state["attempt"] + 1, "clock": None,
                           "revealed": 0, "first_close": None, "last_close": None,
                           "equity_curve": [], "finished": False})
        self.state.pop("portfolio", None)
        self._portfolio = None
        self.save()
        return prev

    # ---------- 对比报表 ----------
    def report_rows(self):
        """尝试对比：已结算各次 + 进行中一次（若有），供 CLI/导出使用"""
        rows = []
        for h in self.state.get("history") or []:
            rows.append({
                "attempt": h.get("attempt"), "period": h.get("period"),
                "bars": h.get("bars"), "return": h.get("total_return"),
                "buy_hold": h.get("buy_hold_return"), "excess": h.get("excess"),
                "mdd": h.get("max_drawdown"), "trades": h.get("trades"),
                "round_trips": h.get("round_trips"), "win_rate": h.get("win_rate"),
                "fees": h.get("total_fees"), "finished_at": h.get("finished_at"),
                "live": False,
            })
        if not self.finished:
            st = self.status()
            curve = self.state["equity_curve"]
            first, last = self.state.get("first_close"), self.state.get("last_close")
            bh = (last / first - 1) if first else None
            pf = self._pf()
            sells = [t for t in pf.trades if t["side"] == "sell"]
            wins = [t for t in sells if t.get("pnl", 0) > 0]
            rows.append({
                "attempt": st["attempt"],
                "period": [curve[0][0] if curve else None, st["clock"]],
                "bars": st["revealed"], "return": st["return"],
                "buy_hold": round(bh, 6) if bh is not None else None,
                "excess": round(st["return"] - bh, 6) if bh is not None else None,
                "mdd": round(self._mdd(curve), 6),
                "trades": len(pf.trades), "round_trips": len(sells),
                "win_rate": round(len(wins) / len(sells), 4) if sells else None,
                "fees": round(pf.total_fees, 2), "finished_at": None, "live": True,
            })
        return rows

    def status(self):
        pf = self._pf()
        pos = pf.position(self.cfg.code)
        clock = self.state["clock"]
        cur = norm_time(clock, self._tcol(self.cfg.freq)) if clock else None
        last = self.state.get("last_close")
        eq = pf.equity({self.cfg.code: last}) if last else self.cfg.capital
        total_bars = self.md.count(self.cfg.code, self.cfg.freq,
                                   asof=norm_time(self.cfg.end, self._tcol(self.cfg.freq)),
                                   start=norm_time(self.cfg.start, self._tcol(self.cfg.freq)))
        bar = self.md.bar_at(self.cfg.code, self.cfg.freq, cur) if cur else None
        return {
            "name": self.name, "rev": self.rev,
            "code_name": self.code_name,
            "attempt": self.state["attempt"], "clock": clock,
            "revealed": self.state["revealed"], "total_bars": total_bars,
            "finished": self.finished,
            "cash": round(pf.cash, 2), "qty": pos.qty,
            "sellable": pos.sellable(cur) if cur else 0,
            "avg_cost": round(pos.avg_cost, 4) if pos.qty else None,
            "last_close": last, "equity": round(eq, 2),
            "return": round(eq / self.cfg.capital - 1, 6),
            "flags": self.bar_flags(bar) if bar else [],
            "trades": len(pf.trades),
        }
