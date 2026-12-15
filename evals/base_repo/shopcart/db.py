"""SQLite storage for users and orders."""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, roles TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, total_cents INTEGER NOT NULL);
"""


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def add_user(conn: sqlite3.Connection, user_id: str, email: str, roles: list[str] | None = None) -> None:
    conn.execute("INSERT INTO users (id, email, roles) VALUES (?, ?, ?)",
                 (user_id, email.lower(), ",".join(roles or [])))


def find_user(conn: sqlite3.Connection, email: str) -> dict | None:
    row = conn.execute("SELECT id, email, roles FROM users WHERE email = ?", (email.lower(),)).fetchone()
    if row is None:
        return None
    return {"id": row["id"], "email": row["email"], "roles": [r for r in row["roles"].split(",") if r]}


def create_order(conn: sqlite3.Connection, user_id: str, total_cents: int) -> int:
    if total_cents < 0:
        raise ValueError("order total cannot be negative")
    with conn:
        cur = conn.execute("INSERT INTO orders (user_id, total_cents) VALUES (?, ?)", (user_id, total_cents))
    return int(cur.lastrowid)


def get_order(conn: sqlite3.Connection, order_id: int) -> dict | None:
    row = conn.execute("SELECT id, user_id, total_cents FROM orders WHERE id = ?", (order_id,)).fetchone()
    return dict(row) if row else None
