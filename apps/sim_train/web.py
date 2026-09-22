"""本地 Web 控制台：使用者的界面形态（与 CLI / 控制台共用 console.dispatch 语义）

设计要点（AGENTS.md「产品方向」）：
- 人机双接口：本模块是**人读视图**的另一种载体；机器接口仍是 CLI 的 --json；
- 复用同一套核心：命令语义全部走 console.dispatch，界面层零业务逻辑；
- 无内存缓存：每个请求从磁盘重新 load 会话，与 CLI 行为一致 —— 使用者在网页上操作、
  Agent 在 CLI 上操作，两边看到的永远是同一份状态，不存在互相覆盖；
- 只监听回环地址，所有 API 带 CORS 头（便于被 DSH 侧边栏的内嵌浏览器 iframe 加载）。
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import console, errors, journal
from .session import Session

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>sim_train 控制台</title>
<style>
 :root{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e6e8ee;--dim:#8b93a7;
        --up:#e5484d;--down:#2f9e6b;--accent:#4c8dff;--warn:#f0a13a}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--fg);
      font:13px/1.5 "Segoe UI","Microsoft YaHei",system-ui,sans-serif}
 header{display:flex;gap:10px;align-items:center;padding:10px 14px;border-bottom:1px solid var(--line);
        position:sticky;top:0;background:var(--bg);z-index:5;flex-wrap:wrap}
 h1{font-size:14px;margin:0;font-weight:600}
 select,input,button{font:inherit;color:var(--fg);background:#1d2129;border:1px solid var(--line);
        border-radius:6px;padding:5px 9px}
 button{cursor:pointer}button:hover{border-color:var(--accent)}
 button.p{background:#20304f;border-color:#2d4470}
 button.d{background:#3a2226;border-color:#5a2d33}
 #wrap{display:grid;grid-template-columns:1fr 1fr;gap:12px;padding:12px;align-items:start}
 @media(max-width:900px){#wrap{grid-template-columns:1fr}}
 .card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-bottom:12px}
 .card h2{font-size:12px;margin:0 0 8px;color:var(--dim);font-weight:600;letter-spacing:.4px}
 table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
 th,td{padding:4px 6px;text-align:right;border-bottom:1px solid #1f2430;white-space:nowrap}
 th:first-child,td:first-child{text-align:left}
 th{color:var(--dim);font-weight:500;font-size:12px}
 .up{color:var(--up)}.down{color:var(--down)}.dim{color:var(--dim)}
 .kv{display:grid;grid-template-columns:auto 1fr auto 1fr;gap:4px 10px}
 .kv b{font-weight:600;color:var(--fg)}
 .kv span{color:var(--dim)}
 .row{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;align-items:center}
 input[type=number]{width:110px}
 .tag{display:inline-block;padding:1px 6px;border-radius:20px;font-size:11px;border:1px solid var(--line)}
 .tag.w{color:var(--warn);border-color:#5a4520}
 .tag.s{color:var(--up);border-color:#5a2d33}
 .tag.flat{color:var(--dim)}
 .actor-user{color:var(--accent)}.actor-agent{color:var(--warn)}
 #log{max-height:230px;overflow:auto;font-size:12px}
 #log div{padding:3px 0;border-bottom:1px solid #1f2430}
 #toast{position:fixed;right:14px;bottom:14px;background:#20242e;border:1px solid var(--line);
        border-radius:8px;padding:8px 12px;display:none;max-width:60vw}
</style></head><body>
<header>
  <h1>sim_train 控制台</h1>
  <select id="sess"></select>
  <span class="dim" id="sessinfo"></span>
  <span style="flex:1"></span>
  <span class="dim" id="beat">自动刷新中…</span>
  <button onclick="refresh()">刷新</button>
</header>
<div id="wrap">
  <div>
    <div class="card"><h2>账户 / 状态</h2><div class="kv" id="acct"></div></div>
    <div class="card"><h2>最近 K 线</h2><div id="bars"></div></div>
    <div class="card"><h2>成交</h2><div id="trades"></div></div>
  </div>
  <div>
    <div class="card"><h2>操作台</h2>
      <div class="row">
        <button class="p" onclick="send('n 1')">推进 1 根</button>
        <button class="p" onclick="send('n 5')">推进 5 根</button>
        <button class="p" onclick="send('st')">刷新状态</button>
      </div>
      <div class="row">
        <input type="number" id="qty" value="100" step="100">
        <button onclick="send('b ' + val('qty'))">买入(股)</button>
        <button class="d" onclick="send('s ' + val('qty'))">卖出(股)</button>
      </div>
      <div class="row">
        <input type="number" id="amt" value="300000" step="10000">
        <button onclick="send('ba ' + val('amt'))">按金额买入</button>
      </div>
      <div class="row">
        <button onclick="send('f')">结算并锁定</button>
        <button onclick="send('r')">同行情重练</button>
        <button onclick="send('rep')">对比报表</button>
        <button onclick="send('bars 20')">看 20 根</button>
      </div>
      <div class="row">
        <input id="cmd" style="flex:1" placeholder="也可以直接敲命令：n 5 / b 100 / ba 300000 / s 100 / f / r / rep">
        <button onclick="runCmd()">执行</button>
      </div>
    </div>
    <div class="card"><h2>尝试对比</h2><div id="report"></div></div>
    <div class="card"><h2>操作台账（谁做了什么）</h2><div id="log"></div></div>
  </div>
</div>
<div id="toast"></div>
<script>
var cur = null, timer = null, lastMsg = '';
function el(i){ return document.getElementById(i); }
function val(i){ var e = el(i); return e ? e.value : ''; }
function runCmd(){ var v = val('cmd'); el('cmd').value = ''; send(v); }
function esc(s){ return String(s == null ? '' : s).replace(/[&<>]/g, function(c){
  return c === '&' ? '&amp;' : c === '<' ? '&lt;' : '&gt;'; }); }
function num(v, d){ if(v === null || v === undefined) return '-';
  return Number(v).toLocaleString('zh-CN', {minimumFractionDigits:d||0, maximumFractionDigits:d||2}); }
function pct(v){ if(v === null || v === undefined) return '-';
  return (v >= 0 ? '+' : '') + (v * 100).toFixed(2) + '%'; }
function cls(v){ return v > 0 ? 'up' : (v < 0 ? 'down' : 'dim'); }
function toast(m){ var t = el('toast'); t.textContent = m; t.style.display = 'block';
  clearTimeout(t._h); t._h = setTimeout(function(){ t.style.display = 'none'; }, 3500); }
function get(p){ return fetch(p).then(function(r){ return r.json(); }); }
function post(p, body){ return fetch(p, {method:'POST', headers:{'Content-Type':'application/json'},
  body: JSON.stringify(body)}).then(function(r){ return r.json(); }); }

function render(d){
  var st = d.status, cfg = d.session || {};
  el('sessinfo').textContent = (cfg.code||'') + '  ' + (cfg.freq||'') + '  ' +
    (cfg.start||'') + '~' + (cfg.end||'');
  var opts = d.sessions.map(function(n){
    return '<option value="' + esc(n) + '"' + (n === d.current ? ' selected' : '') + '>' + esc(n) + '</option>';
  }).join('');
  if(el('sess').innerHTML !== opts) el('sess').innerHTML = opts;

  var state = st.finished ? '已结算' : (st.clock ? '进行中' : '未开始');
  var flags = (st.flags && st.flags.length) ? ' <span class="tag s">' + esc(st.flags.join('/')) + '</span>' : '';
  el('acct').innerHTML =
    '<span>尝试</span><b>第 ' + st.attempt + ' 次 · ' + state + '</b>' +
    '<span>时钟</span><b>' + esc(st.clock || '-') + '</b>' +
    '<span>进度</span><b>' + st.revealed + '/' + st.total_bars + ' 根' + flags + '</b>' +
    '<span>现金</span><b>' + num(st.cash, 2) + '</b>' +
    '<span>持仓</span><b>' + num(st.qty) + ' 股（可卖 ' + num(st.sellable) + '）</b>' +
    '<span>均价</span><b>' + num(st.avg_cost, 4) + '</b>' +
    '<span>最新价</span><b>' + num(st.last_close, 2) + '</b>' +
    '<span>总资产</span><b>' + num(st.equity, 2) + '</b>' +
    '<span>收益</span><b class="' + cls(st.return) + '">' + pct(st.return) + '</b>';

  var bh = '', prev = null;
  d.bars.forEach(function(b){
    var c = (prev && b.close && prev) ? (b.close / prev - 1) : 0; prev = b.close;
    bh += '<tr><td>' + esc(b.time) + '</td><td>' + num(b.open, 2) + '</td><td>' + num(b.high, 2) +
      '</td><td>' + num(b.low, 2) + '</td><td class="' + cls(c) + '">' + num(b.close, 2) +
      '</td><td>' + num(b.vol) + '</td><td class="dim">' + esc((b.flags||[]).join('/')) + '</td></tr>';
  });
  el('bars').innerHTML = '<table><thead><tr><th>时间</th><th>开</th><th>高</th><th>低</th><th>收</th>' +
    '<th>量</th><th>标记</th></tr></thead><tbody>' + bh + '</tbody></table>';

  var th = d.trades.map(function(t){
    var buy = t.side === 'buy';
    return '<tr><td>' + esc(t.time) + '</td><td class="' + (buy ? 'up' : 'down') + '">' +
      (buy ? '买入' : '卖出') + '</td><td>' + num(t.qty) + '</td><td>' + num(t.price, 4) +
      '</td><td>' + num(t.fee, 2) + '</td><td class="' + cls(t.pnl) + '">' +
      (t.pnl === undefined ? '-' : num(t.pnl, 2)) + '</td></tr>';
  }).join('');
  el('trades').innerHTML = th ? '<table><thead><tr><th>时间</th><th>方向</th><th>数量</th><th>价格</th>' +
    '<th>费用</th><th>盈亏</th></tr></thead><tbody>' + th + '</tbody></table>' : '<span class="dim">（暂无成交）</span>';

  var rh = d.report.map(function(r){
    return '<tr><td>' + r.attempt + '</td><td>' + esc((r.period||[]).join(' ~ ')) + '</td><td>' + r.bars +
      '</td><td class="' + cls(r['return']) + '">' + pct(r['return']) + '</td><td>' + pct(r.buy_hold) +
      '</td><td>' + pct(r.excess) + '</td><td>' + (r.live ? '进行中' : '已结算') + '</td></tr>';
  }).join('');
  el('report').innerHTML = rh ? '<table><thead><tr><th>次</th><th>区间</th><th>根数</th><th>收益</th>' +
    '<th>买入持有</th><th>超额</th><th>状态</th></tr></thead><tbody>' + rh + '</tbody></table>'
    : '<span class="dim">（尚无记录）</span>';

  var lh = d.journal.slice().reverse().map(function(e){
    return '<div><span class="dim">' + esc(e.ts) + '</span> ' +
      '<span class="actor-' + esc(e.actor) + '">' + (e.actor === 'agent' ? 'Agent' : '使用者') + '</span>' +
      ' <span class="dim">[' + esc(e.source) + ']</span> ' + esc(e.cmd) +
      (e.ok ? ' <span class="dim">→ ' + esc(e.summary) + '</span>'
            : ' <span class="up">✗ ' + esc(e.summary) + '</span>') + '</div>';
  }).join('');
  el('log').innerHTML = lh || '<span class="dim">（暂无记录）</span>';
}

function refresh(){
  var q = cur ? ('?session=' + encodeURIComponent(cur)) : '';
  return get('/api/state' + q).then(function(j){
    if(!j.ok){ toast('读取失败：' + (j.error && j.error.message || '')); return; }
    cur = j.data.current; render(j.data);
    el('beat').textContent = '自动刷新 · ' + new Date().toLocaleTimeString('zh-CN');
  }).catch(function(e){ el('beat').textContent = '服务未响应'; });
}
function send(cmd){
  if(!cmd){ toast('命令为空'); return; }
  post('/api/cmd', {cmd: cmd, session: cur}).then(function(j){
    if(!j.ok){ toast('✗ ' + (j.error && j.error.message || '失败')); }
    else { toast('✓ ' + j.message); lastMsg = j.message; }
    return refresh();
  });
}
el('sess').addEventListener('change', function(){
  cur = el('sess').value;
  post('/api/select', {name: cur}).then(refresh);
});
el('cmd').addEventListener('keydown', function(e){ if(e.key === 'Enter') runCmd(); });
refresh(); timer = setInterval(refresh, 1500);
</script></body></html>
"""


def _session_payload(name=None):
    """一次请求的完整状态快照（每个请求都从磁盘重载，无内存缓存）"""
    current = name or Session.current_name()
    sessions = Session.list_sessions()
    if current is None and sessions:
        current = sessions[0]
    if current is None:
        return {"current": None, "sessions": [], "session": None, "status": None,
                "bars": [], "trades": [], "report": [], "journal": journal.read(limit=30)}
    s = Session.load(current)
    try:
        st = s.status()
        bars = []
        for b in s.recent_bars(limit=20):
            bars.append({"time": str(b["time"]), "open": b["open"], "high": b["high"],
                         "low": b["low"], "close": b["close"], "vol": b["vol"],
                         "flags": s.bar_flags(b)})
        cfg = s.cfg
        payload = {
            "current": current, "sessions": sessions,
            "session": {"name": cfg.code and current or current, "code": cfg.code, "freq": cfg.freq,
                        "start": cfg.start, "end": cfg.end, "capital": cfg.capital},
            "status": st, "bars": bars, "trades": s.trades(), "report": s.report_rows(),
            "journal": journal.read(limit=30, session=current),
        }
    finally:
        s.close()
    return payload


def _run_cmd(text, session_name=None):
    """执行一条命令：语义走 console.dispatch，成功/失败都记台账"""
    name = session_name or Session.current_name()
    if not name:
        return {"ok": False, "error": {"code": "no_session", "message": "没有当前会话"}}
    s = Session.load(name)
    try:
        msg, _extra = console.dispatch(s, text, None)
        summary = msg
        journal.record(name, text, ok=True, summary=summary, source="web")
        return {"ok": True, "message": msg}
    except errors.SimError as e:
        journal.record(name, text, ok=False, summary=str(e), source="web")
        return {"ok": False, "error": {"code": e.code, "message": str(e)}}
    except (ValueError, IndexError) as e:
        journal.record(name, text, ok=False, summary=str(e), source="web")
        return {"ok": False, "error": {"code": "bad_args", "message": str(e)}}
    finally:
        s.close()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "sim_train-web/0.4"

    def log_message(self, fmt, *args):  # 精简日志
        print("  [web] " + (fmt % args))

    def _send(self, obj, status=200, ctype="application/json; charset=utf-8"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(b"", ctype="text/plain")

    def do_GET(self):
        path = self.path.split("?")[0]
        query = {}
        if "?" in self.path:
            for kv in self.path.split("?", 1)[1].split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    query[k] = v
        if path in ("/", "/index.html"):
            self._send(PAGE.encode("utf-8"), ctype="text/html; charset=utf-8")
        elif path == "/api/state":
            try:
                self._send({"ok": True, "data": _session_payload(query.get("session"))})
            except Exception as e:
                self._send({"ok": False, "error": {"code": "internal", "message": str(e)}})
        elif path == "/api/journal":
            self._send({"ok": True, "data": {"entries": journal.read(
                since=query.get("since"), limit=int(query.get("limit", 100)),
                session=query.get("session"))}})
        else:
            self._send({"ok": False, "error": {"code": "not_found", "message": path}}, status=404)

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if path == "/api/cmd":
            self._send(_run_cmd(str(body.get("cmd", "")), body.get("session")))
        elif path == "/api/select":
            name = body.get("name")
            try:
                Session.load(name).set_current()
                self._send({"ok": True})
            except FileNotFoundError as e:
                self._send({"ok": False, "error": {"code": "not_found", "message": str(e)}})
        else:
            self._send({"ok": False, "error": {"code": "not_found", "message": path}}, status=404)


def serve(host="127.0.0.1", port=8770, quiet=False):
    httpd = ThreadingHTTPServer((host, port), _Handler)
    httpd.daemon_threads = True
    url = f"http://{host}:{port}/"
    if not quiet:
        print(f"sim_train Web 控制台已启动：{url}")
        print("（本页只监听回环地址；可开在 DSH 侧边栏的内嵌浏览器或系统浏览器窗口里）")
        print("Ctrl+C 停止。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
    return url
