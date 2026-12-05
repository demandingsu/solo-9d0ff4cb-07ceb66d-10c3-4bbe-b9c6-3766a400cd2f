"""仓储函数：岩点、封闭区、线路、试排的增删改查。

可用性模型（多原因叠加）：
- hold.active 表示“人工停用/启用”标志；
- closure_zone 记录值班员登记的矩形封闭区（边界算区内，released_at 非空即已解除）；
- 岩点实际可用 = 人工标志为启用 且 不落在任何生效封闭区内；
- 人工停用与多个封闭区可同时生效，列表与页面展示全部原因；
  只解除其中一项时，仍有其他原因的岩点保持不可用。
所有写库函数自身不提交，由 Flask 视图统一 commit / rollback，保证“办理失败保留原状”。
"""
from __future__ import annotations

import json
import sqlite3
from typing import List, Optional, Tuple

from solver import check_sequence

MAX_STEPS = 10
MAX_CANDIDATES = 4


# ---------- 岩点（原始记录与实际可用视图） ----------

def list_holds(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    """岩点原始记录（active 仅为人工标志，不代表实际可用状态）。"""
    return conn.execute("SELECT * FROM hold ORDER BY id").fetchall()


def list_active_zones(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM closure_zone WHERE released_at IS NULL ORDER BY id"
    ).fetchall()


def hold_view(conn: sqlite3.Connection) -> List[dict]:
    """带实际可用状态与停用原因列表的岩点视图，按 id 排序。"""
    zones = list_active_zones(conn)
    result: List[dict] = []
    for r in conn.execute("SELECT * FROM hold ORDER BY id").fetchall():
        reasons = [z["name"] for z in zones if point_in_zone(r["x"], r["y"], z)]
        if not r["active"]:
            reasons.insert(0, "人工停用")
        result.append(
            {
                "id": r["id"],
                "name": r["name"],
                "x": r["x"],
                "y": r["y"],
                "active": r["active"] and not reasons,  # 实际可用状态
                "manual_active": bool(r["active"]),
                "reasons": reasons,
            }
        )
    return result


def hold_map(conn: sqlite3.Connection) -> dict:
    """以 id 为键的岩点视图；active 为实际可用状态，供建线/试排/复核统一使用。"""
    return {h["id"]: h for h in hold_view(conn)}


def get_hold_by_name(conn: sqlite3.Connection, name: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM hold WHERE name = ?", (name,)).fetchone()


def create_hold(conn: sqlite3.Connection, name: str, x: float, y: float) -> int:
    """录入岩点。封闭期间新录的岩点若落在生效封闭区内，照样归入（自动不可用）。"""
    cur = conn.execute(
        "INSERT INTO hold (name, x, y) VALUES (?, ?, ?)", (name, x, y)
    )
    return cur.lastrowid


def point_in_zone(x: float, y: float, zone: sqlite3.Row) -> bool:
    """矩形边界也算区内（闭区间判定）。"""
    return zone["x1"] <= x <= zone["x2"] and zone["y1"] <= y <= zone["y2"]


def routes_using_hold(conn: sqlite3.Connection, hold_id: int) -> List[int]:
    rows = conn.execute(
        """
        SELECT DISTINCT r.id FROM route r
        JOIN route_step s ON s.route_id = r.id
        LEFT JOIN route_candidate c ON c.route_id = r.id
        WHERE s.hold_id = ? OR c.hold_id = ?
        ORDER BY r.id
        """,
        (hold_id, hold_id),
    ).fetchall()
    return [r["id"] for r in rows]


def delist_routes(conn: sqlite3.Connection, route_ids: List[int], reason: str) -> List[int]:
    """下架线路（手点与备选都算）；只改写本次新下架的线路，已下架的保留原备注。

    返回本次实际由在用变为下架的线路 id。
    """
    changed: List[int] = []
    for rid in route_ids:
        row = conn.execute("SELECT status FROM route WHERE id = ?", (rid,)).fetchone()
        if row is not None and row["status"] == "active":
            conn.execute(
                "UPDATE route SET status = 'delisted', status_note = ? WHERE id = ?",
                (reason, rid),
            )
            changed.append(rid)
    return changed


def set_hold_active(
    conn: sqlite3.Connection, hold_id: int, active: bool
) -> List[int]:
    """人工启用/停用岩点（不提交，由调用方提交）。

    停用时立即下架所有用到它（含备选）且仍在用的线路。返回本次新下架线路 id。
    """
    conn.execute("UPDATE hold SET active = ? WHERE id = ?", (1 if active else 0, hold_id))
    affected: List[int] = []
    if not active:
        hold = conn.execute("SELECT name FROM hold WHERE id = ?", (hold_id,)).fetchone()
        affected = delist_routes(
            conn, routes_using_hold(conn, hold_id),
            f"岩点 {hold['name']} 人工停用，自动下架",
        )
    return affected


# ---------- 封闭区 ----------

def get_active_zone_by_name(conn: sqlite3.Connection, name: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM closure_zone WHERE name = ? AND released_at IS NULL",
        (name,),
    ).fetchone()


def get_zone(conn: sqlite3.Connection, zone_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM closure_zone WHERE id = ?", (zone_id,)
    ).fetchone()


def create_zone(
    conn: sqlite3.Connection, name: str, ax: float, ay: float, bx: float, by: float
) -> Tuple[int, List[int]]:
    """登记封闭区并把区内岩点置为实际不可用（同一事务，不提交）。

    矩形两角坐标自动归一化，边界算区内。刚变为不可用的岩点所涉及的在用线路
    （手点和备选都算）立即下架。返回 (封闭区 id, 本次新下架线路 id 列表)。
    名称/坐标不合法时抛 ValueError，调用方回滚，数据保留原状。
    """
    if get_active_zone_by_name(conn, name):
        raise ValueError(f"封闭区 {name} 已存在且尚未解除")
    x1, x2 = sorted((ax, bx))
    y1, y2 = sorted((ay, by))
    cur = conn.execute(
        "INSERT INTO closure_zone (name, x1, y1, x2, y2) VALUES (?, ?, ?, ?, ?)",
        (name, x1, y1, x2, y2),
    )
    zone_id = cur.lastrowid
    zone = get_zone(conn, zone_id)
    # 登记前已生效的其他封闭区，用于判断岩点是否“刚变为不可用”
    prior_zones = [z for z in list_active_zones(conn) if z["id"] != zone_id]

    affected: List[int] = []
    for hold in conn.execute("SELECT * FROM hold").fetchall():
        if not point_in_zone(hold["x"], hold["y"], zone):
            continue
        # 封闭期间区内岩点一律不可用；人工停用或已被其他封闭区覆盖的点不是“刚变为不可用”
        already_unavailable = (not hold["active"]) or any(
            point_in_zone(hold["x"], hold["y"], z) for z in prior_zones
        )
        if not already_unavailable:
            for rid in routes_using_hold(conn, hold["id"]):
                if rid not in affected:
                    affected.append(rid)
    delist_routes(conn, affected, f"封闭区 {name} 检修，自动下架")
    return zone_id, affected


def release_zone(conn: sqlite3.Connection, zone_id: int) -> Tuple[Optional[str], List[int]]:
    """解除单个封闭区（不提交）。

    只解除这一项：仍有其他原因（人工停用/其他封闭区）的岩点保持不可用。
    线路不会自动复开——解除封闭后仍由教练确认复开。
    返回 (封闭区名称, 解除后恢复实际可用的岩点 id 列表)；找不到生效封闭区返回 (None, [])。
    """
    zone = conn.execute(
        "SELECT * FROM closure_zone WHERE id = ? AND released_at IS NULL",
        (zone_id,),
    ).fetchone()
    if zone is None:
        return None, []
    conn.execute(
        "UPDATE closure_zone SET released_at = datetime('now', 'localtime') WHERE id = ?",
        (zone_id,),
    )

    other_zones = [
        z for z in list_active_zones(conn) if z["id"] != zone_id
    ]
    recovered: List[int] = []
    for hold in conn.execute("SELECT * FROM hold").fetchall():
        if not point_in_zone(hold["x"], hold["y"], zone):
            continue
        still_covered = any(point_in_zone(hold["x"], hold["y"], z) for z in other_zones)
        if hold["active"] and not still_covered:
            recovered.append(hold["id"])
    return zone["name"], recovered


# ---------- 线路 ----------

def list_routes(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT r.*,
               (SELECT COUNT(*) FROM route_step s WHERE s.route_id = r.id) AS step_count
        FROM route r ORDER BY r.id
        """
    ).fetchall()


def get_route(conn: sqlite3.Connection, route_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM route WHERE id = ?", (route_id,)).fetchone()


def get_route_steps(conn: sqlite3.Connection, route_id: int) -> List[dict]:
    step_rows = conn.execute(
        "SELECT * FROM route_step WHERE route_id = ? ORDER BY step_no", (route_id,)
    ).fetchall()
    result = []
    for s in step_rows:
        cand_rows = conn.execute(
            """
            SELECT h.* FROM route_candidate c JOIN hold h ON h.id = c.hold_id
            WHERE c.route_id = ? AND c.step_no = ? ORDER BY c.id
            """,
            (route_id, s["step_no"]),
        ).fetchall()
        result.append(
            {
                "step_no": s["step_no"],
                "hold_id": s["hold_id"],
                "candidate_ids": [c["id"] for c in cand_rows],
            }
        )
    return result


def create_route(
    conn: sqlite3.Connection,
    name: str,
    max_span: float,
    steps: List[dict],
    holds: dict,
) -> int:
    """建线并按当前墙面实际可用状态复核；steps: [{hold_id, candidate_ids:[...]}]。"""
    cur = conn.execute(
        "INSERT INTO route (name, max_span) VALUES (?, ?)", (name, max_span)
    )
    route_id = cur.lastrowid
    for i, st in enumerate(steps, start=1):
        conn.execute(
            "INSERT INTO route_step (route_id, step_no, hold_id) VALUES (?, ?, ?)",
            (route_id, i, st["hold_id"]),
        )
        for cand_id in st["candidate_ids"]:
            conn.execute(
                "INSERT INTO route_candidate (route_id, step_no, hold_id) VALUES (?, ?, ?)",
                (route_id, i, cand_id),
            )
    seq = [st["hold_id"] for st in steps]
    err = check_sequence(seq, holds, max_span)
    if err:
        conn.execute(
            "UPDATE route SET status = 'delisted', status_note = ? WHERE id = ?",
            (f"建线复核未通过：{err}", route_id),
        )
    conn.commit()
    return route_id


# ---------- 试排 ----------

def save_trial(conn: sqlite3.Connection, route_id: int, seq: List[int]) -> None:
    conn.execute(
        """
        INSERT INTO route_trial (route_id, payload) VALUES (?, ?)
        ON CONFLICT(route_id) DO UPDATE SET
            payload = excluded.payload,
            created_at = datetime('now', 'localtime')
        """,
        (route_id, json.dumps(seq)),
    )
    conn.commit()


def get_trial(conn: sqlite3.Connection, route_id: int) -> Optional[List[int]]:
    row = conn.execute(
        "SELECT payload FROM route_trial WHERE route_id = ?", (route_id,)
    ).fetchone()
    return json.loads(row["payload"]) if row else None


def clear_trial(conn: sqlite3.Connection, route_id: int) -> None:
    conn.execute("DELETE FROM route_trial WHERE route_id = ?", (route_id,))


def apply_trial(
    conn: sqlite3.Connection, route_id: int, seq: List[int], holds: dict, max_span: float
) -> Optional[str]:
    """教练确认：按墙面现状（实际可用状态）复核整条试排，通过才落库恢复；不通过返回错误描述。"""
    err = check_sequence(seq, holds, max_span)
    if err:
        return err
    for step_no, hold_id in enumerate(seq, start=1):
        conn.execute(
            "UPDATE route_step SET hold_id = ? WHERE route_id = ? AND step_no = ?",
            (hold_id, route_id, step_no),
        )
    clear_trial(conn, route_id)
    conn.execute(
        "UPDATE route SET status = 'active', status_note = NULL WHERE id = ?",
        (route_id,),
    )
    conn.commit()
    return None
