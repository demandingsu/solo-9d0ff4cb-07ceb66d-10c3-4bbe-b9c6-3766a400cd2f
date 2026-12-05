"""仓储函数：岩点、线路、试排的增删改查。"""
from __future__ import annotations

import json
import sqlite3
from typing import List, Optional

from solver import check_sequence

MAX_STEPS = 10
MAX_CANDIDATES = 4


# ---------- 岩点 ----------

def list_holds(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute("SELECT * FROM hold ORDER BY id").fetchall()


def hold_map(conn: sqlite3.Connection) -> dict:
    return {
        r["id"]: {
            "id": r["id"], "name": r["name"], "x": r["x"], "y": r["y"],
            "active": bool(r["active"]),
        }
        for r in conn.execute("SELECT * FROM hold").fetchall()
    }


def get_hold_by_name(conn: sqlite3.Connection, name: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM hold WHERE name = ?", (name,)).fetchone()


def create_hold(conn: sqlite3.Connection, name: str, x: float, y: float) -> int:
    cur = conn.execute(
        "INSERT INTO hold (name, x, y) VALUES (?, ?, ?)", (name, x, y)
    )
    return cur.lastrowid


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


def delist_routes(conn: sqlite3.Connection, route_ids: List[int], reason: str) -> None:
    for rid in route_ids:
        conn.execute(
            "UPDATE route SET status = 'delisted', status_note = ? WHERE id = ?",
            (reason, rid),
        )


def set_hold_active(
    conn: sqlite3.Connection, hold_id: int, active: bool
) -> List[int]:
    """启用/停用岩点；停用时立即下架所有用到它（含备选）的线路。返回受影响线路 id。"""
    conn.execute("UPDATE hold SET active = ? WHERE id = ?", (1 if active else 0, hold_id))
    affected: List[int] = []
    if not active:
        hold = conn.execute("SELECT name FROM hold WHERE id = ?", (hold_id,)).fetchone()
        affected = routes_using_hold(conn, hold_id)
        delist_routes(conn, affected, f"岩点 {hold['name']} 停用，自动下架")
    conn.commit()
    return affected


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
    """建线并按当前墙面现状复核；steps: [{hold_id, candidate_ids:[...]}]。"""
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
    """教练确认：按墙面现状复核整条试排，通过才落库恢复；不通过返回错误描述。"""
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
