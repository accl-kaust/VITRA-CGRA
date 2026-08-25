"""Target-owned VITRA fabric and native configuration primitives."""

from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Tuple


class FabricError(ValueError):
    """Invalid VITRA source, fabric declaration, mapping, or native value."""


@dataclass(frozen=True)
class ConfigField:
    block: int
    name: str
    low: int
    high: int

    @property
    def width(self):
        return self.high - self.low + 1

    @property
    def mask(self):
        return (1 << self.width) - 1

    def encode(self, value, *, signed=False):
        if isinstance(value, bool) or not isinstance(value, int):
            raise FabricError(f"{self.name} must be an integer")
        minimum = -(1 << (self.width - 1)) if signed else 0
        maximum = (1 << (self.width - (1 if signed else 0))) - 1
        if value < minimum or value > maximum:
            kind = "signed" if signed else "unsigned"
            raise FabricError(
                f"{self.name} value {value} does not fit {kind} {self.width}-bit field"
            )
        return value & self.mask

    def extract(self, block_value):
        return (block_value >> self.low) & self.mask


@dataclass(frozen=True)
class BitClaim:
    field: ConfigField
    value: int
    source: str


@dataclass(frozen=True)
class RuntimeInstance:
    type_id: str
    templates: Mapping[str, Mapping]
    encode: Callable
    adg_id: int
    tile: int
    kind: str
    io_direction: Optional[str] = None
    iob_index: Optional[int] = None


@dataclass(frozen=True)
class ConfigEntry:
    address: int
    data: int


@dataclass(frozen=True)
class AxiWrite:
    address: int
    data: int
    strobe: int


@dataclass(frozen=True)
class AxiLiteWrite:
    address: int
    value: int
    width: int

@dataclass(frozen=True)
class HostTransfer:
    node: str
    memory_id: int
    host_offset_bytes: int
    size_bytes: int
    direction: str
    scratchpad_base_bytes: int
    instance: str
    time: int
