"""Authoritative VITRA design boundary for Grail fabric and native lowering."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path

from .fabric import FabricComposer, canonical
from .mapping import MappingPackage
from .model import AxiLiteWrite, AxiWrite, ConfigEntry, FabricError, HostTransfer
from .program import NativeProgram, VitraDeployment, pack_config_words
from .source import VitraSources


class VitraDesign:
    """One target-owned authority for native RTL products, fabric, and config bits."""

    @classmethod
    def from_directory(cls, directory):
        return cls(VitraSources.from_directory(directory))

    def __init__(self, sources):
        if not isinstance(sources, VitraSources):
            raise TypeError("sources must be VitraSources")
        self.sources = sources
        self.spec = sources.spec
        self.adg = sources.adg
        self.operations_document = sources.operations_document
        self.axi = sources.axi
        self.data_width = self.adg["data_width"]
        self.context_count = 1 << self.spec["cgra_lg_max_ii"]
        self.config_data_width = self.adg["cfg_data_width"]
        self.config_addr_width = self.adg["cfg_addr_width"]
        self.config_addr_width_aligned = self.spec["cgra_cfg_addr_width_align"]
        self.config_block_offset = self.adg["cfg_blk_offset"]
        self.config_spad_data_width = self.adg["cfg_spad_data_width"]
        self.config_memory_base = self.axi["cfgmem_baseaddr"]
        self._document, self._runtime = FabricComposer(sources).compose(self.context_count)
        structural = {
            key: value for key, value in self._document.items() if key not in ("meta", "tech")
        }
        self.fingerprint = "sha256:" + hashlib.sha256(canonical(structural).encode()).hexdigest()
        self._document["meta"]["fingerprint"] = self.fingerprint

    def fabric_document(self):
        return deepcopy(self._document)

    def write_fabric(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as stream:
            json.dump(self._document, stream, indent=2, sort_keys=True)
            stream.write("\n")
        return path

    def config_field(self, block, name):
        return self.sources.named_field(block, name)

    def axi_register(self, name):
        return self.sources.axi_register(name)

    def operation_template(self, instance_id, operation):
        instance = self._runtime.get(instance_id)
        if instance is None or instance.kind != "gpe-compute":
            raise FabricError(f"{instance_id} is not a VITRA GPE compute instance")
        matches = [
            template["id"] for template in instance.templates.values()
            if template["op"] == operation and not template["attrs"].get("immediate_operands")
        ]
        if not matches:
            raise FabricError(f"unsupported VITRA operation {operation}")
        return matches[0]

    @staticmethod
    def _expected_binds(template):
        expected = {item["name"] for item in template.get("binds", ())}
        expected.update(item["bind"] for item in template.get("immediates", ()))
        return expected

    def lower_mapping(self, mapping, *, deployment=None):
        if isinstance(mapping, (str, Path)):
            mapping = MappingPackage.read(mapping)
        elif isinstance(mapping, Mapping):
            mapping = MappingPackage.from_dict(dict(mapping))
        if not isinstance(mapping, MappingPackage):
            raise TypeError("mapping must be MappingPackage, dict, or JSON path")
        if mapping.fabric != self.fingerprint:
            raise FabricError(
                f"mapping fabric {mapping.fabric} does not match VITRA design {self.fingerprint}"
            )
        if mapping.contexts != self.context_count:
            raise FabricError(
                f"mapping declares {mapping.contexts} contexts; VITRA design has {self.context_count}"
            )
        deployment = deployment or VitraDeployment()
        if not isinstance(deployment, VitraDeployment):
            raise TypeError("deployment must be VitraDeployment")
        claims = []
        active_tiles = set()
        active_iobs = set()
        memory_decisions = []
        for decision in mapping.decisions:
            instance = self._runtime.get(decision.instance)
            if instance is None:
                raise FabricError(f"mapping decision names unknown instance {decision.instance}")
            template = instance.templates.get(decision.template)
            if template is None:
                raise FabricError(f"instance {decision.instance} has no template {decision.template}")
            expected = self._expected_binds(template)
            if set(decision.binds) != expected:
                raise FabricError(
                    f"{decision.instance}.{decision.template} requires binds {sorted(expected)}, "
                    f"got {sorted(decision.binds)}"
                )
            claims.extend(instance.encode(decision, template, mapping, deployment))
            active_tiles.add(instance.tile)
            if instance.kind == "iob-memory":
                active_iobs.add(instance.iob_index)
                direction = template["attrs"]["direction"]
                memory_decisions.append((decision, direction))
        for entry in mapping.io:
            matches = [
                record for record in memory_decisions
                if record[0].node == entry.node
                and record[0].instance == entry.instance
                and record[0].time == entry.time
                and record[1] == entry.direction
            ]
            if len(matches) != 1:
                raise FabricError(
                    f"I/O node {entry.node} requires exactly one matching memory decision"
                )
        host_transfers = tuple(
            HostTransfer(
                decision.node,
                decision.binds["memoryId"],
                decision.binds["memoryOffsetBytes"],
                decision.binds["memorySizeBytes"],
                direction,
                deployment.base(decision.binds["memoryId"]),
                decision.instance,
                decision.time,
            )
            for decision, direction in memory_decisions
        )
        bits = {}
        touched_words = set()
        for claim in claims:
            for offset in range(claim.field.width):
                key = (claim.field.block, claim.field.low + offset)
                value = (claim.value >> offset) & 1
                previous = bits.get(key)
                if previous is not None and previous[0] != value:
                    raise FabricError(
                        f"{claim.source}: configuration conflict at block {claim.field.block} "
                        f"bit {claim.field.low + offset}; first set by {previous[1]}"
                    )
                bits[key] = (value, claim.source)
            touched_words.update(
                (claim.field.block, word)
                for word in range(
                    claim.field.low // self.config_data_width,
                    claim.field.high // self.config_data_width + 1,
                )
            )
        block_values = defaultdict(int)
        for (block, bit), (value, _) in bits.items():
            block_values[block] |= value << bit
        entries = []
        for block, word in sorted(touched_words):
            if word >= (1 << self.config_block_offset):
                raise FabricError(f"block {block} configuration word {word} exceeds native address")
            address = (block << self.config_block_offset) | word
            data = (block_values[block] >> (word * self.config_data_width)) & (
                (1 << self.config_data_width) - 1
            )
            entries.append(ConfigEntry(address, data))
        entries = tuple(entries)
        words = pack_config_words(
            entries,
            word_width=self.config_spad_data_width,
            data_width=self.config_data_width,
            address_width=self.config_addr_width_aligned,
        )
        word_bytes = self.config_spad_data_width // 8
        axi_writes = tuple(
            AxiWrite(
                self.config_memory_base + index * word_bytes,
                word,
                (1 << word_bytes) - 1,
            )
            for index, word in enumerate(words)
        )
        axilite_writes = self._configuration_register_writes(
            len(entries), active_tiles
        ) if entries else ()
        return NativeProgram(
            self.fingerprint,
            mapping.ii,
            self.context_count,
            dict(block_values),
            entries,
            words,
            axi_writes,
            axilite_writes,
            tuple(sorted(active_tiles)),
            tuple(sorted(active_iobs)),
            host_transfers,
        )

    def _configuration_register_writes(self, count, active_tiles):
        width = self.axi["reg_bit_width"]
        mask = (1 << width) - 1

        def indexed(prefix):
            result = []
            index = 0
            while f"{prefix}_{index}" in self.axi:
                result.append((self.axi_register(f"{prefix}_{index}"), index))
                index += 1
            if not result:
                raise FabricError(f"AXI register map lacks {prefix}_0")
            return result

        writes = []
        for prefix, value in (
            ("reg_cfg_base_addr", 0),
            ("reg_cfg_num", count),
            ("reg_cfg_en_tile", sum(1 << tile for tile in active_tiles)),
        ):
            writes.extend(
                AxiLiteWrite(address, (value >> (index * width)) & mask, width)
                for address, index in indexed(prefix)
            )
        writes.append(AxiLiteWrite(self.axi_register("reg_cfg_en"), 1, width))
        return tuple(writes)
