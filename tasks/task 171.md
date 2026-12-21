# task 171 · 纯白板豁免漏检招式效果文本（两步）

- 状态：Step 1 完成，Step 2 待 Owner 审批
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
2. **Step 2（后续 PR，等 Owner 审批）**：实现仙子伊布ex 引擎扩展与 DSL，再收紧 `_is_pure_vanilla` 检查 `effect_text`。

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

## Step 2 待拍板规格（本 PR 不做）

Owner 审批后再开工。目标是在仙子伊布ex 可被 DSL 完整表达之后，再收紧纯白板判定，使 v2 池 11/11 strict 仍然全绿。

### 仙子伊布ex（CSV9C-090）

需先核对上游 `text_raw` 原文，再定引擎扩展。审计给出的效果骨架：

1. **魔法魅惑 160**：对手下个回合，招式伤害 −100。现有减伤/时效件（如 `reduce_attack_damage`、`prevent_attack_damage`、皇冠蛋白石「下一个对手的回合」窗口）是否足够，须对照原文与附录 A 后裁决；不够再开扩展。
2. **天使石**：将对手 2 只备战宝可梦连同附着卡放回牌库并重洗；若上个自己的回合使用过，则不能再用。回库需覆盖备战来源 + 附着能量/道具一并移动；「上个自己的回合使用过不能再用」是招式使用门或冷却，须对照现有 `usage_gate` / `lock_attack` / 回合戳口径，不猜。

闸 1 / 闸 2 按既有 DSL 纪律走。引擎扩展若超出既有原语，先改 PRD / 附录 A 再写代码。

### 收紧 `_is_pure_vanilla`

在仙子伊布ex 文档入库、v2 池不再依赖这两张误豁免之后：

```text
_is_pure_vanilla 追加：
  all(not a.effect_text for a in card_def.attacks)
```

即：宝可梦、无特性、全部招式无 `damage_modifier`、**且全部招式 `effect_text` 为空**，才豁免。有任一招式效果文本而无 DSL 文档 → 阻断 strict。

收紧后必须重跑 `test_v2池卡组_strict口径全覆盖`，确认 11/11。全库 4,533 张误豁免卡会从纯白板变为阻断或需补文档；池外影响面在 Step 2 用同一判定复扫后落档。

Step 2 仍不改池文件、不发明权重、不动 PR #10。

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
- 遗留：Step 2 仙子伊布ex + 收紧豁免待 Owner 审批。
