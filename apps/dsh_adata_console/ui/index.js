/**
 * @local/dsh-adata-console-ui — Host 半（占位）。
 *
 * 这个包的实质是浏览器半边（`./client` ← `client.js`，由 package.json 的
 * `dsh.client` 声明，Loader 不需要为它单独开一行）。Host 半只需要存在且可加载：
 * 它的唯一职责是让 Loader 有一行可挂，并把 `dsh.client` 声明带进模块图。
 *
 * 所有数据与动作都走 `@local/dsh-adata-console` 的 Host 路由（/adata-console/api/*），
 * 这里不重复实现任何后端逻辑。
 */
export const name = 'adata-console-ui'

/** 占位：Client 半由模块系统按 `dsh.client` 声明装载。 */
export function apply() {}
