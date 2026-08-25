# VITRA-CGRA Generator

This repository contains the Chipyard-based CGRA hardware generation flow used by VITRA-CGRA.

It is derived from the original [FDRA](https://github.com/yhqiu16/FDRA) project. The current tree keeps the FDRA RISC-V + CGRA foundation, but the active development focus is different: this version is maintained as the CGRA RTL / hardware generation side of the ADORA/CGRVOPT and AXI-CGRA workflow.

Related projects:

| Project | Role |
|--------|------|
| [VITRA-CGRA](https://github.com/MIONkb/VITRA-CGRA) | CGRA RTL / hardware generation, based on Chipyard. |
| [CGRA-Cocotb-Sim](https://github.com/theElysia/CGRA-Cocotb-Sim) | Cocotb-based simulation environment for AXI-CGRA. |
| [ADORA-Compiler](https://github.com/MIONkb/adora-compiler) | MLIR-based compiler flow used with this CGRA hardware. |

## Directory Layout

- `cgra-mg`: Chisel/Scala CGRA generator and VITRA architecture specification.
- `cgra-mg/src/main/scala/vitra/spec`: VITRA spec entry point and reference spec files.
- `scripts`: Helper scripts for setup and legacy build flows.
- `fpgaz7p-prototype`: FPGA prototype-related files.
- `legacy`: Historical or inherited FDRA materials kept for reference.

## How To Install

Place this repository under the Chipyard generator directory:

```text
<chipyard-root>/generators/fdra
```

Register the generator project in `<chipyard-root>/build.sbt`:

```scala
lazy val chipyard = (project in file("generators/chipyard"))
  .dependsOn(
    // other generator projects...
    fdra
  )

lazy val fdra = (project in file("generators/fdra/cgra-mg"))
  .dependsOn(testchipip, rocketchip)
  .settings(libraryDependencies ++= rocketLibDeps.value)
  .settings(chiselTestSettings)
  .settings(commonSettings)
```

Then run the setup helper from this repository:

```sh
cd <chipyard-root>/generators/fdra
./scripts/setup-paths.sh
```

After that, return to the Chipyard root before running sbt commands.

## Generate VITRA Verilog

Run `tram.vitra.VerilogGen` from the Chipyard root. The generator loads
`cgra-mg/src/main/vitra_spec/vitra_spec.json` before elaboration and writes the
matching `operations.json`, `vitra_cgra_adg.json`, and `axilite_spec.json` back
to that same directory.

```sh
cd <chipyard-root>
VITRA_SPEC_DIR="$PWD/generators/fdra/cgra-mg/src/main/vitra_spec" \
  sbt "project fdra; runMain tram.vitra.VerilogGen -td /path/to/output" -mem 4096
```

`VITRA_SPEC_DIR` is optional when the repository is installed at
`generators/fdra`; `-Dvitra.spec.dir=/absolute/path` is the equivalent JVM
property. The generator fails when the selected directory or source spec is
missing. `-td` controls only the Verilog destination, not the architecture
metadata destination.

## Modify The VITRA Spec

The authoritative architecture input is:

```text
cgra-mg/src/main/vitra_spec/vitra_spec.json
```

Edit that file, then rerun `tram.vitra.VerilogGen`. Do not edit generated
`operations.json`, `vitra_cgra_adg.json`, or `axilite_spec.json` independently:
the Grail backend validates them against the source spec and rejects stale
products.

The defaults and typed JSON loader live in
`cgra-mg/src/main/scala/vitra/spec/VitraSpec.scala`. Historical Scala examples
under `cgra-mg/src/main/scala/vitra/spec/references` can inform a new JSON spec,
but are not generator inputs.

## Grail Architecture Backend

`grail_backend` exports the complete schedulable VITRA data plane as
`cgra-fabric/1` and strictly lowers matching `cgra-mapping/1` packages through
the generated native configuration fields.

```sh
python3 -m grail_backend fabric /path/to/vitra-fabric.json
python3 -m grail_backend lower /path/to/mapping.json /path/to/native.json \
  --deployment /path/to/deployment.json
```

See [`doc/grail_backend.md`](doc/grail_backend.md) for resource boundaries,
semantic binds, deployment input, fingerprinting, and native AXI packing.

## Relationship To FDRA

This repository should not be read as a drop-in copy of the original FDRA documentation. The original FDRA flow included CGRA-MG, an LLVM/Polly-based App-Compiler, a CGRA-Compiler, benchmarks, and SoC application simulation scripts.

In this tree, the actively documented flow is the VITRA CGRA hardware generator under Chipyard. Some FDRA-derived directories and scripts remain for experiments or historical reference, but new users should start from `cgra-mg/src/main/vitra_spec/vitra_spec.json` and `tram.vitra.VerilogGen`.
