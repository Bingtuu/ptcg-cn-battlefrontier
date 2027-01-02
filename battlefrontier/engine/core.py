"""规则引擎核心：阶段机 + 合法行动枚举 + 白板推进（PRD §6.2 / §6.4）。

规则事实源：docs/rules-manual.md（简中官网规则页整理）+ docs/rules-reference.md
（落点速查 + 决议日志），逐条在代码注释标注出处。
白板范围：不执行任何卡面效果，宝可梦只有 HP / 固定伤害招式 / 撤退费用。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from battlefrontier.dsl import ExecutionContext, run_effect
from battlefrontier.dsl.loader import CardLibrary, DslError
from battlefrontier.engine.actions import Action, IllegalActionError
from battlefrontier.engine.events import GameEvent
from battlefrontier.engine.rng import RandomSource
from battlefrontier.engine.state import (
    AttackDef,
    CardDef,
    CardInstance,
    CopyFrame,
    GameState,
    InPlayPokemon,
    PendingChoice,
    PlayerState,
    SpecialCondition,
    Supertype,
)

if TYPE_CHECKING:
    from battlefrontier.dsl.schema import CardEffectDoc


class DeckConfigError(Exception):
    """卡组不满足开局条件（无基础宝可梦 / 张数不足），明确报错而非死循环。"""


# 全额防御哨兵（task 152a 盖诺赛克特ex 防卫充能，D-152a-1）：attack_shield
# 标记的减伤量语义——5 元组（prevent_attack_damage 全额防御，task 138）=
# 本哨兵（实际伤害必然归零）；6 元组末位 = 部分减伤量（「-30」）。
ATTACK_SHIELD_FULL_NEGATE = 10**9


def effect_doc_by_ref(
    effects: Mapping[str, CardEffectDoc], card_id: str, name: str
) -> CardEffectDoc | None:
    """按卡身份解析 DSL 文档。

    CardLibrary（装载键 = card_id 精确挂载，2026-09-06 决议）：仅按 card_id 取，
    无名字兜底——card_id 未覆盖但同名有文档时返回 None（防同名异文本静默错挂，
    彷徨夜灵 D 标顶替 H 标事故回归）。朴素 dict = 存量测试兼容路径，按卡名取。
    """
    if isinstance(effects, CardLibrary):
        return effects.get(card_id)
    return effects.get(name)


def effect_doc(
    effects: Mapping[str, CardEffectDoc], card: CardDef
) -> CardEffectDoc | None:
    """effect_doc_by_ref 的 CardDef 便捷封装（引擎全部 card_effects 查询点走此助手）。"""
    return effect_doc_by_ref(effects, card.card_id, card.name)


def resolve_tool_attacks(
    tool: CardInstance, effects: Mapping[str, CardEffectDoc] | None,
) -> tuple[AttackDef, ...]:
    """道具授予招式（task 016 卡面招式；task 071 卡面为空时按 grant_attack 合成）。

    枚举、执行与启发式攻击表共用本函数（task 076：合成招式漏进表会 IndexError）。
    卡面 attacks 非空 → 原样返回。无 cost 的旧声明不合成。
    """
    if tool.card.attacks:
        return tool.card.attacks
    if not effects:
        return ()
    doc = effect_doc(effects, tool.card)
    if doc is None:
        return ()
    out: list[AttackDef] = []
    for effect in doc.effects:
        if effect.trigger != "passive_static":
            continue
        for node in effect.actions:
            if node.action != "grant_attack" or "cost" not in node.args:
                continue
            name = node.args.get("attack")
            cost = node.args.get("cost")
            damage = node.args.get("damage", None)
            if not isinstance(name, str) or not name:
                raise DslError(
                    f"grant_attack 的 attack 须为非空字符串（收到 {name!r}）"
                )
            if (
                not isinstance(cost, (list, tuple))
                or not all(isinstance(x, str) for x in cost)
            ):
                raise DslError(
                    f"grant_attack 的 cost 须为属性符号列表（收到 {cost!r}）"
                )
            if damage is not None and (
                isinstance(damage, bool) or not isinstance(damage, int)
            ):
                raise DslError(
                    f"grant_attack 的 damage 须为 int 或 null（收到 {damage!r}）"
                )
            out.append(AttackDef(name=name, cost=tuple(cost), damage=damage))
    return tuple(out)


# 规则盒宝可梦昏厥时对手拿取的奖赏张数（rules-manual §1.4/§8；开放词表，
# 新规则盒在此登记；无规则盒 / 未知规则盒恒 1；V-UNION 一期不实现）
PRIZE_BY_RULE_BOX = {"ex": 2, "V": 2, "VSTAR": 2, "VMAX": 3}

# 招式效果窗口内滞后冲刷的事件 kind（task 108）：昏厥结算包（昏厥/拿奖/奖赏加成/
# 终局）在 attack completion 链收尾统一入流——事件序符合因果，状态结算时点不变
_DEFERRED_EVENT_KINDS = frozenset({"knockout", "take_prize", "prize_bonus", "game_over"})


def _energy_satisfied(attached: tuple[CardInstance, ...], cost: tuple[str, ...]) -> bool:
    """招式能量需求（rules-manual §6）：指定属性逐个匹配，无色（"无"）需求任意属性可抵。"""
    remaining = [e.card.energy_type for e in attached]
    for sym in cost:
        if sym == "无":
            continue
        if sym in remaining:
            remaining.remove(sym)
        else:
            return False
    colorless = sum(1 for s in cost if s == "无")
    return len(remaining) >= colorless


def _units_cover_cost(
    units: list[tuple[bool, str | None]], cost: tuple[str, ...]
) -> bool:
    """provide_energy 单元抵费匹配（task 026 WP8，D-WP8-1）：有色需求先精确匹配
    非彩虹单元、再以彩虹单元抵，余下单元抵无色（彩虹全程只算 1 个单元）。
    单元 = (is_rainbow, energy_type)；energy_type None 与 "无" 同口径（仅充无色）。"""
    remaining = list(units)
    for sym in cost:
        if sym == "无":
            continue
        exact = next(
            (i for i, (rb, t) in enumerate(remaining) if not rb and t == sym),
            None,
        )
        if exact is not None:
            remaining.pop(exact)
            continue
        rainbow = next((i for i, (rb, _) in enumerate(remaining) if rb), None)
        if rainbow is None:
            return False
        remaining.pop(rainbow)
    colorless = sum(1 for s in cost if s == "无")
    return len(remaining) >= colorless


def _weakness_resistance(
    atk_card: CardDef, defender: InPlayPokemon, dmg: int, *, weakness: str | None = None,
) -> int:
    """弱点 ×2 / 抗性 -30（rules-manual §6；仅战斗场目标结算，备战目标不计算）。

    weakness：有效弱点覆盖（task 017 妖精领域等弱点改写，由引擎
    _effective_weakness 计算传入）；None = 用防守方卡面弱点。
    """
    wk = weakness if weakness is not None else defender.current.card.weakness
    if wk is not None and wk == atk_card.energy_type:
        dmg *= 2
    if defender.current.card.resistance is not None and defender.current.card.resistance == atk_card.energy_type:
        dmg -= 30  # 现行规则抗性恒 -30（rules-manual §6）
    return max(dmg, 0)


def _attack_damage(
    attack: AttackDef, atk_card: CardDef, defender: InPlayPokemon, *, to_bench: bool = False,
    weakness: str | None = None, damage_mod: int = 0,
) -> int:
    """伤害计算顺序（rules-manual §6）：基准（≤0 终止）→ 攻方修饰 → 弱点 ×2 → 抗性 -30 → 下限 0。

    damage_mod：攻击方持有者身上的声明式伤害修正（task 025 modify_damage，
    引擎 _effective_damage_modifier 求和传入；§6 顺序 2，在弱点抗性前）。
    备战区伤害不计算弱点抗性（贯穿规则，铺伤原语落地时走 to_bench=True）。
    weakness = 有效弱点覆盖（task 017）。
    """
    dmg = attack.damage or 0
    if dmg <= 0:
        return 0
    dmg += damage_mod
    if not to_bench:
        dmg = _weakness_resistance(atk_card, defender, dmg, weakness=weakness)
    # 插入点：防御方身上附加的减伤效果（task 009+）
    return max(dmg, 0)


class GameEngine:
    """持有随机源与事件流；状态本身不可变，apply/new_game 产出新 GameState。

    card_effects：CardLibrary（键 = card_id 精确挂载）或卡名键朴素 dict（存量测试
    兼容路径）；引擎对卡牌内容零硬编码，无文档的训练家卡不可使用。
    """

    def __init__(
        self, rng: RandomSource, card_effects: Mapping[str, CardEffectDoc] | None = None
    ) -> None:
        self.rng = rng
        # CardLibrary 保类型（dict() 会退化为朴素 dict，解析口径从 card_id 滑回卡名）
        self.card_effects = (
            card_effects if isinstance(card_effects, CardLibrary)
            else dict(card_effects or {})
        )
        self.events: list[GameEvent] = []
        self.state: GameState
        # 效果执行中标记（task 026 WP2）：run_effect 期间置位——效果内造成的昏厥
        # 只入 promote_queue 不翻阶段（换上推迟到效果完成后由完成路径统一进行，D-WP2-1）
        self._in_effect = False
        # 招式伤害落点瞬时记录（task 026 WP5 白蕾雅，D-WP5-2；WP6 扩为三元组）：
        # (攻方, 攻方是否太晶, 攻方栈顶 iid)，由攻击伤害路径（on_attack 的 damage
        # 节点，战斗场/备战落点均置位——WP7 F1 归正）在 check_knockouts 前置位；
        # check_knockouts 进入即取走并清空（consume-on-read，防残留串到后续非招式伤害
        # 路径）；iid 供 own_ko_by_attack 触发解析攻击方（task 026 WP6，D-WP6-6）
        self._attack_damage_active: tuple[int, bool, int | None] | None = None
        # effect_doc 引擎级记忆化缓存（task 037 WP2）：键 card_id——精确挂载路径
        # 与朴素 dict 卡名路径下均正确（同 card_id 恒同名同文档）；克隆共享（同一
        # card_effects 只读映射，缓存 append-only）
        self._effect_doc_cache: dict[str, CardEffectDoc | None] = {}
        # legal_actions 状态恒等缓存（task 037 WP4，见 legal_actions 注释）；
        # 克隆不继承（构造即 None——克隆态是新状态对象，旧缓存恒 miss）
        self._legal_cache: tuple[GameState, int, list] | None = None
        # 招式效果窗口的昏厥事件缓冲（task 108）：attack completion 链执行期间
        # knockout / take_prize / prize_bonus / game_over 先入缓冲、链收尾统一
        # 冲刷——事件序符合因果（招式文本效果先于昏厥/拿奖），状态结算时点不变。
        # 深度计数（触发效果的 completion="attack" 内层帧会嵌套）；克隆不继承
        # （同 _in_effect 口径：决策点克隆恒处默认值，随构造重置）
        self._ko_event_buffer: list[tuple[str, int | None, dict[str, object]]] = []
        self._attack_defer_depth = 0

    def _effect_doc(self, card: CardDef) -> CardEffectDoc | None:
        """effect_doc 的缓存版（task 037 WP2）：热路径逐次 dict 查找 + isinstance 摊销。"""
        key = card.card_id
        if key not in self._effect_doc_cache:
            self._effect_doc_cache[key] = effect_doc(self.card_effects, card)
        return self._effect_doc_cache[key]

    # ── 克隆（task 034 WP1，D-034-2）────────────────────────────────────

    def clone(self, rng: RandomSource | None = None) -> GameEngine:
        """对局快照克隆：MCTS determinization 前置（PRD §7.3 预留）。

        state model_copy(deep=False) 浅拷贝结构共享（task 037 WP3：状态图全
        FrozenModel + tuple/frozenset 持久不可变，深浅拷贝语义全等；pending_choice
        在 GameState 内，挂起上下文随引用共享，克隆可经 choose 正常续跑）；card_effects 共享引用
        （DSL 文档不可变，CardLibrary/朴素 dict 均不复制）；events 全新空
        列表（模拟事件不回流真实对局事件流）；rng 未传则建独立新实例
        （固定种子 0——搜索侧经 determinizer 自带随机源注入，D-034-7；
        克隆随机流与原引擎完全隔离，互不消费）。
        瞬时值（_in_effect / _attack_damage_active）是效果执行中上下文，
        决策点克隆恒处默认值，随构造重置。
        """
        new = GameEngine(rng if rng is not None else RandomSource(0))
        # task 037 WP3：状态图全 FrozenModel + tuple/frozenset（持久不可变风格，
        # 一切变更走 model_copy(update=) 重建，无原地变异）——深拷贝与浅拷贝
        # 语义全等，浅拷贝结构共享即可（深拷贝是纯浪费，MCTS 每迭代收益最大项）
        new.state = self.state.model_copy(deep=False)
        new.card_effects = self.card_effects
        new._effect_doc_cache = self._effect_doc_cache  # 共享只读缓存（同一 card_effects）
        return new

    # ── 事件 ─────────────────────────────────────────────

    def _emit(self, kind: str, player: int | None = None, **detail: object) -> None:
        # 招式效果窗口的昏厥事件滞后（task 108）：缓冲期内昏厥结算包事件先入缓冲，
        # 链收尾统一冲刷（见 _flush_ko_events）——只动事件发射序，状态 settlement
        # 时点不变（check_knockouts / _knockout_one 逻辑零改动）
        if self._attack_defer_depth > 0 and kind in _DEFERRED_EVENT_KINDS:
            self._ko_event_buffer.append((kind, player, detail))
            return
        self.events.append(
            GameEvent(
                seq=len(self.events),
                turn=self.state.turn,
                phase=self.state.phase,
                player=player,
                kind=kind,
                detail=detail,
            )
        )

    def _flush_ko_events(self) -> None:
        """冲刷招式效果窗口缓冲的昏厥结算事件（task 108）。

        冲刷点 = attack completion 链最外层帧退出（try/finally 保证挂起-恢复、
        交棒、终局等一切出口都到达）；seq 在冲刷时按当前流尾连续编号。
        """
        if not self._ko_event_buffer:
            return
        buffered, self._ko_event_buffer = self._ko_event_buffer, []
        for kind, player, detail in buffered:
            self.events.append(
                GameEvent(
                    seq=len(self.events),
                    turn=self.state.turn,
                    phase=self.state.phase,
                    player=player,
                    kind=kind,
                    detail=detail,
                )
            )

    # ── 开局（规则书「游戏的准备」）─────────────────────────

    def new_game(self, deck_a: list[CardDef], deck_b: list[CardDef]) -> GameState:
        """掷币定先后手 → 洗牌 → 起手 7 → mulligan → 布阵 → （双方完成后）奖赏 6。

        【规则出处·游戏准备】掷币胜方先攻（白板简化：胜方固定先攻，
        让先选择权留待 Agent 层）；双方起手 7 张，无基础宝可梦须展示手牌、
        洗回重抽（mulligan），对手可按 mulligan 次数抽牌（白板自动化，
        选择权留待 Agent 层）；奖赏卡 6 张。
        """
        self.events = []
        self._ko_event_buffer = []  # task 108：新对局清空残留缓冲（异常中断卫生）
        self._attack_defer_depth = 0
        for cards in (deck_a, deck_b):
            basics = [c for c in cards if c.supertype == Supertype.POKEMON and c.stage == 0]
            if not basics:
                raise DeckConfigError("卡组无基础宝可梦，无法开局")
            if len(cards) < 13:
                raise DeckConfigError("卡组张数不足以开局（需 ≥13：起手 7 + 奖赏 6）")
        decks: list[tuple[CardInstance, ...]] = []
        for cards in (deck_a, deck_b):
            base = len(decks) * 10000  # 双方实例 id 区间隔离
            instances = tuple(CardInstance(iid=base + i, card=c) for i, c in enumerate(cards))
            decks.append(self.rng.shuffle(instances))

        first = 0 if self.rng.flip_coin() else 1
        players = [PlayerState(deck=decks[0]), PlayerState(deck=decks[1])]
        self.state = GameState(
            players=(players[0], players[1]), turn=0, current_player=0,
            phase="setup", first_player=first,
        )
        self._emit("coin_flip", None, first_player=first)

        # 起手 7 + mulligan（规则书·游戏准备；rules-reference §1 已核：mulligan 时对方按次数多抽）
        hands: list[tuple[CardInstance, ...]] = []
        mulligan_counts = [0, 0]
        for idx in range(2):
            hand = players[idx].deck[:7]
            deck = players[idx].deck[7:]
            while not any(c.card.supertype == Supertype.POKEMON and c.card.stage == 0 for c in hand):
                mulligan_counts[idx] += 1
                self._emit("mulligan", idx, hand=[c.card.name for c in hand])  # 给对手看过
                deck = self.rng.shuffle(deck + hand)
                hand, deck = deck[:7], deck[7:]
            hands.append(hand)
            players[idx] = players[idx].model_copy(update={"deck": deck, "hand": hand})

        # 对手按 mulligan 次数抽牌（白板自动化：默认抽）
        for idx in range(2):
            bonus = mulligan_counts[1 - idx]
            if bonus:
                p = players[idx]
                players[idx] = p.model_copy(update={
                    "hand": p.hand + p.deck[:bonus],
                    "deck": p.deck[bonus:],
                })
                self._emit("mulligan_bonus_draw", idx, count=bonus)

        # 奖赏卡 6 张在双方战斗场放置完成后设置（rules-reference §1 已核）→ 见 _do_confirm_setup
        self.state = self.state.model_copy(update={"players": (players[0], players[1])})
        self._emit("setup_ready", None)
        self.state = self.state.model_copy(update={"phase": "setup_active", "current_player": 0})
        return self.state

    # ── 合法行动枚举（PRD §6.2）────────────────────────────

    def legal_actions(self, player: int) -> list[Action]:
        # 状态恒等缓存（task 037 WP4）：GameState 持久不可变——同一状态对象的合法
        # 行动枚举结果必然相同；apply 的非法行动校验与驱动循环的枚举天然相邻，
        # 缓存命中即免去一次全量重枚举。缓存槽持有状态强引用（防 id 复用误判）
        cache = self._legal_cache
        if cache is not None and cache[0] is self.state and cache[1] == player:
            return list(cache[2])
        actions = self._enumerate_actions(player)
        self._legal_cache = (self.state, player, actions)
        # 两条路径都返回副本（task 038，D-038-1）：缓存槽内部 list 永不外露——
        # 调用方（如 MCTS untried.pop(0)）原地变异返回值不得掏空缓存
        return list(actions)

    def _enumerate_actions(self, player: int) -> list[Action]:
        s = self.state
        if s.phase == "game_over" or player != s.current_player:
            return []
        p = s.players[player]
        if s.phase == "setup_active":
            return [
                Action(kind="place_active", iid=c.iid)
                for c in p.hand
                if c.card.supertype == Supertype.POKEMON and c.card.stage == 0
            ]
        if s.phase == "setup_bench":
            actions = [
                Action(kind="place_bench", iid=c.iid)
                for c in p.hand
                if c.card.supertype == Supertype.POKEMON and c.card.stage == 0
            ] if len(p.bench) < 5 else []
            return actions + [Action(kind="confirm_setup")]
        if s.phase == "promote":
            # 【规则书·昏厥】战斗场昏厥后须从备战区换上 1 只
            return [Action(kind="promote", bench_index=i) for i in range(len(p.bench))]
        if s.phase == "bench_shrink":
            # 备战区失效缩减（task 026 WP6 零之大空洞，D-WP6-2）：超容方逐只自选弃置
            return [Action(kind="shrink_bench", choices=(m.current.iid,)) for m in p.bench]
        if s.phase == "choice":
            # chooser 挂起：仅挂起方可行动，枚举合法选择（PRD §5.2）
            pc = s.pending_choice
            if pc is None or player != pc.player:
                return []
            from battlefrontier.dsl.chooser import enumerate_choices
            return enumerate_choices(pc)
        if s.phase == "main":
            return self._main_actions(player)
        return []

    def _usage_gate_banned(self, player: int, word: str,
                          attack_name: str | None = None) -> bool:
        """招式使用门求值（task 138 太乐巴戈斯ex 同盟打击「这个招式，在后攻玩家
        的最初回合无法使用」，D-138-1）——真 = 该招式此时不可宣言。

        引擎对卡牌内容零硬编码：词 = usage_gates 词表开放词，未知词 DslError
        （不猜）。turn 计数仅在先攻方回合开始递增（core._begin_turn），故
        turn==1 覆盖双方各自最初回合；「后攻玩家的最初回合」= turn==1 且
        行动方 != first_player（先攻最初回合另有全局首回合禁攻，门对
        first_player 求值为假）。攻击枚举（_main_actions）与执行（_do_attack
        双保险）共用本求值点。
        """
        if word == "second_player_first_turn":
            return (
                self.state.turn == 1 and player != self.state.first_player
            )
        if word == "same_name_unused_last_own_turn":
            # 天使石：「上一个自己的回合，如果自己的宝可梦使用了同名招式，则无法使用」
            # 玩家级：换上另一只同名宝可梦仍受限。attack_name 缺省不猜、视为未锁。
            if not attack_name:
                return False
            return attack_name in self.state.players[player].attacks_used_last_own_turn
        raise DslError(
            f"未知招式使用门 {word!r}（usage_gates 词表；不猜——"
            f"扩展请在 dsl/vocabularies.yml 登记并在 core._usage_gate_banned 求值）"
        )

    def _main_actions(self, player: int) -> list[Action]:
        from battlefrontier.dsl.chooser import (
            ability_feasible,
            condition_met,
            playable_feasible,
        )

        s = self.state
        p = s.players[player]
        actions: list[Action] = []
        in_play: list[InPlayPokemon] = ([p.active] if p.active else []) + list(p.bench)

        # ACE 锁（task 069 WP5 盖诺赛克特，D-069-2）：对手场上 lock_play/ace_spec
        # 声明生效 → 本玩家手牌 ACE SPEC 五门类使出全锁；惰性求值（手牌无 ACE
        # SPEC 时不扫场）
        ace_lock_state: list[bool | None] = [None]

        def ace_locked() -> bool:
            if ace_lock_state[0] is None:
                ace_lock_state[0] = self._ace_spec_play_locked(player)
            return ace_lock_state[0]

        # 被动物品锁（task 136，D-136-1）：对手 passive_static lock_play/item
        # 声明生效 → 本玩家物品从手牌打出全锁；惰性求值对齐 ace_locked
        passive_item_lock_state: list[bool | None] = [None]

        def passive_item_locked() -> bool:
            if passive_item_lock_state[0] is None:
                passive_item_lock_state[0] = self._passive_play_locked(player, "item")
            return passive_item_lock_state[0]

        # 放置基础宝可梦到备战区：不限次，容量按有效备战上限（规则书·行动阶段；
        # task 026 WP6 零之大空洞 bench_size 声明式覆写，_bench_size 读声明）
        if len(p.bench) < self._bench_size(player):
            for c in p.hand:
                if c.card.supertype == Supertype.POKEMON and c.card.stage == 0:
                    actions.append(Action(kind="place_bench", iid=c.iid))

        # 进化：每只每回合限 1 次；登场/已进化当回合不可再进化（规则书·进化）
        evo_candidates = [
            c for c in p.hand
            if c.card.supertype == Supertype.POKEMON and c.card.stage >= 1
        ]
        for c in evo_candidates:
            for t in in_play:
                top = t.current
                # task 071 WP12（伊布 突进进化）：战斗场持有者可跳过登场/最初回合门
                skip_gates = self._evolution_skip_play_gates(player, t)
                if (
                    c.card.evolves_from == top.card.name
                    and top.iid not in p.evolved_this_turn
                    and (
                        skip_gates
                        or top.iid not in p.entered_play_this_turn
                    )
                ):
                    actions.append(Action(kind="evolve", iid=c.iid, target_iid=top.iid))
        # 声明驱动进化加宽（task 069 WP1 虹色因子，modify_evolution）：场上宝可梦
        # 持 passive_static modify_evolution 声明且未被特性消除时，手牌中
        # rule_box 匹配 args.rule_box 且 evolves_from==args.match_evolves_from
        # 的卡可进化到声明持有者；登场/已进化当回合门同口径生效
        if evo_candidates:
            declared_pairs = {(a.iid, a.target_iid) for a in actions if a.kind == "evolve"}
            for t in in_play:
                top = t.current
                if (
                    top.iid in p.entered_play_this_turn
                    or top.iid in p.evolved_this_turn
                ):
                    continue
                margs = self._modify_evolution_args(t)
                if margs is None:
                    continue
                for c in evo_candidates:
                    if (
                        c.card.evolves_from == margs["match_evolves_from"]
                        and c.card.rule_box == margs["rule_box"]
                        and (c.iid, top.iid) not in declared_pairs
                    ):
                        actions.append(Action(kind="evolve", iid=c.iid, target_iid=top.iid))

        # 能量：每回合限附着 1 张（规则书·能量）；
        # ACE 锁（task 069 WP5 盖诺赛克特，D-069-2 广义五门类）：被锁方 ACE SPEC
        # 能量附着不枚举
        if not p.energy_attached_this_turn:
            for c in p.hand:
                if c.card.supertype == Supertype.ENERGY:
                    if c.card.is_ace_spec and ace_locked():
                        continue
                    for t in in_play:
                        actions.append(
                            Action(kind="attach_energy", iid=c.iid, target_iid=t.current.iid)
                        )

        # 宝可梦道具：每只限 1 个、不限次（rules-manual §5；attach 是规则行动，
        # 道具效果由 DSL passive_static/grant_attack 声明驱动）；
        # ACE 锁（D-069-2）：被锁方 ACE SPEC 道具附着不枚举；
        # 被动道具锁（task 136 胖嘟嘟ex 海之咒术，D-136-1）：对手战斗场声明生效 →
        # 被锁方道具附着不枚举（已附着道具的效果不受锁影响）
        tool_play_locked = self._passive_play_locked(player, "tool")
        for c in p.hand:
            if c.card.supertype == Supertype.TRAINER and c.card.trainer_subtype == "宝可梦道具":
                if c.card.is_ace_spec and ace_locked():
                    continue
                if tool_play_locked:
                    continue
                for t in in_play:
                    if t.attached_tool is None:
                        actions.append(
                            Action(kind="attach_tool", iid=c.iid, target_iid=t.current.iid)
                        )

        # 撤退：每回合 1 次机会（pokemon.cn basic_rules05）；弃撤退费用数量的能量，与备战区对换；
        # 有效撤退费含常驻修正（task 026 WP4，_effective_retreat_cost 读 DSL 声明）；
        # 撤退锁（task 026 WP6 沙铃仙人掌 穷追不舍，D-WP6-6）：被锁战斗宝可梦不枚举撤退；
        # 睡眠/麻痹不可撤退（task 026 WP7，D-WP7-2，rules-manual §7.2；混乱不影响撤退）
        if (
            p.active
            and not p.active.retreat_lock
            and not (
                p.active.conditions
                & {SpecialCondition.ASLEEP, SpecialCondition.PARALYZED}
            )
            and p.bench
            and not p.retreated_this_turn
            and len(p.active.attached_energy) >= self._effective_retreat_cost(p.active, player)
        ):
            for i in range(len(p.bench)):
                actions.append(Action(kind="retreat", bench_index=i))

        # 攻击：能量满足 且（有伤害 或 有 on_attack DSL 绑定）的招式各一条行动
        # （rules-manual §6 能量需求；纯效果招式经 DSL 结算，task 012）；
        # 先攻方第一回合不能攻击（规则书·回合的进行）。
        # 睡眠/麻痹不可用招式（task 026 WP7，D-WP7-2，rules-manual §7.2；
        # 混乱照常枚举——攻击时掷币判定，D1 决议）。
        # 授予招式（task 016）：attached_tool 的招式接在自身招式后枚举，能量由持有者
        # 附着能量支付，DSL 绑定取道具文档；无绑定的授予招式不枚举（task 015 纪律）。
        first_turn_ban = s.turn == 1 and player == s.first_player
        status_ban = p.active is not None and bool(
            p.active.conditions & {SpecialCondition.ASLEEP, SpecialCondition.PARALYZED}
        )
        if p.active and not first_turn_ban and not status_ban:
            own_attacks = p.active.current.card.attacks
            own_doc = self._effect_doc(p.active.current.card)
            tool = p.active.attached_tool
            combined = [(a, own_doc) for a in own_attacks]
            # 道具消除（task 029 阻碍之塔，D-029-2）：suppress_tool 在场时授予招式
            # 不枚举（执行落点 _do_attack 双保险；落点清单见 _tool_suppressed）
            if tool is not None and not self._tool_suppressed(p.active):
                tool_doc = self._effect_doc(tool.card)
                combined += [(a, tool_doc) for a in self._tool_attacks(tool)]
            for i, (attack, doc) in enumerate(combined):
                # 攻击冷却锁（task 026 WP4 裁决 2，lock_attack）：被锁招式不枚举
                # task 071 WP15：attack_lock_all 锁全部招式（含道具授予）
                if p.active.attack_lock_all or attack.name in p.active.attack_locks:
                    continue
                # 招式使用门（task 138 太乐巴戈斯ex 同盟打击，D-138-1）：
                # 绑定效果声明 usage_gate 且禁用条件求值真 → 本招式不枚举
                # （区别于 effect.condition「招式失败」——禁用时攻击机会不消耗）
                bound = next(
                    (e for e in doc.effects
                     if e.trigger == "on_attack" and e.attack == attack.name),
                    None,
                ) if doc else None
                if (
                    bound is not None
                    and bound.usage_gate is not None
                    and self._usage_gate_banned(
                        player, bound.usage_gate, attack.name)
                ):
                    continue
                # 有效招式费（task 026 WP5，D-WP5-4）：_effective_attack_cost 读 DSL
                # modify_attack_cost 声明（月月熊 老练招式）；枚举与执行共用求值点
                # 能量抵费（task 026 WP8，D-WP8-1）：_energy_units_satisfied 逐附着
                # 能量读 DSL provide_energy 声明（特殊能量彩虹/降级），无文档回退
                # energy_type 旧口径
                if not self._energy_units_satisfied(
                    p.active, player,
                    self._effective_attack_cost(p.active, player, attack),
                ):
                    continue
                if attack.damage is not None or bound is not None:
                    actions.append(Action(kind="attack", attack_index=i))

        # 训练家卡：物品每回合不限次数；支援者每回合限 1 张且先攻方首回合禁用
        # （PRD §6.6 / 规则书·训练家卡）；效果经 DSL 解释器执行，无文档不可使用
        for c in p.hand:
            if c.card.supertype != Supertype.TRAINER:
                continue
            if c.card.trainer_subtype not in ("物品", "支援者"):
                continue  # 宝可梦道具 / 竞技场的使用骨架随机制落地（task 008+）
            # 物品锁（task 029 含羞苞 痒痒花粉，D-029-3）：受击方下个自己回合
            # 无法从手牌使出物品（支援者/道具附着/能量附着不受影响）
            if (
                c.card.trainer_subtype == "物品"
                and p.item_lock_mark is not None
            ):
                continue
            # 被动物品锁（task 136 胖嘟嘟ex 海之咒术，D-136-1）：对手战斗场
            # 声明生效 → 被锁方物品从手牌打出不枚举
            if (
                c.card.trainer_subtype == "物品"
                and passive_item_locked()
            ):
                continue
            # ACE 锁（task 069 WP5，D-069-2）：被锁方 ACE SPEC 物品/支援者不枚举
            if c.card.is_ace_spec and ace_locked():
                continue
            doc = self._effect_doc(c.card)
            if doc is None or not any(e.trigger == "on_play" for e in doc.effects):
                continue
            if c.card.trainer_subtype == "支援者" and (
                p.supporter_played_this_turn or first_turn_ban
            ):
                continue
            # 条件门（task 014：「只有…时才可使用」）+ 成本可行性门（chooser task 009）：
            # 条件不满足 / 成本无法支付 / 无合法落点则不枚举
            effect = next(e for e in doc.effects if e.trigger == "on_play")
            if not condition_met(effect.condition, self, player):
                continue
            if not playable_feasible(effect, p, bench_full=len(p.bench) >= self._bench_size(player),
                                     opponent=s.players[1 - player],
                                     first_turn=s.turn == 1):
                continue
            actions.append(Action(kind="play_trainer", iid=c.iid))

        # 竞技场（task 017，rules-manual §5）：每回合限打出 1 张；与场上同名不可打出；
        # ACE 锁（task 069 WP5，D-069-2）：被锁方 ACE SPEC 竞技场不枚举
        for c in p.hand:
            if c.card.supertype != Supertype.TRAINER or c.card.trainer_subtype != "竞技场":
                continue
            if c.card.is_ace_spec and ace_locked():
                continue
            if p.stadium_played_this_turn:
                continue
            if s.stadium is not None and s.stadium.card.name == c.card.name:
                continue
            actions.append(Action(kind="play_stadium", iid=c.iid))

        # stadium_grant：场上竞技场赋予的每方每回合 1 次行动（无 DSL 文档不可发动）；
        # 落点可行性门（search_deck destination=bench 备战满不枚举——无效果不可使用）
        if s.stadium is not None and not p.stadium_used_this_turn:
            sdoc = self._effect_doc(s.stadium.card)
            seffect = next(
                (e for e in sdoc.effects if e.trigger == "stadium_grant"), None,
            ) if sdoc else None
            if seffect is not None and playable_feasible(
                seffect, p, bench_full=len(p.bench) >= self._bench_size(player),
                opponent=s.players[1 - player], first_turn=s.turn == 1,
            ):
                actions.append(Action(kind="use_stadium"))

        # 特性（ability_manual）：场上宝可梦每回合按 DSL limit 发动（rules-manual 特性节）；
        # 限次强制 + 条件门（task 017：condition 不满足不枚举）+ 可行性门（池为空不枚举；
        # 门未覆盖的形式 DslError 不猜）
        for t in in_play:
            top = t.current
            doc = self._effect_doc(top.card)
            if doc is None:
                continue
            # 特性消除（task 029 监视塔，D-029-1）：ability_manual 枚举门
            if self._ability_suppressed(t):
                continue
            effect = next((e for e in doc.effects if e.trigger == "ability_manual"), None)
            if effect is None:
                continue
            # task 071 WP13：含指定原语的特性被场上定向消除（可达鸭 湿气 / ko_self）
            if self._ability_primitive_suppressed(effect):
                continue
            if effect.limit is None:
                raise DslError(f"{top.card.name} 特性未声明 limit（不猜；请在 DSL 补 limit）")
            if effect.limit == "once_per_turn" and top.iid in p.abilities_used_this_turn:
                continue
            if (
                effect.limit == "once_per_turn_shared"
                and top.card.name in p.shared_abilities_used_this_turn
            ):
                continue
            if not condition_met(effect.condition, self, player, t):
                continue
            if not ability_feasible(effect, self, player):
                continue
            actions.append(Action(kind="use_ability", iid=top.iid))

        actions.append(Action(kind="end_turn"))
        return actions

    # ── 推进 ─────────────────────────────────────────────

    def apply(self, player: int, action: Action) -> GameState:
        legal = self.legal_actions(player)
        if action not in legal:
            raise IllegalActionError(f"{action} 不在合法行动列表中")
        handler = getattr(self, f"_do_{action.kind}")
        handler(player, action)
        return self.state

    def _set_player(self, idx: int, p: PlayerState) -> None:
        players = list(self.state.players)
        players[idx] = p
        self.state = self.state.model_copy(update={"players": (players[0], players[1])})

    def _take_from_hand(self, p: PlayerState, iid: int) -> tuple[PlayerState, CardInstance]:
        card = next(c for c in p.hand if c.iid == iid)
        return p.model_copy(update={"hand": tuple(c for c in p.hand if c.iid != iid)}), card

    def _do_place_active(self, player: int, action: Action) -> None:
        """【规则出处·游戏准备】起手必须选择 1 只基础宝可梦放战斗场。"""
        p, card = self._take_from_hand(self.state.players[player], action.iid)  # type: ignore[arg-type]
        active = InPlayPokemon(stack=(card,))
        self._set_player(player, p.model_copy(update={
            "active": active,
            "entered_play_this_turn": p.entered_play_this_turn | {card.iid},
        }))
        self._emit("place_active", player, iid=card.iid, name=card.card.name)
        self.state = self.state.model_copy(update={"phase": "setup_bench"})

    def _queue_event_trigger(self, player: int, iid: int, event: str) -> None:
        """事件触发请求入队（task 026 WP3，pending_event_triggers；FIFO）。"""
        self.state = self.state.model_copy(update={
            "pending_event_triggers": self.state.pending_event_triggers
            + ((player, iid, event),),
        })

    def _queue_opponent_active_ko(self, taker_idx: int) -> None:
        """opponent_active_ko 事件触发入队（task 152c 波克基斯 奇迹之吻，D-152c-1）：
        拿取方场上（战斗场+备战区）声明 trigger_on_event/event=opponent_active_ko
        的宝可梦逐个入队；同名牌每玩家至多触发 1 次（原文「无论拥有这个特性的
        宝可梦有多少只，都不会叠加」）——发射侧按卡名去重（对齐 modify_damage
        同名来源卡去重先例，D-WP7-3③ 口径）。特性消除（监视塔，D-029-1）守卫在
        排水点实时判定（既有 _fire_trigger_on_event 口径）；同扫描内先离场的
        同名宝可梦按「离场即失效」排水语义跳过。
        """
        p = self.state.players[taker_idx]
        seen_names: set[str] = set()
        for mon in ([p.active] if p.active else []) + list(p.bench):
            doc = self._effect_doc(mon.current.card)
            if doc is None or not any(
                e.trigger == "trigger_on_event" and e.event == "opponent_active_ko"
                for e in doc.effects
            ):
                continue
            name = mon.current.card.name
            if name in seen_names:
                continue  # 同名牌不叠加：每只至多入队 1 次
            seen_names.add(name)
            self._queue_event_trigger(taker_idx, mon.current.iid, "opponent_active_ko")

    def _fire_trigger_on_event(
        self, player: int, source: CardInstance, holder: InPlayPokemon | None,
        event: str, attacker_iid: int | None = None,
        completion_hint: str = "ability",
    ) -> bool:
        """trigger_on_event 分发公共点（task 026 WP2/WP3/WP6）：检索来源卡文档中挂该事件的
        效果，condition 门控后自动发动（「可使用」的放弃选项不建模，D-WP2-3）；
        completion="ability" = 特性卡本体不弃置，完成后回主阶段。
        own_ko_by_attack（WP6）：来源已因昏厥进弃牌堆（holder=None，condition 以
        holder=None 求值）；completion="attack" 且发动前置 turn_after_promote=触发方——
        攻击方的回合已因攻击消耗，触发效果结算与换上完毕后回合权归被攻击方（D-WP6-6）。
        attacker_iid 穿透进 ctx.attacker_iid（opponent_attacker 选择器数据源）。
        opponent_active_ko（task 152c，D-152c-1）：完成形态由排水点上下文决定
        （completion_hint）——招式窗口内排水（含白板招式直结，攻击已消耗）=
        "attack"，换上后回合权归防守方（默认口径，不预置 turn_after_promote）；
        效果窗口排水（trainer/ability/stadium 完成路径）与检查阶段排水 =
        "ability"（换上后回效果方主阶段 / 检查拦截回本函数）。既有事件
        （own_evolve_from_hand 等）不受 hint 影响，维持原 "ability" 分支不变。
        同卡多个同事件效果 = DslError（不猜，需要时再扩展顺序分发）。
        返回是否实际发动（排水方据此决定继续排下一条还是交棒给被触发效果）。
        """
        doc = self._effect_doc(source.card)
        if doc is None:
            return False
        # 特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源的 trigger_on_event
        # 不分发（能量卡来源——喷射能量 own_attach_from_hand_to_bench——不受影响）
        if (
            source.card.supertype == Supertype.POKEMON
            and self._ability_suppressed_card(source.card)
        ):
            return False
        matched = [
            (i, e) for i, e in enumerate(doc.effects)
            if e.trigger == "trigger_on_event" and e.event == event
        ]
        if len(matched) > 1:
            raise DslError(
                f"{source.card.name}: 一张卡多个同事件 trigger_on_event 效果"
                f"（event={event}；需要时再扩展顺序分发）"
            )
        if not matched:
            return False
        effect_index, effect = matched[0]
        from battlefrontier.dsl.chooser import condition_met

        if not condition_met(effect.condition, self, player, holder):
            return False
        self._emit("trigger_on_event", player, iid=source.iid,
                   name=source.card.name, event=event)
        if event == "own_ko_by_attack":
            # 触发方的换上完成后回合权归被攻击方（=触发方自己；攻击方回合已消耗）
            self.state = self.state.model_copy(update={
                "turn_after_promote": player,
            })
            self._run_or_suspend(player, source, effect_index, start=0,
                                 completion="attack", attacker_iid=attacker_iid)
        elif event == "opponent_active_ko":
            # task 152c（D-152c-1）：完成形态 = 排水点上下文（completion_hint）
            self._run_or_suspend(player, source, effect_index, start=0,
                                 completion=completion_hint)
        else:
            self._run_or_suspend(player, source, effect_index, start=0,
                                 completion="ability")
        return True

    def _drain_event_triggers(self, completion_hint: str = "ability") -> bool:
        """事件触发队列共享排水（task 026 WP3/WP6）：先排 pending_event_triggers
        （own_evolve_from_hand 等），再排 pending_ko_triggers（own_ko_by_attack）。
        来源已不在场上时——own_ko_by_attack 从该玩家弃牌堆按 iid 找回来源（昏厥离场
        后仍可发动，holder=None）；其余事件离场即失效，跳过排下一条。
        completion_hint（task 152c）：仅作用于 opponent_active_ko 的完成形态
        （排水点上下文决定，见 _fire_trigger_on_event）；既有事件不受影响。
        返回是否实际发动了某条（发动则交棒给被触发效果的执行/挂起）。
        """
        while self.state.pending_event_triggers:
            tp, tiid, tevent = self.state.pending_event_triggers[0]
            self.state = self.state.model_copy(update={
                "pending_event_triggers": self.state.pending_event_triggers[1:],
            })
            try:
                _, _, holder = self._find_in_play(self.state.players[tp], tiid)
                source = holder.current
            except IllegalActionError:
                # task 027（D-WP8-3 归正）：来源可为该玩家场上宝可梦的附着能量
                # （喷射能量经效果附着 own_hand 来源入队）——按 iid 在全场附着
                # 能量中找回；附着对象离场（能量随之进弃牌区）→ 离场即失效，跳过
                source = None
                holder = None
                p = self.state.players[tp]
                mons = ([p.active] if p.active else []) + list(p.bench)
                for m in mons:
                    hit = next((x for x in m.attached_energy if x.iid == tiid), None)
                    if hit is not None:
                        source, holder = hit, m
                        break
                if source is None:
                    # task 069 WP4（力之沙漏 own_turn_end）：来源可为场上宝可梦的
                    # 附着道具——按 iid 找回；道具消除（task 029 阻碍之塔，
                    # D-029-2）生效时被消除的道具效果不分发（求值点实时判定）
                    for m in mons:
                        if m.attached_tool is not None and m.attached_tool.iid == tiid:
                            if not self._tool_suppressed(m):
                                source, holder = m.attached_tool, m
                            break
                if source is None:
                    continue  # 来源已不在场上（或被消除）：离场即失效，跳过
            if self._fire_trigger_on_event(tp, source, holder, tevent,
                                           completion_hint=completion_hint):
                return True
        while self.state.pending_ko_triggers:
            tp, tiid, tattacker = self.state.pending_ko_triggers[0]
            self.state = self.state.model_copy(update={
                "pending_ko_triggers": self.state.pending_ko_triggers[1:],
            })
            holder: InPlayPokemon | None = None
            try:
                _, _, holder = self._find_in_play(self.state.players[tp], tiid)
                source = holder.current
            except IllegalActionError:
                # 昏厥离场：从弃牌堆按 iid 找回来源卡（整叠进弃牌堆，必然在）
                source = next(
                    (c for c in self.state.players[tp].discard if c.iid == tiid),
                    None,
                )
                if source is None:
                    continue
            if self._fire_trigger_on_event(tp, source, holder,
                                           "own_ko_by_attack",
                                           attacker_iid=tattacker):
                return True
        return False

    def _do_place_bench(self, player: int, action: Action) -> None:
        """【规则出处·游戏准备】备战区可放任意只基础宝可梦（≤5）。

        trigger_on_event 分发（task 026 WP2）：仅当进入时 phase=="main"（自己的回合
        从手牌使出放于备战区）；setup 阶段的放置不触发，DSL search_deck
        destination=bench 不经本行动（天然不触发）。
        """
        entered_phase = self.state.phase
        p, card = self._take_from_hand(self.state.players[player], action.iid)  # type: ignore[arg-type]
        self._set_player(player, p.model_copy(update={
            "bench": p.bench + (InPlayPokemon(stack=(card,)),),
            "entered_play_this_turn": p.entered_play_this_turn | {card.iid},
        }))
        self._emit("place_bench", player, iid=card.iid, name=card.card.name)
        if entered_phase != "main":
            return
        placed = self.state.players[player].bench[-1]  # 刚放置的宝可梦（bench 末尾）
        self._fire_trigger_on_event(player, placed.current, placed,
                                    "own_play_from_hand_to_bench")

    def _do_confirm_setup(self, player: int, action: Action) -> None:
        if player == 0:
            self.state = self.state.model_copy(update={"phase": "setup_active", "current_player": 1})
        else:
            # 双方战斗场放置完成 → 设置奖赏卡 6 张（rules-reference §1 已核顺序）→ 翻开开局
            for idx in range(2):
                p = self.state.players[idx]
                self._set_player(idx, p.model_copy(update={
                    "prizes": p.deck[:6],
                    "deck": p.deck[6:],
                }))
            self._emit("set_prizes", None)
            self._begin_turn(self.state.first_player, first_turn=True)

    # ── 主阶段行动（规则书「回合的进行」）────────────────────

    def _find_in_play(self, p: PlayerState, top_iid: int) -> tuple[str, int, InPlayPokemon]:
        """按栈顶 iid 定位场上宝可梦：返回 (位置, bench 下标, 对象)。"""
        if p.active and p.active.current.iid == top_iid:
            return "active", -1, p.active
        for i, b in enumerate(p.bench):
            if b.current.iid == top_iid:
                return "bench", i, b
        raise IllegalActionError(f"场上不存在栈顶 iid={top_iid} 的宝可梦")

    def _replace_in_play(self, p: PlayerState, slot: str, idx: int, new: InPlayPokemon) -> PlayerState:
        if slot == "active":
            return p.model_copy(update={"active": new})
        bench = list(p.bench)
        bench[idx] = new
        return p.model_copy(update={"bench": tuple(bench)})

    def _do_evolve(self, player: int, action: Action) -> None:
        """【规则书·进化】手牌进化卡覆盖到对应宝可梦上，特殊状态恢复，伤害保留。

        trigger_on_event 分发（task 026 WP3，own_evolve_from_hand）：本行动直发
        （不入队）；DSL evolve 原语路径按用户裁决（2026-09-07）分流——zone="hand"
        （神奇糖果跳阶）经 _apply_evolution 入队 pending_event_triggers 效果完成后
        排水，zone="deck"（招式学习器「进化」）不触发；setup 阶段无进化行动，
        天然不触发。
        """
        p, card = self._take_from_hand(self.state.players[player], action.iid)  # type: ignore[arg-type]
        slot, idx, target = self._find_in_play(p, action.target_iid)  # type: ignore[arg-type]
        evolved = target.model_copy(update={
            "stack": target.stack + (card,),
            "conditions": frozenset(),
            # 撤退锁随进化解除（task 026 WP6，D-WP6-6）
            "retreat_lock": False,
            # 麻痹施加标记随状态恢复清除（task 026 WP7，D-WP7-2）
            "paralyzed_mark": None,
        })
        p = self._replace_in_play(p, slot, idx, evolved)
        self._set_player(player, p.model_copy(update={
            "evolved_this_turn": p.evolved_this_turn | {card.iid},
        }))
        self._emit("evolve", player, iid=card.iid, name=card.card.name, onto=target.current.card.name)
        _, _, holder = self._find_in_play(self.state.players[player], card.iid)
        self._fire_trigger_on_event(player, card, holder, "own_evolve_from_hand")

    def _do_attach_energy(self, player: int, action: Action) -> None:
        """【规则书·能量】每回合限 1 张，从手牌附着到场上宝可梦。

        trigger_on_event 分发（task 026 WP8，D-WP8-3；task 027 归正）：「从手牌
        附着」= 手动附着行动（本行动）与效果附着（attach_energy 原语 own_hand
        来源）同口径，目标为备战区时分发 own_attach_from_hand_to_bench（喷射能量：
        该宝可梦与战斗宝可梦互换）；附着到战斗场不触发；discard/deck 来源的
        效果附着不经「从手牌」路径，不触发。手动路径直发（行动层），原语路径
        入队 pending_event_triggers 效果完成后排水。
        """
        p, card = self._take_from_hand(self.state.players[player], action.iid)  # type: ignore[arg-type]
        slot, idx, target = self._find_in_play(p, action.target_iid)  # type: ignore[arg-type]
        attached = target.model_copy(update={
            "attached_energy": target.attached_energy + (card,),
        })
        p = self._replace_in_play(p, slot, idx, attached)
        self._set_player(player, p.model_copy(update={"energy_attached_this_turn": True}))
        self._emit("attach_energy", player, iid=card.iid, target=target.current.card.name)
        if slot == "bench":
            self._fire_trigger_on_event(
                player, card, attached, "own_attach_from_hand_to_bench"
            )

    def _do_attach_tool(self, player: int, action: Action) -> None:
        """【rules-manual §5】宝可梦道具从手牌放到场上宝可梦身上（每只限 1 个）。"""
        p, card = self._take_from_hand(self.state.players[player], action.iid)  # type: ignore[arg-type]
        slot, idx, target = self._find_in_play(p, action.target_iid)  # type: ignore[arg-type]
        p = self._replace_in_play(p, slot, idx, target.model_copy(update={
            "attached_tool": card,
        }))
        self._set_player(player, p)
        self._emit("attach_tool", player, iid=card.iid, name=card.card.name,
                   target=target.current.card.name)

    def _do_play_stadium(self, player: int, action: Action) -> None:
        """【rules-manual §5】竞技场：手牌打出放公共场地；旧场进其放置方
        （stadium_owner）弃牌区；每回合限 1 张、同名不可打出（枚举层已拦截）。
        打出后若存在超有效 HP 宝可梦（task 029 阻碍之塔 suppress_tool 致 modify_hp
        加成失效）→ check_knockouts 判昏厥，换上完成后回出牌方主阶段。"""
        p, card = self._take_from_hand(self.state.players[player], action.iid)  # type: ignore[arg-type]
        old, old_owner = self.state.stadium, self.state.stadium_owner
        self._set_player(player, p.model_copy(update={"stadium_played_this_turn": True}))
        self.state = self.state.model_copy(update={
            "stadium": card, "stadium_owner": player,
        })
        if old is not None and old_owner is not None:
            owner = self.state.players[old_owner]
            self._set_player(old_owner, owner.model_copy(update={
                "discard": owner.discard + (old,),
            }))
        self._emit("play_stadium", player, iid=card.iid, name=card.card.name,
                   replaced=old.card.name if old else None)
        # 道具消除（task 029 阻碍之塔，D-029-2）：suppress_tool 生效致 modify_hp
        # 加成失效——按新有效 HP 判昏厥（动态求值天然无追溯，走 check_knockouts）；
        # 战斗场昏厥换上完成后回出牌方主阶段（D-WP2-4 口径：打出竞技场不消耗回合）
        if any(
            m.damage >= self._effective_hp(m, i)
            for i in (0, 1)
            for m in ([self.state.players[i].active]
                      if self.state.players[i].active else [])
            + list(self.state.players[i].bench)
        ):
            self.state = self.state.model_copy(update={
                "resume_after_promotes": (player, "main"),
            })
            self.check_knockouts()
            if self.state.phase in ("promote", "game_over"):
                return
            # 仅备战昏厥（无换上）：恢复标记，继续主阶段
            self.state = self.state.model_copy(update={"resume_after_promotes": None})
        # 备战区失效缩减（task 026 WP6 零之大空洞，D-WP6-2）：旧竞技场离场后超容方
        # 逐只自选弃置，双方同缩由旧场持有者先执行；缩减完成后回出牌方主阶段
        self._check_bench_shrink(first=old_owner, resume=(player, "main"))

    def _do_use_stadium(self, player: int, action: Action) -> None:
        """stadium_grant 行动（task 017）：以当前玩家为 ctx 跑竞技场 DSL 效果块，
        可挂起（chooser）；完成后标记本回合已用。"""
        stadium = self.state.stadium
        assert stadium is not None  # legal_actions 已保证
        p = self.state.players[player]
        self._set_player(player, p.model_copy(update={"stadium_used_this_turn": True}))
        self._emit("use_stadium", player, name=stadium.card.name)
        doc = self._effect_doc(stadium.card)
        assert doc is not None  # legal_actions 已保证竞技场有 DSL 文档
        effect_index = next(
            i for i, e in enumerate(doc.effects) if e.trigger == "stadium_grant"
        )
        self._run_or_suspend(player, stadium, effect_index, start=0,
                             completion="stadium")

    def _discard_turn_end_tools(self, player: int) -> None:
        """回合结束弃置：DSL grant_attack args.discard_at_turn_end 声明的道具
        （招式学习器 进化原文：「将在自己的回合结束时被放于弃牌区」）。
        自弃文本 = 宝可梦道具的效果 → 被 suppress_tool（阻碍之塔）消除时不弃
        （D-033-2：TPCi Rules Team 2024-07-25）。"""
        p = self.state.players[player]

        def strip(mon: InPlayPokemon) -> tuple[InPlayPokemon, CardInstance | None]:
            tool = mon.attached_tool
            if tool is None:
                return mon, None
            doc = self._effect_doc(tool.card)
            flagged = doc is not None and any(
                node.action == "grant_attack" and node.args.get("discard_at_turn_end")
                for e in doc.effects for node in e.actions
            )
            if flagged and not self._tool_suppressed(mon):
                return mon.model_copy(update={"attached_tool": None}), tool
            return mon, None

        discarded: list[CardInstance] = []
        new_active, t = (strip(p.active) if p.active else (None, None))
        if t:
            discarded.append(t)
        new_bench = []
        for m in p.bench:
            m2, t = strip(m)
            new_bench.append(m2)
            if t:
                discarded.append(t)
        if discarded:
            self._set_player(player, p.model_copy(update={
                "active": new_active, "bench": tuple(new_bench),
                "discard": p.discard + tuple(discarded),
            }))
            for c in discarded:
                self._emit("discard_tool", player, iid=c.iid, name=c.card.name)

    def _on_turn_end(self, player: int) -> None:
        """回合结束统一收尾（所有回合结束路径必经）：道具回合末弃置（task 015）
        + 跨回合 KO 标记清除（task 017 化危为吉「上一个对手的回合」语义：
        标记只保留到自己回合结束）+ 回合级奖赏加成标记清除（task 026 WP5 白蕾雅，
        D-WP5-2 turn scoped）+ 撤退锁解除（task 026 WP6 穷追不舍「下个对手的回合」，
        D-WP6-6：被锁目标自己的回合结束解除）+ 物品锁解除（task 029 痒痒花粉
        「在下一个对手的回合」，D-029-3：被锁方自己回合结束解除）+ 回合级伤害修正
        标记与精确口径昏厥标记清除（task 026 WP7，D-WP7-3/D-WP7-7）。"""
        self._discard_turn_end_tools(player)
        p = self.state.players[player]
        if any(m.retreat_lock for m in ([p.active] if p.active else []) + list(p.bench)):
            def _unlock(mon: InPlayPokemon) -> InPlayPokemon:
                return mon.model_copy(update={"retreat_lock": False}) if mon.retreat_lock else mon

            p = p.model_copy(update={
                "active": _unlock(p.active) if p.active else None,
                "bench": tuple(_unlock(m) for m in p.bench),
            })
            self._set_player(player, p)
        update: dict[str, object] = {}
        if p.own_ko_during_opponent_turn:
            update["own_ko_during_opponent_turn"] = False
        if p.extra_prize_tera_ko:
            update["extra_prize_tera_ko"] = False
        if p.extra_prize_attack_ko:
            update["extra_prize_attack_ko"] = False
        # task 026 WP7：回合级伤害修正标记（D-WP7-3 空手道王的修炼）与精确口径
        # 昏厥标记（D-WP7-7 古玉鱼）同样在持有者回合结束清除
        if p.turn_damage_mods:
            update["turn_damage_mods"] = ()
        if p.own_ko_by_attack_during_opponent_turn:
            update["own_ko_by_attack_during_opponent_turn"] = False
        if p.item_lock_mark is not None:
            # 物品锁（task 029 含羞苞 痒痒花粉，D-029-3）：被锁方自己回合结束解除
            # （施加方回合结束只动施加方状态，不会误清对侧新锁）
            update["item_lock_mark"] = None
        if update:
            self._set_player(player, p.model_copy(update=update))
        # 时效减伤（task 138 太乐巴戈斯ex 皇冠蛋白石，D-138-3）窗口关闭：
        # 回合结束方 != 施加方 且 turn 命中失效戳 → 清除对侧（持有者侧）场上
        # 标记——「下一个对手的回合」随该回合结束而终结（(player, turn) 对唯一，
        # 不会误清未来窗口；施加方自己回合结束不触本分支）。跨侧清除对齐
        # 旧竞技场进其放置方弃牌区先例（task 017）
        other = self.state.players[1 - player]
        if any(
            m.attack_shield is not None
            for m in ([other.active] if other.active else []) + list(other.bench)
        ):
            def _expire_shield(mon: InPlayPokemon) -> InPlayPokemon:
                sh = mon.attack_shield
                if (
                    sh is not None
                    and sh[2] == self.state.turn
                    and sh[1] != player
                ):
                    return mon.model_copy(update={"attack_shield": None})
                return mon

            self._set_player(1 - player, other.model_copy(update={
                "active": _expire_shield(other.active) if other.active else None,
                "bench": tuple(_expire_shield(m) for m in other.bench),
            }))
        # 出伤减益（task 171 魔法魅惑）：标记在受影响的对手宝可梦上，窗口 =
        # 施加方的「下一个对手的回合」。该对手回合结束时清除其场上到期标记。
        holder = self.state.players[player]
        if any(
            m.dealt_attack_mod is not None
            for m in ([holder.active] if holder.active else []) + list(holder.bench)
        ):
            def _expire_dealt(mon: InPlayPokemon) -> InPlayPokemon:
                mark = mon.dealt_attack_mod
                if (
                    mark is not None
                    and mark[2] == self.state.turn
                    and mark[1] != player
                ):
                    return mon.model_copy(update={"dealt_attack_mod": None})
                return mon

            self._set_player(player, holder.model_copy(update={
                "active": _expire_dealt(holder.active) if holder.active else None,
                "bench": tuple(_expire_dealt(m) for m in holder.bench),
            }))
        # task 120：回合末盘面快照（只动事件发射层；检查阶段前，回放可读性）。
        # _on_turn_end 会被回合结束路径 + 检查入口补调重复经过（同回合同玩家），
        # 以下「末位事件去重」保证每回合每人只发一条。
        if not (self.events and self.events[-1].kind == "board_snapshot"
                and self.events[-1].turn == self.state.turn
                and self.events[-1].player == player):
            self._emit("board_snapshot", player=player, **self._board_snapshot())

    def _mon_snapshot(self, mon: InPlayPokemon, player: int) -> str:
        hp_max = self._effective_hp(mon, player)
        hp = hp_max - mon.damage
        return (f"{mon.current.card.name} HP{hp}/{hp_max}"
                f" 能{len(mon.attached_energy)}")

    def _board_snapshot(self) -> dict[str, object]:
        """双方盘面紧凑快照：战斗场/备战/手牌/牌库/奖赏（回放渲染用）。"""
        out: dict[str, object] = {}
        for i, p in enumerate(self.state.players):
            out[f"p{i}"] = {
                "active": self._mon_snapshot(p.active, i) if p.active else None,
                "bench": [self._mon_snapshot(m, i) for m in p.bench],
                "hand": len(p.hand),
                "deck": len(p.deck),
                "prizes": len(p.prizes),
            }
        return out

    # ── 宝可梦检查（task 026 WP7，D-WP7-1/2；rules-manual §7.2）──────────────

    # 检查阶段状态结算固定序（D-WP7-1）：毒→灼→眠→麻；混乱不在本阶段结算
    # （攻击时掷币，D1 决议 task 013）
    _CHECK_STATUS_ORDER = (
        SpecialCondition.POISONED, SpecialCondition.BURNED,
        SpecialCondition.ASLEEP, SpecialCondition.PARALYZED,
    )

    def _start_pokemon_check(self, ended_player: int) -> None:
        """宝可梦检查（task 026 WP7，D-WP7-1；rules-manual §7.2）：所有回合结束路径
        统一接入（end_turn / 攻击结算完毕 / 攻击致昏厥换上后）。

        同步结算（无选择）：回合持有者方先、双方场上宝可梦各按固定序——毒 +10；
        灼 +20 后持有者掷币，正面恢复反面保持；眠掷币正面恢复反面保持；麻按施加
        标记恢复（D-WP7-2：持有者回合结束且非施加当回合才恢复）。随后先入队回合
        结束方场上附着道具声明的 own_turn_end 触发（task 069 WP4 力之沙漏，
        D-069-1），再分发现场 pokemon_check 事件触发（雪妖女 冻结帷幕；离场即
        失效由排水点语义保证），全部处理结束后统一 check_knockouts + 奖赏 +
        换上（§7.2 末注），再开下一回合。
        """
        # 回合结束统一收尾（task 026 WP7 复核 M1）：攻击致昏厥→换上路径不经
        # _on_turn_end——检查入口统一补调（retreat_lock / extra_prize_tera_ko /
        # own_ko_during_opponent_turn / discard_at_turn_end 道具自弃四项防陈旧
        # 泄漏）；end_turn / 攻击完成路径已调过一次，四处职责幂等，重复调用无害
        self._on_turn_end(ended_player)
        nxt = 1 - ended_player
        self.state = self.state.model_copy(update={
            "phase": "pokemon_check", "pokemon_check_next": nxt,
        })
        self._emit("pokemon_check", None, next_player=nxt)
        for owner in (ended_player, nxt):  # 回合持有者方先
            self._settle_conditions(owner, holder_turn_ended=owner == ended_player)
        # own_turn_end 事件触发入队（task 069 WP4 力之沙漏，D-069-1 时点口径：
        # 检查阶段内、状态结算之后）：仅回合结束方场上宝可梦的附着道具声明该事件
        # 才入队（先于下方 pokemon_check 入队，同帧 FIFO）；离场即失效与道具消除
        # （阻碍之塔）守卫在排水点（_drain_event_triggers）实时判定
        pl = self.state.players[ended_player]
        for mon in ([pl.active] if pl.active else []) + list(pl.bench):
            tool = mon.attached_tool
            if tool is None:
                continue
            tdoc = self._effect_doc(tool.card)
            if tdoc is not None and any(
                e.trigger == "trigger_on_event" and e.event == "own_turn_end"
                for e in tdoc.effects
            ):
                self._queue_event_trigger(ended_player, tool.iid, "own_turn_end")
        # pokemon_check 事件触发入队（双方场上声明该事件的宝可梦；FIFO 排水）
        for owner in (ended_player, nxt):
            pl = self.state.players[owner]
            for mon in ([pl.active] if pl.active else []) + list(pl.bench):
                doc = self._effect_doc(mon.current.card)
                if doc is not None and any(
                    e.trigger == "trigger_on_event" and e.event == "pokemon_check"
                    for e in doc.effects
                ):
                    self._queue_event_trigger(owner, mon.current.iid, "pokemon_check")
        self._advance_pokemon_check()

    def _settle_conditions(self, owner: int, *, holder_turn_ended: bool) -> None:
        """单方场上宝可梦的检查阶段状态结算（毒→灼→眠→麻固定序；逐只发 check_status）。"""
        p = self.state.players[owner]
        positions = ([("active", -1)] if p.active else []) + [
            ("bench", i) for i in range(len(p.bench))
        ]
        for slot, idx in positions:
            for status in self._CHECK_STATUS_ORDER:
                p = self.state.players[owner]
                mon = p.active if slot == "active" else p.bench[idx]
                if status not in mon.conditions:
                    continue
                name = mon.current.card.name
                if status == SpecialCondition.POISONED:
                    # 中毒：放 1 个伤害指示物（不自动恢复，rules-manual §7.2）
                    mon = mon.model_copy(update={"damage": mon.damage + 10})
                    self._set_player(owner, self._replace_in_play(p, slot, idx, mon))
                    self._emit("check_status", owner, name=name,
                               status="poisoned", damage=10)
                elif status == SpecialCondition.BURNED:
                    # 灼伤：放 2 个指示物后掷币，正面恢复反面保持（§7.2）
                    heads = self.rng.flip_coin()
                    update: dict[str, object] = {"damage": mon.damage + 20}
                    if heads:
                        update["conditions"] = mon.conditions - {status}
                    mon = mon.model_copy(update=update)
                    self._set_player(owner, self._replace_in_play(p, slot, idx, mon))
                    self._emit("check_status", owner, name=name, status="burned",
                               damage=20, flip="heads" if heads else "tails",
                               recovered=heads)
                elif status == SpecialCondition.ASLEEP:
                    # 睡眠：掷币正面恢复反面保持（§7.2；不放伤害指示物）
                    heads = self.rng.flip_coin()
                    if heads:
                        mon = mon.model_copy(update={
                            "conditions": mon.conditions - {status},
                        })
                        self._set_player(owner, self._replace_in_play(p, slot, idx, mon))
                    self._emit("check_status", owner, name=name, status="asleep",
                               flip="heads" if heads else "tails", recovered=heads)
                else:
                    # 麻痹：持有者回合结束且非施加当回合才恢复（D-WP7-2 施加标记）；
                    # 无标记（直接构造入场等）= 持有者回合结束即恢复
                    recover = holder_turn_ended and (
                        mon.paralyzed_mark is None
                        or mon.paralyzed_mark != (self.state.turn, owner)
                    )
                    if recover:
                        mon = mon.model_copy(update={
                            "conditions": mon.conditions - {status},
                            "paralyzed_mark": None,
                        })
                        self._set_player(owner, self._replace_in_play(p, slot, idx, mon))
                    self._emit("check_status", owner, name=name,
                               status="paralyzed", recovered=recover)

    def _advance_pokemon_check(self) -> None:
        """检查推进（D-WP7-1）：事件触发排水（挂起时交棒——恢复后经
        _run_or_suspend 完成路径的检查拦截回本函数）→ 统一 check_knockouts +
        奖赏（§7.2 末注）→ 战斗场昏厥换上（预置 turn_after_promote=检查后回合方）
        → 失效缩减复查 → 开下一回合。"""
        if self.state.phase == "game_over":
            return
        if self._drain_event_triggers():
            return  # 交棒被触发效果；其完成路径回本函数继续推进
        self.check_knockouts()
        if self.state.phase == "game_over":
            return
        nxt = self.state.pokemon_check_next
        assert nxt is not None  # 仅检查进行中进入本函数
        if self.state.phase == "choice":
            # 防卫（task 026 WP7 复核 m2）：check_knockouts 内排水昏厥触发器
            # （own_ko_by_attack）可能挂起选择——不得穿透到 _begin_turn；
            # 恢复后经 _run_or_suspend 完成路径的检查拦截回本函数
            return
        if self.state.phase == "promote":
            # 战斗场昏厥换上完成后进检查后回合（换上路径 _proceed_after_turn_end
            # 读 pokemon_check_next 直接开回合，不重入检查）
            self.state = self.state.model_copy(update={"turn_after_promote": nxt})
            return
        # 失效缩减复查（承接原攻击完成路径的 D-WP6-2 触点：检查内触发的离场
        # 效果同样可能造成超容；缩减完成后经 _proceed_after_turn_end 开回合）
        if self._check_bench_shrink(first=None, resume=(nxt, "begin_turn")):
            return
        self.state = self.state.model_copy(update={"pokemon_check_next": None})
        self._begin_turn(nxt)

    def _proceed_after_turn_end(self, next_player: int) -> None:
        """回合权交接统一出口（task 026 WP7）：换上/缩减完成后的回合推进——
        检查进行中（pokemon_check_next 非 None = 检查收尾的换上/缩减路径）直接
        开检查后回合（防重入）；否则插入宝可梦检查（D-WP7-1：所有回合结束路径
        必经）。next_player = 常规回合权归属（=检查后开回合方，ended=1−该值）。"""
        pending = self.state.pokemon_check_next
        if pending is not None:
            self.state = self.state.model_copy(update={"pokemon_check_next": None})
            self._begin_turn(pending)
            return
        self._start_pokemon_check(1 - next_player)

    def _do_retreat(self, player: int, action: Action) -> None:
        """【规则书·撤退】弃撤退费用数量的能量，与备战区对换，撤退方特殊状态恢复。
        有效撤退费含常驻修正（task 026 WP4，_effective_retreat_cost 读 DSL 声明）。"""
        p = self.state.players[player]
        active = p.active
        cost = self._effective_retreat_cost(active, player)
        discarded = active.attached_energy[:cost]
        retreated = active.model_copy(update={
            "attached_energy": active.attached_energy[cost:],
            "conditions": frozenset(),
            # 攻击冷却锁随撤退清除（task 026 WP4 裁决 2，同特殊状态恢复口径）
            "attack_locks": (),
            "attack_lock_turn": None,
            "attack_lock_all": False,
            # 麻痹施加标记随状态恢复清除（task 026 WP7，D-WP7-2）
            "paralyzed_mark": None,
        })
        new_active = p.bench[action.bench_index]  # type: ignore[index]
        bench = list(p.bench)
        bench[action.bench_index] = retreated  # type: ignore[index]
        self._set_player(player, p.model_copy(update={
            "active": new_active,
            "bench": tuple(bench),
            "discard": p.discard + discarded,
            "retreated_this_turn": True,
        }))
        self._emit("retreat", player, out=retreated.current.card.name,
                   into=new_active.current.card.name, paid=cost)

    def _do_attack(self, player: int, action: Action) -> None:
        """【rules-manual §6】按 attack_index 选招式；攻击后回合结束。昏厥统一走 check_knockouts。

        招式有 on_attack DSL 绑定时（task 012）：伤害与附加效果全部由 DSL 结算
        （damage 原语负责伤害与目标，AttackDef.damage 不重复结算），可挂起（chooser），
        完成且无昏厥分支时推进对手回合（completion="attack"）。
        回合结束统一进宝可梦检查（task 026 WP7，D-WP7-1：_start_pokemon_check），
        检查完毕才开下一回合。
        """
        s = self.state
        atk = s.players[player].active
        # 授予招式（task 016）：attack_index 越过自身招式数时取 attached_tool 的招式，
        # DSL 文档与效果源均为道具卡（如招式学习器 进化的「进化」）
        own_attacks = atk.current.card.attacks
        tool = atk.attached_tool
        if action.attack_index < len(own_attacks):
            attack = own_attacks[action.attack_index]
            doc = self._effect_doc(atk.current.card)
            source = atk.current
        else:
            assert tool is not None  # legal_actions 已保证索引合法
            # 道具消除（task 029 阻碍之塔，D-029-2）：授予招式执行落点双保险
            # （正常路径已被枚举门拦截，此处拦截 apply 之外的直接驱动）
            if self._tool_suppressed(atk):
                raise IllegalActionError("suppress_tool：授予招式随道具效果消除")
            attack = self._tool_attacks(tool)[action.attack_index - len(own_attacks)]
            doc = self._effect_doc(tool.card)
            source = tool
        # 混乱（D1 决议，rules-reference 附录 A）：战斗宝可梦决定使用招式时掷 1 次硬币——
        # 正面招式正常发动（混乱不解除）；反面招式完全失败 + 自身 3 个伤害指示物。
        if SpecialCondition.CONFUSED in atk.conditions:
            heads = self.rng.flip_coin()
            self._emit("confusion_check", player, name=atk.current.card.name,
                       attack=attack.name, result="heads" if heads else "tails")
            if not heads:
                p = self.state.players[player]
                hurt = atk.model_copy(update={"damage": atk.damage + 30})
                self._set_player(player, self._replace_in_play(p, "active", -1, hurt))
                self._emit("confusion_self_damage", player,
                           name=atk.current.card.name, damage=30)
                self.check_knockouts()
                if self.state.phase == "game_over":
                    return
                if self.state.phase == "promote":
                    # 自我昏厥：攻击方换上后回合权给对手（攻击已消耗）
                    self.state = self.state.model_copy(update={
                        "turn_after_promote": 1 - player,
                    })
                    return
                self._on_turn_end(player)
                self._start_pokemon_check(player)
                return
            # 正面：继续正常结算（混乱不解除）
        effect_index = next(
            (i for i, e in enumerate(doc.effects)
             if e.trigger == "on_attack" and e.attack == attack.name),
            None,
        ) if doc else None
        if effect_index is not None:
            effect = doc.effects[effect_index]
            # 招式使用门执行双保险（task 138，D-138-1）：正常路径已被枚举门拦截，
            # 此处拦截 apply 之外的直接驱动（对齐 suppress_tool 授予招式口径）
            if effect.usage_gate is not None and self._usage_gate_banned(
                player, effect.usage_gate, attack.name
            ):
                raise IllegalActionError(
                    f"usage_gate {effect.usage_gate}：该招式此时不可使用"
                )
            # on_attack 效果级 condition（task 026 WP1，赫普的古月鸟「则这个招式失败」）：
            # 条件不满足 → 招式失败，不结算伤害/效果，回合照常结束（攻击已消耗）
            if effect.condition is not None:
                from battlefrontier.dsl.chooser import condition_met

                if not condition_met(effect.condition, self, player, atk):
                    self._emit("attack", player, name=atk.current.card.name,
                               attack=attack.name, failed=True,
                               condition=effect.condition)
                    self._on_turn_end(player)
                    self._start_pokemon_check(player)
                    return
            self._record_attack_used(player, attack.name)
            self._emit("attack", player, name=atk.current.card.name, attack=attack.name)
            self._run_or_suspend(
                player, source, effect_index, start=0, completion="attack",
                copy_chain=((atk.current.iid, attack.name),),
            )
            return
        defender = 1 - player
        d = s.players[defender]
        dmg = _attack_damage(attack, atk.current.card, d.active,
                             weakness=self._effective_weakness(player, d.active),
                             damage_mod=self._effective_damage_modifier(
                                 atk, player,
                                 target_rule_box=d.active.current.card.rule_box,
                                 defender=d.active))
        # 时效减伤（task 138 太乐巴戈斯ex 皇冠蛋白石全额归零，D-138-3；
        # task 152a 盖诺赛克特ex 防卫充能部分减伤泛化，D-152a-1）：命中 →
        # 伤害 −减伤量（全额防御哨兵 = 归零；满 HP 截顶/昏厥路径对 0 伤害
        # 自然 no-op；招式伤害瞬时记录仅 final>0 置位）
        dmg = max(0, dmg - self._dealt_attack_reduction(atk))
        dmg = max(0, dmg - self._attack_damage_reduction(d.active, atk))
        # 满 HP 免昏厥截顶（task 069 WP2 皮卡丘ex 顽强之心，prevent_ko）
        dmg = self._survival_cap(defender, d.active, dmg)
        target = d.active.model_copy(update={"damage": d.active.damage + dmg})
        self._set_player(defender, d.model_copy(update={"active": target}))
        self._record_attack_used(player, attack.name)
        self._emit("attack", player, name=atk.current.card.name, attack=attack.name,
                   damage=dmg, target=target.current.card.name)
        # 白蕾雅奖赏加成（task 026 WP5，D-WP5-2）：招式伤害落点对手战斗场 → 置瞬时记录，
        # check_knockouts → _knockout_one 的 take_prize 触点读取（仅 final>0 才算
        # 「招式的伤害导致」）；效果/指示物路径永不置位
        if dmg > 0:
            self._attack_damage_active = (player, atk.current.card.is_tera, atk.current.iid)
        self.check_knockouts()
        if self.state.phase in ("game_over", "promote", "choice"):
            # 游戏已结束 / 等待换上 / 昏厥触发器挂起选择（own_ko_by_attack，task 026 WP6
            # ——挂起的选择属于被触发效果，其恢复路径自行收尾，本层不推进回合）
            return
        self._on_turn_end(player)
        self._start_pokemon_check(player)

    def _effective_hp(self, mon: InPlayPokemon, player: int) -> int:
        """最大 HP 含常驻修正（rules-manual §8 昏厥判定的 HP 基准）。

        引擎对卡牌内容零硬编码：修正值读 DSL 文档 passive_static 的
        modify_hp 声明（condition 如 holder_is_basic 在求值点判定）——
        ① 持有者道具（道具消除 task 029 阻碍之塔 D-029-2：suppress_tool 在场时
        道具修正失效，_tool_suppressed 统一守卫）；
        ② 场上竞技场（task 139 重力山：args.target_filters 场上维度过滤 +
        args.amount 负修正——「所有【2阶进化】宝可梦的最大HP各-30」；
        有效 HP 动态求值，场被顶/被弃即恢复；伤害 ≥ 新有效 HP 的昏厥由
        _do_play_stadium 打出后检查触点承接，同 D-029-2 口径）。
        """
        hp = mon.current.card.hp or 0
        tool = mon.attached_tool
        if tool is not None and not self._tool_suppressed(mon):
            doc = self._effect_doc(tool.card)
            if doc is not None:
                from battlefrontier.dsl.chooser import condition_met

                for effect in doc.effects:
                    if effect.trigger != "passive_static":
                        continue
                    # 仅对含 modify_hp 声明的效果求 condition（task 026 WP4：紧急
                    # 滑板同卡 holder_hp_le 条件读有效 HP——不加此前置过滤会经
                    # condition_met 递归回本方法；无关效果的 condition 本就不影响
                    # HP 求和）
                    if not any(node.action == "modify_hp" for node in effect.actions):
                        continue
                    if not condition_met(effect.condition, self, player, mon):
                        continue
                    for node in effect.actions:
                        if node.action == "modify_hp":
                            hp += node.args["amount"]
        stadium = self.state.stadium
        if stadium is not None:
            sdoc = self._effect_doc(stadium.card)
            if sdoc is not None:
                from battlefrontier.dsl.chooser import matches_in_play

                for effect in sdoc.effects:
                    if effect.trigger != "passive_static":
                        continue
                    for node in effect.actions:
                        if node.action != "modify_hp":
                            continue
                        amount = node.args.get("amount")
                        if not isinstance(amount, int) or isinstance(amount, bool):
                            raise DslError(
                                f"modify_hp 的 amount 须为 int（收到 {amount!r}）"
                            )
                        target_filters = node.args.get("target_filters", ())
                        if target_filters:
                            if not (
                                isinstance(target_filters, (list, tuple))
                                and all(isinstance(f, str) for f in target_filters)
                            ):
                                raise DslError(
                                    f"modify_hp 的 args.target_filters 须为字符串列表"
                                    f"（收到 {target_filters!r}；不猜）"
                                )
                            # 场上维度过滤（开放字符串进 matches_in_play 求值，
                            # 未知词 DslError；HP 类过滤器按卡面 HP——竞技场修正
                            # 不作自身输入，防递归）
                            if not matches_in_play(mon, tuple(target_filters)):
                                continue
                        hp += amount
        return hp

    def _effective_damage_modifier(
        self, mon: InPlayPokemon, player: int, target_rule_box: str | None = None,
        defender: InPlayPokemon | None = None,
    ) -> int:
        """攻方招式伤害修正求和（task 025 不服输头带；task 026 WP7 泛化四来源，D-WP7-3）。

        引擎对卡牌内容零硬编码：修正值读 DSL 声明——
        ① 持有者道具 passive_static modify_damage（既有口径；scope 须无）；
        ② 场上竞技场 passive_static modify_damage（scope 须无；化朗镇）；
        ③ 自己全场宝可梦 aura（args.scope="own_field" 必须，否则 DslError 不猜；
        同名来源卡去重只加一次；卡比兽）；
        ④ 回合级标记 PlayerState.turn_damage_mods（on_play modify_damage 写入，
        如空手道王的修炼；回合结束清除）。
        所有来源的 condition 一律对攻击方持有者（mon）求值；节点
        args.target_rule_box 非 None 且不等于 target_rule_box（防守方规则盒）
        则跳过。仅由调用方在「给对手的战斗宝可梦造成的伤害」落点接入（卡面口径）。
        来源离场 / 道具被弃 / 竞技场被顶即失效（求值点实时读声明，天然满足）。
        """
        from battlefrontier.dsl.chooser import condition_met

        mod = 0

        def scan(doc, *, source_kind: str, source_mon: InPlayPokemon | None = None) -> None:
            nonlocal mod
            for effect in doc.effects:
                if effect.trigger != "passive_static":
                    continue
                nodes = [n for n in effect.actions if n.action == "modify_damage"]
                if not nodes:
                    continue
                # task 071 电蜘蛛 复眼：aura 来源在战斗场（不对攻击方求值，
                # 以免改掉卡比兽 holder_owner 对攻击方求值的存量口径）
                if effect.condition == "source_is_active":
                    if source_kind != "aura" or source_mon is None:
                        raise DslError(
                            "source_is_active 仅用于宝可梦 aura modify_damage（不猜）"
                        )
                    active = self.state.players[player].active
                    if (
                        active is None
                        or active.current.iid != source_mon.current.iid
                    ):
                        continue
                elif not condition_met(effect.condition, self, player, mon):
                    continue
                for node in nodes:
                    trb = node.args.get("target_rule_box")
                    # 规则盒过滤：单值（空手道王的修炼）或列表（task 139 乌栗
                    # 「宝可梦【ex】・V」= [ex, v] 双规则盒）——目标规则盒命中其一即放行
                    if trb is not None:
                        if isinstance(trb, str):
                            trbs: tuple = (trb,)
                        elif isinstance(trb, (list, tuple)) and trb and all(
                            isinstance(t, str) and t for t in trb
                        ):
                            trbs = tuple(trb)
                        else:
                            raise DslError(
                                f"modify_damage 的 args.target_rule_box 须为非空"
                                f"规则盒词或列表（收到 {trb!r}；不猜）"
                            )
                        if target_rule_box not in trbs:
                            continue
                    # task 071 电蜘蛛 复眼：只加成到拥有特性的对手战斗宝可梦
                    wants_ability = node.args.get("target_has_ability")
                    if wants_ability and (
                        defender is None or not defender.current.card.has_ability
                    ):
                        continue
                    scope = node.args.get("scope")
                    if source_kind == "aura":
                        if scope == "self":
                            continue  # 自身招式加成不走全场 aura
                        if scope != "own_field":
                            raise DslError(
                                f"宝可梦 aura modify_damage 的 args.scope 须为 own_field"
                                f"（收到 {scope!r}；不猜）"
                            )
                    elif source_kind == "self":
                        if scope != "self":
                            continue
                    elif scope is not None:
                        raise DslError(
                            f"{source_kind}挂载的 modify_damage 不支持 scope"
                            f"（收到 {scope!r}；aura 请挂宝可梦卡并声明 own_field）"
                        )
                    amount = node.args.get("amount")
                    if not isinstance(amount, int) or isinstance(amount, bool):
                        raise DslError(
                            f"modify_damage 的 amount 须为 int（收到 {amount!r}）"
                        )
                    mod += amount

        # ① 持有者道具（道具消除——task 029 阻碍之塔 D-029-2：suppress_tool 失效）
        tool = mon.attached_tool
        if tool is not None and not self._tool_suppressed(mon):
            doc = self._effect_doc(tool.card)
            if doc is not None:
                scan(doc, source_kind="道具")
        # ② 场上竞技场
        stadium = self.state.stadium
        if stadium is not None:
            doc = self._effect_doc(stadium.card)
            if doc is not None:
                scan(doc, source_kind="竞技场")
        # ③ 自己全场宝可梦 aura（scope=own_field；同名来源卡去重）
        p = self.state.players[player]
        seen: set[str] = set()
        for m in ([p.active] if p.active else []) + list(p.bench):
            if m.current.card.name in seen:
                continue
            # 特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源 aura 失效
            if self._ability_suppressed(m):
                continue
            doc = self._effect_doc(m.current.card)
            if doc is None:
                continue
            if not any(
                node.action == "modify_damage" and node.args.get("scope") is not None
                for effect in doc.effects
                if effect.trigger == "passive_static"
                for node in effect.actions
            ):
                continue  # 无 aura 声明的卡文档不逐节点校验（同撤退费口径）
            seen.add(m.current.card.name)
            scan(doc, source_kind="aura", source_mon=m)
        # ③b 攻击者自身 scope=self（task 071 电蜘蛛 复眼：「这只宝可梦所使用的招式」）
        if not self._ability_suppressed(mon):
            self_doc = self._effect_doc(mon.current.card)
            if self_doc is not None:
                scan(self_doc, source_kind="self", source_mon=mon)
        # ④ 回合级标记（on_play modify_damage 写入；target_rule_box 过滤在求和点；
        # 单值/列表同 scan 口径，task 139 乌栗 [ex, v]）
        for amount, trb in p.turn_damage_mods:
            if trb is None:
                mod += amount
                continue
            trbs = (trb,) if isinstance(trb, str) else tuple(trb)
            if target_rule_box in trbs:
                mod += amount
        return mod

    def _effective_retreat_cost(self, mon: InPlayPokemon, player: int) -> int:
        """撤退费用含常驻修正（task 026 WP4，D-WP4-1/D-WP4-2，🔲 待核；仿 _effective_hp）。

        引擎对卡牌内容零硬编码：修正读 DSL 声明——
        ① 持有者道具的 passive_static modify_retreat_cost（holder 口径，无 scope 键；
        condition 如 holder_hp_le:30 在求值点判定，紧急滑板「剩余HP≤30 则全免」）；
        ② 自己全场宝可梦卡的 passive_static modify_retreat_cost + args.scope=
        own_basic_all（拉帝亚斯ex 天际线：仅作用自己 stage==0 宝可梦；对手场不扫）。
        规约：value=非负 int 减少量加总后 clamp 下限 0，"all" 直接归零（无顺序依赖，
        可交换）；非法 value / 未知 scope = DslError（不猜）。
        来源离场 / 道具被弃 / 进化换栈顶即失效（求值点实时读声明，天然满足）。
        """
        from battlefrontier.dsl.chooser import condition_met
        from battlefrontier.dsl.loader import DslError

        reduction = 0
        zeroed = False

        def apply(node) -> None:
            nonlocal reduction, zeroed
            v = node.args.get("value")
            if v == "all":
                zeroed = True
            elif isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                reduction += v
            else:
                raise DslError(
                    f'modify_retreat_cost 的 value 须为非负 int 或 "all"（收到 {v!r}）'
                )

        def scan(doc, holder: InPlayPokemon, *, expect_scope: str | None) -> None:
            for effect in doc.effects:
                if effect.trigger != "passive_static":
                    continue
                if not condition_met(effect.condition, self, player, holder):
                    continue
                for node in effect.actions:
                    if node.action != "modify_retreat_cost":
                        continue
                    scope = node.args.get("scope")
                    if scope != expect_scope:
                        raise DslError(
                            f"modify_retreat_cost 的 scope={scope!r} 在该挂载点未支持"
                            f"（期望 {expect_scope!r}；不猜）"
                        )
                    apply(node)

        # ① 持有者道具（holder 口径：道具文档不声明 scope；
        # 道具消除——task 029 阻碍之塔 D-029-2：suppress_tool 失效）
        tool = mon.attached_tool
        if tool is not None and not self._tool_suppressed(mon):
            doc = self._effect_doc(tool.card)
            if doc is not None:
                scan(doc, mon, expect_scope=None)
        # ② 自己全场特性卡 scope=own_basic_all：仅作用【基础】宝可梦（stage==0）
        if mon.current.card.stage == 0:
            p = self.state.players[player]
            for m in ([p.active] if p.active else []) + list(p.bench):
                # 特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源声明失效
                if self._ability_suppressed(m):
                    continue
                doc = self._effect_doc(m.current.card)
                if doc is None:
                    continue
                if not any(
                    node.action == "modify_retreat_cost"
                    and node.args.get("scope") is not None
                    for effect in doc.effects
                    if effect.trigger == "passive_static"
                    for node in effect.actions
                ):
                    continue  # 无 scope 声明的卡文档不逐节点校验（holder 口径不由本路径读取）
                scan(doc, m, expect_scope="own_basic_all")
        # ③ 竞技场（task 071 WP11，N的城堡）：对双方撤退方持有者求值
        # （condition 如 holder_owner:N）；value=all 与既有减免同一归零旗标，
        # 任一来源 all → 最终 0（与数值减免无顺序依赖）
        stadium = self.state.stadium
        if stadium is not None:
            sdoc = self._effect_doc(stadium.card)
            if sdoc is not None and any(
                node.action == "modify_retreat_cost"
                for effect in sdoc.effects
                if effect.trigger == "passive_static"
                for node in effect.actions
            ):
                scan(sdoc, mon, expect_scope=None)
        if zeroed:
            return 0
        return max(0, mon.current.card.retreat_cost - reduction)

    def _attached_energy_units(
        self, mon: InPlayPokemon, player: int
    ) -> list[tuple[bool, str | None]]:
        """逐附着能量求提供值单元（task 026 WP8，D-WP8-1，🔲 待核）。

        引擎对卡牌内容零硬编码：提供值读能量卡 DSL 文档 passive_static 的
        provide_energy 声明。无文档 → 既有行为（card.energy_type，None 仅充无色）。
        有文档 → 分层求值：有条件块（condition 非 None 且求值点通过）覆盖无条件块
        （夜光「…的话，则这张卡牌被视作1个【无】能量」是覆盖语义，D-WP8-2 两块的
        互斥由本分层保证）；同层 ≥2 条 = DslError（不猜）；两层均 0 条 → 回退默认。
        args.types：["无"]（单属性，1 单元抵 1 个同色需求或充无色）/ "all"（彩虹，
        1 单元可抵任意 1 个需求符号，含有色）；缺失/多属性/未知值 = DslError。
        args.count（task 027 新冲天能量，D-027-4）：单元份数，缺省 1；正 int，
        0/负/非 int = DslError（2 彩虹单元可抵 2 个任意符号）。
        单元随能量离场即失效（求值点实时读声明，天然满足）。
        """
        from battlefrontier.dsl.chooser import condition_met

        units: list[tuple[bool, str | None]] = []
        for e in mon.attached_energy:
            doc = self._effect_doc(e.card)
            if doc is None:
                units.append((False, e.card.energy_type))
                continue
            conditional = []
            unconditional = []
            for eff in doc.effects:
                if eff.trigger != "passive_static":
                    continue
                nodes = [n for n in eff.actions if n.action == "provide_energy"]
                if not nodes:
                    continue
                if eff.condition is None:
                    unconditional.extend(nodes)
                elif condition_met(eff.condition, self, player, mon):
                    conditional.extend(nodes)
            if len(conditional) > 1:
                raise DslError(
                    f"{e.card.name}: {len(conditional)} 条有条件 provide_energy 声明"
                    f"同时通过（不猜；声明须互斥）"
                )
            picked = conditional[0] if conditional else None
            if picked is None:
                if len(unconditional) > 1:
                    raise DslError(
                        f"{e.card.name}: {len(unconditional)} 条无条件 provide_energy"
                        f"声明（不猜；一卡至多 1 条基础提供值）"
                    )
                picked = unconditional[0] if unconditional else None
            if picked is None:
                units.append((False, e.card.energy_type))
                continue
            count = picked.args.get("count", 1)
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise DslError(
                    f"{e.card.name}: provide_energy 的 args.count 须为正 int"
                    f"（收到 {count!r}；不猜）"
                )
            types = picked.args.get("types")
            if types == "all":
                units.extend([(True, None)] * count)
            elif (
                isinstance(types, list) and len(types) == 1
                and isinstance(types[0], str)
            ):
                units.extend([(False, types[0])] * count)
            else:
                raise DslError(
                    f"{e.card.name}: provide_energy 的 args.types 须为 [属性]（单属性）"
                    f"或 all（彩虹）（收到 {types!r}；不猜）"
                )
        return units

    def _energy_units_satisfied(
        self, mon: InPlayPokemon, player: int, cost: tuple[str, ...]
    ) -> bool:
        """招式能量需求求值点（task 026 WP8，D-WP8-1）：攻击枚举与执行共用
        （apply 经 legal_actions 门控）。无 DSL 声明时与 _energy_satisfied 自由
        函数同口径；Agent 侧三处调用保持自由函数旧口径（D-WP8-5 已知近似）。"""
        return _units_cover_cost(self._attached_energy_units(mon, player), cost)

    def _effective_attack_cost(
        self, mon: InPlayPokemon, player: int, attack: AttackDef
    ) -> tuple[str, ...]:
        """招式有效费用含常驻修正（task 026 WP5，D-WP5-4，🔲 待核；仿 _effective_retreat_cost）。

        引擎对卡牌内容零硬编码：修正读 DSL 声明——① 持有者自身卡文档
        passive_static modify_attack_cost（月月熊 赫月ex 老练招式「血月费用减对手
        已拿奖赏数×【无】」；attack=招式名必填严格匹配）；② 持有者道具文档同原语
        （task 026 WP7 赫普的讲究头带，D-WP7-4；attack 可缺省=全招式）。
        condition 在求值点判定。args：attack=招式名、
        value=非负 int 或 counters 计数词（如 opponent_taken_prizes，求值走
        interpreter._eval_counter 单一点）。
        规约：只减【无】部分、下限 0（费用不可为负，减免超过无色部分 clamp）；
        args.types=all（task 069 WP3 璀璨结晶，D-WP5-4 口径扩展）时扩为「减任意
        1 个符号」——确定性取法钉死：优先减【无】符号，无【无】则按 cost 序列
        首个有色符号（_units_cover_cost 只验满足性，取法只影响 agent 可视费用）；
        types 其他值 = DslError（不猜）。非法 value / 未知计数词 = DslError
        （不猜）。来源离场/进化换栈顶即失效（求值点实时读声明，天然满足）。
        攻击枚举与执行共用本求值点。
        """
        from battlefrontier.dsl.chooser import condition_met

        cost = list(attack.cost)

        def apply_node(node, *, attack_required: bool) -> None:
            declared = node.args.get("attack")
            if attack_required:
                # 自身卡分支保持严格：attack 必须显式匹配招式名（月月熊口径）
                if declared != attack.name:
                    return
            elif declared is not None and declared != attack.name:
                return  # 道具分支：attack 可缺省（=全招式），声明则须匹配
            types = node.args.get("types")
            if types is not None and types != "all":
                raise DslError(
                    f"modify_attack_cost 的 types 仅支持 all（收到 {types!r}；不猜）"
                )
            v = node.args.get("value")
            if isinstance(v, bool):
                raise DslError(
                    f"modify_attack_cost 的 value 须为非负 int 或计数表达式"
                    f"（收到 {v!r}）"
                )
            if isinstance(v, str):
                from battlefrontier.dsl.primitives import _eval_counter

                ctx = ExecutionContext(
                    engine=self, player=player, source=mon.current,
                    effect_id="passive:modify_attack_cost", trigger="passive_static",
                )
                reduce_n = _eval_counter(ctx, v)
            elif isinstance(v, int) and v >= 0:
                reduce_n = v
            else:
                raise DslError(
                    f"modify_attack_cost 的 value 须为非负 int 或计数表达式"
                    f"（收到 {v!r}）"
                )
            if types == "all":
                # types:all（task 069 WP3 璀璨结晶）：减免语义扩为「减任意 1 个
                # 符号」。确定性取法（钉死）：优先减【无】符号；无【无】时按
                # cost 序列首个有色符号
                for _ in range(reduce_n):
                    if not cost:
                        break
                    if "无" in cost:
                        cost.remove("无")
                    else:
                        cost.pop(0)
                return
            # 只减【无】部分，clamp 下限 0（D-WP5-4）
            remove = min(reduce_n, cost.count("无"))
            for _ in range(remove):
                cost.remove("无")

        def scan(doc, *, attack_required: bool) -> None:
            for effect in doc.effects:
                if effect.trigger != "passive_static":
                    continue
                nodes = [n for n in effect.actions if n.action == "modify_attack_cost"]
                if not nodes:
                    continue
                if not condition_met(effect.condition, self, player, mon):
                    continue
                for node in nodes:
                    apply_node(node, attack_required=attack_required)

        # ① 自身卡分支（月月熊口径；特性消除——task 029 监视塔 D-029-1：
        # 宝可梦卡来源声明失效）
        doc = self._effect_doc(mon.current.card)
        if doc is not None and not self._ability_suppressed(mon):
            scan(doc, attack_required=True)
        # 道具分支（task 026 WP7 赫普的讲究头带，D-WP7-4）：attached_tool 文档的
        # passive_static modify_attack_cost，condition 对持有者求值；道具离场即失效
        # （道具消除——task 029 阻碍之塔 D-029-2：suppress_tool 失效）
        tool = mon.attached_tool
        if tool is not None and not self._tool_suppressed(mon):
            tdoc = self._effect_doc(tool.card)
            if tdoc is not None:
                scan(tdoc, attack_required=False)
        return tuple(cost)

    def _effective_weakness(self, attacker: int, defender: InPlayPokemon) -> str | None:
        """防守方有效弱点（task 017 妖精领域）：攻方场上有 passive_static 的
        modify_weakness 声明且防守栈顶属性命中 target_type → 弱点视为 becomes
        （含龙等卡面无弱点属性的弱点赋予）。引擎对卡牌内容零硬编码：
        目标属性/改写结果全部读 DSL 声明。
        """
        declared = None
        atk_p = self.state.players[attacker]
        mons = ([atk_p.active] if atk_p.active else []) + list(atk_p.bench)
        for m in mons:
            # 特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源声明失效
            if self._ability_suppressed(m):
                continue
            doc = self._effect_doc(m.current.card)
            if doc is None:
                continue
            for effect in doc.effects:
                if effect.trigger != "passive_static":
                    continue
                for node in effect.actions:
                    if node.action == "modify_weakness":
                        declared = node.args
        if declared is None:
            return defender.current.card.weakness
        if defender.current.card.energy_type == declared.get("target_type"):
            return declared.get("becomes")
        return defender.current.card.weakness

    def _bench_size(self, player: int) -> int:
        """有效备战区容量（task 026 WP6 零之大空洞，D-WP6-2，🔲 待核；仿 _effective_hp）。

        引擎对卡牌内容零硬编码：覆写读场上竞技场 DSL 文档 passive_static 的
        bench_size 声明（condition 如 own_tera_in_play 逐玩家在求值点判定——
        双方各看自己场上是否有太晶）；无竞技场 / 条件不成立 → 5；多条取 max。
        value 须为 5..8 的 int，否则 DslError（求值点不猜）。竞技场离场即无声明可读，
        失效由求值点语义天然保证（缩减结算走 _check_bench_shrink）。
        """
        stadium = self.state.stadium
        if stadium is None:
            return 5
        doc = self._effect_doc(stadium.card)
        if doc is None:
            return 5
        from battlefrontier.dsl.chooser import condition_met

        size = 5
        for effect in doc.effects:
            if effect.trigger != "passive_static":
                continue
            nodes = [n for n in effect.actions if n.action == "bench_size"]
            if not nodes:
                continue
            if not condition_met(effect.condition, self, player):
                continue
            for node in nodes:
                v = node.args.get("value")
                if not isinstance(v, int) or isinstance(v, bool) or v < 5 or v > 8:
                    raise DslError(f"bench_size 的 value 须为 5..8 的 int（收到 {v!r}）")
                size = max(size, v)
        return size

    def _check_bench_shrink(self, *, first: int | None, resume: tuple[int, str]) -> bool:
        """备战区失效缩减检查（task 026 WP6，D-WP6-2）：任一玩家备战数超有效容量
        → 进 bench_shrink 阶段，超容方按队列逐只自选弃置；双方同缩由 first
        （旧竞技场持有者）先执行。缩减完成后按 resume 恢复（("main") 回出牌方
        主阶段 / ("begin_turn") 开始该方回合）。返回是否进入了缩减阶段。
        """
        overflow = [
            i for i in (0, 1)
            if len(self.state.players[i].bench) > self._bench_size(i)
        ]
        if not overflow:
            return False
        if first is not None and first in overflow:
            overflow = [first] + [i for i in overflow if i != first]
        self.state = self.state.model_copy(update={
            "phase": "bench_shrink", "current_player": overflow[0],
            "bench_shrink_queue": tuple(overflow), "bench_shrink_resume": resume,
        })
        return True

    def _do_shrink_bench(self, player: int, action: Action) -> None:
        """失效缩减执行（D-WP6-2）：所选备战宝可梦整叠（进化链+能量+道具）进弃牌区
        ——非昏厥（无奖赏、不进换上队列、不触发昏厥事件）；缩减至不超容后推进队列，
        队列空则按 bench_shrink_resume 恢复。"""
        p = self.state.players[player]
        iid = action.choices[0]
        idx = next(i for i, m in enumerate(p.bench) if m.current.iid == iid)
        mon = p.bench[idx]
        pile = mon.stack + mon.attached_energy + (
            (mon.attached_tool,) if mon.attached_tool is not None else ()
        )
        self._set_player(player, p.model_copy(update={
            "bench": p.bench[:idx] + p.bench[idx + 1:],
            "discard": p.discard + pile,
        }))
        self._emit("bench_shrink", player, iid=iid, name=mon.current.card.name)
        if len(self.state.players[player].bench) > self._bench_size(player):
            return  # 仍超容：同一玩家继续逐只弃置
        queue = self.state.bench_shrink_queue[1:]
        self.state = self.state.model_copy(update={"bench_shrink_queue": queue})
        if queue:
            self.state = self.state.model_copy(update={
                "phase": "bench_shrink", "current_player": queue[0],
            })
            return
        resume = self.state.bench_shrink_resume
        assert resume is not None  # 进入 bench_shrink 阶段时必已设置
        self.state = self.state.model_copy(update={"bench_shrink_resume": None})
        if resume[1] == "begin_turn":
            # task 026 WP7：检查进行中直接开检查后回合，否则插入宝可梦检查
            self._proceed_after_turn_end(resume[0])
        else:
            self.state = self.state.model_copy(update={
                "phase": "main", "current_player": resume[0],
            })

    def _protected_from_attack_effects(self, mon: InPlayPokemon, owner: int) -> bool:
        """招式附加效果免疫判定（task 026 WP6 火恐龙 闪焰之幕，D-WP6-7，🔲 待核）。

        引擎对卡牌内容零硬编码：读持有者卡文档 passive_static 的 protection 声明
        （scope=opponent_attack_effects；未知 scope = DslError 求值点不猜），
        condition 在求值点判定。由效果落点（place_damage_counters / apply_status）
        在 ctx.trigger == "on_attack" 时调用——训练家卡效果不经本判定（不受保护），
        伤害本体也不经本判定（不免疫）。
        scope=opponent_attack_damage_to_bench（task 026 WP7 谢米，D-WP7-5）是
        伤害免疫，不归本守卫管——跳过（求值点 = _protected_bench_from_attack_damage）。
        声明来源并集（task 026 WP8 薄雾能量，D-WP8-4，🔲 待核）：持有者**附着能量
        卡**文档的同 scope 声明与宝可梦卡自身声明并集（任一声明通过即免疫）；
        特性消除（task 029 监视塔，D-029-1）时宝可梦卡来源声明失效、能量卡来源
        不受影响；「已经受到的效果，不会消失」= 落点守卫设计天然满足（拦截新落点，
        不做回顾性清除）；能量离场即失效（求值点实时读声明）。
        一期守卫落点清单：apply_status / place_damage_counters / lock_retreat /
        devolve / discard selector=opponent_active_tool（task 139 狙落，道具
        离身类效果）——新增攻击效果落点须显式评估是否接入本守卫（不接 = 不受
        保护，不猜）。
        """
        from battlefrontier.dsl.chooser import condition_met

        # 特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源声明失效；
        # 附着能量卡来源（薄雾能量，D-WP8-4）不受影响
        docs = (
            [] if self._ability_suppressed(mon)
            else [self._effect_doc(mon.current.card)]
        )
        docs += [self._effect_doc(e.card) for e in mon.attached_energy]
        for doc in docs:
            if doc is None:
                continue
            for effect in doc.effects:
                if effect.trigger != "passive_static":
                    continue
                nodes = [n for n in effect.actions if n.action == "protection"]
                if not nodes:
                    continue
                for node in nodes:
                    scope = node.args.get("scope")
                    if scope == "opponent_attack_damage_to_bench":
                        continue  # 伤害免疫 scope：非本守卫职责（D-WP7-5）
                    if scope != "opponent_attack_effects":
                        raise DslError(
                            f"protection 的 scope 暂仅支持 opponent_attack_effects/"
                            f"opponent_attack_damage_to_bench（收到 {scope!r}；不猜）"
                        )
                if not condition_met(effect.condition, self, owner, mon):
                    continue
                return True
        return False

    def _status_immunity(self, mon: InPlayPokemon, owner: int,
                         status_word: str) -> bool:
        """特殊状态免疫声明判定（task 134 咕咕 不眠）：宝可梦卡自身 passive_static
        的 status_immunity 声明（args.status 对齐 SpecialCondition 词，未知词
        DslError 不猜）——「不会陷入【某】状态」= 任何来源的对应状态施加在落点
        均不适用（对手招式 / 训练家卡效果同守，与 protection 的招式限定不同）。
        特性消除（task 029 监视塔，D-029-1）时声明失效；仅自身卡文档（附着能量
        不授予）；condition 在求值点判定。接入点 = apply_status 原语落点。
        """
        from battlefrontier.dsl.chooser import condition_met

        if self._ability_suppressed(mon):
            return False
        doc = self._effect_doc(mon.current.card)
        if doc is None:
            return False
        for effect in doc.effects:
            if effect.trigger != "passive_static":
                continue
            for node in effect.actions:
                if node.action != "status_immunity":
                    continue
                word = node.args.get("status")
                try:
                    SpecialCondition(word)
                except ValueError:
                    raise DslError(
                        f"status_immunity 的 status 未知 {word!r}"
                        f"（对齐 SpecialCondition 枚举；不猜）")
                if word != status_word:
                    continue
                if condition_met(effect.condition, self, owner, mon):
                    return True
        return False

    def _protected_bench_from_attack_damage(self, mon: InPlayPokemon, owner: int) -> bool:
        """备战伤害免疫判定（task 026 WP7 谢米，D-WP7-5，🔲 待核）：「对手的招式
        对自己备战区宝可梦的伤害」免疫。

        引擎对卡牌内容零硬编码：扫 owner 全场宝可梦卡文档 passive_static 的
        protection scope=opponent_attack_damage_to_bench 声明；args.target_filters
        （如 no_rule_box）对受保护目标（mon）求值收敛保护面；condition 对来源
        持有者求值。来源离场即失效（求值点实时扫场，天然满足）。
        接入点 = damage 原语的备战落点且 ctx.trigger=="on_attack"（招式伤害才免疫；
        训练家卡伤害与伤害指示物不受此保护——指示物不是伤害，rules-manual §6）。
        """
        from battlefrontier.dsl.chooser import condition_met, matches_in_play

        p = self.state.players[owner]
        for m in ([p.active] if p.active else []) + list(p.bench):
            if self._ability_suppressed(m):
                continue  # 特性消除（task 029 监视塔，D-029-1）：aura 来源失效
            doc = self._effect_doc(m.current.card)
            if doc is None:
                continue
            for effect in doc.effects:
                if effect.trigger != "passive_static":
                    continue
                nodes = [
                    n for n in effect.actions
                    if n.action == "protection"
                    and n.args.get("scope") == "opponent_attack_damage_to_bench"
                ]
                if not nodes:
                    continue
                if not condition_met(effect.condition, self, owner, m):
                    continue
                for node in nodes:
                    target_filters = tuple(node.args.get("target_filters", ()))
                    if matches_in_play(mon, target_filters):
                        return True
        return False

    def _attack_damage_reduction(
        self, target: InPlayPokemon, attacker: InPlayPokemon | None,
    ) -> int:
        """时效减伤判定（task 138 太乐巴戈斯ex 皇冠蛋白石，D-138-3；task 152a
        盖诺赛克特ex 防卫充能部分减伤泛化，D-152a-1）：目标身上 attack_shield
        标记生效且攻击方命中来源过滤 → 返回减伤量（0 = 不适用；全额防御 =
        ATTACK_SHIELD_FULL_NEGATE 哨兵 → 实际伤害归零；部分减伤 = 标记末位
        amount → 伤害 −amount，下限 0）。

        引擎对卡牌内容零硬编码：标记由 DSL prevent_attack_damage（5 元组）/
        reduce_attack_damage（6 元组，末位 = 减伤量）原语写入（时效词 + 来源
        过滤词在写入期校验，此处只读结构化标记）。生效窗口 = 「下一个对手的
        回合」：s.turn == 失效turn 且 current_player != 施加方（(player, turn)
        对唯一，窗口精确圈定；不随施加后回合数漂移）。来源过滤：攻击方阶段
        限定（None = 不限）+ 攻击方属性排除。仅招式伤害经本守卫（接入点 =
        _do_attack 白板 / DSL damage 原语 / copy_attack 白板复制，对齐
        _survival_cap 三落点纪律）；伤害指示物与招式效果不经（卡面仅
        「伤害」）。attacker 为 None（来源无法定位）= 不适用。
        """
        shield = target.attack_shield
        if shield is None or attacker is None:
            return 0
        _set_turn, set_player, expiry_turn, stage, except_types = shield[:5]
        s = self.state
        if not (s.turn == expiry_turn and s.current_player != set_player):
            return 0
        if stage is not None and attacker.current.card.stage != stage:
            return 0
        if except_types and attacker.current.card.energy_type in except_types:
            return 0
        if len(shield) == 5:  # 全额防御（task 138 存量语义不变）
            return ATTACK_SHIELD_FULL_NEGATE
        return shield[5]

    def _dealt_attack_reduction(self, attacker: InPlayPokemon | None) -> int:
        """出伤减益判定（task 171 魔法魅惑）：攻击方身上 dealt_attack_mod 窗口命中
        → 返回减伤量；否则 0。仅招式伤害经本守卫（白板 / DSL damage / copy_attack
        白板复制）；伤害指示物不经。"""
        if attacker is None or attacker.dealt_attack_mod is None:
            return 0
        _set_turn, set_player, expiry_turn, amount = attacker.dealt_attack_mod
        s = self.state
        if not (s.turn == expiry_turn and s.current_player != set_player):
            return 0
        return amount

    def _record_attack_used(self, player: int, attack_name: str) -> None:
        """记录玩家本回合实际使用成功的招式名（天使石玩家级冷却）。"""
        p = self.state.players[player]
        if attack_name in p.attacks_used_this_turn:
            return
        self._set_player(player, p.model_copy(update={
            "attacks_used_this_turn": p.attacks_used_this_turn | {attack_name},
        }))

    def _attack_damage_shielded(
        self, target: InPlayPokemon, attacker: InPlayPokemon | None,
    ) -> bool:
        """全额防御判定（task 138 存量语义不变）：减伤量 = 全额哨兵 → 归零。"""
        return (
            self._attack_damage_reduction(target, attacker)
            >= ATTACK_SHIELD_FULL_NEGATE
        )

    def _survival_cap(self, owner: int, target: InPlayPokemon, final: int) -> int:
        """满 HP 免昏厥截顶（task 069 WP2 皮卡丘ex 顽强之心，prevent_ko）。

        卡面原文：「如果这只宝可梦处于满HP状态，受到招式的伤害也不会昏厥，会以
        剩余HP10留在场上」。引擎对卡牌内容零硬编码：读受击目标（=声明持有者）
        卡文档 passive_static 的 prevent_ko 声明——args.remaining_hp = 免死后
        剩余 HP（正 int 必填）；args.when = 触发门槛（暂仅 full_hp，「满 HP」
        口径 = target.damage == 0）；缺省/非法值 = DslError（求值点不猜）；
        一卡多条声明 = DslError（不猜）；effect.condition 在求值点对目标求值。
        语义：满 HP 受招式伤害且 final ≥ 有效 HP 时，伤害截顶至
        有效HP − remaining_hp；截顶作用于弱点 ×2 / 抗性结算后的 final。
        守卫为目标侧判定，卡面无对手限定——双方招式同口径（对齐 D-027-1
        太晶先例）。只截招式伤害，接入点三处：① _do_attack 白板伤害；
        ② DSL damage 原语（ctx.trigger=="on_attack" 门控，on_play 等效果伤害
        不经，对齐 D-WP6-7/D-WP7-5 先例）；③ copy_attack 白板复制。
        伤害指示物（place_damage_counters/毒/灼，非伤害——rules-manual §6）与
        _damage_self 自伤不经本守卫（自伤非「受到招式的伤害」，对齐
        _damage_self「自伤不经保护守卫」先例）。特性消除（task 029 监视塔，
        D-029-1）：宝可梦卡来源声明失效。
        """
        if self._ability_suppressed(target):
            return final
        doc = self._effect_doc(target.current.card)
        if doc is None:
            return final
        from battlefrontier.dsl.chooser import condition_met

        found = []
        for effect in doc.effects:
            if effect.trigger != "passive_static":
                continue
            nodes = [n for n in effect.actions if n.action == "prevent_ko"]
            if not nodes:
                continue
            if not condition_met(effect.condition, self, owner, target):
                continue
            found.extend(nodes)
        if not found:
            return final
        if len(found) > 1:
            raise DslError(
                f"{target.current.card.name}: {len(found)} 条 prevent_ko 声明"
                f"（不猜；一卡至多 1 条）"
            )
        args = found[0].args
        remaining_hp = args.get("remaining_hp")
        if (
            not isinstance(remaining_hp, int) or isinstance(remaining_hp, bool)
            or remaining_hp <= 0
        ):
            raise DslError(
                f"prevent_ko 的 remaining_hp 须为正 int（收到 {remaining_hp!r}；不猜）"
            )
        when = args.get("when")
        if when != "full_hp":
            raise DslError(
                f"prevent_ko 的 when 暂仅支持 full_hp（收到 {when!r}；不猜）"
            )
        hp = self._effective_hp(target, owner)
        if target.damage == 0 and final >= hp:
            return hp - remaining_hp
        return final

    # ── suppression 统一守卫（task 029，D-029-1/2）────────────────────

    def _collect_suppress_declarations(
        self, doc, declared: list[str], specs: list[tuple],
        *, side: int | None = None, mon: InPlayPokemon | None = None,
    ) -> None:
        """从一份文档收集 suppress_ability 声明（task 139 广义化，D-139-1）。

        types 进 declared（既有口径不动：竞技场跳源 + with_primitive 定向消除）；
        stage/except_ability 进 specs（(types|None, stage|None, excludes|None)）。effect.condition（task 139 钥圈儿 holder_is_active
        「只要这只宝可梦在战斗场上」）：宝可梦来源对声明持有者求值
        （condition_met），不满足则整效果跳过——来源退备战区/条件翻转即解锁
        （求值点实时扫场，天然无追溯）；竞技场来源带 condition 仍 DslError（不猜）。
        """
        from battlefrontier.dsl.chooser import condition_met

        for effect in doc.effects:
            if effect.trigger != "passive_static":
                continue
            nodes = [n for n in effect.actions if n.action == "suppress_ability"]
            if not nodes:
                continue
            if effect.condition is not None:
                if mon is None:
                    raise DslError(
                        "suppress_ability 暂不支持 effect.condition（不猜；需要时再扩展）"
                    )
                if not condition_met(effect.condition, self, side, mon):
                    continue
            for node in nodes:
                types = node.args.get("types")
                stage = node.args.get("stage")
                except_ability = node.args.get("except_ability")
                primitive = node.args.get("with_primitive")
                if primitive is not None and (
                    types is not None or stage is not None
                    or except_ability is not None
                ):
                    raise DslError(
                        "suppress_ability 的 with_primitive 与 types/stage/"
                        "except_ability 互斥（不猜）"
                    )
                if primitive is not None:
                    if not isinstance(primitive, str) or not primitive:
                        raise DslError(
                            "suppress_ability 的 with_primitive 须为非空原语名"
                            f"（收到 {primitive!r}）"
                        )
                    continue
                if types is None and stage is None:
                    raise DslError(
                        "suppress_ability 需要 args.types / args.stage / with_primitive"
                        "（不猜）"
                    )
                if types is not None:
                    if not (
                        isinstance(types, list)
                        and types
                        and all(isinstance(t, str) for t in types)
                    ):
                        raise DslError(
                            f"suppress_ability 的 args.types 须为非空属性列表"
                            f"（收到 {types!r}；不猜）"
                        )
                    declared.extend(types)
                stage_n = None
                if stage is not None:
                    # 目标阶段过滤（task 139 钥圈儿「双方场上【基础】宝可梦」）；
                    # 词值开放字符串，求值点校验——暂仅 basic（不猜，需要时再扩）
                    if stage != "basic":
                        raise DslError(
                            f"suppress_ability 的 args.stage 暂仅支持 basic"
                            f"（收到 {stage!r}；不猜）"
                        )
                    stage_n = 0
                excludes = None
                if except_ability is not None:
                    # 「除『X特性』外」具名豁免（task 139）：目标卡的全部特性名
                    # 都命中豁免名即不适用该消除声明（CardDef.ability_names ←
                    # db abilities[].name）
                    if not isinstance(except_ability, str) or not except_ability:
                        raise DslError(
                            "suppress_ability 的 args.except_ability 须为非空特性名"
                            f"（收到 {except_ability!r}；不猜）"
                        )
                    excludes = frozenset((except_ability,))
                specs.append((
                    frozenset(types) if types is not None else None,
                    stage_n,
                    excludes,
                ))

    def _suppress_declarations(self) -> tuple[tuple[str, ...], tuple[tuple, ...]]:
        """单次扫场收集 suppress_ability 声明：返回 (types, specs)。

        来源 = 场上竞技场 + 双方场上宝可梦（task 071 WP13）。宝可梦来源若已被
        竞技场 types 命中则跳过（避免自递归）。求值点实时读声明。
        """
        declared: list[str] = []
        specs: list[tuple] = []
        stadium = self.state.stadium
        if stadium is not None:
            doc = self._effect_doc(stadium.card)
            if doc is not None:
                self._collect_suppress_declarations(doc, declared, specs)
        stadium_types = set(declared)
        for side in (0, 1):
            p = self.state.players[side]
            for m in ([p.active] if p.active else []) + list(p.bench):
                if m.current.card.energy_type in stadium_types:
                    continue
                doc = self._effect_doc(m.current.card)
                if doc is None:
                    continue
                self._collect_suppress_declarations(
                    doc, declared, specs, side=side, mon=m,
                )
        return tuple(declared), tuple(specs)

    def _suppress_ability_types(self) -> tuple[str, ...] | None:
        """场上 suppress_ability 的 types 声明（竞技场 + 双方宝可梦；task 071
        WP13 起宝可梦来源也进本列表）。with_primitive 定向声明不进本列表
        （见 _ability_primitive_suppressed）。"""
        declared, _ = self._suppress_declarations()
        return tuple(declared) if declared else None

    def _ability_primitive_suppressed(self, effect) -> bool:
        """定向消除（task 071 WP13 可达鸭 湿气）：双方场上宝可梦声明
        suppress_ability with_primitive，且本特性 actions 含该原语。

        来源被类型消除（监视塔等）则声明失效。只看 ability_manual 的 actions。
        """
        prims = {n.action for n in effect.actions}
        if not prims:
            return False
        type_block = self._suppress_ability_types() or ()
        for side in (0, 1):
            p = self.state.players[side]
            for m in ([p.active] if p.active else []) + list(p.bench):
                if m.current.card.energy_type in type_block:
                    continue
                doc = self._effect_doc(m.current.card)
                if doc is None:
                    continue
                for eff in doc.effects:
                    if eff.trigger != "passive_static":
                        continue
                    for node in eff.actions:
                        if node.action != "suppress_ability":
                            continue
                        primitive = node.args.get("with_primitive")
                        if isinstance(primitive, str) and primitive in prims:
                            return True
        return False

    def _ability_suppressed_card(self, card: CardDef) -> bool:
        """特性消除判定（task 029 火箭队的监视塔，D-029-1）：场上竞技场声明
        suppress_ability 且该卡（栈顶）属性命中 args.types → 其宝可梦卡来源的
        特性全部消除（卡面原文：「将双方场上所有【无】宝可梦的特性全部消除。」）。

        一期守卫落点清单（新增特性读点须显式接入本守卫，对齐 D-WP6-7 先例）：
        ① ability_manual 枚举门（_main_actions）；
        ② 宝可梦卡来源被动 aura——_protected_from_attack_effects（宝可梦卡文档
        来源）/ _protected_bench_from_attack_damage / _effective_damage_modifier
        aura 分支 / _effective_retreat_cost own_basic_all 分支 /
        _effective_weakness / _effective_attack_cost 自身卡分支；
        ③ 宝可梦卡来源 trigger_on_event 分发（_fire_trigger_on_event，含
        pokemon_check/own_evolve_from_hand/own_ko_by_attack）；
        ④ task 069 组 A——modify_evolution 进化加宽读点（_modify_evolution_args，
        _main_actions 声明驱动进化枚举）/ _ace_spec_play_locked（lock_play
        ace_spec 声明来源）；
        ⑤ task 069 WP2——prevent_ko 免昏厥截顶读点（_survival_cap）。
        能量卡/训练家来源不受影响；已结算效果无追溯（求值点实时判定）。
        """
        if card.supertype != Supertype.POKEMON:
            return False
        types, specs = self._suppress_declarations()
        if types and card.energy_type in types:
            return True
        for spec_types, spec_stage, spec_excludes in specs:
            if spec_types is not None and card.energy_type not in spec_types:
                continue
            if spec_stage is not None and card.stage != spec_stage:
                continue
            # 「除『X特性』外」（task 139 钥圈儿，D-139-1）：目标卡的全部特性名
            # 都被豁免集覆盖 → 该消除声明对其不适用（卡级守卫粒度——单特性卡
            # 精确等价；混合特性卡保守按消除处理，多特性混合卡出现时再议）
            if (
                spec_excludes is not None and card.ability_names
                and all(n in spec_excludes for n in card.ability_names)
            ):
                continue
            return True
        return False

    def _ability_suppressed(self, mon: InPlayPokemon) -> bool:
        """场上宝可梦维度的特性消除判定（读栈顶卡，见 _ability_suppressed_card）。"""
        return self._ability_suppressed_card(mon.current.card)

    def _tool_suppressed(self, mon: InPlayPokemon) -> bool:
        """道具消除判定（task 029 阻碍之塔，D-029-2）：场上竞技场 passive_static
        声明 suppress_tool → 双方所有宝可梦身上道具的效果全部消除
        （卡面原文：「双方所有宝可梦身上放有的『宝可梦道具』的效果，全部消除。」）。

        一期守卫落点清单（新增道具读点须显式接入本守卫）：
        _effective_hp / _effective_damage_modifier / _effective_retreat_cost /
        _effective_attack_cost 的道具分支 + grant_attack 授予招式（枚举
        _main_actions 与执行 _do_attack 双落点）。
        能量卡（provide_energy）与训练家效果不受影响；动态求值天然无追溯——
        HP 加成失效即按新有效 HP 判昏厥（_do_play_stadium 补 check_knockouts）；
        竞技场离场/被顶即恢复（求值点实时读声明）。
        """
        if mon.attached_tool is None:
            return False
        stadium = self.state.stadium
        if stadium is None:
            return False
        doc = self._effect_doc(stadium.card)
        if doc is None:
            return False
        for effect in doc.effects:
            if effect.trigger != "passive_static":
                continue
            nodes = [n for n in effect.actions if n.action == "suppress_tool"]
            if not nodes:
                continue
            if effect.condition is not None:
                raise DslError(
                    "suppress_tool 暂不支持 effect.condition（不猜；需要时再扩展）"
                )
            return True
        return False

    def _evolution_skip_play_gates(self, player: int, mon: InPlayPokemon) -> bool:
        """突进进化（task 071 WP12）：战斗场持有者跳过 entered_play / 最初回合门。

        声明 = passive_static modify_evolution args.skip_play_gates=true
        （与虹色因子的 match_evolves_from/rule_box 互斥）。特性被消除则不放宽。
        每回合已进化门（evolved_this_turn）不放宽。
        """
        active = self.state.players[player].active
        if active is None or active.current.iid != mon.current.iid:
            return False
        if self._ability_suppressed(mon):
            return False
        doc = self._effect_doc(mon.current.card)
        if doc is None:
            return False
        found = False
        for effect in doc.effects:
            if effect.trigger != "passive_static":
                continue
            for node in effect.actions:
                if node.action != "modify_evolution":
                    continue
                if not node.args.get("skip_play_gates"):
                    continue
                if (
                    node.args.get("match_evolves_from") is not None
                    or node.args.get("rule_box") is not None
                ):
                    raise DslError(
                        "modify_evolution 的 skip_play_gates 与 "
                        "match_evolves_from/rule_box 互斥（不猜）"
                    )
                if effect.condition is not None:
                    raise DslError(
                        "modify_evolution skip_play_gates 暂不支持 effect.condition"
                        "（战斗场门由引擎强制；不猜）"
                    )
                found = True
        return found

    def _tool_attacks(self, tool: CardInstance) -> tuple[AttackDef, ...]:
        """道具授予招式。与启发式攻击表共用 resolve_tool_attacks（task 076）。"""
        return resolve_tool_attacks(tool, self.card_effects)

    def _modify_evolution_args(self, mon: InPlayPokemon) -> Mapping[str, object] | None:
        """声明驱动进化加宽（task 069 WP1 伊布ex 虹色因子，modify_evolution）。

        引擎对卡牌内容零硬编码：读持有者卡文档 passive_static 的
        modify_evolution 声明（args.match_evolves_from / args.rule_box 必填
        非空字符串；缺省/非法 = DslError 不猜）；一卡多条声明 = DslError（不猜）。
        声明带 effect.condition = DslError（不猜，需要时再扩展）。
        特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源声明失效。
        进化目标侧既有门（entered_play_this_turn / evolved_this_turn）与
        _do_evolve 结算（压栈/清状态/own_evolve_from_hand 分发）零改复用。
        """
        if self._ability_suppressed(mon):
            return None
        doc = self._effect_doc(mon.current.card)
        if doc is None:
            return None
        found = []
        for effect in doc.effects:
            if effect.trigger != "passive_static":
                continue
            nodes = [n for n in effect.actions if n.action == "modify_evolution"]
            widen = []
            for node in nodes:
                if node.args.get("skip_play_gates"):
                    # task 071 WP12：突进进化由 _evolution_skip_play_gates 读取
                    if (
                        node.args.get("match_evolves_from") is not None
                        or node.args.get("rule_box") is not None
                    ):
                        raise DslError(
                            "modify_evolution 的 skip_play_gates 与 "
                            "match_evolves_from/rule_box 互斥（不猜）"
                        )
                    continue
                widen.append(node)
            if not widen:
                continue
            if effect.condition is not None:
                raise DslError(
                    "modify_evolution 暂不支持 effect.condition（不猜；需要时再扩展）"
                )
            found.extend(widen)
        if not found:
            return None
        if len(found) > 1:
            raise DslError(
                f"{mon.current.card.name}: {len(found)} 条 modify_evolution 声明"
                f"（不猜；一卡至多 1 条）"
            )
        args = found[0].args
        m_from, rule_box = args.get("match_evolves_from"), args.get("rule_box")
        if (
            not isinstance(m_from, str) or not m_from
            or not isinstance(rule_box, str) or not rule_box
        ):
            raise DslError(
                f"modify_evolution 的 match_evolves_from/rule_box 须为非空字符串"
                f"（收到 {m_from!r}/{rule_box!r}；不猜）"
            )
        return args

    def _ace_spec_play_locked(self, player: int) -> bool:
        """ACE 锁（task 069 WP5 盖诺赛克特，D-069-2，🔲 待核）：见 _passive_play_locked
        （本方法是其 category=ace_spec 的兼容包装，行为与 task 069 口径逐字一致）。"""
        return self._passive_play_locked(player, "ace_spec")

    def _passive_play_locked(self, player: int, category: str) -> bool:
        """被动打出锁广义化（task 136 胖嘟嘟ex 海之咒术，D-136-1）：对手场上宝可梦持
        passive_static lock_play/category 声明（condition 如 holder_has_tool /
        holder_is_active 对声明持有者求值）→ 该玩家对应门类被锁。

        category 门类（args.category 值域，开放字符串 + 求值点校验，不猜）：
        - ace_spec（task 069 WP5 盖诺赛克特）：ACE SPEC 五门类全锁（物品/支援者/
          竞技场打出 + 道具附着 + 能量附着，枚举落点见 _main_actions）；
        - item（task 136 胖嘟嘟ex）：对手无法从手牌使出物品（物品打出枚举落点）；
        - tool（task 136 胖嘟嘟ex）：对手无法将宝可梦道具放于宝可梦身上
          （attach_tool 枚举落点；已附着道具的效果不受锁影响）。

        特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源声明失效。求值点实时
        扫场——来源离场/退到备战区（condition 如 holder_is_active 不再满足）/
        条件翻转即解锁，天然无追溯。
        """
        from battlefrontier.dsl.chooser import condition_met

        if category not in ("ace_spec", "item", "tool"):
            raise DslError(
                f"被动打出锁 category 须为 ace_spec/item/tool（收到 {category!r}；不猜）"
            )
        opp = self.state.players[1 - player]
        for m in ([opp.active] if opp.active else []) + list(opp.bench):
            # 特性消除（task 029 监视塔，D-029-1）：宝可梦卡来源声明失效
            if self._ability_suppressed(m):
                continue
            doc = self._effect_doc(m.current.card)
            if doc is None:
                continue
            for effect in doc.effects:
                if effect.trigger != "passive_static":
                    continue
                nodes = [n for n in effect.actions if n.action == "lock_play"]
                if not nodes:
                    continue
                for node in nodes:
                    declared = node.args.get("category")
                    if declared not in ("ace_spec", "item", "tool"):
                        raise DslError(
                            f"passive_static 挂载的 lock_play 仅支持 "
                            f"category=ace_spec/item/tool（收到 {declared!r}；不猜）"
                        )
                if not any(n.args.get("category") == category for n in nodes):
                    continue
                if not condition_met(effect.condition, self, 1 - player, m):
                    continue
                return True
        return False

    def check_knockouts(self) -> None:
        """任意伤害来源后的统一昏厥检查入口（rules-manual §8；§7.2 检查后结算同源）。

        多昏厥扫描（task 026 WP2）：按 玩家0→1、备战区→战斗场 顺序结算全部昏厥
        （D-WP2-2，🔲 待核）——整叠（进化链+能量+道具）进弃牌堆、对手按规则盒拿取奖赏；
        对手拿完奖赏立即获胜时清空换上队列并终止结算。
        战斗场昏厥：无备战 → 场上无宝可梦判负（§8 胜利条件②）；双方本次扫描后都无
        战斗场且无备战 → 平局（§8 同时胜利口径，🔲 待核）；有备战 → 入 promote_queue
        （不重复入队）。扫描结束补跨扫描全场空检（task 064）：本扫描有昏厥结算且某方
        active=None 且备战空 → 同按 wiped 处理（战斗场与备战被同链不同扫描分别清空
        的漏检修复）。扫描结束后队列非空且不在效果执行中 → 立即进 promote 阶段；
        效果进行中则只入队不翻阶段（由 _run_or_suspend 完成路径翻，D-WP2-1）。
        """
        wiped: list[int] = []  # 本次扫描后场上无宝可梦（战斗场昏厥且备战空）的玩家
        ko_settled = False  # 本次扫描是否有昏厥结算（跨扫描全场空检的门控，task 064）
        # 白蕾雅奖赏加成（task 026 WP5，D-WP5-2）：取走并清空招式伤害瞬时记录——
        # 本次扫描内的战斗场昏厥若由太晶宝可梦招式伤害导致，take_prize 触点加成
        attack_ctx = self._attack_damage_active
        self._attack_damage_active = None
        for player in (0, 1):
            p = self.state.players[player]
            # 备战区昏厥（attack_ctx 同样传入：古玉鱼精确标记 F1 归正——备战被招式
            # 伤害昏厥也置位；白蕾雅加成 / own_ko_by_attack 触发器在 _knockout_one
            # 内由 active_ko 门拦截，不受备战落点影响）
            kept = []
            for b in p.bench:
                if b.damage >= self._effective_hp(b, player):
                    ko_settled = True
                    if self._knockout_one(player, b, attack_ctx=attack_ctx):
                        self.state = self.state.model_copy(update={"promote_queue": ()})
                        return  # 对手拿完奖赏，立即获胜
                else:
                    kept.append(b)
            if len(kept) != len(p.bench):
                p = self.state.players[player]
                self._set_player(player, p.model_copy(update={"bench": tuple(kept)}))
            # 战斗场昏厥
            p = self.state.players[player]
            if p.active and p.active.damage >= self._effective_hp(p.active, player):
                ko_settled = True
                active = p.active
                self._set_player(player, p.model_copy(update={"active": None}))
                if self._knockout_one(player, active, active_ko=True,
                                      attack_ctx=attack_ctx):
                    self.state = self.state.model_copy(update={"promote_queue": ()})
                    return
                d = self.state.players[player]
                if not d.bench:
                    wiped.append(player)  # 战斗场昏厥且备战区无可换上
                elif player not in self.state.promote_queue:
                    self.state = self.state.model_copy(update={
                        "promote_queue": self.state.promote_queue + (player,),
                    })
        if len(wiped) == 2:
            # 【rules-manual §8 同时胜利口径】双方同时无场上宝可梦 → 平局（🔲 待核）
            self._game_over(winner=None, reason="no_pokemon", is_draw=True)
            return
        # 跨扫描全场空检（task 064，🔲 待核）：战斗场与备战在同一效果链的不同扫描被
        # 分别清空时（如「战斗场伤害 + 备战铺伤」组合招——战斗场先昏入队、后续节点再
        # 清空备战），上方战斗场昏厥分支不再进入，wipe 漏检致 promote 空备战死锁
        # （m9 247 局 / v2 90 局判平，实例 m9 game 5306）。判定时点 = 昏厥结算点
        # 立即判（与条件①拿完奖赏同点位；ko_self/bounce 判负先例），换上仍按
        # D-WP2-1 推迟——判负时点与换上时点分离。ko_settled 门控：仅本扫描有昏厥
        # 结算才补检（无昏厥扫描行为零变化）。
        if ko_settled:
            for player in (0, 1):
                d = self.state.players[player]
                if d.active is None and not d.bench and player not in wiped:
                    wiped.append(player)
            if len(wiped) == 2:
                self._game_over(winner=None, reason="no_pokemon", is_draw=True)
                return
        if wiped:
            # 【rules-manual §8 胜利条件②】战斗场昏厥且备战区无可换上
            self._game_over(winner=1 - wiped[0], reason="no_pokemon")
            return
        # 昏厥事件触发器排水（task 026 WP6 own_ko_by_attack；task 152c 扩
        # pending_event_triggers：opponent_active_ko 昏厥结算点入队、同点排水）：
        # 先于 promote 翻阶段——被昏厥方场上的触发效果在其宝可梦换上之前结算；
        # 被触发效果以 completion="attack" 发动且发动前置 turn_after_promote=被攻击方，
        # 其完成路径统一翻 promote，换上后回合权归被攻击方（D-WP6-6）。
        # completion_hint：检查阶段排水（pokemon_check_next 非 None）= "ability"
        # （检查拦截回本函数）；非检查阶段的引擎直结排水（白板招式/混乱自伤）=
        # "attack"（攻击已消耗，回合权归防守方）；存量 own_ko_by_attack 分支恒
        # "attack" 不受 hint 影响，扩闸门对存量行为零变化（存量流在到达本闸门前
        # pending_event_triggers 恒已排空——入队点均紧邻各自排水点）。
        if (
            (self.state.pending_ko_triggers or self.state.pending_event_triggers)
            and not self._in_effect
            and self._drain_event_triggers(
                "ability" if self.state.pokemon_check_next is not None else "attack"
            )
        ):
            return
        if self.state.promote_queue and not self._in_effect:
            self.state = self.state.model_copy(update={
                "phase": "promote", "current_player": self.state.promote_queue[0],
            })

    def _knockout_one(
        self, player: int, knocked_mon: InPlayPokemon, *, active_ko: bool = False,
        attack_ctx: tuple[int, bool, int | None] | None = None,
    ) -> bool:
        """结算一只昏厥：整叠（进化链 + 能量 + 道具）进弃牌堆，对手按规则盒拿奖赏
        （rules-manual §1.4/§8，不看正面；任意顺序拿取暂以固定取顶实现，统计等价）。

        白蕾雅奖赏加成（task 026 WP5，D-WP5-2 🔲 待核）：take_prize 触点——
        拿取方 extra_prize_tera_ko 回合标记在 且 本昏厥为战斗场（active_ko）且
        由拿取方太晶宝可梦招式伤害导致（attack_ctx）→ 多拿 1 张；奖赏不足按剩余
        拿取（拿完即胜，由下方 prizes 空判定承接）。
        返回 True 表示对手拿完奖赏立即获胜（胜利条件①，调用方停止后续结算）。
        """
        p = self.state.players[player]
        pile = knocked_mon.stack + knocked_mon.attached_energy + (
            (knocked_mon.attached_tool,) if knocked_mon.attached_tool else ()
        )
        self._set_player(player, p.model_copy(update={
            "discard": p.discard + pile,
        }))
        self._emit("knockout", player, name=knocked_mon.current.card.name)
        # 招式昏厥触发器入队（task 026 WP6，own_ko_by_attack）：战斗场被对手招式伤害
        # 昏厥 → 记录（被昏厥方, 被昏厥栈顶 iid, 攻击方栈顶 iid）；分发在
        # check_knockouts 扫描结束后 / _run_or_suspend 完成路径统一进行（离场即失效）
        if (
            active_ko
            and attack_ctx is not None
            and attack_ctx[0] == 1 - player
            and attack_ctx[2] is not None
        ):
            self.state = self.state.model_copy(update={
                "pending_ko_triggers": self.state.pending_ko_triggers
                + ((player, knocked_mon.current.iid, attack_ctx[2]),),
            })
        # 跨回合标记（task 017 化危为吉）：「上一个对手的回合」内我方宝可梦昏厥——
        # 昏厥归属方不是当前回合方时置位，其回合结束时清除（_on_turn_end）
        if player != self.state.current_player:
            owner = self.state.players[player]
            self._set_player(player, owner.model_copy(update={
                "own_ko_during_opponent_turn": True,
            }))
        # 精确口径标记（task 026 WP7 古玉鱼 嫉妒业火，D-WP7-7 + F1 复核归正）：
        # 仅「因对手招式伤害」昏厥才置位（attack_ctx 非空 = 本次扫描有对手招式伤害
        # 落点记录；效果/指示物致昏厥不置位）——战斗场与备战区昏厥均置位
        # （F1：卡面「自己的宝可梦【昏厥】」无战斗场限定，备战狙击致昏厥同属）；
        # 清除口径同宽标记（_on_turn_end / 检查阶段入口双清）
        if (
            attack_ctx is not None
            and attack_ctx[0] == 1 - player
            and player != self.state.current_player
        ):
            owner = self.state.players[player]
            self._set_player(player, owner.model_copy(update={
                "own_ko_by_attack_during_opponent_turn": True,
            }))
        taker_idx = 1 - player
        taker = self.state.players[taker_idx]
        n = PRIZE_BY_RULE_BOX.get(knocked_mon.current.card.rule_box or "", 1)
        if (
            active_ko
            and attack_ctx is not None
            and attack_ctx[0] == taker_idx
            and attack_ctx[1]
            and taker.extra_prize_tera_ko
        ):
            n += 1  # 白蕾雅：太晶宝可梦招式伤害昏厥对手战斗场 → 多拿 1 张
            self._emit("prize_bonus", taker_idx, source="extra_prize_tera_ko")
        if (
            active_ko
            and attack_ctx is not None
            and attack_ctx[0] == taker_idx
            and taker.extra_prize_attack_ko
        ):
            # task 071 WP14：多谢款待不限太晶，仍只计招式伤害昏厥战斗场
            n += 1
            self._emit("prize_bonus", taker_idx, source="extra_prize_attack_ko")
        taken = taker.prizes[:n]
        self._set_player(taker_idx, taker.model_copy(update={
            "hand": taker.hand + taken, "prizes": taker.prizes[len(taken):],
        }))
        for c in taken:  # 每张一条事件（回放保真）
            self._emit("take_prize", taker_idx, iid=c.iid, name=c.card.name,
                       left=len(self.state.players[taker_idx].prizes))
        game_ended = False
        if not self.state.players[taker_idx].prizes:
            self._game_over(winner=taker_idx, reason="prizes")
            game_ended = True
        # opponent_active_ko 事件触发入队（task 152c 波克基斯 奇迹之吻，D-152c-1
        # 🔲 待核）：战斗场任意来源昏厥（active_ko——招式/效果/指示物/自伤同面，
        # 卡面无来源限定）→ 拿取方场上声明该事件的宝可梦在昏厥结算点入队
        # pending_event_triggers（对齐既有触发队列纪律：先入队、链收尾统一排水）；
        # 拿完即胜已终局 → 不入队（终局后队列无排水点）
        if active_ko and not game_ended:
            self._queue_opponent_active_ko(taker_idx)
        return game_ended

    def _do_promote(self, player: int, action: Action) -> None:
        p = self.state.players[player]
        new_active = p.bench[action.bench_index]  # type: ignore[index]
        bench = p.bench[: action.bench_index] + p.bench[action.bench_index + 1 :]  # type: ignore[index]
        self._set_player(player, p.model_copy(update={"active": new_active, "bench": bench}))
        self._emit("promote", player, name=new_active.current.card.name)
        # 多昏厥换上队列（task 026 WP2，D-WP2-2）：逐条弹出，未空则继续下一位换上
        queue = self.state.promote_queue
        if queue:
            queue = queue[1:]
            self.state = self.state.model_copy(update={"promote_queue": queue})
        if queue:
            self.state = self.state.model_copy(update={
                "phase": "promote", "current_player": queue[0],
            })
            return
        # 效果内昏厥/bounce 的换上：队列清空后回效果方主阶段（D-WP2-1；
        # D-WP2-4 归并 task 025 promote_to_main）——不推进回合、不抽牌
        resume = self.state.resume_after_promotes
        if resume is not None:
            self.state = self.state.model_copy(update={
                "resume_after_promotes": None,
                "phase": resume[1], "current_player": resume[0],
            })
            # 失效缩减复查（task 026 WP6，D-WP6-2）：bounce 战斗场唯一太晶后换上
            # 完成时太晶已离场——恢复主阶段前复查超容（resume 原样传递）
            self._check_bench_shrink(first=None, resume=resume)
            return
        # 换上后回合权：默认换上方回合（普通昏厥）；turn_after_promote 置位时给指定方
        # （混乱反面自我昏厥：攻击已消耗，回合权给对手——D1 决议 task 013）
        nxt = self.state.turn_after_promote
        if nxt is not None:
            self.state = self.state.model_copy(update={"turn_after_promote": None})
        target = nxt if nxt is not None else player
        # 备战区缩编复查（task 026 WP6，零之大空洞）：昏厥/换上后竞技场可能已被顶掉，
        # 超容方按 shrink_bench 阶段逐个弃置，全部完成后才开回合（D-WP6-2）
        if self._check_bench_shrink(first=None, resume=(target, "begin_turn")):
            return
        # 回合权交接（task 026 WP7）：检查进行中直接开检查后回合，否则插入宝可梦检查
        self._proceed_after_turn_end(target)

    def _do_end_turn(self, player: int, action: Action) -> None:
        self._emit("end_turn", player)
        self._on_turn_end(player)
        # 宝可梦检查（task 026 WP7，D-WP7-1）：回合结束统一插入，检查完毕后开下一回合
        self._start_pokemon_check(player)

    def _do_play_trainer(self, player: int, action: Action) -> None:
        """【规则书·训练家卡】物品/支援者从手牌使用，效果经 DSL 解释器结算后放于弃牌区。

        chooser（task 009）：效果执行遇选择节点即挂起（phase="choice" +
        pending_choice），Agent 选择后经 _do_choose 恢复；支援者标记在打出时置位，
        本体在效果完成后进弃牌区。
        """
        p, card = self._take_from_hand(self.state.players[player], action.iid)  # type: ignore[arg-type]
        self._set_player(player, p.model_copy(update={
            "supporter_played_this_turn": p.supporter_played_this_turn
            or card.card.trainer_subtype == "支援者",
        }))
        self._emit("play_trainer", player, iid=card.iid, name=card.card.name,
                   subtype=card.card.trainer_subtype)
        doc = self._effect_doc(card.card)
        assert doc is not None  # legal_actions 已保证训练家卡有 DSL 文档
        effect_index = next(i for i, e in enumerate(doc.effects) if e.trigger == "on_play")
        self._run_or_suspend(player, card, effect_index, start=0)

    def _do_use_ability(self, player: int, action: Action) -> None:
        """【rules-manual 特性】自己回合按 DSL limit 发动场上宝可梦的特性。

        限次标记在发动时置位（once_per_turn 按栈顶 iid / once_per_turn_shared 按卡名）；
        效果经 DSL 解释器结算，可挂起（chooser），完成后不进弃牌区（completion="ability"）。
        """
        p = self.state.players[player]
        iid = action.iid  # type: ignore[attr-defined]
        in_play: list[InPlayPokemon] = ([p.active] if p.active else []) + list(p.bench)
        mon = next(m for m in in_play if m.current.iid == iid)
        doc = self._effect_doc(mon.current.card)
        assert doc is not None  # legal_actions 已保证特性卡有 DSL 文档
        effect_index = next(i for i, e in enumerate(doc.effects) if e.trigger == "ability_manual")
        effect = doc.effects[effect_index]
        update: dict[str, object] = {}
        if effect.limit == "once_per_turn":
            update["abilities_used_this_turn"] = p.abilities_used_this_turn | {iid}
        elif effect.limit == "once_per_turn_shared":
            update["shared_abilities_used_this_turn"] = (
                p.shared_abilities_used_this_turn | {mon.current.card.name}
            )
        if update:
            self._set_player(player, p.model_copy(update=update))
        self._emit("use_ability", player, iid=iid, name=mon.current.card.name, limit=effect.limit)
        self._run_or_suspend(player, mon.current, effect_index, start=0, completion="ability")

    def _run_or_suspend(
        self, player: int, card: CardInstance, effect_index: int,
        start: int, choice: tuple[int, ...] | None = None,
        carry: tuple[int, ...] = (), completion: str = "trainer",
        *, inner: tuple[str, str, str] | None = None, outer_cursor: int = -1,
        outer_choice: tuple[int, ...] = (), inner_done: bool = False,
        flip: bool | None = None,
        cost_discarded: tuple[int, ...] = (),
        discarded_count: int = 0,
        attacker_iid: int | None = None,
        flip_heads_count: int | None = None,
        prev_optional_done: bool | None = None,
        outer_carry: tuple[int, ...] = (),
        copy_stack: tuple[CopyFrame, ...] = (),
        copy_chain: tuple[tuple[int, str], ...] = (),
        mode: str | None = None,
    ) -> None:
        """task 108 包装层：招式效果窗口的昏厥事件缓冲进出。

        completion="attack" 的帧进入时深度 +1、退出时 -1（try/finally 覆盖一切
        出口）。冲刷有两个关口，合起来覆盖全部完成形态：
        - impl 完成段深度 1 门控冲刷（effect_end 后、排水前）——本帧窗口的昏厥
          块在触发器排水之前入流；
        - 此处深度 0 且未挂起（pending_choice 为空）冲刷——覆盖「完成段已过后
          的排水内层帧」（反伤等 completion="attack" 触发帧深度 2 完成时不冲刷，
          由最外层退到 0 在这里补冲；replay 抽查种子 300003 实证过缺此关口丢块）。
        挂起（pending_choice 非空）不冲刷，缓冲跨挂起保持，恢复后由完成段统一
        入流。嵌套顺序 = 结算发生顺序。缓冲保持在引擎实例上（非 state），克隆
        不继承（同 _in_effect 口径），choose 恢复经本包装层重新进入。
        """
        if completion == "attack":
            self._attack_defer_depth += 1
        try:
            self._run_or_suspend_impl(
                player, card, effect_index, start, choice, carry, completion,
                inner=inner, outer_cursor=outer_cursor, outer_choice=outer_choice,
                inner_done=inner_done, flip=flip, cost_discarded=cost_discarded,
                discarded_count=discarded_count, attacker_iid=attacker_iid,
                flip_heads_count=flip_heads_count,
                prev_optional_done=prev_optional_done, outer_carry=outer_carry,
                copy_stack=copy_stack, copy_chain=copy_chain, mode=mode,
            )
        finally:
            if completion == "attack":
                self._attack_defer_depth -= 1
                # 深度 0 且未挂起 = 整条 attack 链真正完成：补冲排水内层帧（深度 2
                # 完成段不冲）留下的缓冲；挂起（pending_choice 非空）保持缓冲（task 108）
                if (
                    self._attack_defer_depth == 0
                    and self.state.pending_choice is None
                ):
                    self._flush_ko_events()

    def _run_or_suspend_impl(
        self, player: int, card: CardInstance, effect_index: int,
        start: int, choice: tuple[int, ...] | None = None,
        carry: tuple[int, ...] = (), completion: str = "trainer",
        *, inner: tuple[str, str, str] | None = None, outer_cursor: int = -1,
        outer_choice: tuple[int, ...] = (), inner_done: bool = False,
        flip: bool | None = None,
        cost_discarded: tuple[int, ...] = (),
        discarded_count: int = 0,
        attacker_iid: int | None = None,
        flip_heads_count: int | None = None,
        prev_optional_done: bool | None = None,
        outer_carry: tuple[int, ...] = (),
        copy_stack: tuple[CopyFrame, ...] = (),
        copy_chain: tuple[tuple[int, str], ...] = (),
        mode: str | None = None,
    ) -> None:
        """跑效果或挂起：NeedChoice → phase="choice" + pending_choice；完成 → 按 completion 收尾。

        嵌套帧（task 020 / task 076）：inner 非空时按 inner 定位内层效果续跑
        （含 inner_done：中间层 copy 节点只回结果）。内层再传播 inner 时把父帧
        压入 copy_stack，不设层数上限。copy_chain 上已有的 (iid, 招式名) 不再可选。
        flip（task 025）：挂起冻结的掷币结果，恢复时穿透进 ctx.last_flip；
        嵌套帧内层完成恢复外层时不穿透（外层 copy 节点后接掷币门控节点的组合
        会在解释器显式 DslError——不猜，需要时再扩展多级冻结）。
        cost_discarded（task 026 WP4）：挂起冻结的 cost 段弃置 iid，恢复时穿透进
        ctx.cost_discarded_iids（同 flip 口径，嵌套帧不穿透）。
        discarded_count（task 026 WP5）：挂起冻结的前序弃置张数，恢复时穿透进
        ctx.discarded_this_effect（同 flip 口径，嵌套帧不穿透）。
        flip_heads_count（task 040 F1，D-040-1）：挂起冻结的掷币正面次数，恢复时
        穿透进 ctx.flip_heads_count（同 flip 口径，嵌套帧不穿透）。
        宝可梦检查（task 026 WP7，D-WP7-1）：完成路径在排水后、promote/main 恢复
        逻辑前检查拦截——pokemon_check_next 非 None 且 phase 为 pokemon_check/
        choice 时回 _advance_pokemon_check 继续检查推进（检查触发的效果完成不
        直接开回合/回主阶段）。
        """
        from battlefrontier.dsl.chooser import build_pending

        if inner is not None:
            # inner = (card_id, 卡名, 招式名)：CardLibrary 按 card_id 取，朴素 dict 按名取。
            # inner_done 仍跑内层文档（中间层 copy 节点靠 ctx.inner_done 短路）。
            doc = effect_doc_by_ref(self.card_effects, inner[0], inner[1])
            if doc is None:
                raise DslError(f"copy_attack 内层文档缺失：{inner[1]}（{inner[0]}）未挂载（不猜）")
            effect = next(e for e in doc.effects
                          if e.trigger == "on_attack" and e.attack == inner[2])
            effect_id = f"{card.card.name}[{card.iid}]:copy>{inner[1]}.{inner[2]}"
        else:
            doc = self._effect_doc(card.card)
            assert doc is not None  # 调用方（trainer/ability/attack）已保证文档存在
            effect = doc.effects[effect_index]
            effect_id = f"{card.card.name}[{card.iid}]:{effect.trigger}"
        ctx = ExecutionContext(
            engine=self, player=player, source=card,
            effect_id=effect_id, trigger=effect.trigger,
        )
        ctx.inner_done = inner_done
        ctx.attacker_iid = attacker_iid
        ctx.copy_chain = copy_chain
        self._in_effect = True
        try:
            need = run_effect(ctx, effect, start=start, choice=choice, carry=carry,
                              flip=flip, cost_discarded=cost_discarded,
                              discarded_count=discarded_count,
                              flip_heads_count=flip_heads_count,
                              prev_optional_done=prev_optional_done, mode=mode)
        finally:
            self._in_effect = False
        if need is not None:
            if need.inner is not None:
                donor_iid = need.inner_donor_iid
                extended = copy_chain
                if donor_iid is not None:
                    extended = copy_chain + ((donor_iid, need.inner[2]),)
                if inner is None:
                    # 第一层：outer_* 记住宣言招式的 copy 节点（task 020）
                    pending = build_pending(
                        self, player, card, effect_index, need.inner_cursor, need,
                        completion=completion, inner=need.inner,
                        outer_cursor=need.cursor, outer_choice=choice or (),
                        outer_carry=carry, copy_chain=extended,
                    )
                else:
                    # 更深一层：父帧入栈。不设层数上限（task 076，附录 A）
                    frames = list(copy_stack)
                    if not frames:
                        origin_iid = copy_chain[0][0] if copy_chain else 0
                        origin_atk = copy_chain[0][1] if copy_chain else ""
                        frames.append(CopyFrame(
                            is_origin=True, cursor=outer_cursor,
                            choice=outer_choice, carry=outer_carry,
                            donor_iid=origin_iid, attack=origin_atk,
                        ))
                    frames.append(CopyFrame(
                        card_id=inner[0], card_name=inner[1], attack=inner[2],
                        donor_iid=copy_chain[-1][0] if copy_chain else 0,
                        cursor=need.cursor, choice=choice or (), carry=carry,
                    ))
                    pending = build_pending(
                        self, player, card, effect_index, need.inner_cursor, need,
                        completion=completion, inner=need.inner,
                        outer_cursor=need.cursor, outer_choice=choice or (),
                        outer_carry=carry,
                        copy_stack=tuple(frames), copy_chain=extended,
                    )
            else:
                pending = build_pending(
                    self, player, card, effect_index, need.cursor, need,
                    completion=completion, inner=inner,
                    outer_cursor=outer_cursor, outer_choice=outer_choice,
                    outer_carry=outer_carry,
                    copy_stack=copy_stack, copy_chain=copy_chain,
                )
            self.state = self.state.model_copy(update={
                "phase": "choice", "current_player": player, "pending_choice": pending,
            })
            return
        if need is None and inner is not None and copy_stack:
            parent = copy_stack[-1]
            rest = copy_stack[:-1]
            parent_chain = copy_chain[:-1] if copy_chain else ()
            if parent.is_origin:
                self._run_or_suspend(
                    player, card, effect_index, start=parent.cursor,
                    choice=parent.choice, carry=parent.carry,
                    completion=completion, inner_done=True,
                    prev_optional_done=prev_optional_done,
                    copy_stack=rest, copy_chain=parent_chain,
                )
            else:
                self._run_or_suspend(
                    player, card, effect_index, start=parent.cursor,
                    choice=parent.choice, carry=parent.carry,
                    completion=completion, inner_done=True,
                    inner=(parent.card_id, parent.card_name, parent.attack),
                    prev_optional_done=prev_optional_done,
                    copy_stack=rest, copy_chain=parent_chain,
                )
            return
        if inner is not None and not inner_done:
            # 第一层内层完成 → 带 inner_done 恢复宣言招式的 copy 节点
            self._run_or_suspend(
                player, card, effect_index, start=outer_cursor,
                choice=outer_choice, carry=outer_carry,
                completion=completion, inner_done=True,
                prev_optional_done=prev_optional_done,
                copy_chain=copy_chain[:-1] if copy_chain else (),
            )
            return
        # 效果完成：训练家卡本体进弃牌区（规则书·训练家卡）；特性不弃置；
        # 攻击结算完毕推进对手回合（rules-manual §6：攻击后回合结束）。
        # task 108：招式效果窗口的昏厥事件冲刷点——effect_end 之后、排水/换上/
        # 回合推进之前，由最外层 attack 帧（深度 1）统一冲刷（内层触发帧缓冲
        # 保留到外层冲刷，顺序 = 结算发生顺序）；挂起路径不走本段、不冲刷。
        if completion == "attack" and self._attack_defer_depth == 1:
            self._flush_ko_events()
        if completion == "trainer":
            p = self.state.players[player]
            self._set_player(player, p.model_copy(update={"discard": p.discard + (card,)}))
        # 事件触发队列排水（task 026 WP3/WP6，用户裁决 2026-09-07）：DSL 进化路径
        # （神奇糖果 skip_stage zone="hand"）入队的 own_evolve_from_hand 与招式昏厥
        # 入队的 own_ko_by_attack 在效果全部结算完毕后统一分发——先于 promote 翻阶段；
        # 来源已不在场上 / condition 不满足则跳过排下一条（own_evolve 离场即失效；
        # own_ko_by_attack 从弃牌堆找回来源）；实际发动则交棒（被触发效果的自身完成
        # 路径递归排剩余队列 / 翻 promote / 回主阶段，本层不再执行后续收尾）
        if self.state.phase != "game_over" and self._drain_event_triggers(
            "attack" if completion == "attack" else "ability"
        ):
            return
        # 宝可梦检查内拦截（task 026 WP7，D-WP7-1）：检查阶段触发的效果
        # （雪妖女 冻结帷幕等）完成/挂起恢复后回到检查推进（排水→统一昏厥结算
        # →下一回合），不走下方 promote/main 恢复逻辑
        if (
            self.state.pokemon_check_next is not None
            and self.state.phase in ("pokemon_check", "choice")
        ):
            self.state = self.state.model_copy(update={
                "pending_choice": None, "phase": "pokemon_check",
            })
            self._advance_pokemon_check()
            return
        # 效果内昏厥的推迟换上（task 026 WP2，D-WP2-1/2）：队列非空 → 统一进 promote
        # 阶段；ability/trainer/stadium 完成后回效果方主阶段（resume_after_promotes），
        # attack 不设 resume——置 turn_after_promote=防守方（攻击已消耗回合；
        # 普通昏厥换上=防守方与默认口径一致；自我昏厥换上后回合权归对手——
        # 2026-09-19 主会话复核批准口径，无独立 D 编号）
        if self.state.phase != "game_over" and self.state.promote_queue:
            update: dict[str, object] = {
                "phase": "promote",
                "current_player": self.state.promote_queue[0],
                "pending_choice": None,
            }
            if completion in ("ability", "trainer", "stadium"):
                update["resume_after_promotes"] = (player, "main")
            elif completion == "attack" and self.state.turn_after_promote is None:
                # 攻击已消耗回合：换上后回合权归防守方（普通昏厥换上=防守方与默认
                # 口径一致；自我昏厥换上后归对手——2026-09-19 主会话复核批准口径）；
                # own_ko_by_attack 触发路径发动时已预置（D-WP6-6 归被攻击方）——不覆盖
                update["turn_after_promote"] = 1 - player
            self.state = self.state.model_copy(update=update)
            return
        # 效果内若已终局（game_over）或翻上换阶段（bounce 直接翻），不覆盖其阶段。
        if self.state.phase in ("main", "choice"):
            if completion == "attack":
                self.state = self.state.model_copy(update={"pending_choice": None})
                self._on_turn_end(player)
                # 失效缩减复查（task 026 WP6 零之大空洞，D-WP6-2 触点②③：
                # transform/bounce/昏厥等离场在效果结算完毕后统一复查——沿用
                # bench_shrink 挂起-恢复机制；check_knockouts 触点①经本路径覆盖，
                # 效果中途不翻阶段）——超容方缩减完成后进宝可梦检查再开对手回合
                if self._check_bench_shrink(first=None, resume=(1 - player, "begin_turn")):
                    return
                # 宝可梦检查（task 026 WP7，D-WP7-1）：攻击后回合结束统一插入
                self._start_pokemon_check(player)
            else:
                self.state = self.state.model_copy(update={"pending_choice": None})
                # 同上（D-WP6-2）：trainer/ability/stadium 完成后回效果方主阶段前复查
                if self._check_bench_shrink(first=None, resume=(player, "main")):
                    return
                self.state = self.state.model_copy(update={"phase": "main"})
        else:
            self.state = self.state.model_copy(update={"pending_choice": None})

    def _resolve_choose_names(self, pc: PendingChoice, choices: tuple[int, ...]) -> list[str]:
        """choose 事件的选中项名称解析（task 022 决策聚合数据源）。

        卡 iid 扫描双方全区域；opponent_active_attack 池的元素是招式索引，
        解析为对手战斗场招式名（rules：复制招式选择公开信息）。
        """
        if pc.pool == "opponent_active_attack":
            opp_active = self.state.players[1 - pc.player].active
            attacks = opp_active.current.card.attacks if opp_active else ()
            return [attacks[i].name for i in choices if i < len(attacks)]
        if pc.mode_options:
            # 模式二选一（task 139 choose_mode）：choices = 冻结模式池内下标，
            # 解析为模式名（决策聚合数据源）
            return [pc.mode_options[i] for i in choices if i < len(pc.mode_options)]
        names: dict[int, str] = {}
        for p in self.state.players:
            for c in (*p.deck, *p.hand, *p.discard, *p.prizes):
                names[c.iid] = c.card.name
            for mon in ([p.active] if p.active else []) + list(p.bench):
                for c in (*mon.stack, *mon.attached_energy):
                    names[c.iid] = c.card.name
                if mon.attached_tool is not None:
                    names[mon.attached_tool.iid] = mon.attached_tool.card.name
        return [names.get(i, f"#{i}") for i in choices]

    def _do_choose(self, player: int, action: Action) -> None:
        """chooser 恢复：带选择结果从挂起游标续跑效果（PRD §5.2；嵌套帧 task 020）。

        恢复前落 choose 决策事件（task 022，PRD §5.4/§9 决策聚合数据源）：
        effect_id / 来源卡 / 池 / 选中 iids + 名称；嵌套帧 effect_id 含 copy> 标注。
        """
        pc = self.state.pending_choice
        assert pc is not None  # legal_actions 已保证 phase="choice" 才有 choose
        if pc.inner is not None:
            effect_id = f"{pc.source.card.name}[{pc.source.iid}]:copy>{pc.inner[1]}.{pc.inner[2]}"
        else:
            doc = self._effect_doc(pc.source.card)
            assert doc is not None  # 挂起时文档存在（同一对局内库不变）
            trigger = doc.effects[pc.effect_index].trigger
            effect_id = f"{pc.source.card.name}[{pc.source.iid}]:{trigger}"
        self._emit("choose", player, effect_id=effect_id, card=pc.source.card.name,
                   pool=pc.pool, chosen=list(action.choices),
                   chosen_names=self._resolve_choose_names(pc, action.choices))
        self.state = self.state.model_copy(update={"pending_choice": None})
        # 模式二选一（task 139 choose_mode）：模式选择挂起的 pc.mode 为 None
        # （挂起时未选定）——按冻结池下标解析出模式名穿透进恢复帧；模式内
        # 节点挂起的 pc.mode 已冻结选定名，原样穿透（同 flip 口径）
        mode = pc.mode
        if mode is None and pc.mode_options:
            if len(action.choices) != 1 or not (
                0 <= action.choices[0] < len(pc.mode_options)
            ):
                raise DslError(
                    f"模式选择恢复需要恰好 1 个合法池内下标（收到 {action.choices!r}，"
                    f"池 {pc.mode_options!r}；不猜）"
                )
            mode = pc.mode_options[action.choices[0]]
        self._run_or_suspend(player, pc.source, pc.effect_index,
                             start=pc.cursor, choice=action.choices,
                             carry=pc.payload, completion=pc.completion,
                             inner=pc.inner, outer_cursor=pc.outer_cursor,
                             outer_choice=pc.outer_choice, flip=pc.flip_result,
                             cost_discarded=pc.cost_discarded,
                             discarded_count=pc.discarded_count,
                             attacker_iid=pc.attacker_iid,
                             flip_heads_count=pc.flip_heads_count,
                             prev_optional_done=pc.prev_optional_done,
                             outer_carry=pc.outer_carry,
                             copy_stack=pc.copy_stack, copy_chain=pc.copy_chain,
                             mode=mode)

    def _begin_turn(self, player: int, first_turn: bool = False) -> None:
        """回合开始：重置回合标记 → 抽牌（牌库空判负，规则书·胜负判定）。

        【rules-manual §1.1】登场/进化锁定在各自第一回合不清除：setup 放置的
        宝可梦视为刚登场，双方第一回合（turn==1）均不可进化，第二回合起解锁。
        """
        turn = 1 if first_turn else self.state.turn + (1 if player == self.state.first_player else 0)
        p = self.state.players[player]
        p = p.model_copy(update={
            "energy_attached_this_turn": False,
            "supporter_played_this_turn": False,
            "retreated_this_turn": False,
            "stadium_played_this_turn": False,
            "stadium_used_this_turn": False,
            "abilities_used_this_turn": frozenset(),
            "shared_abilities_used_this_turn": frozenset(),
            "attacks_used_last_own_turn": p.attacks_used_this_turn,
            "attacks_used_this_turn": frozenset(),
            **({} if turn == 1 else {
                "entered_play_this_turn": frozenset(),
                "evolved_this_turn": frozenset(),
            }),
        })
        self._set_player(player, p)
        self.state = self.state.model_copy(update={
            "turn": turn, "current_player": player, "phase": "draw",
            # 检查进行中标记清零（task 026 WP7：正常路径进本函数前已清；
            # 此处兜底防泄漏——回合开始即无未完结检查）
            "pokemon_check_next": None,
        })
        # 攻击冷却解禁（task 026 WP4 裁决 2）：攻击于 turn N → 下个自己回合（N+1）
        # 仍锁 → N+2 回合开始解禁（turn 仅在先攻方回合开始递增）
        p = self.state.players[player]
        if any(
            m.attack_lock_turn is not None and turn - m.attack_lock_turn >= 2
            for m in ([p.active] if p.active else []) + list(p.bench)
        ):
            def _unlock(mon: InPlayPokemon) -> InPlayPokemon:
                if mon.attack_lock_turn is not None and turn - mon.attack_lock_turn >= 2:
                    return mon.model_copy(update={
                        "attack_locks": (), "attack_lock_turn": None,
                        "attack_lock_all": False,
                    })
                return mon

            self._set_player(player, p.model_copy(update={
                "active": _unlock(p.active) if p.active else None,
                "bench": tuple(_unlock(m) for m in p.bench),
            }))
        if not p.deck:
            self._emit("deck_out", player)
            self._game_over(winner=1 - player, reason="deck_out")
            return
        p = self.state.players[player]
        self._set_player(player, p.model_copy(update={
            "hand": p.hand + p.deck[:1], "deck": p.deck[1:],
        }))
        self._emit("draw", player, iid=p.deck[0].iid, name=p.deck[0].card.name)
        self.state = self.state.model_copy(update={"phase": "main"})

    def _game_over(self, winner: int | None, reason: str, is_draw: bool = False) -> None:
        self.state = self.state.model_copy(update={
            "phase": "game_over", "winner": winner, "is_draw": is_draw,
            # 检查进行中标记清零（task 026 WP7：终局即无未完结检查）
            "pokemon_check_next": None,
        })
        self._emit("game_over", winner, reason=reason, is_draw=is_draw)

    def force_draw(self, reason: str) -> None:
        """死循环保护等强制判平入口（上限值由调用方配置）。"""
        self._emit(reason, None)
        self._game_over(winner=None, reason=reason, is_draw=True)
