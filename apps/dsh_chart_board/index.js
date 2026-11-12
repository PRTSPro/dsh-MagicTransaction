/**
 * dsh-chart-board —— Host 入口（极薄）。
 *
 * Cordis loader 用裸 `import(name)` 加载插件模块 ⇒ Node 会把 `index.js` 留在模块缓存里，
 * 改代码后单纯重装/重启插件不会生效。故这里每次激活都用 `./engine.js?v=<ts>` 重新 import，
 * 让「停用→启用」即可热更（与 `apps\dsh_adata_console\index.js` 同一手法）。
 *
 * `inject` 必须显式声明用到的 ctx 服务：`webServer`（注册路由）、`connection`（同源栅栏
 * `requestRejection`）。Cordis 的反射代理在未声明 inject 时访问属性会直接抛
 * 「cannot get property "xxx" without inject」。
 */
export const name = 'chart-board'

export const inject = ['webServer', 'connection']

export async function apply(ctx, config) {
  const url = new URL('./engine.js', import.meta.url)
  url.searchParams.set('v', Date.now().toString(36) + '.' + Math.random().toString(36).slice(2, 8))
  const engine = await import(url.href)
  const handle = await engine.start(ctx, config ?? {})
  ctx.effect(() => () => {
    handle?.stop?.()
  }, 'dsh-chart-board: engine stop')
}
