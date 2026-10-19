
> 本文件自 AGENTS.md 拆出（2026-09-23 渐进式披露重构）；权威修订从 AGENTS.md 入口索引。

### Rust —— 正式计算引擎（唯一正式计算资产）

- 位置：`scripts\md_tools\`，单二进制制品模式：编译一次反复运行，日更运维**永不触发编译**
- 职责：一切长期重复运行的计算与写入——复权入库（`build-biz`）、指标计算（`build-ind`），
  以及后续新增的派生/聚合/导出类正式计算
- 新计算需求一律以子命令形式加入，照抄 `build-biz` 模式
  （全量/日更/对账三模式 + import_log 幂等 + 事务原子落库）
- **开发工作流（2026-09-23 定稿；全文见 `工作区/Rust工作流_20260923/Rust开发工作流_20260923.md`）：单 profile 制 + 四环 + 四重防呆（实测 rustc 1.98.1）：
  ① 编辑环 `build.py check`（自动注入 --release，实测 0.5~0.8 秒）；② 验证环 `build.py test --release`（**2026-10-19 实测：全 target passed 合计 484 例 / 16 个 target**；2026-10-03 记的 193 例、2026-10-11 记的 354 例均为当时值，测试随代码增长 ⇒ **以命令输出为准**）；
  ③ lint 门 `build.py clippy --release`（~1.2 秒）+ 格式门 `build.py fmt -- --check`（2026-09-27 复测全 workspace 已绿，格式门常开）；
  ④ 交付环 `build.py build --release`（增量 6.6 秒 / no-op 0.6 秒）。冷编（bundled DuckDB C++ 首次拉起）只发生一次；
  **dev profile 全面禁用**（debug/release 各存一份 C++，碰 dev = 10~30 分钟 + 7.4 GB）—— `build.py` 硬性拦截：
  强制注入 --release、拒绝 --profile dev、拒绝 cargo clean、CARGO_TARGET_DIR 锁定原位。
  `target/release` **永不清理**（2026-09-27 实测 7.0 GB；`target/debug` 为纯残渣可删）；bash 中 cargo 不在 PATH，构建一律走 `build.py` 包装。
- **Cargo workspace（2026-09-23 库根落地；2026-09-24 四成员齐；**2026-10-19 起 5 个成员** —— 新增 `crates/adata_log`）**：`E:/A-data/Cargo.toml`（resolver=3，成员
  `scripts/md_tools`（数据引擎）+ `apps/sim_train_rs`（sim_train 迁 Rust）+ `crates/sim_core`（策略层口径层）+ `crates/adata_log`（Rust 日志库，与 Python `日志.py` 同构）+
  `apps/strategy_rs`（策略层撮合引擎/股票池 CLI））+ `E:/A-data/.cargo/config.toml` 兜底 target-dir；全项目共享
  一份 DuckDB C++ 缓存（新成员免二次冷编）。`Cargo.lock` 权威在库根（成员目录旧 lock 勿改）；新增成员两步 =
  建 crate（edition 2024）→ 加进根 members。冷编触发清单（动前先告知用户）：新增/升级依赖、改 features、升级 rustc、删 target/release，均 30 分钟级。
