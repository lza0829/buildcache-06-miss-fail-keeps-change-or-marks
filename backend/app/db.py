from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS projects (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          active TEXT NOT NULL DEFAULT '是'
        );
        CREATE TABLE IF NOT EXISTS modules (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          name TEXT NOT NULL,
          path TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS changes (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          path TEXT NOT NULL,
          digest TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT '待编',
          reopen_count INTEGER NOT NULL DEFAULT 0,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          change_id INTEGER,
          kind TEXT NOT NULL,
          state TEXT NOT NULL,
          cache_hit TEXT NOT NULL DEFAULT '否',
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cache_entries (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          key_digest TEXT NOT NULL,
          artifact_fp TEXT NOT NULL,
          size_kb INTEGER NOT NULL,
          hits INTEGER NOT NULL DEFAULT 0,
          state TEXT NOT NULL DEFAULT '有效',
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS artifacts (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          job_id INTEGER,
          name TEXT NOT NULL,
          fingerprint TEXT NOT NULL,
          size_kb INTEGER NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS policy (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          max_entries INTEGER NOT NULL,
          ttl_min INTEGER NOT NULL,
          auto_invalidate TEXT NOT NULL DEFAULT '是',
          freeze TEXT NOT NULL DEFAULT '否',
          fail_close TEXT NOT NULL DEFAULT '待编续命'
        );
        CREATE TABLE IF NOT EXISTS inflight (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          kind TEXT NOT NULL,
          target TEXT NOT NULL,
          state TEXT NOT NULL,
          policy_snap TEXT NOT NULL DEFAULT '',
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          kind TEXT NOT NULL,
          detail TEXT NOT NULL DEFAULT '',
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS verify_proj (
          id INTEGER PRIMARY KEY,
          project_id INTEGER NOT NULL,
          kind TEXT NOT NULL,
          projection TEXT NOT NULL,
          at TEXT NOT NULL
        );
        """
    )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    # PRAGMA table_info 第 2 列是列名；按索引取，兼容未设 row_factory 的连接
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def migrate(conn: sqlite3.Connection) -> None:
    """补列迁移：旧库在原表上追加失败收口相关列，不重建表。"""
    if "reopen_count" not in _columns(conn, "changes"):
        conn.execute("ALTER TABLE changes ADD COLUMN reopen_count INTEGER NOT NULL DEFAULT 0")
    if "fail_close" not in _columns(conn, "policy"):
        conn.execute(
            "ALTER TABLE policy ADD COLUMN fail_close TEXT NOT NULL DEFAULT '待编续命'"
        )
