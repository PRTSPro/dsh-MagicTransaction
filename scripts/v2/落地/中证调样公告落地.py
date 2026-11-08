# -*- coding: utf-8 -*-
"""
中证指数调样公告落地(csindex 官网 → 元数据/中证调样公告/)
=============================================================
免费源(第五源配方,2026-09-26 接入实测):
  ① 列表:POST /csindex-home/announcement/queryAnnouncementByVo
         {relatedTopics:["index_rebalance"]} → 全部调样公告(2005-06 起,~2200 条)
  ② 详情:GET /csindex-home/announcement/queryAnnouncementById?id=
         → content 内嵌 HTML(含生效日期、部分指数调入/调出表)+ enclosureList 附件
  ③ 附件:2020-06 起「定期调整结果」公告带 指数样本调整名单.xlsx
         (sheets: 调入/调出/备选名单,列=[指数代码,指数简称,证券代码,证券简称],
          一次覆盖当次调整的全部指数 —— 含 000906/000300/000905)
注意:2010~2019 公告的附件在官网改版中丢失(enclosureList 空),名单只在正文表格里
     (部分指数),此段缺口见 任务档案 工作区/csi800时点修复_20260926/。

用法:
    python 中证调样公告落地.py            # 增量:清单全刷,详情/附件缺的补
    python 中证调样公告落地.py --limit 50 # 试跑
落地结构:
    元数据/中证调样公告/公告清单.json          # 列表元数据(重刷覆盖)
    元数据/中证调样公告/详情/<id>.json         # 详情正文+附件清单
    元数据/中证调样公告/附件/<id>__<文件名>    # 附件原文件
    元数据/中证调样公告/规则快照/<池名>.sql     # 规则池 SQL 的可读副本(人眼可看)
幂等:详情/附件按文件存在跳过;清单每次重刷。所有请求 Session().trust_env=False(铁律 1)。

## 原始层(2026-10-13 老板指示:进 lake 的数据必须先落源原样字节)

本脚本写两处原始层,域都是 `pool`:

1. **公告原件**(`元数据/中证调样公告/`)**本轮不重复落原始层** ——
   它本身就是"原件存档 + 自带锚点维度"(设计正本 §0.1 第 ⑩ 行把它列为**既有范式之二**),
   再落一份是纯冗余。真正的缺口不在这儿。
2. **规则 SQL 快照**(`--no-rules` 可关) —— 这是**真缺口**:
   池的"真时点成分"由 `ducklake_pools.pools.rule_sql` 决定,**SQL 一改,历史成分就变**
   (2026-10-09 csi300_pit 就改过一次),而 SQL 本身原先**没有任何版本留痕**。
   落点 `D:/A-data/raw/pool/<该池 updated_at 的自然日>/rules_<池名>.gz`,
   每行内容恒等于 `pools.rule_sql` 的 UTF-8 字节。
   ⚠️ **幂等键含 `updated_at` 的自然日** ⇒ SQL 改了会**新增一份**而不是覆盖旧的那份
   (`原始层.write` 对同一天同标识是覆盖语义,见其模块注释);SQL 被改回原样时
   `write` 会报 `changed=True` 并保留索引留痕。
   同时写一份人读副本 `元数据/中证调样公告/规则快照/<池名>.sql`
   (`元数据/` 本身是备份锚点维度 ⇒ 规则变更会触发 `backup auto`)。
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import os, sys, time, json, argparse, re
from pathlib import Path

import requests

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
sys.path.insert(0, r"E:\A-data\scripts\v2\落地")     # `_原始层助手` 与落地脚本同目录
from lakedb import notify_backup                         # noqa: E402
from _原始层助手 import set_raw, raw_state               # noqa: E402

ROOT = Path(r"E:\A-data")
OUT = ROOT / "元数据" / "中证调样公告"
LIST_URL = "https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementByVo"
DETAIL_URL = "https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementById"
SLEEP, RETRY = 0.8, 3

#: 🔴 落地目标的下界（`publishDate >=` 该日）。2026-11-08 老板批 A 案（DEF-20261108-05）：
#: 源侧「指数样本调整名单.xlsx」附件**只有 2020-06 起的公告带**，2010~2019 那段的附件在官网
#: 改版中已丢 ⇒ 爬下来只有没有名单的正文。而"2005-06 起全量 2,219 条"是**无界存量爬取**，
#: 单晚 300s 上限永远追不上 ⇒ 该域连续 5 晚 `rc=-9`。
#: 收窄后目标 927 条（本地已有 655 ⇒ 剩 272 条待爬）。**不删任何已有数据**。
#: 要恢复全量：`--since 2005-01-01`（或 `git revert` 对应 hunk）。
TARGET_SINCE = "2020-06-01"


def session():
    s = requests.Session()
    s.trust_env = False                     # 铁律 1:注册表级代理也会劫持
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                      "Referer": "https://www.csindex.com.cn/",
                      "Content-Type": "application/json;charset=UTF-8"})
    return s


def post_json(s, url, body):
    for i in range(RETRY):
        try:
            r = s.post(url, data=json.dumps(body), timeout=30)
            return r.json()
        except Exception as e:
            if i == RETRY - 1:
                raise
            print(f"  重试 {i+1}/{RETRY}: {type(e).__name__}: {e}", flush=True)
            time.sleep(3 * (i + 1))


def get_json(s, url, params):
    """失败返回 None(调用方记入 failed,轮次冷却后重试),不抛出;限流 HTML/5xx 走重试。"""
    last = ""
    for i in range(RETRY):
        try:
            r = s.get(url, params=params, timeout=30)
            return r.json()
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:120]}"
            time.sleep(10 * (i + 1))
    print(f"  ⚠ GET {params} 连续 {RETRY} 次失败: {last}", flush=True)
    return None


def fetch_list(s):
    recs, page = [], 1
    while True:
        j = post_json(s, LIST_URL, {"lang": "cn", "page": {"key": "", "page": page, "rows": 100},
                                    "classList": [], "indexList": [],
                                    "relatedTopics": ["index_rebalance"], "typeList": ["announcement"]})
        batch = j.get("data") or []
        if page == 1 and not batch:
            raise SystemExit(f"列表接口返回空(j={json.dumps(j, ensure_ascii=False)[:200]}),"
                             f"疑似接口变更或被限流")
        recs.extend(batch)
        total = j.get("total") or 0
        if not batch or len(recs) >= total:
            break
        page += 1
        time.sleep(0.4)
    return recs


def snapshot_pool_rules() -> dict:
    """把**在役规则池**的规则 SQL 文本落成原始层快照（域 `pool`）。

    权威来源（2026-10-13 实测确认，不是猜的）：`ducklake_pools.pools.rule_sql` ——
    `apps\\strategy_rs\\src\\pool.rs:440` 建表时就有该列，`:810` 的 `pool create` 写入它，
    `:806` 的 `validate_rule_sql` 在登记前编译校验 ⇒ 它是规则池成分的**唯一权威定义**。
    实测 2026-10-13：45 池 = 29 static（无 rule_sql）+ 16 rule（全有 rule_sql）。

    为什么必须快照：池的"真时点成分"靠**执行这段 SQL** 得到 ⇒ **SQL 改了历史就变**
    （`csi300_pit` 的 `updated_at` = 2026-10-09，而创建于 2026-09-30 —— 中途改过）。
    原先 SQL 只在 catalog 里有一份**当前值**，改一次旧口径就永久丢失。

    幂等键 = 该池 `updated_at` 的自然日 ⇒ SQL 变更**新增一份**、不覆盖历史那份。
    """
    import duckdb
    from lakedb import lake_attach
    out = {"snapshots": 0, "unchanged": 0, "failed": 0, "pools": [], "skipped": ""}
    if not raw_state()["enabled"]:
        out["skipped"] = "原始层开关关闭"
        return out
    import 原始层 as RAW

    con = duckdb.connect()
    files_dir = OUT / "规则快照"
    try:
        lake_attach(con, "pools", ro=True, use=True)
        rows = con.execute(
            "SELECT name, rule_sql, source, pit, created_at, updated_at "
            "FROM pools WHERE kind='rule' AND rule_sql IS NOT NULL AND rule_sql <> '' "
            "ORDER BY name").fetchall()
    finally:
        con.close()
    if not rows:
        raise SystemExit("规则池快照失败：ducklake_pools.pools 里没有 kind='rule' 的行"
                         "（选错了库/表？不许静默当成'没有池'）")

    files_dir.mkdir(parents=True, exist_ok=True)
    for name, sql, src, pit, created, updated in rows:
        payload = str(sql).encode("utf-8")
        day = str(updated or created or "")[:10]
        if len(day) != 10:
            print(f"  ⚠ 规则池 {name} 的 updated_at 不可解析（{updated!r}）—— 跳过快照", flush=True)
            out["failed"] += 1
            continue
        ident = f"rules_{name}"
        try:
            res = RAW.write("pool", day, ident, payload,
                            url="ducklake_pools.pools.rule_sql",
                            params={"pool": name, "name": name, "kind": "rule",
                                    "source": src, "pit": bool(pit),
                                    "created_at": str(created), "updated_at": str(updated),
                                    "chars": len(sql)},
                            note=f"rules-sql x1chunk pool={name} updated={updated}")
            if res.get("error") or res.get("skipped"):
                out["failed"] += 1
                print(f"  ⚠ 规则池 {name} 原始层写入失败：{res}", flush=True)
                continue
            out["snapshots"] += 1 if (res.get("new") or res.get("changed")) else 0
            out["unchanged"] += 0 if (res.get("new") or res.get("changed")) else 1
            # 人读副本（元数据\ 本身是备份锚点维度 ⇒ 规则变更即触发 backup auto）
            hp = files_dir / f"{name}.sql"
            tmp = hp.with_name(hp.name + ".tmp")
            tmp.write_bytes(payload)
            os.replace(tmp, hp)
            out["pools"].append({"name": name, "day": day, "chars": len(sql),
                                 "sha256": res.get("sha256", "")[:12],
                                 "new": bool(res.get("new")), "changed": bool(res.get("changed")),
                                 "pit": bool(pit)})
        except Exception as e:                               # noqa: BLE001
            out["failed"] += 1
            print(f"  ⚠ 规则池 {name} 快照异常：{type(e).__name__}: {e}", flush=True)
    return out


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("中证调样公告落地")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 条(试跑)")
    ap.add_argument("--since", default=TARGET_SINCE,
                    help=f"只落 publishDate >= 该日的公告(缺省 {TARGET_SINCE} = 有附件的段;"
                         f"传 2005-01-01 恢复全量 2219 条)")
    ap.add_argument("--relevant-only", action="store_true",
                    help="只拉标题命中调样/名单/退市的公告(建中证800 时点池所需子集,~数百条;"
                         "不带则按 --since 后的全集)")
    ap.add_argument("--no-raw", action="store_true",
                    help="本次不落原始层(等价 ADATA_RAW_LAYER=0;只影响落盘)")
    ap.add_argument("--no-rules", action="store_true", help="跳过规则 SQL 快照")
    ap.add_argument("--rules-only", action="store_true",
                    help="只做规则 SQL 快照(不拉公告;用于快速取证/日更补挂)")
    args = ap.parse_args()
    if args.no_raw or args.rules_only:
        # `--rules-only` 也走这条路：它是"只导快照"的入口，不该顺带拉 2214 条公告
        if args.no_raw:
            set_raw(False)
            print(f"原始层：关闭（{raw_state()}）", flush=True)

    if args.rules_only:
        info = snapshot_pool_rules()
        print(f"规则 SQL 快照：{info['snapshots']} 新/变，{info['unchanged']} 未变，"
              f"{info['failed']} 失败"
              + (f"（{info['skipped']}）" if info["skipped"] else ""))
        for p in info["pools"]:
            print(f"  {p['name']:<24}{p['day']}  {p['chars']:>6} 字符  "
                  f"sha {p['sha256']}…  {'新' if p['new'] else ('变' if p['changed'] else '未变')}")
        return 0 if not info["failed"] else 1

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "详情").mkdir(exist_ok=True)
    (OUT / "附件").mkdir(exist_ok=True)
    s = session()

    recs = fetch_list(s)
    (OUT / "公告清单.json").write_text(
        json.dumps(recs, ensure_ascii=False, indent=1), encoding="utf-8")
    # 🔴 2026-11-08（老板批 A 案，DEF-20261108-05）：**落地目标收窄到 2020-06 起**。
    #   为什么是 2020-06：源侧「指数样本调整名单.xlsx」附件**只有 2020-06 起的公告带**，
    #   2010~2019 那段的附件在官网改版中已丢（本文件 docstring 第 13 行已写明）⇒ 爬下来只有
    #   没有名单的正文。而落地是**无界存量爬取**（源侧 2005-06 起 ~2,219 条），单晚 300s 上限
    #   ⇒ 永远追不上、该域永远 `rc=-9`（实测 2026-11-04~11-08 五晚全 -9，每晚 21~26 份 × 14.3s/份）。
    #   收窄后：目标 2,219 → **927** 条（放弃 1,292 条更早的），本地已有 655 ⇒ 剩 **272** 条待爬。
    #   ⚠️ **不删任何已有数据**：只是"不再抓更早的"；已落盘的 655 份详情/249 份附件原样保留。
    #   ⚠️ `公告清单.json` 仍写**全量**（2,219 条）—— 它是源侧清单的完整快照，收窄只影响"抓哪些"。
    #   回滚：`git revert` 本 hunk，或临时传 `--since 2005-01-01` 恢复全量。
    _n_all = len(recs)
    if args.since:
        recs = [r for r in recs if str(r.get("publishDate") or "") >= args.since]
        print(f"目标收窄（--since {args.since}，老板 2026-11-08 批）：{_n_all} → {len(recs)} 条"
              f"（放弃 {_n_all - len(recs)} 条更早的；本地已有详情不删）", flush=True)
    if args.relevant_only:
        # 紧匹配:影响中证800 的公告 = 大家族定期/临时调整 + 退市类 + 专门名单公告
        # (松匹配『调整』会命中几乎全部 2028 条,无节省)
        pat = re.compile(r"定期调整|临时调整|退市|终止上市|吸收合并|部分指数"
                         r"|沪深300|中证500|中证800|中证100|中证全指|样本股调整名单")
        n0 = len(recs)
        recs = [r for r in recs if pat.search(r.get("title") or "")]
        print(f"relevant-only: {n0} → {len(recs)} 条")
    if args.limit:
        recs = recs[: args.limit]
    print(f"清单: {len(recs)} 条(最早 {min((r['publishDate'] for r in recs), default='-')})",
          flush=True)

    pending = list(recs)
    for rnd in range(1, 5):                     # 限流窗口轮询:失败者冷却 10 分钟后再试
        n_new = n_att = n_skip = 0
        failed = []
        for i, r in enumerate(pending):
            rid = str(r["id"])
            f = OUT / "详情" / f"{rid}.json"
            if f.exists():
                n_skip += 1
                continue
            d = get_json(s, DETAIL_URL, {"id": rid})
            if d is None or not (d.get("data") or {}):
                failed.append(r)
                time.sleep(SLEEP)
                continue
            data = d.get("data") or {}
            (OUT / "详情" / f"{rid}.json").write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8")
            n_new += 1
            for enc in (data.get("enclosureList") or []):
                url, name = enc.get("fileUrl"), enc.get("fileName") or f"{rid}.bin"
                if not url:
                    continue
                safe = re.sub(r'[\\/:*?"<>|]', "_", name)
                dest = OUT / "附件" / f"{rid}__{safe}"
                if dest.exists():
                    continue
                try:
                    resp = s.get(url, timeout=120)
                    if resp.status_code == 200 and len(resp.content) > 100:
                        dest.write_bytes(resp.content)
                        n_att += 1
                    else:
                        print(f"  ⚠ 附件 {rid} {name}: HTTP {resp.status_code}", flush=True)
                except Exception as e:
                    print(f"  ⚠ 附件 {rid} {name}: {type(e).__name__}: {e}", flush=True)
                time.sleep(0.5)
            time.sleep(SLEEP)
        n_total = len(list((OUT / "详情").glob("*.json")))
        n_att_total = len(list((OUT / "附件").glob("*")))
        print(f"第 {rnd} 轮:新详情 {n_new}(跳过 {n_skip},失败 {len(failed)}),"
              f"新附件 {n_att};累计 详情 {n_total} / 附件 {n_att_total}", flush=True)
        if not failed or rnd == 4:
            break
        print(f"  失败 {len(failed)} 条,冷却 10 分钟后进入第 {rnd+1} 轮", flush=True)
        time.sleep(600)
        pending = failed

    print(f"完成:库内累计 详情 {n_total} / 附件 {n_att_total}")
    if not args.no_rules:
        # 规则 SQL 快照（域 pool）：池的真时点成分靠它 ⇒ 必须先落原始层（老板 2026-10-13）
        info = snapshot_pool_rules()
        print(f"规则 SQL 快照：{info['snapshots']} 新/变，{info['unchanged']} 未变，"
              f"{info['failed']} 失败" + (f"（{info['skipped']}）" if info["skipped"] else ""),
              flush=True)
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()


if __name__ == "__main__":
    _LOG.run(main)