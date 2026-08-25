"""Validation and indexing for live tram.vitra.VerilogGen products."""

import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from .model import ConfigField, FabricError


_IOB_MODE_OPS = {
    0: ("INPUT", "OUTPUT"),
    1: ("INPUT", "OUTPUT", "LOAD", "STORE"),
    2: (
        "INPUT", "OUTPUT", "LOAD", "STORE",
        "CINPUT", "COUTPUT", "CLOAD", "CSTORE",
    ),
}


def _integer(value, where, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise FabricError(f"{where} must be an integer >= {minimum}")
    return value


def _configuration(block, attributes):
    raw = attributes.get("configuration")
    if not isinstance(raw, dict):
        raise FabricError(f"generated ADG block {block} lacks configuration metadata")
    fields = {}
    for key, value in raw.items():
        if (
            not isinstance(value, list)
            or len(value) != 3
            or not isinstance(value[0], str)
            or any(isinstance(item, bool) or not isinstance(item, int) for item in value[1:])
            or value[2] < 0
            or value[1] < value[2]
        ):
            raise FabricError(f"generated ADG block {block} has invalid configuration {key}")
        fields[int(key)] = (value[0], value[1], value[2])
    return fields


class VitraSources:
    """Exact spec, ADG, operation, and AXI products owned by the generator."""

    NAMES = {
        "spec": "vitra_spec.json",
        "adg": "vitra_cgra_adg.json",
        "operations": "operations.json",
        "axi": "axilite_spec.json",
    }

    @classmethod
    def from_directory(cls, directory):
        directory = Path(directory)
        documents = {}
        for key, filename in cls.NAMES.items():
            path = directory / filename
            try:
                with path.open(encoding="utf-8") as stream:
                    documents[key] = json.load(stream)
            except (OSError, json.JSONDecodeError) as error:
                raise FabricError(f"cannot read authoritative VITRA source {path}: {error}") from error
        return cls(**documents)

    def __init__(self, spec, adg, operations, axi):
        self.spec = deepcopy(spec)
        self.adg = deepcopy(adg)
        self.operations_document = deepcopy(operations)
        self.axi = deepcopy(axi)
        self._validate()
        self.operations = {item["name"]: item for item in operations["Operations"]}
        self.top = {
            item["id"]: item for item in adg["instances"] if item["type"] != "This"
        }
        self.modules = {}
        self.fields = {}
        for block, instance in self.top.items():
            matches = [
                module for module in adg["sub_modules"]
                if module["type"] == instance["type"]
                and module["id"] == instance["module_id"]
            ]
            unique = {
                json.dumps(module, sort_keys=True, separators=(",", ":")): module
                for module in matches
            }
            if len(unique) != 1:
                raise FabricError(
                    f"generated ADG instance {block} has {len(unique)} distinct exact modules"
                )
            module = next(iter(unique.values()))
            self.modules[block] = module
            self.fields[block] = _configuration(block, module["attributes"])

    def _validate(self):
        if not all(isinstance(item, dict) for item in (
            self.spec, self.adg, self.operations_document, self.axi
        )):
            raise FabricError("VITRA source files must contain JSON objects")
        expected = {
            "data_width": self.spec.get("cgra_data_width"),
            "cfg_data_width": self.spec.get("cgra_cfg_data_width"),
            "cfg_addr_width": self.spec.get("cgra_cfg_addr_width"),
            "cfg_blk_offset": self.spec.get("cgra_cfg_blk_offset"),
            "tile_num_row": self.spec.get("tile_num_row"),
            "tile_num_col": self.spec.get("tile_num_column"),
            "cgra_tile_num": self.spec.get("cgra_tile_num"),
            "cfg_spad_data_width": self.spec.get("spad_data_width"),
            "cfg_spad_size": 1 << self.spec.get("spad_cfg_lg_size", -1),
            "iob_spad_bank_size": 1 << self.spec.get("spad_bank_lg_size", -1),
        }
        tile_modules = (
            self.spec.get("cgra_iob_num_sides", 0) * self.spec.get("tile_num_column", 0)
            + self.spec.get("tile_num_row", 0) * self.spec.get("tile_num_column", 0)
            + (self.spec.get("tile_num_row", 0) + 1) * self.spec.get("tile_num_column", 0)
        )
        expected["tile_modules"] = tile_modules
        expected["cfg_tile_offset"] = tile_modules << self.spec.get("cgra_cfg_blk_offset", 0)
        drift = {
            key: (self.adg.get(key), value)
            for key, value in expected.items() if self.adg.get(key) != value
        }
        if drift:
            detail = ", ".join(
                f"{key}={actual!r} (live generator requires {wanted!r})"
                for key, (actual, wanted) in sorted(drift.items())
            )
            raise FabricError("stale VITRA ADG: " + detail)
        cfg_data_width = _integer(
            self.spec.get("cgra_cfg_data_width"),
            "cgra_cfg_data_width",
            minimum=1,
        )
        cfg_addr_width = _integer(
            self.spec.get("cgra_cfg_addr_width"),
            "cgra_cfg_addr_width",
            minimum=1,
        )
        cfg_addr_width_align = _integer(
            self.spec.get("cgra_cfg_addr_width_align"),
            "cgra_cfg_addr_width_align",
            minimum=1,
        )
        if cfg_addr_width_align < cfg_addr_width:
            raise FabricError(
                "cgra_cfg_addr_width_align must cover cgra_cfg_addr_width"
            )
        raw_ops = self.operations_document.get("Operations")
        required = {"name", "commutative", "latency", "accumulative", "numOperands", "numRes", "OPC"}
        if not isinstance(raw_ops, list) or not raw_ops:
            raise FabricError("operations.json must contain a nonempty Operations array")
        names = []
        for index, operation in enumerate(raw_ops):
            if not isinstance(operation, dict) or set(operation) != required:
                raise FabricError(f"operations.json Operations[{index}] has invalid fields")
            if not isinstance(operation["name"], str) or not operation["name"]:
                raise FabricError(f"operations.json Operations[{index}] has invalid name")
            for key in required - {"name"}:
                _integer(operation[key], f"operation {operation['name']}.{key}")
            names.append(operation["name"])
        if len(names) != len(set(names)):
            raise FabricError("operations.json contains duplicate operation names")
        instances = self.adg.get("instances")
        sub_modules = self.adg.get("sub_modules")
        if not isinstance(instances, list) or not isinstance(sub_modules, list):
            raise FabricError("generated ADG lacks instances or sub_modules")
        if not isinstance(self.adg.get("connections"), dict):
            raise FabricError("generated ADG lacks connections")
        iob_module_ids = {
            item.get("module_id") for item in instances
            if isinstance(item, dict) and item.get("type") == "IOB"
        }
        iob_modes = set()
        for module in sub_modules:
            if (
                not isinstance(module, dict)
                or module.get("type") != "IOB"
                or module.get("id") not in iob_module_ids
            ):
                continue
            mode = module.get("attributes", {}).get("iob_mode")
            if mode not in _IOB_MODE_OPS:
                raise FabricError(f"generated IOB has unsupported mode {mode!r}")
            iob_modes.add(mode)
        required_iob_ops = set().union(*(_IOB_MODE_OPS[mode] for mode in iob_modes))
        missing = (
            set(self.spec.get("cgra_gpe_operations", ())) | required_iob_ops
        ) - set(names)
        if missing:
            raise FabricError(f"operations.json lacks live operations {sorted(missing)}")
        counts = Counter(item.get("type") for item in instances if isinstance(item, dict))
        expected_gpes = self.spec["cgra_tile_num"] * self.spec["tile_num_row"] * self.spec["tile_num_column"]
        expected_iobs = self.spec["cgra_tile_num"] * self.spec["cgra_iob_num_sides"] * self.spec["tile_num_column"]
        if counts["GPE"] != expected_gpes or counts["IOB"] != expected_iobs:
            raise FabricError(f"stale VITRA ADG instance counts {dict(counts)}")
        global_iobs = [
            self.global_iob_index(item)
            for item in instances
            if isinstance(item, dict) and item.get("type") == "IOB"
        ]
        if sorted(global_iobs) != list(range(expected_iobs)):
            raise FabricError("generated ADG has duplicate or missing global IOB identities")
        iobs_per_tile = self.spec["cgra_iob_num_sides"] * self.spec["tile_num_column"]
        group_size = iobs_per_tile // 2
        expected_iob_banks = {}
        for tile in range(self.spec["cgra_tile_num"]):
            offset = tile * iobs_per_tile
            for start in range(0, iobs_per_tile, group_size):
                group = list(range(
                    offset + start,
                    offset + min(start + group_size, iobs_per_tile),
                ))
                expected_iob_banks.update((str(index), group) for index in group)
        if self.adg.get("iob_to_spad_banks") != expected_iob_banks:
            raise FabricError("stale VITRA ADG IOB-to-scratchpad bank assignment")
        config_base = (
            (1 << self.spec["spad_bank_lg_size"])
            * self.spec["cgra_tile_num"]
            * iobs_per_tile
        )
        register_width = self.spec["axilite_datawidth"]
        offset_bits = min(2, (register_width - 1).bit_length())
        register_stride = 1 << offset_bits
        cfg_chunks = self.spec["cgra_cfg_addr_width"] // register_width + 1
        tile_chunks = self.spec["cgra_tile_num"] // register_width + 1
        iob_chunks = (
            self.spec["cgra_tile_num"] * iobs_per_tile + register_width - 1
        ) // register_width
        expected_axi = {
            "axilite_addr_bit_with": (self.spec["axilite_addrspace"] - 1).bit_length(),
            "reg_bit_width": register_width,
            "tile_num": self.spec["cgra_tile_num"],
            "tile_iob_bank_num": iobs_per_tile,
            "cfgmem_baseaddr": config_base,
        }
        slot = 0
        for prefix, count in (
            ("reg_cfg_base_addr", cfg_chunks),
            ("reg_cfg_num", cfg_chunks),
            ("reg_cfg_en_tile", tile_chunks),
        ):
            for index in range(count):
                expected_axi[f"{prefix}_{index}"] = f"0x{(slot + index) * register_stride:X}"
            slot += count
        expected_axi["reg_cfg_en"] = f"0x{slot * register_stride:X}"
        slot += 1
        for prefix, count in (
            ("reg_exe_iob_ens", iob_chunks),
            ("reg_exe_tile_ens", tile_chunks),
        ):
            for index in range(count):
                expected_axi[f"{prefix}_{index}"] = f"0x{(slot + index) * register_stride:X}"
            slot += count
        expected_axi["reg_exe_start"] = f"0x{slot * register_stride:X}"
        slot += 1
        for index in range(tile_chunks):
            expected_axi[f"reg_exe_done_{index}"] = f"0x{(slot + index) * register_stride:X}"
        if self.axi != expected_axi:
            raise FabricError("stale AXI register map does not match live controller formula")

    def global_iob_index(self, instance):
        iobs_per_tile = (
            self.spec["cgra_iob_num_sides"] * self.spec["tile_num_column"]
        )
        local = instance.get("iob_index")
        tile = instance.get("tile")
        if (
            isinstance(local, bool)
            or not isinstance(local, int)
            or local < 0
            or local >= iobs_per_tile
            or isinstance(tile, bool)
            or not isinstance(tile, int)
            or tile < 0
            or tile >= self.spec["cgra_tile_num"]
        ):
            raise FabricError(
                f"generated IOB {instance.get('id')} has invalid tile-local identity"
            )
        return tile * iobs_per_tile + local

    @staticmethod
    def iob_operations(mode):
        try:
            return _IOB_MODE_OPS[mode]
        except KeyError as error:
            raise FabricError(f"unsupported generated IOB mode {mode!r}") from error

    def connections(self, block):
        raw = self.modules[block]["attributes"].get("connections")
        if not isinstance(raw, dict):
            raise FabricError(f"generated ADG block {block} lacks internal connections")
        records = [item for _, item in sorted(raw.items(), key=lambda pair: int(pair[0]))]
        if any(not isinstance(item, list) or len(item) != 6 for item in records):
            raise FabricError(f"generated ADG block {block} has invalid internal connection")
        return records

    def component_field(self, block, component):
        try:
            name, high, low = self.fields[block][component]
        except KeyError as error:
            raise FabricError(f"ADG block {block} lacks configuration component {component}") from error
        return ConfigField(block, name, low, high)

    def named_field(self, block, name):
        matches = [
            ConfigField(block, field_name, low, high)
            for field_name, high, low in self.fields.get(block, {}).values()
            if field_name == name
        ]
        if len(matches) != 1:
            raise FabricError(f"ADG block {block} has {len(matches)} fields named {name}")
        return matches[0]

    def axi_register(self, name):
        value = self.axi.get(name)
        if not isinstance(value, str) or not value.startswith("0x"):
            raise FabricError(f"AXI register map lacks {name}")
        return int(value, 16)
