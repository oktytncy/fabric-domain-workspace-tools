# Fabric Domain Workspace Tools

Python scripts to assign Microsoft Fabric workspaces to domains in bulk (by workspace or by capacity), remove domain assignments, and export a tenant item inventory. They use the Fabric REST APIs (Admin).

> **Disclaimer:** Sample code, provided as-is, with no warranty or support. Test in a non-production tenant first and always start with `DRY_RUN=true`.

## What is in this repo

| File | What it does |
|---|---|
| `reassign_workspaces_to_domains.py` | Reads a Workspace → Domain / Subdomain mapping file, resolves names to IDs and assigns the workspaces in batches. |
| `deassign_workspaces_from_domains.py` | Reads a list of workspaces, finds their current domain and removes the assignment in batches. |
| `assign_workspaces_by_capacities.py` | Reads a Capacity → Domain / Subdomain mapping file and assigns **all workspaces on each capacity** to the target domain. Waits for the operation to finish and then checks each workspace. |
| `domain_ops.py` | Single entry point: `deassign`, `reassign` or `both`. |
| `list_tenant_items.py` | Lists all items in all tenant workspaces and writes them to a CSV file. |
| `fabric_domain_common.py` | Shared code: sign-in, Fabric API calls, input file reading, reports. |

## Built on the official API

`assign_workspaces_by_capacities.py` is a wrapper around the Fabric Admin API
[Domains - Assign Domain Workspaces By Capacities](https://learn.microsoft.com/rest/api/fabric/admin/domains/assign-domain-workspaces-by-capacities)
(`POST /v1/admin/domains/{domainId}/assignWorkspacesByCapacities`).
The same action is also available in the Fabric admin portal: open the domain, select **Assign workspaces > Assign by capacity**.

For a single capacity, the portal or one API call is enough. The script adds:

- A mapping file for many capacities, domains and subdomains (names are resolved to IDs).
- A dry-run that shows which workspaces are already in the target domain, have no domain, or will be moved.
- Waiting for the long running operation to finish.
- A check after the run: it reads the workspaces again and reports any workspace that is not in the target domain.

## Prerequisites

1. Python 3.10 or later.
2. Install packages:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. An identity that can call the Fabric Admin APIs:
   - **Service principal** (`AUTH_MODE=client_credentials`): an app registration with a client secret, allowed to use Fabric admin APIs in the tenant settings.
   - **Signed-in user** (`AUTH_MODE=azure_cli_user`): a Fabric administrator signed in with Azure CLI. No client ID or secret needed.

## Configure

1. Copy `.env.example` to `.env` and fill in your values.
2. Copy the example input files and edit them:

   ```powershell
   copy assign_items.example.csv assign_items.csv
   copy deassign_items.example.csv deassign_items.csv
   copy capacity_assign_items.example.csv capacity_assign_items.csv
   ```

`.env`, the real input files and the `reports/` folder are excluded by `.gitignore`.

### Input file columns

`assign_items.csv`

- `Workspace` or `WorkspaceId`
- `Domain`
- `Subdomain` (optional)

`deassign_items.csv`

- `Workspace` or `WorkspaceId`

`capacity_assign_items.csv`

- `CapacityId` (recommended) or `Capacity` (capacity name)
- `Domain`
- `Subdomain` (optional)

Capacity names are resolved with the List Capacities API, which only returns capacities where the caller is capacity admin or contributor. A Fabric administrator who is not a capacity admin should use `CapacityId`. You can find the capacity ID in the Fabric Admin portal under Capacity settings.

Column names are not case-sensitive. Excel (`.xlsx`) input also works; set the sheet name in `MAPPING_SHEET`.

## Run

Sign in first if you use `AUTH_MODE=azure_cli_user`:

```powershell
az login --tenant "<your-tenant-id>"
```

Run with `DRY_RUN=true` first. The scripts show the plan and write a report, but change nothing:

```powershell
python domain_ops.py reassign
python domain_ops.py deassign
```

If the plan looks correct, set `DRY_RUN=false` in `.env` and run again.

Assign by capacity (separate script, also honors `DRY_RUN`):

```powershell
python assign_workspaces_by_capacities.py
```

In dry-run it shows, per capacity, how many workspaces are already in the target domain, have no domain, or are in another domain and will be moved. In a real run it waits for each operation and then reads the workspaces again. Any workspace that is not in the target domain is listed in the report, and the script exits with code 1.

Tenant item inventory:

```powershell
python list_tenant_items.py --output reports/tenant_items.csv --continue-on-error
```

Each run writes a short report to `reports/`.

## Notes and limitations

- `domain_ops.py both` first removes the current domain assignments and then assigns the new ones. If the second step fails, workspaces can stay without a domain. Use `reassign` alone where possible: the assign API can override an existing domain assignment (see the tenant setting below).
- Existing domain assignments are overridden only if the tenant setting **Allow tenant and domain admins to override workspace assignments (preview)** is enabled. Otherwise those workspaces keep their current domain, and the check after the run lists them.
- Assign by capacity affects only the workspaces that are on the capacity when it runs, and excludes "My workspaces". Workspaces added to the capacity later are not assigned; run the script again when needed. See [Fabric domains](https://learn.microsoft.com/fabric/governance/domains#assign-by-capacity).
- The verification step checks only active workspaces of type `Workspace` (personal workspaces are not counted).
- The workspace-based scripts count a successful API response as done. They do not read the workspaces again to check the final state.
- The assign API allows at most 10 requests per minute per principal. Throttling (HTTP 429) is retried once, using the `Retry-After` header.
- Workspace names are matched case-insensitively. If two workspaces have the same name, the first one returned by the API is used; use `WorkspaceId` to avoid this.

## References

- [Fabric domains: Assign workspaces to domains and subdomains](https://learn.microsoft.com/fabric/governance/domains#assign-workspaces-to-domains-and-subdomains)
- [Domains - Assign Domain Workspaces By Ids](https://learn.microsoft.com/rest/api/fabric/admin/domains/assign-domain-workspaces-by-ids)
- [Domains - Unassign Domain Workspaces By Ids](https://learn.microsoft.com/rest/api/fabric/admin/domains/unassign-domain-workspaces-by-ids)
- [Domains - Assign Domain Workspaces By Capacities](https://learn.microsoft.com/rest/api/fabric/admin/domains/assign-domain-workspaces-by-capacities)
- [Long Running Operations - Get Operation State](https://learn.microsoft.com/rest/api/fabric/core/long-running-operations/get-operation-state)
- [Workspaces - List Workspaces (Admin)](https://learn.microsoft.com/rest/api/fabric/admin/workspaces/list-workspaces)
