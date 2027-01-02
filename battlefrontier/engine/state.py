"""GameState 数据模型（PRD §6.1 / §6.3）。

不可变（frozen Pydantic）+ 可序列化；对局推进一律产出新状态。
卡定义（CardDef）与卡实例（CardInstance）分离：引擎对卡牌内容零硬编码，
白板期卡定义是 stub，M2 起由数据层 + DSL 供给。
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, model_validator


class Supertype(StrEnum):
    POKEMON = "pokemon"
    ENERGY = "energy"
    TRAINER = "trainer"


class SpecialCondition(StrEnum):
    POISONED = "poisoned"
    BURNED = "burned"
    ASLEEP = "asleep"
    PARALYZED = "paralyzed"
    CONFUSED = "confused"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class AttackDef(FrozenModel):
    """招式定义（rules-manual §6）：成本为能量属性符号列表（"无"=无色，任意属性可抵）。

    damage=None 表示纯效果招式，效果文本走 DSL on_attack（task 009+）；
    白板期只枚举有伤害的招式。
    """

    name: str
    cost: tuple[str, ...] = ()
    damage: int | None = None
    # 伤害修饰符（开放字符串：+/- /× 等，对齐 db damage_modifier；白板结算忽略，DSL 结算时用）
    damage_modifier: str | None = None
    # 招式效果文本（对齐 db attacks[].effect_text；task 171 Step 1 投影。
    # 默认空字符串保持既有构造兼容。Step 2 起纯白板豁免要求本字段去空白后为空。）
    effect_text: str = ""


class CardDef(FrozenModel):
    """卡定义：规则骨架所需字段（属性/招式/弱点抗性/规则盒），效果留空给 DSL。"""

    card_id: str
    name: str
    supertype: Supertype
    hp: int | None = None
    stage: int = 0
    evolves_from: str | None = None
    # 进化链标识（db evolution_chain_id；跳阶进化的同链判定用，如神奇糖果。
    # 链拓扑是数据不是规则——引擎不硬编码任何卡名/链关系）
    evolution_chain: str | None = None
    # 宝可梦属性 / 能量卡属性（开放字符串，对齐 db 词表；rules-manual §1.1/§1.2）
    energy_type: str | None = None
    # 基本能量标记（对齐 db is_basic_energy；撤退/效果过滤器用，如「基本能量」回收）
    is_basic_energy: bool = False
    attacks: tuple[AttackDef, ...] = ()
    retreat_cost: int = 0
    # 弱点/抗性属性（rules-manual §6：弱点 ×2 / 抗性 -30）
    weakness: str | None = None
    resistance: str | None = None
    # 规则盒标记（开放字符串：ex/V/VSTAR/VMAX/光辉…，rules-manual §1.4）→ 昏厥奖赏张数
    rule_box: str | None = None
    # 训练家卡子类（开放字符串：物品/支援者/竞技场/宝可梦道具）；M2 起随效果落地扩字段
    trainer_subtype: str | None = None
    # ACE SPEC 标记（对齐 db is_ace_spec；规则：每卡组限 1 张 ACE SPEC，rules-reference 附录 A）
    is_ace_spec: bool = False
    # 太晶标记（对齐 db cards.is_tera，task 026 WP1；own_tera_in_play 等条件用）
    is_tera: bool = False
    # 主人字段（对齐 db cards.owner：「玛俐的」「N 的」等训练家宝可梦归属；
    # db 未覆盖的主人组（如赫普）保持 None——不回落卡名硬推，不猜）
    owner: str | None = None
    # 机制特质标签（对齐 db effect_tags.labels：古代/未来/一击/连击等，db PRD v1.23 契约键）
    labels: tuple[str, ...] = ()
    # 特性存在标记（对齐 db cards.abilities 非空，task 026 WP7 雪妖女 冻结帷幕：
    # 「拥有特性」过滤用——db 是否有特性条目的物化投影，引擎不解析特性内容）
    has_ability: bool = False
    # 特性名物化投影（task 139 钥圈儿 恶作剧之锁「除『恶作剧之锁』外」式
    # 按特性名排除的消除声明用；对齐 db cards.abilities[].name，无特性 = 空组；
    # 引擎不解析特性内容，仅作声明匹配数据）
    ability_names: tuple[str, ...] = ()


class CardInstance(FrozenModel):
    """对局内卡实例：iid 局内唯一；同名卡可有多实例。"""

    iid: int
    card: CardDef


class InPlayPokemon(FrozenModel):
    """场上宝可梦：进化链（底→顶，栈顶为当前形态）+ 附着能量 + 伤害 + 特殊状态。"""

    stack: tuple[CardInstance, ...]
    attached_energy: tuple[CardInstance, ...] = ()
    # 宝可梦道具（rules-manual §5：每只限 1 个；昏厥随整叠进弃牌区）
    attached_tool: CardInstance | None = None
    damage: int = 0
    conditions: frozenset[SpecialCondition] = frozenset()
    # 攻击冷却锁（task 026 WP4 裁决 2，lock_attack 原语）：被锁招式名 + 锁定施加时的
    # turn（解禁时点见 core._begin_turn；撤退/离场/昏厥清除，进化继承——决议口径待核）
    attack_locks: tuple[str, ...] = ()
    attack_lock_turn: int | None = None
    # 全招式锁（task 071 WP15 火伊布ex 红玉髓）：与 attack_locks 同时点清除
    # （下下个回合开始 / 撤退）；真 = 持有者全部招式（含道具授予）不可用
    attack_lock_all: bool = False
    # 撤退锁（task 026 WP6 沙铃仙人掌 穷追不舍，D-WP6-6）：被锁目标下个自己回合无法撤退
    # （回合结束 core._on_turn_end 解除；进化/离场清除）
    retreat_lock: bool = False
    # 麻痹施加标记（task 026 WP7，D-WP7-2）=（施加时 turn, 施加方 current_player）：
    # 检查阶段恢复条件 = 持有者回合结束 且 (turn, current) != 标记（施加当回合不恢复）；
    # None（如直接构造入场）= 持有者回合结束即恢复；恢复后清回 None
    paralyzed_mark: tuple[int, int] | None = None
    # 时效减伤标记（task 138 太乐巴戈斯ex 皇冠蛋白石，D-138-3）：
    # prevent_attack_damage 原语写入 = (施加时 turn, 施加方 player, 失效 turn,
    # 攻击方阶段限定 int|None, 攻击方属性排除 tuple)；生效 iff s.turn == 失效turn
    # 且 current_player != 施加方（(player, turn) 对唯一 = 「下一个对手的回合」
    # 窗口）；对手回合结束（core._on_turn_end）清除；随 InPlayPokemon 走
    # （撤退/进化保留——「这只宝可梦」），昏厥/离场即消失。
    # task 152a 盖诺赛克特ex 防卫充能（D-152a-1）向后兼容扩 6 元组：末位 =
    # 部分减伤量 int（「-30」）——命中窗口扣减 amount 而非归零；5 元组 =
    # 全额防御语义不变（prevent_attack_damage 存量写入形态，既有资产/测试
    # 逐位不变）
    attack_shield: (
        tuple[int, int, int, int | None, tuple[str, ...]]
        | tuple[int, int, int, int | None, tuple[str, ...], int]
    ) | None = None
    # 出伤减益标记（task 171 Step 2 仙子伊布ex 魔法魅惑）：
    # reduce_dealt_attack_damage 写入 = (施加时 turn, 施加方 player, 失效 turn,
    # 减伤量)。生效窗口同 attack_shield 的「下一个对手的回合」；命中后该宝可梦
    # 自己使用招式（含 copy_attack）造成的招式伤害 −amount，下限 0。
    # 撤退/进化随宝可梦保留，昏厥/回手/回库等离场消失。不改 attack_shield 元组含义。
    dealt_attack_mod: tuple[int, int, int, int] | None = None

    @property
    def current(self) -> CardInstance:
        return self.stack[-1]


class CopyFrame(FrozenModel):
    """copy_attack 父帧（task 076）：内层完成后按此恢复父效果。

    is_origin：父效果是宣言招式本身（source + effect_index），cursor/choice/carry
    是该效果里 copy 节点的恢复点。否则父效果由 card_id/card_name/attack 定位。
    """

    is_origin: bool = False
    card_id: str = ""
    card_name: str = ""
    attack: str = ""
    donor_iid: int = 0
    cursor: int = 0
    choice: tuple[int, ...] = ()
    carry: tuple[int, ...] = ()


class PendingChoice(FrozenModel):
    """挂起的效果执行（chooser 机制，PRD §5.2）：等待 Agent 选择，恢复信息全在此。

    Effect 树不入状态——恢复时按来源卡身份（card_id；朴素 dict 兼容路径按卡名）
    + effect_index 从 card_effects 重取，cursor 指向扁平步骤（cost 段在前，actions 段在后）。
    pool/filters/min~max/destination 供合法选择枚举，无需重跑原语。
    """

    player: int
    source: CardInstance
    effect_index: int
    cursor: int
    pool: str                              # own_hand / own_deck / own_discard / own_pokemon_in_play
    filters: tuple[str, ...] = ()
    min_choose: int = 0
    max_choose: int = 1
    destination: str | None = None
    # 挂起瞬间解析冻结的候选池（choice 阶段状态不变，池不会漂移）
    pool_iids: tuple[int, ...] = ()
    # 同节点两段式选择的中间结果（task 011，如 attach_energy 已选的能量 iids）
    payload: tuple[int, ...] = ()
    # 挂起瞬间冻结的掷币结果（task 025 节点级门控穿透：恢复时重建 ctx.last_flip）
    flip_result: bool | None = None
    # 挂起瞬间冻结的 cost 段弃置 iid（task 026 WP4：恢复时重建
    # ctx.cost_discarded_iids，供 recover_from_discard exclude_cost_discarded 池剔除）
    cost_discarded: tuple[int, ...] = ()
    # 挂起瞬间冻结的本效果前序弃置张数（task 026 WP5：恢复时重建
    # ctx.discarded_this_effect，供 damage 的 discarded_this_effect 计数词读取）
    discarded_count: int = 0
    # 有序选择（task 026 WP6 暗码迷的解读 deck_top 去向）：选择顺序即牌顶顺序（FIFO），
    # 枚举层按排列展开（(a,b) 与 (b,a) 是两条合法行动）
    ordered: bool = False
    # 互异约束（task 026 WP6 赤松 distinct=energy_type）：pool_buckets 与 pool_iids
    # 平行（同下标），枚举层仅产出桶值两两互异的子集
    distinct: str = ""
    pool_buckets: tuple[int, ...] = ()
    # 二选一组合约束（task 026 WP6 小刚的发掘 choose_groups）：元素 = (组池 iids,
    # 组内 up-to 上限)；组间互斥（混合不可达），枚举层按组分别展开子集再取并集
    choose_groups: tuple[tuple[tuple[int, ...], int], ...] = ()
    # 完成模式：trainer = 效果完成后本体进弃牌区；ability = 特性不弃置
    completion: str = "trainer"
    # 嵌套帧（task 020 copy_attack）：inner = 内层效果定位（card_id, 卡名, 招式名）
    # ——card_id 供 CardLibrary 精确解析、卡名供朴素 dict 兼容路径与事件展示；
    # 非空时 cursor/payload 属内层；outer_cursor/outer_choice = 外层 copy 节点游标
    # 与已消费的招式选择（内层完成后带 inner_done 标记恢复外层，不重复执行内层）
    inner: tuple[str, str, str] | None = None
    outer_cursor: int = -1
    outer_choice: tuple[int, ...] = ()
    # 挂起瞬间冻结的攻击方栈顶 iid（task 026 WP6 own_ko_by_attack，同 flip/
    # cost_discarded/discarded_count 穿透口径：恢复时重建 ctx.attacker_iid，
    # 供 place_damage_counters 的 opponent_attacker 选择器在恢复后继续读取）
    attacker_iid: int | None = None
    # 挂起瞬间冻结的本效果掷币正面次数（task 040 F1，D-040-1：恢复时重建
    # ctx.flip_heads_count，供 damage 的 flip_heads_count 计数词在恢复后继续读取；
    # 无前置掷币 = None → 恢复后读计数词仍 DslError 不猜，同 last_flip 口径）
    flip_heads_count: int | None = None
    # 挂起节点所属扁平步骤段（task 032 WP1，D-032-1）："cost" | "actions"，
    # 解释器挂起时标注，经 chooser.build_pending 透传；Agent 据此区分代价支付
    # （cost 取最低评分）与收益选择（actions 取最高评分）
    step_phase: str = "actions"
    # 前序可选节点是否实际执行（task 071 WP16「在这种情况下」）：恢复时重建
    # ctx.prev_optional_done；None = 本效果尚无可选节点（读条件则 DslError）
    prev_optional_done: bool | None = None
    # 嵌套帧外层 carry（task 071 WP10 备战复制两段式）：内层挂起时冻结外层
    # 已选来源 iid，内层完成后恢复外层 copy 节点（既有单段复制 carry 为空，零变化）
    outer_carry: tuple[int, ...] = ()
    # 激流水泵（TPCi 2024-09-12）：合法选择只有空集，或恰好 min(max_choose, 池大小) 张
    exact_or_zero: bool = False
    # 复制栈（task 076）：深度 ≥2 时，自外向内的父帧；空 = 至多一层（task 020 口径）
    copy_stack: tuple[CopyFrame, ...] = ()
    # 本效果已进入的 (来源 iid, 招式名)，含宣言招式。同键不再可选，避免复制环
    copy_chain: tuple[tuple[int, str], ...] = ()
    # 模式二选一（task 139 乌栗 choose_mode）：mode_options = 冻结的模式选择池
    # （选择 = 池内下标）；mode = 已选模式名（模式内节点挂起时冻结，恢复时穿透
    # 重建 ctx.mode，同 flip 口径）
    mode_options: tuple[str, ...] = ()
    mode: str | None = None


class PlayerState(FrozenModel):
    deck: tuple[CardInstance, ...] = ()
    hand: tuple[CardInstance, ...] = ()
    discard: tuple[CardInstance, ...] = ()
    prizes: tuple[CardInstance, ...] = ()
    active: InPlayPokemon | None = None
    bench: tuple[InPlayPokemon, ...] = ()
    # 每回合规则标记（回合结束重置）：能量附着 / 支援者 / 撤退 / 登场 / 已进化（存场上宝可梦栈顶 iid）
    energy_attached_this_turn: bool = False
    supporter_played_this_turn: bool = False
    retreated_this_turn: bool = False
    entered_play_this_turn: frozenset[int] = frozenset()
    evolved_this_turn: frozenset[int] = frozenset()
    # 特性限次（task 011）：once_per_turn 按栈顶 iid；once_per_turn_shared 按卡名（如「化危为吉」）
    abilities_used_this_turn: frozenset[int] = frozenset()
    shared_abilities_used_this_turn: frozenset[str] = frozenset()
    # 跨回合标记（task 017）：「上一个对手的回合」内我方宝可梦被昏厥（化危为吉条件）；
    # 昏厥发生时 owner != current_player 置位，我方回合结束清除
    own_ko_during_opponent_turn: bool = False
    # 竞技场（task 017）：每回合限打出 1 张 / stadium_grant 行动每回合 1 次
    stadium_played_this_turn: bool = False
    stadium_used_this_turn: bool = False
    # 回合级奖赏加成标记（task 026 WP5 白蕾雅，D-WP5-2 🔲 待核）：本回合自己太晶
    # 宝可梦招式伤害致对手战斗场昏厥时多拿 1 张奖赏；回合结束 _on_turn_end 清除
    extra_prize_tera_ko: bool = False
    # 非太晶招式昏厥奖赏加成（task 071 WP14 铁臂膀ex 多谢款待）：scope=attack_ko，
    # 不要求攻击方 is_tera；与 extra_prize_tera_ko 独立叠加；回合结束清除
    extra_prize_attack_ko: bool = False
    # 回合级伤害修正标记（task 026 WP7 空手道王的修炼，D-WP7-3）：on_play 的
    # modify_damage 写入——元素 = (增减值, 目标规则盒限定 | None)，与道具/竞技场/
    # aura 三来源求和；自己回合结束（_on_turn_end / 检查阶段入口）清除。
    # 目标规则盒限定 = 单值（target_rule_box=ex）或列表（task 139 乌栗
    # 「宝可梦【ex】・V」[ex, v]），str | list[str]（开放词表，对齐 db rule_box_type）
    turn_damage_mods: tuple[tuple[int, str | list[str] | None], ...] = ()
    # 精确口径昏厥标记（task 026 WP7 古玉鱼 嫉妒业火，D-WP7-7）：「上一个对手的回合」
    # 内我方宝可梦因对手招式伤害被昏厥（宽口径 own_ko_during_opponent_turn 不含
    # 伤害来源判别）；_knockout_one 在招式上下文置位，我方回合结束清除
    own_ko_by_attack_during_opponent_turn: bool = False
    # 物品锁（task 029 含羞苞 痒痒花粉，D-029-3）：「在下一个对手的回合，对手无法
    # 从手牌使出物品」——受击方玩家侧回合标记 =（施加时 turn, 施加方 current_player），
    # 对齐 paralyzed_mark 结构；锁作用于玩家侧（卡面「对手无法」——宝可梦撤退/离场
    # 不解锁），持有者回合结束（core._on_turn_end）清除；连续被锁刷新标记。
    # 物品打出枚举门控（core._main_actions），支援者/竞技场/道具附着/能量附着不受影响
    item_lock_mark: tuple[int, int] | None = None
    # 玩家级招式使用记录（task 171 Step 2 仙子伊布ex 天使石）：本回合 / 上一个
    # 自己的回合实际使用成功的招式名。混乱反面等「不算作使用了招式」不记入。
    # 回合开始时 this → last 并清空 this。
    attacks_used_this_turn: frozenset[str] = frozenset()
    attacks_used_last_own_turn: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def _zone_limits(self) -> PlayerState:
        if len(self.bench) > 8:
            # 规则上限 5；零之大空洞（task 026 WP6）覆写为 8——构造期守卫取绝对上限
            raise ValueError("备战区最多 8 只（零之大空洞覆写上限）")
        if len(self.prizes) > 6:
            raise ValueError("奖赏卡最多 6 张")
        return self


class VisibleOpponentState(FrozenModel):
    """对手可见视图：手牌/牌库/奖赏只剩数量；弃牌堆与场上公开（PRD §6.3）。

    布阵阶段（setup）双方宝可梦背面放置：active/bench 内容隐藏，
    只公开已放置数量 face_down_pokemon（rules-reference §1）。
    """

    hand_count: int
    deck_count: int
    prizes_count: int
    discard: tuple[CardInstance, ...]
    active: InPlayPokemon | None
    bench: tuple[InPlayPokemon, ...]
    face_down_pokemon: int = 0


class VisibleSelfState(FrozenModel):
    """自己可见视图：手牌/弃牌堆/场上全量 + 回合规则标记；

    牌库顺序与奖赏卡内容对 Agent 隐藏（PRD §6.3：牌库对引擎确定、对 Agent 隐藏；
    奖赏卡背面放置，双方均不可见内容，只余数量）。
    """

    hand: tuple[CardInstance, ...]
    deck_count: int
    prizes_count: int
    discard: tuple[CardInstance, ...]
    active: InPlayPokemon | None
    bench: tuple[InPlayPokemon, ...]
    energy_attached_this_turn: bool
    supporter_played_this_turn: bool
    retreated_this_turn: bool
    entered_play_this_turn: frozenset[int]
    evolved_this_turn: frozenset[int]
    abilities_used_this_turn: frozenset[int]
    shared_abilities_used_this_turn: frozenset[str]
    stadium_played_this_turn: bool
    stadium_used_this_turn: bool


class VisibleGameState(FrozenModel):
    """Agent 可见视图：自己侧隐藏牌库顺序/奖赏卡内容 + 对手侧隐藏手牌/牌库/奖赏内容。

    pending_pool：chooser 挂起时向选择方揭示的检索池内容（仅当池在非公开区域，
    如牌库检索——rules-manual §3：检索时选择方可查看牌库选卡；对手视图恒 None）。
    pending_choice：chooser 挂起时向选择方揭示的挂起帧（task 032 WP1，D-032-1；
    对手视图恒 None，同 pending_pool 门控口径）——Agent 读 step_phase 区分
    代价支付与收益选择方向。
    """

    own: VisibleSelfState
    opponent: VisibleOpponentState
    stadium: CardInstance | None
    turn: int
    current_player: int
    phase: str
    pending_pool: tuple[CardInstance, ...] | None = None
    pending_choice: PendingChoice | None = None


class GameState(FrozenModel):
    players: tuple[PlayerState, PlayerState]
    stadium: CardInstance | None = None
    turn: int = 1
    current_player: int = 0
    phase: str = "setup"
    first_player: int = 0
    winner: int | None = None
    is_draw: bool = False
    pending_choice: PendingChoice | None = None
    # 换上后回合权归属（默认 None = 换上方回合，普通昏厥语义）；
    # 混乱反面自我昏厥时置为对手（攻击已消耗，D1 决议 task 013），_do_promote 读后清零
    turn_after_promote: int | None = None
    # 等待换上的玩家队列（task 026 WP2，FIFO）：效果内昏厥的换上推迟到效果全部结算
    # 完毕后按队列统一进行（D-WP2-1，🔲 待核）；多昏厥按结算顺序入队逐条换上（D-WP2-2）。
    # check_knockouts / ko_self 入队，_do_promote 逐条弹出
    promote_queue: tuple[int, ...] = ()
    # 换上队列清空后的去向（task 026 WP2，D-WP2-4：归并 task 025 的 promote_to_main）：
    # (玩家, 阶段)，本期值恒为 (回合方, "main")——效果致昏厥/bounce 换上后回效果方主阶段
    resume_after_promotes: tuple[int, str] | None = None
    # 待分发的事件触发队列（task 026 WP3，用户裁决 2026-09-07，FIFO）：DSL 进化路径
    # （神奇糖果 skip_stage 等 _apply_evolution zone="hand"）的 own_evolve_from_hand
    # 触发请求入队，效果完成后由 _run_or_suspend 完成路径统一排水（与 promote_queue
    # 同哲学：不在效果执行中嵌套分发）；元素 = (player, card_iid, event)，
    # 排水时来源已不在场上则跳过（离场即失效）
    pending_event_triggers: tuple[tuple[int, int, str], ...] = ()
    # 待分发的昏厥触发队列（task 026 WP6 沙铃仙人掌 炸裂针刺，D-WP6-6，FIFO）：
    # own_ko_by_attack——战斗场受对手招式伤害昏厥时入队，效果完成后统一排水；
    # 元素 = (被昏厥方, 被昏厥宝可梦栈顶 iid, 攻击方栈顶 iid | None（无来源招式
    # 路径不入队——_knockout_one 判 None 跳过）)；排水时来源（已昏厥）
    # 从弃牌区解析，攻击方已离场则效果内 no-op
    pending_ko_triggers: tuple[tuple[int, int, int | None], ...] = ()
    # 备战区失效缩减（task 026 WP6 零之大空洞，D-WP6-2）：bench_shrink 阶段的待缩减
    # 玩家队列（FIFO，双方同缩由旧竞技场持有者先）与缩减完成后的去向
    # （"main"=回出牌方主阶段 / "begin_turn"=换上后开始该方回合）
    bench_shrink_queue: tuple[int, ...] = ()
    bench_shrink_resume: tuple[int, str] | None = None
    # 竞技场放置方（task 017：旧竞技场被替换时进其放置方弃牌区，rules-manual §5）
    stadium_owner: int | None = None
    # 宝可梦检查进行中标记（task 026 WP7，D-WP7-1）：非 None = 检查阶段处理中，
    # 值 = 检查全部结束后开回合的玩家；检查内的换上/缩减恢复路径据此跳过重入，
    # _begin_turn / _game_over 清零
    pokemon_check_next: int | None = None

    def visible_state(self, player: int) -> VisibleGameState:
        own = self.players[player]
        opp = self.players[1 - player]
        face_down = self.phase in ("setup_active", "setup_bench")
        # chooser 挂起：仅向选择方揭示非公开区域（牌库）的检索池内容
        pending_pool = None
        pc = self.pending_choice
        if pc is not None and pc.player == player and pc.pool == "own_deck":
            by_iid = {c.iid: c for c in own.deck}
            pending_pool = tuple(by_iid[i] for i in pc.pool_iids)
        return VisibleGameState(
            own=VisibleSelfState(
                hand=own.hand,
                deck_count=len(own.deck),
                prizes_count=len(own.prizes),
                discard=own.discard,
                active=own.active,
                bench=own.bench,
                energy_attached_this_turn=own.energy_attached_this_turn,
                supporter_played_this_turn=own.supporter_played_this_turn,
                retreated_this_turn=own.retreated_this_turn,
                entered_play_this_turn=own.entered_play_this_turn,
                evolved_this_turn=own.evolved_this_turn,
                abilities_used_this_turn=own.abilities_used_this_turn,
                shared_abilities_used_this_turn=own.shared_abilities_used_this_turn,
                stadium_played_this_turn=own.stadium_played_this_turn,
                stadium_used_this_turn=own.stadium_used_this_turn,
            ),
            opponent=VisibleOpponentState(
                hand_count=len(opp.hand),
                deck_count=len(opp.deck),
                prizes_count=len(opp.prizes),
                discard=opp.discard,
                active=None if face_down else opp.active,
                bench=() if face_down else opp.bench,
                face_down_pokemon=(
                    (1 if opp.active else 0) + len(opp.bench) if face_down else 0
                ),
            ),
            stadium=self.stadium,
            turn=self.turn,
            current_player=self.current_player,
            phase=self.phase,
            pending_pool=pending_pool,
            # 挂起帧仅揭示给选择方（task 032 WP1：同 pending_pool 门控口径）
            pending_choice=pc if pc is not None and pc.player == player else None,
        )
