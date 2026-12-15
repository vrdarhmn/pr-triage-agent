import pytest

from shopcart import api, db
from shopcart.auth import AuthError


@pytest.fixture
def conn():
    c = db.connect()
    db.add_user(c, "u1", "Ada@Example.com")
    db.add_user(c, "u2", "bob@example.com", ["admin"])
    return c


def test_find_user_is_case_insensitive(conn):
    assert db.find_user(conn, "ada@example.com")["id"] == "u1"
    assert db.find_user(conn, "nobody@example.com") is None


def test_owner_can_read_order(conn):
    oid = db.create_order(conn, "u1", 500)
    assert api.get_order(conn, {"id": "u1"}, oid)["total_cents"] == 500


def test_other_user_cannot_read_order(conn):
    oid = db.create_order(conn, "u2", 500)
    with pytest.raises(AuthError):
        api.get_order(conn, {"id": "u1", "roles": []}, oid)


def test_admin_lists_orders(conn):
    db.create_order(conn, "u1", 1)
    assert len(api.list_all_orders(conn, {"id": "u2", "roles": ["admin"]})) == 1


def test_negative_order_rejected(conn):
    with pytest.raises(ValueError):
        db.create_order(conn, "u1", -5)
