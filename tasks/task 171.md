# task 171 · 纯白板豁免漏检招式效果文本（两步）+ M2 纯 YAML 补档

- 状态：Step 1 完成；Step 2 完成（2026-12-27 Owner 按建议批准；PR #43 已合入 `main` `fde2eb1`）；M2 进行中（尚未合入 main）
- 关联：task 131（`_is_pure_vanilla` 纯白板豁免）/ task 134（vanilla 异文本）/ task 139（索财灵-小使者拆档）/ task 154（v3 池评估，并行线）

## 背景

`battlefrontier/runner/coverage.py` 的 `_is_pure_vanilla` 只检查：

- `supertype == POKEMON`
- `not has_ability`
- 每个招式 `damage_modifier is None`

它**没有**检查招式效果文本。根因之一是 `battlefrontier/data/cards.py::carddef_from_db` 未把上游 SDK `Card.attacks[].effect_text` 映射到 `AttackDef`，覆盖率判定拿不到这段文本。

纯白板豁免的原意是「无文档但引擎按 db 招式名/伤害/费用原生结算，语义无损」（task 131）。招式带效果文本时，无 DSL 文档会静默丢掉检索、减伤、回库等效果，不应再走纯白板豁免。

为保证每一步 PR 都通过 `tests/test_coverage_gate.py::test_v2池卡组_strict口径全覆盖`（11/11），本任务拆成两步。**本 PR 只做 Step 1，不改变 `_is_pure_vanilla` 判定行为。**

## 审计数据（已验证）

- 全库当前满足 `_is_pure_vanilla` 的宝可梦：**5,628** 张。
- 其中带有招式效果文本：**4,533** 张。这些卡被误判为纯白板。
- v2 池 11 套代表牌表中，当前被误豁免的卡恰好 **2** 种：

| 卡 | 印刷 | 张数 | 所在代表表 | 效果 | Step |
|---|---|---|---|---|---|
| 土龙弟弟 | CSV3C-098 | ×3 | 赛富豪 土龙节节 | 「找朋友」（无色×1，伤害 0）：选择自己牌库中的 1 张宝可梦，在给对手看过之后，加入手牌。并重洗牌库。 | Step 1：现有原语即可完整表达 |
| 仙子伊布ex | CSV9C-090 | ×1 | 火伊布 猫头夜鹰 | 「魔法魅惑 160」（对手下个回合招式伤害 −100）+「天使石」（将对手 2 只备战宝可梦连同附着卡放回牌库并重洗；上个自己的回合使用过则不能再用） | Step 2：需要引擎扩展 |

### 更正：task 154 对索财灵 SVP-105 走 vanilla 异文本

task 154 的 DSL 缺口盘点若把 **索财灵 SVP-105** 记成 vanilla 异文本，该口径不成立。

vanilla 异文本 = 同名已有 DSL 文档、本印刷未挂载（`classify_dsl` 第三态）。它描述的是「同名有文档但本印刷未覆盖」，**不是**「这张印刷没有效果」。索财灵存在多文本等价类（「连掷硬币」/「小使者」等，task 026 / 139 已拆档）。SVP-105 须按归一化 `text_raw` 归入对应等价类并精确挂载，或另开拆分档；不得用 vanilla 异文本把有招式/特性效果的印刷当成可豁免项。本仓当前 `tasks/task 154.md` 正文尚未写入该句，此处把审计更正钉死，避免 v3 盘点沿用错误归类。

仓内核对（Step 1）：`cards/` 此前没有「土龙弟弟」文档，也没有其它土龙弟弟文本类。新档 `cards/土龙弟弟.yml` 为该卡名首份文档。

## 目标

1. **Step 1（本 PR）**：投影 `AttackDef.effect_text`；补齐土龙弟弟（CSV3C-098）DSL 与单测；落盘本规格。不收紧 `_is_pure_vanilla`。
2. **Step 2（2026-12-27 Owner 批准）**：实现仙子伊布ex 引擎扩展与 DSL，再收紧 `_is_pure_vanilla` 检查 `effect_text`，并收紧同名异文 vanilla 放行。

## Step 1 验收标准（测试清单）

- [x] `AttackDef.effect_text: str = ""`，既有构造与单测向后兼容。
- [x] `carddef_from_db` 把上游 `attack.effect_text` 投影进去：`None` / 缺省 / 纯空白 → `""`，否则去首尾空白。
- [x] 单测覆盖：带效果文本招式、纯白板招式、`AttackDef` 默认空字符串。
- [x] 新增 `cards/土龙弟弟.yml`（挂载同文 3 印刷 CSV3C-098 / CSVH3aC-002 / CSVM2cC-008；招式绑定「找朋友」）；`dsl-check` 通过。
- [x] 单测：使用「找朋友」从牌库检索 1 张宝可梦加入手牌并重洗；牌库无宝可梦时干净空结算仍重洗、不崩。
- [x] **不**改 `_is_pure_vanilla`；**不**改 `config/target-pool.v2.yml`；不动 PR #10；不发明权重。
- [x] `ruff check .` 与 `python3 -m pytest -q` 全绿（缺本机库的测试按 #38 干净 skip）。

## Step 1 实现要点

- `AttackDef` 增加 `effect_text`，默认 `""`。引擎结算仍走 DSL `on_attack`，本字段只做数据投影，供后续豁免判定使用。
- `carddef_from_db` 是生产路径上唯一从 SDK 构造 `AttackDef` 的地方；`engine/core.py` 的 `grant_attack` 构造保持默认空文本。
- 土龙弟弟 DSL 对齐高级球 / 索财灵-小使者：`search_deck`（`filters: [pokemon]`，`choose: 1`，`destination: hand`）+ `reveal` + `shuffle_deck`。「选择…1张」从宽按检索统一 up-to 纪律（`min_choose=0`）。「咬住 50」白板，不绑 DSL。
- 同文本等价类（Owner 本机 591MB `ptcg-cn.db` 核对，2026-12-21）：全库 `name_full='土龙弟弟'` 共 13 张。与 CSV3C-098 逐字节同文且 standard 合法的印刷共 3 张，全部挂入本档：`CSV3C-098`、`CSVH3aC-002`（嗨皮组合改造包）、`CSVM2cC-008`（大师战略卡组构筑套装 赛富豪ex）。其余 10 张为异文（带特性或招式不同），不挂载。

## Step 2 验收标准（测试清单）

Owner 2026-12-27 按建议批准。规则口径落入附录 A。

- [x] R1 选 A：受到「魔法魅惑」影响即挂 −100，即使 160 伤害被免疫或减为 0。
- [x] R2 选 A：对齐皇冠蛋白石时效标记（撤退、进化保留；昏厥/回手/回库等离场消失）；附录 A 注明与 `docs/rules-manual.md` §5 撤退句的差异。
- [x] R3 选 A：对手备战不足 2 只仍可宣言「天使石」；1 只回库 1 只，0 只该段 no-op。
- [x] R4 选 A：仅招式实际使用成功才记入玩家级同名冷却；混乱反面不记入。
- [x] 复制招式打出的伤害同样适用 −100。
- [x] 新原语 `reduce_dealt_attack_damage`；扩展 `bounce_to_deck selector=opponent_bench`；`shuffle_deck selector=opponent_deck`；usage_gate `same_name_unused_last_own_turn`。
- [x] `cards/仙子伊布ex.yml` 只挂 `CSV9C-090`、`CSV9.5C-076`、`CSV9.5C-233`、`CSV9.5C-234`；不挂 `30thC-059`。
- [x] `_is_pure_vanilla` 追加每招 `effect_text.strip()` 为空。
- [x] `classify_dsl`：未挂载同名印刷若有特性 / `damage_modifier` / 非空 `effect_text` → `no_doc` 阻断；纯白板（如波克比口径）仍可 `vanilla`。
- [x] `swap-search` 仍拒绝同名异文换入（task 115）。
- [x] 不改 `config/target-pool.v2.yml`；不补波克比 / 超梦ex / 其余缺口卡；不发明权重；不动 PR #10。
- [x] 真实库回归：赛富豪 `mik_moe:716219` 的宝可装置3.0 `CSV10.5C-081` 与索财灵 `SVP-105` 按印刷拆档挂载；同文 `SVP-484` 一并挂入宝可装置拆档。
- [ ] Owner 本机：`dsl-check --db` 与 v2 池 `test_v2池卡组_strict口径全覆盖`（本环境无 591MB 库则 skip）。

### 仙子伊布ex 实现要点

1. **魔法魅惑**：不改 `attack_shield`。新标记 `InPlayPokemon.dealt_attack_mod = (施加 turn, 施加方, 失效 turn, 减伤量)`，窗口算法同 opponent_next_turn。接入点 = 招式伤害三路径。
2. **天使石**：对手备战整叠 + 附着能量/道具回**对手**牌库，再洗对手牌库。玩家级记录上一个自己回合使用成功的招式名。

## Step 2 范围外

- 不改池文件、不发明权重、不动 PR #10、不解冻 task 167。
- 不补波克比 `CSV4C-045`、超梦ex、其余 11 张卡。
- 不把任何模拟结果锁成参赛表。

## 范围外（Step 1）

- 不收紧 `_is_pure_vanilla`，不改覆盖率报告口径。
- 不实现仙子伊布ex。
- 不改 `config/target-pool.v2.yml`。
- 不把 task 171 归档到 `tasks/done/`（Step 2 未完成）。

## 结果与遗留

- **Step 1 验证**（本环境无本机 `ptcg-cn.db`、无 `ptcgdb`、无 `torch`）：
  - `ruff check .` → All checks passed
  - `python3 -m pytest -q` → 2207 passed, 58 skipped
  - `dsl-check cards/*.yml` → 161/161 OK（无 `--db`；本环境无本机库）
- 未改：`_is_pure_vanilla`、`config/target-pool.v2.yml`、PR #10。
- Owner 本机全量验收（2026-12-21）：`ruff` 0 错，`dsl-check --db` 161/161 OK，`pytest` 2263 passed / 2 skipped / 0 failed；「赛富豪 土龙节节」里的 CSV3C-098 已从 `pure_vanilla` 转为 `covered`。同文印刷 CSVH3aC-002 / CSVM2cC-008 已补挂。
- 遗留：Step 2 已在后续 PR 落地，见下节。

## Step 2 结果与遗留

- **Step 2 验证**（本环境无本机 `ptcg-cn.db`、无 `ptcgdb`、无 `torch`）：
  - `ruff check .` → All checks passed
  - `python3 -m pytest -q` → 2189 passed, 59 skipped
  - `dsl-check cards/*.yml` → 164/164 OK（无 `--db`；本环境无本机库）
- 真实库回归补档：宝可装置3.0 `CSV10.5C-081` / 同文 `SVP-484`、索财灵 `SVP-105`。
- 未改：`config/target-pool.v2.yml`、PR #10。
- Owner 合并前用真实库跑全量回归和 `dsl-check --db`，并确认 v2 池 11/11 strict。
- 不归档到 `tasks/done/`，待 Owner 本机验收后再归档。
- PR #43 已合入 `main` `fde2eb1`。

## M2 纯 YAML 补档（尚未合入 main）

范围：只新增 10 个 `cards/*.yml`，挂载 15 个印刷；已有卡档不改；零引擎改动；不改池、不扩池、不发明权重、不动 task 167 冻结家族、不动 PR #10。合格口径只保留 standard。v2 11 套维持不扩池。

新文件与挂载：

| 文件 | 印刷 |
|---|---|
| `cards/波克比-撒娇之声.yml` | CSV4C-045 |
| `cards/未知图腾-神秘信号.yml` | 30thC-060 |
| `cards/月亮伊布ex-月亮幻影.yml` | CSV9.5C-104、CSV9.5C-239、SVP-298 |
| `cards/波克基古-吸取之吻.yml` | CSV9C-074 |
| `cards/路卡利欧-波导弹.yml` | 30thP-040、30thC-069 |
| `cards/阿响的树才怪-包围.yml` | CSV10C-101 |
| `cards/小火龙-高温冲撞.yml` | CSV5C-014、SVP-098 |
| `cards/小火龙-火花.yml` | SVP-067、SVP-070 |
| `cards/土龙弟弟-交替.yml` | CSV10C-178 |
| `cards/索财灵-多走走.yml` | 30thC-067 |

真实库新失败基线（Step 2 之前 `main` `e637aa4` 通过、PR #43 `d24b4bc` 失败）：

| 窗口 | 基线新失败 | M2 目标剩余 |
|---|---:|---:|
| 2026-11-01..12-12 | 311 | 162 |
| 2026-12-01..12-12 | 86 | 46 |

本环境无真实库，上表剩余是目标，不是已完成复算。主会话合并前用同一真实库复验 `dsl-check --db` 174/174 与两窗剩余失败。

本步未包含剩余引擎缺口：超梦ex `30thC-055`（及同文 `30thC-128` / `30thC-134`）、伊布 `151C-133`「多彩亲友」、土龙弟弟「挖洞」`CSV7C-161`（及同文 `CSV9.5C-143` / `CSVH6aC-003`）、索财灵「躲入箱中」`CSVH1C-024`、小火龙 `30thP-002`、伊布 `CSV8C-166` / `CSV7C-157`。暖暖猪 `30thP-014` 与小火龙「火花」同文但不挂载。

上游数据差异（不在本 PR 改引擎/库）：月亮伊布ex `SVP-298` 的 `rule_box_type=null`、`has_rule_box=0`、`prize_cards=1`，与同文 `CSV9.5C-104` / `CSV9.5C-239` 的 ex / 2 奖赏不一致。

`tests/helpers.py` 的 `KNOWN_MULTI_TEXT_GROUPS` 只新增「小火龙」「土龙弟弟」。波克比白板 `CSV9C-073` 在同名文档出现后分类为 `vanilla`，strict 仍放行，swap-search 拒绝。
