"""task 073：只读对阵对照。临时库，不填正式数字。"""

import json
import sqlite3

import pytest

from battlefrontier.cli import main
from battlefrontier.data.pairings import pairing_contrast
from battlefrontier.report.pairing_pack import (
    format_pairing_contrast,
    write_pairing_pack,
)

POOL = """
version: 9
locked_at: "2026-10-28"
query:
  window: "2025-04-11..2025-08-31"
  division: master
  basis: intl_aligned
  min_n: 1
  n_tournaments: 1
  snapshot: standard-2026-09-16
  name_group_rules_hash: abc
decks:
  - {archetype: 甲, en_archetype: Alpha, wur: 0.6, n: 10, deck_id: "mik_moe:1"}
  - {archetype: 乙, en_archetype: Beta, wur: 0.4, n: 10, deck_id: "mik_moe:2"}
"""


def _db(tmp_path):
    path = tmp_path / "p.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE v_tournament_weights (
          tournament_id TEXT, date TEXT, division TEXT, basis TEXT
        );
        CREATE TABLE v_pairing_players (
          tournament_id TEXT, phase INT, round INT, table_no INT,
          archetype_name_1 TEXT, archetype_name_2 TEXT, winner_side INT
        );
        """
    )
    conn.executemany(
        "INSERT INTO v_tournament_weights VALUES (?,?,?,?)",
        [
            ("t1", "2025-05-01", "master", "intl_aligned"),
            ("t2", "2024-01-01", "master", "intl_aligned"),
            ("t3", "2025-06-01", "senior", "intl_aligned"),
            ("t4", "2025-06-01", "master", "cn"),
        ],
    )
    conn.executemany(
        "INSERT INTO v_pairing_players VALUES (?,?,?,?,?,?,?)",
        [
            ("t1", 1, 1, 1, "Alpha", "Beta", 1),
            ("t1", 1, 1, 2, "Alpha", "Beta", 2),
            ("t1", 1, 1, 3, "Alpha", "Alpha", 1),
            ("t1", 1, 1, 4, "Alpha", "Beta", 0),
            ("t2", 1, 1, 1, "Alpha", "Beta", 1),
            ("t3", 1, 1, 1, "Alpha", "Beta", 1),
            ("t4", 1, 1, 1, "Alpha", "Beta", 1),
            ("t1", 1, 2, 1, "Gamma", "Beta", 1),
        ],
    )
    conn.commit()
    conn.close()
    return path


def test_contrast_keeps_only_in_pool_decided_games(tmp_path) -> None:
    rep = pairing_contrast(
        _db(tmp_path), ["Alpha", "Beta"],
        date_from="2025-04-11", date_to="2025-08-31", basis="intl_aligned",
    )
    by = {(c.archetype, c.opponent): c for c in rep.cells}
    assert by[("Alpha", "Beta")].n == 2
    assert by[("Alpha", "Beta")].wins == 1
    assert by[("Beta", "Alpha")].wins == 1
    assert rep.sample_total == 3
    assert [row.winner_side for row in rep.sample] == [1, 2, 0]
    assert all(row.archetype_1 != row.archetype_2 for row in rep.sample)


def test_readonly_refuses_insert(tmp_path) -> None:
    path = _db(tmp_path)
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        try:
            conn.execute("INSERT INTO v_pairing_players VALUES ('x',1,1,1,'A','B',1)")
        except sqlite3.OperationalError:
            return
        raise AssertionError("只读连接不应写入")
    finally:
        conn.close()


def test_pack_shares_cell_numbers(tmp_path) -> None:
    rep = pairing_contrast(
        _db(tmp_path), ["Alpha", "Beta"],
        date_from="2025-04-11", date_to="2025-08-31", basis="intl_aligned",
        sample_limit=1,
    )
    paths = write_pairing_pack(tmp_path / "pack", rep)
    text = format_pairing_contrast(rep)
    assert text in paths["md"].read_text(encoding="utf-8")
    assert "Alpha vs Beta" in paths["html"].read_text(encoding="utf-8")
    payload = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert payload["cells"][0]["n"] == rep.cells[0].n
    assert payload["cells"][0]["wins"] == rep.cells[0].wins
    assert payload["cells"][0]["winrate"] == rep.cells[0].winrate
    assert payload["sample_total"] == 3
    assert len(payload["sample"]) == 1


def test_cli_pairings_writes_pack(tmp_path, capsys) -> None:
    pool = tmp_path / "pool.yml"
    pool.write_text(POOL, encoding="utf-8")
    out = tmp_path / "out"
    rc = main([
        "pairings", "--pool", str(pool), "--db", str(_db(tmp_path)),
        "--date-from", "2025-04-11", "--date-to", "2025-08-31",
        "--basis", "intl_aligned", "--out", str(out),
    ])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "n=2" in captured and "对阵包：" in captured
    assert (out / "pairings.csv").is_file()
    assert (out / "pairings.md").is_file()


# ── pairings 查询路径：省略窗口不得再静默套用 calibration 日历默认 ──

STALE_FROM = "2025-04-11"
STALE_TO = "2025-08-31"


def _assert_pairings_window_refused(rc: int, out_dir, text: str) -> None:
    assert rc == 1
    assert not (out_dir / "pairings.md").exists()
    assert not (out_dir / "pairings.csv").exists()
    assert not (out_dir / "pairings.json").exists()
    assert not (out_dir / "pairings.html").exists()
    assert "--date-from" in text and "--date-to" in text
    assert "必须" in text
    assert STALE_FROM not in text
    assert STALE_TO not in text
    assert "真实对阵对照" not in text
    assert "对阵包：" not in text


def test_cli_pairings_省略两端窗口失败且不查库(tmp_path, capsys) -> None:
    pool = tmp_path / "pool.yml"
    pool.write_text(POOL, encoding="utf-8")
    out = tmp_path / "out"
    missing_db = tmp_path / "missing.db"
    rc = main([
        "pairings", "--pool", str(pool), "--db", str(missing_db),
        "--out", str(out),
    ])
    _assert_pairings_window_refused(rc, out, capsys.readouterr().out)


def test_cli_pairings_只给起点失败(tmp_path, capsys) -> None:
    pool = tmp_path / "pool.yml"
    pool.write_text(POOL, encoding="utf-8")
    out = tmp_path / "out"
    rc = main([
        "pairings", "--pool", str(pool), "--db", str(_db(tmp_path)),
        "--date-from", STALE_FROM, "--out", str(out),
    ])
    _assert_pairings_window_refused(rc, out, capsys.readouterr().out)


def test_cli_pairings_只给终点失败(tmp_path, capsys) -> None:
    pool = tmp_path / "pool.yml"
    pool.write_text(POOL, encoding="utf-8")
    out = tmp_path / "out"
    rc = main([
        "pairings", "--pool", str(pool), "--db", str(_db(tmp_path)),
        "--date-to", STALE_TO, "--out", str(out),
    ])
    _assert_pairings_window_refused(rc, out, capsys.readouterr().out)


def test_cli_pairings_help_不展示日历默认窗(capsys) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["pairings", "--help"])
    assert caught.value.code == 0
    text = capsys.readouterr().out
    assert STALE_FROM not in text
    assert STALE_TO not in text
    assert "必填" in text
    assert "无日历默认" in text


def test_cli_pairings_显式传入旧窗口仍照写(tmp_path, capsys) -> None:
    """手写 2025-04-11..2025-08-31 仍合法；禁止的是不传参时的静默套用。"""
    pool = tmp_path / "pool.yml"
    pool.write_text(POOL, encoding="utf-8")
    out = tmp_path / "out"
    rc = main([
        "pairings", "--pool", str(pool), "--db", str(_db(tmp_path)),
        "--date-from", STALE_FROM, "--date-to", STALE_TO,
        "--out", str(out),
    ])
    assert rc == 0
    text = capsys.readouterr().out
    assert f"窗口 {STALE_FROM}..{STALE_TO}" in text
    payload = json.loads((out / "pairings.json").read_text(encoding="utf-8"))
    assert payload["date_from"] == STALE_FROM
    assert payload["date_to"] == STALE_TO


def test_cli_pairings_显式换窗改报告(tmp_path, capsys) -> None:
    """夹具对局在 2025-05-01；空窗与旧日历窗的 stdout 不同。"""
    pool = tmp_path / "pool.yml"
    pool.write_text(POOL, encoding="utf-8")
    db = _db(tmp_path)

    def run(date_from: str, date_to: str, tag: str) -> str:
        out = tmp_path / tag
        rc = main([
            "pairings", "--pool", str(pool), "--db", str(db),
            "--date-from", date_from, "--date-to", date_to,
            "--out", str(out),
        ])
        assert rc == 0
        text = capsys.readouterr().out
        assert "真实对阵对照" in text
        return text

    live = run(STALE_FROM, STALE_TO, "live")
    empty = run("2024-01-01", "2024-01-02", "empty")
    assert live != empty
    assert f"窗口 {STALE_FROM}..{STALE_TO}" in live
    assert "窗口 2024-01-01..2024-01-02" in empty
