"""task 171 Step 2 真实库回归：v2 池因同名异文收紧而掉出的两张卡。

宝可装置3.0 CSV10.5C-081 与既有 G 标档只差「之后」后的一个逗号，须拆档。
索财灵 SVP-105「呼朋引伴」与「小使者」「连掷硬币」不是同一文本，须拆档。
"""

from pathlib import Path

from helpers import basic, engine_at, in_play, inst, main_state

from battlefrontier.dsl.loader import load_card_dir, load_card_doc
from battlefrontier.engine.actions import Action
from battlefrontier.engine.state import AttackDef, CardDef, Supertype
from battlefrontier.runner.coverage import classify_dsl

CARDS_DIR = Path(__file__).parent.parent / "cards"


def item_card(name: str) -> CardDef:
    return CardDef(card_id=f"stub-{name}", name=name, supertype="trainer",
                   trainer_subtype="物品")


def _trainer(cid: str, name: str) -> CardDef:
    return CardDef(card_id=cid, name=name, supertype=Supertype.TRAINER,
                   trainer_subtype="物品")


def _gimmighoul(cid: str, *, effect_text: str) -> CardDef:
    return CardDef(
        card_id=cid, name="索财灵", supertype=Supertype.POKEMON,
        hp=70, stage=0, energy_type="超",
        attacks=(
            AttackDef(name="呼朋引伴", cost=("无",), damage=None,
                      effect_text=effect_text),
            AttackDef(name="推打", cost=("无", "无"), damage=20),
        ),
        retreat_cost=2,
    )


def test_宝可装置30_拆档挂载_CSV10_5C_081与SVP_484() -> None:
    lib = load_card_dir(CARDS_DIR)
    doc = load_card_doc(CARDS_DIR / "宝可装置3.0-之后加入手牌.yml")
    assert doc.card.name_group == "宝可装置3.0"
    assert set(doc.card.card_ids) == {"CSV10.5C-081", "SVP-484"}
    assert classify_dsl("CSV10.5C-081", "宝可装置3.0", lib,
                        _trainer("CSV10.5C-081", "宝可装置3.0")) == "covered"
    assert classify_dsl("SVP-484", "宝可装置3.0", lib,
                        _trainer("SVP-484", "宝可装置3.0")) == "covered"
    # 既有 G 标档仍精确挂载，不把逗号异文并进去
    old = load_card_doc(CARDS_DIR / "宝可装置3.0.yml")
    assert "CSV10.5C-081" not in old.card.card_ids
    assert "SVP-484" not in old.card.card_ids
    assert classify_dsl("CSV2C-113", "宝可装置3.0", lib,
                        _trainer("CSV2C-113", "宝可装置3.0")) == "covered"
    # 未挂载的同名训练家印刷不得因同名放行
    other = _trainer("CSV0C-999", "宝可装置3.0")
    assert classify_dsl("CSV0C-999", "宝可装置3.0", lib, other) == "no_doc"


def test_索财灵_呼朋引伴_只挂SVP_105() -> None:
    lib = load_card_dir(CARDS_DIR)
    doc = load_card_doc(CARDS_DIR / "索财灵-呼朋引伴.yml")
    assert doc.card.name_group == "索财灵"
    assert doc.card.card_ids == ("SVP-105",)
    card = _gimmighoul(
        "SVP-105",
        effect_text="选择自己牌库中的1张【基础】宝可梦，放于备战区。并重洗牌库。",
    )
    assert classify_dsl("SVP-105", "索财灵", lib, card) == "covered"
    # 既有两档不挂这张
    assert "SVP-105" not in load_card_doc(CARDS_DIR / "索财灵-小使者.yml").card.card_ids
    assert "SVP-105" not in load_card_doc(CARDS_DIR / "索财灵-连掷硬币.yml").card.card_ids
    # 其他有效果的同名异文仍阻断
    other = _gimmighoul("SVP-999", effect_text="抛掷硬币直到出现反面。")
    assert classify_dsl("SVP-999", "索财灵", lib, other) == "no_doc"


def test_呼朋引伴_检索1张基础宝可梦放于备战并重洗() -> None:
    doc = load_card_doc(CARDS_DIR / "索财灵-呼朋引伴.yml")
    card = CardDef(
        card_id="stub-索财灵", name="索财灵", supertype="pokemon",
        hp=70, stage=0, energy_type="超",
        attacks=(AttackDef(name="呼朋引伴", cost=("无",), damage=None),
                 AttackDef(name="推打", cost=("无", "无"), damage=20)),
        retreat_cost=2,
    )
    evo = CardDef(card_id="stub-妙蛙草", name="妙蛙草", supertype="pokemon",
                  hp=90, stage=1, evolves_from="妙蛙种子",
                  attacks=(AttackDef(name="打击", cost=("无",), damage=20),))
    state = main_state()
    p0 = state.players[0].model_copy(update={
        "active": in_play(1, card, energies=1),
        "deck": (
            inst(300, basic("妙蛙种子")),
            inst(301, evo),
            inst(302, basic("小火龙")),
        ),
    })
    e = engine_at(state.model_copy(update={"players": (p0, state.players[1])}))
    e.card_effects = {"索财灵": doc}
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.phase == "choice"
    pc = e.state.pending_choice
    assert pc.pool == "own_deck"
    assert set(pc.pool_iids) == {300, 302}  # 进化宝可梦不进池
    e.apply(0, Action(kind="choose", choices=(300,)))
    p0 = e.state.players[0]
    assert any(m.current.iid == 300 for m in p0.bench)
    assert 300 not in {c.iid for c in p0.deck}
    assert any(ev.kind == "effect_primitive" and ev.detail.get("action") == "shuffle_deck"
               for ev in e.events)


def test_宝可装置30_拆档_检视选1支援者() -> None:
    doc = load_card_doc(CARDS_DIR / "宝可装置3.0-之后加入手牌.yml")
    supporter = CardDef(card_id="stub-支援者甲", name="支援者甲",
                        supertype="trainer", trainer_subtype="支援者")
    deck = (
        inst(100, supporter),
        inst(101, basic("妙蛙种子")),
        inst(102, basic("小火龙")),
        inst(103, basic("杰尼龟")),
        inst(104, basic("皮卡丘")),
        inst(105, basic("伊布")),
        inst(106, basic("卡比兽")),
        inst(107, basic("胖丁")),
    )
    state = main_state(p0_extra_hand=(inst(60, item_card("宝可装置3.0")),))
    p0 = state.players[0].model_copy(update={"deck": deck})
    e = engine_at(state.model_copy(update={"players": (p0, state.players[1])}))
    e.card_effects = {"宝可装置3.0": doc}
    e.apply(0, Action(kind="play_trainer", iid=60))
    pc = e.state.pending_choice
    assert pc is not None and pc.pool_iids == (100,)
    e.apply(0, Action(kind="choose", choices=(100,)))
    assert 100 in {c.iid for c in e.state.players[0].hand}
