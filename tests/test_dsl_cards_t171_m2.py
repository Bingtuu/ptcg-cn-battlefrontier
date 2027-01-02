"""task 171 M2：10 份纯 YAML 卡档（15 印刷）挂载、反向门禁与招式行为。

主路径不依赖真实数据库。引擎按 card_id 精确取文档，行为测试注入
load_card_dir 返回的 CardLibrary，不用按名 doc_of。
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from helpers import basic, energy, engine_at, in_play, inst, main_state
from resource_guards import requires_local_db

from battlefrontier.dsl.loader import load_card_dir, load_card_doc
from battlefrontier.engine.actions import Action
from battlefrontier.engine.rng import RandomSource
from battlefrontier.engine.state import (
    AttackDef,
    CardDef,
    InPlayPokemon,
    SpecialCondition,
    Supertype,
)
from battlefrontier.report.swap_search import dsl_reject_reason
from battlefrontier.runner.coverage import (
    _is_pure_vanilla,
    classify_dsl,
    side_coverage,
    strict_violations,
)

CARDS_DIR = Path(__file__).parent.parent / "cards"

HEADS = next(s for s in range(40) if RandomSource(s).flip_coin())
TAILS = next(s for s in range(40) if not RandomSource(s).flip_coin())

# 文件名 → (name_group, card_ids)
MOUNTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "波克比-撒娇之声.yml": ("波克比", ("CSV4C-045",)),
    "未知图腾-神秘信号.yml": ("未知图腾", ("30thC-060",)),
    "月亮伊布ex-月亮幻影.yml": ("月亮伊布ex", ("CSV9.5C-104", "CSV9.5C-239", "SVP-298")),
    "波克基古-吸取之吻.yml": ("波克基古", ("CSV9C-074",)),
    "路卡利欧-波导弹.yml": ("路卡利欧", ("30thP-040", "30thC-069")),
    "阿响的树才怪-包围.yml": ("阿响的树才怪", ("CSV10C-101",)),
    "小火龙-高温冲撞.yml": ("小火龙", ("CSV5C-014", "SVP-098")),
    "小火龙-火花.yml": ("小火龙", ("SVP-067", "SVP-070")),
    "土龙弟弟-交替.yml": ("土龙弟弟", ("CSV10C-178",)),
    "索财灵-多走走.yml": ("索财灵", ("30thC-067",)),
}

TARGET_IDS = tuple(cid for _, ids in MOUNTS.values() for cid in ids)


def lib():
    return load_card_dir(CARDS_DIR)


def typed_energy(iid: int, energy_type: str | None) -> object:
    if energy_type is None or energy_type == "无":
        return inst(iid, energy())
    return inst(iid, energy(f"{energy_type}能量", energy_type))


def with_energies(mon: InPlayPokemon, types: tuple[str, ...]) -> InPlayPokemon:
    iid = mon.current.iid
    attached = tuple(typed_energy(9000 + iid * 10 + j, t) for j, t in enumerate(types))
    return mon.model_copy(update={"attached_energy": attached})


def poke(
    card_id: str,
    name: str,
    *,
    hp: int,
    attacks: tuple[AttackDef, ...],
    energy_type: str | None = None,
    stage: int = 0,
    evolves_from: str | None = None,
    retreat: int = 1,
    weakness: str | None = None,
    resistance: str | None = None,
    rule_box: str | None = None,
    is_tera: bool = False,
    has_ability: bool = False,
) -> CardDef:
    return CardDef(
        card_id=card_id, name=name, supertype=Supertype.POKEMON,
        hp=hp, stage=stage, evolves_from=evolves_from, energy_type=energy_type,
        attacks=attacks, retreat_cost=retreat, weakness=weakness,
        resistance=resistance, rule_box=rule_box, is_tera=is_tera,
        has_ability=has_ability,
    )


def foe(*, hp: int = 300, weakness: str | None = None, damage: int = 20,
        attacks: tuple[AttackDef, ...] | None = None) -> CardDef:
    return poke(
        "stub-靶兽", "靶兽", hp=hp, energy_type="无", weakness=weakness,
        attacks=attacks or (AttackDef(name="打击", cost=("无",), damage=damage),),
    )


def game(
    attacker: CardDef,
    *,
    energy_types: tuple[str, ...],
    p1_active: InPlayPokemon | None = None,
    p1_bench: tuple = (),
    p0_bench: tuple = (),
    p1_hand: tuple | None = None,
    p0_deck: tuple | None = None,
    p0_damage: int = 0,
    seed: int = 0,
):
    state = main_state()
    active = with_energies(in_play(1, attacker), energy_types)
    if p0_damage:
        active = active.model_copy(update={"damage": p0_damage})
    p0_update: dict = {"active": active, "bench": p0_bench}
    if p0_deck is not None:
        p0_update["deck"] = p0_deck
    p0 = state.players[0].model_copy(update=p0_update)
    p1_update: dict = {
        "active": p1_active or in_play(2, foe(), energies=1),
        "bench": p1_bench,
    }
    if p1_hand is not None:
        p1_update["hand"] = p1_hand
    p1 = state.players[1].model_copy(update=p1_update)
    e = engine_at(state.model_copy(update={"players": (p0, p1)}))
    e.card_effects = lib()
    e.rng = RandomSource(seed)
    return e


def choose_if_needed(engine, player: int, choices: tuple[int, ...]) -> None:
    if engine.state.phase == "choice":
        engine.apply(player, Action(kind="choose", choices=choices))


def id_occurrences(library) -> Counter:
    counts: Counter = Counter()
    seen: set[int] = set()
    for doc in library.values():
        if id(doc) in seen:
            continue
        seen.add(id(doc))
        counts.update(doc.card.card_ids)
    return counts


# ── 夹具：15 个目标印刷 ───────────────────────────────────────────────


def togepi() -> CardDef:
    return poke(
        "CSV4C-045", "波克比", hp=50, energy_type="超", weakness="钢",
        attacks=(
            AttackDef(name="撒娇之声", cost=("无",), damage=None,
                      effect_text="在不看正面的前提下选择对手1张手牌，查看该卡牌的正面后，放回对手牌库并重洗牌库。"),
            AttackDef(name="滚动冲撞", cost=("无", "无"), damage=20),
        ),
    )


def unown() -> CardDef:
    return poke(
        "30thC-060", "未知图腾", hp=80, energy_type="超", weakness="恶",
        resistance="斗",
        attacks=(
            AttackDef(name="神秘信号", cost=("超", "超"), damage=40,
                      effect_text="如果对手的宝可梦受到这个招式的伤害而【昏厥】的话，则多拿取1张奖赏卡。"),
        ),
    )


def umbreon(card_id: str = "CSV9.5C-104", *, rule_box: str | None = "ex") -> CardDef:
    return poke(
        card_id, "月亮伊布ex", hp=280, energy_type="恶", stage=1,
        evolves_from="伊布", retreat=2, weakness="草", rule_box=rule_box,
        is_tera=True,
        attacks=(
            AttackDef(name="月亮幻影", cost=("恶", "无", "无"), damage=160,
                      effect_text="令对手的战斗宝可梦陷入【混乱】状态。"),
            AttackDef(name="缟玛瑙", cost=("雷", "超", "恶"), damage=None,
                      effect_text="将这只宝可梦身上附着的所有能量放于弃牌区，自己拿取1张奖赏卡。"),
        ),
    )


def togetic() -> CardDef:
    return poke(
        "CSV9C-074", "波克基古", hp=90, energy_type="超", stage=1,
        evolves_from="波克比", weakness="钢",
        attacks=(
            AttackDef(name="吸取之吻", cost=("无", "无"), damage=30,
                      effect_text="回复这只宝可梦「30」HP。"),
        ),
    )


def lucario(card_id: str = "30thP-040") -> CardDef:
    return poke(
        card_id, "路卡利欧", hp=120, energy_type="斗", stage=1,
        evolves_from="利欧路", retreat=2, weakness="超",
        attacks=(
            AttackDef(name="波导弹", cost=("斗", "斗", "无"), damage=100,
                      effect_text="给对手的1只备战宝可梦也造成60伤害。[备战宝可梦不计算弱点、抗性。]"),
        ),
    )


def sudowoodo() -> CardDef:
    return poke(
        "CSV10C-101", "阿响的树才怪", hp=110, energy_type="斗", weakness="草",
        attacks=(
            AttackDef(name="包围", cost=("斗",), damage=20,
                      effect_text="在下一个对手的回合，受到这个招式影响的宝可梦无法撤退。"),
            AttackDef(name="试图模仿", cost=("无", "无"), damage=None,
                      effect_text="抛掷1次硬币，如果为正面，则选择对手战斗宝可梦所拥有的1个招式，作为这个招式使用。"),
        ),
    )


def charmander_heat(card_id: str = "CSV5C-014") -> CardDef:
    return poke(
        card_id, "小火龙", hp=60, energy_type="火", weakness="水",
        attacks=(
            AttackDef(name="高温冲撞", cost=("火",), damage=30,
                      effect_text="给这只宝可梦也造成10伤害。"),
        ),
    )


def charmander_ember(card_id: str = "SVP-067") -> CardDef:
    return poke(
        card_id, "小火龙", hp=70, energy_type="火", weakness="水",
        attacks=(
            AttackDef(name="火花", cost=("火", "火"), damage=40,
                      effect_text="选择这只宝可梦身上附着的1个能量，放于弃牌区。"),
        ),
    )


def dunsparce_switch() -> CardDef:
    return poke(
        "CSV10C-178", "土龙弟弟", hp=70, energy_type="无", weakness="斗",
        attacks=(
            AttackDef(name="交替", cost=("无",), damage=None,
                      effect_text="将这只宝可梦与备战宝可梦互换。"),
            AttackDef(name="冲撞", cost=("无", "无"), damage=20),
        ),
    )


def gimmighoul_walk() -> CardDef:
    return poke(
        "30thC-067", "索财灵", hp=60, energy_type="超", weakness="恶",
        resistance="斗",
        attacks=(
            AttackDef(name="多走走", cost=("无",), damage=None,
                      effect_text="抛掷1次硬币，如果为正面，则选择自己牌库中任意1张卡牌，加入手牌。并重洗牌库。"),
        ),
    )


TARGET_CARDS: dict[str, CardDef] = {
    "CSV4C-045": togepi(),
    "30thC-060": unown(),
    "CSV9.5C-104": umbreon("CSV9.5C-104", rule_box="ex"),
    "CSV9.5C-239": umbreon("CSV9.5C-239", rule_box="ex"),
    "SVP-298": umbreon("SVP-298", rule_box=None),
    "CSV9C-074": togetic(),
    "30thP-040": lucario("30thP-040"),
    "30thC-069": lucario("30thC-069"),
    "CSV10C-101": sudowoodo(),
    "CSV5C-014": charmander_heat("CSV5C-014"),
    "SVP-098": charmander_heat("SVP-098"),
    "SVP-067": charmander_ember("SVP-067"),
    "SVP-070": charmander_ember("SVP-070"),
    "CSV10C-178": dunsparce_switch(),
    "30thC-067": gimmighoul_walk(),
}


# ── 1. 逐印刷挂载 ─────────────────────────────────────────────────────


def test_m2_十档挂载与目标印刷只出现一次() -> None:
    library = lib()
    counts = id_occurrences(library)
    assert len(list(CARDS_DIR.glob("*.yml"))) == 174
    for filename, (name_group, card_ids) in MOUNTS.items():
        doc = load_card_doc(CARDS_DIR / filename)
        assert doc.card.name_group == name_group
        assert doc.card.card_ids == card_ids
        for cid in card_ids:
            assert cid in library
            assert library[cid].card.card_ids == card_ids
            assert counts[cid] == 1
    assert len(TARGET_IDS) == 15
    assert len(set(TARGET_IDS)) == 15


def test_m2_十五印刷_classify_covered_strict放行() -> None:
    library = lib()
    for cid, card in TARGET_CARDS.items():
        assert classify_dsl(cid, card.name, library, card) == "covered"
        cov = side_coverage("m2", [card], library)
        assert cov.covered and cov.covered[0].card_id == cid
        assert strict_violations([cov]) == []
        assert dsl_reject_reason(card, library) is None


def test_m2_既有挂载保持原样() -> None:
    assert load_card_doc(CARDS_DIR / "小火龙-烧光.yml").card.card_ids == (
        "151C-004", "151C-152", "CSVE1C-012", "CSVL1C-090", "CSVM1aC-001",
    )
    assert load_card_doc(CARDS_DIR / "土龙弟弟.yml").card.card_ids == (
        "CSV3C-098", "CSVH3aC-002", "CSVM2cC-008",
    )
    assert load_card_doc(CARDS_DIR / "索财灵-呼朋引伴.yml").card.card_ids == ("SVP-105",)
    assert load_card_doc(CARDS_DIR / "索财灵-小使者.yml").card.card_ids == (
        "CSV9C-096", "CSVM2cC-004",
    )
    assert load_card_doc(CARDS_DIR / "索财灵-连掷硬币.yml").card.card_ids == (
        "CSV4C-063", "CSV4C-133", "CSV9.5C-080",
    )
    assert load_card_doc(CARDS_DIR / "仙子伊布ex.yml").card.card_ids == (
        "CSV9C-090", "CSV9.5C-076", "CSV9.5C-233", "CSV9.5C-234",
    )
    assert load_card_doc(CARDS_DIR / "宝可装置3.0-之后加入手牌.yml").card.card_ids == (
        "CSV10.5C-081", "SVP-484",
    )


# ── 2. 反向门禁 ───────────────────────────────────────────────────────


def _effectful(card_id: str, name: str, attack_name: str, effect_text: str,
               *, hp: int = 70, damage: int | None = 20,
               cost: tuple[str, ...] = ("无",),
               has_ability: bool = False) -> CardDef:
    return poke(
        card_id, name, hp=hp, has_ability=has_ability,
        attacks=(AttackDef(name=attack_name, cost=cost, damage=damage,
                           effect_text=effect_text),),
    )


REVERSE_CASES: tuple[CardDef, ...] = (
    _effectful("CS5aC-038", "波克比", "滚动", "幸福触摸", damage=10, has_ability=True),
    _effectful("CSM2cC-079", "波克比", "恫吓",
               "在下一个对手的回合，受到这个招式影响的宝可梦所使用的招式的伤害「-30」。",
               damage=10),
    _effectful("CSM1aC-035", "未知图腾", "觉醒力量", "特性: 伤害", damage=10,
               has_ability=True),
    _effectful("30thDC-017", "月亮伊布ex", "月光之爪",
               "如果对手的战斗宝可梦身上放置有伤害指示物的话，则追加造成140伤害。",
               damage=100),
    _effectful("30thP-029", "月亮伊布ex", "月光之爪",
               "如果对手的战斗宝可梦身上放置有伤害指示物的话，则追加造成140伤害。",
               damage=100),
    _effectful("CS5aC-039", "波克基古", "妖精之风", "特性: 幸福之声", damage=30,
               has_ability=True),
    _effectful("CSV2C-077", "路卡利欧", "复仇拳斗",
               "在上一个对手的回合，如果因为招式的伤害，而导致自己的【斗】宝可梦【昏厥】的话，则追加造成120伤害。",
               damage=30, cost=("斗",)),
    _effectful("CSVE2C-079", "路卡利欧", "复仇拳斗",
               "在上一个对手的回合，如果因为招式的伤害，而导致自己的【斗】宝可梦【昏厥】的话，则追加造成120伤害。",
               damage=30, cost=("斗",)),
    _effectful("CSVL1C-034", "路卡利欧", "复仇拳斗",
               "在上一个对手的回合，如果因为招式的伤害，而导致自己的【斗】宝可梦【昏厥】的话，则追加造成120伤害。",
               damage=30, cost=("斗",)),
    _effectful("CSVL1C-075", "路卡利欧", "复仇拳斗",
               "在上一个对手的回合，如果因为招式的伤害，而导致自己的【斗】宝可梦【昏厥】的话，则追加造成120伤害。",
               damage=30, cost=("斗",)),
    _effectful("CSVH6C-022", "路卡利欧", "复仇拳斗",
               "在上一个对手的回合，如果因为招式的伤害，而导致自己的【斗】宝可梦【昏厥】的话，则追加造成120伤害。",
               damage=30, cost=("斗",)),
    _effectful("CSV10C-999", "阿响的树才怪", "虚构招式", "造成额外效果。"),
    _effectful("30thP-002", "小火龙", "火花",
               "选择这只宝可梦身上附着的1个能力，放于弃牌区。",
               damage=30, cost=("火",)),
    _effectful("CSV7C-161", "土龙弟弟", "挖洞",
               "抛掷1次硬币如果为正面，则在下一个对手的回合，这只宝可梦不受到招式的伤害和效果影响。",
               damage=30, cost=("无", "无")),
    _effectful("CSVH1C-024", "索财灵", "躲入箱中",
               "抛掷1次硬币如果为正面，则在下一个对手的回合，这只宝可梦不受到招式的伤害和效果影响。",
               damage=None),
    _effectful("151C-133", "伊布", "多彩亲友", "造成额外效果。"),
    _effectful("30thC-055", "超梦ex", "虚构招式", "造成额外效果。"),
    _effectful("30thC-059", "仙子伊布ex", "多彩亲友",
               "造成自己所有宝可梦身上附着的基本能量的属性种类数量×50伤害。",
               damage=None),
    _effectful("30thP-014", "暖暖猪", "火花",
               "选择这只宝可梦身上附着的1个能量，放于弃牌区。",
               damage=40, cost=("火", "火")),
)


def test_m2_反向门禁_未挂载同名异文strict阻断且swap拒绝() -> None:
    library = lib()
    for card in REVERSE_CASES:
        assert card.card_id not in library
        assert classify_dsl(card.card_id, card.name, library, card) == "no_doc"
        cov = side_coverage("rev", [card], library)
        assert strict_violations([cov])
        assert dsl_reject_reason(card, library) is not None


def test_m2_暖暖猪火花同文不挂载() -> None:
    library = lib()
    assert "30thP-014" not in library
    ember = load_card_doc(CARDS_DIR / "小火龙-火花.yml")
    assert "30thP-014" not in ember.card.card_ids


def test_m2_波克比白板CSV9C073_vanilla放行且swap拒绝() -> None:
    library = lib()
    blank = poke(
        "CSV9C-073", "波克比", hp=50, energy_type="超",
        attacks=(AttackDef(name="拍击", cost=("无", "无"), damage=30),),
    )
    assert "CSV9C-073" not in library
    assert _is_pure_vanilla(blank) is True
    assert classify_dsl("CSV9C-073", "波克比", library, blank) == "vanilla"
    cov = side_coverage("v2", [blank], library)
    assert {e.card_id for e in cov.vanilla} == {"CSV9C-073"}
    assert cov.pure_vanilla == ()
    assert strict_violations([cov]) == []
    assert dsl_reject_reason(blank, library) is not None


# ── 3. 逐卡行为 ───────────────────────────────────────────────────────


def test_波克比_撒娇之声_对手手牌回库且战斗场不受伤害() -> None:
    hand = (inst(50, basic("对手甲")),)
    e = game(togepi(), energy_types=("无",), p1_hand=hand)
    e.apply(0, Action(kind="attack", attack_index=0))
    p1 = e.state.players[1]
    assert p1.active.damage == 0
    assert any(ev.kind == "reveal" for ev in e.events)
    assert 50 in {c.iid for c in (*p1.hand, *p1.deck)}
    assert 50 not in {c.iid for c in p1.discard}


def test_波克比_撒娇之声_对手空手noop() -> None:
    e = game(togepi(), energy_types=("无",), p1_hand=())
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.players[1].active.damage == 0
    assert not [ev for ev in e.events if ev.kind == "reveal"]


def test_波克比_滚动冲撞_白板20() -> None:
    e = game(togepi(), energy_types=("无", "无"))
    e.apply(0, Action(kind="attack", attack_index=1))
    assert e.state.players[1].active.damage == 20


def test_未知图腾_未击倒不拿奖赏() -> None:
    e = game(unown(), energy_types=("超", "超"),
             p1_active=in_play(2, foe(hp=80), energies=1),
             p1_bench=(in_play(3, foe(), energies=0),))
    before = len(e.state.players[0].prizes)
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.players[1].active.damage == 40
    assert len(e.state.players[0].prizes) == before


def test_未知图腾_击倒普通宝可梦共拿2张奖赏() -> None:
    e = game(unown(), energy_types=("超", "超"),
             p1_active=in_play(2, foe(hp=40), energies=1),
             p1_bench=(in_play(3, foe(), energies=0),))
    before = len(e.state.players[0].prizes)
    e.apply(0, Action(kind="attack", attack_index=0))
    assert len(e.state.players[0].prizes) == before - 2


def test_月亮伊布ex_月亮幻影_160并混乱() -> None:
    e = game(umbreon(), energy_types=("恶", "恶", "恶"),
             p1_active=in_play(2, foe(hp=200), energies=1))
    e.apply(0, Action(kind="attack", attack_index=0))
    foe_mon = e.state.players[1].active
    assert foe_mon.damage == 160
    assert SpecialCondition.CONFUSED in foe_mon.conditions


def test_月亮伊布ex_缟玛瑙_弃自身全部能量保留备战并拿1奖() -> None:
    bench = with_energies(in_play(8, umbreon(), energies=0), ("恶", "恶"))
    e = game(
        umbreon(), energy_types=("雷", "超", "恶"),
        p0_bench=(bench,),
        p1_active=in_play(2, foe(hp=200), energies=1),
    )
    before = len(e.state.players[0].prizes)
    active_energy_iids = {c.iid for c in e.state.players[0].active.attached_energy}
    bench_energy_iids = {c.iid for c in e.state.players[0].bench[0].attached_energy}
    e.apply(0, Action(kind="attack", attack_index=1))
    p0 = e.state.players[0]
    assert p0.active.attached_energy == ()
    assert {c.iid for c in p0.bench[0].attached_energy} == bench_energy_iids
    assert active_energy_iids <= {c.iid for c in p0.discard}
    assert len(p0.prizes) == before - 1
    assert p0.active.damage == 0
    assert e.state.players[1].active.damage == 0


def test_波克基古_吸取之吻_伤害30并回复30() -> None:
    e = game(togetic(), energy_types=("无", "无"), p0_damage=40,
             p1_active=in_play(2, foe(hp=200), energies=1))
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.players[1].active.damage == 30
    assert e.state.players[0].active.damage == 10


def test_路卡利欧_波导弹_战斗场100所选备战60即使有弱点() -> None:
    bench = in_play(3, foe(hp=200, weakness="斗"), energies=0)
    e = game(
        lucario(), energy_types=("斗", "斗", "斗"),
        p1_active=in_play(2, foe(hp=200), energies=1),
        p1_bench=(bench,),
    )
    e.apply(0, Action(kind="attack", attack_index=0))
    choose_if_needed(e, 0, (3,))
    assert e.state.players[1].active.damage == 100
    assert e.state.players[1].bench[0].damage == 60


def test_阿响的树才怪_包围_20并锁定撤退() -> None:
    p1_active = with_energies(in_play(2, foe(hp=200), energies=0), ("无",))
    e = game(
        sudowoodo(), energy_types=("斗",),
        p1_active=p1_active,
        p1_bench=(in_play(3, foe(), energies=0),),
    )
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.players[1].active.damage == 20
    assert e.state.players[1].active.retreat_lock is True
    assert not [a for a in e.legal_actions(1) if a.kind == "retreat"]


def test_阿响的树才怪_试图模仿_正面复制() -> None:
    e = game(
        sudowoodo(), energy_types=("无", "无"),
        p1_active=in_play(2, foe(hp=200, damage=50), energies=1),
        seed=HEADS,
    )
    e.apply(0, Action(kind="attack", attack_index=1))
    choose_if_needed(e, 0, (0,))
    assert e.state.players[1].active.damage == 50


def test_阿响的树才怪_试图模仿_反面无效果() -> None:
    e = game(
        sudowoodo(), energy_types=("无", "无"),
        p1_active=in_play(2, foe(hp=200, damage=50), energies=1),
        seed=TAILS,
    )
    e.apply(0, Action(kind="attack", attack_index=1))
    assert e.state.phase != "choice"
    assert e.state.players[1].active.damage == 0


def test_小火龙_高温冲撞_对手30自身10() -> None:
    e = game(charmander_heat(), energy_types=("火",),
             p1_active=in_play(2, foe(hp=200), energies=1))
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.players[1].active.damage == 30
    assert e.state.players[0].active.damage == 10


def test_小火龙_火花_对手40只弃自身1能量() -> None:
    bench = with_energies(in_play(8, charmander_ember(), energies=0), ("火", "火"))
    e = game(
        charmander_ember(), energy_types=("火", "火"),
        p0_bench=(bench,),
        p1_active=in_play(2, foe(hp=200), energies=1),
    )
    active_ids = [c.iid for c in e.state.players[0].active.attached_energy]
    bench_ids = {c.iid for c in e.state.players[0].bench[0].attached_energy}
    e.apply(0, Action(kind="attack", attack_index=0))
    choose_if_needed(e, 0, (active_ids[0],))
    p0 = e.state.players[0]
    assert e.state.players[1].active.damage == 40
    assert len(p0.active.attached_energy) == 1
    assert {c.iid for c in p0.bench[0].attached_energy} == bench_ids
    assert active_ids[0] in {c.iid for c in p0.discard}


def test_土龙弟弟_交替_与所选备战互换并保留伤害能量() -> None:
    bench = with_energies(in_play(8, basic("备战兽"), energies=0), ("无", "无"))
    bench = bench.model_copy(update={"damage": 20})
    e = game(
        dunsparce_switch(), energy_types=("无",),
        p0_bench=(bench,),
        p0_damage=30,
    )
    active_energy = {c.iid for c in e.state.players[0].active.attached_energy}
    e.apply(0, Action(kind="attack", attack_index=0))
    choose_if_needed(e, 0, (8,))
    p0 = e.state.players[0]
    assert p0.active.current.iid == 8
    assert p0.bench[0].current.iid == 1
    assert p0.bench[0].damage == 30
    assert {c.iid for c in p0.bench[0].attached_energy} == active_energy
    assert p0.active.damage == 20
    assert len(p0.active.attached_energy) == 2


def test_土龙弟弟_交替_无备战不报错() -> None:
    e = game(dunsparce_switch(), energy_types=("无",), p0_bench=())
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.players[0].active.current.iid == 1
    assert e.state.players[0].bench == ()


def test_土龙弟弟_冲撞_白板20() -> None:
    e = game(dunsparce_switch(), energy_types=("无", "无"))
    e.apply(0, Action(kind="attack", attack_index=1))
    assert e.state.players[1].active.damage == 20


def _walk_deck() -> tuple:
    trainer = CardDef(card_id="stub-训练家", name="训练家",
                      supertype=Supertype.TRAINER, trainer_subtype="物品")
    evo = CardDef(card_id="stub-妙蛙草", name="妙蛙草", supertype="pokemon",
                  hp=90, stage=1, evolves_from="妙蛙种子",
                  attacks=(AttackDef(name="打击", cost=("无",), damage=20),))
    return (
        inst(300, trainer),
        inst(301, energy("基本火能量", "火")),
        inst(302, evo),
        inst(303, basic("妙蛙种子")),
    )


def test_索财灵_多走走_正面任意卡可检索入手并重洗() -> None:
    e = game(gimmighoul_walk(), energy_types=("无",), p0_deck=_walk_deck(),
             seed=HEADS)
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.phase == "choice"
    pc = e.state.pending_choice
    assert pc.pool == "own_deck"
    assert set(pc.pool_iids) == {300, 301, 302, 303}
    e.apply(0, Action(kind="choose", choices=(301,)))
    p0 = e.state.players[0]
    assert 301 in {c.iid for c in p0.hand}
    assert 301 not in {c.iid for c in p0.deck}
    assert any(ev.kind == "effect_primitive" and ev.detail.get("action") == "shuffle_deck"
               for ev in e.events)
    assert not [ev for ev in e.events if ev.kind == "reveal"]


def test_索财灵_多走走_反面不检索不重洗() -> None:
    deck = _walk_deck()
    e = game(gimmighoul_walk(), energy_types=("无",), p0_deck=deck, seed=TAILS)
    e.apply(0, Action(kind="attack", attack_index=0))
    assert e.state.phase != "choice"
    # 对手回合开始会抽牌，己方牌库应保持原构成（未检索、未重洗）
    assert tuple(c.iid for c in e.state.players[0].deck) == tuple(c.iid for c in deck)
    ran = [
        ev for ev in e.events
        if ev.kind == "effect_primitive"
        and ev.detail.get("action") in {"shuffle_deck", "search_deck"}
        and not ev.detail.get("result", {}).get("skipped")
    ]
    assert ran == []


@requires_local_db
def test_m2_真实库_dsl_check_可选() -> None:
    """有本机库时由主会话复验；CloudAgent 无库则 skip。"""
    from resource_guards import LOCAL_DB_PATH

    from battlefrontier.cli import main as cli_main

    rc = cli_main(["dsl-check", *[str(p) for p in sorted(CARDS_DIR.glob("*.yml"))],
                   "--db", str(LOCAL_DB_PATH)])
    assert rc == 0
