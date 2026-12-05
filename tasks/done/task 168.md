# task 168 · matchup-snap 取消静默日历默认窗

- 状态：完成
- 关联：task 125（`bfsim matchup-snap`）；task 123（field-pick 错位告警）；task 165 P1（显式窗 `2026-10-04..2026-11-14`，本任务不改其记录）

## 背景

2026-12-05 一次 field-pick 复读用了 `results/matchup-snap-2026-11-22.json`。快照继承的 intl 窗是 `2026-09-16..2026-11-14`，相对场快照 `date_from` 2026-11-01 错位 46 天。`bfsim matchup-snap` 的 `--from` / `--to` 在 argparse 上的默认值就是这一对日期，所以调用方不传窗口时，这对日期仍会写进快照 meta。同日的 P1 刷新已经显式传入 `2026-10-04..2026-11-14`。本任务只关掉静默默认，不改 P1 记录，不改 task 167 的判决。

## 设计定案

- **D-168-1 省略即失败。** `matchup-snap` 没有 field 快照或其他窗口来源参数，不能把窗口绑到另一份输入上。`--from` 与 `--to` 必须同时由调用方给出。缺一或两者都缺：退出码 1，打印明确错误，不写 `--out`。不换成另一对写死日期，也不做滚动默认。
- **D-168-2 显式窗口照写。** 调用方传入的日期（包括手写的 `2026-09-16..2026-11-14`）原样进入快照 meta。本任务不禁止那对日期，只禁止不传参时套用它。
- **D-168-3 field-pick 告警不动。** `window_gap_days > 28` 才告警；等于 28 不告警。`field-pick --from/--to` 的既有默认不在本任务范围：那条路径不写 matchup 快照。
- **D-168-4 不改历史判决。** 不改池文件，不入库结果 JSON，不发明权重，不改 task 165 P1 与 task 167 的判决正文，不扩展 167 家族。

## 调用方核对（改代码前）

grep `matchup-snap` 与日期 `2026-09-16` / `2026-11-14`：

- 可执行调用：`tests/test_matchup_snap.py` 三处 CLI 已显式传 `--from` / `--to`（测试窗 `2025-04-11..2025-08-31`）。
- `README.md` §9 的 `matchup-snap` 示例已显式传 `2026-09-16..2026-11-14`。改为占位符，并写明两个参数必填，避免示例看起来像内置默认窗。
- 其余命中是历史记录、赛制快照名 `standard-2026-09-16`、field-pick 示例，或实验注释里并不执行的命令。不改写 task 165 / 167 与既有 dig。

## 验收标准（测试清单）

- [x] 省略 `--from` 与 `--to`：退出码 1，不创建输出文件；stdout 说明必须同时给出这两个参数，且不含 `2026-09-16` 与 `2026-11-14`。
- [x] 只给 `--from` 或只给 `--to`：同样失败，不落盘。
- [x] `--help` 不再把 `2026-09-16` / `2026-11-14` 标成默认，并写明必填。
- [x] 显式传入窗口（含 `2026-09-16..2026-11-14`）时，快照 meta 等于传入值。既有显式窗口测试保持通过。
- [x] field-pick：两窗起点相距 28 天不打印告警；相距 29 天打印「错位 29 天」且含 `>28`。
- [x] pytest 绿 + ruff 零告警。（命令与计数见结果节；先红后绿：省略窗口时旧实现退出码 0，并打印 `窗口 2026-09-16..2026-11-14`。）

## 实现要点

- argparse 去掉日历 `default`。缺参检查放在 `_cmd_matchup_snap` 写文件与查库之前，退出码与文案对齐 `field-snap` 的失败打印（stdout，返回 1）。
- 不改 `window_gap_days` 与 `field-pick` 的 `--from` / `--to` 默认。

## 结果与遗留

- **接口**：省略即失败，不另加「绑定 field 快照」旗标。`matchup-snap` 没有窗口来源参数，绑定旗标会变成第二套静默入口。`field-snap` 已是同一模式（导出缺 `--from` / `--to` 则返回 1）。
- **红→绿**：`tests/test_matchup_snap.py` 新增 6 测。红测时省略两端退出码 0，stdout 含 `窗口 2026-09-16..2026-11-14`；只给一端则另一端仍填旧默认。
- **验证**（本机无卡牌库，全量里依赖 `config/battlefrontier.local.yml` 的用例仍失败，与本改动无关）：
  - `python3 -m pytest -q tests/test_matchup_snap.py tests/test_field_pick.py` → 27 passed
  - `python3 -m ruff check .` → All checks passed
  - `python3 -m pytest -q --tb=line` → 2183 passed, 28 skipped, 6 failed, 13 errors。失败与 error 都是打不开本机卡牌库（`unable to open database file` 或缺少 `config/battlefrontier.local.yml`）。
- **未改**：`field-pick --from/--to` 默认仍是 `2026-09-16` / `2026-11-14`（不写快照）。`window_gap_days` 比较式未动。池文件、结果 JSON、task 165 P1、task 167 判决均未改。
- **遗留**：无。
