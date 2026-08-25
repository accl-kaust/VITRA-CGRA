"""Emit VITRA cgra-fabric/1 or lower cgra-mapping/1 to native writes."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from . import FabricError, VitraDeployment, VitraDesign


DEFAULT_SPEC_DIR = Path(__file__).resolve().parents[1] / "cgra-mg" / "src" / "main" / "vitra_spec"


def _deployment(path):
    if path is None:
        return VitraDeployment()
    with Path(path).open(encoding="utf-8") as stream:
        document = json.load(stream)
    if not isinstance(document, dict) or set(document) != {"memory_bases"}:
        raise FabricError("deployment must contain exactly memory_bases")
    raw = document["memory_bases"]
    if not isinstance(raw, dict):
        raise FabricError("deployment.memory_bases must be an object")
    bases = {}
    for memory_id, base in raw.items():
        if (
            not isinstance(memory_id, str)
            or not memory_id.isascii()
            or not memory_id.isdecimal()
            or isinstance(base, bool)
            or not isinstance(base, int)
            or base < 0
        ):
            raise FabricError("deployment memory IDs must be decimal keys with nonnegative bases")
        bases[int(memory_id, 10)] = base
    return VitraDeployment(bases)


def _native_document(program):
    return {
        "schema": "vitra-native-config/1",
        "fabric": program.fabric,
        "ii": program.ii,
        "context_capacity": program.context_capacity,
        "config_entries": [asdict(item) for item in program.config_entries],
        "config_words": [str(item) for item in program.config_words],
        "axi_writes": [
            {"address": item.address, "data": str(item.data), "strobe": item.strobe}
            for item in program.axi_writes
        ],
        "axilite_writes": [asdict(item) for item in program.axilite_writes],
        "active_tiles": list(program.active_tiles),
        "active_iobs": list(program.active_iobs),
        "host_transfers": [asdict(item) for item in program.host_transfers],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m grail_backend")
    parser.add_argument("--spec-dir", type=Path, default=DEFAULT_SPEC_DIR)
    commands = parser.add_subparsers(dest="command", required=True)
    fabric = commands.add_parser("fabric", help="emit cgra-fabric/1")
    fabric.add_argument("output", type=Path)
    lower = commands.add_parser("lower", help="lower cgra-mapping/1")
    lower.add_argument("mapping", type=Path)
    lower.add_argument("output", type=Path)
    lower.add_argument("--deployment", type=Path)
    args = parser.parse_args(argv)
    design = VitraDesign.from_directory(args.spec_dir)
    if args.command == "fabric":
        design.write_fabric(args.output)
    else:
        program = design.lower_mapping(
            args.mapping,
            deployment=_deployment(args.deployment),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as stream:
            json.dump(_native_document(program), stream, indent=2, sort_keys=True)
            stream.write("\n")


if __name__ == "__main__":
    main()
