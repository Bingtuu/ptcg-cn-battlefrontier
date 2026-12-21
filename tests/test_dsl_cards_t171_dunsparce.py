"""单卡 DSL 测试（task 171 Step 1）：土龙弟弟——从 cards/ 真实文件装载。

土龙弟弟（CSV3C-098，基础，无色）招式「找朋友」：
「选择自己牌库中的1张宝可梦，在给对手看过之后，加入手牌。并重洗牌库。」
search_deck pokemon choose=1 destination=hand + reveal + shuffle_deck。
「咬住 50」为白板固定伤害，无需 DSL 绑定。
"""

from pathlib import Path

from helpers import basic, energy, engine_at, in_play, inst, main_state

from battlefrontier.dsl.loader import load_card_doc
from battlefrontier.engine.actions import Action
from battlefrontier.engine.state import AttackDef, CardDef

CARDS_DIR = Path(__file__).parent.parent / "cards"

DOC = load_card_doc(CARDS_DIR / "土龙弟弟.yml")


def dunsparce(iid: int) -> object:
    card = CardDef(
        card_id="stub-土龙弟弟", name="土龙弟弟", supertype="pokemon",
        hp=70, stage=0, energy_type="无",
        attacks=(
            AttackDef(name="找朋友", cost=("无",), damage=0),
            AttackDef(name="咬住", cost=("无", "无", "无"), damage=50),
        ),
        retreat_cost=1,
    )
    return in_play(iid, card, energies=1)


def friend_game(*, deck: tuple) -> object:
    state = main_state()
    p0 = state.players[0].model_copy(update={
        "active": dunsparce(1),
        "deck": deck,
    })
    e = engine_at(state.model_copy(update={"players": (p0, state.players[1])}))
    e.card_effects = {"土龙弟弟": DOC}
    return e


def test_土龙弟弟_挂载印刷() -> None:
    """G 标「找朋友」同文 3 印刷精确挂载；其余异文印刷不入本档。"""
    assert DOC.card.name_group == "土龙弟弟"
    assert DOC.card.card_ids == ("CSV3C-098", "CSVH3aC-002", "CSVM2cC-008")
    effect = DOC.effects[0]
    assert effect.trigger == "on_attack" and effect.attack == "找朋友"


def test_找朋友_检索1张宝可梦加入手牌并重洗() -> None:
    pokemon = basic("妙蛙种子")
    deck = (
        inst(300, pokemon),
        inst(301, energy()),
        inst(302, basic("小火龙")),
        inst(303, energy()),
    )
    e = friend_game(deck=deck)
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.phase == "choice"
    pc = e.state.pending_choice
    assert pc.pool == "own_deck"
    assert set(pc.pool_iids) == {300, 302}  # 能量不进检索池
    assert pc.min_choose == 0 and pc.max_choose == 1
    e.apply(0, Action(kind="choose", choices=(300,)))
    p0 = e.state.players[0]
    assert 300 in {c.iid for c in p0.hand}
    assert 300 not in {c.iid for c in p0.deck}
    assert len(p0.deck) == 3
    assert any(ev.kind == "effect_primitive" and ev.detail.get("action") == "shuffle_deck"
               for ev in e.events)
    assert any(ev.kind == "effect_primitive" and ev.detail.get("action") == "reveal"
               for ev in e.events)


def test_找朋友_牌库无宝可梦_空结算仍重洗不崩() -> None:
    deck = tuple(inst(300 + i, energy()) for i in range(6))
    e = friend_game(deck=deck)
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.phase == "main"
    assert e.state.pending_choice is None
    p0 = e.state.players[0]
    assert len(p0.deck) == 6
    assert all(c.card.supertype == "energy" for c in p0.deck)
    assert any(ev.kind == "effect_primitive" and ev.detail.get("action") == "shuffle_deck"
               for ev in e.events)
