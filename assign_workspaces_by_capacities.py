"""Assign all workspaces on one or more capacities to a domain or subdomain.

Uses the Fabric Admin API "Assign Domain Workspaces By Capacities":
POST /v1/admin/domains/{domainId}/assignWorkspacesByCapacities

Flow: read mapping file -> resolve capacities and domains -> show plan
(DRY_RUN=true stops here) -> start assignment per domain -> wait for the
long running operation -> read workspaces again and check the result.
"""

import sys
import time
from collections import defaultdict
from typing import Dict, List, Optional

from fabric_domain_common import (
    FabricClient,
    chunked,
    load_config,
    read_mapping_table,
    write_short_report,
)
from reassign_workspaces_to_domains import (
    _build_domain_indexes,
    _col_lookup,
    _normalize_cell,
    _pick_domain_column,
    _pick_subdomain_column,
)

# The assign API allows max 10 requests per minute per principal.
SECONDS_BETWEEN_ASSIGN_CALLS = 7


def _pick_capacity_column(columns):
    normalized = _col_lookup(columns)
    for candidate in ["capacityid", "capacity_id", "capacity id"]:
        if candidate in normalized:
            return normalized[candidate], True
    for candidate in ["capacity", "capacityname", "capacity_name", "capacity name"]:
        if candidate in normalized:
            return normalized[candidate], False
    raise RuntimeError(
        "Mapping file must include one capacity column: CapacityId or Capacity"
    )


def _workspaces_on_capacities(workspaces, capacity_ids) -> Dict[str, List]:
    """Active, non-personal workspaces grouped by capacity ID (lower-case)."""
    wanted = {c.lower() for c in capacity_ids}
    result: Dict[str, List] = defaultdict(list)
    for ws in workspaces:
        if not ws.capacity_id or ws.capacity_id.lower() not in wanted:
            continue
        if (ws.state or "").lower() == "deleted":
            continue
        if (ws.workspace_type or "").lower() != "workspace":
            continue
        result[ws.capacity_id.lower()].append(ws)
    return result


def _print_console_summary(dry_run, planned_total, executed_total, by_domain_counts,
                           problems, report_path) -> None:
    print("\n=== Short Summary ===")
    print(f"DryRun: {str(dry_run).lower()}")
    print(f"PlannedWorkspaces: {planned_total}")
    print(f"VerifiedInTargetDomain: {executed_total}")
    if by_domain_counts:
        print("ByDomain:")
        for domain_id, count in by_domain_counts.items():
            print(f"  - {domain_id}: {count}")
    else:
        print("ByDomain: (none)")
    print(f"ProblemCount: {len(problems)}")
    print(f"Report: {report_path}")


def main() -> int:
    cfg = load_config()

    client = FabricClient(
        tenant_id=cfg["tenant_id"],
        client_id=cfg["client_id"],
        client_secret=cfg["client_secret"],
        request_timeout_seconds=cfg["request_timeout_seconds"],
        auth_mode=cfg["auth_mode"],
    )

    print("Loading capacity assignment file...")
    mapping = read_mapping_table(cfg["capacity_assign_items_file"], cfg["mapping_sheet"])
    capacity_col, is_id_col = _pick_capacity_column(mapping.columns)
    domain_col = _pick_domain_column(mapping.columns)
    subdomain_col = _pick_subdomain_column(mapping.columns)

    print("Fetching domains...")
    domains = client.list_domains()
    domain_by_id, top_domain_by_name, child_domain_by_parent_and_name = _build_domain_indexes(domains)

    capacity_name_to_id: Dict[str, str] = {}
    capacity_label: Dict[str, str] = {}
    if not is_id_col:
        print("Fetching capacities (names are resolved from capacities you can access)...")
        for cap in client.list_capacities():
            capacity_name_to_id.setdefault(cap.display_name.strip().lower(), cap.capacity_id)
            capacity_label[cap.capacity_id.lower()] = f"{cap.display_name} ({cap.region})"

    problems: List[str] = []
    capacity_to_domain: Dict[str, str] = {}

    for _, row in mapping.iterrows():
        capacity_value = _normalize_cell(row.get(capacity_col))
        domain_name = _normalize_cell(row.get(domain_col))
        if not capacity_value or not domain_name:
            continue
        subdomain_name = _normalize_cell(row.get(subdomain_col)) if subdomain_col else None

        if is_id_col:
            capacity_id = capacity_value.lower()
        else:
            capacity_id = capacity_name_to_id.get(capacity_value.lower(), "").lower()
            if not capacity_id:
                problems.append(
                    f"Capacity not found or not accessible: {capacity_value} "
                    "(use the CapacityId column instead)"
                )
                continue

        parent_domain_id = top_domain_by_name.get(domain_name.lower())
        if not parent_domain_id:
            problems.append(f"Domain not found: {domain_name} (capacity={capacity_value})")
            continue

        target_domain_id = parent_domain_id
        if subdomain_name:
            child_id = child_domain_by_parent_and_name.get((parent_domain_id, subdomain_name.lower()))
            if not child_id:
                problems.append(
                    f"Subdomain not found: {domain_name}/{subdomain_name} (capacity={capacity_value})"
                )
                continue
            target_domain_id = child_id

        existing = capacity_to_domain.get(capacity_id)
        if existing and existing != target_domain_id:
            problems.append(
                f"Capacity {capacity_value} is mapped to more than one domain; row skipped"
            )
            continue
        capacity_to_domain[capacity_id] = target_domain_id

    if problems:
        print("Warning: these rows could not be used:")
        for item in sorted(set(problems)):
            print(f"  - {item}")

    if not capacity_to_domain:
        raise RuntimeError("No valid capacity -> domain mappings were produced from the file")

    print("Fetching admin workspaces...")
    workspaces_before = client.list_admin_workspaces()
    on_capacity = _workspaces_on_capacities(workspaces_before, capacity_to_domain.keys())

    plan: Dict[str, List[str]] = defaultdict(list)
    for capacity_id, domain_id in capacity_to_domain.items():
        plan[domain_id].append(capacity_id)

    print("Planned assignments:")
    planned_total = 0
    by_domain_counts: Dict[str, int] = {}
    for domain_id, capacity_ids in plan.items():
        domain_label = domain_by_id[domain_id].display_name
        print(f"  Domain {domain_label} ({domain_id}):")
        domain_total = 0
        for capacity_id in capacity_ids:
            ws_list = on_capacity.get(capacity_id, [])
            already = sum(1 for w in ws_list if (w.current_domain_id or "").lower() == domain_id.lower())
            no_domain = sum(1 for w in ws_list if not w.current_domain_id)
            other = len(ws_list) - already - no_domain
            label = capacity_label.get(capacity_id, capacity_id)
            print(f"    Capacity {label}: {len(ws_list)} workspaces "
                  f"(already in target: {already}, no domain: {no_domain}, "
                  f"in another domain - will be moved: {other})")
            domain_total += len(ws_list)
        by_domain_counts[domain_id] = domain_total
        planned_total += domain_total
    print(f"Total workspaces on selected capacities: {planned_total}")

    if cfg["dry_run"]:
        print("DRY_RUN=true, no API write operations were executed.")
        report_path = write_short_report(
            operation="capacity_assign",
            dry_run=True,
            planned_total=planned_total,
            executed_total=0,
            by_domain_counts=by_domain_counts,
            unresolved_items=sorted(set(problems)),
        )
        _print_console_summary(True, planned_total, 0, by_domain_counts, problems, report_path)
        return 0

    first_call = True
    for domain_id, capacity_ids in plan.items():
        for batch in chunked(capacity_ids, cfg["batch_size"]):
            if not first_call:
                time.sleep(SECONDS_BETWEEN_ASSIGN_CALLS)
            first_call = False

            print(f"Starting assignment of {len(batch)} capacity(ies) to domain {domain_id}...")
            operation_id = client.assign_workspaces_by_capacities(domain_id, batch)
            if operation_id is None:
                print("  Completed.")
                continue

            state = client.wait_for_operation(
                operation_id, timeout_seconds=cfg["operation_timeout_seconds"]
            )
            if state.get("status") == "Succeeded":
                print(f"  Operation {operation_id}: Succeeded")
            else:
                error = state.get("error") or {}
                msg = (f"Operation {operation_id} failed for domain {domain_id}: "
                       f"{error.get('errorCode')} {error.get('message')}")
                print(f"  {msg}")
                problems.append(msg)

    # Check the real result: read workspaces again and compare with the target domain.
    print("Verifying result...")
    workspaces_after = client.list_admin_workspaces()
    on_capacity_after = _workspaces_on_capacities(workspaces_after, capacity_to_domain.keys())

    verified_total = 0
    verified_by_domain: Dict[str, int] = defaultdict(int)
    for capacity_id, domain_id in capacity_to_domain.items():
        for ws in on_capacity_after.get(capacity_id, []):
            if (ws.current_domain_id or "").lower() == domain_id.lower():
                verified_total += 1
                verified_by_domain[domain_id] += 1
            else:
                problems.append(
                    f"Not in target domain after run: {ws.workspace_name} ({ws.workspace_id}), "
                    f"current domain={ws.current_domain_id or 'none'}"
                )

    report_path = write_short_report(
        operation="capacity_assign",
        dry_run=False,
        planned_total=planned_total,
        executed_total=verified_total,
        by_domain_counts=dict(verified_by_domain),
        unresolved_items=sorted(set(problems)),
    )
    _print_console_summary(False, planned_total, verified_total, dict(verified_by_domain),
                           problems, report_path)

    return 1 if problems else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Cancelled by user")
        sys.exit(130)
