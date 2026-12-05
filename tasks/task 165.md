# task 165 · 场数据权重补齐与选卡重跑

- 状态：诊断与重跑已记录（2026-11-29 的 37 场窗，2026-12-05 的 44 场暂定窗，以及同日夜间 Diupi-Yun 上的 P1 对阵快照刷新与零对局选卡复检；未锁定报名表）
- 关联：备赛目标环第 1 步（2026-11-28 Owner 收窄定位：当前场备赛工具）。顺序固定：① 本任务把场权重补齐到可以诚实重跑，或明确停下来等拍板 → ② task 166 在锁定的真实底板上出邻域短清单并按家族记账 → ③ task 167 在本任务之后的底板上做一轮预注册家族对照，然后冻结。若本任务无法赋权，167 可以沿现行 20 场排序继续，但底板必须标成暂定。前置留档：task 162（探针合格口径）/ task 163（窗 11-01..11-22、sig.n_qualified=20）/ task 156（`field-snap` / `field-pick`）。

## 目标

弄清「已有牌表出场、`static_weight` 仍为空」的赛事为什么进不了场快照；只在本仓真能修、且修法不发明权重时才改代码。权重一旦真实落地，或 Owner 书面接受暂定口径之后，用现成命令重跑 `field-snap` 与 `field-pick`，把排序记下来。在这份重跑记录落地之前，不把 `mik_moe:677868`、也不把 task 164 的 ACE 换卡写进报名锁定表。

## 已核对的事实（本仓记录，不是待查假设）

- 合格口径写在 `battlefrontier/runner/field_snap.py` 的 `QUALIFIED_WHERE`：`(division = 'master' OR division IS NULL) AND is_qual = 0 AND is_team = 0 AND basis = 'cn' AND static_weight IS NOT NULL`。`qualified_count`、`qualified_content_sha256`、task 162 之后的 `_LATEST_TOURNAMENT_SQL` 共用这一句。
- 本仓只读这张视图。`results_db.py` 的写入只覆盖实验结果表。AGENTS.md 的数据契约是主库只读。本仓没有计算或回写 `static_weight` 的函数。
- 探针在 task 162 之后对未加权行保持沉默是设计结果：`content_sha256` 只哈希已合格行（task 161 已写明「修订不触碰 `v_tournament_weights` 行则哈希不动」）。未加权新行不改变 `n_qualified`，也不改变内容签名，探针保持 `fresh`（退出码 0）。README §10 第 1 步「探针不动就不跑批」因此不能当成「本周末数据已经齐」。
- 2026-11-27 留档：最新合格日期 = 2026-11-22，该日 1 场 `static_weight=2.107`，窗 2026-11-01..2026-11-22 的 `sig.n_qualified=20`（task 162 真库对账、task 163 §1）。同日文字对未加权条数并不一致：task 163 写「11-21/22 另有 12 场已结束未加权」，task 162 遗留写「~10 条」。本任务以重新只读查询为准，不在文档里把两个旧数字揉成一个。
- 导出调用参数钉在 `STATS_USAGE_KW`（`include_qual=False`、`include_team=False`、`basis=cn`、`min_n=5`、`granularity=archetype`、`usage_basis=decks`）。`min_n=5` 是上游 `stats_usage` 的用量行门槛，与 `qualified_count` 不是同一道过滤。诊断要分别记下「合格赛事数」和「实际进入份额的行」。

## 待核实假设（Owner 2026-11-28 转达；核对结论在「结果与遗留」）

下列句子在核对前只是问题单。结论已写入「结果与遗留」，这里保留原问题，不把后来的数字回写进假设。

- 11-21/22 有 12 场非组队、`is_qual=0`、`static_weight IS NULL`。
- 其中 11 场已有牌表出场（每场 64 张、合计 704 张），但 `participant_count=0`。本仓产品代码与任务文档都没有 `participant_count` 这个列名；先看上游表或视图定义里有没有这一列或等价的选手数字段，没有就记「上游无此列」。
- `mik_moe:3817` 像是已加权场 `3824` 的空预告重复行；`3824` 自身出场不完整（128 名选手、45 行出场）。
- 11-15 有同类形态：6 场未加权但已有出场，合计 384 张牌表。
- 若这 11 场得到真实权重，窗内牌表数会明显上升，field-pick 排序可能移动。

立项时本工作区没有 `config/battlefrontier.local.yml`，也没有上游库，立项 PR 不跑这些查询。Owner 机器上的核对结论在「结果与遗留」。

## 范围外

- 从零生成卡组、遗传或进化模拟赛、重启 BC/RL 或 `value_guide`、无终止的 sim 爬坡。
- 做一套搜索来证明 task 163/164 的结论彼此一致。163 的排序与 164 的 +2.7pp 都是已归档读数，本任务不重跑对局去「验证它们」。
- 发明、插值、抄邻近场或按出场数臆造 `static_weight`。NULL 保持 NULL。
- 放宽 `QUALIFIED_WHERE`，把未加权行算进合格场或内容签名。
- 在重跑记录落地前锁定 `mik_moe:677868` 或「不公印章 → 新冲天能量」。

## 验收标准（测试清单）

诊断与重跑是本任务的交付。代码测试只在「本仓缺陷」那一支才写；停手那一支以诊断文档为验收，不配假权重夹具。

### 诊断（两条路都要）

- [x] 只读查询留档（命令、库的 `user_version`、查询原文、结果表）：窗内逐 tournament 的日期、`is_qual`、`is_team`、`basis`、`division`、`static_weight`，以及能否连上 `deck_appearances`（task 135 侦察脚本已用过的 `deck_appearances ⋈ tournaments ⋈ decks`）。出场数用 `COUNT(*)` 与 `COUNT(DISTINCT deck_id)` 分开记。留档见「结果与遗留」：本工作区没有上游库，不补写未留下的 SQL 原文；保留的是 Owner 机只读核对的 `user_version`、原因归类和 17 场结果表。
- [x] 原因归成且只归成一类，并引用查询结果：① 本仓把已经非空的权重丢掉（`STATS_USAGE_KW` 或 `QUALIFIED_WHERE` 与上游 `_base_meta` 不一致）；② 上游视图或 Pokearena 管道没有填写 `static_weight`；③ 填写权重所需的输入缺失（选手数、完整出场等，以库里真实列名为准）；④ 流程未跑（预告行、重复行、半成品场）。归类写进本 task「结果与遗留」，不写进代码注释代替。
- [x] 诊断文档里没有任何一个由本任务填上的 `static_weight` 数值。

### 本仓真有缺陷时才实现

- [ ] 修复限在「已有非空权重却被本仓参数排除」的范围。回归测试用夹具库：一行合格非空权重必须进入 `qualified_count`；一行 `static_weight IS NULL` 仍不进入计数、不进入内容签名、不把探针打成 `stale`。
- [ ] 不改 `min_n` 的默认值。若 `min_n=5` 使小场进了合格计数却没进份额，诊断里记一笔，改不改门槛另等拍板。

### 权重不能在本仓诚实算出来时（预期路径，除非诊断推翻）

- [ ] 交付 = 诊断文档 + 选项 + 停手。选项只许这三条：
  1. 等上游回填。回填后现有探针的 backfill（`n_qualified` 或 `content_sha256`）会变成 `stale`，再跑下面的重跑命令。本仓零改动。
  2. Owner 书面接受暂定口径：task 167 用现行 20 场排序，底板标注「暂定」。
  3. 另一次拍板才允许做的可选项：探针 detail 增加窗内未加权条数的只读普查（列 tournament_id 与条数，不填权重）。这不是本任务的默认实现。
- [ ] 停手记录出现之前，不跑 field-pick、不改池、不写报名表。

### 重跑（权重已在上游出现，或 Owner 接受暂定口径之后）

- [x] `bfsim field-snap --from 2026-11-01 --to <合格口径 MAX(date)> --out results/field-snap-<as_of>.json`。`<合格口径 MAX(date)>` 用 `QUALIFIED_WHERE` 的查询结果，不手填一个更晚的日期。命令与读数见「结果与遗留」。快照 JSON 不进版本库。
- [x] 快照 `sig.n_qualified` 与同库 `qualified_count` 一致；`content_sha256` 落盘。暂定口径则沿用 task 163 的窗终点 2026-11-22，并在记录里写「未加权场仍不在快照内」。本次不是暂定口径：合格窗终点仍是 2026-11-22，`n_qualified` 为 37。内容签名的十六进制未在本记录中另抄。
- [x] `bfsim field-pick --field <上一步快照> --pool config/target-pool.v2.yml --matrix-snap results/matchup-snap-2026-11-22.json`。池版本未改则复用这份矩阵，零对局。输出保留现成的限定语头注。
- [x] 排序相对 task 163 留档（Dragapult 63.8% / 登顶率 100%，窗 11-01..11-22）的位移写成短记：谁升、谁降、代表 `deck_id` 变不变。这份短记是 task 166/167 的底板输入。代表 `deck_id` 不在本任务改池，也不锁定。
- [x] 全量 pytest 与 ruff 只在有产品代码改动时作为门槛。纯诊断 + 重跑记录不要求为了本任务新跑全库。本仓权重路径无产品改动；与 task 166 同 PR 的全量门槛归 166。

## 实现要点

- 诊断查询走只读 URI（`file:…?mode=ro`），与 `swap_search._connect_ro`、`field_snap._sig_data_version` 相同。库路径读本机 `config/battlefrontier.local.yml`，不写进仓库。
- 已知可连的表：`v_tournament_weights`（本仓探针在用）、`deck_appearances` / `tournaments` / `decks` / `deck_cards`（`docs/digs/2026-11-15-t135-scout.py` 与 `docs/digs/2026-11-15-pool-freshness-check.md`）。列对不上就停在「上游无此列」，不换一个看起来像的列继续。
- 重跑只调用已有命令，不新写选卡器。`field-pick` 排的是卡池 archetype，代表牌表仍是 `config/target-pool.v2.yml` 里该行的 `deck_id`（多龙巴鲁托当前行是 `mik_moe:677868`）。重跑若要换代表表，本任务只记录建议，改池另立项。
- 暂定口径下的底板句子固定为：「暂定底板 = 现行 20 场排序下的池代表表；11-21/22 未加权场未入快照。」167 引用这句，不再改写。

## 结果与遗留

诊断（2026-11-28，2026-11-29 早晨复核）与重跑（上游回填之后）已记录。本仓没有为这次诊断改权重代码：空的 `static_weight` 不是本仓把已有权重丢掉。本仓不计算、不回写 `static_weight`。

### 原因

归类 = ③ 填写权重所需的输入缺失。只读核对 Owner 本机上游库 `C:\Vibe Project\Pokearena\data\ptcg-cn.db`（`user_version=14`）：空权重对应的是缺少 `participant_count`，不是 ①。本工作区没有这份库，不补写当时没有留下的 SQL 原文，也不补写逐场的 `is_qual` / `is_team` / `basis` / `division` 或出场行计数。这次留下的结果是 `user_version`、上面的原因归类，以及下面 17 场的官方 N。

`mik_moe:3817` 在问题单里被写成已加权场 `3824` 的空同名预告。它不在下面这 17 场已填权重的集合里；回填之后它自己的状态没有在这 17 场里另作确认。

### 上游回填（2026-11-29 10:56，Asia/Shanghai）

有牌表的 17 场现在都有官方 N>0，并且都有 `static_weight`。每一场的 `static_weight` 与 `log10(N)` 一致。本记录不把 `log10(N)` 展开成另一列数字。

合格窗的最大日期仍是 2026-11-22。`n_qualified` 从 20 变为 37。这个窗里仍然没有权重、且与这次缺口相关的赛事：0。11-28/29 的新预告场仍然是 N=0，并且在这个窗之外。

| tournament_id | 名称 | 官方 N |
|---|---|---|
| mik_moe:3782 | 万智屋 | 125 |
| mik_moe:3784 | 友间卡牌溢彩荟店 | 92 |
| mik_moe:3785 | 口袋部落 | 150 |
| mik_moe:3787 | CTCClub厦门大悦城店 | 131 |
| mik_moe:3790 | 惬意社 | 109 |
| mik_moe:3792 | CTCClub浦东百联世纪店 | 128 |
| mik_moe:3799 | 林香香文化埌西店 | 68 |
| mik_moe:3800 | 青焰道馆石家庄店 | 64 |
| mik_moe:3801 | 芝罘区热爱桌游工作室 | 94 |
| mik_moe:3804 | 漫咕 | 128 |
| mik_moe:3813 | 环游嘉年华东莞民盈国贸店 | 128 |
| mik_moe:3798 | 电玩兔游戏馆 | 94 |
| mik_moe:3802 | 空岛卡牌文创 | 128 |
| mik_moe:3807 | 宙斯卡牌 | 128 |
| mik_moe:3808 | 常楽屋 | 155 |
| mik_moe:3810 | CARDHOUSE北京店 | 150 |
| mik_moe:3814 | 零号站台 | 133 |

诊断文档没有填写任何一个 `static_weight`。本仓缺陷那一支（改 `QUALIFIED_WHERE` / `STATS_USAGE_KW`）没有走。

### field-snap / field-pick（零新对局）

```text
bfsim field-snap --from 2026-11-01 --to 2026-11-22 --out results/field-snap-2026-11-29.json
bfsim field-pick --field results/field-snap-2026-11-29.json --pool config/target-pool.v2.yml --matrix-snap results/matchup-snap-2026-11-22.json
```

`field-snap`：61 行，as_of 2026-11-29。窗终点用合格口径的最大日期 2026-11-22，没有手填一个更晚的日期。`field-pick`：零缺格，复用已有矩阵，没有新对局。两份 JSON 都在 `results/`，不进版本库。

选卡排序（蒙特卡洛 n=1000）。下表只记这次输出里留下的三列：期望胜率、登顶率、真实格贡献。没有 MC 均值和缺格格数，这里不补。

| 构筑 | 期望胜率 | 登顶率 | 真实格贡献 |
|---|---|---|---|
| Dragapult | 63.7% | 100% | 53% |
| Gardevoir | 58.7% | 0% | 0% |
| Dragapult Dusknoir | 54.9% | 0% | 42% |
| N's Zoroark | 53.8% | 0% | 59% |
| Charizard Pidgeot | 53.2% | 0% | 0% |
| Raging Bolt Ogerpon | 48.9% | 0% | 47% |
| Grimmsnarl Froslass | 48.2% | 0% | 34% |
| Flareon Noctowl | 48.1% | 0% | 47% |
| Joltik Box | 47.3% | 0% | 28% |
| Gholdengo | 37.9% | 0% | 0% |
| Gholdengo Dudunsparce | 28.5% | 0% | 0% |

相对 task 163 留档（Dragapult 63.8% / 登顶率 100%，同一窗 11-01..11-22、当时合格 20 场）：Dragapult 在 37 场场头下仍然第一，登顶率仍是 100%，期望胜率 63.8%→63.7%。其余名次的升降不在这次留下的三列之外另作解读。池文件没有改，代表 `deck_id` 仍是 `config/target-pool.v2.yml` 里的原行。

同一条命令还打印了现成告警（`field_pick` 窗口错位 >28 天）：

```text
[告警] field 快照与 intl matchup 窗口错位 46 天（>28），meta 漂移可能使排序失真——建议对齐窗口或下调结论强度
```

这里只记录这句告警。不把它读成排序无效，也不把它读成应该换矩阵或换报名表。

未锁定 `mik_moe:677868`，也未锁定 task 164 的 ACE 换卡，也没有写报名表。Dragapult 在新的 37 场场头下仍以 100% 登顶率排第一。task 167 的默认底板保持该 task 文档里的写法，直到 Owner 锁定一张真实牌表。

### 2026-12-05 重跑（44 场窗；不覆盖上一节）

上一节的 37 场记录保持原样。本节是 Owner 机上游库于 2026-12-05 21:04（Asia/Shanghai）更新之后的另一次只读重跑。本工作区没有那份库，不补 `user_version`，也不填写任何一个 `static_weight`。

合格窗 = `2026-11-01..2026-11-29`，`n_qualified=44`（官方已加权赛事）。相对上一节的 37，多出来的是 11-22 之后的七场官方加权城市赛。下表只记官方 N。本记录不从 N 计算权重。

| tournament_id | 名称 | 官方 N |
|---|---|---|
| mik_moe:3837 | AuToWin | 128 |
| mik_moe:3842 | 通顶卡牌 | 127 |
| mik_moe:3836 | 黑喵卡游 | 161 |
| mik_moe:3838 | 宁波官方道馆 | 64 |
| mik_moe:3839 | 重庆大坪火箭雀 | 80 |
| mik_moe:3840 | 达家玩博荟店 | 240 |
| mik_moe:3841 | 赤红卡牌 | 103 |

id 沿用本文件既有的 `mik_moe:` 前缀。37 场加上这 7 场，与本次 `n_qualified=44` 一致。

仍没有 `static_weight`、因此没有进入快照的残差：六场 11-28/29。它们已有牌表（约 64 份，原文 ~64 lists；本记录不把「约」收成精确的 `COUNT`，也不分到每一场），但 `participant_count=0`。本仓不发明权重。

| tournament_id | 名称 |
|---|---|
| mik_moe:3828 | 吉士卡牌 |
| mik_moe:3829 | 剑客桌游NesT |
| mik_moe:3821 | 口袋卡牌 |
| mik_moe:3826 | 宝卡游艺 |
| mik_moe:3827 | 大连官方道馆 |
| mik_moe:3832 | 苏州杠柒卡社 |

`mik_moe:3817` 仍是空的 11-22 预告。它不在这六场里，也不在上面七场已加权的集合里。

暂定句（task 167 的冻结记录引用这句）：「暂定窗 = 官方已加权 44；六场有表无 N 未入快照。」

实现要点里那句 20 场暂定底板句子，仍只描述「无法赋权、沿当时 20 场开跑」的路径。本窗用上面这句暂定窗，不改写 20 场那句的历史位置。

```text
bfsim field-snap --from 2026-11-01 --to 2026-11-29 --out results/field-snap-2026-12-05.json
bfsim field-pick --field results/field-snap-2026-12-05.json --pool config/target-pool.v2.yml --matrix-snap results/matchup-snap-2026-11-22.json
```

`field-snap`：65 行，as_of 2026-12-05，窗 `2026-11-01..2026-11-29`。窗终点用这次合格口径的最大日期 2026-11-29。`field-pick`：复用 `results/matchup-snap-2026-11-22.json`，缺格 0，蒙特卡洛 n=1000，零新对局。两份 JSON 都在 `results/`，不进版本库。

选卡排序（蒙特卡洛 n=1000）。三段斜线沿用上一节的列序：期望胜率 / 登顶率 / 真实格贡献。只留下一段或两段的行照原样记在「留档」列，不把没有写出的登顶率或真实格补成 0，也不把两段拆进两列。

| 构筑 | 期望胜率 | 登顶率 | 真实格贡献 | 留档 |
|---|---|---|---|---|
| Dragapult | 63.5% | 100% | 54% | |
| Gardevoir | 58.6% | 0% | 0% | |
| Dragapult Dusknoir | 54.8% | 0% | 42% | |
| N's Zoroark | 53.8% | 0% | 61% | |
| Charizard Pidgeot | 53.1% | | | 仅期望 |
| Raging Bolt Ogerpon | | | | 49.0%/49% |
| Flareon Noctowl | | | | 48.3%/48% |
| Grimmsnarl Froslass | | | | 48.0%/35% |
| Joltik Box | | | | 47.3%/29% |
| Gholdengo | 37.9% | | | 仅期望 |
| Gholdengo Dudunsparce | 28.4% | | | 仅期望 |

相对上一节（窗终点 2026-11-22、合格 37 场；Dragapult 63.7% / 登顶率 100%）：Dragapult 63.7%→63.5%（−0.2pp），登顶率仍是 100%，仍是第一。其余构筑的升降不在这次指定的短记里另算。池文件没有改。`mik_moe:677868` 仍是池内多龙巴鲁托那一行的 `deck_id`，本任务不锁定它。

工具仍打印与上一节相同的错位告警（原文见上一节；>28 天的阈值与 46 天的读数不变）：

```text
[告警] field 快照与 intl matchup 窗口错位 46 天（>28），meta 漂移可能使排序失真——建议对齐窗口或下调结论强度
```

错位的两侧：field 快照 `date_from` = 2026-11-01；所复用的 intl matchup 快照 `date_from` ≈ 2026-09-16。`matchup-snap-2026-11-22.json` 的文件名是导出/复用戳，不是 intl 窗的起点。上一节只记录了这句告警。这次按告警自己的后半句下调结论强度。排序仍作为这次 field-pick 的读数留下，不把它读成无效，也不把它读成应该换矩阵或换报名表。这些期望是 sim 口径，不构成真实胜率预测。

未锁定 `mik_moe:677868`，也没有写报名表。task 167 用这张表做实验底板，家族在该 task 里冻结为 2，对局尚未跑。详见 `tasks/task 167.md`。

### 2026-12-05 夜间 P1（对阵快照刷新与选卡复检；不覆盖上一节，不改写 167）

上一节的 44 场 field-pick 保持原样。那一节末句「对局尚未跑」只描述写那一节时的状态。task 167 的跑批结果已经另行记在 `tasks/task 167.md`：F1 与 F2 均未过门、不记实战候选，家族冻结。本节是那次冻结之后的窗口校正，外加一次零对局复读。它不是新的 167 试验，不往这族上加行，也不新开换卡任务。167 写到冻结时已经记下 46 天错位告警，并下调了结论强度。P1 不回溯改写那次冻结。此后的选卡复读用下面这份新快照（相对 field `date_from` 的间隔是 28 天）。

本段来自 Owner 机 Diupi-Yun 上 2026-12-05 夜间的一次运行。零新对局。本工作区没有这些 JSON。快照留在那台机器的 `results/`，不进版本库。

场快照已经在盘上，本次不重导：`results/field-snap-2026-12-05.json`，窗 `2026-11-01..2026-11-29`，官方已加权 44 场。

sim 包复用 `results/t1121-v2x11-matrix-deviation/deviation.json`（task 152，55 个对阵 × 500，种子 410000）。窗口探针和正式导出都是这包的导出，不是把 55×500 再跑一遍。

旧的正式矩阵是 `results/matchup-snap-2026-11-22.json`，intl 窗 `2026-09-16..2026-11-14`。相对场快照 `date_from` 2026-11-01，两窗起点相距 46 天。`field-pick` 在 `window_gap_days > 28` 时打印错位告警；等于 28 不告警。

窗口探针（同一 sim 包，只导出）：

| 档 | intl 窗 | 处置 |
|---|---|---|
| A | 2026-10-04..2026-11-14 | 入选。相对 field `date_from` 2026-11-01 正好 28 天，46 天告警不再出现。 |
| B | 2026-10-04..2026-11-29 | 与 A 相同。2026-11-14 之后没有新的 intl 行。 |
| C | 2026-11-01..2026-11-29 | 不选，过薄。intl 格 34→20，n_sum 3040→226。 |

正式新快照：`results/matchup-snap-2026-12-05.json`（不进 git）。窗取 A，`2026-10-04..2026-11-14`。装配 11 mirror / 76 sim / 34 intl，`low_confidence` 0。intl n_sum 3040→1610。34 个 intl 格都还在；其中 26 格的胜率有移动。

```text
bfsim field-pick --field results/field-snap-2026-12-05.json --pool config/target-pool.v2.yml --matrix-snap results/matchup-snap-2026-12-05.json
```

蒙特卡洛 n=1000，缺格 0，没有打印 46 天告警。零新对局。池文件没有改。

对照是同日仍用旧 09-16 快照的那次 field-pick（上一节；矩阵 `results/matchup-snap-2026-11-22.json`，intl 窗 `2026-09-16..2026-11-14`）。下表只记这次复读写出的数字。没有写出的登顶率或真实格留空，不补 0。Flareon Noctowl 仍是上一节的两段留档，不拆进两列。行序沿这次复读的记述。点明的名次只有三处：Dragapult 仍第一，Gardevoir 仍第二，Charizard Pidgeot 升至第三。其余行不另排名次。

| 构筑 | 期望胜率 | 登顶率 | 真实格贡献 | 相对同日旧快照 | 留档 |
|---|---|---|---|---|---|
| Dragapult | 63.8% | 100% | 54% | 63.5%→63.8%；登顶率仍 100%；真实格仍 54%；仍第一 | |
| Gardevoir | 58.6% | 0% | 0% | 58.6% 不变；登顶率仍 0%；真实格仍 0%；仍第二 | |
| Charizard Pidgeot | 53.1% | | | 53.1% 不变；升至第三 | 仅期望 |
| N's Zoroark | 52.9% | 60% | | 53.8%→52.9%；登顶率 60% | |
| Dragapult Dusknoir | 52.6% | 39% | | 54.8%→52.6%；登顶率 39% | |
| Grimmsnarl Froslass | 51.6% | 40% | | 48.0%→51.6%；登顶率 40% | |
| Joltik Box | 48.3% | 30% | | 47.3%→48.3%；登顶率 30% | |
| Flareon Noctowl | | | | 与上一节已报的 48.3%/48% 相同 | 48.3%/48% |
| Raging Bolt Ogerpon | 48.1% | 48% | | 49.0%→48.1%；登顶率 48% | |
| Gholdengo | 37.9% | | | | 仅期望 |
| Gholdengo Dudunsparce | 28.4% | | | | 仅期望 |

中段的升降是更近窗口下的读数，尤其因为 intl n_sum 从 3040 降到 1610（约为一半）。不把它读成新的 167 判决。Dragapult 与 Gardevoir 保持稳定。

这些期望是 sim 口径，不构成真实胜率预测。`mik_moe:677868` 仍只是 task 167 的实验底板，不是锁定的报名表，也不是参赛名单。本任务不锁定它，也不新开换卡。
