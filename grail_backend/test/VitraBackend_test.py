from copy import deepcopy
import hashlib
import json
import unittest
from pathlib import Path

from grail_backend import FabricError, VitraDeployment, VitraDesign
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
        for index, entry in enumerate(program.config_entries):
            packed |= (entry.data | (entry.address << 32)) << (48 * index)
        mask = (1 << self.design.config_spad_data_width) - 1
        expected_words = tuple(
            (packed >> offset) & mask
            for offset in range(
                0, 48 * len(program.config_entries), self.design.config_spad_data_width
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
