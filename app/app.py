"""横移训练墙：岩点与线路管理 Flask 应用。"""
from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)

import repo
from db import get_db, init_db
from solver import euclidean, solve_trial

MAX_STEPS = repo.MAX_STEPS
MAX_CANDIDATES = repo.MAX_CANDIDATES

app = Flask(__name__)
app.secret_key = "climbing-wall-demo-secret"
init_db(app)


# ---------- 视图辅助 ----------

def wall_bounds(holds):
    xs = [h["x"] for h in holds] or [0]
    ys = [h["y"] for h in holds] or [0]
    return {
        "w": max(720, max(xs) + 60),
        "h": max(520, max(ys) + 60),
    }


def wall_bounds_with_zones(holds, zones):
    xs = [h["x"] for h in holds]
    ys = [h["y"] for h in holds]
    xs += [z["x1"] for z in zones] + [z["x2"] for z in zones]
    ys += [z["y1"] for z in zones] + [z["y2"] for z in zones]
    xs = xs or [0]
    ys = ys or [0]
    return {
        "w": max(720, max(xs) + 60),
        "h": max(520, max(ys) + 60),
    }


def trial_view(holds, steps, trial_seq):
    """构造试排展示数据：每步替换情况、替换点离原点距离、改后各步间距。"""
    rows = []
    for i, hold_id in enumerate(trial_seq):
        original = holds[steps[i]["hold_id"]]
        new = holds[hold_id]
        moved = hold_id != original["id"]
        rows.append(
            {
                "step_no": i + 1,
                "original": original,
                "new": new,
                "moved": moved,
                "move_distance": (
                    euclidean((original["x"], original["y"]), (new["x"], new["y"]))
                    if moved
                    else 0.0
                ),
            }
        )
    gaps = []
    for i in range(1, len(trial_seq)):
        a, b = holds[trial_seq[i - 1]], holds[trial_seq[i]]
        gaps.append(
            {
                "from": i,
                "to": i + 1,
                "distance": euclidean((a["x"], a["y"]), (b["x"], b["y"])),
            }
        )
    return rows, gaps


# ---------- 首页：墙面与线路总览 ----------

@app.get("/")
def index():
    conn = get_db()
    holds = repo.hold_view(conn)  # active 为实际可用状态，reasons 为全部停用原因
    zones = [dict(z) for z in repo.list_active_zones(conn)]
    routes = [dict(r) for r in repo.list_routes(conn)]
    return render_template(
        "index.html",
        holds=holds,
        zones=zones,
        routes=routes,
        bounds=wall_bounds_with_zones(holds, zones),
    )


# ---------- 岩点录入 / 人工停用 / 人工启用 ----------

@app.post("/holds")
def create_hold():
    conn = get_db()
    name = request.form.get("name", "").strip()
    try:
        x = float(request.form.get("x", ""))
        y = float(request.form.get("y", ""))
    except (TypeError, ValueError):
        flash("坐标必须是数字", "error")
        return redirect(url_for("index"))
    if not name:
        flash("岩点名称不能为空", "error")
        return redirect(url_for("index"))
    if repo.get_hold_by_name(conn, name):
        flash(f"岩点 {name} 已存在", "error")
        return redirect(url_for("index"))
    try:
        hold_id = repo.create_hold(conn, name, x, y)
        conn.commit()
    except Exception:
        conn.rollback()
        flash("岩点录入失败，数据保留原状", "error")
        return redirect(url_for("index"))
    # 封闭期间录入：若落在生效封闭区内，照样归入并立即不可用
    view = next((h for h in repo.hold_view(conn) if h["id"] == hold_id), None)
    if view and not view["active"]:
        flash(
            f"岩点 {name} 已录入，但位于封闭区内（原因：{'、'.join(view['reasons'])}），当前不可用",
            "warn",
        )
    else:
        flash(f"岩点 {name} 已录入", "ok")
    return redirect(url_for("index"))


@app.post("/holds/<int:hold_id>/toggle")
def toggle_hold(hold_id):
    conn = get_db()
    holds = repo.hold_map(conn)
    if hold_id not in holds:
        abort(404)
    target_manual_on = not holds[hold_id]["manual_active"]
    try:
        if target_manual_on:
            repo.set_hold_active(conn, hold_id, True)
            conn.commit()
            flash(
                f"岩点 {holds[hold_id]['name']} 已人工启用（线路需另行复核恢复）",
                "ok",
            )
        else:
            affected = repo.set_hold_active(conn, hold_id, False)
            conn.commit()
            if affected:
                flash(
                    f"岩点 {holds[hold_id]['name']} 已人工停用，{len(affected)} 条线路立即下架："
                    + "、".join(f"#{rid}" for rid in affected),
                    "warn",
                )
            else:
                flash(
                    f"岩点 {holds[hold_id]['name']} 已人工停用，当前没有在用线路使用它",
                    "ok",
                )
    except Exception:
        conn.rollback()
        flash("操作失败，数据保留原状", "error")
    return redirect(url_for("index"))


# ---------- 封闭区登记 / 解除 ----------

@app.post("/zones")
def create_zone():
    conn = get_db()
    name = request.form.get("name", "").strip()
    if not name:
        flash("封闭区名称不能为空", "error")
        return redirect(url_for("index"))
    try:
        ax = float(request.form.get("x1", ""))
        ay = float(request.form.get("y1", ""))
        bx = float(request.form.get("x2", ""))
        by = float(request.form.get("y2", ""))
    except (TypeError, ValueError):
        flash("两角坐标必须是数字", "error")
        return redirect(url_for("index"))
    if not all(math.isfinite(v) for v in (ax, ay, bx, by)):
        flash("坐标必须是有限数字", "error")
        return redirect(url_for("index"))
    try:
        _, affected = repo.create_zone(conn, name, ax, ay, bx, by)
        conn.commit()
    except ValueError as exc:
        conn.rollback()
        flash(str(exc), "error")
        return redirect(url_for("index"))
    except Exception:
        conn.rollback()
        flash("封闭区登记失败，数据保留原状", "error")
        return redirect(url_for("index"))
    if affected:
        flash(
            f"封闭区 {name} 已登记，区内岩点全部不可用，{len(affected)} 条线路立即下架："
            + "、".join(f"#{rid}" for rid in affected),
            "warn",
        )
    else:
        flash(f"封闭区 {name} 已登记，区内岩点全部不可用", "ok")
    return redirect(url_for("index"))


@app.post("/zones/<int:zone_id>/release")
def release_zone(zone_id):
    conn = get_db()
    try:
        zone_name, recovered = repo.release_zone(conn, zone_id)
        conn.commit()
    except Exception:
        conn.rollback()
        flash("封闭区解除失败，数据保留原状", "error")
        return redirect(url_for("index"))
    if zone_name is None:
        flash("该封闭区不存在或已解除", "error")
        return redirect(url_for("index"))
    if recovered:
        flash(
            f"封闭区 {zone_name} 已解除，岩点 {'、'.join('#' + str(h) for h in recovered)} "
            "恢复实际可用；线路不会自动复开，仍需教练确认",
            "ok",
        )
    else:
        flash(
            f"封闭区 {zone_name} 已解除；区内岩点仍有其他停用原因，暂无岩点恢复可用，"
            "线路仍需教练确认复开",
            "warn",
        )
    return redirect(url_for("index"))


# ---------- 线路录入 ----------

@app.get("/routes/new")
def new_route():
    conn = get_db()
    holds = [h for h in repo.hold_view(conn) if h["active"]]
    return render_template(
        "route_form.html", holds=holds, max_steps=MAX_STEPS, max_candidates=MAX_CANDIDATES
    )


@app.post("/routes")
def create_route():
    conn = get_db()
    holds = repo.hold_map(conn)
    name = request.form.get("name", "").strip()
    if not name:
        flash("线路名称不能为空", "error")
        return redirect(url_for("new_route"))
    if conn.execute("SELECT 1 FROM route WHERE name = ?", (name,)).fetchone():
        flash(f"线路 {name} 已存在", "error")
        return redirect(url_for("new_route"))
    try:
        max_span = float(request.form.get("max_span", ""))
        if not math.isfinite(max_span) or max_span <= 0:
            raise ValueError
    except (TypeError, ValueError):
        flash("跨距上限必须是正数", "error")
        return redirect(url_for("new_route"))

    steps = []
    for i in range(1, MAX_STEPS + 1):
        raw = request.form.get(f"hold_{i}", "").strip()
        if not raw:
            continue  # 跳过空行，步数按非空行连续编号
        try:
            hold_id = int(raw)
        except ValueError:
            flash(f"第 {i} 行岩点无效", "error")
            return redirect(url_for("new_route"))
        if hold_id not in holds or not holds[hold_id]["active"]:
            flash(f"第 {i} 行岩点不存在或已停用", "error")
            return redirect(url_for("new_route"))
        cand_raw = request.form.getlist(f"cand_{i}")
        cand_ids = []
        for c in cand_raw:
            c = c.strip()
            if not c:
                continue
            try:
                cid = int(c)
            except ValueError:
                flash(f"第 {i} 行备选点无效", "error")
                return redirect(url_for("new_route"))
            if cid == hold_id:
                flash(f"第 {i} 行备选点不能与手点相同", "error")
                return redirect(url_for("new_route"))
            if cid not in holds or not holds[cid]["active"]:
                flash(f"第 {i} 行备选岩点不存在或已停用", "error")
                return redirect(url_for("new_route"))
            if cid in cand_ids:
                flash(f"第 {i} 行备选点重复", "error")
                return redirect(url_for("new_route"))
            cand_ids.append(cid)
        if len(cand_ids) > MAX_CANDIDATES:
            flash(f"第 {i} 行备选点最多 {MAX_CANDIDATES} 个", "error")
            return redirect(url_for("new_route"))
        steps.append({"hold_id": hold_id, "candidate_ids": cand_ids})

    if not 1 <= len(steps) <= MAX_STEPS:
        flash(f"每条线路 1~{MAX_STEPS} 步", "error")
        return redirect(url_for("new_route"))

    # 建线时按墙面现状复核：同点不可重复、相邻间距须在跨距内
    seq = [s["hold_id"] for s in steps]
    if len(set(seq)) != len(seq):
        flash("手点序列中存在重复岩点，各步不能用同一个岩点", "error")
        return redirect(url_for("new_route"))
    for i in range(1, len(seq)):
        a, b = holds[seq[i - 1]], holds[seq[i]]
        d = euclidean((a["x"], a["y"]), (b["x"], b["y"]))
        if d > max_span + 1e-9:
            flash(
                f"第 {i} 步到第 {i + 1} 步间距 {d:.2f} 超过跨距上限 {max_span:.2f}",
                "error",
            )
            return redirect(url_for("new_route"))

    route_id = repo.create_route(conn, name, max_span, steps, holds)
    flash(f"线路 {name} 已保存（{len(steps)} 步）", "ok")
    return redirect(url_for("route_detail", route_id=route_id))


# ---------- 线路详情 / 试排 / 教练确认 ----------

@app.get("/routes/<int:route_id>")
def route_detail(route_id):
    conn = get_db()
    route = repo.get_route(conn, route_id)
    if route is None:
        abort(404)
    holds = repo.hold_map(conn)
    steps = repo.get_route_steps(conn, route_id)
    current_seq = [s["hold_id"] for s in steps]
    current_err = None
    if route["status"] == "active":
        current_err = None  # 在用线路默认已通过复核
    else:
        current_err = repo_check_or_none(holds, current_seq, route["max_span"])

    trial_seq = repo.get_trial(conn, route_id)
    trial_rows = trial_gaps = None
    if trial_seq is not None:
        trial_rows, trial_gaps = trial_view(holds, steps, trial_seq)

    step_view = []
    for s in steps:
        step_view.append(
            {
                "step_no": s["step_no"],
                "hold": holds[s["hold_id"]],
                "candidates": [holds[c] for c in s["candidate_ids"]],
            }
        )
    return render_template(
        "route_detail.html",
        route=dict(route),
        steps=step_view,
        current_seq=current_seq,
        current_err=current_err,
        trial_seq=trial_seq,
        trial_rows=trial_rows,
        trial_gaps=trial_gaps,
        holds=holds,
        bounds=wall_bounds(list(holds.values())),
        max_span=route["max_span"],
    )


def repo_check_or_none(holds, seq, max_span):
    from solver import check_sequence

    return check_sequence(seq, holds, max_span)


@app.post("/routes/<int:route_id>/trial")
def make_trial(route_id):
    conn = get_db()
    route = repo.get_route(conn, route_id)
    if route is None:
        abort(404)
    if route["status"] != "delisted":
        flash("只有下架状态的线路需要试排", "error")
        return redirect(url_for("route_detail", route_id=route_id))
    holds = repo.hold_map(conn)
    steps = repo.get_route_steps(conn, route_id)
    if not steps:
        flash("线路没有手点，无法试排", "error")
        return redirect(url_for("route_detail", route_id=route_id))

    seq = solve_trial(steps, holds, route["max_span"])
    if seq is None:
        repo.clear_trial(conn, route_id)
        conn.commit()
        flash("试排无解：在现有备选点与跨距约束下找不到可行替换，线路保持下架状态", "warn")
    else:
        repo.save_trial(conn, route_id, seq)
        changed = sum(
            1 for i, hid in enumerate(seq) if hid != steps[i]["hold_id"]
        )
        flash(f"试排成功：共替换 {changed} 个停用手点，请教练确认", "ok")
    return redirect(url_for("route_detail", route_id=route_id))


@app.post("/routes/<int:route_id>/confirm")
def confirm_trial(route_id):
    conn = get_db()
    route = repo.get_route(conn, route_id)
    if route is None:
        abort(404)
    seq = repo.get_trial(conn, route_id)
    if seq is None:
        flash("还没有试排方案，无法确认", "error")
        return redirect(url_for("route_detail", route_id=route_id))
    holds = repo.hold_map(conn)
    # 教练确认：按墙面现状复核整条试排，仍可用才恢复
    err = repo.apply_trial(conn, route_id, seq, holds, route["max_span"])
    if err:
        flash(f"复核未通过，线路保持下架，请调整备选点后重新试排：{err}", "warn")
    else:
        flash("复核通过，试排已落库，线路恢复在用", "ok")
    return redirect(url_for("route_detail", route_id=route_id))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
