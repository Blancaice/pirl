"""Domain models."""

from dataclasses import dataclass


@dataclass
class Product:
    sku: str
    on_hand: int = 0
    reserved: int = 0

    @property
    def available(self) -> int:
        return self.on_hand - self.reserved
