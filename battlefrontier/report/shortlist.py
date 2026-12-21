"""task 166：锁底板后的邻域短清单（只读，零对局）。

对照总体 = 合格场窗里同 archetype 的真实牌表（deck_id 去重）。
差 = 相对底板恰好一进一出的印刷级替换。清单不是搜索结果，
不含胜率 / p 值 / 采纳字段，也不调用 run_swap_search。
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import yaml

from battlefrontier.data.backend import open_backend
from battlefrontier.data.cards import carddef_from_db
from battlefrontier.data.pool import load_target_pool
from battlefrontier.dsl.loader import load_card_dir
from battlefrontier.report.swap_search import dsl_reject_reason
from battlefrontier.runner.field_snap import QUALIFIED_WHERE

HEADER = "候选清单。过门也只是实战候选，不改底板。"
TOP_K_DEFAULT = 5
TOP_K_MAX = 8
GAMES_PER_CELL = 2000
POPULATION_SOURCE = (
    "deck_appearances ⋈ tournaments ⋈ decks ⋈ deck_cards ⋈ "
    "v_tournament_weights；"
    "archetype_name 与底板相同、deck_id 排除底板、日期在窗内、rank > 0、"
    "decks.mapping_status='full'；"
    "权重侧与 QUALIFIED_WHERE 一致（basis=cn、division 为 master 或 NULL、"
    "is_qual=0、is_team=0、static_weight IS NOT NULL）；"
    "有 tournaments.format 时只收 standard"
)

_TECH_RE = re.compile(
    r"^(?P<out_name>.+?)\s*\[(?P<out_id>[^\[\]]+)\]\s*→\s*"
    r"(?P<in_name>.+?)\s*\[(?P<in_id>[^\[\]]+)\]\s*$"
)
_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _qualified_on(alias: str) -> str:
    """QUALIFIED_WHERE 挂到权重表别名上（条件与字段单源，不另写一套）。"""
    text = QUALIFIED_WHERE
    for col in ("static_weight", "is_qual", "is_team", "division", "basis"):
        text = text.replace(col, f"{alias}.{col}")
    return text


_LIST_SQL = f"""
SELECT DISTINCT d.deck_id
FROM deck_appearances AS da
JOIN tournaments AS t ON t.tournament_id = da.tournament_id
JOIN decks AS d ON d.deck_id = da.deck_id
JOIN deck_cards AS dc ON dc.deck_id = d.deck_id
JOIN v_tournament_weights AS w ON w.tournament_id = da.tournament_id
WHERE d.archetype_name = ?
  AND d.deck_id <> ?
  AND t.date BETWEEN ? AND ?
  AND da.rank > 0
  AND d.mapping_status = 'full'
  AND {_qualified_on("w")}
"""


def _list_sql(conn: sqlite3.Connection) -> str:
    """有 tournaments.format 时对照总体只收 standard（task 170）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(tournaments)")}
    if "format" not in cols:
        return _LIST_SQL
    return _LIST_SQL + "  AND t.format = 'standard'\n"


def _connect_ro(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def _fetch(conn: sqlite3.Connection, sql: str, params: tuple):
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        raise ValueError(
            f"对照总体查询失败，缺少表或列（不猜）: {exc}") from exc


def _counts_of(conn: sqlite3.Connection, deck_id: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for card_id, count in _fetch(
            conn,
            "SELECT card_id, count FROM deck_cards WHERE deck_id = ?",
            (deck_id,)):
        counts[str(card_id)] = counts.get(str(card_id), 0) + int(count)
    return {cid: n for cid, n in counts.items() if n > 0}


def _load_base(conn: sqlite3.Connection, deck_id: str
               ) -> tuple[str, dict[str, int]]:
    rows = _fetch(
        conn, "SELECT archetype_name FROM decks WHERE deck_id = ?", (deck_id,))
    if not rows or rows[0][0] is None:
        raise ValueError(f"deck_id 未命中（不猜）: {deck_id}")
    counts = _counts_of(conn, deck_id)
    if not counts:
        raise ValueError(f"底板无 deck_cards（不猜）: {deck_id}")
    return str(rows[0][0]), counts


def _load_population(conn: sqlite3.Connection, archetype: str, deck_id: str,
                     date_from: str, date_to: str) -> dict[str, dict[str, int]]:
    ids = [str(r[0]) for r in _fetch(
        conn, _list_sql(conn),
        (archetype, deck_id, date_from, date_to, "master", "cn"))]
    return {did: _counts_of(conn, did) for did in ids}


def one_card_swap(base: dict[str, int], other: dict[str, int]
                  ) -> tuple[str, str] | None:
    """两侧计数对称差绝对值和为 2，且恰好一个 −1、另一个 +1。

    返回 (换出 card_id, 换入 card_id)；否则 None（含多一张牌的差，不收成只换 ACE）。
    """
    deltas = []
    for cid in set(base) | set(other):
        delta = other.get(cid, 0) - base.get(cid, 0)
        if delta:
            deltas.append((cid, delta))
    if sum(abs(d) for _, d in deltas) != 2:
        return None
    removed = [cid for cid, d in deltas if d == -1]
    added = [cid for cid, d in deltas if d == 1]
    if len(deltas) == 2 and len(removed) == 1 and len(added) == 1:
        return removed[0], added[0]
    return None


def _apply_swap(counts: dict[str, int], out_id: str, in_id: str) -> dict[str, int]:
    if out_id == in_id:
        raise ValueError(f"换出与换入是同一印刷（不猜）: {out_id}")
    if counts.get(out_id, 0) < 1:
        raise ValueError(f"换出印刷不在底板（不猜）: {out_id}")
    nxt = dict(counts)
    nxt[out_id] -= 1
    if nxt[out_id] == 0:
        del nxt[out_id]
    nxt[in_id] = nxt.get(in_id, 0) + 1
    return nxt


def _parse_tech(text: str) -> tuple[str, str, str, str]:
    match = _TECH_RE.match(text.strip())
    if match is None:
        raise ValueError(
            "--tech 格式应为「换出 [out_id] → 换入 [in_id]」（不猜）: "
            f"{text}")
    return (match.group("out_name").strip(), match.group("out_id").strip(),
            match.group("in_name").strip(), match.group("in_id").strip())


def _cand_id(out_id: str, in_id: str) -> str:
    return _ID_SAFE.sub("_", f"{out_id}__{in_id}")


def _kind_name(out_ace: bool, in_ace: bool) -> str:
    return "ace-slot" if out_ace and in_ace else "print-diff"


def _merge_kind(kind: str | list[str], extra: str) -> list[str]:
    items = [kind] if isinstance(kind, str) else list(kind)
    if extra not in items:
        items.append(extra)
    return items


def _card_def(db, card_id: str, name: str | None = None):
    rec = db.get_card(card_id)
    if rec is None:
        raise ValueError(f"card_id 未命中（不猜）: {card_id}")
    if name is not None and rec.name_full != name:
        raise ValueError(
            f"印刷与卡名不一致（不猜）: {card_id}"
            f" =「{rec.name_full}」≠「{name}」")
    card_def, _warnings = carddef_from_db(rec)
    return card_def


def _expand(counts: dict[str, int]) -> list[str]:
    return [cid for cid in sorted(counts) for _ in range(counts[cid])]


def _violations(db, counts: dict[str, int]) -> list[str]:
    snaps = db.snapshots("standard")
    if not snaps:
        raise ValueError("db 无 standard 合法性快照，无法校验候选")
    report = db.validate_deck(
        _expand(counts), snaps[-1].effective_from, "standard")
    return [str(v) for v in report.violations]


def _deck_text(counts: dict[str, int], names: dict[str, str]) -> str:
    lines: list[str] = []
    for cid in sorted(counts):
        lines.extend(f"1 {names[cid]} [{cid}]" for _ in range(counts[cid]))
    if len(lines) != 60:
        raise ValueError(f"换后牌表为 {len(lines)} 张，应为 60")
    return "\n".join(lines) + "\n"


def _names_for(db, counts: dict[str, int]) -> dict[str, str]:
    names = {}
    for cid in counts:
        rec = db.get_card(cid)
        if rec is None:
            raise ValueError(f"card_id 未命中（不猜）: {cid}")
        names[cid] = rec.name_full
    return names


def _candidate(out_id: str, in_id: str, out_name: str, in_name: str,
               kind: str | list[str], n_lists: int) -> dict:
    cid = _cand_id(out_id, in_id)
    return {
        "id": cid,
        "kind": kind,
        "out": {"name": out_name, "card_id": out_id, "count_delta": -1},
        "in": {"name": in_name, "card_id": in_id, "count_delta": 1},
        "n_lists": n_lists,
        "decklist": f"candidates/{cid}.deck.txt",
    }


def _render_md(payload: dict) -> str:
    lines = [
        HEADER,
        "",
        POPULATION_SOURCE,
        "",
        f"底板：{payload['base_deck_id']}（{payload['archetype']}）",
        (f"窗口：{payload['window']['from']} .. {payload['window']['to']}"),
        (f"对照表 {payload['population']['n_lists']} / "
         f"family_size {payload['family_size']} / omitted {payload['omitted']}"),
        "",
        "id | kind | 换出 | 换入 | n_lists",
    ]
    for cand in payload["candidates"]:
        kind = cand["kind"]
        kind_text = kind if isinstance(kind, str) else "+".join(kind)
        lines.append(
            f"{cand['id']} | {kind_text} | "
            f"{cand['out']['name']} [{cand['out']['card_id']}] "
            f"{cand['out']['count_delta']} | "
            f"{cand['in']['name']} [{cand['in']['card_id']}] "
            f"{cand['in']['count_delta']} | {cand['n_lists']}"
        )
    return "\n".join(lines) + "\n"


def _prep_body(name: str, pool_path: str, matrix_snap: str,
               date_from: str, date_to: str, archetype: str, deck_id: str,
               modified: str, family_size: int, seed_start: int) -> str:
    payload = {
        "name": name,
        "pool": pool_path,
        "matrix_snap": matrix_snap,
        "field": {"date_from": date_from, "date_to": date_to},
        "entry": {
            "archetype": archetype,
            "deck_id": deck_id,
            "modified": modified,
        },
        "family_size": family_size,
        "games_per_cell": GAMES_PER_CELL,
        "seed_start": seed_start,
        "agents": "heuristic",
    }
    dumped = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    return f"# {HEADER}\n{dumped}"


def run_list_only(
    *,
    deck_id: str,
    db_path: str,
    date_from: str,
    date_to: str,
    pool_path: str,
    out_dir: str | Path,
    cards_dir: str | Path = "cards",
    top_k: int = TOP_K_DEFAULT,
    tech: tuple[str, ...] = (),
    seed_start: int | None = None,
    matrix_snap: str | None = None,
) -> dict:
    """写出邻域短清单。不跑对局，不采纳任何替换。"""
    if top_k < 1 or top_k > TOP_K_MAX:
        raise ValueError(f"--top-k 须在 1..{TOP_K_MAX}（上限 {TOP_K_MAX}）")
    if (seed_start is None) != (matrix_snap is None):
        raise ValueError("--seed-start 与 --matrix-snap 须同进同退")

    conn = _connect_ro(db_path)
    try:
        archetype, base_counts = _load_base(conn, deck_id)
        population = _load_population(
            conn, archetype, deck_id, date_from, date_to)
    finally:
        conn.close()

    pool = load_target_pool(pool_path)
    if not any(d.archetype == archetype for d in pool.decks):
        raise ValueError(
            f"底板 archetype「{archetype}」不在卡池 {pool_path}（不猜）")

    observed: dict[tuple[str, str], set[str]] = {}
    for did, counts in population.items():
        swap = one_card_swap(base_counts, counts)
        if swap is not None:
            observed.setdefault(swap, set()).add(did)
    eligible = sorted(
        (pair for pair, decks in observed.items() if len(decks) >= 2),
        key=lambda pair: (-len(observed[pair]), pair[0], pair[1]))

    parsed = [_parse_tech(item) for item in tech]
    deck_texts: dict[str, str] = {}
    legal: list[tuple[str, str]] = []
    meta: dict[tuple[str, str], tuple[str, str, str]] = {}

    if eligible or parsed:
        db = open_backend(str(db_path))
        try:
            library = load_card_dir(cards_dir)
            for pair in eligible:
                out_id, in_id = pair
                out_def = _card_def(db, out_id)
                in_def = _card_def(db, in_id)
                if dsl_reject_reason(in_def, library):
                    continue
                swapped = _apply_swap(base_counts, out_id, in_id)
                if _violations(db, swapped):
                    continue
                legal.append(pair)
                meta[pair] = (
                    out_def.name, in_def.name,
                    _kind_name(out_def.is_ace_spec, in_def.is_ace_spec))
                deck_texts[_cand_id(out_id, in_id)] = _deck_text(
                    swapped, _names_for(db, swapped))
            for out_name, out_id, in_name, in_id in parsed:
                out_def = _card_def(db, out_id, out_name)
                in_def = _card_def(db, in_id, in_name)
                if base_counts.get(out_id, 0) < 1:
                    raise ValueError(f"换出印刷不在底板（不猜）: {out_id}")
                reason = dsl_reject_reason(in_def, library)
                if reason:
                    raise ValueError(reason)
                swapped = _apply_swap(base_counts, out_id, in_id)
                violations = _violations(db, swapped)
                if violations:
                    raise ValueError(
                        "换后牌表未过 validate_deck（不猜）: "
                        + "; ".join(violations))
                pair = (out_id, in_id)
                meta[pair] = (
                    out_def.name, in_def.name,
                    _kind_name(out_def.is_ace_spec, in_def.is_ace_spec))
                deck_texts[_cand_id(out_id, in_id)] = _deck_text(
                    swapped, _names_for(db, swapped))
        finally:
            db.close()

    chosen = legal[:top_k]
    omitted_pairs = legal[top_k:]
    omitted = len(omitted_pairs)
    candidates: list[dict] = []
    by_pair: dict[tuple[str, str], dict] = {}
    for pair in chosen:
        out_id, in_id = pair
        out_name, in_name, kind = meta[pair]
        cand = _candidate(
            out_id, in_id, out_name, in_name, kind, len(observed[pair]))
        candidates.append(cand)
        by_pair[pair] = cand

    for out_name, out_id, in_name, in_id in parsed:
        pair = (out_id, in_id)
        natural = meta[pair][2]
        if pair in by_pair:
            by_pair[pair]["kind"] = _merge_kind(by_pair[pair]["kind"], "owner-tech")
            continue
        if pair in omitted_pairs:
            omitted -= 1
            kind: str | list[str] = _merge_kind(natural, "owner-tech")
            n_lists = len(observed[pair])
        elif pair in observed:
            kind = _merge_kind(natural, "owner-tech")
            n_lists = len(observed[pair])
        else:
            kind = "owner-tech"
            n_lists = 0
        cand = _candidate(out_id, in_id, out_name, in_name, kind, n_lists)
        candidates.append(cand)
        by_pair[pair] = cand

    payload = {
        "base_deck_id": deck_id,
        "archetype": archetype,
        "window": {"from": date_from, "to": date_to},
        "population": {"n_lists": len(population), "source": POPULATION_SOURCE},
        "family_size": len(candidates),
        "omitted": omitted,
        "candidates": candidates,
    }
    _write(Path(out_dir), payload, deck_texts, pool_path, matrix_snap,
           seed_start)
    return payload


def _write(out: Path, payload: dict, deck_texts: dict[str, str],
           pool_path: str, matrix_snap: str | None,
           seed_start: int | None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    cand_dir = out / "candidates"
    cand_dir.mkdir(exist_ok=True)
    for cand in payload["candidates"]:
        text = deck_texts[cand["id"]]
        (cand_dir / f"{cand['id']}.deck.txt").write_text(text, encoding="utf-8")
    (out / "shortlist.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    (out / "shortlist.md").write_text(_render_md(payload), encoding="utf-8")
    if seed_start is None:
        return
    assert matrix_snap is not None
    prep = out / "prep"
    prep.mkdir(exist_ok=True)
    tail = str(payload["base_deck_id"]).split(":")[-1]
    for index, cand in enumerate(payload["candidates"]):
        modified = str((cand_dir / f"{cand['id']}.deck.txt").resolve())
        body = _prep_body(
            name=f"shortlist-{tail}-{cand['id']}",
            pool_path=pool_path,
            matrix_snap=matrix_snap,
            date_from=payload["window"]["from"],
            date_to=payload["window"]["to"],
            archetype=payload["archetype"],
            deck_id=payload["base_deck_id"],
            modified=modified,
            family_size=payload["family_size"],
            seed_start=seed_start + index * GAMES_PER_CELL,
        )
        (prep / f"{cand['id']}.yml").write_text(body, encoding="utf-8")
