/**
 * dsh-chart-board-ui —— Host 侧占位（本包的主体是 `client.js`，浏览器里跑）。
 *
 * 为什么要有这个文件：DSH 的 Client 包必须同时是一张 **boot graph 行**（Host 半声明），
 * `dsh-client-modules` 在 `importChunk()` 里会校验 `graphRows.get(ownerId)`，
 * 没有这一行就抛 `chunk owner "<id>" is not a boot graph entry`。所以这里保留一个
 * 空 `apply`，只为了让包 id 进图（与 `apps\dsh_data_daily\ui\index.js` 同构）。
 */
export const name = 'chart-board-ui'

export function apply() {
  /* 浏览器侧组件由 client.js 提供；Host 侧无事可做。 */
}
