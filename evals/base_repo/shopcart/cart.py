"""A shopping cart. All amounts are integers in cents."""

from dataclasses import dataclass, field

from .discounts import percent_for

TAX_RATE_PERCENT = 8


@dataclass
class Item:
    sku: str
    price_cents: int
    quantity: int = 1

    def __post_init__(self) -> None:
        if self.price_cents < 0:
            raise ValueError("price cannot be negative")
        if self.quantity < 1:
            raise ValueError("quantity must be at least 1")

    @property
    def line_total(self) -> int:
        return self.price_cents * self.quantity


@dataclass
class Cart:
    items: list[Item] = field(default_factory=list)
    discount_code: str | None = None

    def add(self, sku: str, price_cents: int, quantity: int = 1) -> None:
        for item in self.items:
            if item.sku == sku:
                item.quantity += quantity
                return
        self.items.append(Item(sku, price_cents, quantity))

    def remove(self, sku: str) -> None:
        self.items = [i for i in self.items if i.sku != sku]

    def apply_discount(self, code: str) -> None:
        percent_for(code)  # raises if the code is unknown
        self.discount_code = code

    @property
    def subtotal(self) -> int:
        return sum(i.line_total for i in self.items)

    @property
    def discount(self) -> int:
        if not self.discount_code:
            return 0
        return self.subtotal * percent_for(self.discount_code) // 100

    @property
    def tax(self) -> int:
        taxable = self.subtotal - self.discount
        return round(taxable * TAX_RATE_PERCENT / 100)

    @property
    def total(self) -> int:
        return self.subtotal - self.discount + self.tax
