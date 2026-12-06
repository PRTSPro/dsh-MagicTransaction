//! 只读行情访问层 —— 对齐 market.py 的 info/prev_close/bar_at/count。
//! 硬约束：业务库一律 read_only 打开（AGENTS.md 硬约束 1）；只连 v2，不碰 indicators。
//! 2026-09-28 DuckLake 切换：业务层 = lake（ducklake\，SQLite catalog + parquet），
//! mirror\minute_v2.duckdb 镜像退役；只读语义由 ATTACH ... (READ_ONLY) 保证。
use duckdb::Connection;

/// 仓根（lake 的缺省根）：与 `scripts\md_tools\src\paths.rs::ROOT` 逐字一致。
///
/// 🔴 DEF-20261110-68（2026-11-11）：改前本文件写死
/// `ducklake:sqlite:` + 盘符 + `/A-data/ducklake/catalog.db`。容器里代码在 `/opt/adata`、数据卷在
/// `/data/lakes` ⇒ sim_train 会去挂镜像里的空目录，**挂载成功、查询空结果、不报错**。
/// 本 crate 没有 `paths.rs`（不在本次改动范围），故就地解析 `ADATA_LAKE_ROOT`
/// （与 Python `scripts\v2\lakedb.py::LAKE_ROOT`、md_tools `paths::lake_root()` 同变量同语义）。
const ROOT: &str = "E:/A-data";
/// 业务层（A 股）lake 目录名 —— 与 `lakedb.LAKES["biz"]` / md_tools `LAKES[biz].dir` 同源。
const BIZ_LAKE_DIR: &str = "ducklake";

/// 缺省仓根：`ADATA_ROOT` 优先（2026-12-02 worktree 并行），缺省 = [`ROOT`]。
///
/// 为什么认 `ADATA_ROOT`：与 Python `scripts\\v2\\路径.py::ROOT` 同变量同语义
/// —— worktree 里跑代码时数据仍在主仓（`ADATA_CODE_ROOT` 只管代码，不管数据）。
fn default_root() -> String {
    match std::env::var("ADATA_ROOT") {
        Ok(v) if !v.trim().is_empty() => v.trim().trim_end_matches(['/', '\\']).to_string(),
        _ => ROOT.to_string(),
    }
}

/// 运行时 lake 根：`ADATA_LAKE_ROOT` 优先，缺省 = [`default_root`]；设了 ⇒ 去尾分隔符。
fn lake_root() -> String {
    match std::env::var("ADATA_LAKE_ROOT") {
        Ok(v) => {
            let t = v.trim();
            if t.is_empty() {
                default_root()
            } else {
                t.trim_end_matches(['/', '\\']).to_string()
            }
        }
        Err(_) => default_root(),
    }
}

/// 业务层 catalog DSN：`ducklake:sqlite:<lake 根>/ducklake/catalog.db`（现拼，不写死）。
fn biz_attach() -> String {
    format!("ducklake:sqlite:{}/{BIZ_LAKE_DIR}/catalog.db", lake_root())
}

/// 业务层 parquet 目录：`<lake 根>/ducklake/data`。
fn biz_data() -> String {
    format!("{}/{BIZ_LAKE_DIR}/data", lake_root())
}

/// 对齐 _iso()/datetime.isoformat()：datetime 用 T 分隔（DATE 无差别）
pub fn py_iso_time(v: &str) -> String {
    if v.len() > 10 {
        v.replacen(' ', "T", 1)
    } else {
        v.to_string()
    }
}

/// next_bar 的全列行（对齐 market.next_bar 返回的 dict 8 列）
pub struct BarFull {
    pub ts_code: String,
    pub time: String,
    pub open: Option<f64>,
    pub high: Option<f64>,
    pub low: Option<f64>,
    pub close: Option<f64>,
    pub vol: Option<i64>,
    pub amount: Option<f64>,
}

impl BarFull {
    /// _jsonable 序列化：time 走 isoformat（T 分隔），NULL -> null
    pub fn to_json(&self) -> serde_json::Value {
        serde_json::json!({
            "ts_code": self.ts_code,
            "time": py_iso_time(&self.time),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "vol": self.vol,
            "amount": self.amount,
        })
    }
}

/// 对齐 market.norm_time 的字符串分支：<=10 字符视作日期（YYYY-MM-DD 或 YYYYMMDD，
/// 8 位插横线归一 —— duckdb 的 CAST 不认 8 位，Python 侧由 fromisoformat 转 date 对象）；
/// DATE 列遇带时间参数截日期（对齐 norm_time 的 datetime -> date 分支）；
/// 更长的 datetime 参数原样下传（非标准格式报转换错 -> 同 Python ValueError 兜底 3）。
fn norm_param(s: &str, is_date: bool) -> Result<String, String> {
    let count = s.chars().count();
    if is_date && count > 10 {
        let head: String = s.chars().take(10).collect();
        return norm_param(&head, false);
    }
    if count <= 10 {
        let head: String = s.chars().take(10).collect();
        if head.len() == 8 && head.bytes().all(|b| b.is_ascii_digit()) {
            return Ok(format!("{}-{}-{}", &head[0..4], &head[4..6], &head[6..8]));
        }
        let b = head.as_bytes();
        let ok = head.len() == 10
            && b[0..4].iter().all(|x| x.is_ascii_digit())
            && b[4] == b'-'
            && b[5..7].iter().all(|x| x.is_ascii_digit())
            && b[7] == b'-'
            && b[8..10].iter().all(|x| x.is_ascii_digit());
        if ok {
            return Ok(head);
        }
        return Err(format!("ValueError: 日期格式无效：{s}"));
    }
    Ok(s.to_string())
}

pub struct Market {
    conn: Connection,
}

/// bar_at 的最小列集（time 以 VARCHAR 取出，避免 chrono 依赖；SQL 侧 CAST 对齐 date/datetime）
pub struct Bar {
    pub time: String,
    pub close: Option<f64>,
    pub vol: Option<i64>,
}

impl Market {
    pub fn open() -> Result<Self, String> {
        let conn = Connection::open_in_memory().map_err(|e| format!("打开内存库失败：{e}"))?;
        // 防 icu 等扩展联网 autoload(坏代理下无限挂死,2026-09-24 实锤);
        // 2026-09-26 审查 P1-R2:此前长驻 serve/tui 的行情连接未设防
        conn.execute("SET autoinstall_known_extensions = false", [])
            .and_then(|_| conn.execute("SET autoload_known_extensions = false", []))
            .map_err(|e| format!("设置扩展防护失败：{e}"))?;
        // 2026-09-28 DuckLake 切换：内存库 + LOAD 扩展 + ATTACH(READ_ONLY) + USE
        // 与 apps\sim_train\config.py connect_v2 / md_tools ducklake_attach 同构
        conn.execute("LOAD ducklake", [])
            .and_then(|_| conn.execute("LOAD sqlite", []))
            .map_err(|e| format!("加载 lake 扩展失败：{e}"))?;
        conn.execute(
            &format!(
                "ATTACH '{}' AS v2 (DATA_PATH '{}', READ_ONLY)",
                biz_attach(),
                biz_data()
            ),
            [],
        )
        .map_err(|e| format!("挂载业务层 lake 失败：{e}"))?;
        conn.execute("USE v2", [])
            .map_err(|e| format!("切换默认库失败：{e}"))?;
        Ok(Self { conn })
    }

    /// (表, 时间列, 是否 DATE 列) —— 对齐 config.py FREQ_SRC
    pub fn freq_src(freq: &str) -> Result<(&'static str, &'static str, bool), String> {
        Ok(match freq {
            "1min" => ("minute_1_adj", "trade_time", false),
            "5min" => ("minute_5_adj", "trade_time", false),
            "15min" => ("minute_15_adj", "trade_time", false),
            "30min" => ("minute_30_adj", "trade_time", false),
            "60min" => ("minute_60_adj", "trade_time", false),
            "day" => ("day_adj", "trade_date", true),
            other => return Err(format!("未知频率 {other}")),
        })
    }

    /// (名称, 板块) —— 对齐 info()：任何异常回 (None, None)（表不可用返回空值）
    pub fn info(&self, code: &str) -> (Option<String>, Option<String>) {
        self.conn
            .query_row(
                "SELECT name, market FROM stock_universe WHERE ts_code = ?",
                [code],
                |r| {
                    Ok((
                        r.get::<_, Option<String>>(0)?,
                        r.get::<_, Option<String>>(1)?,
                    ))
                },
            )
            .unwrap_or((None, None))
    }

    /// 区间 K 线总数 —— 对齐 MarketData.count（参数为 ISO 日期字符串，按列类型 CAST；
    /// TIMESTAMP 列 CAST 成当日 00:00，对齐 Python datetime(date) 的既有行为）
    pub fn count(&self, code: &str, freq: &str, asof: &str, start: &str) -> Result<i64, String> {
        let (tab, tcol, is_date) = Self::freq_src(freq)?;
        let asof = norm_param(asof, is_date)?;
        let start = norm_param(start, is_date)?;
        let cast = if is_date {
            "CAST(? AS DATE)"
        } else {
            "CAST(? AS TIMESTAMP)"
        };
        let q = format!(
            "SELECT count(*) FROM {tab} WHERE ts_code = ? AND {tcol} <= {cast} AND {tcol} >= {cast}"
        );
        self.conn
            .query_row(&q, [code, &asof, &start], |r| r.get::<_, i64>(0))
            .map_err(|e| format!("DbError: count({freq}) 失败：{e}"))
    }

    /// 上一交易日收盘 —— 对齐 prev_close（恒查 day_adj/trade_date，freq 参数在 Python 侧亦未用；
    /// at 为 bar_at 取出的 YYYY-MM-DD 字符串）
    pub fn prev_close(&self, code: &str, at: &str) -> Option<f64> {
        self.conn
            .query_row(
                "SELECT close FROM day_adj WHERE ts_code = ? AND trade_date < CAST(? AS DATE) ORDER BY trade_date DESC LIMIT 1",
                [code, at],
                |r| r.get::<_, Option<f64>>(0),
            )
            .ok()
            .flatten()
    }

    /// 指定时刻的那根 K 线 —— 对齐 bar_at（必须是已揭示的时钟）
    pub fn bar_at(&self, code: &str, freq: &str, at: &str) -> Result<Option<Bar>, String> {
        let (tab, tcol, is_date) = Self::freq_src(freq)?;
        let at = norm_param(at, is_date)?;
        let cast = if is_date {
            "CAST(? AS DATE)"
        } else {
            "CAST(? AS TIMESTAMP)"
        };
        let q = format!(
            "SELECT CAST({tcol} AS VARCHAR) AS time, close, vol FROM {tab} WHERE ts_code = ? AND {tcol} = {cast} LIMIT 1"
        );
        match self.conn.query_row(&q, [code, &at], |r| {
            Ok(Bar {
                time: r.get(0)?,
                close: r.get(1)?,
                vol: r.get(2)?,
            })
        }) {
            Ok(b) => Ok(Some(b)),
            Err(duckdb::Error::QueryReturnedNoRows) => Ok(None), // 对齐 bar_at 未命中 -> None
            Err(e) => Err(format!("DbError: bar_at({freq}) 失败：{e}")),
        }
    }

    /// 区间 K 线 (time, close) 升序 —— 对齐 MarketData.bars（curve 专用最小列集）
    pub fn bars(
        &self,
        code: &str,
        freq: &str,
        asof: &str,
        start: &str,
    ) -> Result<Vec<(String, Option<f64>)>, String> {
        let (tab, tcol, is_date) = Self::freq_src(freq)?;
        let asof = norm_param(asof, is_date)?;
        let start = norm_param(start, is_date)?;
        let cast = if is_date {
            "CAST(? AS DATE)"
        } else {
            "CAST(? AS TIMESTAMP)"
        };
        let q = format!(
            "SELECT CAST({tcol} AS VARCHAR) AS time, close FROM {tab} WHERE ts_code = ? AND {tcol} <= {cast} AND {tcol} >= {cast} ORDER BY {tcol} ASC"
        );
        let mut stmt = self
            .conn
            .prepare(&q)
            .map_err(|e| format!("DbError: bars prepare 失败：{e}"))?;
        let rows = stmt
            .query_map([code, &asof, &start], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, Option<f64>>(1)?))
            })
            .map_err(|e| format!("DbError: bars 失败：{e}"))?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row.map_err(|e| format!("DbError: bars 行失败：{e}"))?);
        }
        Ok(out)
    }

    /// 对齐 next_bar：严格晚于 after（缺省则从 start 起）且不晚于 until 的下一根，全列
    /// 已揭示窗口全列 K 线（asof 内、倒序取 limit 再翻正）—— tui recent_bars 用
    pub fn bars_full(
        &self,
        code: &str,
        freq: &str,
        asof: &str,
        start: &str,
        limit: usize,
    ) -> Result<Vec<serde_json::Value>, String> {
        let (tab, tcol, is_date) = Self::freq_src(freq).map_err(|m| format!("bad_args: {m}"))?;
        let sql = format!(
            "SELECT ts_code, CAST({tcol} AS VARCHAR) AS time, open, high, low, close, vol, amount FROM {tab} WHERE ts_code = ? AND {tcol} <= ? AND {tcol} >= ? ORDER BY {tcol} DESC LIMIT ?"
        );
        let s_b = norm_param(asof, is_date)?;
        let s_a = norm_param(start, is_date)?;
        let conn = &self.conn;
        let mut stmt = conn
            .prepare(&sql)
            .map_err(|e| format!("DbError: prepare {e}"))?;
        let rows = stmt
            .query_map(
                [code, s_b.as_str(), s_a.as_str(), &limit.to_string()],
                |r| {
                    Ok(BarFull {
                        ts_code: r.get(0)?,
                        time: r.get(1)?,
                        open: r.get(2)?,
                        high: r.get(3)?,
                        low: r.get(4)?,
                        close: r.get(5)?,
                        vol: r.get(6)?,
                        amount: r.get(7)?,
                    })
                },
            )
            .map_err(|e| format!("DbError: bars_full {e}"))?;
        let mut out: Vec<serde_json::Value> = Vec::new();
        for row in rows {
            let b = row.map_err(|e| format!("DbError: bars_full 行失败：{e}"))?;
            out.push(b.to_json());
        }
        out.reverse(); // DESC + LIMIT -> 升序（对齐 [::-1]）
        Ok(out)
    }

    pub fn next_bar(
        &self,
        code: &str,
        freq: &str,
        after: Option<&str>,
        start: &str,
        until: &str,
    ) -> Result<Option<BarFull>, String> {
        let (tab, tcol, is_date) = Self::freq_src(freq)?;
        let cast = if is_date {
            "CAST(? AS DATE)"
        } else {
            "CAST(? AS TIMESTAMP)"
        };
        // 对齐 next_bar：after 非空 -> 严格晚于；否则从 start 起；until 恒 <=
        let a_n = after.map(|a| norm_param(a, is_date)).transpose()?;
        let s_n = if a_n.is_none() {
            Some(norm_param(start, is_date)?)
        } else {
            None
        };
        let un = norm_param(until, is_date)?;
        let (cmp, bound) = match (a_n.as_deref(), s_n.as_deref()) {
            (Some(a), _) => (">", a),
            (None, Some(s)) => (">=", s),
            _ => unreachable!("a_n/s_n 恰有一个"),
        };
        let q = format!(
            "SELECT ts_code, CAST({tcol} AS VARCHAR) AS time, open, high, low, close, vol, amount FROM {tab} WHERE ts_code = ? AND {tcol} {cmp} {cast} AND {tcol} <= {cast} ORDER BY {tcol} ASC LIMIT 1"
        );
        let mut stmt = self
            .conn
            .prepare(&q)
            .map_err(|e| format!("DbError: next_bar prepare 失败：{e}"))?;
        let params = [code, bound, un.as_str()];
        let mut rows = stmt
            .query_map(params, |r| {
                Ok(BarFull {
                    ts_code: r.get(0)?,
                    time: r.get(1)?,
                    open: r.get(2)?,
                    high: r.get(3)?,
                    low: r.get(4)?,
                    close: r.get(5)?,
                    vol: r.get(6)?,
                    amount: r.get(7)?,
                })
            })
            .map_err(|e| format!("DbError: next_bar 失败：{e}"))?;
        if let Some(row) = rows.next() {
            return Ok(Some(
                row.map_err(|e| format!("DbError: next_bar 行失败：{e}"))?,
            ));
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 🔴 DEF-20261110-68（2026-11-11）：业务层 DSN/数据目录**只由 lake 根现拼**。
    ///
    /// 变红方式：把 `biz_attach()` 改回写死 `E:/A-data`（或让 `lake_root()` 无视
    /// `ADATA_LAKE_ROOT`）⇒ 设了 `ADATA_LAKE_ROOT` 时本测试红 —— 那正是容器换根的通路。
    #[test]
    fn biz_dsn_is_derived_from_lake_root() {
        let lr = lake_root();
        assert_eq!(
            biz_attach(),
            format!("ducklake:sqlite:{lr}/{BIZ_LAKE_DIR}/catalog.db")
        );
        assert_eq!(biz_data(), format!("{lr}/{BIZ_LAKE_DIR}/data"));
        assert_eq!(
            biz_attach().matches(&lr).count(),
            1,
            "DSN 里 lake 根出现多次（疑似又写回字面量）"
        );
        // 🔴 DEF-20261203-03（2026-12-06）：门禁会给子进程注入 `ADATA_ROOT=E:\A-data`（反斜杠形态）。
        // 这条「与 ROOT 字面量逐字比」的断言只在**两个覆盖变量都没设**时才应成立 —— 否则
        // `lake_root()` 合法地返回注入值，分隔符形态不同并不代表 DSN 被写死。
        // ⚠️ 只收窄**这条**断言的条件；上面三条「由 lake 根现拼 / 只出现 1 次」的断言原样保留，
        //    把 `biz_attach()` 改回写死字面量仍然必红（负例见缺陷单 acceptance ②）。
        if std::env::var("ADATA_LAKE_ROOT").is_err() && std::env::var("ADATA_ROOT").is_err() {
            assert_eq!(
                biz_attach(),
                format!("ducklake:sqlite:{ROOT}/{BIZ_LAKE_DIR}/catalog.db")
            );
        }
    }
}
