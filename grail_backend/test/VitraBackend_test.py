from copy import deepcopy
import hashlib
import json
import unittest
from pathlib import Path

from grail_backend import FabricError, VitraDeployment, VitraDesign
from grail_backend.model import ConfigEntry
from grail_backend.program import pack_config_words
from grail_backend.source import VitraSources


ROOT = Path(__file__).resolve().parents[2]


def _mapping(design, decisions, io=(), *, ii=1, contexts=None, fabric=None):
    return {
        "schema": "cgra-mapping/1",
        "fabric": design.fingerprint if fabric is None else fabric,
        "ii": ii,
        "contexts": design.context_count if contexts is None else contexts,
        "decisions": list(decisions),
        "io": list(io),
        "provenance": {"generator": "Grail.emit_mapping/1", "dfg": "vitra-test"},
    }


def _instance(document, kind):
    return next(item for item in document["instances"] if item["attrs"].get("kind") == kind)


def _template(document, instance, operation, suffix=""):
    templates = document["types"][instance["type"]]["templates"]
    return next(
        item for item in templates
        if item["op"] == operation and item["id"].endswith(suffix)
    )


def _mode_design(base, mode):
    spec = deepcopy(base.spec)
    adg = deepcopy(base.adg)
    operations = deepcopy(base.operations_document)
    spec["cgra_iob_mode"] = mode
    spec["cgra_iobs"] = [
        [{**item, "mode": mode} for item in row]
        for row in spec["cgra_iobs"]
    ]
    for module in adg["sub_modules"]:
        if module["type"] != "IOB":
            continue
        attrs = module["attributes"]
        attrs["iob_mode"] = mode
        if mode == 0:
            attrs.pop("max_delay", None)
            attrs["num_operands"] = 1
            attrs["num_input"] = 2
            attrs["instances"] = [
                item for item in attrs["instances"]
                if item["type"] != "DelayPipe"
                and not (item["type"] == "Muxn" and item["id"] != 3)
            ]
            attrs["connections"] = {
                "0": [1, "IOController", 0, 0, "This", 0],
                "1": [0, "This", 0, 3, "Muxn", 0],
                "2": [0, "This", 1, 3, "Muxn", 1],
                "3": [3, "Muxn", 0, 1, "IOController", 0],
            }
            attrs["configuration"] = {
                key: value for key, value in attrs["configuration"].items()
                if value[0] not in ("DelayPipe", "UseAddr")
                and not (value[0] == "Muxn" and int(key) != 3)
            }
        elif mode == 2:
            attrs["num_operands"] = 3
            attrs["num_input"] = 6
            attrs["instances"].append({"id": 18, "type": "Muxn", "module_id": 2})
            attrs["connections"].update({
                "9": [0, "This", 4, 18, "Muxn", 0],
                "10": [0, "This", 5, 18, "Muxn", 1],
                "11": [18, "Muxn", 0, 2, "DelayPipe", 2],
                "12": [2, "DelayPipe", 2, 1, "IOController", 2],
            })
            attrs["configuration"]["0"] = ["This", 141, 0]
            attrs["configuration"]["2"] = ["DelayPipe", 138, 127]
            attrs["configuration"]["3"] = ["Muxn", 139, 139]
            attrs["configuration"]["4"] = ["Muxn", 140, 140]
            attrs["configuration"]["18"] = ["Muxn", 141, 141]
    if mode == 0:
        iob_ids = {
            instance["id"] for instance in adg["instances"]
            if instance["type"] == "IOB"
        }
        adg["connections"] = {
            key: value for key, value in adg["connections"].items()
            if not (value[3] in iob_ids and value[5] >= 2)
        }
    if mode == 2:
        existing = {item["name"]: item for item in operations["Operations"]}
        for name, source, operands in (
            ("CINPUT", "INPUT", 1),
            ("COUTPUT", "OUTPUT", 2),
            ("CLOAD", "LOAD", 2),
            ("CSTORE", "STORE", 3),
        ):
            operation = {**existing[source], "name": name, "numOperands": operands}
            operation["OPC"] = len(operations["Operations"])
            operations["Operations"].append(operation)
        next_connection = max(map(int, adg["connections"])) + 1
        for instance in adg["instances"]:
            if instance["type"] != "IOB":
                continue
            records = [
                value for value in adg["connections"].values()
                if value[3] == instance["id"] and value[5] in (0, 1)
            ]
            for port, record in zip((4, 5), records):
                adg["connections"][str(next_connection)] = [
                    record[0], record[1], record[2],
                    record[3], record[4], port,
                ]
                next_connection += 1
    return VitraDesign(VitraSources(spec, adg, operations, base.axi))


class VitraBackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.design = VitraDesign.from_directory(
            ROOT / "cgra-mg" / "src" / "main" / "vitra_spec"
        )
        cls.fabric = cls.design.fabric_document()

    def test_fabric_is_complete_and_fingerprint_is_structural(self):
        document = self.fabric
        self.assertEqual(document["schema"], "cgra-fabric/1")
        self.assertEqual(document["meta"]["context_count"], 16)
        self.assertEqual(document["meta"]["fingerprint"], self.design.fingerprint)
        self.assertEqual(
            {item["attrs"]["kind"] for item in document["instances"]},
            {"gpe-compute", "gpe-input-mux", "gpe-delay", "gib-switch",
             "iob-memory", "iob-input-mux", "iob-delay"},
        )
        operations = {
            template["op"]
            for type_spec in document["types"].values()
            for template in type_spec["templates"]
            if template["role"] == "exec"
        }
        self.assertTrue({"ADD", "BFMUL16", "INTLV4", "DEINTLV4"} <= operations)
        self.assertTrue({"INPUT", "OUTPUT", "LOAD", "STORE"} <= operations)
        compute = _instance(document, "gpe-compute")
        vector = _template(document, compute, "INTLV4")
        self.assertEqual(
            vector["binds"],
            [
                {"name": name, "source": "node_parameter", "parameter": name}
                for name in (
                    "accInit", "accInterval", "accCycles", "accRepeats", "accSkipFirst"
                )
            ],
        )
        immediate = _template(document, compute, "ADD", ".imm0")
        self.assertEqual(
            immediate["binds"],
            [{"name": "imm0", "source": "node_literal"}],
        )
        shared_immediate = _template(document, compute, "ADD", ".imm0.imm1")
        self.assertEqual(
            shared_immediate["binds"],
            [{"name": "imm0_1", "source": "node_literal"}],
        )
        self.assertEqual(
            {item["bind"] for item in shared_immediate["immediates"]},
            {"imm0_1"},
        )
        memory = _instance(document, "iob-memory")
        load = _template(document, memory, "LOAD")
        self.assertTrue(load["binds"])
        self.assertTrue(all(
            bind == {
                "name": bind["name"],
                "source": "node_parameter",
                "parameter": bind["name"],
            }
            for bind in load["binds"]
        ))
        transport = document["transport"]["iobs"][memory["id"]]
        self.assertEqual(
            transport["accessible_banks"],
            self.design.adg["iob_to_spad_banks"][str(memory["attrs"]["iob_index"])],
        )
        self.assertTrue(any(
            template["outs"][0][1] == 1
            for type_spec in document["types"].values()
            for template in type_spec["templates"]
            if type_spec.get("attrs", {}).get("kind") == "gib-switch"
        ))
        structural = {
            key: value for key, value in document.items() if key not in ("meta", "tech")
        }
        canonical = json.dumps(
            structural, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        self.assertEqual(
            self.design.fingerprint,
            "sha256:" + hashlib.sha256(canonical.encode()).hexdigest(),
        )
        pins = {
            f"{instance['id']}.{resource['id']}"
            for instance in document["instances"]
            for resource in document["types"][instance["type"]]["resources"]
            if resource["kind"] == "pin"
        }
        connected = {pin for net in document["nets"] for pin in net["pins"]}
        self.assertEqual(pins, connected)

    def test_stale_generated_products_are_rejected(self):
        adg = deepcopy(self.design.adg)
        adg["cfg_spad_data_width"] = 32
        with self.assertRaisesRegex(FabricError, "stale VITRA ADG"):
            VitraSources(
                self.design.spec,
                adg,
                self.design.operations_document,
                self.design.axi,
            )
        spec = deepcopy(self.design.spec)
        spec["cgra_cfg_addr_width_align"] = spec["cgra_cfg_addr_width"] - 1
        with self.assertRaisesRegex(FabricError, "must cover"):
            VitraSources(
                spec,
                self.design.adg,
                self.design.operations_document,
                self.design.axi,
            )

    def test_scalar_and_vector_operations_lower_to_live_opcodes(self):
        compute = _instance(self.fabric, "gpe-compute")
        add = _template(self.fabric, compute, "ADD")
        add_program = self.design.lower_mapping(_mapping(self.design, [{
            "node": "n.add",
            "instance": compute["id"], "template": add["id"], "time": 0,
        }]))
        alu = self.design.config_field(compute["attrs"]["adg_id"], "ALU")
        self.assertEqual(alu.extract(add_program.block_value(alu.block)), 1)

        vector = _template(self.fabric, compute, "INTLV4")
        vector_program = self.design.lower_mapping(_mapping(self.design, [{
            "node": "n.vector",
            "instance": compute["id"],
            "template": vector["id"],
            "time": 2,
            "binds": {
                "accInit": "-3",
                "accInterval": "2",
                "accCycles": "8",
                "accRepeats": "1",
                "accSkipFirst": "0",
            },
        }], ii=2))
        block = vector_program.block_value(alu.block)
        self.assertEqual(alu.extract(block), 239)
        self.assertEqual(
            self.design.config_field(compute["attrs"]["adg_id"], "InitVal").extract(block),
            (1 << self.design.data_width) - 3,
        )
        self.assertEqual(
            self.design.config_field(compute["attrs"]["adg_id"], "WI").extract(block), 4
        )
        self.assertEqual(
            self.design.config_field(compute["attrs"]["adg_id"], "Latency").extract(block), 2
        )

    def test_memory_mapping_uses_deployment_and_native_address_generator(self):
        memory = _instance(self.fabric, "iob-memory")
        load = _template(self.fabric, memory, "LOAD")
        binds = {
            "memoryId": "7",
            "memorySizeBytes": "64",
            "memoryOffsetBytes": "16",
            "memoryStartOffsetBytes": "6",
            "stride0Bytes": "-2",
            "trip0": "4",
            "stride1Bytes": "0",
            "trip1": "0",
            "stride2Bytes": "0",
            "trip2": "0",
            "stride3Bytes": "0",
            "trip3": "0",
        }
        program = self.design.lower_mapping(
            _mapping(self.design, [{
                "node": "n.load",
                "instance": memory["id"], "template": load["id"], "time": 3,
                "binds": binds,
            }], [{
                "node": "n.load",
                "instance": memory["id"],
                "time": 3,
                "direction": "input",
            }], ii=2),
            deployment=VitraDeployment(memory_bases={7: 0x200}),
        )
        adg_id = memory["attrs"]["adg_id"]
        block = program.block_value(adg_id)
        self.assertEqual(
            self.design.config_field(adg_id, "BaseAddr").extract(block), 0x206 // 2
        )
        stride = self.design.config_field(adg_id, "Stride0")
        self.assertEqual(stride.extract(block), (1 << stride.width) - 1)
        self.assertEqual(self.design.config_field(adg_id, "Cycles0").extract(block), 4)
        self.assertEqual(self.design.config_field(adg_id, "II").extract(block), 2)
        self.assertEqual(self.design.config_field(adg_id, "Latency").extract(block), 3)
        self.assertEqual(self.design.config_field(adg_id, "IsStore").extract(block), 0)
        self.assertEqual(self.design.config_field(adg_id, "UseAddr").extract(block), 1)
        self.assertEqual(len(program.host_transfers), 1)
        transfer = program.host_transfers[0]
        self.assertEqual(transfer.node, "n.load")
        self.assertEqual(transfer.memory_id, 7)
        self.assertEqual(transfer.host_offset_bytes, 16)
        self.assertEqual(transfer.size_bytes, 64)
        self.assertEqual(transfer.direction, "input")
        self.assertEqual(transfer.scratchpad_base_bytes, 0x200)
        self.assertEqual(transfer.instance, memory["id"])
        self.assertEqual(transfer.time, 3)

        with self.assertRaisesRegex(FabricError, "deployment base.*memoryId 7"):
            self.design.lower_mapping(_mapping(self.design, [{
                "node": "n.load",
                "instance": memory["id"], "template": load["id"], "time": 3,
                "binds": binds,
            }], ii=2))
        with self.assertRaisesRegex(FabricError, "exactly one matching memory decision"):
            self.design.lower_mapping(
                _mapping(self.design, [{
                    "node": "n.load",
                    "instance": memory["id"], "template": load["id"], "time": 3,
                    "binds": binds,
                }], [{
                    "node": "n.load",
                    "instance": memory["id"],
                    "time": 3,
                    "direction": "output",
                }], ii=2),
                deployment=VitraDeployment(memory_bases={7: 0x200}),
            )
        accessible = set(
            self.fabric["transport"]["iobs"][memory["id"]]["accessible_banks"]
        )
        inaccessible = next(
            bank for bank in range(len(self.design.adg["iob_to_spad_banks"]))
            if bank not in accessible
        )
        with self.assertRaisesRegex(FabricError, "not accessible"):
            self.design.lower_mapping(
                _mapping(self.design, [{
                    "node": "n.load",
                    "instance": memory["id"], "template": load["id"], "time": 3,
                    "binds": binds,
                }], ii=2),
                deployment=VitraDeployment(memory_bases={
                    7: inaccessible * self.design.adg["iob_spad_bank_size"],
                }),
            )

    def test_later_tile_iob_uses_global_bank_identity_and_group_local_base(self):
        memory = next(
            item for item in self.fabric["instances"]
            if item["attrs"].get("kind") == "iob-memory"
            and item["attrs"]["tile"] == 1
            and item["attrs"]["iob_local_index"] == 0
        )
        self.assertEqual(memory["attrs"]["iob_index"], 4)
        self.assertEqual(
            self.fabric["transport"]["iobs"][memory["id"]]["accessible_banks"],
            [4, 5],
        )
        load = _template(self.fabric, memory, "LOAD")
        binds = {
            "memoryId": "9",
            "memorySizeBytes": "64",
            "memoryOffsetBytes": "32",
            "memoryStartOffsetBytes": "6",
            "stride0Bytes": "-2",
            "trip0": "4",
            "stride1Bytes": "0",
            "trip1": "0",
            "stride2Bytes": "0",
            "trip2": "0",
            "stride3Bytes": "0",
            "trip3": "0",
        }
        bank_size = self.design.adg["iob_spad_bank_size"]
        global_base = 4 * bank_size + 0x200
        program = self.design.lower_mapping(
            _mapping(self.design, [{
                "node": "n.later",
                "instance": memory["id"],
                "template": load["id"],
                "time": 5,
                "binds": binds,
            }], [{
                "node": "n.later",
                "instance": memory["id"],
                "time": 5,
                "direction": "input",
            }]),
            deployment=VitraDeployment(memory_bases={9: global_base}),
        )
        base = self.design.config_field(memory["attrs"]["adg_id"], "BaseAddr")
        self.assertEqual(base.extract(program.block_value(base.block)), 0x206 // 2)
        self.assertEqual(program.host_transfers[0].scratchpad_base_bytes, global_base)
        self.assertEqual(program.active_iobs, (4,))

    def test_config_entry_packing_uses_generated_data_and_aligned_address_widths(self):
        entries = (ConfigEntry(0xABC, 0xABCDE), ConfigEntry(0x123, 0x54321))
        words = pack_config_words(
            entries,
            word_width=64,
            data_width=20,
            address_width=12,
        )
        payload = (
            0xABCDE
            | (0xABC << 20)
            | (0x54321 << 32)
            | (0x123 << 52)
        )
        self.assertEqual(words, (payload,))

    def test_fifo_iob_mode_omits_delay_use_address_and_random_access_ops(self):
        design = _mode_design(self.design, 0)
        fabric = design.fabric_document()
        self.assertFalse(any(
            item["attrs"].get("kind") == "iob-delay"
            for item in fabric["instances"]
        ))
        memory = _instance(fabric, "iob-memory")
        type_spec = fabric["types"][memory["type"]]
        self.assertEqual(
            {template["op"] for template in type_spec["templates"]},
            {"INPUT", "OUTPUT"},
        )
        self.assertEqual(
            [resource["id"] for resource in type_spec["resources"]
             if resource["kind"] == "pin" and resource["id"].startswith("in")],
            ["in0"],
        )
        self.assertTrue(all(
            "native_use_addr" not in template["attrs"]
            for template in type_spec["templates"]
        ))
        input_template = _template(fabric, memory, "INPUT")
        binds = {
            "memoryId": "0",
            "memorySizeBytes": "2",
            "memoryOffsetBytes": "0",
            "memoryStartOffsetBytes": "0",
            "stride0Bytes": "0",
            "trip0": "0",
            "stride1Bytes": "0",
            "trip1": "0",
            "stride2Bytes": "0",
            "trip2": "0",
            "stride3Bytes": "0",
            "trip3": "0",
        }
        program = design.lower_mapping(
            _mapping(design, [{
                "node": "n.fifo",
                "instance": memory["id"],
                "template": input_template["id"],
                "time": 0,
                "binds": binds,
            }], [{
                "node": "n.fifo",
                "instance": memory["id"],
                "time": 0,
                "direction": "input",
            }]),
            deployment=VitraDeployment(memory_bases={0: 0}),
        )
        self.assertEqual(program.active_iobs, (0,))

    def test_conditional_iob_mode_derives_conditional_generated_operations(self):
        design = _mode_design(self.design, 2)
        fabric = design.fabric_document()
        memory = _instance(fabric, "iob-memory")
        type_spec = fabric["types"][memory["type"]]
        self.assertEqual(
            {template["op"] for template in type_spec["templates"]},
            {
                "INPUT", "OUTPUT", "LOAD", "STORE",
                "CINPUT", "COUTPUT", "CLOAD", "CSTORE",
            },
        )
        cstore = _template(fabric, memory, "CSTORE")
        self.assertEqual(len(cstore["ins"]), 3)

        binds = {
            "memoryId": "0",
            "memorySizeBytes": "2",
            "memoryOffsetBytes": "0",
            "memoryStartOffsetBytes": "0",
            "stride0Bytes": "0",
            "trip0": "0",
            "stride1Bytes": "0",
            "trip1": "0",
            "stride2Bytes": "0",
            "trip2": "0",
            "stride3Bytes": "0",
            "trip3": "0",
        }
        program = design.lower_mapping(
            _mapping(design, [{
                "node": "n.cstore",
                "instance": memory["id"],
                "template": cstore["id"],
                "time": 0,
                "binds": binds,
            }], [{
                "node": "n.cstore",
                "instance": memory["id"],
                "time": 0,
                "direction": "output",
            }]),
            deployment=VitraDeployment(memory_bases={0: 0}),
        )
        block = program.block_value(memory["attrs"]["adg_id"])
        self.assertEqual(
            design.config_field(memory["attrs"]["adg_id"], "IsStore").extract(block), 1
        )
        self.assertEqual(
            design.config_field(memory["attrs"]["adg_id"], "UseAddr").extract(block), 1
        )

    def test_axi_map_uses_live_controller_byte_addresses(self):
        expected = {
            "reg_cfg_base_addr_0": 0x00,
            "reg_cfg_base_addr_1": 0x04,
            "reg_cfg_num_0": 0x08,
            "reg_cfg_num_1": 0x0C,
            "reg_cfg_en_tile_0": 0x10,
            "reg_cfg_en": 0x14,
            "reg_exe_iob_ens_0": 0x18,
            "reg_exe_iob_ens_1": 0x1C,
            "reg_exe_tile_ens_0": 0x20,
            "reg_exe_start": 0x24,
            "reg_exe_done_0": 0x28,
        }
        self.assertEqual(
            {name: self.design.axi_register(name) for name in expected},
            expected,
        )

    def test_axi_lowering_matches_lsb_packed_config_controller_stream(self):
        compute = _instance(self.fabric, "gpe-compute")
        add = _template(self.fabric, compute, "ADD")
        program = self.design.lower_mapping(_mapping(self.design, [{
            "node": "n.add",
            "instance": compute["id"], "template": add["id"], "time": 0,
        }]))
        packed = 0
        data_width = self.design.config_data_width
        entry_width = data_width + self.design.config_addr_width_aligned
        for index, entry in enumerate(program.config_entries):
            packed |= (
                entry.data | (entry.address << data_width)
            ) << (entry_width * index)
        mask = (1 << self.design.config_spad_data_width) - 1
        expected_words = tuple(
            (packed >> offset) & mask
            for offset in range(
                0,
                entry_width * len(program.config_entries),
                self.design.config_spad_data_width,
            )
        )
        self.assertEqual(program.config_words, expected_words)
        self.assertEqual(program.axi_writes[0].address, self.design.config_memory_base)
        self.assertEqual(program.axi_writes[0].data, expected_words[0])
        registers = {write.address: write.value for write in program.axilite_writes}
        self.assertEqual(registers[self.design.axi_register("reg_cfg_base_addr_0")], 0)
        self.assertEqual(
            registers[self.design.axi_register("reg_cfg_num_0")],
            len(program.config_entries),
        )
        self.assertEqual(registers[self.design.axi_register("reg_cfg_en")], 1)

    def test_mapping_reader_rejects_malformed_package_before_ids(self):
        with self.assertRaisesRegex(FabricError, "unsupported mapping schema"):
            self.design.lower_mapping({"schema": "cgra-mapping/0"})
        compute = _instance(self.fabric, "gpe-compute")
        add = _template(self.fabric, compute, "ADD")
        with self.assertRaisesRegex(FabricError, "unsupported or missing fields"):
            self.design.lower_mapping(_mapping(self.design, [{
                "instance": compute["id"], "template": add["id"], "time": 0,
            }]))
        with self.assertRaisesRegex(FabricError, "does not match VITRA design"):
            self.design.lower_mapping(_mapping(
                self.design,
                [{"node": "n.bad", "instance": "not-an-instance", "template": "bad", "time": 0}],
                fabric="sha256:" + "0" * 64,
            ))
        with self.assertRaisesRegex(FabricError, "decimal string"):
            compute = _instance(self.fabric, "gpe-compute")
            vector = _template(self.fabric, compute, "INTLV4")
            self.design.lower_mapping(_mapping(self.design, [{
                "node": "n.vector",
                "instance": compute["id"], "template": vector["id"], "time": 0,
                "binds": {
                    "accInit": 0,
                    "accInterval": "1",
                    "accCycles": "1",
                    "accRepeats": "1",
                    "accSkipFirst": "0",
                },
            }]))

    def test_unsupported_operations_fail_explicitly(self):
        compute = _instance(self.fabric, "gpe-compute")
        with self.assertRaisesRegex(FabricError, "unsupported VITRA operation DIV"):
            self.design.operation_template(compute["id"], "DIV")
        with self.assertRaisesRegex(FabricError, "has no template DIV"):
            self.design.lower_mapping(_mapping(self.design, [{
                "node": "n.div",
                "instance": compute["id"], "template": "DIV", "time": 0,
            }]))


if __name__ == "__main__":
    unittest.main()
