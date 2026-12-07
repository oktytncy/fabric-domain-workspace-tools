from collections import defaultdict

from fabric_domain_common import (
    FabricClient,
    build_workspace_lookup,
    chunked,
    load_config,
    read_mapping_table,
    write_short_report,
)


def _pick_workspace_identifier_column(columns):
    normalized = {c.strip().lower(): c for c in columns}
    for candidate in ["workspaceid", "workspace_id", "workspace id"]:
        if candidate in normalized:
            return normalized[candidate], True
    for candidate in ["workspace", "workspacename", "workspace_name", "workspace name"]:
        if candidate in normalized:
            return normalized[candidate], False
    raise RuntimeError(
        "Mapping file must include one workspace identifier column: "
        "WorkspaceId or Workspace"
    )


def _print_console_summary(
    dry_run: bool,
    planned_total: int,
    executed_total: int,
    by_domain_counts,
    unresolved_identifiers,
    report_path: str,
) -> None:
    print("\n=== Short Summary ===")
    print(f"DryRun: {str(dry_run).lower()}")
    print(f"PlannedTotal: {planned_total}")
    print(f"ExecutedTotal: {executed_total}")
    if by_domain_counts:
        print("ByDomain:")
        for domain_id, count in by_domain_counts.items():
            print(f"  - {domain_id}: {count}")
    else:
        print("ByDomain: (none)")
    print(f"UnresolvedCount: {len(unresolved_identifiers)}")
    print(f"Report: {report_path}")


def main() -> None:
    cfg = load_config()

    client = FabricClient(
        tenant_id=cfg["tenant_id"],
        client_id=cfg["client_id"],
        client_secret=cfg["client_secret"],
        request_timeout_seconds=cfg["request_timeout_seconds"],
        auth_mode=cfg["auth_mode"],
    )

    print("Loading de-assignment items file...")
    mapping = read_mapping_table(cfg["deassign_items_file"], cfg["mapping_sheet"])
    workspace_col, is_id_col = _pick_workspace_identifier_column(mapping.columns)

    identifiers = (
        mapping[workspace_col]
        .dropna()
        .astype(str)
        .map(str.strip)
    )
    identifiers = [x for x in identifiers if x]

    if not identifiers:
        raise RuntimeError("No workspace identifiers found in mapping file")

    print("Fetching admin workspaces...")
    admin_workspaces = client.list_admin_workspaces()
    by_id, by_name = build_workspace_lookup(admin_workspaces)

    resolved_workspace_ids = []
    unresolved_identifiers = []

    for identifier in identifiers:
        ws = by_id.get(identifier.lower()) if is_id_col else by_name.get(identifier.lower())
        if ws is None:
            unresolved_identifiers.append(identifier)
            continue
        resolved_workspace_ids.append(ws.workspace_id)

    if unresolved_identifiers:
        print("Warning: could not resolve the following workspaces:")
        for item in unresolved_identifiers:
            print(f"  - {item}")

    if not resolved_workspace_ids:
        raise RuntimeError("No workspaces from mapping could be resolved")

    workspace_domain_map = {}
    for ws_id in set(resolved_workspace_ids):
        ws = by_id[ws_id.lower()]
        if ws.current_domain_id:
            workspace_domain_map[ws_id] = ws.current_domain_id

    if not workspace_domain_map:
        print("No currently assigned domains found for selected workspaces. Nothing to unassign.")
        report_path = write_short_report(
            operation="deassign",
            dry_run=cfg["dry_run"],
            planned_total=0,
            executed_total=0,
            by_domain_counts={},
            unresolved_items=unresolved_identifiers,
        )
        print(f"Report saved: {report_path}")
        _print_console_summary(
            dry_run=cfg["dry_run"],
            planned_total=0,
            executed_total=0,
            by_domain_counts={},
            unresolved_identifiers=unresolved_identifiers,
            report_path=report_path,
        )
        return

    domain_to_workspace_ids = defaultdict(list)
    for ws_id, domain_id in workspace_domain_map.items():
        domain_to_workspace_ids[domain_id].append(ws_id)

    dry_run = cfg["dry_run"]
    batch_size = cfg["batch_size"]

    print("Planned unassignments:")
    total = 0
    for domain_id, ws_ids in domain_to_workspace_ids.items():
        print(f"  Domain {domain_id}: {len(ws_ids)} workspaces")
        total += len(ws_ids)
    print(f"Total workspaces to unassign: {total}")
    by_domain_counts = {domain_id: len(ws_ids) for domain_id, ws_ids in domain_to_workspace_ids.items()}

    if dry_run:
        print("DRY_RUN=true, no API write operations were executed.")
        report_path = write_short_report(
            operation="deassign",
            dry_run=True,
            planned_total=total,
            executed_total=0,
            by_domain_counts=by_domain_counts,
            unresolved_items=unresolved_identifiers,
        )
        print(f"Report saved: {report_path}")
        _print_console_summary(
            dry_run=True,
            planned_total=total,
            executed_total=0,
            by_domain_counts=by_domain_counts,
            unresolved_identifiers=unresolved_identifiers,
            report_path=report_path,
        )
        return

    executed_total = 0
    for domain_id, ws_ids in domain_to_workspace_ids.items():
        for batch in chunked(ws_ids, batch_size):
            client.unassign_workspaces_from_domain(domain_id, batch)
            executed_total += len(batch)
            print(f"Unassigned {len(batch)} workspace(s) from domain {domain_id}")

    print("Completed unassignment.")
    report_path = write_short_report(
        operation="deassign",
        dry_run=False,
        planned_total=total,
        executed_total=executed_total,
        by_domain_counts=by_domain_counts,
        unresolved_items=unresolved_identifiers,
    )
    print(f"Report saved: {report_path}")
    _print_console_summary(
        dry_run=False,
        planned_total=total,
        executed_total=executed_total,
        by_domain_counts=by_domain_counts,
        unresolved_identifiers=unresolved_identifiers,
        report_path=report_path,
    )


if __name__ == "__main__":
    main()
