# A-data 仪表台 · 独立前端服务镜像（P0）
#
# 设计取舍：**代码烘进镜像、数据只读挂载**。
#   - 代码（engine.js / client.js / standalone.mjs / vendor React）是版本化资产，烘进镜像 ⇒ 镜像即发布单元，
#     搬上服务器不依赖宿主有没有 Node/npm；
#   - 数据（报告\回测 / 工作区 / apps\strategy）每天在变、且 15 GB 级，挂载只读 ⇒ 不复制、不写、不随镜像发版；
#     服务器上只需把同一批目录挂到 /data/repo 下即可，容器本身不用改。
#   - 索引缓存落命名卷 /data/state（容器重启后自动重建，不落宿主）
#
# 注：镜像只用 Node 20+（零 npm 依赖；React 已 vendor 在 ui/vendor）。
#   python 相关的 tabs（数据健康 / 门禁 / 实盘 / 监测控制）在容器内没有 python，
#   会返回明确错误而不是假绿；P0 的本机验证用宿主 Node 跑同一份 standalone.mjs。
FROM node:22-slim

ENV NODE_ENV=production \
    ADATA_CONSOLE_HOST=0.0.0.0 \
    ADATA_CONSOLE_PORT=8787 \
    ADATA_CONSOLE_REPO_ROOT=/data/repo \
    ADATA_CONSOLE_REPORT_ROOT=/data/repo/报告/回测 \
    ADATA_CONSOLE_CANVAS_ROOT=/data/repo/报告/仪表台/自定义 \
    ADATA_CONSOLE_STATE_DIR=/data/state

WORKDIR /app

COPY package.json ./package.json
COPY index.js engine.js standalone.mjs ./
COPY ui ./ui

RUN mkdir -p /data/state && chown -R node:node /app /data/state

USER node
EXPOSE 8787

# 健康探针：只判 HTTP 服务活着（不依赖索引就绪 —— 大索引首建时也要 healthy）
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:8787/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "standalone.mjs"]
