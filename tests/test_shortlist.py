"""task 166：锁底板后的邻域短清单（--list-only，零对局）。

夹具是临时 sqlite，只建短清单查询真正读到的列。卡面与合法性走
stub open_backend（本机无上游库）；DSL 用临时定义库走真实 dsl_reject_reason。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from battlefrontier.cli import main as cli_main
from battlefrontier.report.shortlist import run_list_only
from battlefrontier.runner.experiment import parse_decklist
from battlefrontier.runner.prep import load_prep_cfg

ARCH = "多龙巴鲁托"
BASE = "mik_moe:1"
WINDOW = ("2026-11-01", "2026-11-22")
HEADER = "候选清单。过门也只是实战候选，不改底板。"
FORBIDDEN_KEYS = {
    "winrate", "win_rate", "p_value", "pvalue", "p", "adopt", "reject",
    "delta", "delta_wr", "胜率", "采纳",
}


class Rec:
    def __init__(self, card_id: str, name: str, *, ace: bool = False) -> None:
        self.card_id = card_id
        self.name_full = name
        self.card_type = "trainer"
        self.stage = None
        self.weakness = None
        self.resistance = None
        self.prize_cards = None
        self.attacks = ()
        self.types = ()
        self.provides = ()
        self.evolves_from_text = None
        self.evolution_chain_id = None
        self.hp = None
        self.retreat_cost = 0
        self.rule_box_type = None
        self.trainer_subtype = "物品"
        self.is_basic_energy = False
        self.is_ace_spec = ace
        self.is_tera = False
        self.owner = None
        self.abilities = None


class _Report:
    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        self.ok = not violations


class _Snap:
    effective_from = "2026-09-16"


class StubDb:
    def __init__(self, cards: dict[str, Rec]) -> None:
        self.cards = cards
        self.closed = False

    def get_card(self, card_id: str):
        return self.cards.get(card_id)

    def snapshots(self, fmt: str):
        return [_Snap()]

    def validate_deck(self, ids: list[str], date: str, fmt: str):
        if len(ids) != 60:
            return _Report([f"张数 {len(ids)} ≠ 60"])
        missing = [i for i in ids if i not in self.cards]
        if missing:
            return _Report([f"未知印刷 {missing}"])
        aces = [i for i in ids if self.cards[i].is_ace_spec]
        if len(aces) > 1:
            return _Report(["ACE SPEC 超过 1 张"])
        return _Report([])

    def close(self) -> None:
        self.closed = True


def _counts(parts: list[tuple[str, int]]) -> dict[str, int]:
    total = sum(n for _, n in parts)
    if total > 60:
        raise AssertionError(f"夹具超过 60 张: {total}")
    out = {"F": 60 - total}
    for cid, n in parts:
        out[cid] = out.get(cid, 0) + n
    return out


def _init_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE tournaments (tournament_id TEXT, date TEXT);
        CREATE TABLE v_tournament_weights (
            tournament_id TEXT, date TEXT, division TEXT,
            is_qual INTEGER, is_team INTEGER, basis TEXT,
            static_weight REAL);
        CREATE TABLE decks (
            deck_id TEXT, archetype_name TEXT, mapping_status TEXT,
            fetched_at TEXT);
        CREATE TABLE deck_appearances (
            tournament_id TEXT, deck_id TEXT, rank INTEGER);
        CREATE TABLE deck_cards (
            deck_id TEXT, card_id TEXT, count INTEGER);
        """
    )
    return con


def _add_deck(con, deck_id, counts, *, archetype=ARCH, status="full",
              fetched_at="2026-11-01") -> None:
    con.execute(
        "INSERT INTO decks VALUES (?,?,?,?)",
        (deck_id, archetype, status, fetched_at))
    for cid, n in counts.items():
        con.execute(
            "INSERT INTO deck_cards VALUES (?,?,?)", (deck_id, cid, n))


def _appear(con, tid, deck_id, date="2026-11-10", *, rank=1, weight=1.0,
            division="master", is_qual=0, is_team=0, basis="cn") -> None:
    con.execute("INSERT INTO tournaments VALUES (?,?)", (tid, date))
    con.execute(
        "INSERT INTO v_tournament_weights VALUES (?,?,?,?,?,?,?)",
        (tid, date, division, is_qual, is_team, basis, weight))
    con.execute(
        "INSERT INTO deck_appearances VALUES (?,?,?)", (tid, deck_id, rank))


def _write_pool(path: Path, archetypes: list[str]) -> None:
    decks = []
    for i, name in enumerate(archetypes):
        decks.append({
            "archetype": name,
            "en_archetype": f"En{i}",
            "wur": round(0.9 - i * 0.05, 2),
            "n": 10,
            "deck_id": f"mik_moe:{i + 1}",
        })
    doc = {
        "version": 2,
        "locked_at": "2026-11-29",
        "query": {
            "window": "2026-11-01..2026-11-22",
            "division": "master",
            "basis": "cn",
            "min_n": 5,
            "n_tournaments": 1,
            "snapshot": "standard-2026-09-16",
            "name_group_rules_hash": "abc",
        },
        "decks": decks,
    }
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")


def _write_dsl(directory: Path, card_ids: list[str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    ids = card_ids or ["UNUSED"]
    body = (
        "card:\n  name_group: 测试\n  card_ids: ["
        + ", ".join(ids) + "]\neffects: []\n"
    )
    (directory / "covered.yml").write_text(body, encoding="utf-8")


class World:
    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.tmp = tmp_path
        self.monkeypatch = monkeypatch
        self.db_path = tmp_path / "up.db"
        self.con = _init_db(self.db_path)
        self.cards: dict[str, Rec] = {"F": Rec("F", "填充")}
        self.covered: list[str] = []
        self.pool_arch = [ARCH]
        self.base_arch = ARCH

    def card(self, cid: str, name: str | None = None, *, ace: bool = False):
        self.cards[cid] = Rec(cid, name or cid, ace=ace)
        return self

    def cover(self, *ids: str):
        self.covered.extend(ids)
        return self

    def deck(self, deck_id: str, counts: dict[str, int], **kw):
        _add_deck(
            self.con, deck_id, counts,
            archetype=kw.get("archetype", self.base_arch),
            status=kw.get("status", "full"),
            fetched_at=kw.get("fetched_at", "2026-11-01"))
        return self

    def appear(self, tid: str, deck_id: str, date: str = "2026-11-10", **kw):
        _appear(self.con, tid, deck_id, date, **kw)
        return self

    def drop(self, table: str):
        self.con.execute(f"DROP TABLE {table}")
        return self

    def finish(self, **kw):
        self.con.commit()
        self.con.close()
        pool = self.tmp / "pool.yml"
        _write_pool(pool, self.pool_arch)
        cards_dir = self.tmp / "cards"
        _write_dsl(cards_dir, self.covered)
        self.monkeypatch.setattr(
            "battlefrontier.report.shortlist.open_backend",
            lambda _p: StubDb(self.cards))
        out = Path(kw.pop("out", self.tmp / "out"))
        data = run_list_only(
            deck_id=kw.pop("deck_id", BASE),
            db_path=str(self.db_path),
            date_from=kw.pop("date_from", WINDOW[0]),
            date_to=kw.pop("date_to", WINDOW[1]),
            pool_path=str(pool),
            out_dir=out,
            cards_dir=str(cards_dir),
            **kw,
        )
        return data, out


def _walk_keys(obj) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            assert key not in FORBIDDEN_KEYS
            assert "胜率" not in str(key)
            assert "采纳" not in str(key)
            _walk_keys(value)
    elif isinstance(obj, list):
        for item in obj:
            _walk_keys(item)


def _rc(argv: list[str]) -> int:
    try:
        return cli_main(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1


def _forbid_battles(monkeypatch) -> list[str]:
    calls: list[str] = []

    def _no(name):
        def _inner(*_a, **_k):
            calls.append(name)
            raise AssertionError(f"{name} 不应被调用")
        return _inner

    monkeypatch.setattr(
        "battlefrontier.report.swap_search.run_swap_search", _no("run_swap_search"))
    monkeypatch.setattr(
        "battlefrontier.runner.experiment.execute_experiment",
        _no("execute_experiment"))
    return calls


# ── CLI：零对局，旧命令仍要 --vs / --budget ────────────────


def test_list_only_不调用搜索也不建结果库(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = _forbid_battles(monkeypatch)
    base = _counts([])
    world = World(tmp_path, monkeypatch).deck(BASE, base)
    world.con.commit()
    world.con.close()
    pool = tmp_path / "pool.yml"
    _write_pool(pool, [ARCH])
    cards_dir = tmp_path / "cards"
    _write_dsl(cards_dir, [])
    monkeypatch.setattr(
        "battlefrontier.report.shortlist.open_backend",
        lambda _p: StubDb(world.cards))
    out = tmp_path / "short"
    rc = _rc([
        "swap-search", "--deck", BASE, "--list-only",
        "--field-from", WINDOW[0], "--field-to", WINDOW[1],
        "--pool", str(pool), "--db", str(tmp_path / "up.db"),
        "--cards-dir", str(cards_dir), "--out", str(out),
    ])
    assert rc == 0
    assert calls == []
    assert (out / "shortlist.json").is_file()
    assert list(tmp_path.rglob("*.db")) == [tmp_path / "up.db"]


def test_list_only_与_vs_budget_互斥(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = _forbid_battles(monkeypatch)
    world = World(tmp_path, monkeypatch).deck(BASE, _counts([]))
    world.con.commit()
    world.con.close()
    pool = tmp_path / "pool.yml"
    _write_pool(pool, [ARCH])
    cards = tmp_path / "cards"
    _write_dsl(cards, [])
    monkeypatch.setattr(
        "battlefrontier.report.shortlist.open_backend",
        lambda _p: StubDb(world.cards))
    out = tmp_path / "short"
    base_argv = [
        "swap-search", "--deck", BASE, "--list-only",
        "--field-from", WINDOW[0], "--field-to", WINDOW[1],
        "--pool", str(pool), "--db", str(tmp_path / "up.db"),
        "--cards-dir", str(cards), "--out", str(out),
    ]
    assert _rc(base_argv) == 0
    assert _rc(base_argv + ["--vs", "mik_moe:9"]) != 0
    assert _rc(base_argv + ["--budget", "100"]) != 0
    assert calls == []


def test_旧命令缺_vs_或缺_budget_仍失败(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    calls = _forbid_battles(monkeypatch)
    assert _rc(["swap-search", "--deck", BASE]) != 0
    assert _rc(["swap-search", "--deck", BASE, "--vs", "mik_moe:2"]) != 0
    assert _rc(["swap-search", "--deck", BASE, "--budget", "100"]) != 0
    assert calls == []


# ── 差的定义与频率 ────────────────────────────────────────


def test_同一印刷一换一按_deck_id_去重_单次差不入选(tmp_path, monkeypatch):
    """两张对照表同一差 n_lists=2；另一差 n_lists=1 不入选。
    同一 deck_id 两行出场只计 1。"""
    base = _counts([("OUT", 1), ("KEEP", 1)])
    swap1 = _counts([("IN1", 1), ("KEEP", 1)])
    swap2 = _counts([("IN2", 1), ("KEEP", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("OUT", "换出").card("IN1", "换入甲").card("IN2", "换入乙")
        .card("KEEP", "保留")
        .cover("IN1", "IN2")
        .deck(BASE, base)
        .deck("mik_moe:10", swap1)
        .deck("mik_moe:11", swap1)
        .deck("mik_moe:12", swap2)
        .appear("t1", "mik_moe:10", "2026-11-02")
        .appear("t2", "mik_moe:10", "2026-11-03")  # 同一 deck 第二行
        .appear("t3", "mik_moe:11", "2026-11-04")
        .appear("t4", "mik_moe:12", "2026-11-05")
    )
    data, out = world.finish()
    assert data["population"]["n_lists"] == 3
    assert data["base_deck_id"] == BASE
    assert data["archetype"] == ARCH
    assert data["window"] == {"from": WINDOW[0], "to": WINDOW[1]}
    assert "LIMIT 50" not in data["population"]["source"]
    assert "v_tournament_weights" in data["population"]["source"]
    assert "mapping_status" in data["population"]["source"]
    assert len(data["candidates"]) == 1
    cand = data["candidates"][0]
    assert cand["n_lists"] == 2
    assert cand["kind"] == "print-diff"
    assert cand["out"] == {"name": "换出", "card_id": "OUT", "count_delta": -1}
    assert cand["in"] == {"name": "换入甲", "card_id": "IN1", "count_delta": 1}
    assert cand["decklist"] == f"candidates/{cand['id']}.deck.txt"
    assert data["family_size"] == 1
    text = (out / cand["decklist"]).read_text(encoding="utf-8")
    entries = parse_decklist(text)
    assert len(text.splitlines()) == 60
    assert sum(n for n, _, _ in entries) == 60
    assert [cid for _, _, cid in entries] == sorted(cid for _, _, cid in entries)
    flat = [cid for n, _, cid in entries for _ in range(n)]
    assert flat.count("IN1") == 1
    assert "OUT" not in flat
    md = (out / "shortlist.md").read_text(encoding="utf-8")
    assert md.splitlines()[0] == HEADER
    assert "mapping_status" in md and "static_weight" in md
    _walk_keys(json.loads((out / "shortlist.json").read_text(encoding="utf-8")))
    assert "胜率" not in (out / "shortlist.json").read_text(encoding="utf-8")


def test_ace_槽一换一_第三张牌差不收成只换_ace(tmp_path, monkeypatch):
    base = _counts([("ACE1", 1), ("P", 1)])
    pure = _counts([("ACE2", 1), ("P", 1)])
    triple = _counts([("ACE2", 1), ("P", 1), ("Q", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("ACE1", "旧王牌", ace=True).card("ACE2", "新王牌", ace=True)
        .card("P", "普通").card("Q", "第三张")
        .cover("ACE2")
        .deck(BASE, base)
        .deck("mik_moe:20", pure).deck("mik_moe:21", pure)
        .deck("mik_moe:22", triple)
        .appear("a1", "mik_moe:20").appear("a2", "mik_moe:21")
        .appear("a3", "mik_moe:22")
    )
    data, _out = world.finish()
    assert data["population"]["n_lists"] == 3
    assert len(data["candidates"]) == 1
    cand = data["candidates"][0]
    assert "ace-slot" in cand["kind"]
    assert cand["out"]["card_id"] == "ACE1"
    assert cand["in"]["card_id"] == "ACE2"
    assert cand["in"]["card_id"] != "Q"
    assert all(c["out"]["card_id"] != "Q" and c["in"]["card_id"] != "Q"
               for c in data["candidates"])


def test_底板张数相同的高频牌不入选(tmp_path, monkeypatch):
    base = _counts([("Z", 4), ("OUT", 1)])
    neigh = _counts([("Z", 4), ("IN", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("Z", "常见").card("OUT", "换出").card("IN", "换入").cover("IN")
        .deck(BASE, base)
        .deck("mik_moe:30", neigh).deck("mik_moe:31", neigh)
        .appear("z1", "mik_moe:30").appear("z2", "mik_moe:31")
    )
    data, _out = world.finish()
    assert len(data["candidates"]) == 1
    cand = data["candidates"][0]
    assert {cand["out"]["card_id"], cand["in"]["card_id"]} == {"OUT", "IN"}
    blob = json.dumps(data["candidates"], ensure_ascii=False)
    assert "常见" not in blob and '"Z"' not in blob


def test_tech_不在_top_k_仍入选并计入_family(tmp_path, monkeypatch):
    base = _counts([("O1", 1), ("O2", 1), ("O3", 1)])
    d1 = _counts([("I1", 1), ("O2", 1), ("O3", 1)])
    d2 = _counts([("O1", 1), ("I2", 1), ("O3", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("O1", "外一").card("O2", "外二").card("O3", "外三")
        .card("I1", "入一").card("I2", "入二").card("I3", "入三")
        .cover("I1", "I2", "I3")
        .deck(BASE, base)
        .deck("mik_moe:40", d1).deck("mik_moe:41", d1)
        .deck("mik_moe:42", d2).deck("mik_moe:43", d2)
        .appear("p1", "mik_moe:40").appear("p2", "mik_moe:41")
        .appear("p3", "mik_moe:42").appear("p4", "mik_moe:43")
    )
    data, _out = world.finish(
        top_k=1, tech=("外三 [O3] → 入三 [I3]",))
    ids = {(c["out"]["card_id"], c["in"]["card_id"]) for c in data["candidates"]}
    assert ("O1", "I1") in ids
    assert ("O3", "I3") in ids
    assert ("O2", "I2") not in ids
    assert data["family_size"] == 2
    assert data["omitted"] == 1
    tech = next(c for c in data["candidates"] if c["in"]["card_id"] == "I3")
    assert "owner-tech" in tech["kind"]


def test_tech_与已有差相同不增加条数(tmp_path, monkeypatch):
    base = _counts([("O1", 1), ("O2", 1)])
    d1 = _counts([("I1", 1), ("O2", 1)])
    d2 = _counts([("O1", 1), ("I2", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("O1", "外一").card("O2", "外二")
        .card("I1", "入一").card("I2", "入二")
        .cover("I1", "I2")
        .deck(BASE, base)
        .deck("mik_moe:50", d1).deck("mik_moe:51", d1)
        .deck("mik_moe:52", d2).deck("mik_moe:53", d2)
        .appear("q1", "mik_moe:50").appear("q2", "mik_moe:51")
        .appear("q3", "mik_moe:52").appear("q4", "mik_moe:53")
    )
    data, _out = world.finish(top_k=1, tech=("外一 [O1] → 入一 [I1]",))
    assert data["family_size"] == 1
    assert len(data["candidates"]) == 1
    kind = data["candidates"][0]["kind"]
    assert isinstance(kind, list)
    assert "print-diff" in kind and "owner-tech" in kind
    assert data["omitted"] == 1


@pytest.mark.parametrize("tech", [
    "外一 [O1] → 无文档 [NODSL]",
    "外一 [O1] → 第二王牌 [ACE2]",
    "不在表 [ABSENT] → 入一 [I1]",
    "外一 [O1] → 没有 [NOCARD]",
])
def test_tech_校验失败不写半份清单(tmp_path, monkeypatch, tech):
    base = _counts([("O1", 1), ("ACE1", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("O1", "外一").card("ACE1", "旧王牌", ace=True)
        .card("NODSL", "无文档").card("ACE2", "第二王牌", ace=True)
        .card("I1", "入一").card("ABSENT", "不在表")
        .cover("I1", "ACE2")  # NODSL / NOCARD 无文档；NOCARD 也不进卡表
        .deck(BASE, base)
    )
    world.cards.pop("NOCARD", None)
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        world.finish(tech=(tech,), out=out)
    assert not (out / "shortlist.json").exists()
    assert list(out.rglob("*")) == [] if out.exists() else True


def test_未加权场不进总体_缺表报错且无_limit50_退路(tmp_path, monkeypatch):
    base = _counts([("OUT", 1)])
    swap = _counts([("IN", 1)])
    same = _counts([("OUT", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("OUT", "换出").card("IN", "换入").cover("IN")
        .deck(BASE, base)
        .deck("mik_moe:60", swap)   # 合格
        .deck("mik_moe:61", swap)   # static_weight NULL，同差不得把 n 抬到 2
        .deck("mik_moe:62", same)   # division NULL 仍合格，但与底板无差
        .deck("mik_moe:63", swap, status="partial")
        .deck("mik_moe:64", swap, archetype="别的构筑")
        .appear("w1", "mik_moe:60", "2026-11-08", weight=1.0)
        .appear("w0", "mik_moe:61", "2026-11-09", weight=None)
        .appear("wn", "mik_moe:62", "2026-11-11", division=None)
        .appear("wt", "mik_moe:63", "2026-11-12", is_team=1)
        .appear("wa", "mik_moe:64", "2026-11-12")
        .appear("wo", "mik_moe:60", "2026-10-01")  # 窗外观战，不另计
        .appear("wr", "mik_moe:60", "2026-11-12", rank=0)
    )
    # 窗外观战插在同一 deck 上不会新增 deck；rank 0 同样。上面 wo 给 60 再开一场
    # 会让 tournament 行重复插 deck——appear 只加出场，deck 已在。合格出场仍是一条 deck。
    data, _out = world.finish()
    assert data["population"]["n_lists"] == 2  # 60 与 division NULL 的 62
    assert data["candidates"] == []  # 同差只在 1 张合格对照表上
    assert "LIMIT 50" not in data["population"]["source"]

    sub = tmp_path / "missing"
    sub.mkdir()
    broken = (
        World(sub, monkeypatch)
        .card("OUT", "换出")
        .deck(BASE, base)
        .drop("v_tournament_weights")
    )
    out = sub / "out"
    with pytest.raises(ValueError) as exc:
        broken.finish(out=out)
    assert "LIMIT 50" not in str(exc.value)
    assert not (out / "shortlist.json").exists()


def test_有_format_列时_expanded_对照表不入总体(tmp_path, monkeypatch):
    """task 170：tournaments.format 存在时，短清单对照总体只收 standard。"""
    base = _counts([("OUT", 1), ("KEEP", 1)])
    swap = _counts([("IN", 1), ("KEEP", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("OUT", "换出").card("IN", "换入").card("KEEP", "保留")
        .cover("IN")
        .deck(BASE, base)
        .deck("mik_moe:10", swap)
        .deck("mik_moe:11", swap)
        .appear("t1", "mik_moe:10", "2026-11-02")
        .appear("t2", "mik_moe:11", "2026-11-03")
    )
    world.con.execute("ALTER TABLE tournaments ADD COLUMN format TEXT")
    world.con.execute("UPDATE tournaments SET format='standard' WHERE tournament_id='t1'")
    world.con.execute("UPDATE tournaments SET format='expanded' WHERE tournament_id='t2'")
    data, _out = world.finish()
    assert data["population"]["n_lists"] == 1
    assert data["candidates"] == []


def test_底板_archetype_不在池内拒绝(tmp_path, monkeypatch):
    world = (
        World(tmp_path, monkeypatch)
        .deck(BASE, _counts([]), archetype="沙奈朵")
    )
    world.base_arch = "沙奈朵"
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        world.finish(out=out)
    assert not (out / "shortlist.json").exists()


def test_top_k_默认五条_超过上限拒绝(tmp_path, monkeypatch):
    outs = [f"O{i}" for i in range(1, 7)]
    ins = [f"I{i}" for i in range(1, 7)]
    base = _counts([(o, 1) for o in outs])
    world = World(tmp_path, monkeypatch)
    for o, i in zip(outs, ins, strict=True):
        world.card(o, f"外{o}").card(i, f"入{i}")
    world.cover(*ins).deck(BASE, base)
    for n, (o, i) in enumerate(zip(outs, ins, strict=True), start=1):
        swapped = dict(base)
        swapped[o] -= 1
        if swapped[o] == 0:
            del swapped[o]
        swapped[i] = 1
        for copy in (0, 1):
            did = f"mik_moe:{700 + n * 10 + copy}"
            world.deck(did, swapped).appear(f"k{n}{copy}", did, f"2026-11-{n:02d}")
    data, _out = world.finish()
    assert len(data["candidates"]) == 5
    assert data["omitted"] == 1
    assert data["family_size"] == 5
    written_in = {c["in"]["card_id"] for c in data["candidates"]}
    assert "I6" not in written_in
    assert [c["out"]["card_id"] for c in data["candidates"]] == [
        "O1", "O2", "O3", "O4", "O5"]

    sub = tmp_path / "cap"
    sub.mkdir()
    again = World(sub, monkeypatch).deck(BASE, _counts([]))
    with pytest.raises(ValueError):
        again.finish(top_k=9, out=sub / "out")


def test_seed_start_写出_prep_骨架_缺一则拒绝(tmp_path, monkeypatch):
    base = _counts([("O1", 1), ("O2", 1)])
    world = (
        World(tmp_path, monkeypatch)
        .card("O1", "甲").card("O2", "丙").card("I1", "乙").card("I2", "丁")
        .cover("I1", "I2")
        .deck(BASE, base)
    )
    snap = tmp_path / "matrix.json"
    snap.write_text("{}", encoding="utf-8")
    data, out = world.finish(
        seed_start=780000, matrix_snap=str(snap),
        tech=("甲 [O1] → 乙 [I1]", "丙 [O2] → 丁 [I2]"))
    assert [c["id"] for c in data["candidates"]] == [
        c["id"] for c in data["candidates"]]
    assert len(data["candidates"]) == 2
    assert data["family_size"] == 2
    for i, cand in enumerate(data["candidates"]):
        yml = out / "prep" / f"{cand['id']}.yml"
        text = yml.read_text(encoding="utf-8")
        assert HEADER in text.splitlines()[0]
        cfg = load_prep_cfg(yml)
        assert cfg.seed_start == 780000 + i * 2000
        assert cfg.games_per_cell == 2000
        assert cfg.family_size == 2
        assert cfg.agents == "heuristic"
        assert cfg.entry is not None
        assert cfg.entry.deck_id == BASE
        assert cfg.entry.archetype == ARCH
        assert cfg.entry.modified
        assert cfg.field.date_from == WINDOW[0]
        assert cfg.field.date_to == WINDOW[1]
        assert cfg.matrix_snap == str(snap)
    assert data["candidates"][0]["out"]["card_id"] == "O1"
    assert data["candidates"][1]["out"]["card_id"] == "O2"


def test_不传_seed_start_不写_yml_只传种子缺矩阵拒绝(tmp_path, monkeypatch):
    world = (
        World(tmp_path, monkeypatch)
        .card("O1", "甲").card("I1", "乙").cover("I1")
        .deck(BASE, _counts([("O1", 1)]))
    )
    data, out = world.finish(tech=("甲 [O1] → 乙 [I1]",))
    assert data["family_size"] == 1
    assert list(out.rglob("*.yml")) == []
    assert (out / "shortlist.md").read_text(encoding="utf-8").splitlines()[0] == HEADER

    sub = tmp_path / "noseed"
    sub.mkdir()
    missing = (
        World(sub, monkeypatch)
        .card("O1", "甲").card("I1", "乙").cover("I1")
        .deck(BASE, _counts([("O1", 1)]))
    )
    out2 = sub / "out"
    with pytest.raises(ValueError):
        missing.finish(seed_start=780000, tech=("甲 [O1] → 乙 [I1]",), out=out2)
    assert not (out2 / "shortlist.json").exists()
    assert list(out2.rglob("*.yml")) == [] if out2.exists() else True
