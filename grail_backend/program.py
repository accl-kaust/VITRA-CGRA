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


def pack_config_words(entries, word_width):
    if word_width < 1 or word_width % 8:
        raise FabricError("configuration scratchpad word width must be a positive byte multiple")
    payload = 0
    for index, entry in enumerate(entries):
        if entry.address < 0 or entry.address >= (1 << 16):
            raise FabricError(f"configuration address {entry.address} does not fit 16 bits")
        if entry.data < 0 or entry.data >= (1 << 32):
            raise FabricError(f"configuration data {entry.data} does not fit 32 bits")
        payload |= (entry.data | (entry.address << 32)) << (48 * index)
    mask = (1 << word_width) - 1
    return tuple(
        (payload >> offset) & mask
        for offset in range(0, 48 * len(entries), word_width)
    )
