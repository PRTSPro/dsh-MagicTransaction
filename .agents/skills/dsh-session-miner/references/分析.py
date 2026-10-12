# -*- coding: utf-8 -*-
"""DSH 会话四维度分析：自动化机会 / backlog / 效率 / 洞察 -> 工作区/DSH会话盘点/分析报告/

读 状态.json + 轨迹/*.jsonl + 对话/*.md，输出：
  分析报告/总览.md        全量四维度复盘
  分析报告/YYYY-MM-DD.md  当日快照（含本次新增会话亮点）
"""
import json, os, glob, collections, datetime, re

OUT = r"E:/A-data/工作区/DSH会话盘点"
REP = os.path.join(OUT, '分析报告')
STATE = os.path.join(OUT, '状态.json')
os.makedirs(REP, exist_ok=True)

state = json.load(open(STATE, encoding='utf-8'))
sessions = state.get('sessions', {})
sids = list(sessions.keys())
last_run = state.get('last_run')
# 本次新增：processed_at >= last_run（每日任务中，提取先跑更新 last_run=now，分析随后跑）
new_sids = []
if last_run:
    for sid, m in sessions.items():
        pa = m.get('processed_at', '')
        if pa and pa >= last_run:
            new_sids.append(sid)

# ---- 维度三：调用效率 ----
eff = []
for sid, m in sessions.items():
    n_ptc = m.get('n_ptc', 0); n_user = m.get('n_user', 0)
    rw = m.get('ptc_tools', {})
    r = rw.get('read', 0); w = rw.get('write', 0)
    ratio = (r / w) if w else None
    eff.append((sid, m.get('title'), n_ptc, n_user, r, w, ratio))
eff.sort(key=lambda x: x[2], reverse=True)
top_eff = eff[:15]

# ---- 维度一：工作流自动化机会 ----
tool_pair = collections.Counter()
file_read_counter = collections.Counter()
for fp in glob.glob(os.path.join(OUT, '轨迹', '*.jsonl')):
    traces = [json.loads(l) for l in open(fp, encoding='utf-8') if l.strip()]
    names = [t.get('name') for t in traces if t.get('name')]
    for a, b in zip(names, names[1:]):
        tool_pair[(a, b)] += 1
    seen = collections.Counter()
    for t in traces:
        if t.get('name') == 'read':
            mm = re.search(r'file_path["\s:]+([^"\}\s,]+)', t.get('args', '') or '')
            if mm:
                seen[mm.group(1).strip()] += 1
    for f, c in seen.items():
        if c >= 3:
            file_read_counter[f] += 1
top_pairs = tool_pair.most_common(20)
repeat_reads = file_read_counter.most_common(15)

# ---- 维度二：项目 backlog 与待决策 ----
BACKLOG_PAT = re.compile(r'(待办|待完成|未完成|技术债|待决策|待定|遗留|未决|下一步|TODO|待跟进|待修复|待验证|待补|待升级|待签字|待处理|待办项)', re.I)
backlog = []
for fp in glob.glob(os.path.join(OUT, '对话', '*.md')):
    txt = open(fp, encoding='utf-8').read()
    for line in txt.split('\n'):
        if BACKLOG_PAT.search(line) and 4 < len(line) < 200:
            backlog.append((os.path.basename(fp)[:-3], line.strip()[:160]))
kw_counter = collections.Counter(h.lower() for _, h in backlog)

# ---- 维度四：内容洞察 ----
themes = collections.Counter()
SEEDS = ['日志', '复权', '回测', '因子', '技能', '备份', '快照', '迁移', '质检', '指数',
         '加密', '公告', '研报', '池', 'lake', 'rust', 'schema', 'xdxr', 'build', '定时', '自动化']
for sid, m in sessions.items():
    fu = (m.get('first_user') or m.get('title') or '').lower()
    for kw in SEEDS:
        if kw.lower() in fu:
            themes[kw] += 1
pit_pat = re.compile(r'(踩坑|报错|失败|异常|修复|bug|Error|fix)', re.I)
pits = []
for fp in glob.glob(os.path.join(OUT, '对话', '*.md')):
    for line in open(fp, encoding='utf-8').read().split('\n'):
        if pit_pat.search(line) and 4 < len(line) < 200:
            pits.append(line.strip()[:160])
    if len(pits) > 240:
        break

# ---- 输出 ----
today = datetime.datetime.now().strftime('%Y-%m-%d')
n_ptc_total = sum(m.get('n_ptc', 0) for m in sessions.values())
n_call_total = sum(m.get('n_call', 0) for m in sessions.values())

md = [f"# DSH 会话四维度分析（总览）",
      f"\n生成：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')} ｜ 会话总数：**{len(sids)}**",
      f"\n累计底层调用 **{n_ptc_total}** 次；顶层 **{n_call_total}** 次",
      "\n---\n",
      "## 一、工作流自动化机会（从轨迹找可脚本化/技能化环节）",
      "\n### 高频相邻工具对（常连续出现，可考虑合并为一步或固化成技能）",
      "\n| 工具对 | 次数 |", "\n|:--|--:|"]
for (a, b), c in top_pairs:
    md.append(f"| {a} → {b} | {c} |")
md += ["\n### 同一会话内被反复读取的同一文件（≥3 次，提示可缓存/批量/常驻上下文）",
       "\n| 文件 | 被反复读取的会话数 |", "\n|:--|--:|"]
for f, c in repeat_reads:
    md.append(f"| `{f}` | {c} |")

md += ["\n## 二、项目 backlog 与待决策（对话中命中的待办类信号）",
       f"\n命中线数：**{len(backlog)}** ｜ 关键词频次："]
for kw, c in kw_counter.most_common(15):
    md.append(f"- `{kw}` × {c}")
md += ["\n### 抽样待办信号（≤30 条）"]
for sid, line in backlog[:30]:
    md.append(f"\n- `{sid[:8]}` {line}")

md += ["\n## 三、调用效率（按底层调用数 Top 会话）",
       "\n| 会话 | 标题 | 底层调用 | 用户轮 | read | write | read/write |",
       "\n|:--|:--|--:|--:|--:|--:|:--|"]
for sid, title, n_ptc, n_user, r, w, ratio in top_eff:
    md.append(f"| `{sid[:8]}` | {(title or '')[:24]} | {n_ptc} | {n_user} | {r} | {w} | {('%.1f' % ratio) if ratio else '—'} |")

md += ["\n## 四、内容洞察（主题分布 + 踩坑）",
       "\n### 主题分布（按首问/标题关键词命中）"]
for kw, c in themes.most_common(20):
    md.append(f"- {kw} × {c}")
md += ["\n### 踩坑/报错信号（≤30 条抽样）"]
for p in pits[:30]:
    md.append(f"\n- {p}")

open(os.path.join(REP, '总览.md'), 'w', encoding='utf-8').write('\n'.join(md))

# 当日快照（含本次新增亮点）
day_md = [f"# DSH 会话分析 · {today} 快照",
          f"\n会话总数 {len(sids)} ｜ 本次新增 **{len(new_sids)}** 段",
          "\n## 本次新增会话", "\n| 会话 | 标题 | 底层调用 | 用户轮 |", "\n|:--|:--|--:|--:|"]
for sid in new_sids:
    m = sessions[sid]
    day_md.append(f"| `{sid[:8]}` | {(m.get('title') or '')[:30]} | {m.get('n_ptc',0)} | {m.get('n_user',0)} |")
day_md += ["\n## 四维度要点（同总览）", ""]
start = next((i for i, t in enumerate(md) if t.startswith('## 一、')), 0)
day_md += md[start:]
open(os.path.join(REP, f'{today}.md'), 'w', encoding='utf-8').write('\n'.join(day_md))

print(f"[分析] 完成：总览.md + {today}.md 已生成")
print(f"  工具对{len(top_pairs)} 反复读文件{len(repeat_reads)} 待办信号{len(backlog)} 踩坑{len(pits)} 本次新增{len(new_sids)}")
