from shopcart.utils import paginate, slugify


def test_page_size():
    assert len(paginate(list(range(50)), 1, 20)) == 20
    assert len(paginate(list(range(50)), 3, 20)) == 10


def test_slugify():
    assert slugify("Hello, World!") == "hello-world"
