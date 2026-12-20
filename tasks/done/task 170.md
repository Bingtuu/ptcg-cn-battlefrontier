# task 170 · field-snap 合格口径只保留 standard + 探针显式报告有表无 N

- 状态：完成
- 关联：task 156（field-snap）/ 158（签名）/ 161（内容签名）/ 162（newer 收紧到合格口径）；Owner 2026-12-20 拍板排除 expanded

## 背景

上游 `tournaments.format` 目前为 `standard` / `expanded`（无 NULL）。`v_tournament_weights` 未暴露 `format`，`ptcgdb.sdk.stats_usage` 也不接受 format 过滤。2026-12 月初窗 19 场合格赛事里混入 2 场 expanded，field-snap 导出与探针把开放赛制算进了标准赛备赛分布。

同时，task 162 之后探针只哈希合格行。库中若存在「已有牌表（`deck_appearances` 行数 > 0）但 `static_weight IS NULL`」的个人常规赛，探针仍返回 fresh（exit 0），容易误判数据已齐。

## 目标

1. field-snap 合格口径只保留 `format = 'standard'`。`probe`、签名（`n_qualified` / `content_sha256` / `max_date`）与 `export_field_snap` 同口径。prep 走 `export_field_snap`，一并生效。
2. `field-snap --probe` 对「有表无 N」显式报告。不改 `QUALIFIED_WHERE` 的既有条件，不改 fresh / stale 判定与退出码（0 = fresh，3 = stale），不发明权重，不把出场行数当 `participant_count`。

## 设计定案

- **D-170-1 format 过滤是附加条件，不改写 `QUALIFIED_WHERE`。** 既有 `(division master-or-NULL) AND is_qual=0 AND is_team=0 AND basis=cn AND static_weight IS NOT NULL` 保持原句。有 `tournaments.format` 时再要求 `format = 'standard'`；无 `tournaments` 表或无 `format` 列时干净退化，既有轻量 fixture 行为不变。
- **D-170-2 导出只读过滤。** 上游库只读。有 format 列时，把库备份到临时副本，仅在副本上剔除 `format != 'standard'` 的赛事，再对副本调用钉口径 `stats_usage`。不改上游、不改写 `static_weight`、不重算权重。无 format 列时仍直接读原路径。backup 或剔除失败时关闭连接并删除临时副本，再抛出原异常，不在 `/tmp` 留 591MB 级残留。
- **D-170-3 快照记录口径。** 仅当 sqlite 源确实带 `tournaments.format`（走过 standard 过滤，或确认库内已无非 standard 行）时，新快照才写 `meta.format` 与 `meta.sig.format` = `"standard"`。jsonl dist 目录与无 format 列的库未做该过滤，省略这两键，不误标。旧快照缺这两键时 probe 不崩，仍按日期 / 签名比对。
- **D-170-4 有表无 N 只报告。** 扫描 `date >=` 快照 `date_from`（无窗则全库）且符合 standard + cn + master-or-NULL + 非 qual + 非 team + `static_weight IS NULL`、且 `deck_appearances` 行数 > 0 的赛事。0 出场空预告不计入。缺 `deck_appearances` 表时报告空列表。fresh / stale 与退出码不变；即使 fresh 也打印「有 X 场有牌表但无权重/人数，未进合格口径」。
- **D-170-5 短清单同口径。** `swap-search --list-only` 复用合格场窗。有 `tournaments.format` 时同样只收 standard，避免 expanded 牌表进入对照总体。

## 验收标准（测试清单）

- [x] 有 `tournaments.format` 时，窗内 expanded 合格行不计入 `qualified_count` / `content_sha256` / 探针 latest；窗外仅新增 expanded 合格赛事不判 newer。
- [x] 导出在有 format 列时对临时副本调用 `stats_usage`，副本不含 expanded；上游原库行数与内容不变。无 format 列时仍打开原路径。
- [x] sqlite 且有 format 列时，新快照 `meta.format` 与 `sig.format` 为 `"standard"`。jsonl 目录与无 format 列的库不写这两键。旧快照无 format 键时 probe 不崩。
- [x] `_write_standard_copy` 在 backup 失败时删除临时文件，不留残留。
- [x] 轻量 fixture（仅 `v_tournament_weights`、无 tournaments / 无 format）既有 probe / export 测试保持通过。
- [x] 有表无 N：结构化结果含计数与明细（`tournament_id` / `date` / `n_appearances` / `name` 如有）；文本含「有 X 场有牌表但无权重/人数，未进合格口径」；fresh 仍 exit 0。
- [x] 0 出场空预告不进入有表无 N 告警。
- [x] 缺 `deck_appearances` 的轻量 fixture 不崩、不误报。
- [x] `ruff check .` 与 `python -m pytest -q` 全绿（缺本机库 / ptcgdb / torch 的测试按 #38 干净 skip）。

## 范围外

- 不改上游库，不给 `stats_usage` 加参数，不发明权重。
- 不改 task 165 P1 / task 167 判决，不锁定报名表，不改 `config/target-pool.v2.yml`。
- 不动 PR #10。

## 实现要点

- `field_snap.py`：schema 探测 + format 附加过滤；导出临时副本；probe 结构化结果与文本格式化。
- CLI `--probe` 打印 fresh/stale 之外的有表无 N 段。
- `shortlist.py`：有 format 列时对照总体排除 expanded。

## 结果与遗留

- **接口**：`QUALIFIED_WHERE` 原句保留。有 `tournaments.format` 时附加 `format = 'standard'`。导出对含 expanded 的库走只读备份 + 副本剔除，再调用原钉口径 `stats_usage`。`probe_field_snap` 返回结构化结果；`format_field_snap_probe` 打印有表无 N。`--probe` 退出码仍是 0 = fresh、3 = 其他。
- **红→绿**：`tests/test_field_snap.py` 新增 13 测，`tests/test_shortlist.py` 新增 1 测。红测时 expanded 计入合格数、窗外 expanded 误报 newer、导出仍打开原库、probe 不报有表无 N。
- **验证**（本环境无本机 `ptcg-cn.db`、无 `ptcgdb`、无 `torch`）：
  - `ruff check .` → All checks passed
  - `python3 -m pytest -q` → 2156 passed, 59 skipped
- **未改**：池文件、task 165 P1、task 167 判决、报名表、PR #10。
- **补修（PR #41 审阅）**：`_write_standard_copy` 异常路径关闭连接并删除临时 `.db`；jsonl 目录与无 format 列导出不再误标 `format=standard`。
- **遗留**：jsonl 目录导出不走 sqlite format 副本（field-snap 探针本就 sqlite-only），因此也不标注 `format=standard`。
