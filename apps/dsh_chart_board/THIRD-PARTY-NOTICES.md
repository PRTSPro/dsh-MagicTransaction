# 第三方组件与义务（dsh_chart_board）

本包**随包分发**一份第三方前端图表库的原始发行文件。按 Apache License 2.0 的要求，
许可证全文与 NOTICE 原文随包保留，且**未改动被许可文件的任何字节**（只在外层加 DSH 模块外壳）。

## 1. KLineChart

| 项 | 值 |
|:--|:--|
| 名称 / 版本 | KLineChart（`klinecharts`）**10.1.0** |
| 上游 | https://github.com/klinecharts/KLineChart · npm：https://www.npmjs.com/package/klinecharts/v/10.1.0 |
| 许可证 | **Apache License 2.0**（https://www.apache.org/licenses/LICENSE-2.0） |
| 版权 | `Copyright (c) 2019 lihu`（见 `NOTICE-klinecharts.txt`） |
| 取用文件 | `dist/umd/klinecharts.min.js` |
| 取用来源 | `https://cdn.jsdelivr.net/npm/klinecharts@10.1.0/dist/umd/klinecharts.min.js`（= npm tarball 同文件） |
| 源文件大小 / sha256 | 239,687 B / `428b7c3bff6a74e121b4da8093bd0187d1c81b9fae8826f1143097280667a8a1` |
| 本包内位置 | `ui/client.vendor-klinecharts.js`（240,643 B，sha256 `15a6df21955feedfdefa0c876a89940a41ca6f038ed77750a336e7e1746a7ea9`） |
| 我们的改动 | **无**：UMD 原文逐字节不变，外面套 956 B 外壳 `window.__ModuleLoader__.load({ id:'@local/dsh-chart-board-ui', chunk:'client.vendor-klinecharts.js', factory:(require)=>{ var module={exports:{}}; var exports=module.exports; <UMD 原文> return module.exports } })` |
| 为什么这么分发 | DSH 客户端模块加载器按包内 chunk 路径分发 `.js`（`client.<name>.js`），且资产路由只白名单图片类型；UMD 需要套 `__ModuleLoader__.load` 才能被 `require.async('./client.vendor-klinecharts.js')` 取到 |

### 随包的许可证文件

- `LICENSE-klinecharts.txt` — Apache License 2.0 全文（202 行 / 11,329 B，取自
  `https://cdn.jsdelivr.net/npm/klinecharts@10.1.0/LICENSE`，原样未改）。
- `NOTICE-klinecharts.txt` — 上游 NOTICE 原文（133 B），内容：

```
KLineChart
Copyright (c) 2019 lihu

TradingView Lightweight Charts
Copyright (с) 2019 TradingView, Inc. https://www.tradingview.com
```

> Apache-2.0 §4(d)：若原作品带有 NOTICE 文件，再分发时必须一并保留其归属声明。
> 本包即按此保留 `NOTICE-klinecharts.txt`，且**未给它追加内容**。

### 升级步骤

1. 取新版 UMD（npm tarball 的 `dist/umd/klinecharts.min.js`），核对版本与 sha256；
2. `node tools/build-vendor-chunk.mjs --src <新 umd> --pkg @local/dsh-chart-board-ui`
   （脚本会打印 `version / srcBytes / outBytes / shellBytes / srcSha256`）；
3. `node tools/verify-chunk.mjs`（15 项，含 `version()==='10.1.0'` 断言 —— 版本变则同步改断言）；
4. 同步更新本文件的版本 / sha256 / 上游 URL，以及 `README.md` 的第三方小节；
5. 停用→启用 `@local/dsh-chart-board-ui`，浏览器复验（蜡烛 / VOL / MACD / KDJ / 十字光标）。

⚠️ KLineChart **v9 → v10 是破坏性变更**（`applyNewData`/`updateData` 已删除，必须走 `setDataLoader`）。
升级前先读 https://klinecharts.com/guide/data-integration 。

### 回滚

`ui/client.vendor-klinecharts.js` 是纯产物文件：`git checkout -- ui/client.vendor-klinecharts.js`
回到上一版，再停用→启用 UI 包即可。外壳与 UMD 的对应关系由 `tools/build-vendor-chunk.mjs` 保证可重建。
