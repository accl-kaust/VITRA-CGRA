# VITRA Grail Backend

`grail_backend` is the target-owned boundary between VITRA hardware and Grail.
It emits `cgra-fabric/1`, strictly reads `cgra-mapping/1`, and lowers committed
symbolic decisions through VITRA's generated configuration fields. Grail never
needs VITRA configuration addresses or bit layouts.

## Architecture Authority

`tram.vitra.VerilogGen` loads
`cgra-mg/src/main/vitra_spec/vitra_spec.json` before elaboration. It owns four
co-located architecture products:

- `vitra_spec.json`: architecture source;
- `operations.json`: native operation names, arities, latencies, and opcodes;
- `vitra_cgra_adg.json`: native instances, internal connectivity, and named
  configuration ranges;
- `axilite_spec.json`: generated controller register map and configuration
  scratchpad base.

Set the source directory with `VITRA_SPEC_DIR` or the JVM property
`vitra.spec.dir`. The repository installation path is used otherwise. Missing
inputs fail generation. The backend checks generator-dependent widths, geometry,
instance counts, IOB bank ownership, configuration scratchpad geometry, and AXI
registers before emitting a fabric; stale checked metadata is rejected.

The structural fingerprint is SHA-256 over the emitted fabric excluding `meta`
and `tech`. A mapping is accepted only when its fingerprint and declared context
capacity exactly match.

## Schedulable Fabric

The fabric contains only the VITRA data plane:

- every GPE input mux as an independently selected route;
- every GPE operand delay as delay choices `0..max_delay`;
- every GPE compute unit with all generated operations and native latency;
- every IOB input mux, operand delay, and affine memory controller;
- every live GIB output mux as an independent switch;
- the hardware register on generated registered GIB track outputs;
- exact live top-level ADG fanout nets.

Generated boundary links that have no internally reachable driver or sink are
not schedulable data-plane resources and are excluded by a fixed-point
reachability analysis.

Component IDs and template IDs are deterministic and target-issued. Every pin
must belong to exactly one fabric net. Controllers, scratchpad allocation,
configuration addresses, packed configuration data, transport, and launch
policy stay outside the fabric document.

VITRA's ALU exposes one native result even where an operation record describes
multiple logical results. The fabric therefore exposes the one physical output;
semantic decomposition remains Grail's responsibility. An operation absent from
the generated operation set fails explicitly.

## Semantic Binds

Direct bind declarations use only the current object ABI. There is no legacy
string form and no fallback:

```json
{"name":"memoryId","source":"node_parameter","parameter":"memoryId"}
```

An operand immediate is declared as a node literal:

```json
{"name":"imm0","source":"node_literal"}
```

`cgra-mapping/1` decisions still carry bind values as name-to-decimal-string
objects. The backend parses them strictly as arbitrary-size signed integers.
Every decision also requires `node`, Grail's stable pre-mapping DFG node ID.
Execution decisions name the mapped node; route and storage decisions name the
logical source/value owner. The reader has no node-less compatibility path.


Affine IOB templates (`INPUT`, `OUTPUT`, `LOAD`, and `STORE`) require:

- `memoryId`, `memorySizeBytes`, and host `memoryOffsetBytes`;
- `memoryStartOffsetBytes`, the canonical `LSstart - memoryOffsetBytes`;
- `stride0Bytes` through `stride3Bytes`;
- `trip0` through `trip3`.

The backend converts byte strides to native data-word strides, programs `tripN`
directly into native `CyclesN`, uses package `ii`, and uses the committed absolute
decision time for native latency. It never reconstructs the start offset from
strides. The independently supplied start offset and pattern are checked against
the declared region, and native `BaseAddr` is the deployment relocation plus
`memoryStartOffsetBytes`. `memoryOffsetBytes` remains the host-transfer pointer
offset. `INPUT` and `OUTPUT` clear `UseAddr`; `LOAD` and `STORE` set it.
Store-like operations set `IsStore`.

Accumulative/vector templates require `accInit`, `accInterval`, `accCycles`,
`accRepeats`, and `accSkipFirst`. Native `WI` is `accInterval * mapping.ii`;
`Latency` is the committed absolute decision time.

## Deployment And Native Image

Memory relocation is deployment-owned, not inferred from a packed
configuration. A deployment file is:

```json
{
  "memory_bases": {
    "0": 0,
    "1": 16384
  }
}
```

Keys are Grail's deterministic `memoryId` values and values are scratchpad byte
bases. Every used memory ID needs a base; omission fails lowering.

Native configuration claims are merged by `(block, bit)`. Conflicting decisions
fail instead of using decision order. Touched 32-bit configuration words use the
native address `(cfg_blk_index << cfg_blk_offset) | word`. Each controller entry
is the 48-bit value `{address[15:0], data[31:0]}` and entries are packed
continuously, least-significant entry first, into the generated configuration
scratchpad word width. Full-AXI writes begin at generated `cfgmem_baseaddr`.
Generated AXI-Lite writes set configuration base, entry count, active tile mask,
and configuration enable.

This packing follows `ConfigController.scala` and `VitraCGRAController.scala`.
The historical compiler's `configuration.cpp` and the public
[ADORA compiler](https://github.com/MIONkb/adora-compiler) confirm semantic field
use; the public
[CGRA Cocotb simulator](https://github.com/theElysia/CGRA-Cocotb-Sim) confirms
the 48-bit controller stream and AXI register protocol. Live VITRA Scala and its
generated metadata remain authoritative.

## Commands

Emit the fabric:

```sh
python3 -m grail_backend fabric /path/to/vitra-fabric.json
```

Lower a mapping:

```sh
python3 -m grail_backend lower /path/to/mapping.json /path/to/vitra-native.json \
  --deployment /path/to/deployment.json
```

Select a different generated source directory by placing
`--spec-dir /absolute/path` before the subcommand.
