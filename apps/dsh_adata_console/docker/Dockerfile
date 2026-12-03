# A-data 仪表台 · 独立前端服务镜像（P1：带 Python 运行时）
#
# 设计取舍：
#   - **代码烘进镜像**（engine.js / client.js / standalone.mjs / vendor React）——镜像即发布单元；
#   - **数据与仓内脚本只读挂载**（报告 / 工作区 / apps / scripts）——15.9GB 每天变，不复制；
#   - **Python 运行时从 adata-py-probe:1 拷**（Python 3.13 + duckdb 1.5.5 + pandas 3.0.6 + pyarrow 25.0.1，
#     已实测能跑 门禁.py --dry-run --full --json 与 live logs --json）——不重新编译、不装 pip；
#   - `md_tools.exe` 是 Windows 二进制，Linux 容器跑不了 ⇒ 数据健康走**宿主桥**
#     （host 侧跑 md_tools 写 JSON 到共享目录，见 README §数据健康：宿主桥）。
#
# 注：底图沿用项目已有的 adata-py-probe:1（本地已有 1.09GB），Node 从 node:22-slim 拷入。
FROM node:22-slim AS nodebin

FROM adata-py-probe:1

# Node 运行时（standalone.mjs 需要；只拷二进制与 npm，不带整个镜像）
COPY --from=nodebin /usr/local/bin/node /usr/local/bin/node
COPY --from=nodebin /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node -v && python3 -V

ENV NODE_ENV=production \
    ADATA_CONSOLE_HOST=0.0.0.0 \
    ADATA_CONSOLE_PORT=8787 \
    ADATA_CONSOLE_REPO_ROOT=/data/repo \
    ADATA_CONSOLE_APPS_DIR=/data/repo/apps \
    ADATA_CONSOLE_REPORT_ROOT=/data/repo/报告/回测 \
    ADATA_CONSOLE_CANVAS_ROOT=/data/repo/报告/仪表台/自定义 \
    ADATA_CONSOLE_STATE_DIR=/data/state \
    ADATA_CONSOLE_PYTHON=/usr/local/bin/python3 \
    ADATA_CONSOLE_GATE_SCRIPT=/data/repo/scripts/v2/质检/门禁.py \
    ADATA_CONSOLE_HEALTH_MODE=hostbridge \
    ADATA_CONSOLE_HOSTBRIDGE=/data/hostbridge \
    ADATA_ROOT=/data/repo \
    ADATA_LOG_DIR=/data/state/logs \
    PYTHONIOENCODING=utf-8 \
    PYTHONUTF8=1

WORKDIR /app

COPY package.json ./package.json
COPY index.js engine.js standalone.mjs ./
COPY ui ./ui

RUN mkdir -p /data/state /data/hostbridge /data/state/logs

EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:8787/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "standalone.mjs"]
