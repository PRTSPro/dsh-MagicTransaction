# 研究工场 · RD-Agent 运行镜像（R0/R1 实测钉住的版本与坑位）
#
# 为什么是两层：`pyqlib` 是源码编译大户（首次构建 >35 min 无进展），而研究工场**不需要** qlib
# —— 因子编码阶段是纯 pandas/numpy，评价走自家 runner。详见 .agents\docs\研究工场.md §3。
#
# 构建： docker build -t adata-rdagent:1.0.0 apps/research_lab/docker
# 版本： rdagent 1.0.0（2026-09-23 发布，wheel 1,443,053 B，py3-none-any）

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential git curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN pip install "rdagent==1.0.0"

# 🔴 坑 1（实测）：rdagent 对 pandas 无上界 ⇒ 装到 pandas 3.x 后 pandarallel 1.6.5 直接崩：
#    ImportError: cannot import name 'ExpandingGroupby' from 'pandas.core.window.expanding'
# ⇒ 必须钉回 2.2.x。升级 pandas 前先跑 selftest。
RUN pip install "pandas==2.2.3"

# 🔴 坑 2（实测）：LocalEnv 组装子进程 PATH 时把 /usr/local/bin 丢掉（conda 缺失 ⇒ bin_path 为空），
#    于是 `timeout` 找不到 python：`timeout: failed to run command 'python': No such file or directory`
# ⇒ 把解释器链到 /usr/bin。
RUN ln -sf /usr/local/bin/python /usr/bin/python \
 && ln -sf /usr/local/bin/pip /usr/bin/pip

# 自检：h5 读写（tables）+ pandas 版本 + rdagent 可导入
RUN python -c "import pandas, tables, rdagent; print('pandas', pandas.__version__, '| tables', tables.__version__)"

WORKDIR /workspace
