"""端到端冒烟测试：走 HTTP 表单 + SQLite 状态断言。

运行：.venv/bin/python -I test_smoke.py
"""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_tmp = tempfile.mkdtemp(prefix="climb-test-")
os.environ["CLIMB_DB"] = os.path.join(_tmp, "test.db")

from werkzeug.datastructures import MultiDict  # noqa: E402

import repo  # noqa: E402
from app import app  # noqa: E402
from db import get_db  # noqa: E402

SPACING = 100
MARGIN = 50
COLS = "ABCD"


class ClimbingWallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.testing = True
        cls.client = app.test_client()
        with app.app_context():
            conn = get_db()
            cls.hold_id = {}
            for ci, col in enumerate(COLS):
                for ri in range(1, 4):
                    name = f"{col}{ri}"
                    cls.hold_id[name] = repo.create_hold(
                        conn, name,
                        MARGIN + ci * SPACING,
                        MARGIN + (ri - 1) * SPACING,
                    )
            conn.commit()

    def setUp(self):
        # 每个用例前把所有岩点恢复启用，并清空线路与封闭区
        with app.app_context():
            conn = get_db()
            conn.execute("UPDATE hold SET active = 1")
            conn.execute("DELETE FROM route_candidate")
            conn.execute("DELETE FROM route_step")
            conn.execute("DELETE FROM route_trial")
            conn.execute("DELETE FROM route")
            conn.execute("DELETE FROM closure_zone")
            conn.commit()

    def hid(self, name):
        return self.hold_id[name]

    def create_route(self, name, span, steps):
        """steps: [[primary, [cands...]], ...]，按多值表单提交。"""
        # 扁平追加多值字段
        flat = []
        for i, (primary, cands) in enumerate(steps, start=1):
            flat.append((f"hold_{i}", str(primary)))
            for c in cands:
                flat.append((f"cand_{i}", str(c)))
        flat += [("name", name), ("max_span", str(span))]
        return self.client.post(
            "/routes", data=MultiDict(flat), follow_redirects=False
        )

    def route_row(self, route_id):
        with app.app_context():
            return dict(repo.get_route(get_db(), route_id))

    def test_01_constants(self):
        self.assertEqual(repo.MAX_STEPS, 10)
        self.assertEqual(repo.MAX_CANDIDATES, 4)

    def test_02_hold_duplicate_name_rejected(self):
        resp = self.client.post(
            "/holds", data={"name": "A1", "x": 1, "y": 1}, follow_redirects=True
        )
        self.assertIn("已存在", resp.get_data(as_text=True))

    def test_03_create_valid_route(self):
        resp = self.create_route(
            "R-valid", 150,
            [[self.hid("A1"), [self.hid("A2")]], [self.hid("B1"), [self.hid("B2")]]],
        )
        self.assertEqual(resp.status_code, 302)
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        row = self.route_row(route_id)
        self.assertEqual(row["status"], "active")

    def test_04_span_violation_rejected(self):
        # A1(50,50) -> C1(250,50) 距离 200，跨距 100 不达标
        resp = self.create_route(
            "R-span", 100, [[self.hid("A1"), []], [self.hid("C1"), []]]
        )
        self.assertEqual(resp.status_code, 302)
        with app.app_context():
            self.assertIsNone(
                get_db().execute(
                    "SELECT 1 FROM route WHERE name='R-span'"
                ).fetchone()
            )

    def test_05_repeated_hold_rejected(self):
        resp = self.create_route(
            "R-dup", 200, [[self.hid("A1"), []], [self.hid("A1"), []]]
        )
        self.assertEqual(resp.status_code, 302)
        with app.app_context():
            self.assertIsNone(
                get_db().execute(
                    "SELECT 1 FROM route WHERE name='R-dup'"
                ).fetchone()
            )

    def test_06_five_candidates_rejected(self):
        five = [self.hid(n) for n in ("A2", "B1", "B2", "C1", "C2")]
        resp = self.create_route("R-cand", 200, [[self.hid("A1"), five]])
        self.assertEqual(resp.status_code, 302)
        body = self.client.post(
            "/routes",
            data=MultiDict([("name", "R-cand"), ("max_span", "200"),
                  ("hold_1", str(self.hid("A1")))]
                 + [("cand_1", str(c)) for c in five]),
            follow_redirects=True,
        ).get_data(as_text=True)
        self.assertIn("最多 4 个", body)

    def test_07_candidate_equal_to_hold_rejected(self):
        body = self.client.post(
            "/routes",
            data=MultiDict([("name", "R-eq"), ("max_span", "200"),
                  ("hold_1", str(self.hid("A1"))),
                  ("cand_1", str(self.hid("A1")))]),
            follow_redirects=True,
        ).get_data(as_text=True)
        self.assertIn("不能与手点相同", body)

    def test_08_bad_span_input_rejected(self):
        body = self.client.post(
            "/routes",
            data=MultiDict([("name", "R-bad"), ("max_span", "abc"),
                  ("hold_1", str(self.hid("A1")))]),
            follow_redirects=True,
        ).get_data(as_text=True)
        self.assertIn("跨距上限必须是正数", body)

    def test_09_deactivate_delist_and_solvable_trial_then_confirm(self):
        # B1 -> C2 -> D1，跨距 150；停用 B1、D1 后应可用 B2、D2 替换
        resp = self.create_route(
            "R-trial", 150,
            [
                [self.hid("B1"), [self.hid("A2"), self.hid("B2"), self.hid("C1")]],
                [self.hid("C2"), [self.hid("B2"), self.hid("D2"), self.hid("C1")]],
                [self.hid("D1"), [self.hid("C1"), self.hid("D2")]],
            ],
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])

        # 停用两个手点：立即下架
        for name in ("B1", "D1"):
            self.client.post(f"/holds/{self.hid(name)}/toggle")
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

        # 试排
        body = self.client.post(
            f"/routes/{route_id}/trial", follow_redirects=True
        ).get_data(as_text=True)
        self.assertIn("试排成功", body)
        with app.app_context():
            trial = repo.get_trial(get_db(), route_id)
            holds = repo.hold_map(get_db())
        # 性质断言：停用点被替换、启用点 B1 之外的固定点不动、各步不同点、跨距达标
        self.assertEqual(len(trial), 3)
        self.assertEqual(len(set(trial)), len(trial))
        self.assertNotIn(self.hid("B1"), trial)
        self.assertNotIn(self.hid("D1"), trial)
        self.assertEqual(trial[1], self.hid("C2"))  # 中间启用手点保持不动
        for i in range(1, len(trial)):
            a, b = holds[trial[i - 1]], holds[trial[i]]
            self.assertLessEqual(
                ((a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2) ** 0.5, 150 + 1e-9
            )

        # 教练确认：复核通过，恢复在用且手点已落库
        body = self.client.post(
            f"/routes/{route_id}/confirm", follow_redirects=True
        ).get_data(as_text=True)
        self.assertIn("恢复在用", body)
        self.assertEqual(self.route_row(route_id)["status"], "active")
        with app.app_context():
            steps = repo.get_route_steps(get_db(), route_id)
            saved_trial = repo.get_trial(get_db(), route_id)
        self.assertEqual([s["hold_id"] for s in steps], trial)
        self.assertIsNone(saved_trial)  # 确认后试排记录清除

    def test_10_candidate_only_usage_also_delists(self):
        # B1 只作为备选点出现，停用它同样下架
        resp = self.create_route(
            "R-cand-only", 150,
            [[self.hid("A1"), [self.hid("B1")]], [self.hid("A2"), []]],
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        self.client.post(f"/holds/{self.hid('B1')}/toggle")
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

    def test_11_no_solution_keeps_delisted(self):
        # A2 -> B2 -> C2，跨距 100；停用 B2，备选 B1/B3 都无法同时满足两侧 100 跨距
        resp = self.create_route(
            "R-no-sol", 100,
            [
                [self.hid("A2"), [self.hid("B2")]],
                [self.hid("B2"), [self.hid("B1"), self.hid("B3")]],
                [self.hid("C2"), [self.hid("B2")]],
            ],
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        self.client.post(f"/holds/{self.hid('B2')}/toggle")
        body = self.client.post(
            f"/routes/{route_id}/trial", follow_redirects=True
        ).get_data(as_text=True)
        self.assertIn("试排无解", body)
        self.assertEqual(self.route_row(route_id)["status"], "delisted")
        with app.app_context():
            self.assertIsNone(repo.get_trial(get_db(), route_id))

    def test_12_stale_trial_confirm_rejected(self):
        resp = self.create_route(
            "R-stale", 150,
            [
                [self.hid("B1"), [self.hid("B2"), self.hid("C1")]],
                [self.hid("C2"), [self.hid("B2"), self.hid("D2")]],
                [self.hid("D1"), [self.hid("D2"), self.hid("C1")]],
            ],
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        for name in ("B1", "D1"):
            self.client.post(f"/holds/{self.hid(name)}/toggle")
        self.client.post(f"/routes/{route_id}/trial")
        with app.app_context():
            self.assertIsNotNone(repo.get_trial(get_db(), route_id))

        # 教练确认前，替换点 B2、D2 又被停用 → 复核失败，保持下架并提示重排
        for name in ("B2", "D2"):
            self.client.post(f"/holds/{self.hid(name)}/toggle")
        body = self.client.post(
            f"/routes/{route_id}/confirm", follow_redirects=True
        ).get_data(as_text=True)
        self.assertIn("复核未通过", body)
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

    def test_13_reactivate_does_not_auto_restore(self):
        resp = self.create_route(
            "R-reactivate", 150,
            [[self.hid("A1"), []], [self.hid("B1"), []]],
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        self.client.post(f"/holds/{self.hid('B1')}/toggle")
        self.assertEqual(self.route_row(route_id)["status"], "delisted")
        self.client.post(f"/holds/{self.hid('B1')}/toggle")  # 重新启用
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

    def test_14_detail_page_renders_for_both_statuses(self):
        resp = self.create_route(
            "R-page", 150, [[self.hid("A1"), []], [self.hid("B1"), []]]
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        ok = self.client.get(f"/routes/{route_id}")
        self.assertEqual(ok.status_code, 200)
        self.client.post(f"/holds/{self.hid('B1')}/toggle")
        delisted = self.client.get(f"/routes/{route_id}")
        self.assertEqual(delisted.status_code, 200)
        self.assertIn("开始试排", delisted.get_data(as_text=True))

    # ---------- 封闭区 ----------

    def zone_form(self, name, x1, y1, x2, y2):
        return self.client.post(
            "/zones",
            data={"name": name, "x1": x1, "y1": y1, "x2": x2, "y2": y2},
            follow_redirects=True,
        )

    def test_15_zone_delist_boundary_inclusive_and_release(self):
        # A1(50,50) -> B1(150,50)，跨距 150，在用
        resp = self.create_route(
            "R-zone", 150, [[self.hid("A1"), []], [self.hid("B1"), []]]
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])

        # 封闭区恰好把 B1 压在边界上（x 上界 150）：边界算区内
        body = self.zone_form("Z1", 100, 0, 150, 100).get_data(as_text=True)
        self.assertIn("封闭区 Z1 已登记", body)
        with app.app_context():
            holds = repo.hold_map(get_db())
            zones = repo.list_active_zones(get_db())
        self.assertTrue(holds[self.hid("A1")]["active"])
        self.assertFalse(holds[self.hid("B1")]["active"])
        self.assertEqual(holds[self.hid("B1")]["reasons"], ["Z1"])
        self.assertEqual(len(zones), 1)
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

        # 首页能展示封闭区与岩点原因
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("Z1", page)
        self.assertIn("解除封闭", page)

        # 解除后岩点恢复实际可用；线路不自动复开
        zone_id = zones[0]["id"]
        self.client.post(f"/zones/{zone_id}/release")
        with app.app_context():
            holds = repo.hold_map(get_db())
            self.assertTrue(holds[self.hid("B1")]["active"])
            self.assertEqual(holds[self.hid("B1")]["reasons"], [])
            self.assertEqual(repo.list_active_zones(get_db()), [])
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

    def test_16_overlapping_zones_partial_release(self):
        # 两个重叠封闭区，B1 同时落入两区
        self.zone_form("Z-left", 50, 0, 150, 200)
        self.zone_form("Z-right", 150, 0, 250, 200)
        with app.app_context():
            holds = repo.hold_map(get_db())
            zones = {z["name"]: z["id"] for z in repo.list_active_zones(get_db())}
        self.assertFalse(holds[self.hid("B1")]["active"])
        self.assertEqual(
            sorted(holds[self.hid("B1")]["reasons"]), ["Z-left", "Z-right"]
        )
        # C1 只在 Z-right；A1 只在 Z-left
        self.assertEqual(holds[self.hid("C1")]["reasons"], ["Z-right"])
        self.assertEqual(holds[self.hid("A1")]["reasons"], ["Z-left"])

        # 只解除 Z-left：B1 仍被 Z-right 覆盖，保持不可用
        self.client.post(f"/zones/{zones['Z-left']}/release")
        with app.app_context():
            holds = repo.hold_map(get_db())
        self.assertTrue(holds[self.hid("A1")]["active"])  # A1 只剩无原因
        self.assertFalse(holds[self.hid("B1")]["active"])
        self.assertEqual(holds[self.hid("B1")]["reasons"], ["Z-right"])
        self.assertFalse(holds[self.hid("C1")]["active"])

        # 再解除 Z-right：B1、C1 恢复
        self.client.post(f"/zones/{zones['Z-right']}/release")
        with app.app_context():
            holds = repo.hold_map(get_db())
        self.assertTrue(holds[self.hid("B1")]["active"])
        self.assertTrue(holds[self.hid("C1")]["active"])

    def test_17_manual_and_zone_stack_and_partial_release(self):
        # 人工停用 B1，再登记覆盖 B1 的封闭区：两个原因同时生效
        self.client.post(f"/holds/{self.hid('B1')}/toggle")
        self.zone_form("Z1", 100, 0, 200, 200)
        with app.app_context():
            holds = repo.hold_map(get_db())
            zone = repo.list_active_zones(get_db())[0]
        self.assertEqual(holds[self.hid("B1")]["reasons"], ["人工停用", "Z1"])
        self.assertFalse(holds[self.hid("B1")]["active"])

        # 解除封闭区：人工停用仍在，岩点依旧不可用
        self.client.post(f"/zones/{zone['id']}/release")
        with app.app_context():
            holds = repo.hold_map(get_db())
        self.assertFalse(holds[self.hid("B1")]["active"])
        self.assertEqual(holds[self.hid("B1")]["reasons"], ["人工停用"])

        # 反向顺序：先人工启用（解除人工原因），登记的封闭区仍使岩点不可用
        self.client.post(f"/holds/{self.hid('B1')}/toggle")  # 人工启用
        z2 = self.zone_form("Z2", 100, 0, 200, 200)
        self.assertIn("封闭区 Z2 已登记", z2.get_data(as_text=True))
        with app.app_context():
            holds = repo.hold_map(get_db())
        self.assertFalse(holds[self.hid("B1")]["active"])
        self.assertTrue(holds[self.hid("B1")]["manual_active"])
        self.assertEqual(holds[self.hid("B1")]["reasons"], ["Z2"])

    def test_18_hold_recorded_during_closure_is_covered(self):
        # 先封闭 B 列区域，再在区内录入新岩点 N1：照样归入封闭区、不可用
        self.zone_form("Z1", 100, 0, 200, 300)
        body = self.client.post(
            "/holds", data={"name": "N1", "x": 150, "y": 250},
            follow_redirects=True,
        ).get_data(as_text=True)
        self.assertIn("已录入", body)
        self.assertIn("当前不可用", body)
        with app.app_context():
            row = repo.get_hold_by_name(get_db(), "N1")
            hold_id = row["id"]
            holds = repo.hold_map(get_db())
        self.assertTrue(holds[hold_id]["manual_active"])
        self.assertFalse(holds[hold_id]["active"])
        self.assertEqual(holds[hold_id]["reasons"], ["Z1"])

        # 录入在区外的岩点 N2 不受影响
        self.client.post(
            "/holds", data={"name": "N2", "x": 0, "y": 0}, follow_redirects=True
        )
        with app.app_context():
            n2 = repo.get_hold_by_name(get_db(), "N2")
            self.assertTrue(repo.hold_map(get_db())[n2["id"]]["active"])

        # 解除后 N1 自动恢复实际可用
        with app.app_context():
            zone_id = repo.list_active_zones(get_db())[0]["id"]
        self.client.post(f"/zones/{zone_id}/release")
        with app.app_context():
            self.assertTrue(repo.hold_map(get_db())[hold_id]["active"])

    def test_19_zone_delist_counts_only_newly_unavailable(self):
        # A1 已人工停用，建线 R1 用 A1（此时建线被拒），改用 B1、C1 建线
        self.client.post(f"/holds/{self.hid('A1')}/toggle")
        resp = self.create_route(
            "R-zone2", 200, [[self.hid("B1"), []], [self.hid("C1"), []]]
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        # 封闭区同时覆盖 A1（早已不可用）和 B1（刚变为不可用）
        body = self.zone_form("Z1", 0, 0, 150, 200).get_data(as_text=True)
        self.assertIn("1 条线路立即下架", body)  # 只统计刚不可用的 B1 涉及的线路
        self.assertEqual(self.route_row(route_id)["status"], "delisted")
        with app.app_context():
            holds = repo.hold_map(get_db())
        self.assertEqual(holds[self.hid("A1")]["reasons"], ["人工停用", "Z1"])
        self.assertEqual(holds[self.hid("B1")]["reasons"], ["Z1"])

    def test_20_zone_then_trial_confirm_restores(self):
        # B1 -> C2 -> D1，跨距 150；封闭区盖住 B1、D1 后下架，试排替换并确认复开
        resp = self.create_route(
            "R-zone-trial", 150,
            [
                [self.hid("B1"), [self.hid("A2"), self.hid("B2"), self.hid("C1")]],
                [self.hid("C2"), [self.hid("B2"), self.hid("D2"), self.hid("C1")]],
                [self.hid("D1"), [self.hid("C1"), self.hid("D2")]],
            ],
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])
        # 一个大封闭区同时盖住 B1(150,50) 与 D1(350,50)
        self.zone_form("Z-top", 100, 0, 400, 100)
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

        # 试排成功（备选点均在区外），但仅解除封闭不会自动复开
        body = self.client.post(
            f"/routes/{route_id}/trial", follow_redirects=True
        ).get_data(as_text=True)
        self.assertIn("试排成功", body)
        with app.app_context():
            zone_id = repo.list_active_zones(get_db())[0]["id"]
        self.client.post(f"/zones/{zone_id}/release")
        self.assertEqual(self.route_row(route_id)["status"], "delisted")

        # 教练确认后才恢复在用
        body = self.client.post(
            f"/routes/{route_id}/confirm", follow_redirects=True
        ).get_data(as_text=True)
        self.assertIn("恢复在用", body)
        self.assertEqual(self.route_row(route_id)["status"], "active")

    def test_21_write_failure_rolls_back(self):
        from unittest import mock

        class FailingConn:
            """连接代理：可对 execute 注入失败，其余属性委托真实连接。"""

            def __init__(self, real, fail_fn):
                object.__setattr__(self, "_real", real)
                object.__setattr__(self, "_fail_fn", fail_fn)

            def execute(self, sql, *args, **kwargs):
                self._fail_fn(sql)
                return self._real.execute(sql, *args, **kwargs)

            def __getattr__(self, item):
                return getattr(object.__getattribute__(self, "_real"), item)

        resp = self.create_route(
            "R-fail", 150, [[self.hid("A1"), []], [self.hid("B1"), []]]
        )
        route_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])

        # 场景一：人工停用的首条 UPDATE 即失败 → 岩点与线路都保持原状
        with app.app_context():
            real = get_db()
            proxy = FailingConn(
                real, lambda sql: (_ for _ in ()).throw(
                    sqlite3.OperationalError("injected failure")
                )
            )
            with self.assertRaises(sqlite3.OperationalError):
                repo.set_hold_active(proxy, self.hid("B1"), False)
            real.rollback()
        with app.app_context():
            conn = get_db()
            self.assertEqual(
                conn.execute(
                    "SELECT active FROM hold WHERE id = ?", (self.hid("B1"),)
                ).fetchone()["active"],
                1,
            )
            self.assertEqual(self.route_row(route_id)["status"], "active")
            self.assertIsNone(self.route_row(route_id)["status_note"])

        # 场景二：封闭区登记的下架 UPDATE 失败 → 封闭区与下架全部回滚
        with app.app_context():
            real = get_db()

            def fail_on_route_update(sql):
                if sql.lstrip().upper().startswith("UPDATE ROUTE"):
                    raise sqlite3.OperationalError("injected failure")

            proxy = FailingConn(real, fail_on_route_update)
            with self.assertRaises(sqlite3.OperationalError):
                repo.create_zone(proxy, "Z-fail", 100, 0, 200, 200)
            real.rollback()
        with app.app_context():
            conn = get_db()
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS n FROM closure_zone").fetchone()["n"],
                0,
            )
            self.assertTrue(repo.hold_map(conn)[self.hid("B1")]["active"])
        self.assertEqual(self.route_row(route_id)["status"], "active")

        # 场景三：HTTP 层遇到异常时整体回滚并提示“保留原状”
        with mock.patch.object(repo, "create_zone",
                               side_effect=RuntimeError("boom")):
            body = self.zone_form("Z-http", 100, 0, 200, 200).get_data(as_text=True)
        self.assertIn("数据保留原状", body)
        with app.app_context():
            self.assertEqual(
                get_db().execute(
                    "SELECT COUNT(*) AS n FROM closure_zone"
                ).fetchone()["n"],
                0,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
