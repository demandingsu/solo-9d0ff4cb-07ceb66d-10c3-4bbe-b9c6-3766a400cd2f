"""SQLite 数据访问层：连接管理与建表脚本。"""
import os
import sqlite3

from flask import Flask, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS hold (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    x          REAL NOT NULL,
    y          REAL NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS route (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    max_span    REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active',  -- active 在用 / delisted 下架
    status_note TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS route_step (
    id       INTEGER PRIMARY KEY,
    route_id INTEGER NOT NULL REFERENCES route(id) ON DELETE CASCADE,
    step_no  INTEGER NOT NULL,
    hold_id  INTEGER NOT NULL REFERENCES hold(id),
    UNIQUE(route_id, step_no)
);

CREATE TABLE IF NOT EXISTS route_candidate (
    id       INTEGER PRIMARY KEY,
    route_id INTEGER NOT NULL REFERENCES route(id) ON DELETE CASCADE,
    step_no  INTEGER NOT NULL,
    hold_id  INTEGER NOT NULL REFERENCES hold(id),
    UNIQUE(route_id, step_no, hold_id)
);

CREATE TABLE IF NOT EXISTS route_trial (
    route_id   INTEGER PRIMARY KEY REFERENCES route(id) ON DELETE CASCADE,
    payload    TEXT NOT NULL,  -- 试排后完整手点序列的 hold_id JSON 数组
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS closure_zone (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,              -- 生效中的封闭区名称在应用层保证唯一
    x1         REAL NOT NULL,              -- 归一化后的左下角/最小角
    y1         REAL NOT NULL,
    x2         REAL NOT NULL,              -- 归一化后的右上角/最大角
    y2         REAL NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    released_at TEXT                        -- NULL 表示生效中，否则为解除时间
);
"""


def db_path() -> str:
    return os.environ.get("CLIMB_DB", os.path.join(os.getcwd(), "wall.db"))


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(db_path())
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db(app: Flask) -> None:
    app.teardown_appcontext(close_db)
    with app.app_context():
        conn = get_db()
        conn.executescript(SCHEMA)
        conn.commit()
