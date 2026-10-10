//! S4 金标对拍：**跨仓逐值比对** —— 参考实现生成的 golden CSV vs 本仓算子核。
//!
//! 判据（与参考仓自己的 sample 测试同口径）：`rtol=1e-6, atol=1e-9, equal_nan=True`，
//! 且形状/标的集合必须逐一相等。
//!
//! 为什么这层测试同时是**夹具正确性的验证**：23 条金标来自 5 个不同的 seeded 面板
//! （alpha101 30×5 / gtja191_p1 30×5 / gtja191_p2 **160×5** / qlib158 30×5 / academic **300×8**），
//! 若 `fixtures/goldens/panel_*.csv` 的复现有任何 RNG 消耗顺序偏差，比对会立刻红 ——
//! 不存在"面板抄错但测试全绿"的假绿路径。
//!
//! 夹具由 `工作区\因子系统_20261008\03_金标夹具生成.py` 生成；来源与许可见
//! `alpha/fixtures/goldens/NOTICE`。

use crate::alpha::{RawDef, eval_def, load_registry};
use crate::alpha_ops::Grid;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

fn fixtures_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("alpha")
        .join("fixtures")
        .join("goldens")
}

fn zoo_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("alpha")
        .join("zoo")
}

/// 极简 CSV 读取（无新依赖）：返回 (表头, 数据行)。
/// 空字段 ⇒ NaN；只有 `date,code,...` 两类文件，不需要通用 CSV 语义。
fn read_csv(path: &Path) -> (Vec<String>, Vec<Vec<String>>) {
    let text = std::fs::read_to_string(path)
        .unwrap_or_else(|e| panic!("读不到夹具 {}: {e}", path.display()));
    let mut lines = text.lines();
    let header: Vec<String> = lines
        .next()
        .unwrap_or_else(|| panic!("夹具为空 {}", path.display()))
        .split(',')
        .map(|s| s.trim().to_string())
        .collect();
    let rows = lines
        .filter(|l| !l.trim().is_empty())
        .map(|l| l.split(',').map(|s| s.trim().to_string()).collect())
        .collect();
    (header, rows)
}

fn parse_f64(s: &str) -> f64 {
    if s.is_empty() {
        f64::NAN
    } else {
        s.parse::<f64>()
            .unwrap_or_else(|_| panic!("非法数值 '{s}'"))
    }
}

/// long 面板/金标 → (Grid, 日期序, 标的序)。
/// 日期/标的按首次出现顺序编号（夹具是按"逐日×逐标的"行主序写的，两边一致）。
fn to_grid(
    header: &[String],
    rows: &[Vec<String>],
    value_col: &str,
) -> (Grid, Vec<String>, Vec<String>) {
    let di = header.iter().position(|h| h == "date").expect("缺 date 列");
    let ci = header.iter().position(|h| h == "code").expect("缺 code 列");
    let vi = header
        .iter()
        .position(|h| h == value_col)
        .unwrap_or_else(|| panic!("缺 {value_col} 列"));

    let mut dates: Vec<String> = Vec::new();
    let mut codes: Vec<String> = Vec::new();
    let mut cell: BTreeMap<(String, String), f64> = BTreeMap::new();
    for r in rows {
        let d = r[di].clone();
        let c = r[ci].clone();
        if !dates.contains(&d) {
            dates.push(d.clone());
        }
        if !codes.contains(&c) {
            codes.push(c.clone());
        }
        cell.insert((d, c), parse_f64(&r[vi]));
    }
    let mut g = Grid::new(dates.len(), codes.len());
    for (di_, d) in dates.iter().enumerate() {
        for (ci_, c) in codes.iter().enumerate() {
            let v = *cell.get(&(d.clone(), c.clone())).unwrap_or(&f64::NAN);
            g.data[ci_ * dates.len() + di_] = v;
        }
    }
    (g, dates, codes)
}

/// 逐值比较（NaN 必须两边都是 NaN；容差同参考仓 sample 测试）。
///
/// `tol_abs: Some(x)` = **登记例外**的绝对容差（见 manifest `tolerance_abs` + `exception`）：
/// 仅用于 `rank(ts_cov/ts_corr(rank…))` 族 —— 协方差在**离散秩网格**上常精确为 0，
/// pandas 与本仓在 1e-16 级残差的方向不同（实测 cov 双方 1e-12 内完全一致），
/// `rank` 把它放大成秩序翻转 ⇒ 因子值出现"秩单位"级差异。
/// 例外因子的 **NaN 模式仍必须完全一致**（转录错/窗口错会立刻暴露）。
fn compare(alpha: &str, ours: &Grid, want: &Grid, tol_abs: Option<f64>) -> Result<(), String> {
    if ours.n_dates != want.n_dates || ours.n_codes != want.n_codes {
        return Err(format!(
            "{alpha}: 形状不符 ours={}×{} want={}×{}",
            ours.n_codes, ours.n_dates, want.n_codes, want.n_dates
        ));
    }
    let mut bad: Vec<String> = Vec::new();
    let mut n_cmp = 0usize;
    let mut max_abs = 0.0f64;
    let mut max_rel = 0.0f64;
    let mut n_rel = 0usize;
    for i in 0..ours.data.len() {
        let (a, e) = (ours.data[i], want.data[i]);
        match (a.is_nan(), e.is_nan()) {
            (true, true) => {}
            (true, false) | (false, true) => {
                if bad.len() < 5 {
                    bad.push(format!("cell#{i}: ours={a} want={e}（一侧 NaN）"));
                }
            }
            (false, false) => {
                n_cmp += 1;
                let tol = tol_abs.unwrap_or(1e-9 + 1e-6 * e.abs());
                let ad = (a - e).abs();
                max_abs = max_abs.max(ad);
                if e.abs() > 1e-6 {
                    max_rel = max_rel.max(ad / e.abs());
                    n_rel += 1;
                }
                if !a.is_finite() || ad > tol {
                    if bad.len() < 5 {
                        bad.push(format!("cell#{i}: ours={a} want={e} diff={ad}"));
                    }
                }
            }
        }
    }
    let tag = match tol_abs {
        Some(t) => format!("；**例外容差 {t}**（见 manifest exception）"),
        None => String::new(),
    };
    if bad.is_empty() {
        println!(
            "  {alpha:24} PASS（逐值 {n_cmp} 格；最大绝对差 {max_abs:.3e}；最大相对差 {max_rel:.3e}（{n_rel} 格 |want|>1e-6））{tag}"
        );
        Ok(())
    } else {
        Err(format!(
            "{alpha}: {} 处不符（最大绝对差 {max_abs:.3e}，列前 5）: {}{tag}",
            bad.len(),
            bad.join(" | ")
        ))
    }
}

#[test]
fn all_manifest_goldens_match_reference_implementation() {
    let dir = fixtures_dir();
    let manifest_raw = std::fs::read_to_string(dir.join("manifest.json"))
        .unwrap_or_else(|e| panic!("读不到 manifest.json: {e}"));
    let manifest: serde_json::Value =
        serde_json::from_str(&manifest_raw).expect("manifest.json 非法");
    let entries = manifest["entries"]
        .as_array()
        .expect("manifest.entries 必须是数组");
    // 扩库后条目随 zoo 增长；这里只要求**不低于**基线，且每条都能在 zoo 里找到定义（下面循环会 panic）
    assert!(
        entries.len() >= 23,
        "金标至少 23 条（S7 基线），现有 {}",
        entries.len()
    );

    let reg = load_registry(&zoo_dir()).expect("加载 zoo 定义失败");
    assert!(
        reg.load_errors.is_empty(),
        "zoo 装载错误: {:?}",
        reg.load_errors
    );

    // 🔴 2026-10-08 新模块审查 ALPHA-OPS-02：金标必须带**生成环境指纹**。
    // 金标真值固定在参考 venv（pandas 2.3.3 + bottleneck），而本仓 oracle/对拍跑本仓 venv
    // ⇒ 同一算子的 NaN 判定可以不同（实测 122/1440 格翻转、max diff 0.667）。
    // 没有 `ref_env` 就分不清"这批金标是用哪套 pandas 语义生成的"，换机/升级后无从追责。
    {
        let env = manifest["ref_env"]
            .as_object()
            .unwrap_or_else(|| panic!("manifest 缺 ref_env（ALPHA-OPS-02）：生成环境未登记"));
        for k in ["python", "pandas", "numpy"] {
            assert!(
                env.get(k).and_then(|v| v.as_str()).is_some(),
                "ref_env 缺 {k}：{env:?}"
            );
        }
    }

    // 🔴 2026-10-08 新模块审查 L8-03 / ALPHA-OPS-04 / L5-A2（三路独立命中）：
    // **地板断言（>=23）换成集合恒等式**。原断言只要求"不低于 S7 基线 23 条"，而 zoo 已 223 条
    // ⇒ manifest 可以被删到 23 条而本测试与门禁 18/19 域**全绿**；当天真发生过一次
    // （扩库重建把基线条目冲掉、`commit ca101a5` 自述"原条目被从 manifest 删掉、基线丢失"）。
    // 现口径：zoo 定义集 == manifest 金标集（双向 0 差）+ 每个 panel/golden 文件都在盘上。
    {
        let zoo_ids: std::collections::BTreeSet<&str> =
            reg.defs.iter().map(|d| d.id.as_str()).collect();
        let man_ids: std::collections::BTreeSet<&str> = entries
            .iter()
            .filter_map(|e| e["alpha_id"].as_str())
            .collect();
        let only_zoo: Vec<&str> = zoo_ids.difference(&man_ids).copied().collect();
        let only_man: Vec<&str> = man_ids.difference(&zoo_ids).copied().collect();
        assert!(
            only_zoo.is_empty() && only_man.is_empty(),
            "金标必须与 zoo 定义**一一对应**（zoo {} / manifest {}）：\n  \
             有定义无金标 {} 条：{:?}\n  有金标无定义 {} 条：{:?}",
            zoo_ids.len(),
            man_ids.len(),
            only_zoo.len(),
            only_zoo,
            only_man.len(),
            only_man
        );
        for ent in entries {
            let id = ent["alpha_id"].as_str().unwrap_or("?");
            for k in ["panel", "golden"] {
                let f = ent[k].as_str().unwrap_or("");
                assert!(
                    dir.join(f).exists(),
                    "{id}: manifest 的 {k}={f} 在盘上不存在"
                );
            }
        }
    }

    // 面板缓存：同一组的面板只解析一次
    let mut panel_cache: BTreeMap<String, (Grid, Vec<String>, Vec<String>)> = BTreeMap::new();
    let mut failures: Vec<String> = Vec::new();

    for ent in entries {
        let id = ent["alpha_id"].as_str().unwrap();
        let panel_file = ent["panel"].as_str().unwrap();
        let golden_file = ent["golden"].as_str().unwrap();

        let def: &RawDef = reg
            .defs
            .iter()
            .find(|d| d.id == id)
            .unwrap_or_else(|| panic!("zoo 里找不到 {id}"));

        let panels: BTreeMap<String, Grid> = {
            let (header, rows) = read_csv(&dir.join(panel_file));
            let mut m = BTreeMap::new();
            for name in ["close", "open", "high", "low", "volume", "amount", "vwap"] {
                if !header.iter().any(|h| h == name) {
                    continue;
                }
                let key = format!("{panel_file}#{name}");
                let g = if let Some(cached) = panel_cache.get(&key) {
                    cached.0.clone()
                } else {
                    let (g, dates, codes) = to_grid(&header, &rows, name);
                    panel_cache.insert(key.clone(), (g.clone(), dates, codes));
                    g
                };
                // 全 NaN 的派生列（如 qlib158/academic 无 vwap）不塞进面板，避免"假列"
                if g.data.iter().all(|v| v.is_nan()) {
                    continue;
                }
                m.insert(name.to_string(), g);
            }
            m
        };

        let (header, rows) = read_csv(&dir.join(golden_file));
        let (want, _, _) = to_grid(&header, &rows, "value");
        // 例外容差（manifest `tolerance_abs`，需同时给 `exception` 说明；见 compare() 文档）
        let tol_abs = ent["tolerance_abs"].as_f64();
        if tol_abs.is_some() {
            assert!(
                ent["exception"]
                    .as_str()
                    .map(|s| !s.is_empty())
                    .unwrap_or(false),
                "{id}: 用了 tolerance_abs 却没写 exception 说明 —— 例外必须留痕"
            );
        }

        match eval_def(def, &panels) {
            Err(e) => failures.push(format!("{id}: 求值失败 {e}")),
            Ok(ours) => {
                if let Err(e) = compare(id, &ours, &want, tol_abs) {
                    failures.push(e);
                }
            }
        }
    }

    assert!(
        failures.is_empty(),
        "金标对拍有 {} 条不过：\n{}",
        failures.len(),
        failures.join("\n")
    );
}

/// 诊断用（`cargo test -- --ignored --nocapture dump_gtja130`）：打印 gtja191_130 的中间量，
/// 与参考侧（`工作区\因子系统_20261008\04_金标差异诊断.py`）对照，定位 NaN 判定分歧。
/// 平时 `#[ignore]`，不参与门禁。
#[test]
#[ignore = "诊断用，非门禁判据"]
fn dump_gtja130_intermediates() {
    let dir = fixtures_dir();
    let (header, rows) = read_csv(&dir.join("panel_gtja191_p2.csv"));
    let mut panels: BTreeMap<String, Grid> = BTreeMap::new();
    for name in ["close", "open", "high", "low", "volume", "amount", "vwap"] {
        let (g, _, _) = to_grid(&header, &rows, name);
        panels.insert(name.to_string(), g);
    }
    let nd = panels["close"].n_dates;
    let subs = [
        "rank(vwap)",
        "rank(volume)",
        "ts_corr(rank(vwap), rank(volume), 7)",
        "decay_linear(ts_corr(rank(vwap), rank(volume), 7), 3)",
        "rank(decay_linear(ts_corr(rank(vwap), rank(volume), 7), 3))",
        "ts_mean(volume, 40)",
        "ts_corr((high + low) / 2, ts_mean(volume, 40), 9)",
        "safe_div(rank(decay_linear(ts_corr((high + low) / 2, ts_mean(volume, 40), 9), 10)), rank(decay_linear(ts_corr(rank(vwap), rank(volume), 7), 3)))",
    ];
    for code in 0..panels["close"].n_codes {
        println!("== code#{code} ==");
        for s in subs {
            let ast = crate::alpha::parse_expr(s).unwrap();
            let ctx = crate::alpha_ops::Ctx {
                panels: &panels,
                n_dates: nd,
                n_codes: panels["close"].n_codes,
                defs: None,
            };
            let g = crate::alpha_ops::eval(&ast, &ctx).unwrap();
            let vals: Vec<String> = (66..77).map(|d| format!("{:.6}", g.at(code, d))).collect();
            println!("  {s:70} {}", vals.join(" "));
        }
    }
}

/// 自研因子（zoo=adata）的**自金标**生成器（2026-10-10，一次性；产物入库）。
///
/// 背景：金标测试要求 zoo 定义集 == manifest 金标集（一一对应）。自研因子没有第三方参考实现
/// ⇒ 只能用**本仓引擎在同一条 `eval_def` 路径上**生成金标（"自金标"）：它不证明"与文献一致"，
/// 但能锁住**算子语义回归**（算子/OPSET 变更会让它变红，迫使按契约递增 OPSET）。
///
/// 用法：cargo test emit_self_goldens_for_adata -- --ignored --nocapture
#[test]
#[ignore]
fn emit_self_goldens_for_adata() {
    let dir = fixtures_dir();
    let reg = load_registry(&zoo_dir()).expect("registry");
    let text = std::fs::read_to_string(dir.join("manifest.json")).expect("manifest");
    let v: serde_json::Value = serde_json::from_str(&text).expect("manifest json");
    let entries = v["entries"].as_array().expect("entries").clone();
    for id in [
        "adata_etf_accel",
        "adata_etf_trendq",
        "adata_etf_mom20",
        "adata_etf_mf2",
        "adata_etf_mom60",
        "adata_etf_mom120",
        "adata_etf_mom250",
        "adata_etf_umd12_1",
        "adata_etf_rev5",
        "adata_etf_rev10",
        "adata_etf_lowvol20",
        "adata_etf_sharpe60",
        "adata_etf_amtchg",
        "adata_etf_magap60",
        "adata_etf_fuse_eq",
        "adata_etf_fuse_ic",
        "adata_etf_fuse_icir",
    ] {
        let ent = entries
            .iter()
            .find(|e| e["alpha_id"] == id)
            .unwrap_or_else(|| panic!("manifest 缺 {id}"));
        let panel_file = ent["panel"].as_str().unwrap();
        let def = reg.defs.iter().find(|d| d.id == id).expect("zoo def");
        let (header, rows) = read_csv(&dir.join(panel_file));
        let mut panels: BTreeMap<String, Grid> = BTreeMap::new();
        let mut dates: Vec<String> = Vec::new();
        let mut codes: Vec<String> = Vec::new();
        for name in ["close", "open", "high", "low", "volume", "amount", "vwap"] {
            if !header.iter().any(|h| h == name) {
                continue;
            }
            let (g, d, c) = to_grid(&header, &rows, name);
            if g.data.iter().all(|x| x.is_nan()) {
                continue;
            }
            if dates.is_empty() {
                dates = d;
                codes = c;
            }
            panels.insert(name.to_string(), g);
        }
        let out = eval_def(def, &panels).expect("eval");
        let mut s = String::from("date,code,value\n");
        for (di, d) in dates.iter().enumerate() {
            for (ci, c) in codes.iter().enumerate() {
                let val = out.at(ci, di);
                let cell = if val.is_nan() {
                    String::new()
                } else {
                    format!("{val}")
                };
                s.push_str(&format!("{d},{c},{cell}"));
                s.push('\n');
            }
        }
        let f = dir.join(ent["golden"].as_str().unwrap());
        std::fs::write(&f, s).expect("write golden");
        println!("已写 {}", f.display());
    }
}
