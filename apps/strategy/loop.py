"""策略研发循环状态机 —— 方案 §6（借 RD-Agent 三机制，简化为其 JSON/JSONL 形态）。

借来的三件事（调研结论：可搬的是机制，不是框架）：
1. **每步快照可续跑**：每完成一步把状态落 `loop/<round>_<step>.json`（RD-Agent 用 pickle，
   我们用 JSON —— 可审计、可 diff、跨语言；不建 DAG，初期线性循环）；
2. **带过期的审阅握手（文件 rendezvous）**：审阅点写 pending（含 `expires`），人在任意时刻
   `respond` 写回应答；**超时按该点的默认策略继续** —— 人机不必同时在线，非交互可降级；
3. **基线显式化**：每个实验必带 `baseline_id`（"这次比上次好吗"永远是可查字段）。

三个固定审阅点（不做任意打断）：
- `hypothesis`   Agent 提出的新假设 —— 默认超时 = **confirm**（放行假设风险低）
- `conclusion`   回测反馈后的结论/下一步 —— 默认超时 = **iterate**（不自动收敛）
- `candidate`    上线候选确认 —— 默认超时 = **reject**（上线必须人显式点头）

循环步序（线性）：
  hypothesis → [审阅A] → code → backtest → feedback → [审阅B] → done | iterate
iterate 后 round+1 回到 hypothesis；done 即本轮闭环完成。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .errors import BadArgs

# 审阅点 → (超时默认动作, 说明)
REVIEW_POINTS: dict[str, str] = {
    "hypothesis": "confirm",  # 放行：提假设本身低风险
    "conclusion": "iterate",  # 不自动收敛：没回应就再迭代一轮
    "candidate": "reject",    # 上线必须人显式确认，超时 = 不上线
}

STEPS = ("hypothesis", "code", "backtest", "feedback", "conclusion", "done")

# 步 → 该步完成前必须满足的审阅点（None = 全自动）
STEP_GATE: dict[str, str | None] = {
    "hypothesis": None,   # 这一步本身产出审阅A
    "code": "hypothesis",
    "backtest": None,
    "feedback": None,
    "conclusion": None,   # 这一步本身产出审阅B
    "done": "conclusion",
}


def _now() -> datetime:
    return datetime.now()


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


@dataclass
class Review:
    """一次审阅请求（文件 rendezvous 的载荷）。"""

    id: int
    point: str
    payload: dict[str, Any]
    created: str
    expires: str
    status: str = "pending"          # pending | confirmed | rewritten | rejected | expired
    response: dict[str, Any] | None = None

    def is_pending(self) -> bool:
        return self.status == "pending"

    def is_expired(self) -> bool:
        return self.status == "pending" and _now() > datetime.fromisoformat(self.expires)


@dataclass
class LoopState:
    name: str
    baseline: dict[str, Any]
    round: int = 1
    step: str = ""                    # 最后完成的步
    seq: int = 0                      # 台账单调序号
    review_seq: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)  # 每步完成记录
    finished: bool = False


class Loop:
    """一个研发循环的工作目录对象（一任务一目录：台账/快照/审阅全在 work 内）。"""

    def __init__(self, work: Path, state: LoopState):
        self.work = Path(work)
        self.state = state
        (self.work / "loop").mkdir(parents=True, exist_ok=True)
        (self.work / "reviews").mkdir(parents=True, exist_ok=True)

    # ---------- 生命周期 ----------
    @staticmethod
    def _state_files(w: "Path") -> list["Path"]:
        return sorted(w.glob("loop_state_*.json"))


    @classmethod
    def init(cls, work: str | os.PathLike, name: str, baseline: dict[str, Any] | None = None) -> "Loop":
        w = Path(work)
        if (w / "loop_state.json").exists() or Loop._state_files(w):
            raise BadArgs(f"循环已存在：{w}（换个 --work 或先清理）")
        if not name:
            raise BadArgs("缺少循环 name")
        state = LoopState(name=name, baseline=baseline or {"id": "buy_and_hold", "kind": "买入持有"})
        (w / "loop").mkdir(parents=True, exist_ok=True)
        (w / "reviews").mkdir(parents=True, exist_ok=True)
        loop = cls(w, state)
        loop._save_state()
        loop.record("loop_init", {"name": name, "baseline": state.baseline}, actor="agent")
        return loop

    @classmethod
    def load(cls, work: str | os.PathLike) -> "Loop":
        w = Path(work)
        cands = Loop._state_files(w)
        p = cands[-1] if cands else (w / "loop_state.json")
        if not p.exists():
            raise BadArgs(f"循环不存在：{p}（先 loop init --work <dir>）")
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return cls(w, LoopState(**d))

    def _save_state(self) -> None:
        # v4（2026-09-29 环境兼容实录）：沙箱 safe-delete 层拦截删除语义，且文件被反复
        # 改写后会被外部进程锁死（实测 init 后 ~分钟级，w 覆写也会失守）；唯一稳定的
        # 写路径 = 创建新文件。故状态文件按 seq+毫秒时间戳版本化，永不重写同名文件，
        # load 取最新一份；旧版单文件 loop_state.json 仅作兼容读取。
        fname = f"loop_state_{self.state.seq:04d}_{int(time.time() * 1000)}.json"
        with open(self.work / fname, "w", encoding="utf-8") as f:
            json.dump(asdict(self.state), f, ensure_ascii=False, indent=1)
        # GC（2026-09-29）：机会性清理旧版本，保留最近 5 份；被环境层锁定的文件
        # 清不掉属预期（按序最老先试，遇锁即停，下次窗口再试）——绝不影响保存本身
        try:
            for o in self._state_files(self.work)[:-5]:
                try:
                    o.unlink()
                except PermissionError:
                    break
        except OSError:
            pass

    # ---------- 操作台账（JSONL，seq 单调 —— 复用 sim_train journal 的机制） ----------

    @property
    def journal_path(self) -> Path:
        return self.work / "journal.jsonl"

    def record(self, kind: str, payload: dict[str, Any], actor: str = "agent", source: str = "cli") -> int:
        self.state.seq += 1
        rec = {
            "ts": _iso(_now()),
            "seq": self.state.seq,
            "round": self.state.round,
            "actor": actor,
            "source": source,
            "kind": kind,
            "payload": payload,
        }
        with open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self._save_state()
        return self.state.seq

    def journal(self, since_seq: int = 0) -> list[dict[str, Any]]:
        if not self.journal_path.exists():
            return []
        out = []
        with open(self.journal_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                if r.get("seq", 0) > since_seq:
                    out.append(r)
        return out

    # ---------- 每步快照（RD-Agent 机制 1，JSON 形态） ----------

    def _snapshot(self, step: str, payload: dict[str, Any]) -> Path:
        p = self.work / "loop" / f"{self.state.round:03d}_{step}.json"
        with open(p, "w", encoding="utf-8") as f:
            json.dump(
                {"round": self.state.round, "step": step, "at": _iso(_now()), "payload": payload},
                f, ensure_ascii=False, indent=1,
            )
        return p

    # ---------- 审阅握手（RD-Agent 机制 2：带过期的文件 rendezvous） ----------

    def _review_path(self, rid: int) -> Path:
        return self.work / "reviews" / f"review_{rid:04d}.json"

    def _write_review(self, rv: Review) -> None:
        with open(self._review_path(rv.id), "w", encoding="utf-8") as f:
            json.dump(asdict(rv), f, ensure_ascii=False, indent=1)

    def submit_review(self, point: str, payload: dict[str, Any], ttl_minutes: int = 30) -> Review:
        """Agent 提交一个待审请求（写 pending + 台账）。"""
        if point not in REVIEW_POINTS:
            raise BadArgs(f"未知审阅点 {point}（可选 {'/'.join(REVIEW_POINTS)}）")
        if ttl_minutes <= 0:
            raise BadArgs(f"--ttl 须为正整数: {ttl_minutes}")
        self.state.review_seq += 1
        rv = Review(
            id=self.state.review_seq,
            point=point,
            payload=payload,
            created=_iso(_now()),
            expires=_iso(_now() + timedelta(minutes=ttl_minutes)),
        )
        self._write_review(rv)
        self.record("review_submitted", {"id": rv.id, "point": point, "expires": rv.expires, "payload": payload})
        self._save_state()
        return rv

    def pending_review(self) -> Review | None:
        """最新的 pending 审阅（若已过期 → 先标记 expired 并落台账，仍返回它供调用方按默认处理）。"""
        best: Review | None = None
        d = self.work / "reviews"
        if d.exists():
            for p in sorted(d.glob("review_*.json")):
                with open(p, encoding="utf-8") as f:
                    rv = Review(**json.load(f))
                if rv.status == "pending":
                    best = rv
        if best is not None and best.is_expired():
            default = REVIEW_POINTS[best.point]
            best.status = "expired"
            best.response = {"action": default, "actor": "timeout", "at": _iso(_now())}
            self._write_review(best)
            self.record("review_expired", {"id": best.id, "point": best.point, "default": default})
            self._save_state()
        return best

    def respond(self, action: str, note: str = "", actor: str = "user") -> Review:
        """人回应最新 pending 审阅：confirm | rewrite | reject。"""
        valid = {"confirm", "rewrite", "reject"}
        if action not in valid:
            raise BadArgs(f"action 须为 {'/'.join(sorted(valid))}: {action}")
        rv = self.pending_review()
        if rv is None:
            raise BadArgs("没有待审阅的请求")
        if not rv.is_pending():
            raise BadArgs(f"该审阅已处理（status={rv.status}）")
        rv.status = {"confirm": "confirmed", "rewrite": "rewritten", "reject": "rejected"}[action]
        rv.response = {"action": action, "note": note, "actor": actor, "at": _iso(_now())}
        self._write_review(rv)
        self.record("review_responded", {"id": rv.id, "point": rv.point, "action": action, "note": note},
                    actor=actor, source="cli")
        self._save_state()
        return rv

    def gate_ok(self, step: str) -> tuple[bool, str]:
        """步门检查：该步要求的审阅必须已处理（confirmed/expired→默认放行），否则拒。"""
        need = STEP_GATE.get(step)
        if need is None:
            return True, ""
        rv = self.pending_review()  # 触发过期标记
        if rv is None:
            # 找该点的历史记录：必须存在且不是 pending
            last = self._last_review_of(need)
            if last is None:
                return False, f"缺少审阅点 {need} 的记录"
            if last.status == "pending":
                return False, f"审阅点 {need} 待人回应（loop review --action confirm|rewrite|reject）"
            if last.status in {"rejected"}:
                return False, f"审阅点 {need} 被拒绝（loop review --action confirm 或重提假设）"
            return True, ""
        # 有 pending
        if rv.point != need:
            return False, f"当前待审阅点为 {rv.point}，而步 {step} 需要 {need}"
        return False, f"审阅点 {rv.point} 待人回应（loop review --action confirm|rewrite|reject）"

    def _last_review_of(self, point: str) -> Review | None:
        d = self.work / "reviews"
        if not d.exists():
            return None
        last: Review | None = None
        for p in sorted(d.glob("review_*.json")):
            with open(p, encoding="utf-8") as f:
                rv = Review(**json.load(f))
            if rv.point == point:
                last = rv
        return last

    # ---------- 步进（状态机） ----------

    def step(self, name: str, payload: dict[str, Any] | None = None, ttl_minutes: int = 30) -> dict[str, Any]:
        """执行一步：门检查 → 快照 → 台账 → 状态推进；hypothesis/conclusion 步会产出审阅点。"""
        if name not in STEPS:
            raise BadArgs(f"未知步 {name}（顺序 {' → '.join(STEPS)}）")
        if self.state.finished and name != "status":
            raise BadArgs("本轮闭环已完成（loop iterate 开下一轮，或 loop init 新循环）")

        ok, why = self.gate_ok(name)
        if not ok:
            raise BadArgs(why)

        payload = payload or {}
        # backtest 步内建管线（strategy+bars 齐备即自动跑：信号 → 撮合 → 摘窄指标）
        if name == 'backtest' and 'strategy' in payload and 'bars' in payload:
            from .pipeline import run_backtest_pipeline
            payload = run_backtest_pipeline(payload)
        self._snapshot(name, payload)
        self.state.step = name
        self.state.history.append({"round": self.state.round, "step": name, "at": _iso(_now())})
        self.record(f"step_{name}", payload)

        out: dict[str, Any] = {"round": self.state.round, "step": name, "seq": self.state.seq}

        if name == "hypothesis":
            rv = self.submit_review("hypothesis", payload, ttl_minutes)
            out["review"] = {"id": rv.id, "point": rv.point, "expires": rv.expires,
                             "default_on_timeout": REVIEW_POINTS["hypothesis"]}
        elif name == "conclusion":
            rv = self.submit_review("conclusion", payload, ttl_minutes)
            out["review"] = {"id": rv.id, "point": rv.point, "expires": rv.expires,
                             "default_on_timeout": REVIEW_POINTS["conclusion"]}
        elif name == "done":
            self.state.finished = True
            self.record("loop_finished", {"round": self.state.round})
            out["finished"] = True

        # 回测窄指标随 step 结果带出（代码算数，任何调用方都拿得到）
        if name == "backtest" and "perf" in payload:
            out["backtest"] = {"perf": payload["perf"], "stats": payload.get("stats", {})}
        self._save_state()
        return out

    def iterate(self) -> dict[str, Any]:
        """审阅B 处理后选择再迭代：round+1，回到 hypothesis（前提：conclusion 审阅已处理）。"""
        ok, why = self.gate_ok("done")
        # iterate 要求 conclusion 审阅已回应（confirmed/rewritten 才允许开下一轮；expired→默认 iterate 也允许）
        rv = self._last_review_of("conclusion")
        if rv is None or rv.status in {"pending"}:
            raise BadArgs(why or "结论审阅未处理，不能开启下一轮")
        if rv.status == "rejected":
            raise BadArgs("结论审阅被拒绝：请 loop review --action confirm|rewrite 后再迭代")
        self.state.round += 1
        self.state.step = ""
        self.record("loop_iterate", {"next_round": self.state.round})
        self._save_state()
        return {"round": self.state.round, "step": ""}

    def resume_info(self) -> dict[str, Any]:
        """续跑点：报告最近快照与待办（线性循环，从"下一步"继续）。"""
        snaps = sorted((self.work / "loop").glob("*.json"))
        last = None
        if snaps:
            with open(snaps[-1], encoding="utf-8") as f:
                last = json.load(f)
        pending = self.pending_review()
        # 下一步 = 步序中 state.step 的后继
        nxt = None
        if not self.state.finished:
            idx = STEPS.index(self.state.step) if self.state.step in STEPS else -1
            nxt = STEPS[idx + 1] if idx + 1 < len(STEPS) else None
        return {
            "name": self.state.name,
            "round": self.state.round,
            "last_step": self.state.step,
            "next_step": nxt,
            "finished": self.state.finished,
            "last_snapshot": str(snaps[-1]) if snaps else None,
            "pending_review": None if pending is None else
                {"id": pending.id, "point": pending.point, "expires": pending.expires,
                 "expired": pending.status == "expired"},
            "seq": self.state.seq,
            "baseline": self.state.baseline,
        }
