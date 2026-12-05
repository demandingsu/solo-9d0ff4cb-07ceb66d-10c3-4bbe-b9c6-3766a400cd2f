"""载入演示数据：6×4 网格墙面 + 三条线路。

用法：
  python seed.py            # 仅建墙与线路，全部在用
  python seed.py --demo     # 额外人工停用 B1、B2、D1 并登记 EF列检修封闭区，
                            # 触发线路自动下架，便于直接演示试排与封闭区
重复执行是幂等的：检测到已存在数据则跳过。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import app
import repo
from db import get_db

COLS = "ABCDEF"
ROWS = 4
SPACING = 100
MARGIN = 60


def seed() -> None:
    with app.app_context():
        conn = get_db()
        if repo.get_hold_by_name(conn, "A1"):
            print("检测到已有演示数据，跳过。")
            return

        hold_id: dict[str, int] = {}
        for ci, col in enumerate(COLS):
            for ri in range(1, ROWS + 1):
                name = f"{col}{ri}"
                hid = repo.create_hold(
                    conn, name, MARGIN + ci * SPACING, MARGIN + (ri - 1) * SPACING
                )
                hold_id[name] = hid
        conn.commit()

        def ids(names):
            return [hold_id[n] for n in names]

        # 红线 A：5 步，跨距 150；停用 B1、D1 后需多点替换（C1 / D2）
        repo.create_route(
            conn, "红线A", 150,
            [
                {"hold_id": hold_id["B1"], "candidate_ids": ids(["A1", "B2", "C1"])},
                {"hold_id": hold_id["C2"], "candidate_ids": ids(["B2", "C1", "D2", "C3"])},
                {"hold_id": hold_id["D1"], "candidate_ids": ids(["C1", "D2", "E1"])},
                {"hold_id": hold_id["E2"], "candidate_ids": ids(["D2", "E1", "F2", "E3"])},
                {"hold_id": hold_id["F3"], "candidate_ids": ids(["E3", "F2", "F4"])},
            ],
            repo.hold_map(conn),
        )

        # 蓝线 B：3 步，跨距 100（仅允许正交相邻）；停用主手点 B2 后无可行替换
        repo.create_route(
            conn, "蓝线B", 100,
            [
                {"hold_id": hold_id["A2"], "candidate_ids": ids(["A1", "A3", "B2"])},
                {"hold_id": hold_id["B2"], "candidate_ids": ids(["B1", "B3", "A2", "C2"])},
                {"hold_id": hold_id["C2"], "candidate_ids": ids(["C1", "C3", "B2", "D2"])},
            ],
            repo.hold_map(conn),
        )

        # 绿线 C：2 步短线路，不涉及停用点，保持在用
        repo.create_route(
            conn, "绿线C", 120,
            [
                {"hold_id": hold_id["E1"], "candidate_ids": ids(["E2", "F1"])},
                {"hold_id": hold_id["F1"], "candidate_ids": ids(["F2", "E1"])},
            ],
            repo.hold_map(conn),
        )
        conn.commit()
        print("已写入 24 个岩点与 3 条线路。")

        if "--demo" in sys.argv:
            # B1、D1 是红线 A 的手点；B2 是蓝线 B 的手点（同时出现在多条线备选里）
            # 人工停用后：红线 A 仍可多点替换试排，蓝线 B 在 100 跨距下无解
            for name in ("B1", "B2", "D1"):
                hid = hold_id[name]
                affected = repo.set_hold_active(conn, hid, False)
                print(f"人工停用 {name}，下架线路：{affected}")
            conn.commit()

            # 封闭区演示：E、F 两列检修（x: 400~620, y: 0~420，边界算区内）。
            # 绿线C 的手点 E1/F1 全部落入，自动下架；与人工停用相互独立、可叠加。
            zone_id, zaffected = repo.create_zone(conn, "EF列检修", 400, 0, 620, 420)
            conn.commit()
            print(f"登记封闭区 # {zone_id} EF列检修，下架线路：{zaffected}")


if __name__ == "__main__":
    seed()
