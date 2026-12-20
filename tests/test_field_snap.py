# task 156：bfsim field-snap——场快照导出 + 就绪探针测试

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from battlefrontier.runner.field_snap import (
    STATS_USAGE_KW,
    export_field_snap,
    probe_field_freshness,
)


class _StubRow:
    def __init__(self, d: dict) -> None:
        self._d = d

    def model_dump(self, mode: str = "json") -> dict:
        return dict(self._d)


class _StubRes:
    def __init__(self, data: list[dict], meta: dict) -> None:
        self.data = [_StubRow(d) for d in data]
        self.meta = meta


class _StubDb:
    def __init__(self, res: _StubRes) -> None:
        self._res = res
        self.calls: dict = {}
        self.closed = False

    def stats_usage(self, **kw):
        self.calls = kw
        return self._res

    def close(self) -> None:
        self.closed = True


def _make_upstream(tmp_path: Path, rows: list[dict], meta: dict) -> tuple[str, _StubDb]:
    db_path = str(tmp_path / "upstream.db")
    # task 158：签名 n_qualified 走真实 qualified_count SQL——造最小
    # v_tournament_weights 表（0 合格赛事），user_version=3 锚数据版本
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE v_tournament_weights (tournament_id INTEGER,"
                " date TEXT, basis TEXT, division TEXT, weight REAL,"
                " is_qual INTEGER, is_team INTEGER, static_weight REAL)")
    con.execute("PRAGMA user_version=3")
    con.commit()
    con.close()
    stub = _StubDb(_StubRes(rows, meta))
    return db_path, stub


def test_export_结构与口径逐键锁定(tmp_path, monkeypatch):
    import battlefrontier.runner.field_snap as fs

    db_path, stub = _make_upstream(tmp_path, [{"group_key": "甲", "value": 0.5}],
                                   {"n_tournaments": 19, "date_from": "2026-11-01",
                                    "date_to": "2026-11-15"})
    monkeypatch.setattr(fs, "open_backend", lambda p: stub)

    out = tmp_path / "snap.json"
    snap = export_field_snap(db_path, "2026-11-01", "2026-11-15", out,
                             as_of="2026-11-22")

    # 调用口径与 t152 探针逐键一致（除窗口参数外全部钉死）
    assert stub.calls["date_from"] == "2026-11-01"
    assert stub.calls["date_to"] == "2026-11-15"
    for k, v in STATS_USAGE_KW.items():
        assert stub.calls[k] == v, f"stats_usage 口径漂移: {k}"
    assert stub.closed

    written = json.loads(out.read_text(encoding="utf-8"))
    assert written == snap
    assert written["meta"]["n_tournaments"] == 19
    assert written["meta"]["as_of"] == "2026-11-22"  # 钉运行日
    assert written["data"] == [{"group_key": "甲", "value": 0.5}]
    # task 158：签名三键；task 161：+ 内容签名
    sig = written["meta"]["sig"]
    assert sig["window"] == ["2026-11-01", "2026-11-15"]
    assert sig["n_qualified"] == 0
    assert sig["data_version"] == "user_version=3"
    assert len(sig["content_sha256"]) == 64


def test_export_as_of_缺省取当日(tmp_path, monkeypatch):
    import battlefrontier.runner.field_snap as fs

    db_path, stub = _make_upstream(tmp_path, [], {"n_tournaments": 0})
    monkeypatch.setattr(fs, "open_backend", lambda p: stub)
    out = tmp_path / "snap.json"
    snap = export_field_snap(db_path, "2026-11-01", "2026-11-15", out)
    assert snap["meta"]["as_of"] == fs.today_iso()


def _write_weights_db(path: Path, dates: list[tuple[str, str, str]],
                      *, user_version: int = 3) -> str:
    """造上游 v_tournament_weights 最小表：(date, basis, division) 行——
    is_qual/is_team=0、static_weight=1.0（默认行均合格，对齐 _base_meta 口径）。"""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE v_tournament_weights (tournament_id INTEGER, date TEXT,"
                " basis TEXT, division TEXT, weight REAL,"
                " is_qual INTEGER, is_team INTEGER, static_weight REAL)")
    for i, (d, b, div) in enumerate(dates):
        con.execute("INSERT INTO v_tournament_weights VALUES (?,?,?,?,?,?,?,?)",
                    (i, d, b, div, 1.0, 0, 0, 1.0))
    con.execute(f"PRAGMA user_version={user_version}")
    con.commit()
    con.close()
    return str(path)


def _write_sig_snap(path: Path, *, n_qualified: int = 2,
                    user_version: int = 3) -> Path:
    """带 task 158 签名的快照（窗 11-01..11-15，签名与 _write_weights_db
    的默认 fixture 同源：前两行合格）。"""
    snap = {"meta": {"date_to": "2026-11-15",
                     "sig": {"window": ["2026-11-01", "2026-11-15"],
                             "n_qualified": n_qualified,
                             "data_version": f"user_version={user_version}"}},
            "data": []}
    path.write_text(json.dumps(snap), encoding="utf-8")
    return path


def test_probe_无基线(tmp_path):
    db = _write_weights_db(tmp_path / "up.db", [("2026-11-15", "cn", "master")])
    status, detail = probe_field_freshness(db, None)
    assert status == "no_baseline"
    assert "2026-11-15" in detail


def test_probe_fresh_上游不超出窗(tmp_path):
    db = _write_weights_db(tmp_path / "up.db", [("2026-11-15", "cn", "master")])
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"meta": {"date_to": "2026-11-15"}, "data": []}),
                    encoding="utf-8")
    status, detail = probe_field_freshness(db, snap)
    assert status == "fresh"
    assert "2026-11-15" in detail


def test_probe_stale_上游超出窗(tmp_path):
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-15", "cn", "master"),
        ("2026-11-20", "cn", "master"),   # 新数据
        ("2026-11-20", "intl_aligned", "master"),  # 其他 basis 不计
        ("2026-11-21", "cn", "junior"),   # 非 master 不计
    ])
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"meta": {"date_to": "2026-11-15"}, "data": []}),
                    encoding="utf-8")
    status, detail = probe_field_freshness(db, snap)
    assert status == "stale"
    assert "2026-11-20" in detail and "2026-11-15" in detail
    assert "newer" in detail


# ── task 158：签名双判（newer / backfill）──────────────────────────

def test_probe_签名一致_fresh(tmp_path):
    """同窗同数据：n_qualified 与 data_version 全等 → fresh。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    status, detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"
    assert "签名一致" in detail


def test_probe_同窗回填合格赛事_stale_backfill(tmp_path):
    """同窗补入合格赛事（MAX(date) 不动）→ stale 且注明 backfill。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
        ("2026-11-12", "cn", "master"),   # 同窗回填（tournament_id 不同 → DISTINCT +1）
    ])
    status, detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "stale"
    assert "backfill" in detail and "2→3" in detail


def test_probe_同窗仅新增被筛除赛事_still_fresh(tmp_path):
    """同窗新增 junior/其他 basis（口径外）→ 计数不变 → 仍 fresh 不误报。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
        ("2026-11-12", "cn", "junior"),          # 被筛除
        ("2026-11-13", "intl_aligned", "master"),  # 其他 basis
    ])
    status, _detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"


def test_probe_同窗新增未加权赛事_still_fresh(tmp_path):
    """static_weight IS NULL（数据未完备）的赛事不计入签名口径——独立复验
    实证该过滤是真库 41 vs meta 19 的差异源；同窗新增未加权赛事不误报。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO v_tournament_weights "
                "VALUES (99, '2026-11-12', 'cn', 'master', 1.0, 0, 0, NULL)")
    con.commit()
    con.close()
    status, _detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"


def test_probe_数据版本变更_stale_backfill(tmp_path):
    """上游 user_version 变（同窗数据修订）→ stale backfill。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ], user_version=9)  # 签名锚的是 3
    status, detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "stale"
    assert "backfill" in detail and "user_version=3→user_version=9" in detail


def test_probe_无签名旧快照_降级日期比对(tmp_path):
    db = _write_weights_db(tmp_path / "up.db", [("2026-11-15", "cn", "master")])
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"meta": {"date_to": "2026-11-15"}, "data": []}),
                    encoding="utf-8")
    status, detail = probe_field_freshness(db, snap)
    assert status == "fresh"
    assert "降级" in detail


# ── task 162：newer 判定收紧到合格口径（未加权/组队/资格赛不误报）─────

def _insert_row(db: str, tid: int, date: str, *, is_qual: int = 0,
                is_team: int = 0, static_weight: float | None = 1.0) -> None:
    con = sqlite3.connect(db)
    con.execute("INSERT INTO v_tournament_weights VALUES (?,?,?,?,?,?,?,?)",
                (tid, date, "cn", "master", 1.0, is_qual, is_team,
                 static_weight))
    con.commit()
    con.close()


def test_probe_窗外新增未加权赛事_still_fresh(tmp_path):
    """task 162：窗外仅新增 static_weight IS NULL 赛事（未加权/预告，永远
    进不了快照）→ 不判 stale。真库误报面：11-28/29 预告赛事行使探针持续
    误报 newer。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    _insert_row(db, 99, "2026-11-20", static_weight=None)
    status, _detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"


def test_probe_窗外新增组队赛_still_fresh(tmp_path):
    """task 162：窗外仅新增 is_team=1 赛事 → 不判 stale。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    _insert_row(db, 99, "2026-11-20", is_team=1)
    status, _detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"


def test_probe_窗外新增资格赛_still_fresh(tmp_path):
    """task 162：窗外仅新增 is_qual=1 赛事 → 不判 stale。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    _insert_row(db, 99, "2026-11-20", is_qual=1)
    status, _detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"


def test_probe_窗外新增合格赛事_stale_newer(tmp_path):
    """task 162 对照：窗外新增合格赛事 → 仍 stale/newer（收紧不误伤正报）。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    _insert_row(db, 99, "2026-11-20")
    status, detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "stale"
    assert "newer" in detail and "2026-11-20" in detail


def test_probe_全库无合格赛事_no_baseline(tmp_path):
    """task 162：库内仅有未加权/组队赛事 → 合格口径 MAX(date) 为空 →
    no_baseline（不再把不合格赛事日期当「上游最新赛事」报出）。"""
    db = _write_weights_db(tmp_path / "up.db", [])
    _insert_row(db, 99, "2026-11-20", static_weight=None)
    _insert_row(db, 100, "2026-11-21", is_team=1)
    status, detail = probe_field_freshness(db, None)
    assert status == "no_baseline"
    assert "合格" in detail


# ── task 161：内容签名（同窗纯内容修订检测 + 能力边界明示）──────────

def test_export_sig_含内容签名(tmp_path, monkeypatch):
    """sig 增 content_sha256（合格行内容哈希，best-effort 检测
    「计数与日期不变、仅修订内容」的修订路径）。"""
    import battlefrontier.runner.field_snap as fs

    db_path, stub = _make_upstream(tmp_path, [{"group_key": "甲", "value": 0.5}],
                                   {"n_tournaments": 0})
    monkeypatch.setattr(fs, "open_backend", lambda p: stub)
    out = tmp_path / "snap.json"
    export_field_snap(db_path, "2026-11-01", "2026-11-15", out)

    sig = json.loads(out.read_text(encoding="utf-8"))["meta"]["sig"]
    assert sig["window"] == ["2026-11-01", "2026-11-15"]
    assert sig["n_qualified"] == 0
    assert sig["data_version"] == "user_version=3"
    assert len(sig["content_sha256"]) == 64


def test_probe_同窗纯内容修订_stale_backfill(tmp_path):
    """日期与合格赛事数全不变，仅修订同窗一行 static_weight
    （牌表更正/权重修订路径）→ 内容签名判出 backfill。"""
    from battlefrontier.runner.field_snap import qualified_content_sha256

    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    snap = tmp_path / "snap.json"
    snap_obj = {"meta": {"date_to": "2026-11-15",
                         "sig": {"window": ["2026-11-01", "2026-11-15"],
                                 "n_qualified": 2,
                                 "data_version": "user_version=3",
                                 "content_sha256": qualified_content_sha256(
                                     db, "2026-11-01", "2026-11-15")}},
                "data": []}
    snap.write_text(json.dumps(snap_obj), encoding="utf-8")
    status, detail = probe_field_freshness(db, snap)
    assert status == "fresh"

    # 同窗纯内容修订： tournament_id=0 的 static_weight 1.0 → 2.0
    con = sqlite3.connect(db)
    con.execute("UPDATE v_tournament_weights SET static_weight=2.0 "
                "WHERE tournament_id=0")
    con.commit()
    con.close()
    status, detail = probe_field_freshness(db, snap)
    assert status == "stale"
    assert "backfill" in detail and "内容签名" in detail


def test_probe_旧快照无内容签名_能力边界注记(tmp_path):
    """旧签名（无 content_sha256）fresh 时明示检测能力边界。"""
    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    status, detail = probe_field_freshness(db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"
    assert "签名一致" in detail
    assert "不保证内容未变" in detail


# ── task 170：合格口径只保留 standard + 有表无 N 显式报告 ──────────

def _write_format_db(path: Path, rows: list[dict], *,
                     user_version: int = 3,
                     with_appearances: bool = True,
                     with_name: bool = True) -> str:
    """带 tournaments.format 的夹具。rows 键：tid/date/format，可选
    static_weight/is_qual/is_team/division/basis/name/n_appearances。"""
    con = sqlite3.connect(path)
    name_col = ", name TEXT" if with_name else ""
    con.execute(
        "CREATE TABLE tournaments (tournament_id INTEGER, date TEXT,"
        f" format TEXT, division TEXT, is_qual INTEGER, is_team INTEGER{name_col})")
    weight_name = ", name TEXT" if with_name else ""
    con.execute(
        "CREATE TABLE v_tournament_weights (tournament_id INTEGER, date TEXT,"
        " basis TEXT, division TEXT, weight REAL, is_qual INTEGER,"
        f" is_team INTEGER, static_weight REAL{weight_name})")
    if with_appearances:
        con.execute(
            "CREATE TABLE deck_appearances (tournament_id INTEGER, deck_id TEXT)")
    for row in rows:
        tid = row["tid"]
        date = row["date"]
        fmt = row.get("format", "standard")
        division = row.get("division", "master")
        is_qual = row.get("is_qual", 0)
        is_team = row.get("is_team", 0)
        basis = row.get("basis", "cn")
        weight = row.get("static_weight", 1.0)
        name = row.get("name", f"赛{tid}")
        if with_name:
            con.execute(
                "INSERT INTO tournaments VALUES (?,?,?,?,?,?,?)",
                (tid, date, fmt, division, is_qual, is_team, name))
            con.execute(
                "INSERT INTO v_tournament_weights VALUES (?,?,?,?,?,?,?,?,?)",
                (tid, date, basis, division, 1.0, is_qual, is_team, weight, name))
        else:
            con.execute(
                "INSERT INTO tournaments VALUES (?,?,?,?,?,?)",
                (tid, date, fmt, division, is_qual, is_team))
            con.execute(
                "INSERT INTO v_tournament_weights VALUES (?,?,?,?,?,?,?,?)",
                (tid, date, basis, division, 1.0, is_qual, is_team, weight))
        if with_appearances:
            for i in range(int(row.get("n_appearances", 0))):
                con.execute(
                    "INSERT INTO deck_appearances VALUES (?,?)",
                    (tid, f"deck-{tid}-{i}"))
    con.execute(f"PRAGMA user_version={user_version}")
    con.commit()
    con.close()
    return str(path)


def test_qualified_count_排除_expanded(tmp_path):
    from battlefrontier.runner.field_snap import qualified_count

    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 2, "date": "2026-11-12", "format": "expanded"},
        {"tid": 3, "date": "2026-11-15", "format": "standard"},
    ])
    assert qualified_count(db, "2026-11-01", "2026-11-15") == 2


def test_content_sha256_排除_expanded(tmp_path):
    from battlefrontier.runner.field_snap import qualified_content_sha256

    mixed = _write_format_db(tmp_path / "mixed.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 2, "date": "2026-11-12", "format": "expanded"},
        {"tid": 3, "date": "2026-11-15", "format": "standard"},
    ])
    standard_only = _write_format_db(tmp_path / "std.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 3, "date": "2026-11-15", "format": "standard"},
    ])
    assert (qualified_content_sha256(mixed, "2026-11-01", "2026-11-15")
            == qualified_content_sha256(standard_only, "2026-11-01", "2026-11-15"))


def test_probe_窗外仅新增_expanded_合格赛事_still_fresh(tmp_path):
    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 2, "date": "2026-11-15", "format": "standard"},
        {"tid": 9, "date": "2026-11-20", "format": "expanded"},
    ])
    status, detail = probe_field_freshness(
        db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"
    assert "2026-11-20" not in detail


def test_probe_窗外新增_standard_合格赛事_仍_stale(tmp_path):
    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 2, "date": "2026-11-15", "format": "standard"},
        {"tid": 9, "date": "2026-11-20", "format": "standard"},
    ])
    status, detail = probe_field_freshness(
        db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "stale"
    assert "newer" in detail and "2026-11-20" in detail


def test_轻量_fixture_无_format_列_计数与探针保持原口径(tmp_path):
    from battlefrontier.runner.field_snap import qualified_count

    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    assert qualified_count(db, "2026-11-01", "2026-11-15") == 2
    status, _detail = probe_field_freshness(
        db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"


def test_export_有_format_时打开剔除_expanded_的副本且不改上游(
        tmp_path, monkeypatch):
    import battlefrontier.runner.field_snap as fs

    db_path = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 2, "date": "2026-11-12", "format": "expanded"},
        {"tid": 3, "date": "2026-11-15", "format": "standard"},
    ])
    before = Path(db_path).read_bytes()
    opened: list[str] = []
    copy_formats: list[set[str]] = []
    stub = _StubDb(_StubRes(
        [{"group_key": "甲", "value": 0.5}],
        {"n_tournaments": 2, "date_from": "2026-11-01",
         "date_to": "2026-11-15"}))

    def fake_open(path):
        opened.append(str(path))
        con = sqlite3.connect(path)
        copy_formats.append(
            {r[0] for r in con.execute("SELECT format FROM tournaments")})
        con.close()
        return stub

    monkeypatch.setattr(fs, "open_backend", fake_open)
    out = tmp_path / "snap.json"
    snap = fs.export_field_snap(
        db_path, "2026-11-01", "2026-11-15", out, as_of="2026-12-20")

    assert opened and opened[0] != db_path
    assert copy_formats == [{"standard"}]
    assert Path(db_path).read_bytes() == before
    assert snap["meta"]["format"] == "standard"
    assert snap["meta"]["sig"]["format"] == "standard"
    assert snap["meta"]["sig"]["n_qualified"] == 2


def test_export_无_format_列仍打开原路径(tmp_path, monkeypatch):
    import battlefrontier.runner.field_snap as fs

    db_path, stub = _make_upstream(
        tmp_path, [{"group_key": "甲", "value": 0.5}],
        {"n_tournaments": 0, "date_from": "2026-11-01",
         "date_to": "2026-11-15"})
    opened: list[str] = []

    def fake_open(path):
        opened.append(str(path))
        return stub

    monkeypatch.setattr(fs, "open_backend", fake_open)
    snap = fs.export_field_snap(
        db_path, "2026-11-01", "2026-11-15", tmp_path / "snap.json")
    assert opened == [db_path]
    assert "format" not in snap["meta"]
    assert "format" not in snap["meta"]["sig"]


def test_export_jsonl_目录不误标_format(tmp_path, monkeypatch):
    """jsonl dist 目录未做 format 过滤，不得把 meta/sig 标成 standard。"""
    import battlefrontier.runner.field_snap as fs

    dist = tmp_path / "dist"
    dist.mkdir()
    stub = _StubDb(_StubRes(
        [{"group_key": "甲", "value": 0.5}],
        {"n_tournaments": 2, "date_from": "2026-11-01",
         "date_to": "2026-11-15"}))
    monkeypatch.setattr(fs, "open_backend", lambda _p: stub)
    monkeypatch.setattr(fs, "qualified_count", lambda *_a, **_k: 2)
    monkeypatch.setattr(fs, "qualified_content_sha256", lambda *_a, **_k: "a" * 64)
    monkeypatch.setattr(fs, "_sig_data_version", lambda _p: "jsonl_schema=1")
    snap = fs.export_field_snap(
        dist, "2026-11-01", "2026-11-15", tmp_path / "snap.json")
    assert "format" not in snap["meta"]
    assert "format" not in snap["meta"]["sig"]


def test_write_standard_copy_异常不留临时文件(tmp_path, monkeypatch):
    """backup 或剔除阶段抛错时，调用方拿不到路径，临时 .db 必须删掉。"""
    import tempfile

    import pytest

    import battlefrontier.runner.field_snap as fs

    db_path = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 2, "date": "2026-11-12", "format": "expanded"},
    ])
    created: list[str] = []
    real_mkstemp = tempfile.mkstemp

    def tracking_mkstemp(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        created.append(name)
        return fd, name

    def boom_backup(*_args, **_kwargs):
        raise sqlite3.OperationalError("backup failed")

    monkeypatch.setattr(fs.tempfile, "mkstemp", tracking_mkstemp)
    monkeypatch.setattr(fs, "_backup_sqlite", boom_backup)
    stub = _StubDb(_StubRes([], {"n_tournaments": 0}))
    monkeypatch.setattr(fs, "open_backend", lambda _p: stub)

    with pytest.raises(sqlite3.OperationalError, match="backup failed"):
        fs.export_field_snap(
            db_path, "2026-11-01", "2026-11-15", tmp_path / "snap.json")

    assert created
    assert not Path(created[0]).exists()


def test_probe_旧快照无_format_键不崩(tmp_path):
    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard"},
        {"tid": 2, "date": "2026-11-15", "format": "standard"},
    ])
    status, detail = probe_field_freshness(
        db, _write_sig_snap(tmp_path / "snap.json"))
    assert status == "fresh"
    assert "签名一致" in detail


def _write_window_snap(path: Path, *, n_qualified: int = 2) -> Path:
    snap = {"meta": {"date_from": "2026-11-01", "date_to": "2026-11-15",
                     "sig": {"window": ["2026-11-01", "2026-11-15"],
                             "n_qualified": n_qualified,
                             "data_version": "user_version=3"}},
            "data": []}
    path.write_text(json.dumps(snap), encoding="utf-8")
    return path


def test_probe_有表无N_显式报告且_fresh_不改判定(tmp_path):
    from battlefrontier.runner.field_snap import (
        format_field_snap_probe,
        probe_field_snap,
    )

    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard",
         "n_appearances": 8},
        {"tid": 2, "date": "2026-11-15", "format": "standard",
         "n_appearances": 8},
        {"tid": 7, "date": "2026-11-12", "format": "standard",
         "static_weight": None, "n_appearances": 16,
         "name": "个人常规赛甲"},
        {"tid": 8, "date": "2026-11-18", "format": "standard",
         "static_weight": None, "n_appearances": 4,
         "name": "个人常规赛乙"},
    ])
    result = probe_field_snap(db, _write_window_snap(tmp_path / "snap.json"))
    assert result["status"] == "fresh"
    pending = result["unweighted_with_lists"]
    assert pending["count"] == 2
    ids = {row["tournament_id"] for row in pending["tournaments"]}
    assert ids == {7, 8}
    by_id = {row["tournament_id"]: row for row in pending["tournaments"]}
    assert by_id[7]["date"] == "2026-11-12"
    assert by_id[7]["n_appearances"] == 16
    assert by_id[7]["name"] == "个人常规赛甲"
    text = format_field_snap_probe(result)
    assert "有 2 场有牌表但无权重/人数，未进合格口径" in text
    assert "个人常规赛甲" in text
    status, detail = probe_field_freshness(
        db, _write_window_snap(tmp_path / "snap2.json"))
    assert status == "fresh"
    assert "有 2 场有牌表但无权重/人数，未进合格口径" in detail


def test_probe_零出场空预告不报有表无N(tmp_path):
    from battlefrontier.runner.field_snap import probe_field_snap

    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard",
         "n_appearances": 8},
        {"tid": 2, "date": "2026-11-15", "format": "standard",
         "n_appearances": 8},
        {"tid": 9, "date": "2026-11-20", "format": "standard",
         "static_weight": None, "n_appearances": 0,
         "name": "空预告"},
    ])
    result = probe_field_snap(db, _write_window_snap(tmp_path / "snap.json"))
    assert result["status"] == "fresh"
    assert result["unweighted_with_lists"]["count"] == 0
    assert result["unweighted_with_lists"]["tournaments"] == []


def test_probe_expanded_有表无N_不进告警(tmp_path):
    from battlefrontier.runner.field_snap import probe_field_snap

    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard",
         "n_appearances": 8},
        {"tid": 2, "date": "2026-11-15", "format": "standard",
         "n_appearances": 8},
        {"tid": 9, "date": "2026-11-12", "format": "expanded",
         "static_weight": None, "n_appearances": 20,
         "name": "开放赛制未加权"},
    ])
    result = probe_field_snap(db, _write_window_snap(tmp_path / "snap.json"))
    assert result["status"] == "fresh"
    assert result["unweighted_with_lists"]["count"] == 0


def test_probe_缺_deck_appearances_不崩不误报(tmp_path):
    from battlefrontier.runner.field_snap import probe_field_snap

    db = _write_weights_db(tmp_path / "up.db", [
        ("2026-11-10", "cn", "master"),
        ("2026-11-15", "cn", "master"),
    ])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO v_tournament_weights "
                "VALUES (99, '2026-11-12', 'cn', 'master', 1.0, 0, 0, NULL)")
    con.commit()
    con.close()
    result = probe_field_snap(db, _write_window_snap(tmp_path / "snap.json"))
    assert result["status"] == "fresh"
    assert result["unweighted_with_lists"]["count"] == 0


def test_cli_probe_有表无N_fresh_仍退出0(tmp_path, capsys):
    from battlefrontier.cli import main as cli_main

    db = _write_format_db(tmp_path / "up.db", [
        {"tid": 1, "date": "2026-11-10", "format": "standard",
         "n_appearances": 8},
        {"tid": 2, "date": "2026-11-15", "format": "standard",
         "n_appearances": 8},
        {"tid": 7, "date": "2026-11-12", "format": "standard",
         "static_weight": None, "n_appearances": 16,
         "name": "个人常规赛甲"},
    ])
    snap = _write_window_snap(tmp_path / "snap.json")
    rc = cli_main(["field-snap", "--probe", "--db", db, "--snap", str(snap)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "[fresh]" in out
    assert "有 1 场有牌表但无权重/人数，未进合格口径" in out
    assert "个人常规赛甲" in out
