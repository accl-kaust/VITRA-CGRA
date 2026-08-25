"""VITRA-native configuration and AXI deployment image."""

from dataclasses import dataclass, field
from typing import Mapping, Tuple

from .model import AxiLiteWrite, AxiWrite, ConfigEntry, FabricError, HostTransfer


@dataclass(frozen=True)
class VitraDeployment:
    """Concrete scratchpad byte bases, keyed by Grail's deterministic memoryId."""

    memory_bases: Mapping[int, int] = field(default_factory=dict)

    def base(self, memory_id):
        if memory_id not in self.memory_bases:
            raise FabricError(f"missing deployment base for memoryId {memory_id}")
        value = self.memory_bases[memory_id]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise FabricError(f"deployment base for memoryId {memory_id} must be nonnegative")
        return value


@dataclass(frozen=True)
class NativeProgram:
    fabric: str
    ii: int
    context_capacity: int
    block_values: Mapping[int, int]
    config_entries: Tuple[ConfigEntry, ...]
    config_words: Tuple[int, ...]
    axi_writes: Tuple[AxiWrite, ...]
    axilite_writes: Tuple[AxiLiteWrite, ...]
    active_tiles: Tuple[int, ...]
    active_iobs: Tuple[int, ...]
    host_transfers: Tuple[HostTransfer, ...] = ()

    def block_value(self, block):
        return self.block_values.get(block, 0)


def pack_config_words(entries, word_width, data_width, address_width):
    for name, width in (
        ("scratchpad word", word_width),
        ("configuration data", data_width),
        ("configuration address", address_width),
    ):
        if isinstance(width, bool) or not isinstance(width, int) or width < 1:
            raise FabricError(f"{name} width must be a positive integer")
    if word_width % 8:
        raise FabricError("configuration scratchpad word width must be byte-aligned")
    payload = 0
    entry_width = data_width + address_width
    for index, entry in enumerate(entries):
        if entry.address < 0 or entry.address >= (1 << address_width):
            raise FabricError(
                f"configuration address {entry.address} does not fit {address_width} bits"
            )
        if entry.data < 0 or entry.data >= (1 << data_width):
            raise FabricError(
                f"configuration data {entry.data} does not fit {data_width} bits"
            )
        payload |= (
            entry.data | (entry.address << data_width)
        ) << (entry_width * index)
    mask = (1 << word_width) - 1
    return tuple(
        (payload >> offset) & mask
        for offset in range(0, entry_width * len(entries), word_width)
    )
