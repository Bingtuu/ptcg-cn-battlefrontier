# task 167 · 多龙底板预注册家族对照

- 状态：完成（2026-12-05：F1 与 F2 各 40,000 局已跑完，均 COMPLETE，均未过四门，均不采纳；家族冻结。实验底板 `mik_moe:677868` 仍不是锁定的报名表，也不是参赛名单）
- 关联：备赛目标环第 3 步（2026-11-28 Owner 收窄定位：当前场备赛工具）。顺序固定：① task 165 场权重与 field-snap / field-pick 重跑 → ② task 166 锁底板后的邻域短清单与家族记账 → ③ 本任务在 165 之后的底板上做一轮预注册家族对照，然后冻结。165 若无法赋权，本任务可以沿现行 20 场排序开跑，底板标为暂定（用 165 当时规定的那句），不得把暂定读成已锁定报名表。本轮是一次实验，不是新的搜索产品。2026-12-05 起，开跑所用的实验底板、场窗、暂定句和家族以下面的冻结记录为准；20 场那句只留在立项路径里，不再当作本轮的窗。

## 目标

在预注册清单冻结之后，每个候选跑一批与 task 164 同形的成对完整批次，用已经落地的四门和 `family_size` 一起判读。过全部门的候选只记为实战候选。任一未过的门只记下方向，不改牌表。本轮结束后冻结：不再往这张表或这族结果上叠下一张牌。

2026-12-05 的文档更新把实验底板、暂定窗和家族写死，仍然不建实验 yml、不开对局。yml 与牌表留到执行阶段、第一局之前。

## 冻结记录（2026-12-05，第一局之前）

验收清单的第一项在这里满足。对局还没有开始。

- 实验底板 `deck_id` = `mik_moe:677868`。这是 task 163 的首选、task 164 的 base，也是 `config/target-pool.v2.yml` 多龙巴鲁托代表表。它是 **167 的实验底板**。它不是已锁定的报名表，也不是已锁定的参赛名单。165 的 44 场重跑没有改池，没有把这张表写进报名锁定。
- 场窗 = `2026-11-01..2026-11-29`。官方已加权合格赛事 `n_qualified=44`。窗是暂定的。
- 暂定句：「暂定窗 = 官方已加权 44；六场有表无 N 未入快照。」
- `family_size = 2`。
- 冻结清单全文，只有这两行（166 短清单的 `kind=owner-tech`，`n_lists=0`）：
  1. F1 不公印章 [CSV8C-173] −1 → 新冲天能量 [CSV7C-203] +1
  2. F2 粉碎之锤 [30thDC-029] −1 → 老大的指令 [30thDC-039] +1
- 166 短清单没有额外的 `print-diff` 或 `ace-slot` 行，因此没有待并入的追加行。短清单目录 `results/shortlist-677868-2026-12-05`（不进 git）的日期是 2026-12-05，早于任何 167 对局。

未入快照的六场是 11-28/29、有牌表、`participant_count=0`、因而没有 `static_weight` 的赛事：3828 吉士卡牌、3829 剑客桌游NesT、3821 口袋卡牌、3826 宝卡游艺、3827 大连官方道馆、3832 苏州杠柒卡社。牌表量级约 64（原文 ~64 lists）；本文件不把「约」收成精确张数，也不发明权重。`mik_moe:3817` 仍是空的 11-22 预告，不是这六场之一。

矩阵复用 `results/matchup-snap-2026-11-22.json`（缺格 0）。文件名里的 11-22 是导出/复用戳，不是 intl 窗的起点。池仍是 11 套：对手 10 个，每候选 10 × 2000 × 2 = 40,000 局。种子预留仍从 780000 起（核对见「跑法」）。

报告头保留三件事：上面的暂定句、下面的 46 天错位告警、以及「sim 口径不构成真实胜率预测」。结论强度下调。field 快照 `date_from` 是 2026-11-01，所复用 intl matchup 快照的 `date_from` 约 2026-09-16，错位 46 天（>28）。这次 field-pick 排序仍作为读数留下，不把它读成无效。

立项时的 20 场暂定句是：「暂定底板 = 现行 20 场排序下的池代表表；11-21/22 未加权场未入快照。」那句对应「165 无法赋权、沿 20 场开跑」。2026-12-05 的合格窗已经是官方加权 44 场，暂定原因是窗内六场有表无 N。本轮用冻结记录里的暂定窗句子。

## 底板

见上一节。实验底板不再等另一张 `deck_id`。165 若日后改池或改对手数，本任务停下来重写冻结记录，不沿用 10 对手；在那之前不改本节。

## 预注册家族

2026-12-05 冻结，早于第一局。`family_size = 2`。每份 prep yml（执行阶段才写）写同一个数。校正沿用 task 159 已有行为：只有全显著门使用 α/M，逐格 p 仍报原始值；全正、零回吐、COMPLETE 不另加一套校正。不改 `mod_check.py` 的公式。M=2 时全显著门阈值 0.025。

### F1 · ACE 槽（164 的再登记，不是采纳）

- 换出：不公印章 [CSV8C-173] ×1
- 换入：新冲天能量 [CSV7C-203] ×1
- task 164 已跑过这一刀，留档：40,000 局零失败，池内条件期望 78.1% → 80.8%（Δ +2.7pp）；门为全正 ❌ / 全显著 ❌ / 零回吐 ❌ / COMPLETE ✅；未采纳。Owner 另述 +2.73pp。本仓归档没有更细的一位小数，执行时以那次 `verdict.json` 的原始差分为准，本文不补写精度。
- 场窗相对 164 已经变了（现为 `2026-11-01..2026-11-29`、官方加权 44）。这一刀在本家族里重跑。164 的「未过门」不能直接当成新家族的判决，也不能反过来当成采纳。实验底板的 `deck_id` 相对 164 没有换。
- 印刷保持这两张。task 164 记录两卡都有第二印刷（CSV8C-173/CSVM2bC-010、CSV7C-203/CSVM2bC-033），本轮不换印刷。

### F2 · Owner 点名 tech

- 换出：粉碎之锤 [30thDC-029] ×1
- 换入：老大的指令 [30thDC-039] ×1
- 张数来源：task 164 正文写明该表自带 4 张粉碎之锤；`experiments/t164-dragapult-neoupper.deck.txt` 为 4 行粉碎之锤 [30thDC-029]、3 行老大的指令 [30thDC-039]（该文件只改了 ACE 行）。换后锤 3、指令 4，同名 ≤4。
- 这一刀没有既有 sim 数字。开跑前不写预期方向。

### 166 短清单（2026-12-05；零追加行）

只读列举。留下的命令是 `--list-only`、窗、池、`--top-k 5`、下面两条 `--tech`，以及写出 `results/shortlist-677868-2026-12-05`。记录里没有 `--seed-start` / `--matrix-snap`；按 D-166-6，那次不写 prep yml。目录不进版本库。两条 `--tech` 就是 F1 与 F2，格式沿 task 166 的 `换出 [out_id] → 换入 [in_id]`：

```text
bfsim swap-search --list-only --deck mik_moe:677868 \
  --field-from 2026-11-01 --field-to 2026-11-29 \
  --pool config/target-pool.v2.yml --top-k 5 \
  --tech "不公印章 [CSV8C-173] → 新冲天能量 [CSV7C-203]" \
  --tech "粉碎之锤 [30thDC-029] → 老大的指令 [30thDC-039]" \
  --out results/shortlist-677868-2026-12-05
```

读数：`population.n_lists=68`，`omitted=0`，`family_size=2`。自然的印刷级一换一里，没有任何一条达到 `n_lists≥2`。清单上只有上面两行 Owner tech。F1 不与短清单另计一次。

另有一次只读的印刷级 L1：比较的是整副 60 张，对照总体是这 68 张表。最小 L1 = 4，落在 8 张表上，对应 8 个彼此不同的两卡差，每个 `n_lists=1`。两卡差不进入本家族。本轮不把它们收成候选。

冻结清单全文就是 F1 与 F2。此后再加行是另一轮，本轮不收。

## 跑法（执行阶段；本次文档更新不做）

每个候选一份现成 prep，不新写编排器：

- `entry.archetype: 多龙巴鲁托`
- `entry.deck_id` = `mik_moe:677868`
- `entry.modified` = 该候选的印刷级 decklist（60 行 `N 卡名 [card_id]`）
- `field` 窗 = `2026-11-01..2026-11-29`
- `games_per_cell: 2000`，`agents: heuristic`，strict 覆盖保持默认开
- `family_size: 2`
- 池仍是 11 套，对手 10 个，每候选 10 × 2000 × 2 = 40,000 局。2026-12-05 的重跑没有改池。矩阵复用 `results/matchup-snap-2026-11-22.json`。
- 种子：各候选互不重叠。预留从 780000 起、每候选 2000 个种子，按冻结清单顺序：F1 = 780000..781999，F2 = 782000..783999。2026-12-05 核对了 `experiments/` 里的 `seed_start` 字面量：780000..783999 之内没有 `seed_start`。向下邻近、文件里已经写明的占用是 task 164 的 770000..771999；向上最近的 `seed_start` 是 800000（`experiments/league-smoke.example.yml` 与 task 101 各 yml）。这次没有逐份重算每个起点往后占多少个种子。写入 yml 时再 `grep -rhoE "seed_start: [0-9]+" experiments/` 一次；起点不改，除非届时这段已经被占用。

判读用每份 prep 自己的 `batch.json` 走 `mod-check`（prep 已内部调用）。不把多条 mod 臂并进一个 batch。

报告头带上冻结记录里的暂定句和 46 天错位告警，结论强度按下调后的口径写。sim 数字保持「自对局结果，不构成真实胜率预测」。

## 范围外

- 从零生成卡组、遗传或进化模拟赛、重启 BC/RL 或 `value_guide`、无终止的 sim 爬坡。
- 用本轮去证明 163 与 164「一致」或推翻 164 的未采纳结论。164 的门结果保持原样；本轮是新家族下的新预注册。
- 过门后回写池文件、替换 `mik_moe:677868`、或把过门牌表当成 166 的下一轮底板。
- 未过门时按方向改一张牌「先用着」。
- 本轮之后在同一家族或同一张 sim 胜者上继续加候选。
- 把 L1=4 的两卡差补进本家族。
- 在本文件的冻结更新里跑对局、写 prep yml 或复制 decklist 进 `experiments/`。
- 为六场无 N 的赛事填写 `static_weight`。

## 验收标准（测试清单）

本任务无新产品代码。验收是预注册是否在开跑前写死，以及跑完后的判读是否守门。数字由执行阶段填进「结果与遗留」。

- [x] 开跑前本文件已写明：底板 `deck_id`、场窗、是否暂定、冻结清单全文、`family_size = 条数`。166 的追加行若存在，时间戳早于第一局。（2026-12-05 冻结记录：`mik_moe:677868`；窗 `2026-11-01..2026-11-29`、暂定，句子见该节；清单全文 = F1 与 F2；`family_size = 2`。166 没有 print-diff / ace-slot 追加行。）
- [x] 每候选一批成对完整对局：默认 40,000 局，或开跑前改写过的「对手数 × 2000 × 2」。零失败。`batch.json` 的 `mode=paired`，COMPLETE 为真；INCOMPLETE 时四门保持现有文案「不可判定」，不改表。（2026-12-05：F1 与 F2 各 40,000 局，`mode=paired`，COMPLETE，零失败。没有 INCOMPLETE。）
- [x] 每份 `verdict.json` 的 `meta.family_size` 等于冻结条数，`adopt_alpha = 0.05 / M`。M=2 时全显著门阈值 0.025，逐格 p 仍是原始值。（2026-12-05：F1 与 F2 均为 `family_size=2`、`adopt_alpha=0.025`。）
- [ ] 四门全过：结论写「实战候选」，不写「报名表已锁定」，不改 `config/target-pool.v2.yml`。（2026-12-05：F1 与 F2 都没有四门全过。结论写「未过门 / 不记实战候选」。不写报名表已锁定，不改池。本项不勾。）
- [x] 任一门未过：记下池内条件期望的方向与 Δpp，牌表保持底板。F1 即使再次出现正的 Δ，未过门也不采纳（164 已是先例）。（2026-12-05：F1 Δ +2.7488pp、F2 Δ +0.6141pp，方向均为正；未过门，不采纳。牌表保持实验底板 `mik_moe:677868`。）
- [x] 证据包沿用 prep 现成产物（`inputs/` sha256、`verdict.json`）。不新做打包器。（prep 写出的证据包留在 Owner 本机结果目录，不进本 PR。）
- [x] 结果写回本 task 之后，状态改为完成并声明冻结：下一张牌须新 task、新预注册、Owner 拍板。（家族已冻结：不再往这张实验底板或这族上叠下一张牌。）
- [x] 本立项 PR 的 diff 不含对局结果库、不含新的 prep yml。（冻结提交 `f60d42c` 与本次结果记录均不含结果库、prep yml 或牌表。）

## 实现要点

- 执行时按冻结的 F1/F2 写两份 prep。格式抄 `experiments/t164-prep-dragapult-neoupper.yml` 与同目录 decklist，只改牌表差、`family_size`（写 2）、种子与场窗。2026-12-05 留下的 `--list-only` 命令没有 `--seed-start`。`experiments/` 里仍然没有本家族的 yml 或牌表。短清单目录不进版本库；执行阶段再抄进 `experiments/`，不在本冻结里生成。
- F1 的机制说明沿用 task 164 已写的两句（不公印章是落后手的反应件，新冲天能量是二阶进化上的加速件），不在跑前加新的胜负预测。
- 启发式 agent 对这两张 ACE、对粉碎之锤与老大的指令的使用质量，164 已声明未单独校准。本轮结论保持这句限定，并保留「sim 口径不构成真实胜率预测」。
- 报告头保留 46 天错位告警（field `date_from` 2026-11-01，复用 intl 快照 `date_from` 约 2026-09-16）。结论强度下调。排序不因此作废。

## 结果与遗留

2026-12-05（Asia/Shanghai）Owner 本机跑完两候选。当时 HEAD = `f60d42c`。实验底板 `mik_moe:677868` 仍是 **167 的实验底板**。它不是已锁定的报名表，也不是已锁定的参赛名单。场窗 `2026-11-01..2026-11-29`，官方已加权 44，暂定。暂定句：「暂定窗 = 官方已加权 44；六场有表无 N 未入快照。」`family_size=2`，`adopt_alpha=0.025`。矩阵复用 `results/matchup-snap-2026-11-22.json`。权重沿用这场 44 场暂定 field-pick，没有新造权重。Workers 16。

46 天错位告警仍在：field 快照 `date_from` 是 2026-11-01，所复用 intl matchup 快照的 `date_from` 约 2026-09-16。文件名里的 11-22 是导出戳，不是 intl 窗的起点。结论强度下调。下面的数字是自对局结果，不构成真实胜率预测。启发式 agent 对这两张 ACE、对粉碎之锤与老大的指令的使用质量未单独校准（task 164 已声明，本轮沿用）。

两候选都是成对 40,000 局。`batch.json` 的 `mode=paired`，COMPLETE 为真，零失败。四门都没有全过，所以都不记实战候选，都不采纳。牌表保持实验底板。不改 `config/target-pool.v2.yml`。F1 基线 77.6264% 与 F2 基线 77.4017% 不同，是两份种子域不同的预期差，不另作解读。

开跑前的冻结记录留在上面，不改写。166 短清单没有额外的 print-diff / ace-slot 行。两卡差不入族。本机 prep yml、牌表、结果目录、`.db` 与跑批日志不进本 PR。

### F1 · ACE 不公印章 [CSV8C-173] −1 → 新冲天能量 [CSV7C-203] +1

```text
bfsim prep experiments\t167-prep-f1-neoupper.yml --workers 16 --results results\t167-f1-neoupper.db --out-dir results\t167-f1-neoupper
```

- 墙钟：2026-12-05 21:21:03 → 21:31:04 Asia/Shanghai，exit 0。
- `batch.json`：`mode=paired`，`seed_start=780000`，COMPLETE。
- verdict meta：`family_size=2`，`adopt_alpha=0.025`，code `f60d42c+dirty`。
- 失败：n_missing 合计 0；`n_base_sum=20000`，`n_mod_sum=20000`；`incomplete_reasons=[]`；`seed_gaps={}`。
- 池内条件期望：77.6264% → 80.3751%（delta_pp +2.7488）。
- 门：全正 ❌ / 全显著 ❌ / 零回吐 ❌ / COMPLETE ✅。
- 格：正/负/零 = 8/2/0。负格：joltik −0.30pp，dudunsparce −0.20pp。
- 未过门。不记实战候选。不采纳。

### F2 · tech 粉碎之锤 [30thDC-029] −1 → 老大的指令 [30thDC-039] +1

锤 4→3，指令 3→4。

```text
bfsim prep experiments\t167-prep-f2-bossorder.yml --workers 16 --results results\t167-f2-bossorder.db --out-dir results\t167-f2-bossorder
```

- 墙钟：2026-12-05 21:31:10 → 21:41:12 Asia/Shanghai，exit 0。
- `batch.json`：`mode=paired`，`seed_start=782000`，COMPLETE。
- verdict meta：`family_size=2`，`adopt_alpha=0.025`。
- 失败：missing 0；两臂各 20,000；incomplete 为空。
- 池内条件期望：77.4017% → 78.0157%（delta_pp +0.6141）。
- 门：全正 ❌ / 全显著 ❌ / 零回吐 ❌ / COMPLETE ✅。
- 格：正/负/零 = 7/3/0。负格：joltik −1.80pp，grimmsnarl −0.40pp，raging-bolt −1.25pp。
- 未过门。不记实战候选。不采纳。

### 冻结

家族现已冻结。不再往这张实验底板或这族结果上叠下一张牌。之后的牌须新 task、新预注册、Owner 拍板。`mik_moe:677868` 继续只作为实验底板。

本机未入库、本 PR 不加入：

- `experiments/t167-prep-f1-neoupper.yml` 与 `experiments/t167-f1-neoupper.deck.txt`
- `experiments/t167-prep-f2-bossorder.yml` 与 `experiments/t167-f2-bossorder.deck.txt`
- `results/t167-f1-neoupper/` 与 `results/t167-f1-neoupper.db`
- `results/t167-f2-bossorder/` 与 `results/t167-f2-bossorder.db`
- 两份跑批日志
