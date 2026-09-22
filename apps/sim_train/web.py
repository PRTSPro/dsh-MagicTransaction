"""本地 Web 控制台：使用者的界面形态（与 CLI / 控制台共用 console.dispatch 语义）

设计要点（AGENTS.md「产品方向」）：
- 人机双接口：本模块是**人读视图**的另一种载体；机器接口仍是 CLI 的 --json；
- 复用同一套核心：命令语义全部走 console.dispatch，界面层零业务逻辑；
- 无内存缓存：每个请求从磁盘重新 load 会话 —— 使用者在网页上操作、Agent 在 CLI 上操作，
  两边看到的永远是同一份状态；
- **一致性（v0.5.0）**：每个响应带 rev；POST /api/cmd 校验前端带来的 rev，
  过期即 409 conflict 并附最新快照（前端刷新后重试）；落盘的最终保证在 Session.save 的 CAS；
- **安全（v0.5.0）**：只监听回环 ≠ 安全 —— 本机任何进程都能打这个端口，故 /api/* 一律要求
  令牌（auth.py，头 X-Sim-Token / Bearer / ?token=）；页面本身不含数据，可无令牌加载；
- **感知（v0.5.0）**：台账条目带 seq，页面把「上次看之后的新操作」高亮出来，
  Agent 侧对应 sim_train watch（人操作 → Agent 被唤醒）。
"""
import functools
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from . import auth, console, errors, journal
from .session import Session

# 请求串行化：控制台是单用户，用「排队」换稳定性 —— 消除 duckdb 连接/目录枚举的跨线程并发
_REQ_LOCK = threading.RLock()
_LIST_CACHE = {"at": 0.0, "names": []}
APPS_ROOT = Path(__file__).resolve().parents[1]


def _serialized(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        with _REQ_LOCK:
            return fn(*a, **kw)
    return wrapper


def _sessions_cached(ttl=2.0):
    """会话列表 2 秒缓存：页面每 1.5 秒轮询一次，没必要每次都扫目录"""
    now = time.monotonic()
    if now - _LIST_CACHE["at"] > ttl:
        _LIST_CACHE["names"] = Session.list_sessions()
        _LIST_CACHE["at"] = now
    return list(_LIST_CACHE["names"])

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>sim_train 控制台</title>
<style>
 :root{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e6e8ee;--dim:#8b93a7;
        --up:#e5484d;--down:#2f9e6b;--accent:#4c8dff;--warn:#f0a13a;--new:#4c8dff}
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
 .tag.n{color:var(--accent);border-color:#2d4470}
 .actor-user{color:var(--accent)}.actor-agent{color:var(--warn)}
 #log{max-height:260px;overflow:auto;font-size:12px}
 #log div{padding:3px 0 3px 6px;border-bottom:1px solid #1f2430;border-left:2px solid transparent}
 #log div.fresh{border-left-color:var(--new);background:#141a26}
 #toast{position:fixed;right:14px;bottom:14px;background:#20242e;border:1px solid var(--line);
        border-radius:8px;padding:8px 12px;display:none;max-width:60vw}
</style></head><body>
<header>
  <h1>sim_train 控制台</h1>
  <select id="sess"></select>
  <span class="dim" id="sessinfo"></span>
  <span class="tag flat" id="revbadge">rev -</span>
  <span class="tag flat" id="seqbadge">seq -</span>
  <span style="flex:1"></span>
  <span class="dim" id="beat">连接中…</span>
  <button onclick="refresh()">刷新</button>
</header>
<div id="wrap">
  <div>
    <div class="card" id="authcard" style="display:none">
      <h2>需要访问令牌</h2>
      <div class="row">
        <input id="tok" style="flex:1" placeholder="粘贴 web_token.txt 里的令牌">
        <button class="p" onclick="setToken()">使用</button>
      </div>
      <div class="dim">令牌文件：apps/sim_train/data/web_token.txt；Agent 可用 sim_train serve --token 打印</div>
    </div>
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
    <div class="card"><h2>操作台账（谁做了什么）<span class="dim" id="newtag"></span></h2><div id="log"></div></div>
  </div>
</div>
<div id="toast"></div>
<script>
var cur = null, timer = null, REV = null, lastSeq = null, TOKEN = null;
(function(){
  var m = /[?&]token=([^&]+)/.exec(location.search || '');
  if(m) TOKEN = decodeURIComponent(m[1]);
})();
function el(i){ return document.getElementById(i); }
function val(i){ var e = el(i); return e ? e.value : ''; }
function runCmd(){ var v = val('cmd'); if(v) el('cmd').value = ''; send(v); }
function esc(s){ return String(s == null ? '' : s).replace(/[&<>]/g, function(c){
  return c === '&' ? '&amp;' : c === '<' ? '&lt;' : '&gt;'; }); }
function num(v, d){ if(v === null || v === undefined) return '-';
  return Number(v).toLocaleString('zh-CN', {minimumFractionDigits:d||0, maximumFractionDigits:d||2}); }
function pct(v){ if(v === null || v === undefined) return '-';
  return (v >= 0 ? '+' : '') + (v * 100).toFixed(2) + '%'; }
function cls(v){ return v > 0 ? 'up' : (v < 0 ? 'down' : 'dim'); }
function toast(m){ var t = el('toast'); t.textContent = m; t.style.display = 'block';
  clearTimeout(t._h); t._h = setTimeout(function(){ t.style.display = 'none'; }, 4000); }
function setToken(){ TOKEN = val('tok').trim(); if(!TOKEN){ toast('令牌为空'); return; }
  el('authcard').style.display = 'none'; refresh(); }
function needToken(){ el('authcard').style.display = 'block'; el('beat').textContent = '未授权'; }
function H(extra){ var h = extra || {}; if(TOKEN) h['X-Sim-Token'] = TOKEN; return h; }
function get(p){ return fetch(p, {headers: H()}).then(function(r){
  if(r.status === 401){ needToken(); throw new Error('unauthorized'); } return r.json(); }); }
function post(p, body){
  return fetch(p, {method:'POST', headers: H({'Content-Type':'application/json'}),
                   body: JSON.stringify(body)}).then(function(r){
    if(r.status === 401){ needToken(); throw new Error('unauthorized'); }
    return r.json().then(function(j){ j.__status = r.status; return j; }); });
}

function render(d){
  var st = d.status, cfg = d.session || {};
  el('authcard').style.display = 'none';
  if(st){ REV = st.rev; el('revbadge').textContent = 'rev ' + st.rev; }
  if(d.journal_seq !== undefined){ el('seqbadge').textContent = 'seq ' + d.journal_seq; }
  el('sessinfo').textContent = (cfg.code||'') + '  ' + (cfg.freq||'') + '  ' +
    (cfg.start||'') + '~' + (cfg.end||'');
  var opts = d.sessions.map(function(n){
    return '<option value="' + esc(n) + '"' + (n === d.current ? ' selected' : '') + '>' + esc(n) + '</option>';
  }).join('');
  if(el('sess').innerHTML !== opts) el('sess').innerHTML = opts;
  if(!st){ el('acct').innerHTML = '<span class="dim">（没有会话：用 CLI 跑 sim_train new，或在下面敲命令）</span>'; }

  var state = st ? (st.finished ? '已结算' : (st.clock ? '进行中' : '未开始')) : '-';
  var flags = (st && st.flags && st.flags.length) ? ' <span class="tag s">' + esc(st.flags.join('/')) + '</span>' : '';
  if(st) el('acct').innerHTML =
    '<span>尝试</span><b>第 ' + st.attempt + ' 次 · ' + state + '</b>' +
    '<span>时钟</span><b>' + esc(st.clock || '-') + '</b>' +
    '<span>进度</span><b>' + st.revealed + '/' + st.total_bars + ' 根' + flags + '</b>' +
    '<span>现金</span><b>' + num(st.cash, 2) + '</b>' +
    '<span>持仓</span><b>' + num(st.qty) + ' 股（可卖 ' + num(st.sellable) + '）</b>' +
    '<span>均价</span><b>' + num(st.avg_cost, 4) + '</b>' +
    '<span>最新价</span><b>' + num(st.last_close, 2) + '</b>' +
    '<span>总资产</span><b>' + num(st.equity, 2) + '</b>' +
    '<span>收益</span><b class="' + cls(st['return']) + '">' + pct(st['return']) + '</b>';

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

  var fresh = 0;
  var lh = d.journal.slice().reverse().map(function(e){
    var isNew = (lastSeq !== null && e.seq > lastSeq);
    if(isNew) fresh++;
    return '<div class="' + (isNew ? 'fresh' : '') + '">' +
      '<span class="dim">#' + (e.seq === undefined ? '-' : e.seq) + ' ' + esc(e.ts) + '</span> ' +
      '<span class="actor-' + esc(e.actor) + '">' + (e.actor === 'agent' ? 'Agent' : '使用者') + '</span>' +
      ' <span class="dim">[' + esc(e.source) + ']</span> ' + esc(e.cmd) +
      (e.rev === undefined || e.rev === null ? '' : ' <span class="dim">rev' + e.rev + '</span>') +
      (e.ok ? ' <span class="dim">→ ' + esc(e.summary) + '</span>'
            : ' <span class="up">✗ ' + esc(e.summary) + '</span>') + '</div>';
  }).join('');
  el('log').innerHTML = lh || '<span class="dim">（暂无记录）</span>';
  if(lastSeq !== null && fresh) el('newtag').textContent = '（新 ' + fresh + ' 条）';
  else el('newtag').textContent = '';
  if(d.journal && d.journal.length) lastSeq = d.journal[d.journal.length - 1].seq;
}

function refresh(){
  var q = cur ? ('?session=' + encodeURIComponent(cur)) : '';
  return get('/api/state' + q).then(function(j){
    if(!j.ok){ toast('读取失败：' + (j.error && j.error.message || '')); return; }
    cur = j.data.current; render(j.data);
    el('beat').textContent = '自动刷新 · ' + new Date().toLocaleTimeString('zh-CN');
  }).catch(function(e){ if(String(e.message) !== 'unauthorized') el('beat').textContent = '服务未响应'; });
}
function send(cmd){
  if(!cmd){ toast('命令为空'); return; }
  post('/api/cmd', {cmd: cmd, session: cur, rev: REV}).then(function(j){
    if(!j.ok){
      if(j.error && j.error.code === 'conflict'){
        toast('⚠ ' + j.error.message);
        if(j.data) render(j.data);
        return;
      }
      toast('✗ ' + (j.error && j.error.message || '失败'));
    } else { toast('✓ ' + j.message); }
    return refresh();
  }).catch(function(){});
}
el('sess').addEventListener('change', function(){
  cur = el('sess').value;
  post('/api/select', {name: cur}).then(refresh).catch(function(){});
});
el('cmd').addEventListener('keydown', function(e){ if(e.key === 'Enter') runCmd(); });
refresh(); timer = setInterval(refresh, 1500);
</script></body></html>
"""


@_serialized
def _session_payload(name=None):
    """一次请求的完整状态快照（每个请求都从磁盘重载会话文件，无内存缓存）"""
    current = name or Session.current_name()
    sessions = _sessions_cached()
    if current is None and sessions:
        current = sessions[0]
    if current is None:
        return {"current": None, "sessions": [], "session": None, "status": None,
                "bars": [], "trades": [], "report": [],
                "journal": journal.read(limit=30), "journal_seq": journal.last_seq()}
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
            "session": {"name": current, "code": cfg.code, "freq": cfg.freq,
                        "start": cfg.start, "end": cfg.end, "capital": cfg.capital},
            "status": st, "bars": bars, "trades": s.trades(), "report": s.report_rows(),
            "journal": journal.read(limit=30, session=current),
            "journal_seq": journal.last_seq(),
        }
    finally:
        s.close()
    return payload


def _current_rev(name):
    try:
        s = Session.load(name)
    except Exception:
        return None
    try:
        return s.rev
    finally:
        s.close()


@_serialized
def _run_cmd(text, session_name=None, rev=None):
    """执行一条命令 → (HTTP 状态码, 响应体)

    语义走 console.dispatch；成功/失败/冲突都记台账；
    rev 过期 → 409 + 最新快照（前端就地刷新后重试）。
    """
    name = session_name or Session.current_name()
    if not name:
        return 200, {"ok": False, "error": {"code": "no_session", "message": "没有当前会话"}}
    try:
        s = Session.load(name)
    except FileNotFoundError as e:
        return 200, {"ok": False, "error": {"code": "not_found", "message": str(e)}}
    try:
        s.check_rev(rev)
        msg, _extra = console.dispatch(s, text, None)
        entry = journal.record(name, text, ok=True, summary=msg, source="web", rev=s.rev)
        return 200, {"ok": True, "message": msg, "rev": s.rev, "seq": entry["seq"]}
    except errors.ConflictError as e:
        journal.record(name, text, ok=False, summary=str(e), source="web",
                       rev=_current_rev(name))
        return 409, {"ok": False, "error": {"code": e.code, "message": str(e)},
                     "data": _session_payload(name)}
    except errors.SimError as e:
        journal.record(name, text, ok=False, summary=str(e), source="web", rev=s.rev)
        return 200, {"ok": False, "error": {"code": e.code, "message": str(e)}}
    except (ValueError, IndexError) as e:
        journal.record(name, text, ok=False, summary=str(e), source="web", rev=s.rev)
        return 200, {"ok": False, "error": {"code": "bad_args", "message": str(e)}}
    finally:
        s.close()


@_serialized
def _journal_payload(query):
    return {"entries": journal.read(since=query.get("since"),
                                    limit=int(query.get("limit", 100)),
                                    session=query.get("session"),
                                    since_seq=query.get("since_seq"),
                                    actor=query.get("actor"), source=query.get("source")),
            "last_seq": journal.last_seq()}


class _Handler(BaseHTTPRequestHandler):
    # 单线程服务器：不能用 HTTP/1.1 keep-alive，否则一条长连接会把整个服务占死
    protocol_version = "HTTP/1.0"
    timeout = 30          # 客户端连上不发言也不会把服务器挂住
    server_version = "sim_train-web/0.5"

    def log_message(self, fmt, *args):  # 精简日志
        print("  [web] " + (fmt % args))

    # ---------- 基础设施 ----------
    def _query(self):
        out = {}
        if "?" in self.path:
            for kv in self.path.split("?", 1)[1].split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    out[k] = v
        return out

    def _auth_ok(self, query):
        server = self.server
        if not getattr(server, "sim_auth", True):
            return True
        token = getattr(server, "sim_token", None) or auth.load_token()
        return auth.check(self.headers, query.get("token"), token=token)

    def _send(self, obj, status=200, ctype="application/json; charset=utf-8"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Sim-Token, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _unauthorized(self):
        self._send({"ok": False, "error": {"code": "unauthorized",
                                           "message": "缺少或错误的访问令牌（sim_train serve --token 可打印）"}},
                   status=401)

    def do_OPTIONS(self):
        self._send(b"", ctype="text/plain")

    # ---------- 路由 ----------
    def do_GET(self):
        path = self.path.split("?")[0]
        query = self._query()
        if path in ("/", "/index.html"):
            self._send(PAGE.encode("utf-8"), ctype="text/html; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(b"", ctype="image/x-icon")
            return
        if not path.startswith("/api/"):
            self._send({"ok": False, "error": {"code": "not_found", "message": path}}, status=404)
            return
        if not self._auth_ok(query):
            self._unauthorized()
            return
        if path == "/api/state":
            try:
                self._send({"ok": True, "data": _session_payload(query.get("session"))})
            except Exception as e:
                self._send({"ok": False, "error": {"code": "internal", "message": str(e)}})
        elif path == "/api/journal":
            self._send({"ok": True, "data": _journal_payload(query)})
        elif path == "/api/whoami":
            self._send({"ok": True, "data": {"auth": True, "token": auth.mask(
                getattr(self.server, "sim_token", None) or auth.load_token())}})
        else:
            self._send({"ok": False, "error": {"code": "not_found", "message": path}}, status=404)

    def do_POST(self):
        path = self.path.split("?")[0]
        query = self._query()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if not path.startswith("/api/"):
            self._send({"ok": False, "error": {"code": "not_found", "message": path}}, status=404)
            return
        if not self._auth_ok(query):
            self._unauthorized()
            return
        if path == "/api/cmd":
            status, payload = _run_cmd(str(body.get("cmd", "")), body.get("session"),
                                       body.get("rev"))
            self._send(payload, status=status)
        elif path == "/api/select":
            name = body.get("name")
            try:
                Session.load(name).set_current()
                self._send({"ok": True})
            except FileNotFoundError as e:
                self._send({"ok": False, "error": {"code": "not_found", "message": str(e)}})
        else:
            self._send({"ok": False, "error": {"code": "not_found", "message": path}}, status=404)



# 单线程 HTTP 服务器（2026-09-22 稳定性实验）
# 服务多次以 0xC0000005 原生崩溃，faulthandler 显示崩在主线程空闲于 select()（内存损坏特征）。
# 请求处理此前已整体串行化（_REQ_LOCK），唯一剩下的并发就是 ThreadingHTTPServer 的每连接一线程。
# 代价：请求不再并行 —— 单用户控制台，1.5 秒轮询一次、毫秒级响应，可接受。
# 配套：_Handler.protocol_version = HTTP/1.0，否则浏览器长连接会占死单线程。
def make_server(host="127.0.0.1", port=8770, handler=None):
    return HTTPServer((host, port), handler or _Handler)

def serve_daemon(host="127.0.0.1", port=8770, use_auth=True, backoff=3.0):
    """看门狗：真正的服务跑在子进程里，崩了（含原生崩溃）自动拉起

    为什么需要：2026-09-22 实测服务出现过 0xC0000005 原生崩溃（整进程消失，Python 层无异常可捕）。
    控制台是常驻操作台，不能靠「崩了再手工启动」，故加一层守护进程。
    """
    args = [sys.executable, "-m", "sim_train", "serve", "--host", host, "--port", str(port)]
    if not use_auth:
        args.append("--no-auth")
    print("[watchdog] 守护启动 %s（子进程崩溃会自动重启）" % " ".join(args), flush=True)
    child = None
    try:
        while True:
            t0 = time.time()
            child = subprocess.Popen(args, cwd=str(APPS_ROOT))
            rc = child.wait()
            dt = time.time() - t0
            print("[watchdog] 子进程退出 rc=%s，存活 %.0f 秒，%.0f 秒后重启"
                  % (rc, dt, backoff), flush=True)
            child = None
            if rc == 0 and dt < 5:
                print("[watchdog] 视为正常停止，退出守护", flush=True)
                break
            time.sleep(backoff)
    except KeyboardInterrupt:
        print("\n[watchdog] 收到中断，停止子进程与守护", flush=True)
    finally:
        if child is not None:
            child.terminate()


def serve(host="127.0.0.1", port=8770, quiet=False, use_auth=True, token=None):
    # 原生崩溃（如 0xc0000005）在 Python 层没有 traceback，日志里只剩 Windows 事件日志的裸信息；
    # 打开 faulthandler 后崩溃会打印各线程的 Python 堆栈到 stderr（即 web.err.log）。
    try:
        import faulthandler
        faulthandler.enable()
    except Exception:
        pass
    Session.shared_market = True      # 复用进程级行情连接（配合 _REQ_LOCK 串行化）
    httpd = make_server(host, port)
    httpd.sim_auth = bool(use_auth)
    httpd.sim_token = token
    url = "http://%s:%d/" % (host, port)
    if not quiet:
        print("sim_train Web 控制台已启动：%s" % url)
        if use_auth:
            print("  访问令牌：%s（完整令牌：%s）" % (auth.mask(httpd.sim_token), auth.path()))
            print("  直接打开（带令牌）：%s" % auth.url_with_token(host, port, httpd.sim_token))
        else:
            print("  ⚠ 已关闭令牌鉴权（--no-auth）：仅在你确信本机无可疑进程时使用")
        print("（只监听回环地址；可开在 DSH 侧边栏的内嵌浏览器或系统浏览器窗口里）")
        print("Ctrl+C 停止。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
    return url
