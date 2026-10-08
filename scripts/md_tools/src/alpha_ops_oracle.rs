//! 算子边界 oracle —— **设计 §10 第二层验收**（S7 缺的那一层，批3 R-07 补）。
//!
//! 金标层（`alpha_golden.rs`，23 条 alpha）只证明"**被用到的算子组合**与参考一致"；
//! 它管不到 `ts_argmax` 的并列、`ts_cov` 的恒值窗口、`delay(x,0)`、`sign(0)`、
//! `pow` 溢出这些**边界语义** —— 而 462 个因子里迟早会踩到。
//!
//! 这一层用**独立实现**（`scripts/v2/质检/因子算子金标生成.py`，pandas/numpy）为
//! **每一个算子**生成边界用例，Rust 侧逐格比对（`rtol=1e-12 / atol=1e-15 / NaN==NaN`）。
//!
//! 覆盖矩阵（R-08）是**机器判据**：`OPS` 里任一算子没有 oracle 用例 ⇒ 测试直接红
//! （否则夹具会静默落后于算子目录，正是"缺口不可见"的老问题）。
use crate::alpha;
use crate::alpha_ops::{self, Ctx, Grid, OPS};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

fn fixture_path() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("alpha/fixtures/ops/oracle.json")
}

fn read_fixture() -> Value {
    let p = fixture_path();
    let raw = std::fs::read_to_string(&p).unwrap_or_else(|e| {
        panic!(
            "读不到算子夹具 {}: {e}（先跑 因子算子金标生成.py）",
            p.display()
        )
    });
    serde_json::from_str(&raw).unwrap_or_else(|e| panic!("算子夹具 JSON 解析失败: {e}"))
}

/// 从用例的 `inputs` 推出面板维度并构建 Grid（样例以 [[code][date]] 存）。
fn build_inputs(case: &Value) -> (BTreeMap<String, Grid>, usize, usize) {
    let obj = case["inputs"].as_object().expect("inputs 必须是对象");
    let mut dims: Option<(usize, usize)> = None;
    let mut panels: BTreeMap<String, Grid> = BTreeMap::new();
    for (name, rows) in obj {
        let rows = rows.as_array().expect("inputs.<列> 必须是二维数组");
        let nc = rows.len();
        let nd = rows[0].as_array().expect("行必须是数组").len();
        match dims {
            None => dims = Some((nc, nd)),
            Some(d) => assert_eq!(d, (nc, nd), "用例内各输入面板维度必须一致（{name}）"),
        }
        let (nc, nd) = (nc, nd);
        let mut g = Grid::new(nd, nc);
        for (c, row) in rows.iter().enumerate() {
            for (d, v) in row.as_array().expect("行必须是数组").iter().enumerate() {
                // JSON null = NaN（夹具用 null 表示缺失）
                g.set(c, d, v.as_f64().unwrap_or(f64::NAN));
            }
        }
        panels.insert(name.clone(), g);
    }
    let (nc, nd) = dims.expect("用例至少一个输入");
    (panels, nd, nc)
}

fn cmp_cell(a: f64, b: f64) -> bool {
    if a.is_nan() || b.is_nan() {
        return a.is_nan() && b.is_nan();
    }
    let d = (a - b).abs();
    d <= 1e-15 + 1e-12 * b.abs()
}

/// R-07：逐用例比对（独立实现 = pandas/numpy）。
#[test]
fn operator_oracle_matches_independent_python_implementation() {
    let doc = read_fixture();
    let cases = doc["cases"].as_array().expect("cases 必须是数组");
    assert!(
        cases.len() >= 40,
        "夹具用例过少（{}）—— 是不是没重新生成？",
        cases.len()
    );

    let mut fails: Vec<String> = Vec::new();
    let mut n_cells = 0usize;
    for (i, case) in cases.iter().enumerate() {
        let op = case["op"].as_str().unwrap_or("?");
        let formula = case["formula"].as_str().unwrap_or("");
        let why = case["why"].as_str().unwrap_or("");
        let (panels, nd, nc) = build_inputs(case);
        let expr = match alpha::parse_expr(formula) {
            Ok(e) => e,
            Err(e) => {
                fails.push(format!("#{i} {op} 解析失败 `{formula}`: {e:?}"));
                continue;
            }
        };
        let ctx = Ctx {
            panels: &panels,
            n_dates: nd,
            n_codes: nc,
            defs: None,
        };
        let got = match alpha_ops::eval(&expr, &ctx) {
            Ok(g) => g,
            Err(e) => {
                fails.push(format!("#{i} {op} 求值失败 `{formula}`: {e}"));
                continue;
            }
        };
        let expect = case["expect"].as_array().expect("expect 必须是二维数组");
        for ci in 0..nc {
            for di in 0..nd {
                let want = expect[ci]
                    .as_array()
                    .and_then(|r| r.get(di))
                    .and_then(|v| v.as_f64())
                    .unwrap_or(f64::NAN);
                let ours = got.at(ci, di);
                n_cells += 1;
                if !cmp_cell(ours, want) {
                    fails.push(format!(
                        "#{i} {op} `{formula}` cell(c{ci},d{di}): ours={ours} want={want}  [{why}]"
                    ));
                }
            }
        }
    }
    assert!(
        fails.is_empty(),
        "算子 oracle 不符 {} 处（共比对 {n_cells} 格）：\n{}",
        fails.len(),
        fails
            .iter()
            .take(20)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n")
    );
    println!("  算子 oracle PASS：{} 用例 / {n_cells} 格", cases.len());
}

/// R-09：**分层分桶**对拍 —— 本仓契约（平均秩分桶）逐格比对，
/// 并把"与 pandas `qcut` 的关系"显式记录（非退化逐格一致 / 退化仅分区一致）。
#[test]
fn grouping_matches_documented_contract() {
    let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("alpha/fixtures/ops/groups.json");
    let raw = std::fs::read_to_string(&p)
        .unwrap_or_else(|e| panic!("读不到分组夹具 {}: {e}", p.display()));
    let doc: Value = serde_json::from_str(&raw).expect("groups.json 解析失败");
    let cases = doc["cases"].as_array().expect("cases 必须是数组");
    assert!(cases.len() >= 5, "分组用例过少");

    let mut fails: Vec<String> = Vec::new();
    let mut agree = 0usize;
    let mut disagree_names: Vec<String> = Vec::new();
    for case in cases {
        let name = case["name"].as_str().unwrap_or("?");
        let groups = case["groups"].as_u64().unwrap_or(5) as usize;
        let vals: Vec<f64> = case["values"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_f64().unwrap_or(f64::NAN))
            .collect();
        let expect: Vec<i64> = case["expect_groups"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_i64().unwrap_or(-1))
            .collect();
        // 稳定排序（并列保持原相对次序）⇒ 与 Python 侧 `sorted((v, i))` 同序
        let mut idx: Vec<usize> = (0..vals.len()).filter(|i| !vals[*i].is_nan()).collect();
        idx.sort_by(|a, b| {
            vals[*a]
                .partial_cmp(&vals[*b])
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let pairs: Vec<(f64, f64)> = idx.iter().map(|i| (vals[*i], 0.0)).collect();
        let assigned = crate::alpha_bench::assign_groups(&pairs, groups);
        let mut got = vec![-1i64; vals.len()];
        for (k, i) in idx.iter().enumerate() {
            got[*i] = assigned[k] as i64;
        }
        if got != expect {
            fails.push(format!("{name}: ours={got:?} want={expect:?}"));
        }
        if case["qcut_agrees"].as_bool().unwrap_or(false) {
            agree += 1;
        } else {
            disagree_names.push(name.to_string());
        }
    }
    println!(
        "  分层分桶：{} 用例，其中 {} 与 pandas qcut **逐格一致**；已登记偏差 {}（分区一致/组号不同、恒值截面 qcut 整体 NaN）",
        cases.len(),
        agree,
        disagree_names.join(" ")
    );
    assert!(fails.is_empty(), "分层分桶契约不符：\n{}", fails.join("\n"));
    assert!(
        !disagree_names.is_empty(),
        "分组夹具里没有任何'与 qcut 不同'的用例 —— 退化截面的契约就没被钉住"
    );
}

/// R-08：**覆盖矩阵**是机器判据 —— 任一算子无 oracle 用例即红；
/// 并打印"金标层（23 条 alpha）覆盖了哪些算子"，使缺口**可见**而不是隐形。
#[test]
fn every_operator_has_oracle_coverage() {
    let doc = read_fixture();
    let oracle_ops: BTreeSet<String> = doc["cases"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|c| c["op"].as_str().map(|s| s.to_string()))
        .collect();

    // 金标层覆盖：直接从 zoo 的 formula_text 里看哪个算子被用到
    let zoo_dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("alpha/zoo");
    let mut golden_text = String::new();
    let mut n_defs = 0usize;
    for entry in std::fs::read_dir(&zoo_dir).expect("读不到 zoo 目录") {
        let p = entry.expect("dir entry").path();
        if p.extension().and_then(|s| s.to_str()) != Some("jsonl") {
            continue;
        }
        for line in std::fs::read_to_string(&p).expect("读 jsonl").lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            if let Ok(v) = serde_json::from_str::<Value>(line) {
                if let Some(f) = v["formula_text"].as_str() {
                    golden_text.push_str(f);
                    golden_text.push('\n');
                    n_defs += 1;
                }
            }
        }
    }

    let mut missing: Vec<&str> = Vec::new();
    let mut golden_covered: Vec<&str> = Vec::new();
    let mut oracle_only: Vec<&str> = Vec::new();
    for spec in OPS {
        let in_golden = golden_text.contains(&format!("{}(", spec.name));
        if in_golden {
            golden_covered.push(spec.name);
        } else if oracle_ops.contains(spec.name) {
            oracle_only.push(spec.name);
        }
        if !oracle_ops.contains(spec.name) {
            missing.push(spec.name);
        }
    }
    println!(
        "  覆盖矩阵：OPS {} 个｜金标用到 {} 个（{n_defs} 条定义）｜**仅 oracle 覆盖 {} 个**（金标测不到）：{}",
        OPS.len(),
        golden_covered.len(),
        oracle_only.len(),
        oracle_only.join(" ")
    );
    assert!(
        missing.is_empty(),
        "以下算子**没有 oracle 用例**（夹具落后于算子目录）：{missing:?}\n\
         修法：在 因子算子金标生成.py 里补用例后重跑生成器"
    );
    assert!(
        !oracle_only.is_empty(),
        "所有算子都被金标覆盖？那这一层就没有增量价值 —— 复核判据是否失效"
    );
}
