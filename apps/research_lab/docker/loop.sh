# 研究工场 · 容器内端到端：起 LLM 代理垫片 → 铺面板 → rdagent fin_factor → 收账本
#
# 设计原则：**宿主只传路径与密钥**，其余全在容器里跑，容器是无状态的（--rm）。
#
# 调用方（cli.py run）负责：
#   - 挂载 apps/research_lab → /workspace（只读）
#   - 挂载 <work>/_panel_h5 → /panel_h5（只读）
#   - 挂载 <work>/runs/<ts> → 容器工作目录（可写；SHIM_LEDGER / RUNNER_LEDGER 都落这里）
#   - --env-file 注入 OPENAI_API_KEY（**不落镜像、不落仓库**）
#
# 本脚本只做顺序编排 + 三处硬校验，任何一步失败都退出非 0。
set -euo pipefail

LOOPS="${1:-2}"
SHIM_PORT="${SHIM_PORT:-8791}"
RUN_DIR="$(pwd)"

echo "== run dir: ${RUN_DIR} =="
echo "== loops: ${LOOPS} =="

# ---------- 1) 面板就位 ----------
DATA_DIR="git_ignore_folder/factor_implementation_source_data"
DATA_DBG="git_ignore_folder/factor_implementation_source_data_debug"
mkdir -p "${DATA_DIR}" "${DATA_DBG}"
if [ ! -f /panel_h5/full/daily_pv.h5 ]; then
  echo "!! 缺 /panel_h5/full/daily_pv.h5 —— 先在宿主跑 cli.py panel + cli.py h5" >&2
  exit 2
fi
# 🔴 坑 3（实测）：factor coder 的 execute("Debug") 与 runner 的 execute("All") 共用 workspace，
#    链接只按**同名**清理 ⇒ debug 阶段的 daily_pv_debug.h5 会残留到 All 阶段。若 debug 面板是子集，
#    硬编码 `daily_pv_debug.h5` 的因子实现就永远只读到子集 ⇒ dev 窗口整段 NaN、IC 全是 nan。
# ⇒ 两个目录、两个文件名，全部指向**同一份全量面板**（彻底消掉这个分叉）。
for d in "${DATA_DIR}" "${DATA_DBG}"; do
  cp /panel_h5/full/daily_pv.h5 "${d}/daily_pv.h5"
  cp /panel_h5/full/daily_pv.h5 "${d}/daily_pv_debug.h5"
  cp /workspace/docker/panel_README.md "${d}/README.md"
done
echo "-- 面板：$(ls -la ${DATA_DIR} | tail -n +2 | wc -l) 个文件，$(du -h ${DATA_DIR}/daily_pv.h5 | cut -f1)"

# ---------- 2) LLM 垫片 ----------
export OPENAI_BASE_URL="http://127.0.0.1:${SHIM_PORT}/v1"
export OPENAI_API_BASE="${OPENAI_BASE_URL}"
export SHIM_LEDGER="${RUN_DIR}/llm_calls.jsonl"
python /workspace/llm_shim.py --port "${SHIM_PORT}" --out "${SHIM_LEDGER}" > shim.log 2>&1 &
SHIM_PID=$!
trap 'kill ${SHIM_PID} 2>/dev/null || true' EXIT

python - "$SHIM_PORT" <<'PY'
import socket, sys, time
port = int(sys.argv[1])
for _ in range(60):
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            print(f"-- 垫片已就绪 :{port}")
            break
    time.sleep(0.5)
else:
    raise SystemExit(f"垫片 60 次探测仍未起（:{port}）")
PY

# ---------- 3) rdagent 环境 ----------
export PYTHONPATH=/workspace
export BACKEND=oc_backend.OCGoAPIBackend
export CHAT_MODEL="${CHAT_MODEL:-openai/deepseek-v4.1-flash}"
export EMBEDDING_MODEL="${EMBEDDING_MODEL:-openai/deepseek-v4.1-flash}"
# 坑 4（实测）：CondaConf(conda_env_name=None) 会 pydantic 校验失败 ⇒ 必须给个非空名字
export CONDA_DEFAULT_ENV="${CONDA_DEFAULT_ENV:-base}"
export QLIB_FACTOR_SCEN=crypto_scen.CryptoFactorScenario
export QLIB_FACTOR_RUNNER=crypto_runner.CryptoRankRunner
export QLIB_FACTOR_SUMMARIZER=crypto_feedback.CryptoFactorFeedback
export RUNNER_LEDGER="${RUN_DIR}/runner_metrics.jsonl"
export QLIB_FACTOR_EVOLVING_N="${QLIB_FACTOR_EVOLVING_N:-2}"

# 窗口：dev 供迭代，test 段 = OOS（不参与拟合；口径见 docs §4）
# 🔴 2026-11-27：老版本这里**无条件 export** ⇒ `--env-file` 传进来的窗口被静默覆盖，
#    我在外面设的 2022 起根本没生效（实测：容器里始终是 2021-01-01）。
#    改成 `${VAR:-默认}`，让 `--env-file` 真能改；不传时保持原默认（老 run 可比）。
export QLIB_FACTOR_TRAIN_START="${QLIB_FACTOR_TRAIN_START:-2021-01-01}"
export QLIB_FACTOR_TRAIN_END="${QLIB_FACTOR_TRAIN_END:-2023-12-31}"
export QLIB_FACTOR_VALID_START="${QLIB_FACTOR_VALID_START:-2024-01-01}"
export QLIB_FACTOR_VALID_END="${QLIB_FACTOR_VALID_END:-2024-12-31}"
export QLIB_FACTOR_TEST_START="${QLIB_FACTOR_TEST_START:-2025-01-01}"
export QLIB_FACTOR_TEST_END="${QLIB_FACTOR_TEST_END:-2026-10-31}"

# 背景口径与种子（2026-11-27 加；不传时 crypto_scen.py 用我们面板的真实缺省）
echo "-- 背景口径：bars=${ADATA_RDAGENT_BARS:-4-hour} 池=${ADATA_RDAGENT_UNIVERSE_N:-92} 成本=${ADATA_RDAGENT_COST_BP:-10}bp"
echo "-- 种子：${ADATA_RDAGENT_SEED:-<仓库缺省 seeds/crypto_xs_4h_ls_price_v1.md>}"
echo "-- 窗口：train ${QLIB_FACTOR_TRAIN_START}~${QLIB_FACTOR_TRAIN_END} / valid ${QLIB_FACTOR_VALID_START}~${QLIB_FACTOR_VALID_END} / test ${QLIB_FACTOR_TEST_START}~${QLIB_FACTOR_TEST_END}"

echo "-- 先跑契约自检（不花钱，红了就不要往下跑）"
python /workspace/selftest.py

echo "-- 开始 fin_factor（${LOOPS} 轮）"
set +e
rdagent fin_factor --loop-n "${LOOPS}" 2>&1 | tee "fin_factor.log"
RC=${PIPESTATUS[0]}
set -e
echo "-- rdagent rc=${RC}"

# ---------- 4) 收账 ----------
python - "${RUN_DIR}" <<'PY'
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
led = run / "runner_metrics.jsonl"
calls = run / "llm_calls.jsonl"
n_f = sum(1 for _ in led.open()) if led.exists() else 0
rows = [json.loads(l) for l in calls.read_text().splitlines() if l.strip()] if calls.exists() else []
allow = sum(float(((r.get("usage") or {}).get("opencode") or {}).get("allowance") or 0) for r in rows)
cost = sum(float(((r.get("usage") or {}).get("opencode") or {}).get("list_cost") or 0) for r in rows)
tin = sum(int((r.get("usage") or {}).get("prompt_tokens") or 0) for r in rows)
tout = sum(int((r.get("usage") or {}).get("completion_tokens") or 0) for r in rows)
print(f"\n== 汇总：因子读数 {n_f} 行 / LLM {len(rows)} 次 / prompt {tin:,} / completion {tout:,} "
      f"/ 额度 {allow:.4f} / 按量价 ${cost:.4f} ==")
print("== 对拍（账本 vs result.h5 重算） ==")
PY

python /workspace/parity.py --run "${RUN_DIR}" || echo "!! 对拍未通过（见上），报告里要写明" >&2

exit "${RC}"
