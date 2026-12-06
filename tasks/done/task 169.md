# task 169 · field-pick 现场装配取消静默日历默认窗

- 状态：完成
- 关联：task 168（`matchup-snap` 已要求显式窗口）；task 123 / 125（`field-pick` 与 `--matrix-snap`）；task 165 P1 与 task 167 判决不改

## 背景

task 168 关掉了 `bfsim matchup-snap` 的 argparse 默认窗 `2026-09-16..2026-11-14`。`field-pick` 的同一对默认被留在原地，理由是那条路径不写 matchup 快照。2026-12-05 的静默复用走的是「matchup-snap 把默认窗写进快照，field-pick `--matrix-snap` 再读快照」。本任务核对 `field-pick --from/--to` 自己还会不会在不写快照的情况下改结果。

## 调用方核对（改代码前）

grep `field-pick`、`2026-09-16`、`2026-11-14`：

- `--from` / `--to` **只在**「有 `--intl-db` 且没有 `--matrix-snap`」时被读取：传入 `intl_cells_from_db`，并写入 `intl_meta`，从而决定真实格和 `window_gap_days` 告警。不传参时 argparse 填上 `2026-09-16` / `2026-11-14`，报告会按这对日期装配。这就是还能静默改结果的路径。
- `--matrix-snap` 不读这两个参数。格与错位告警的窗口来自快照 `meta.date_from` / `meta.date_to`。与 `--matrix-snap` 同时传入 `--from` / `--to` 不改变 stdout（含 28/29 天告警）。
- 没有 `--intl-db` 时（仅 sim / 缺格，或仅 `--matrix-snap`）这两个参数不参与计算。`prep` 走库函数 + 快照，不经这条 CLI 默认。
- 可执行调用：`tests/test_matchup_snap.py` 的内联对拍已显式传窗；28/29 天告警测试走 `--matrix-snap` 且不传 `--from` / `--to`。
- `README.md` §9 的 `field-pick --intl-db` 示例仍写着 `2026-09-16..2026-11-14`，看起来像内置默认窗。改为占位符。
- 其余命中是历史记录、赛制快照名 `standard-2026-09-16`、或 `--matrix-snap` 复读命令。不改写 task 165 / 167 与既有 dig。

## 设计定案

- **D-169-1 现场装配省略即失败。** `--intl-db` 且未给 `--matrix-snap` 时，`--from` 与 `--to` 必须同时给出。缺一或两者都缺：退出码 1，打印明确错误，不查库、不打印选卡报告。不换成另一对写死日期，也不做滚动默认。
- **D-169-2 显式窗口照用。** 调用方传入的日期（包括手写的 `2026-09-16..2026-11-14`）原样进入 `intl_cells_from_db` 与错位比较。不同窗口可以装配出不同报告。
- **D-169-3 `--matrix-snap` 不读命令行窗口。** 快照 meta 是该路径的唯一窗口。同时传入 `--from` / `--to` 不改变报告，也不另报冲突（参数在此路径无效果，帮助文本写明不读取）。没有 `--intl-db` 时不要求窗口。
- **D-169-4 告警阈值不动。** `window_gap_days > 28` 才告警；等于 28 不告警。不改池，不入库结果 JSON，不发明权重，不改 task 165 P1 与 task 167 的判决，不扩展 167 家族。`mik_moe:677868` 仍只是实验底板。

## 验收标准（测试清单）

- [x] `--intl-db` 省略 `--from` 与 `--to`：退出码 1；stdout 说明必须同时给出这两个参数；不含 `2026-09-16` 与 `2026-11-14`；不打印选卡报告，也不打印错位告警。
- [x] `--intl-db` 只给 `--from` 或只给 `--to`：同样失败，不打印报告。
- [x] `--help` 不再把这对日期标成默认，并写明与 `--intl-db` 同用时必填、无日历默认、`--matrix-snap` 不读取。
- [x] 显式传入窗口（含 `2026-09-16..2026-11-14`）时仍打印报告；夹具库内的 `2025-04-11..2025-08-31` 与该空窗的 stdout 不同。
- [x] `--matrix-snap` 同时传入与快照不同的 `--from` / `--to`：stdout 与不传这两参逐字相同，29 天告警仍在。
- [x] 无 `--intl-db` 时省略窗口仍成功打印报告。
- [x] field-pick：两窗起点相距 28 天不打印告警；相距 29 天打印「错位 29 天」且含 `>28`。
- [x] 相关 pytest 绿 + ruff 零告警。（命令与计数见结果节；先红后绿：省略窗口时旧实现退出码 0。）

## 实现要点

- argparse 去掉日历 `default`（`None`）。缺参检查放在 `_cmd_field_pick` 查库与 `format_field_pick` 之前；`--matrix-snap` 与 `--intl-db` 的既有冲突检查仍优先。
- 不改 `window_gap_days` 比较式。

## 结果与遗留

- **接口**：`--intl-db` 现场装配省略即失败。`--matrix-snap` 不读 `--from` / `--to`（同时传入也不改报告、不另报冲突）。没有 `--intl-db` 时不要求窗口。不另加滚动默认，也不把旧日期对换成新的写死对。
- **红→绿**：`tests/test_matchup_snap.py` 新增 7 测。红测时省略两端、只给一端的退出码都是 0；`--help` 不含「必填」。显式换窗、`--matrix-snap` 忽略命令行窗口、无 `--intl-db`、以及 28/29 天告警在改代码前已经是绿的，改完仍绿。
- **验证**（本机无 `config/battlefrontier.local.yml`，也无 `ptcgdb` / `torch`）：
  - `python3 -m pytest -q tests/test_matchup_snap.py tests/test_field_pick.py` → 34 passed
  - `python3 -m ruff check .` → All checks passed
  - `python3 -m pytest -q` 在收集 `tests/test_policy_train.py` 与 `tests/test_train_policy_weights.py` 时因缺少 `torch` 中断（2 errors）。
  - `python3 -m pytest -q --ignore=tests/test_policy_train.py --ignore=tests/test_train_policy_weights.py` → 2136 passed, 27 skipped, 19 failed, 13 errors。失败与 error 都是打不开本机卡牌库（`No module named 'ptcgdb'`、`No module named 'torch'`，或缺少 `config/battlefrontier.local.yml`）。
- **未改**：`window_gap_days` 比较式。池文件、结果 JSON、task 165 P1、task 167 判决、167 家族、`mik_moe:677868` 的实验底板定位均未改。
- **遗留**：无。
