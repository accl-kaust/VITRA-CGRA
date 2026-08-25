"""Lossless cgra-fabric/1 composition from generated VITRA ADG subgraphs."""

import hashlib
import json
from collections import defaultdict

from .model import BitClaim, ConfigField, FabricError, RuntimeInstance


FABRIC_SCHEMA = "cgra-fabric/1"
MEMORY_BINDS = (
    "memoryId", "memorySizeBytes", "memoryOffsetBytes", "memoryStartOffsetBytes",
    "stride0Bytes", "trip0", "stride1Bytes", "trip1",
    "stride2Bytes", "trip2", "stride3Bytes", "trip3",
)
ACC_BINDS = ("accInit", "accInterval", "accCycles", "accRepeats", "accSkipFirst")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def parameter_bind(name):
    return {"name": name, "source": "node_parameter", "parameter": name}

def literal_bind(name):
    return {"name": name, "source": "node_literal"}

def decision_source(decision):
    return f"{decision.node}@{decision.instance}.{decision.template}"


def pin(name, width):
    return {"id": name, "kind": "pin", "width": width}


def internal(name):
    return {"id": name, "kind": "internal", "cap": 1}


def route(identifier, source, destination, delay, resource, native):
    return {
        "id": identifier,
        "role": "route",
        "op": "ROUTE",
        "ins": [[source, 0]],
        "outs": [[destination, delay]],
        "am": [{"res": resource, "n": 1, "at": 0}],
        "hop_weight": delay,
        "attrs": native,
    }


class FabricComposer:
    def __init__(self, sources):
        self.s = sources
        self.width = sources.adg["data_width"]
        self.types = {}
        self.instances = []
        self.runtime = {}
        self.nets = []
        self.boundary_inputs = defaultdict(list)
        self.boundary_outputs = {}
        self.pins = set()
        top_connections = list(sources.adg["connections"].values())
        live_outputs = {
            (block, 0)
            for block, instance in sources.top.items()
            if instance["type"] in ("GPE", "IOB")
        }
        gib_routes = defaultdict(lambda: defaultdict(set))
        for block, instance in sources.top.items():
            if instance["type"] != "GIB":
                continue
            mux_inputs = defaultdict(set)
            mux_outputs = {}
            for src_id, src_type, src_port, dst_id, dst_type, dst_port in sources.connections(block):
                if src_type == "This" and dst_type == "Muxn":
                    mux_inputs[dst_id].add(src_port)
                elif src_type == "Muxn" and dst_type == "This":
                    mux_outputs[src_id] = dst_port
                elif src_type == "This" and dst_type == "This":
                    gib_routes[block][dst_port].add(src_port)
            for mux, inputs in mux_inputs.items():
                if mux in mux_outputs:
                    gib_routes[block][mux_outputs[mux]].update(inputs)
        live_inputs = set()
        changed = True
        while changed:
            changed = False
            for connection in top_connections:
                source = (connection[0], connection[2])
                sink = (connection[3], connection[5])
                if source in live_outputs and sink not in live_inputs:
                    live_inputs.add(sink)
                    changed = True
            for block, outputs in gib_routes.items():
                for output, inputs in outputs.items():
                    key = (block, output)
                    if key not in live_outputs and any(
                        (block, source) in live_inputs for source in inputs
                    ):
                        live_outputs.add(key)
                        changed = True
        self.driven_inputs = live_inputs
        top_sources = {(connection[0], connection[2]) for connection in top_connections}
        self.consumed_outputs = live_outputs & top_sources

    @staticmethod
    def _type_id(spec):
        digest = hashlib.sha256(canonical(spec).encode()).hexdigest()[:12]
        kind = spec.get("attrs", {}).get("kind", "component").replace("-", "_")
        return f"vitra.{kind}.{digest}"

    def add_instance(self, identifier, spec, attrs, encoder, templates):
        type_id = self._type_id(spec)
        if type_id in self.types and self.types[type_id] != spec:
            raise FabricError(f"component type hash collision {type_id}")
        self.types[type_id] = spec
        self.instances.append({"id": identifier, "type": type_id, "attrs": attrs})
        self.runtime[identifier] = RuntimeInstance(
            type_id=type_id,
            templates={item["id"]: item for item in templates},
            encode=encoder,
            adg_id=attrs["adg_id"],
            tile=attrs["tile"],
            kind=attrs["kind"],
            iob_index=attrs.get("iob_index"),
        )
        for resource in spec["resources"]:
            if resource["kind"] == "pin":
                self.pins.add(f"{identifier}.{resource['id']}")
        return identifier

    def add_net(self, pins):
        unique = sorted(set(pins))
        if len(unique) < 2:
            raise FabricError(f"fabric net needs two pins, got {unique}")
        self.nets.append({"w": self.width, "pins": unique})

    def mux_layout(self, block, sink_type="DelayPipe"):
        sources = defaultdict(list)
        operands = {}
        for src_id, src_type, src_port, dst_id, dst_type, dst_port in self.s.connections(block):
            if src_type == "This" and dst_type == "Muxn":
                sources[dst_id].append((src_port, dst_port))
            elif src_type == "Muxn" and dst_type == sink_type:
                operands[src_id] = dst_port
        return sources, operands

    def delay_field(self, block, operand, operands):
        components = [
            component for component, (name, _, _) in self.s.fields[block].items()
            if name == "DelayPipe"
        ]
        if len(components) != 1:
            raise FabricError(f"ADG block {block} has {len(components)} DelayPipe fields")
        whole = self.s.component_field(block, components[0])
        if whole.width % operands:
            raise FabricError(f"ADG block {block} DelayPipe width does not divide operands")
        width = whole.width // operands
        return ConfigField(
            block,
            f"DelayPipe[{operand}]",
            whole.low + operand * width,
            whole.low + (operand + 1) * width - 1,
        )

    def add_mux_delay(self, family, top, common, attrs, *, with_delay=True):
        block = top["id"]
        operands = attrs["num_operands"]
        sink_type = "DelayPipe" if with_delay else "IOController"
        mux_sources, mux_operands = self.mux_layout(block, sink_type)
        mux_by_operand = {operand: mux for mux, operand in mux_operands.items()}
        if set(mux_by_operand) != set(range(operands)):
            raise FabricError(f"{family.upper()} {block} does not expose every operand mux")
        endpoints = {}
        for operand in range(operands):
            mux = mux_by_operand[operand]
            choices = sorted(
                choice for choice in mux_sources[mux]
                if (block, choice[0]) in self.driven_inputs
            )
            if not choices:
                raise FabricError(f"{family.upper()} {block} operand {operand} has no driven input")
            templates = [
                route(
                    f"in{raw}", f"in{raw}", "out", 0, "selector",
                    {"native_select": select},
                )
                for raw, select in choices
            ]
            field = self.s.component_field(block, mux)

            def encode_mux(decision, template, package, deployment, field=field):
                value = field.encode(template["attrs"]["native_select"])
                return (BitClaim(field, value, decision_source(decision)),)

            mux_id = f"{family}_{block}.input_mux_{operand}"
            self.add_instance(
                mux_id,
                {
                    "resources": [
                        *[pin(f"in{raw}", self.width) for raw, _ in choices],
                        pin("out", self.width),
                        internal("selector"),
                    ],
                    "templates": templates,
                    "attrs": {"kind": f"{family}-input-mux", "native_component": mux},
                },
                {
                    **common,
                    "kind": f"{family}-input-mux",
                    "operand": operand,
                    "native_component": mux,
                },
                encode_mux,
                templates,
            )
            for raw, _ in choices:
                self.boundary_inputs[(block, raw)].append(f"{mux_id}.in{raw}")
            if not with_delay:
                endpoints[operand] = mux_id
                continue
            field = self.delay_field(block, operand, operands)
            templates = [
                route(
                    f"delay_{delay}", "in", "out", delay, "delay",
                    {"native_delay": delay},
                )
                for delay in range(attrs["max_delay"] + 1)
            ]

            def encode_delay(decision, template, package, deployment, field=field):
                value = field.encode(template["attrs"]["native_delay"])
                return (BitClaim(field, value, decision_source(decision)),)

            delay_id = f"{family}_{block}.delay_{operand}"
            endpoints[operand] = self.add_instance(
                delay_id,
                {
                    "resources": [pin("in", self.width), pin("out", self.width), internal("delay")],
                    "templates": templates,
                    "attrs": {"kind": f"{family}-delay", "max_delay": attrs["max_delay"]},
                },
                {
                    **common,
                    "kind": f"{family}-delay",
                    "operand": operand,
                },
                encode_delay,
                templates,
            )
            self.add_net([f"{mux_id}.out", f"{delay_id}.in"])
        return mux_by_operand, endpoints

    def compose_gpe(self, top, attrs, common):
        block = top["id"]
        operands = attrs["num_operands"]
        muxes, delays = self.add_mux_delay("gpe", top, common, attrs)
        templates = []
        for name in attrs["operations"]:
            operation = self.s.operations[name]
            arity = operation["numOperands"]
            if arity > operands:
                raise FabricError(f"GPE {block} operation {name} exceeds physical operands")
            for immediate_mask in range(1 << arity):
                immediates = [index for index in range(arity) if immediate_mask & (1 << index)]
                suffix = "" if not immediates else "." + ".".join(f"imm{i}" for i in immediates)
                immediate_bind = (
                    "imm" + "_".join(str(index) for index in immediates)
                    if immediates else None
                )
                template = {
                    "id": name + suffix,
                    "role": "exec",
                    "op": name,
                    "ins": [[f"in{i}", 0] for i in range(arity)],
                    "outs": [["out0", operation["latency"]]],
                    "am": [{"res": "compute", "n": 1, "at": 0}],
                    "attrs": {
                        "native_opc": operation["OPC"],
                        "declared_results": operation["numRes"],
                        "native_results": 1,
                        "immediate_operands": immediates,
                        "accumulative": bool(operation["accumulative"]),
                        "immediate_bind": immediate_bind,
                    },
                }
                if operation["commutative"] and arity > 1:
                    template["sym"] = [[f"in{i}" for i in range(arity)]]
                binds = (
                    [parameter_bind(bind) for bind in ACC_BINDS]
                    if operation["accumulative"] else []
                )
                if immediate_bind:
                    binds.append(literal_bind(immediate_bind))
                if binds:
                    template["binds"] = binds
                if immediates:
                    template["immediates"] = [
                        {"input": f"in{i}", "bind": immediate_bind} for i in immediates
                    ]
                templates.append(template)
        constant_select_by_mux = {}
        for _, src_type, _, dst_id, dst_type, dst_port in self.s.connections(block):
            if src_type == "Const" and dst_type == "Muxn":
                if dst_id in constant_select_by_mux:
                    raise FabricError(f"GPE {block} mux {dst_id} has multiple constant inputs")
                constant_select_by_mux[dst_id] = dst_port
        if any(mux not in constant_select_by_mux for mux in muxes.values()):
            raise FabricError(f"GPE {block} does not connect Const to every operand mux")
        constant_selects = {
            operand: constant_select_by_mux[mux] for operand, mux in muxes.items()
        }
        alu = self.s.named_field(block, "ALU")
        constant = self.s.named_field(block, "Const")
        mux_fields = {i: self.s.component_field(block, muxes[i]) for i in range(operands)}
        delay_fields = {i: self.delay_field(block, i, operands) for i in range(operands)}
        acc_fields = {
            semantic: self.s.named_field(block, native)
            for semantic, native in (
                ("accInit", "InitVal"),
                ("accInterval", "WI"),
                ("accCycles", "Cycles"),
                ("accRepeats", "Repeats"),
                ("accSkipFirst", "SkipFirst"),
            )
        }
        latency = self.s.named_field(block, "Latency")

        def encode_compute(decision, template, package, deployment):
            source = decision_source(decision)
            claims = [BitClaim(alu, alu.encode(template["attrs"]["native_opc"]), source)]
            for operand in template["attrs"]["immediate_operands"]:
                value = decision.binds[template["attrs"]["immediate_bind"]]
                claims += [
                    BitClaim(constant, constant.encode(value, signed=value < 0), source),
                    BitClaim(
                        mux_fields[operand],
                        mux_fields[operand].encode(constant_selects[operand]),
                        source,
                    ),
                    BitClaim(delay_fields[operand], delay_fields[operand].encode(0), source),
                ]
            if template["attrs"]["accumulative"]:
                values = decision.binds
                native = {
                    "accInit": values["accInit"],
                    "accInterval": values["accInterval"] * package.ii,
                    "accCycles": values["accCycles"],
                    "accRepeats": values["accRepeats"],
                    "accSkipFirst": values["accSkipFirst"],
                }
                for name, value in native.items():
                    claims.append(BitClaim(
                        acc_fields[name],
                        acc_fields[name].encode(value, signed=name == "accInit" and value < 0),
                        source,
                    ))
                claims.append(BitClaim(latency, latency.encode(decision.time), source))
            return tuple(claims)

        compute_id = f"gpe_{block}.compute"
        self.add_instance(
            compute_id,
            {
                "resources": [
                    *[pin(f"in{i}", self.width) for i in range(operands)],
                    pin("out0", self.width),
                    internal("compute"),
                ],
                "templates": templates,
                "attrs": {"kind": "gpe-compute", "operations": list(attrs["operations"])},
            },
            {**common, "kind": "gpe-compute"},
            encode_compute,
            templates,
        )
        for operand, delay_id in delays.items():
            self.add_net([f"{delay_id}.out", f"{compute_id}.in{operand}"])
        self.boundary_outputs[(block, 0)] = f"{compute_id}.out0"

    def compose_iob(self, top, attrs, common):
        block = top["id"]
        global_iob_index = self.s.global_iob_index(top)
        common = {
            **common,
            "iob_index": global_iob_index,
            "iob_local_index": top["iob_index"],
        }
        operands = attrs["num_operands"]
        mode = attrs["iob_mode"]
        has_delay = mode != 0
        _, endpoints = self.add_mux_delay(
            "iob", top, common, attrs, with_delay=has_delay
        )
        operation_names = self.s.iob_operations(mode)
        templates = []
        for name in operation_names:
            operation = self.s.operations[name]
            if operation["numOperands"] > operands or operation["numRes"] > 1:
                raise FabricError(
                    f"generated IOB mode {mode} cannot implement operation {name}"
                )
            native = {
                "native_is_store": int(
                    name in ("OUTPUT", "STORE", "COUTPUT", "CSTORE")
                ),
                "direction": (
                    "input" if name in ("INPUT", "LOAD", "CINPUT", "CLOAD")
                    else "output"
                ),
            }
            if mode != 0:
                native["native_use_addr"] = int(
                    name in ("LOAD", "STORE", "CLOAD", "CSTORE")
                )
            templates.append({
                "id": name,
                "role": "exec",
                "op": name,
                "ins": [[f"in{i}", 0] for i in range(operation["numOperands"])],
                "outs": [["out0", operation["latency"]]] if operation["numRes"] else [],
                "am": [{"res": "controller", "n": 1, "at": 0}],
                "binds": [parameter_bind(bind) for bind in MEMORY_BINDS],
                "attrs": native,
            })
        field_names = [
            "BaseAddr", "Stride0", "Cycles0", "Stride1", "Cycles1",
            "Stride2", "Cycles2", "Stride3", "Cycles3", "II", "Latency",
            "IsStore",
        ]
        if mode != 0:
            field_names.append("UseAddr")
        fields = {name: self.s.named_field(block, name) for name in field_names}
        data_bytes = self.width // 8

        def encode_memory(decision, template, package, deployment):
            source = decision_source(decision)
            values = decision.binds
            memory_id = values["memoryId"]
            size = values["memorySizeBytes"]
            host_offset = values["memoryOffsetBytes"]
            start_offset = values["memoryStartOffsetBytes"]
            if memory_id < 0 or host_offset < 0 or start_offset < 0 or size <= 0:
                raise FabricError(
                    f"{source}: memoryId and offsets must be nonnegative; size must be positive"
                )
            strides = [values[f"stride{i}Bytes"] for i in range(4)]
            trips = [values[f"trip{i}"] for i in range(4)]
            if any(trip < 0 for trip in trips):
                raise FabricError(f"{source}: memory trips must be nonnegative")
            if (
                host_offset % data_bytes
                or start_offset % data_bytes
                or any(stride % data_bytes for stride in strides)
            ):
                raise FabricError(
                    f"{source}: memory offsets and strides must align to {data_bytes} bytes"
                )
            low = start_offset + sum(
                min(0, stride * (trip - 1))
                for stride, trip in zip(strides, trips) if trip > 0
            )
            high = start_offset + sum(
                max(0, stride * (trip - 1))
                for stride, trip in zip(strides, trips) if trip > 0
            )
            if low < 0 or high + data_bytes > size:
                raise FabricError(f"{source}: access pattern exceeds declared memory region")
            scratchpad_base = deployment.base(memory_id)
            bank_size = self.s.adg["iob_spad_bank_size"]
            accessible = set(self.s.adg["iob_to_spad_banks"][str(global_iob_index)])
            first_bank = scratchpad_base // bank_size
            last_bank = (scratchpad_base + size - 1) // bank_size
            if not set(range(first_bank, last_bank + 1)) <= accessible:
                raise FabricError(
                    f"{source}: relocation range is not accessible to IOB {global_iob_index}"
                )
            group_base = min(accessible) * bank_size
            base_bytes = scratchpad_base - group_base + start_offset
            if base_bytes % data_bytes:
                raise FabricError(f"{source}: relocated base must align to {data_bytes} bytes")
            claims = [
                BitClaim(fields["BaseAddr"], fields["BaseAddr"].encode(base_bytes // data_bytes), source),
                BitClaim(fields["II"], fields["II"].encode(package.ii), source),
                BitClaim(fields["Latency"], fields["Latency"].encode(decision.time), source),
                BitClaim(fields["IsStore"], fields["IsStore"].encode(template["attrs"]["native_is_store"]), source),
            ]
            if "UseAddr" in fields:
                claims.append(BitClaim(
                    fields["UseAddr"],
                    fields["UseAddr"].encode(template["attrs"]["native_use_addr"]),
                    source,
                ))
            for index, (stride, trip) in enumerate(zip(strides, trips)):
                field = fields[f"Stride{index}"]
                claims.append(BitClaim(field, field.encode(stride // data_bytes, signed=True), source))
                field = fields[f"Cycles{index}"]
                claims.append(BitClaim(field, field.encode(trip), source))
            return tuple(claims)

        memory_id = f"iob_{block}.memory"
        self.add_instance(
            memory_id,
            {
                "resources": [
                    *[pin(f"in{i}", self.width) for i in range(operands)],
                    pin("out0", self.width),
                    internal("controller"),
                ],
                "templates": templates,
                "attrs": {
                    "kind": "iob-memory",
                    "mode": mode,
                    "operations": list(operation_names),
                },
            },
            {**common, "kind": "iob-memory"},
            encode_memory,
            templates,
        )
        for operand, endpoint in endpoints.items():
            self.add_net([f"{endpoint}.out", f"{memory_id}.in{operand}"])
        self.boundary_outputs[(block, 0)] = f"{memory_id}.out0"

    def compose_gib(self, top, attrs, common):
        block = top["id"]
        mux_sources = defaultdict(list)
        mux_outputs = {}
        direct = []
        for src_id, src_type, src_port, dst_id, dst_type, dst_port in self.s.connections(block):
            if src_type == "This" and dst_type == "Muxn":
                mux_sources[dst_id].append((src_port, dst_port))
            elif src_type == "Muxn" and dst_type == "This":
                mux_outputs[src_id] = dst_port
            elif src_type == "This" and dst_type == "This":
                direct.append((src_port, dst_port))
        paths = defaultdict(list)
        for mux, choices in mux_sources.items():
            if mux not in mux_outputs:
                raise FabricError(f"GIB {block} mux {mux} lacks output")
            field = self.s.component_field(block, mux)
            for source, select in choices:
                paths[mux_outputs[mux]].append((source, select, field))
        for source, output in direct:
            paths[output].append((source, None, None))
        ipin_count = sum(
            value for name, value in attrs["num_iopin_list"].items() if name.startswith("ipin_")
        )
        track_outputs = attrs["num_output"] - ipin_count
        for output in range(attrs["num_output"]):
            if (block, output) not in self.consumed_outputs:
                continue
            choices = sorted(
                choice for choice in paths[output]
                if (block, choice[0]) in self.driven_inputs
            )
            if not choices:
                raise FabricError(f"GIB {block} output {output} has no driven route")
            registered = bool(attrs["track_reged"] and output < track_outputs)
            templates = [
                route(
                    f"in{source}", f"in{source}", "out", int(registered), "switch",
                    {"native_select": select, "configured": field is not None},
                )
                for source, select, field in choices
            ]
            route_fields = {source: field for source, _, field in choices}
            selections = {source: select for source, select, _ in choices}

            def encode_switch(
                decision, template, package, deployment,
                route_fields=route_fields, selections=selections,
            ):
                source_port = int(template["id"][2:])
                field = route_fields[source_port]
                if field is None:
                    return ()
                return (BitClaim(
                    field,
                    field.encode(selections[source_port]),
                    decision_source(decision),
                ),)

            identifier = f"gib_{block}.out_{output}"
            self.add_instance(
                identifier,
                {
                    "resources": [
                        *[pin(f"in{source}", self.width) for source, _, _ in choices],
                        pin("out", self.width),
                        internal("switch"),
                    ],
                    "templates": templates,
                    "attrs": {"kind": "gib-switch", "registered": registered},
                },
                {**common, "kind": "gib-switch", "output": output, "registered": registered},
                encode_switch,
                templates,
            )
            for source, _, _ in choices:
                self.boundary_inputs[(block, source)].append(f"{identifier}.in{source}")
            self.boundary_outputs[(block, output)] = f"{identifier}.out"

    def compose(self, context_count):
        for top in sorted(self.s.top.values(), key=lambda item: item["id"]):
            block = top["id"]
            attrs = self.s.modules[block]["attributes"]
            common = {
                "adg_id": block,
                "cfg_blk_index": top["cfg_blk_index"],
                "module_id": top["module_id"],
                "tile": top["tile"],
                "x": top["x"],
                "y": top["y"],
            }
            if top["type"] == "GPE":
                self.compose_gpe(top, attrs, common)
            elif top["type"] == "IOB":
                self.compose_iob(top, attrs, common)
            elif top["type"] == "GIB":
                self.compose_gib(top, attrs, common)
            else:
                raise FabricError(f"unsupported generated ADG type {top['type']}")
        grouped = defaultdict(set)
        for _, connection in sorted(self.s.adg["connections"].items(), key=lambda item: int(item[0])):
            src_id, _, src_port, dst_id, _, dst_port = connection
            source = self.boundary_outputs.get((src_id, src_port))
            sinks = self.boundary_inputs.get((dst_id, dst_port))
            if source is None or not sinks:
                continue
            grouped[source].update(sinks)
        for source, sinks in sorted(grouped.items()):
            self.add_net([source, *sinks])
        counts = defaultdict(int)
        for net in self.nets:
            for item in net["pins"]:
                counts[item] += 1
        missing = sorted(self.pins - set(counts))
        repeated = sorted(item for item, count in counts.items() if count != 1)
        if missing or repeated:
            raise FabricError(f"generated ADG violates one-net pin law; missing={missing}, repeated={repeated}")
        source_hashes = {
            name: "sha256:" + hashlib.sha256(canonical(document).encode()).hexdigest()
            for name, document in (
                ("spec", self.s.spec),
                ("adg", self.s.adg),
                ("operations", self.s.operations_document),
                ("axi", self.s.axi),
            )
        }
        iobs = {
            item["id"]: {
                "tile": item["attrs"]["tile"],
                "iob_index": item["attrs"]["iob_index"],
                "adg_id": item["attrs"]["adg_id"],
                "accessible_banks": list(self.s.adg["iob_to_spad_banks"][
                    str(item["attrs"]["iob_index"])
                ]),
            }
            for item in self.instances if item["attrs"]["kind"] == "iob-memory"
        }
        document = {
            "schema": FABRIC_SCHEMA,
            "meta": {
                "generator": "tram.vitra.VerilogGen",
                "name": "vitra-cgra",
                "context_count": context_count,
                "data_width": self.width,
                "source_hashes": source_hashes,
            },
            "types": dict(sorted(self.types.items())),
            "instances": sorted(self.instances, key=lambda item: item["id"]),
            "nets": sorted(self.nets, key=lambda item: tuple(item["pins"])),
            "attrs": {
                "context_count": context_count,
                "data_width": self.width,
                "cfg_data_width": self.s.adg["cfg_data_width"],
                "cfg_addr_width": self.s.adg["cfg_addr_width"],
                "cfg_blk_offset": self.s.adg["cfg_blk_offset"],
            },
            "transport": {
                "bank_size_bytes": self.s.adg["iob_spad_bank_size"],
                "iobs": dict(sorted(iobs.items())),
            },
            "grid": {
                "rows": self.s.adg["tile_num_row"],
                "cols": self.s.adg["tile_num_col"],
                "tiles": self.s.adg["cgra_tile_num"],
                "topology": "VITRA MultiTileCGRA",
            },
        }
        return document, self.runtime
