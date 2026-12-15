import pytest

from shopcart import auth


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setenv("SHOPCART_SECRET", "test-secret")


def test_round_trip():
    assert auth.verify(auth.sign("u1")) == "u1"


def test_tampered_token_is_rejected():
    token = auth.sign("u1")
    raw = auth.base64.urlsafe_b64decode(token).decode().replace("u1", "u2")
    with pytest.raises(auth.AuthError):
        auth.verify(auth.base64.urlsafe_b64encode(raw.encode()).decode())


def test_malformed_token():
    with pytest.raises(auth.AuthError):
        auth.verify("not-a-token")


def test_require_role():
    auth.require_role({"roles": ["admin"]}, "admin")
    with pytest.raises(auth.AuthError):
        auth.require_role({"roles": []}, "admin")
