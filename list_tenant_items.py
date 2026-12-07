import argparse
from collections import Counter
from pathlib import Path

import pandas as pd

from fabric_domain_common import FabricClient, load_config


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="List all Fabric items visible across tenant workspaces."
    )
    parser.add_argument(
        "--output",
        default="reports/tenant_items.csv",
        help="CSV file path for the exported item inventory.",
    )
    parser.add_argument(
        "--continue-on-error",
        action="store_true",
        help="Keep scanning other workspaces if one workspace item listing fails.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_config()

    client = FabricClient(
        tenant_id=cfg["tenant_id"],
        client_id=cfg["client_id"],
        client_secret=cfg["client_secret"],
        request_timeout_seconds=cfg["request_timeout_seconds"],
        auth_mode=cfg["auth_mode"],
    )

    print("Fetching tenant workspaces...")
    workspaces = client.list_admin_workspaces()
    print(f"Found {len(workspaces)} workspace(s).")

    rows = []
    failures = []

    for index, workspace in enumerate(workspaces, start=1):
        print(f"[{index}/{len(workspaces)}] Listing items in {workspace.workspace_name}...")
        try:
            items = client.list_workspace_items(workspace)
        except RuntimeError as exc:
            if not args.continue_on_error:
                raise
            failures.append(str(exc))
            print(f"  Warning: skipped workspace due to error: {exc}")
            continue

        for item in items:
            rows.append(
                {
                    "WorkspaceName": item.workspace_name,
                    "WorkspaceId": item.workspace_id,
                    "ItemName": item.item_name,
                    "ItemId": item.item_id,
                    "ItemType": item.item_type,
                }
            )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        rows,
        columns=["WorkspaceName", "WorkspaceId", "ItemName", "ItemId", "ItemType"],
    ).to_csv(output_path, index=False, encoding="utf-8-sig")

    print("\n=== Tenant Item Inventory Summary ===")
    print(f"WorkspacesScanned: {len(workspaces) - len(failures)}")
    print(f"WorkspaceFailures: {len(failures)}")
    print(f"ItemsFound: {len(rows)}")

    type_counts = Counter(row["ItemType"] or "(unknown)" for row in rows)
    if type_counts:
        print("ByType:")
        for item_type, count in sorted(type_counts.items()):
            print(f"  - {item_type}: {count}")
    else:
        print("ByType: (none)")

    print(f"Output: {output_path}")


if __name__ == "__main__":
    main()