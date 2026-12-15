import pytest

from shopcart.cart import Cart, Item
from shopcart.discounts import InvalidDiscount


def test_subtotal_and_tax():
    cart = Cart()
    cart.add("book", 1250, 2)
    assert cart.subtotal == 2500
    assert cart.tax == 200
    assert cart.total == 2700


def test_adding_same_sku_merges_lines():
    cart = Cart()
    cart.add("pen", 100)
    cart.add("pen", 100, 3)
    assert len(cart.items) == 1
    assert cart.items[0].quantity == 4


def test_discount_applies_before_tax():
    cart = Cart()
    cart.add("lamp", 10000)
    cart.apply_discount("welcome10")
    assert cart.discount == 1000
    assert cart.tax == 720
    assert cart.total == 9720


def test_unknown_discount_is_rejected():
    with pytest.raises(InvalidDiscount):
        Cart().apply_discount("FREE")


def test_rounding_of_tax():
    cart = Cart()
    cart.add("gum", 99)
    assert cart.tax == 8


def test_invalid_items():
    with pytest.raises(ValueError):
        Item("x", -1)
    with pytest.raises(ValueError):
        Item("x", 1, 0)
