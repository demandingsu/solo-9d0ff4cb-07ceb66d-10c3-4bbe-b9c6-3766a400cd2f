"""端到端冒烟测试：走 HTTP 表单 + SQLite 状态断言。

运行：.venv/bin/python -I test_smoke.py
"""
import os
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
        # 每个用例前把所有岩点恢复启用
        with app.app_context():
            conn = get_db()
            conn.execute("UPDATE hold SET active = 1")
            conn.execute("DELETE FROM route_candidate")
            conn.execute("DELETE FROM route_step")
            conn.execute("DELETE FROM route_trial")
            conn.execute("DELETE FROM route")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
