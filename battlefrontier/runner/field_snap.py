"""task 156：bfsim field-snap——场快照导出 + 就绪探针。

导出 = 上游 stats_usage 钉口径调用的产品化（t152_field_refresh.py 同款，
调用参数逐键锁定，改口径须改测试）；探针 = 上游最新合格赛事日期 vs 既有快照
窗口终点的就绪检查（Owner 规划 ③：回答「现在刷新能不能拿到新场」）。

task 158：导出 meta 落签名 sig = {window, n_qualified, data_version}
（n_qualified 与合格赛事计数共享同一 SQL——探针据此双判：newer = 上游
超出窗终点；backfill = 同窗补入合格赛事/数据版本变更，MAX(date) 不动也
判出；仅新增被筛除赛事（junior/团队/qual）不误报）；无 sig 旧快照降级
为原日期比对并注明。

task 170：合格口径只保留 format='standard'（有 tournaments.format 时）。
stats_usage 无 format 参数，导出在只读前提下对临时副本剔除 expanded 后再
调用上游；不改上游、不发明权重。探针另报告「有表无 N」未加权赛事，不改
fresh/stale 与退出码。
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from battlefrontier.data.backend import open_backend

FIELD_FORMAT = "standard"


def today_iso() -> str:
    """本地时区当日 ISO 日期（DTZ 合规，替代 date.today()）。"""
    return datetime.now(tz=UTC).astimezone().date().isoformat()

# 与 t152 场刷新探针逐键一致的调用口径（scope/division/tiers/qual/team/
# basis/min_n/granularity/usage_basis 全部钉死；窗参数由调用方给）
STATS_USAGE_KW: dict = {
    "scope": ["pokemon", "supporter", "stadium"],
    "division": "master",
    "tiers": None,
    "include_qual": False,
    "include_team": False,
    "basis": "cn",
    "min_n": 5,
    "granularity": "archetype",
    "usage_basis": "decks",
}

# 合格赛事口径：与 stats_engine._base_meta 的 n_tournaments 逐条件对齐
# （FR-9.6「该指标实际参与的赛事数」）——division master-or-NULL、qual/team
# 剔除、basis=cn、static_weight IS NOT NULL（task 158 独立复验实证：缺
# static_weight 过滤时真库 41 vs meta 19，漏计过滤的 22 场）。
# task 162：探针 newer 判定共享同一口径——未加权/组队/资格赛永远进不了
# 快照，不得触发 stale/newer（真库 11-28/29 预告赛事误报面）。
# task 170：format='standard' 是附加条件，不改写本句（轻量 fixture 无
# format 列时干净退化）。
QUALIFIED_WHERE = ("(division = ? OR division IS NULL) "
                   "AND is_qual = 0 AND is_team = 0 "
                   "AND basis = ? "
                   "AND static_weight IS NOT NULL")


def _connect_ro(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def _columns(con: sqlite3.Connection, name: str) -> set[str]:
    try:
        return {row[1] for row in con.execute(f"PRAGMA table_info({name})")}
    except sqlite3.Error:
        return set()


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE name = ? LIMIT 1", (name,)
    ).fetchone()
    return row is not None


def _format_sql(con: sqlite3.Connection, alias: str = "") -> str:
    """有 tournaments.format 时追加 standard 过滤；否则空串（轻量 fixture）。"""
    if "format" not in _columns(con, "tournaments"):
        return ""
    prefix = f"{alias}." if alias else ""
    return (f" AND {prefix}tournament_id IN ("
            f"SELECT tournament_id FROM tournaments "
            f"WHERE format = '{FIELD_FORMAT}')")


def _qualified_where(con: sqlite3.Connection, alias: str = "") -> str:
    where = QUALIFIED_WHERE
    if alias:
        for col in ("static_weight", "is_qual", "is_team", "division", "basis"):
            where = where.replace(col, f"{alias}.{col}")
    return where + _format_sql(con, alias)


def qualified_count(db_path: str | Path, date_from: str, date_to: str) -> int:
    """该窗合格赛事数（与导出 meta.n_tournaments 同口径——_base_meta
    where 族逐条件对齐，导出签名与探针共享本函数，不抄两份 SQL）。
    task 170：有 format 列时只计 standard。"""
    con = sqlite3.connect(str(db_path))
    try:
        row = con.execute(
            f"SELECT count(*) FROM v_tournament_weights "
            f"WHERE date BETWEEN ? AND ? AND {_qualified_where(con)}",
            (date_from, date_to, "master", "cn")).fetchone()
    finally:
        con.close()
    return int(row[0] or 0)


def qualified_content_sha256(db_path: str | Path, date_from: str,
                             date_to: str) -> str:
    """合格行内容签名（task 161，best-effort）：(tournament_id, date,
    static_weight) 排序后 sha256——同窗纯内容修订（牌表更正/权重修订，
    日期与计数不变）据此判出。能力边界：修订不触碰 v_tournament_weights
    行则哈希不动（探针 fresh 注记明示）。task 170：有 format 列时只哈希
    standard 合格行。"""
    import hashlib

    con = sqlite3.connect(str(db_path))
    try:
        rows = con.execute(
            f"SELECT tournament_id, date, static_weight "
            f"FROM v_tournament_weights "
            f"WHERE date BETWEEN ? AND ? AND {_qualified_where(con)} "
            f"ORDER BY tournament_id",
            (date_from, date_to, "master", "cn")).fetchall()
    finally:
        con.close()
    digest = hashlib.sha256()
    for row in rows:
        digest.update(repr(tuple(row)).encode("utf-8") + b"\n")
    return digest.hexdigest()


def _sig_data_version(db_path: str | Path) -> str:
    """签名数据版本锚点：sqlite = user_version（只读）；jsonl dist = schema_version。"""
    if Path(db_path).is_dir():
        db = open_backend(db_path)
        try:
            return f"jsonl_schema={db.schema_version}"
        finally:
            db.close()
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)  # 主库只读（FR-10）
    try:
        uv = con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()
    return f"user_version={uv}"


def _needs_standard_copy(db_path: str | Path) -> bool:
    """sqlite 且存在非 standard 赛事时，导出须走过滤副本。"""
    path = Path(db_path)
    if path.is_dir() or not path.exists():
        return False
    con = _connect_ro(path)
    try:
        if "format" not in _columns(con, "tournaments"):
            return False
        row = con.execute(
            "SELECT 1 FROM tournaments "
            "WHERE format IS NULL OR format != ? LIMIT 1",
            (FIELD_FORMAT,)).fetchone()
        return row is not None
    finally:
        con.close()


def _backup_sqlite(src_con: sqlite3.Connection,
                   dst_con: sqlite3.Connection) -> None:
    """只读源库备份到目标连接。单测可替换此入口以注入 backup 失败。"""
    src_con.backup(dst_con)


def _sqlite_has_format(db_path: str | Path) -> bool:
    """sqlite 文件且 tournaments 带 format 列时，才能确认 / 执行 standard 过滤。"""
    path = Path(db_path)
    if path.is_dir() or not path.exists():
        return False
    con = _connect_ro(path)
    try:
        return "format" in _columns(con, "tournaments")
    finally:
        con.close()


def _write_standard_copy(db_path: str | Path) -> Path:
    """只读备份上游库，仅在副本上剔除 expanded（及其他非 standard）。

    不改上游文件，不改写 static_weight。真库 v_tournament_weights 是
    tournaments 上的视图，删非 standard 行后视图自然不再包含它们；若夹具
    把该名建成表，同步删对应行。backup 或剔除失败时关闭连接并删除临时
    文件，再把原异常抛出，避免 591MB 级副本残留在 /tmp。
    """
    src = Path(db_path).resolve()
    fd, tmp_name = tempfile.mkstemp(prefix="field-snap-standard-", suffix=".db")
    os.close(fd)
    dst = Path(tmp_name)
    src_con: sqlite3.Connection | None = None
    dst_con: sqlite3.Connection | None = None
    con: sqlite3.Connection | None = None
    ok = False
    try:
        src_con = _connect_ro(src)
        dst_con = sqlite3.connect(dst)
        _backup_sqlite(src_con, dst_con)
        dst_con.close()
        dst_con = None
        src_con.close()
        src_con = None
        con = sqlite3.connect(dst)
        con.execute("PRAGMA foreign_keys = OFF")
        ids = [r[0] for r in con.execute(
            "SELECT tournament_id FROM tournaments "
            "WHERE format IS NULL OR format != ?",
            (FIELD_FORMAT,))]
        if ids:
            marks = ",".join("?" for _ in ids)
            kind = con.execute(
                "SELECT type FROM sqlite_master WHERE name = "
                "'v_tournament_weights'").fetchone()
            if kind and kind[0] == "table":
                con.execute(
                    f"DELETE FROM v_tournament_weights "
                    f"WHERE tournament_id IN ({marks})", ids)
            if _has_table(con, "deck_appearances"):
                con.execute(
                    f"DELETE FROM deck_appearances "
                    f"WHERE tournament_id IN ({marks})", ids)
            con.execute(
                f"DELETE FROM tournaments WHERE tournament_id IN ({marks})",
                ids)
        con.commit()
        ok = True
        return dst
    finally:
        for handle in (con, dst_con, src_con):
            if handle is not None:
                handle.close()
        if not ok:
            dst.unlink(missing_ok=True)


def export_field_snap(db_path: str | Path, date_from: str, date_to: str,
                      out: str | Path, *, as_of: str | None = None) -> dict:
    """上游 stats_usage（钉口径）→ 场快照 JSON（{"meta":…, "data":[…]}）。

    meta 继承上游出口 meta 并钉 as_of（缺省 = 运行日）+ 签名 sig（task 158）；
    返回写入的 dict。task 170：sqlite 且有 format 列时（过滤副本或确认
    已是 standard-only）才在 meta/sig 记录 format=standard；jsonl 目录
    与无 format 列的库未过滤，不误标。
    """
    stats_path: str | Path = db_path
    tmp_copy: Path | None = None
    if _needs_standard_copy(db_path):
        tmp_copy = _write_standard_copy(db_path)
        stats_path = tmp_copy
    db = open_backend(str(stats_path))
    try:
        res = db.stats_usage(date_from=date_from, date_to=date_to,
                             **STATS_USAGE_KW)
    finally:
        db.close()
        if tmp_copy is not None:
            tmp_copy.unlink(missing_ok=True)
    meta = dict(res.meta)
    meta["as_of"] = as_of or today_iso()
    sig = {
        "window": [date_from, date_to],
        "n_qualified": qualified_count(db_path, date_from, date_to),
        "data_version": _sig_data_version(db_path),
        "content_sha256": qualified_content_sha256(
            db_path, date_from, date_to),
    }
    if _sqlite_has_format(db_path):
        meta["format"] = FIELD_FORMAT
        sig["format"] = FIELD_FORMAT
    meta["sig"] = sig
    snap = {"meta": meta,
            "data": [r.model_dump(mode="json") for r in res.data]}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(snap, ensure_ascii=False, indent=1),
                         encoding="utf-8")
    return snap


def _snap_date_from(meta: dict) -> str | None:
    date_from = meta.get("date_from")
    if date_from:
        return str(date_from)
    window = (meta.get("sig") or {}).get("window")
    if isinstance(window, list) and window:
        return str(window[0])
    return None


def list_unweighted_with_lists(
        db_path: str | Path, date_from: str | None = None
        ) -> list[dict]:
    """有牌表但无权重的未进合格口径赛事（task 170）。

    口径：standard（有 format 列时）+ cn + master-or-NULL + 非 qual +
    非 team + static_weight IS NULL + deck_appearances 行数 > 0。
    date_from 给定时只看 date >= date_from。缺 deck_appearances 表返回 []。
    不把出场行数写成 participant_count，不发明权重。
    """
    con = sqlite3.connect(str(db_path))
    try:
        if not _has_table(con, "deck_appearances"):
            return []
        if not _has_table(con, "v_tournament_weights"):
            return []
        weight_cols = _columns(con, "v_tournament_weights")
        name_expr = "w.name" if "name" in weight_cols else "NULL"
        date_clause = "AND w.date >= ?" if date_from else ""
        params: list = ["master", "cn"]
        if date_from:
            params.append(date_from)
        sql = (
            f"SELECT w.tournament_id, w.date, COUNT(*) AS n_appearances, "
            f"{name_expr} AS name "
            f"FROM v_tournament_weights AS w "
            f"JOIN deck_appearances AS a ON a.tournament_id = w.tournament_id "
            f"WHERE (w.division = ? OR w.division IS NULL) "
            f"AND w.is_qual = 0 AND w.is_team = 0 "
            f"AND w.basis = ? "
            f"AND w.static_weight IS NULL "
            f"{date_clause} "
            f"{_format_sql(con, 'w')} "
            f"GROUP BY w.tournament_id, w.date "
            f"HAVING COUNT(*) > 0 "
            f"ORDER BY w.date, w.tournament_id"
        )
        rows = con.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out = []
    for tid, date, n_app, name in rows:
        item = {"tournament_id": tid, "date": date,
                "n_appearances": int(n_app)}
        if name is not None:
            item["name"] = name
        out.append(item)
    return out


def _freshness_status(db_path: str | Path,
                      snap_path: str | Path | None
                      ) -> tuple[str, str, dict]:
    """fresh/stale/no_baseline 判定。返回 (status, detail, snap_meta)。"""
    con = sqlite3.connect(str(db_path))
    try:
        row = con.execute(
            f"SELECT MAX(date) FROM v_tournament_weights "
            f"WHERE {_qualified_where(con)}",
            ("master", "cn")).fetchone()
    finally:
        con.close()
    latest = row[0] if row else None
    if latest is None:
        return ("no_baseline",
                "上游 v_tournament_weights 无 cn/master 合格赛事记录",
                {})

    if snap_path is None or not Path(snap_path).exists():
        return ("no_baseline",
                f"上游最新合格赛事 {latest}；无既有快照基线",
                {})

    snap = json.loads(Path(snap_path).read_text(encoding="utf-8"))
    meta = snap.get("meta") or {}
    win_to = meta.get("date_to")
    if not win_to:
        return ("no_baseline",
                f"上游最新合格赛事 {latest}；快照缺 meta.date_to 无法比对",
                meta)
    if latest > win_to:
        return ("stale",
                (f"上游最新合格赛事 {latest} 已超出快照窗终点 {win_to}"
                 f"——刷新可拿到新数据（newer）"),
                meta)

    sig = meta.get("sig")
    window = (sig or {}).get("window")
    if not (isinstance(window, list) and len(window) == 2
            and "n_qualified" in (sig or {}) and "data_version" in (sig or {})):
        return ("fresh",
                (f"上游最新合格赛事 {latest} ≤ 快照窗终点 {win_to}"
                 f"——现在刷新拿不到新场（旧快照无签名，仅日期比对降级）"),
                meta)

    reasons: list[str] = []
    n_now = qualified_count(db_path, window[0], window[1])
    if n_now != sig["n_qualified"]:
        reasons.append(f"同窗合格赛事数 {sig['n_qualified']}→{n_now}（回填）")
    dv_now = _sig_data_version(db_path)
    if dv_now != sig["data_version"]:
        reasons.append(f"数据版本 {sig['data_version']}→{dv_now}（变更）")
    content_sig = sig.get("content_sha256")
    if content_sig is not None:
        c_now = qualified_content_sha256(db_path, window[0], window[1])
        if c_now != content_sig:
            reasons.append("合格赛事内容签名变更（牌表/权重修订）")
    if reasons:
        return ("stale",
                (f"上游最新合格赛事 {latest} 未超窗终点 {win_to}，"
                 f"但签名不符：{'；'.join(reasons)}"
                 f"——刷新可取回修订数据（backfill）"),
                meta)
    note = ("（无内容签名：计数与版本未变不保证内容未变）"
            if content_sig is None else "")
    return ("fresh",
            (f"上游最新合格赛事 {latest} ≤ 快照窗终点 {win_to}，签名一致"
             f"（n_qualified={n_now}）{note}"
             f"——现在刷新拿不到新场"),
            meta)


def probe_field_snap(db_path: str | Path,
                     snap_path: str | Path | None) -> dict:
    """就绪探针结构化结果（task 170）。

    status / 退出码规则与 task 162 相同。额外给出 unweighted_with_lists：
    有牌表但无权重、未进合格口径的赛事。该列表不改变 fresh/stale。
    """
    status, detail, meta = _freshness_status(db_path, snap_path)
    pending = list_unweighted_with_lists(db_path, _snap_date_from(meta))
    return {
        "status": status,
        "detail": detail,
        "unweighted_with_lists": {
            "count": len(pending),
            "tournaments": pending,
        },
    }


def format_field_snap_probe(result: dict) -> str:
    """探针文本：fresh/stale 一行 + 有表无 N 明示（即使 fresh 也打印）。"""
    lines = [f"[{result['status']}] {result['detail']}"]
    pending = result.get("unweighted_with_lists") or {}
    count = int(pending.get("count") or 0)
    if count:
        lines.append(f"有 {count} 场有牌表但无权重/人数，未进合格口径")
        for row in pending.get("tournaments") or []:
            name = row.get("name")
            label = f" {name}" if name else ""
            lines.append(
                f"- {row['tournament_id']} {row['date']} "
                f"出场 {row['n_appearances']}{label}")
    return "\n".join(lines)


def probe_field_freshness(db_path: str | Path,
                          snap_path: str | Path | None
                          ) -> tuple[str, str]:
    """就绪探针：返回 (status, detail)。

    status ∈ {"no_baseline", "fresh", "stale"}：
    no_baseline = 无既有快照（上游最新合格赛事日期照报，供首次建窗参考）；
    fresh = 上游最新合格赛事日期 ≤ 快照窗终点且签名一致（现在刷新拿不到新场）；
    stale = 上游合格赛事已超出窗终点（newer）∥ 同窗回填/数据版本变更（backfill，
    签名双判——MAX(date) 不动也判出）；无 sig 旧快照降级为纯日期比对并注明。
    newer 判定与签名共享合格口径（task 162）：未加权/组队/资格赛不误报。
    task 170：合格口径只保留 standard；detail 在有表无 N 时追加明示，
    但不改变 status。
    """
    result = probe_field_snap(db_path, snap_path)
    detail = result["detail"]
    pending = result["unweighted_with_lists"]
    if pending["count"]:
        detail = (f"{detail}；有 {pending['count']} 场有牌表但无权重/人数，"
                  f"未进合格口径")
    return (result["status"], detail)
