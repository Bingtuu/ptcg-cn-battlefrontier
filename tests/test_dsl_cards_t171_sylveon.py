"""单卡 DSL 测试（task 171 Step 2）：仙子伊布ex——从 cards/ 真实文件装载。

仙子伊布ex（CSV9C-090 档，4 张同文 H 标）：
「魔法魅惑 160」——下一个对手的回合，受到该招式影响的宝可梦所使用的招式伤害 -100。
「天使石」——选择对手 2 只备战，连同身上所有卡放回牌库并重洗；上一个自己的回合
使用过同名招式则无法使用。
"""

from pathlib import Path

from helpers import basic, engine_at, in_play, inst, main_state
from test_confusion import confused_engine

from battlefrontier.dsl.loader import load_card_doc
from battlefrontier.engine.actions import Action
from battlefrontier.engine.state import (
    AttackDef,
    CardDef,
    SpecialCondition,
)

CARDS_DIR = Path(__file__).parent.parent / "cards"

DOC = load_card_doc(CARDS_DIR / "仙子伊布ex.yml")

SYLVEON_IDS = ("CSV9C-090", "CSV9.5C-076", "CSV9.5C-233", "CSV9.5C-234")


def sylveon_card() -> CardDef:
    return CardDef(
        card_id="CSV9C-090", name="仙子伊布ex", supertype="pokemon",
        hp=270, stage=1, evolves_from="伊布", energy_type="超", rule_box="ex",
        attacks=(
            AttackDef(name="魔法魅惑", cost=("无",), damage=160,
                      effect_text="在下一个对手的回合，受到这个招式影响的宝可梦所使用的招式的伤害「-100」。"),
            AttackDef(name="天使石", cost=("无",), damage=None,
                      effect_text="选择对手的2只备战宝可梦，将那2只宝可梦，以及放于其身上的所有卡牌，放回牌库并重洗牌库。"),
        ),
        retreat_cost=2,
    )


def foe_card(name: str = "靶兽", *, hp: int = 300, damage: int = 150) -> CardDef:
    return CardDef(
        card_id=f"stub-{name}", name=name, supertype="pokemon",
        hp=hp, stage=0, energy_type="无",
        attacks=(AttackDef(name="打击", cost=("无",), damage=damage),),
        retreat_cost=1,
    )


def game(*, p0_active=None, p1_active=None, p1_bench=(), p0_bench=(),
         p1_deck=None, extra_docs=None, turn=2, current=0):
    state = main_state()
    p0 = state.players[0].model_copy(update={
        "active": p0_active or in_play(1, sylveon_card(), energies=2),
        "bench": p0_bench,
    })
    p1_update = {
        "active": p1_active or in_play(2, foe_card(), energies=1),
        "bench": p1_bench,
    }
    if p1_deck is not None:
        p1_update["deck"] = p1_deck
    p1 = state.players[1].model_copy(update=p1_update)
    e = engine_at(state.model_copy(update={
        "players": (p0, p1), "turn": turn, "current_player": current,
    }))
    docs = {"仙子伊布ex": DOC}
    docs.update(extra_docs or {})
    e.card_effects = docs
    return e


def attack_names(engine, player: int) -> set[str]:
    active = engine.state.players[player].active
    names = set()
    for action in engine.legal_actions(player):
        if action.kind == "attack":
            names.add(active.current.card.attacks[action.attack_index].name)
    return names


# ── 挂载 ────────────────────────────────────────────────────────────────


def test_仙子伊布ex_只挂四张同文印刷() -> None:
    assert DOC.card.name_group == "仙子伊布ex"
    assert DOC.card.card_ids == SYLVEON_IDS
    assert "30thC-059" not in DOC.card.card_ids
    attacks = {e.attack for e in DOC.effects if e.trigger == "on_attack"}
    assert attacks == {"魔法魅惑", "天使石"}
    angel = next(e for e in DOC.effects if e.attack == "天使石")
    assert angel.usage_gate == "same_name_unused_last_own_turn"


# ── 魔法魅惑 / R1 / R2 / 复制招式 ────────────────────────────────────────


def test_魔法魅惑_160伤害并给对手战斗场挂出伤减100() -> None:
    e = game()
    e.apply(0, Action(kind="attack", attack_index=0))
    foe = e.state.players[1].active
    assert foe.damage == 160
    assert foe.dealt_attack_mod is not None
    assert foe.dealt_attack_mod[3] == 100


def test_魔法魅惑_下个对手回合招式伤害减100() -> None:
    e = game(p1_active=in_play(2, foe_card(damage=150), energies=1))
    e.apply(0, Action(kind="attack", attack_index=0))
    e.apply(1, Action(kind="attack", attack_index=0))
    assert e.state.players[0].active.damage == 50  # 150 - 100


def test_魔法魅惑_减伤下限0() -> None:
    e = game(p1_active=in_play(2, foe_card(damage=40), energies=1))
    e.apply(0, Action(kind="attack", attack_index=0))
    e.apply(1, Action(kind="attack", attack_index=0))
    assert e.state.players[0].active.damage == 0


def test_魔法魅惑_R1_伤害被免疫仍挂减100() -> None:
    """R1：原文是「受到这个招式影响」，伤害归零仍挂 -100。"""
    shielded = in_play(2, foe_card(hp=300, damage=150), energies=1).model_copy(
        update={"attack_shield": (2, 1, 2, None, (), 200)},
    )
    e = game(p1_active=shielded)
    e.apply(0, Action(kind="attack", attack_index=0))
    foe = e.state.players[1].active
    assert foe.damage == 0
    assert foe.dealt_attack_mod is not None
    e.apply(1, Action(kind="attack", attack_index=0))
    assert e.state.players[0].active.damage == 50


def test_魔法魅惑_R2_撤退与进化保留标记() -> None:
    bench_foe = in_play(3, foe_card("备战靶"), energies=1)
    e = game(p1_bench=(bench_foe,))
    e.apply(0, Action(kind="attack", attack_index=0))
    e.apply(1, Action(kind="retreat", bench_index=0))
    retreated = next(m for m in e.state.players[1].bench if m.current.iid == 2)
    assert retreated.dealt_attack_mod is not None
    evo = CardDef(
        card_id="stub-靶兽进化", name="靶兽进化", supertype="pokemon",
        hp=320, stage=1, evolves_from="靶兽", energy_type="无",
        attacks=(AttackDef(name="打击", cost=("无",), damage=150),),
        retreat_cost=1,
    )
    p1 = e.state.players[1]
    e.state = e.state.model_copy(update={
        "players": (e.state.players[0], p1.model_copy(update={
            "hand": p1.hand + (inst(80, evo),),
        })),
        "current_player": 1, "phase": "main",
    })
    e.apply(1, Action(kind="evolve", iid=80, target_iid=2))
    evolved = next(m for m in e.state.players[1].bench if m.current.iid == 80)
    assert evolved.dealt_attack_mod is not None


def test_魔法魅惑_R2_回手标记消失() -> None:
    from battlefrontier.dsl import parse_card_doc

    bounce_doc = parse_card_doc("""
card:
  name_group: 回手杖
effects:
  - trigger: on_play
    actions:
      - {action: bounce, selector: own_pokemon_in_play, choose: 1}
""")
    e = game(extra_docs={"回手杖": bounce_doc})
    e.apply(0, Action(kind="attack", attack_index=0))
    marked = e.state.players[1].active
    assert marked.dealt_attack_mod is not None
    trainer = CardDef(card_id="stub-回手杖", name="回手杖", supertype="trainer",
                      trainer_subtype="物品")
    bench = in_play(3, foe_card("备战靶"), energies=1)
    p1 = e.state.players[1].model_copy(update={
        "hand": (inst(90, trainer),),
        "bench": (bench,),
    })
    e.state = e.state.model_copy(update={
        "players": (e.state.players[0], p1),
        "current_player": 1, "phase": "main",
    })
    e.card_effects = {"仙子伊布ex": DOC, "回手杖": bounce_doc}
    e.apply(1, Action(kind="play_trainer", iid=90))
    if e.state.phase == "choice":
        e.apply(1, Action(kind="choose", choices=(2,)))
    remaining = ([e.state.players[1].active] if e.state.players[1].active else []) + list(
        e.state.players[1].bench)
    assert all(m.dealt_attack_mod is None for m in remaining)
    assert any(c.iid == 2 for c in e.state.players[1].hand)


def test_魔法魅惑_复制招式伤害同样减100() -> None:
    from battlefrontier.dsl import parse_card_doc

    copy_doc = parse_card_doc("""
card:
  name_group: 复制手
effects:
  - trigger: on_attack
    attack: 复制
    actions:
      - {action: copy_attack, selector: own_bench_attack, choose: 1}
""")
    copier = CardDef(
        card_id="stub-复制手", name="复制手", supertype="pokemon",
        hp=300, stage=0, energy_type="无",
        attacks=(AttackDef(name="复制", cost=("无",), damage=None),),
        retreat_cost=1,
    )
    donor = in_play(9, foe_card("供体", damage=150), energies=1)
    e = game(
        p1_active=in_play(2, copier, energies=1),
        p1_bench=(donor,),
        extra_docs={"复制手": copy_doc},
    )
    # 先让仙子伊布ex 把复制手标上 -100，再让复制手复制备战供体白板 150
    e.apply(0, Action(kind="attack", attack_index=0))
    e.apply(1, Action(kind="attack", attack_index=0))
    assert e.state.phase == "choice"
    e.apply(1, Action(kind="choose", choices=(9,)))
    e.apply(1, Action(kind="choose", choices=(0,)))
    assert e.state.players[0].active.damage == 50  # 150 - 100


def test_魔法魅惑_再下一回合失效() -> None:
    e = game(p1_active=in_play(2, foe_card(damage=80), energies=1))
    e.apply(0, Action(kind="attack", attack_index=0))
    e.apply(1, Action(kind="attack", attack_index=0))
    assert e.state.players[0].active.damage == 0  # 80 - 100 → 0
    assert e.state.players[1].active.dealt_attack_mod is None
    e.apply(0, Action(kind="end_turn"))
    e.apply(1, Action(kind="attack", attack_index=0))
    assert e.state.players[0].active.damage == 80


# ── 天使石 / R3 / R4 ────────────────────────────────────────────────────


def _bench_pair():
    a = in_play(3, foe_card("备战甲"), energies=1)
    b = in_play(4, foe_card("备战乙"), energies=0)
    tool = inst(70, CardDef(card_id="stub-道具", name="道具", supertype="trainer",
                            trainer_subtype="宝可梦道具"))
    a = a.model_copy(update={"attached_tool": tool})
    return a, b


def test_天使石_选2只备战连同附着回对手牌库并重洗() -> None:
    a, b = _bench_pair()
    extra = in_play(5, foe_card("备战丙"))
    deck_before = tuple(inst(300 + i, basic("小火龙")) for i in range(6))
    e = game(p1_bench=(a, b, extra), p1_deck=deck_before)
    e.apply(0, Action(kind="attack", attack_index=1))
    assert e.state.phase == "choice"
    pc = e.state.pending_choice
    assert pc.pool == "opponent_bench"
    assert set(pc.pool_iids) == {3, 4, 5}
    assert pc.min_choose == 2 and pc.max_choose == 2
    e.apply(0, Action(kind="choose", choices=(3, 4)))
    p1 = e.state.players[1]
    assert {m.current.iid for m in p1.bench} == {5}
    returned = {3, 4, 70} | {c.iid for c in a.attached_energy}
    # 攻击结束后对手回合开始会抽 1 张，回库的牌可能已在手牌
    assert returned <= {c.iid for c in p1.deck} | {c.iid for c in p1.hand}
    assert p1.discard == ()
    assert any(ev.kind == "effect_primitive" and ev.detail.get("action") == "shuffle_deck"
               for ev in e.events)
    # 回库不是昏厥，不拿奖赏
    assert len(e.state.players[0].prizes) == 6


def test_天使石_R3_备战1只仍可宣言并回库该1只() -> None:
    only = in_play(3, foe_card("独苗"), energies=1)
    e = game(p1_bench=(only,))
    assert "天使石" in attack_names(e, 0)
    e.apply(0, Action(kind="attack", attack_index=1))
    if e.state.phase == "choice":
        e.apply(0, Action(kind="choose", choices=(3,)))
    p1 = e.state.players[1]
    assert p1.bench == ()
    assert 3 in {c.iid for c in p1.deck}


def test_天使石_R3_备战0只该段noop仍可宣言() -> None:
    e = game(p1_bench=())
    assert "天使石" in attack_names(e, 0)
    deck_before = e.state.players[1].deck
    e.apply(0, Action(kind="attack", attack_index=1))
    assert e.state.phase == "main" or e.state.current_player == 1
    assert e.state.players[1].bench == ()
    assert e.state.players[1].active is not None
    # 0 只时回库段 no-op；对手回合开始抽 1 张，牌库+手牌合计不变
    p1 = e.state.players[1]
    assert len(p1.deck) + len(p1.hand) == len(deck_before)


def test_天使石_上个自己回合用过则本回合不可宣言() -> None:
    a, b = _bench_pair()
    extra = in_play(5, foe_card("备战丙"))
    e = game(p1_bench=(a, b, extra))
    e.apply(0, Action(kind="attack", attack_index=1))
    e.apply(0, Action(kind="choose", choices=(3, 4)))
    # 对手回合
    e.apply(1, Action(kind="end_turn"))
    assert e.state.current_player == 0
    assert "天使石" not in attack_names(e, 0)
    assert "魔法魅惑" in attack_names(e, 0)
    e.apply(0, Action(kind="end_turn"))
    e.apply(1, Action(kind="end_turn"))
    assert "天使石" in attack_names(e, 0)


def test_天使石_换上另一只仙子伊布ex仍受玩家级冷却() -> None:
    a, b = _bench_pair()
    extra = in_play(5, foe_card("备战丙"))
    other = in_play(8, sylveon_card(), energies=2)
    e = game(p1_bench=(a, b, extra), p0_bench=(other,))
    e.apply(0, Action(kind="attack", attack_index=1))
    e.apply(0, Action(kind="choose", choices=(3, 4)))
    e.apply(1, Action(kind="end_turn"))
    e.apply(0, Action(kind="retreat", bench_index=0))
    assert e.state.players[0].active.current.iid == 8
    assert "天使石" not in attack_names(e, 0)


def test_天使石_R4_混乱反面不记入冷却() -> None:
    a, b = _bench_pair()
    extra = in_play(5, foe_card("备战丙"))
    confused = in_play(1, sylveon_card(), energies=2).model_copy(
        update={"conditions": frozenset({SpecialCondition.CONFUSED})},
    )
    state_engine = game(p0_active=confused, p1_bench=(a, b, extra))
    e = confused_engine(state_engine.state, heads=False)
    e.card_effects = {"仙子伊布ex": DOC}
    e.apply(0, Action(kind="attack", attack_index=1))
    # 混乱反面：招式失败，不算使用
    e.apply(1, Action(kind="end_turn"))
    assert "天使石" in attack_names(e, 0)
