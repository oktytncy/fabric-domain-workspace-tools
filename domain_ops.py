import argparse
import sys

from deassign_workspaces_from_domains import main as deassign_main
from reassign_workspaces_to_domains import main as reassign_main


def run_operation(operation: str) -> int:
    if operation == "deassign":
        deassign_main()
        return 0

    if operation == "reassign":
        reassign_main()
        return 0

    if operation == "both":
        deassign_main()
        reassign_main()
        return 0

    raise ValueError(f"Unknown operation: {operation}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Fabric domain operations from a single Python entrypoint."
    )
    parser.add_argument(
        "operation",
        choices=["deassign", "reassign", "both"],
        help="Operation to run",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    return run_operation(args.operation)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Cancelled by user")
        raise SystemExit(130)
