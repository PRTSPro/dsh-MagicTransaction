# `crypto_magic_r5d.py` 的 **2026-11-09 版**（3x 组合读数的代码底本）

> 本目录只放**历史版本**，不参与任何上线口径；当前在役文件 = `..\..\crypto_magic_r5d.py`。

## 文件身份

| 项 | 值 |
|:--|:--|
| 路径 | `apps\strategy\examples\crypto\magic\versions\20261109\crypto_magic_r5d.py` |
| sha256 | `30dfc644b134ad737a69241a28118f59c344d6946976a9797f7e6233305bc5aa` |
| 字节数 | 79,595 |
| CONFIG | `name=crypto_magic_r5d` / `market=crypto` / `freq=15min` / `manage`+`signals` 均在 |

## 为什么留这一份（2026-11-30，DEF-20261130-08 与 DEF-20261130-09 的连带）

`报告\回测\crypto_magic_r5d\` 下 **2026-11-08/09 的 24 个 run**（`run.json` 的
`strategy_sha256` 全 = 上面这个哈希，`params.leverage` 全 = **3.0**）就是研究里说的
**「3x 组合」读数**。这一版**从未进过 git**：

* `8f5c4791`（2026-11-11 merge）里同名文件是 `ea4b5390…`；
* `67d20d4e`（2026-11-23 清理工作树，把扁平路径搬进 `magic/`）后是 `1dd60c…`（= 当前在役）。

⇒ 换 mmr 档位表重跑 3x 时无法"同版本比同版本"。本轮把它从归档工作区**逐字节**取回入库
（4 份同哈希来源，任取其一即这份内容）：

```
G:\A-data_archive\工作区归档_20261126\R5E部署前体检_20261109\_export_ca161b3\apps\strategy\examples\crypto\crypto_magic_r5d.py
G:\A-data_archive\工作区归档_20261126\判据校准P4C11_20261110\_export\apps\strategy\examples\crypto\crypto_magic_r5d.py
G:\A-data_archive\工作区归档_20261126\判据校准P4C11_20261110\_export2\apps\strategy\examples\crypto\crypto_magic_r5d.py
G:\A-data_archive\工作区归档_20261126\判据校准P4C11_20261110\_export3\apps\strategy\examples\crypto\crypto_magic_r5d.py
```

**不修改内容**（改一个字节哈希就变，"同版本对拍"就不成立）：要加说明请写在本 README。

## 复现 3x 组合（同版本 + 同参数）

`params` 有 76 个键，别手抄 —— 从对应 run 的 `run.json` 原样取：

```powershell
# 以 11-09 的全窗口 3x run 为例（20240201~20261108）
$run = '报告\回测\crypto_magic_r5d\20261109_124212_20240201-20261108_full'
$p = & E:\A-data\.venv\Scripts\python.exe -c "import json,io,sys;print(json.dumps(json.load(io.open(sys.argv[1],encoding='utf-8'))['params'],ensure_ascii=False))" "$run\run.json"
& E:\A-data\.venv\Scripts\python.exe scripts\v2\adata.py app strategy backtest `
  --strategy apps\strategy\examples\crypto\magic\versions\20261109\crypto_magic_r5d.py `
  --start 20240201 --end 20261108 `
  --params $p `
  --maint-tiers 报告\元数据\crypto\mmr_tiers.json
```

⚠️ **投资口径的结论归生产模式（Javes）**：本文件只保证"代码可同版本重放"；
3x 读数在新档位表下的判读、能不能引用，由生产模式出。

## 同族历史版本

* `..\crypto_magic_r2.py` / `..\crypto_magic_r4.py`：11-11 merge 时的历史版本（另有 `run.json` 可查）。
* 当前在役：`..\..\crypto_magic_r5d.py`（`1dd60c…`，2026-11-20 之后）。
