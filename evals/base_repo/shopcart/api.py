"""Request handlers. Each takes the signed-in user and returns a JSON-ready dict."""

from . import db
from .auth import AuthError, require_role


class NotFound(Exception):
    pass


def get_order(conn, user: dict, order_id: int) -> dict:
    order = db.get_order(conn, order_id)
    if order is None:
        raise NotFound(order_id)
    if order["user_id"] != user["id"] and "admin" not in user.get("roles", []):
        raise AuthError("not your order")
    return order


def list_all_orders(conn, user: dict) -> list[dict]:
    require_role(user, "admin")
    rows = conn.execute("SELECT id, user_id, total_cents FROM orders ORDER BY id").fetchall()
    return [dict(r) for r in rows]
