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
- every generated IOB input mux, optional operand delay, and affine memory controller;
- every live GIB output mux as an independent switch;
- the hardware register on generated registered GIB track outputs;
- exact live top-level ADG fanout nets.

Generated boundary links that have no internally reachable driver or sink are
not schedulable data-plane resources and are excluded by a fixed-point
reachability analysis.

Component IDs and template IDs are deterministic and target-issued. Every pin
must belong to exactly one fabric net. Controllers, scratchpad allocation,
configuration addresses, packed configuration data, and launch policy are not
schedulable resources. The target-owned `transport` metadata records each IOB's
generated accessible scratchpad-bank set and the generated bank size; it does
not expose controllers or configuration bits as fabric resources.

An IOB's ADG index is tile-local. The backend issues one global identity as
`tile * iobs_per_tile + local_index` and uses it for transport banks, execution
masks, and native-image metadata.

VITRA's ALU exposes one native result even where an operation record describes
multiple logical results. The fabric therefore exposes the one physical output;
semantic decomposition remains Grail's responsibility. IOB resources follow
their generated mode: FIFO exposes `INPUT`/`OUTPUT` without delay or `UseAddr`,
SRAM adds delay plus `LOAD`/`STORE`, and conditional mode also exposes generated
`CINPUT`/`COUTPUT`/`CLOAD`/`CSTORE`. An operation absent from the generated
operation set fails explicitly.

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


Affine generated IOB templates require:

- `memoryId`, `memorySizeBytes`, and host `memoryOffsetBytes`;
- `memoryStartOffsetBytes`, the canonical `LSstart - memoryOffsetBytes`;
- `stride0Bytes` through `stride3Bytes`;
- `trip0` through `trip3`.

The backend converts byte strides to native data-word strides, programs `tripN`
directly into native `CyclesN`, uses package `ii`, and uses the committed absolute
decision time for native latency. It never reconstructs the start offset from
strides. The independently supplied start offset and pattern are checked against
the declared region. Deployment bases and host-transfer addresses are global
scratchpad byte addresses. Native `BaseAddr` is relative to the first bank in
the selected IOB's generated accessible group, plus
`memoryStartOffsetBytes`. `memoryOffsetBytes` is preserved in the emitted
host-transfer record rather than folded into `BaseAddr`. Each `mapping.io` entry
must match exactly one memory decision by node, instance, absolute time, and
direction. Address-based operations set generated `UseAddr` when that field
exists; FIFO mode neither reads nor advertises the absent field. Store-like
operations set `IsStore`.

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
bases. Every used memory ID needs a base; omission fails lowering. The complete
relocated region must lie in banks generated as accessible to its selected IOB.
The native image emits one target-owned host-transfer record per memory
decision, preserving its DFG node, memory ID, host offset, byte size, direction,
scratchpad base, IOB instance, and absolute time.

Native configuration claims are merged by `(block, bit)`. Conflicting decisions
fail instead of using decision order. Configuration words use the generated
data width and native address `(cfg_blk_index << cfg_blk_offset) | word`. Each
controller entry is `{aligned-address, data}` at the generated aligned address
and data widths. Entries are packed continuously, least-significant entry
first, into the generated configuration scratchpad word width. Full-AXI writes
begin at generated `cfgmem_baseaddr`.
Generated AXI-Lite writes set configuration base, entry count, active tile mask,
and configuration enable. Register addresses are byte addresses derived from
the live controller's four-byte register stride (`0x00`, `0x04`, ...), not
unscaled register indices.

This packing follows `ConfigController.scala` and `VitraCGRAController.scala`.
The historical compiler's `configuration.cpp` and the public
[ADORA compiler](https://github.com/MIONkb/adora-compiler) confirm semantic field
use; the public
[CGRA Cocotb simulator](https://github.com/theElysia/CGRA-Cocotb-Sim) confirms
the current 32-data + 16-aligned-address controller stream and AXI register
protocol. Live VITRA Scala and its generated metadata remain authoritative.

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
