"""Replay a nonlinear consistency report without replacing historical results."""

import argparse
import json
from pathlib import Path

from examples.modeling.execution_consistency_study import audit
from space_env.simulation.snapshot import atomic_write, canonical_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new audit output")
    result = audit(json.loads(args.report.read_text()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(args.output, canonical_json(result))
    print(canonical_json(result))


if __name__ == "__main__":
    main()
