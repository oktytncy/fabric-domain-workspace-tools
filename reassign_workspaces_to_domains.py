from collections import defaultdict
from typing import Dict, Optional

from fabric_domain_common import (
    DomainRecord,
    FabricClient,
    build_workspace_lookup,
    chunked,
    load_config,
    read_mapping_table,
    write_short_report,
)


def _col_lookup(columns):
    return {c.strip().lower(): c for c in columns}


def _pick_workspace_identifier_column(columns):
    normalized = _col_lookup(columns)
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


def _pick_domain_column(columns):
    normalized = _col_lookup(columns)
    for candidate in ["domain", "domainname", "domain_name", "domain name"]:
        if candidate in normalized:
            return normalized[candidate]
    raise RuntimeError("Mapping file must include a Domain column")


def _pick_subdomain_column(columns) -> Optional[str]:
    normalized = _col_lookup(columns)
    for candidate in ["subdomain", "subdomainname", "subdomain_name", "subdomain name"]:
        if candidate in normalized:
            return normalized[candidate]

    # Excel input: an unnamed column after Domain is treated as Subdomain.
    for col in columns:
        if str(col).strip().lower().startswith("unnamed"):
            return col

    return None


def _normalize_cell(v) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    if s.lower() in {"nan", "none", "null"}:
        return None
    return s


def _build_domain_indexes(domains):
    by_id: Dict[str, DomainRecord] = {d.domain_id: d for d in domains}

    top_level_by_name: Dict[str, str] = {}
    children_by_parent_and_name: Dict[tuple, str] = {}

    for d in domains:
        key_name = d.display_name.strip().lower()
        if d.parent_domain_id:
            children_by_parent_and_name[(d.parent_domain_id, key_name)] = d.domain_id
        else:
            if key_name not in top_level_by_name:
                top_level_by_name[key_name] = d.domain_id

    return by_id, top_level_by_name, children_by_parent_and_name


def _print_console_summary(
    dry_run: bool,
    planned_total: int,
    executed_total: int,
    by_domain_counts,
    unresolved_items,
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
    print(f"UnresolvedCount: {len(unresolved_items)}")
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

    print("Loading assignment items file...")
    mapping = read_mapping_table(cfg["assign_items_file"], cfg["mapping_sheet"])

    workspace_col, is_id_col = _pick_workspace_identifier_column(mapping.columns)
    domain_col = _pick_domain_column(mapping.columns)
    subdomain_col = _pick_subdomain_column(mapping.columns)

    print("Fetching admin workspaces and domains...")
    admin_workspaces = client.list_admin_workspaces()
    domains = client.list_domains()

    ws_by_id, ws_by_name = build_workspace_lookup(admin_workspaces)
    domain_by_id, top_domain_by_name, child_domain_by_parent_and_name = _build_domain_indexes(domains)

    unresolved_workspaces = []
    unresolved_domains = []
    assignment_plan = defaultdict(list)

    for _, row in mapping.iterrows():
        identifier = _normalize_cell(row.get(workspace_col))
        if not identifier:
            continue

        domain_name = _normalize_cell(row.get(domain_col))
        if not domain_name:
            continue

        subdomain_name = _normalize_cell(row.get(subdomain_col)) if subdomain_col else None

        ws = ws_by_id.get(identifier.lower()) if is_id_col else ws_by_name.get(identifier.lower())
        if ws is None:
            unresolved_workspaces.append(identifier)
            continue

        parent_domain_id = top_domain_by_name.get(domain_name.lower())
        if not parent_domain_id:
            unresolved_domains.append(
                f"Domain not found: {domain_name} (workspace={identifier})"
            )
            continue

        target_domain_id = parent_domain_id

        if subdomain_name:
            child_key = (parent_domain_id, subdomain_name.lower())
            child_domain_id = child_domain_by_parent_and_name.get(child_key)
            if not child_domain_id:
                unresolved_domains.append(
                    "Subdomain not found: "
                    f"{domain_name}/{subdomain_name} (workspace={identifier})"
                )
                continue
            target_domain_id = child_domain_id

        assignment_plan[target_domain_id].append(ws.workspace_id)

    if unresolved_workspaces:
        print("Warning: could not resolve these workspaces:")
        for item in sorted(set(unresolved_workspaces)):
            print(f"  - {item}")

    if unresolved_domains:
        print("Warning: could not resolve these domain/subdomain entries:")
        for item in sorted(set(unresolved_domains)):
            print(f"  - {item}")

    if not assignment_plan:
        raise RuntimeError("No valid assignments were produced from mapping file")

    print("Planned assignments:")
    total = 0
    for target_domain_id, ws_ids in assignment_plan.items():
        domain_label = domain_by_id[target_domain_id].display_name
        print(f"  Domain {domain_label} ({target_domain_id}): {len(ws_ids)} workspaces")
        total += len(ws_ids)
    print(f"Total workspaces to assign: {total}")
    by_domain_counts = {domain_id: len(ws_ids) for domain_id, ws_ids in assignment_plan.items()}
    unresolved_all = sorted(set(unresolved_workspaces + unresolved_domains))

    dry_run = cfg["dry_run"]
    batch_size = cfg["batch_size"]

    if dry_run:
        print("DRY_RUN=true, no API write operations were executed.")
        report_path = write_short_report(
            operation="reassign",
            dry_run=True,
            planned_total=total,
            executed_total=0,
            by_domain_counts=by_domain_counts,
            unresolved_items=unresolved_all,
        )
        print(f"Report saved: {report_path}")
        _print_console_summary(
            dry_run=True,
            planned_total=total,
            executed_total=0,
            by_domain_counts=by_domain_counts,
            unresolved_items=unresolved_all,
            report_path=report_path,
        )
        return

    executed_total = 0
    for target_domain_id, ws_ids in assignment_plan.items():
        for batch in chunked(list(set(ws_ids)), batch_size):
            client.assign_workspaces_to_domain(target_domain_id, batch)
            executed_total += len(batch)
            print(f"Assigned {len(batch)} workspace(s) to domain {target_domain_id}")

    print("Completed assignment.")
    report_path = write_short_report(
        operation="reassign",
        dry_run=False,
        planned_total=total,
        executed_total=executed_total,
        by_domain_counts=by_domain_counts,
        unresolved_items=unresolved_all,
    )
    print(f"Report saved: {report_path}")
    _print_console_summary(
        dry_run=False,
        planned_total=total,
        executed_total=executed_total,
        by_domain_counts=by_domain_counts,
        unresolved_items=unresolved_all,
        report_path=report_path,
    )


if __name__ == "__main__":
    main()
