/**
 * @local/dsh-data-daily-ui — Client 半（浏览器）。
 *
 * 零构建、零前端依赖（React 来自平台的共享模块表）：
 *   `window.__ModuleLoader__.load({ id, factory })` 注册一个懒工厂，
 *   工厂返回 `{ inject, apply }`，在 apply 里把两个东西挂进 GUI：
 *
 *   1) 左侧栏「面板列表」一行（`sidebar.panellist`）—— 数据日更的入口图标/名称；
 *   2) 主区整页（`main`，key 与面板 id 相同）—— 点左侧栏那一行就切到这页。
 *
 * 数据与动作全部走 `@local/dsh-data-daily` 已经跑通的 Host 路由，本文件不含任何后端逻辑：
 *   GET  data-daily/api/state       任务列表 + 状态 + 上次运行 + 下次触发 + 计数器
 *   GET  data-daily/api/log?task=…  该任务最近一次运行的输出尾部
 *   POST data-daily/api/action      action=run|pause|resume|reload
 * 鉴权沿用页面自身：同源 fetch 带上 DSH 的浏览器 cookie，Host 侧走与官方插件同一道
 * `ctx.connection.requestRejection` 栅栏（无需在浏览器里放任何令牌）。
 */
window.__ModuleLoader__.load({
  id: '@local/dsh-data-daily-ui',
  factory(require) {
    const React = require('react')
    const h = React.createElement

    /** 本插件的 locale 命名空间（字典 + 槽位文案都走它）。 */
    const NS = 'data-daily'
    /** 左侧栏面板 id，同时是 `main` 槽的 entryKey。 */
    const PANEL_ID = 'data-daily'
    /** 页面自刷新间隔。 */
    const POLL_MS = 3000
    /** 每次展开「最近输出」拉的字节数。 */
    const TAIL_BYTES = 6000

    const zh = {
      panel: '数据日更',
      title: '数据日更调度台',
      subtitle: '进程内定时器 · 到点直接 spawn 脚本 · 不开会话',
      refresh: '刷新',
      reload: '重载任务定义',
      run: '立即运行',
      pause: '暂停',
      resume: '恢复',
      loading: '正在读取调度器状态…',
      failed: '读不到调度器状态',
      retry: '重试',
      empty: '调度器里还没有任务',
      colTask: '任务 / 命令',
      colSchedule: '计划',
      colState: '状态',
      colLast: '上次运行',
      colCounters: '成功/失败/超时/跳过',
      colActions: '操作',
      never: '从未运行',
      noOutput: '（还没有运行记录）',
      output: '最近输出',
      next: '下次',
      missed: '漏跑',
      times: '次',
      armed: '运行中（待触发）',
      running: '执行中',
      pausedState: '已暂停',
      disabled: '已停用',
      updated: '更新于',
      definition: '定义',
      stateDir: '状态',
      loadError: 'tasks.json 装载失败',
      actionFailed: '操作失败',
      shadowBadge: '影子·只读探针',
    }

    const en = {
      panel: 'Data daily',
      title: 'Data daily scheduler',
      subtitle: 'In-process timer · spawns scripts on schedule · no session involved',
      refresh: 'Refresh',
      reload: 'Reload tasks',
      run: 'Run now',
      pause: 'Pause',
      resume: 'Resume',
      loading: 'Reading scheduler state…',
      failed: 'Cannot read scheduler state',
      retry: 'Retry',
      empty: 'No tasks yet',
      colTask: 'Task / command',
      colSchedule: 'Schedule',
      colState: 'State',
      colLast: 'Last run',
      colCounters: 'ok/fail/timeout/skipped',
      colActions: 'Actions',
      never: 'never ran',
      noOutput: '(no run yet)',
      output: 'Recent output',
      next: 'next',
      missed: 'missed',
      times: '',
      armed: 'armed',
      running: 'running',
      pausedState: 'paused',
      disabled: 'disabled',
      updated: 'updated',
      definition: 'tasks',
      stateDir: 'state',
      loadError: 'tasks.json failed to load',
      actionFailed: 'Action failed',
      shadowBadge: 'shadow · read-only probe',
    }

    const CSS = [
      '.dd-page{--dd-gap:10px;box-sizing:border-box;height:100%;overflow:auto;padding:18px 22px 40px;',
      'font:13px/1.55 inherit;color:var(--dsw-alias-label-primary);text-align:left}',
      '.dd-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;margin-bottom:4px}',
      '.dd-h1{font-size:16px;font-weight:600;margin:0}',
      '.dd-sub{font-size:11px;color:var(--dsw-alias-label-secondary)}',
      '.dd-meta{font-size:11px;color:var(--dsw-alias-label-secondary);line-height:1.9;margin:6px 0 14px;',
      'word-break:break-all}',
      '.dd-meta code{font-family:ui-monospace,Consolas,monospace;font-size:11px}',
      '.dd-bar{display:inline-flex;flex-wrap:wrap;gap:6px;margin-left:auto}',
      '.dd-btn{font:inherit;font-size:12px;padding:3px 10px;border-radius:6px;cursor:pointer;',
      'border:1px solid var(--dsw-alias-border-l1);background:transparent;color:inherit}',
      '.dd-btn:hover{background:var(--dsw-alias-interactive-bg-hover)}',
      '.dd-btn:disabled{opacity:.45;cursor:default}',
      '.dd-btn[data-tone="primary"]{border-color:var(--dsw-alias-brand-primary);color:var(--dsw-alias-brand-primary)}',
      '.dd-table{width:100%;border-collapse:collapse}',
      '.dd-table th,.dd-table td{text-align:left;vertical-align:top;padding:8px 10px;',
      'border-bottom:1px solid var(--dsw-alias-border-l1)}',
      '.dd-table th{font-size:11px;font-weight:600;letter-spacing:.03em;text-transform:uppercase;',
      'color:var(--dsw-alias-label-secondary)}',
      '.dd-id{font-weight:600;font-family:ui-monospace,Consolas,monospace}',
      '.dd-line{font-size:11px;color:var(--dsw-alias-label-secondary);margin-top:2px;word-break:break-all}',
      '.dd-mono{font-family:ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}',
      '.dd-badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;',
      'border:1px solid currentColor;white-space:nowrap}',
      '.dd-actions{display:flex;gap:6px;flex-wrap:wrap}',
      '.dd-err{margin:0 0 12px;padding:9px 12px;border-radius:8px;font-size:12px;',
      'background:rgba(200,54,44,.12);color:var(--dsw-alias-state-error-primary)}',
      '.dd-pre{max-height:240px;overflow:auto;margin:6px 0 10px;padding:8px 10px;border-radius:8px;',
      'font-family:ui-monospace,Consolas,monospace;font-size:11px;line-height:1.45;',
      'white-space:pre-wrap;word-break:break-word;background:var(--dsw-alias-interactive-bg-hover)}',
      '.dd-shadow{border-color:var(--dsw-alias-state-warn-primary);color:var(--dsw-alias-state-warn-primary)}',
      '.dd-ok{color:var(--dsw-alias-state-success-primary)}',
      '.dd-bad{color:var(--dsw-alias-state-error-primary)}',
      '.dd-warn{color:var(--dsw-alias-state-warn-primary)}',
      '.dd-idle{color:var(--dsw-alias-state-idle-primary)}',
      '.dd-hint{font-size:11px;color:var(--dsw-alias-label-secondary);margin-top:14px;line-height:1.9}',
    ].join('')

    /**
     * 把 Host 路由解析成绝对 URL：跟随页面自己的 base，反向代理挂到子目录时也能用。
     * @param path - 相对 Host 根的路径（如 `data-daily/api/state`）。
     * @returns 可 fetch 的 URL
     */
    function apiUrl(path) {
      let base = 'http://dsh.internal/'
      try {
        if (typeof document !== 'undefined' && typeof document.baseURI === 'string') base = document.baseURI
        else if (typeof window !== 'undefined' && window.location) base = window.location.href
      } catch {
        // 用占位 base：fetch 会失败，页面显示错误态
      }
      try {
        return new URL(path, new URL('.', base)).href
      } catch {
        return path
      }
    }

    /** 读调度器状态快照。 */
    async function fetchState(signal) {
      const res = await fetch(apiUrl('data-daily/api/state'), {
        credentials: 'same-origin',
        headers: { accept: 'application/json' },
        signal,
      })
      if (!res.ok) throw new Error('HTTP ' + res.status)
      return res.json()
    }

    /** 读某任务最近一次运行的输出尾部。 */
    async function fetchLog(taskId, signal) {
      const url = apiUrl('data-daily/api/log') + '?task=' + encodeURIComponent(taskId) + '&bytes=' + TAIL_BYTES
      const res = await fetch(url, { credentials: 'same-origin', signal })
      if (!res.ok) return ''
      return res.text()
    }

    /** 发一个动作（run / pause / resume / reload）。 */
    async function sendAction(action, taskId) {
      const body = new URLSearchParams()
      body.set('action', action)
      if (taskId) body.set('task', taskId)
      const res = await fetch(apiUrl('data-daily/api/action'), {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          accept: 'application/json',
          'content-type': 'application/x-www-form-urlencoded;charset=UTF-8',
        },
        body: body.toString(),
      })
      const payload = await res.json().catch(() => null)
      if (!res.ok || (payload && payload.ok === false)) {
        throw new Error((payload && (payload.error || payload.note)) || 'HTTP ' + res.status)
      }
      return payload
    }

    /** 状态徽标：running / paused / armed / disabled。 */
    function stateOf(task) {
      if (task.enabled === false) return 'disabled'
      if (task.paused) return 'paused'
      if (task.running) return 'running'
      return 'armed'
    }

    /** 上次运行的语义色。 */
    function lastTone(lastRun) {
      const status = lastRun && lastRun.status
      if (status === 'success') return 'ok'
      if (status === 'failed' || status === 'timeout' || status === 'spawn_error') return 'bad'
      // skipped_memory（DEF-20261118-07）：被内存守卫拒绝 ≠ 业务失败 ⇒ 黄，不是红
      if (status === 'skipped' || status === 'blocked' || status === 'skipped_memory') return 'warn'
      return 'idle'
    }

    /**
     * 一条任务：主行 + 可展开的「最近输出」。
     * @param props - task / t / onAction / busy
     */
    function TaskRow(props) {
      const t = props.t
      const task = props.task
      const state = stateOf(task)
      const tone = lastTone(task.lastRun)
      const [open, setOpen] = React.useState(false)
      const [output, setOutput] = React.useState(null)
      const [logError, setLogError] = React.useState(null)

      React.useEffect(() => {
        if (!open) return undefined
        let alive = true
        const signal = typeof AbortController === 'function' ? new AbortController() : undefined
        fetchLog(task.id, signal && signal.signal)
          .then((text) => {
            if (alive) setOutput(text)
          })
          .catch((error) => {
            if (alive) setLogError(String(error))
          })
        return () => {
          alive = false
          if (signal) signal.abort()
        }
      }, [open, task.id, task.lastRun && task.lastRun.endedAtLocal])

      const counters = task.counters || {}
      const last = task.lastRun
      const stateText = {
        armed: t('armed'),
        running: t('running'),
        paused: t('pausedState'),
        disabled: t('disabled'),
      }[state]
      const stateClass = { armed: 'dd-ok', running: 'dd-warn', paused: 'dd-warn', disabled: 'dd-idle' }[state]

      return h(
        React.Fragment,
        null,
        h(
          'tr',
          null,
          h(
            'td',
            null,
            h('div', { className: 'dd-id' }, task.id),
            h('div', { className: 'dd-line' }, task.title),
            task.probe
              ? h(
                  'div',
                  { className: 'dd-line' },
                  h('span', { className: 'dd-badge dd-shadow' }, t('shadowBadge')),
                  task.realTask ? h('span', null, [' 对应 Windows 任务 ' + task.realTask]) : null,
                )
              : null,
            h('div', { className: 'dd-line dd-mono' }, [task.command.exe].concat(task.command.args).join(' ')),
            h('div', { className: 'dd-line' }, ['cwd ', task.command.cwd]),
          ),
          h(
            'td',
            null,
            h('div', null, task.schedule),
            h('div', { className: 'dd-line' }, [t('next'), ' ', task.nextFireLocal]),
            task.lastMissed
              ? h('div', { className: 'dd-line dd-warn' }, [t('missed'), ' ', String(task.lastMissed), ' ', t('times')])
              : null,
          ),
          h('td', null, h('span', { className: 'dd-badge ' + stateClass }, stateText)),
          h(
            'td',
            null,
            last
              ? h(
                  'div',
                  null,
                  h('span', { className: 'dd-' + tone }, last.status),
                  h('span', { className: 'dd-line' }, [' rc=' + (last.exitCode === null ? '—' : last.exitCode)]),
                  h('div', { className: 'dd-line dd-mono' }, ['trigger=' + last.trigger + ' · ' + (last.durationMs === null ? '—' : last.durationMs + ' ms')]),
                  h('div', { className: 'dd-line' }, [last.endedAtLocal || last.atLocal || '']),
                  last.note ? h('div', { className: 'dd-line dd-warn' }, last.note) : null,
                )
              : h('span', { className: 'dd-line' }, t('never')),
            h(
              'button',
              {
                type: 'button',
                className: 'dd-btn',
                style: { marginTop: '6px' },
                onClick: () => setOpen(!open),
                'aria-expanded': open ? 'true' : 'false',
              },
              t('output'),
            ),
          ),
          h(
            'td',
            { className: 'dd-mono' },
            [counters.success || 0, counters.fail || 0, counters.timeout || 0, counters.skipped || 0].join(' / '),
          ),
          h(
            'td',
            null,
            h(
              'div',
              { className: 'dd-actions' },
              h(
                'button',
                {
                  type: 'button',
                  className: 'dd-btn',
                  'data-tone': 'primary',
                  disabled: props.busy || task.running,
                  onClick: () => props.onAction('run', task.id),
                },
                t('run'),
              ),
              h(
                'button',
                {
                  type: 'button',
                  className: 'dd-btn',
                  disabled: props.busy,
                  onClick: () => props.onAction(task.paused ? 'resume' : 'pause', task.id),
                },
                task.paused ? t('resume') : t('pause'),
              ),
            ),
          ),
        ),
        open
          ? h(
              'tr',
              null,
              h(
                'td',
                { colSpan: 6 },
                logError
                  ? h('div', { className: 'dd-err' }, logError)
                  : h('pre', { className: 'dd-pre' }, output === null ? t('loading') : output || t('noOutput')),
                h('div', { className: 'dd-line dd-mono' }, last && last.logPath ? last.logPath : ''),
              ),
            )
          : null,
      )
    }

    /**
     * 整页仪表盘：读 Host 状态、渲染表格、发动作。
     * @param props - 槽位注入的 `t`（locale 命名空间 data-daily）
     */
    function DataDailyPage(props) {
      const t = typeof props.t === 'function' ? props.t : (key) => zh[key] || key
      const [snap, setSnap] = React.useState(null)
      const [error, setError] = React.useState(null)
      const [busy, setBusy] = React.useState(false)

      const load = React.useCallback(() => {
        const signal = typeof AbortController === 'function' ? new AbortController() : undefined
        fetchState(signal && signal.signal)
          .then((data) => {
            setSnap(data)
            setError(null)
          })
          .catch((cause) => setError(String(cause)))
        return () => {
          if (signal) signal.abort()
        }
      }, [])

      React.useEffect(() => {
        const cancel = load()
        const timer = setInterval(load, POLL_MS)
        return () => {
          clearInterval(timer)
          cancel()
        }
      }, [load])

      const onAction = React.useCallback(
        (action, taskId) => {
          setBusy(true)
          sendAction(action, taskId)
            .then(() => {
              setError(null)
              load()
            })
            .catch((cause) => setError(t('actionFailed') + ': ' + String(cause)))
            .finally(() => setBusy(false))
        },
        [load, t],
      )

      const head = h(
        'div',
        { className: 'dd-head' },
        h('h1', { className: 'dd-h1' }, t('title')),
        h('span', { className: 'dd-sub' }, t('subtitle')),
        h(
          'span',
          { className: 'dd-bar' },
          h('button', { type: 'button', className: 'dd-btn', onClick: () => load() }, t('refresh')),
          h(
            'button',
            {
              type: 'button',
              className: 'dd-btn',
              disabled: busy,
              onClick: () => onAction('reload'),
            },
            t('reload'),
          ),
        ),
      )

      if (snap === null) {
        return h(
          'div',
          { className: 'dd-page' },
          head,
          error
            ? h(
                'div',
                { className: 'dd-err' },
                [t('failed') + ': ' + error, ' '],
                h('button', { type: 'button', className: 'dd-btn', onClick: () => load() }, t('retry')),
              )
            : h('div', { className: 'dd-sub' }, t('loading')),
        )
      }

      const tasks = Array.isArray(snap.tasks) ? snap.tasks : []
      return h(
        'div',
        { className: 'dd-page' },
        head,
        h(
          'div',
          { className: 'dd-meta' },
          [t('updated') + ' ' + (snap.generatedAtLocal || '')],
          h('br'),
          [t('definition') + ' '],
          h('code', null, snap.tasksFile),
          h('br'),
          [t('stateDir') + ' '],
          h('code', null, snap.stateDir),
        ),
        error ? h('div', { className: 'dd-err' }, error) : null,
        snap.loadError ? h('div', { className: 'dd-err' }, [t('loadError') + ': ' + snap.loadError]) : null,
        h(
          'table',
          { className: 'dd-table' },
          h(
            'thead',
            null,
            h(
              'tr',
              null,
              h('th', { style: { width: '30%' } }, t('colTask')),
              h('th', { style: { width: '15%' } }, t('colSchedule')),
              h('th', { style: { width: '8%' } }, t('colState')),
              h('th', { style: { width: '25%' } }, t('colLast')),
              h('th', null, t('colCounters')),
              h('th', { style: { width: '12%' } }, t('colActions')),
            ),
          ),
          h(
            'tbody',
            null,
            tasks.length === 0
              ? h('tr', null, h('td', { colSpan: 6, className: 'dd-line' }, t('empty')))
              : tasks.map((task) =>
                  h(TaskRow, { key: task.id, task, t, onAction, busy }),
                ),
          ),
        ),
      )
    }

    /** 左侧栏面板图标：小日历 + 箭头（纯装饰，无障碍标签由侧栏提供）。 */
    function PanelIcon(props) {
      const size = props && props.size ? props.size : 18
      return h(
        'svg',
        {
          width: size,
          height: size,
          viewBox: '0 0 24 24',
          fill: 'none',
          stroke: 'currentColor',
          strokeWidth: 1.7,
          strokeLinecap: 'round',
          strokeLinejoin: 'round',
          'aria-hidden': true,
        },
        h('rect', { x: 3, y: 5, width: 18, height: 16, rx: 3 }),
        h('path', { d: 'M3 10h18' }),
        h('path', { d: 'M8 3v4M16 3v4' }),
        h('path', { d: 'M8 15l3 3 5-5' }),
      )
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => {
          try {
            return ctx.locale.register(NS, { zh, en })
          } catch {
            return () => {}
          }
        }, 'dsh-data-daily-ui: dictionaries')

        ctx.effect(() => {
          const tag = document.createElement('style')
          tag.dataset.plugin = '@local/dsh-data-daily-ui'
          tag.textContent = CSS
          document.head.append(tag)
          return () => {
            tag.remove()
          }
        }, 'dsh-data-daily-ui: styles')

        const t = ctx.locale.bind(NS)

        // 左侧栏「面板列表」一行：点击 ⇒ ctx.layout.selectPanel('data-daily')
        ctx.slots.inject('sidebar.panellist', () =>
          ctx.slots.register(
            {
              name: 'sidebar.panellist',
              id: PANEL_ID,
              order: 14,
              locale: NS,
              label: () => t('panel'),
            },
            PanelIcon,
          ),
        )

        // 主区整页：entryKey 与面板 id 相同，选中时渲染
        ctx.slots.inject('main', () =>
          ctx.slots.register(
            {
              name: 'main',
              key: PANEL_ID,
              locale: NS,
            },
            DataDailyPage,
          ),
        )
      },
    }
  },
})
