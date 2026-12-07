import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd
import requests
from dotenv import load_dotenv

FABRIC_BASE_URL = "https://api.fabric.microsoft.com/v1"
AAD_TOKEN_URL_TEMPLATE = "https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"


@dataclass
class WorkspaceRecord:
    workspace_id: str
    workspace_name: str
    current_domain_id: Optional[str]
    capacity_id: Optional[str] = None
    workspace_type: Optional[str] = None
    state: Optional[str] = None


@dataclass
class DomainRecord:
    domain_id: str
    display_name: str
    parent_domain_id: Optional[str]


@dataclass
class CapacityRecord:
    capacity_id: str
    display_name: str
    sku: Optional[str]
    region: Optional[str]
    state: Optional[str]


@dataclass
class FabricItemRecord:
    workspace_id: str
    workspace_name: str
    item_id: str
    item_name: str
    item_type: str


class FabricClient:
    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        request_timeout_seconds: int = 60,
        auth_mode: str = "client_credentials",
    ) -> None:
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._request_timeout_seconds = request_timeout_seconds
        self._auth_mode = auth_mode
        self._session = requests.Session()
        self._access_token: Optional[str] = None

    def _get_access_token(self) -> str:
        if self._auth_mode == "azure_cli_user":
            # For urgent runs, use the signed-in user's token from Azure CLI.
            result = subprocess.run(
                "az account get-access-token --resource https://api.fabric.microsoft.com",
                capture_output=True,
                text=True,
                check=False,
                shell=True,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    "Failed to get access token from Azure CLI. Your Azure CLI account "
                    "is not currently usable for Fabric. Run these commands, then rerun "
                    "this script:\n"
                    "  az logout\n"
                    f"  az login --tenant \"{self._tenant_id}\" "
                    "--scope \"https://api.fabric.microsoft.com/.default\"\n"
                    f"Azure CLI details: {result.stderr.strip()}"
                )

            payload = json.loads(result.stdout)
            token = payload.get("accessToken")
            if not token:
                raise RuntimeError("Azure CLI token response did not contain accessToken")
            return token

        if self._access_token:
            return self._access_token

        token_url = AAD_TOKEN_URL_TEMPLATE.format(tenant_id=self._tenant_id)
        response = self._session.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "scope": FABRIC_SCOPE,
            },
            timeout=self._request_timeout_seconds,
        )

        if response.status_code != 200:
            raise RuntimeError(
                "Failed to acquire token. "
                f"Status={response.status_code}, Body={response.text}"
            )

        self._access_token = response.json().get("access_token")
        if not self._access_token:
            raise RuntimeError("Token response did not contain access_token")

        return self._access_token

    def _request(
        self,
        method: str,
        url: str,
        json_payload: Optional[Dict[str, Any]] = None,
        query_params: Optional[Dict[str, Any]] = None,
    ) -> requests.Response:
        token = self._get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        response = self._session.request(
            method=method,
            url=url,
            headers=headers,
            json=json_payload,
            params=query_params,
            timeout=self._request_timeout_seconds,
        )

        if response.status_code == 429:
            retry_after = int(response.headers.get("Retry-After", "5"))
            time.sleep(max(retry_after, 1))
            response = self._session.request(
                method=method,
                url=url,
                headers=headers,
                json=json_payload,
                params=query_params,
                timeout=self._request_timeout_seconds,
            )

        return response

    def list_admin_workspaces(self) -> List[WorkspaceRecord]:
        url = f"{FABRIC_BASE_URL}/admin/workspaces"
        continuation_token: Optional[str] = None
        results: List[WorkspaceRecord] = []

        while True:
            params: Dict[str, Any] = {}
            if continuation_token:
                params["continuationToken"] = continuation_token

            response = self._request("GET", url, query_params=params)
            if response.status_code != 200:
                raise RuntimeError(
                    "Failed to list admin workspaces. "
                    f"Status={response.status_code}, Body={response.text}"
                )

            payload = response.json()
            for item in payload.get("workspaces", []):
                results.append(
                    WorkspaceRecord(
                        workspace_id=item["id"],
                        workspace_name=item.get("name", ""),
                        current_domain_id=item.get("domainId"),
                        capacity_id=item.get("capacityId"),
                        workspace_type=item.get("type"),
                        state=item.get("state"),
                    )
                )

            continuation_token = payload.get("continuationToken")
            if not continuation_token:
                break

        return results

    def list_domains(self) -> List[DomainRecord]:
        url = f"{FABRIC_BASE_URL}/admin/domains"
        response = self._request("GET", url, query_params={"preview": "false"})
        if response.status_code != 200:
            raise RuntimeError(
                "Failed to list domains. "
                f"Status={response.status_code}, Body={response.text}"
            )

        payload = response.json()
        return [
            DomainRecord(
                domain_id=d["id"],
                display_name=d["displayName"],
                parent_domain_id=d.get("parentDomainId"),
            )
            for d in payload.get("domains", [])
        ]

    def list_workspace_items(self, workspace: WorkspaceRecord) -> List[FabricItemRecord]:
        url = f"{FABRIC_BASE_URL}/workspaces/{workspace.workspace_id}/items"
        continuation_token: Optional[str] = None
        results: List[FabricItemRecord] = []

        while True:
            params: Dict[str, Any] = {}
            if continuation_token:
                params["continuationToken"] = continuation_token

            response = self._request("GET", url, query_params=params)
            if response.status_code != 200:
                raise RuntimeError(
                    "Failed to list workspace items. "
                    f"Workspace={workspace.workspace_name} ({workspace.workspace_id}), "
                    f"Status={response.status_code}, Body={response.text}"
                )

            payload = response.json()
            for item in payload.get("value", payload.get("items", [])):
                results.append(
                    FabricItemRecord(
                        workspace_id=workspace.workspace_id,
                        workspace_name=workspace.workspace_name,
                        item_id=item.get("id", ""),
                        item_name=item.get("displayName", item.get("name", "")),
                        item_type=item.get("type", ""),
                    )
                )

            continuation_token = payload.get("continuationToken")
            if not continuation_token:
                break

        return results

    def assign_workspaces_to_domain(self, domain_id: str, workspace_ids: List[str]) -> None:
        url = f"{FABRIC_BASE_URL}/admin/domains/{domain_id}/assignWorkspaces"
        response = self._request("POST", url, json_payload={"workspacesIds": workspace_ids})
        if response.status_code != 200:
            raise RuntimeError(
                "Failed assigning workspaces. "
                f"DomainId={domain_id}, Status={response.status_code}, Body={response.text}"
            )

    def list_capacities(self) -> List[CapacityRecord]:
        """Capacities the caller is admin or contributor on (not all tenant capacities)."""
        url = f"{FABRIC_BASE_URL}/capacities"
        continuation_token: Optional[str] = None
        results: List[CapacityRecord] = []

        while True:
            params: Dict[str, Any] = {}
            if continuation_token:
                params["continuationToken"] = continuation_token

            response = self._request("GET", url, query_params=params)
            if response.status_code != 200:
                raise RuntimeError(
                    "Failed to list capacities. "
                    f"Status={response.status_code}, Body={response.text}"
                )

            payload = response.json()
            for c in payload.get("value", []):
                results.append(
                    CapacityRecord(
                        capacity_id=c["id"],
                        display_name=c.get("displayName", ""),
                        sku=c.get("sku"),
                        region=c.get("region"),
                        state=c.get("state"),
                    )
                )

            continuation_token = payload.get("continuationToken")
            if not continuation_token:
                break

        return results

    def assign_workspaces_by_capacities(
        self, domain_id: str, capacity_ids: List[str]
    ) -> Optional[str]:
        """Start the assignment. Returns the long running operation ID, or None if it completed at once."""
        url = f"{FABRIC_BASE_URL}/admin/domains/{domain_id}/assignWorkspacesByCapacities"
        response = self._request("POST", url, json_payload={"capacitiesIds": capacity_ids})
        if response.status_code == 200:
            return None
        if response.status_code == 202:
            operation_id = response.headers.get("x-ms-operation-id")
            if not operation_id:
                raise RuntimeError(
                    "Assign by capacities returned 202 without x-ms-operation-id. "
                    f"DomainId={domain_id}"
                )
            return operation_id
        raise RuntimeError(
            "Failed assigning workspaces by capacities. "
            f"DomainId={domain_id}, Status={response.status_code}, Body={response.text}"
        )

    def wait_for_operation(
        self, operation_id: str, timeout_seconds: int = 900, default_poll_seconds: int = 20
    ) -> Dict[str, Any]:
        """Poll a long running operation until Succeeded or Failed. Returns the final state."""
        url = f"{FABRIC_BASE_URL}/operations/{operation_id}"
        deadline = time.monotonic() + timeout_seconds

        while True:
            response = self._request("GET", url)
            if response.status_code != 200:
                raise RuntimeError(
                    "Failed to get operation state. "
                    f"OperationId={operation_id}, Status={response.status_code}, Body={response.text}"
                )

            state = response.json()
            status = state.get("status")
            if status in {"Succeeded", "Failed"}:
                return state

            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Operation {operation_id} did not finish within {timeout_seconds} seconds. "
                    f"Last status={status}, percentComplete={state.get('percentComplete')}"
                )

            wait = int(response.headers.get("Retry-After", default_poll_seconds))
            print(f"  Operation {operation_id}: {status} ({state.get('percentComplete', 0)}%), "
                  f"checking again in {wait}s...")
            time.sleep(max(wait, 1))

    def unassign_workspaces_from_domain(self, domain_id: str, workspace_ids: List[str]) -> None:
        url = f"{FABRIC_BASE_URL}/admin/domains/{domain_id}/unassignWorkspaces"
        response = self._request("POST", url, json_payload={"workspacesIds": workspace_ids})
        if response.status_code != 200:
            raise RuntimeError(
                "Failed unassigning workspaces. "
                f"DomainId={domain_id}, Status={response.status_code}, Body={response.text}"
            )


def load_config() -> Dict[str, Any]:
    load_dotenv()

    tenant_id = os.getenv("AZURE_TENANT_ID")
    client_id = os.getenv("AZURE_CLIENT_ID")
    client_secret = os.getenv("AZURE_CLIENT_SECRET")
    auth_mode = os.getenv("AUTH_MODE", "client_credentials").strip().lower()

    if auth_mode not in {"client_credentials", "azure_cli_user"}:
        raise RuntimeError(
            "AUTH_MODE must be 'client_credentials' or 'azure_cli_user'"
        )

    if not tenant_id:
        raise RuntimeError("Missing AZURE_TENANT_ID in .env")

    # Client ID and secret are only needed for service principal sign-in.
    if auth_mode == "client_credentials" and (not client_id or not client_secret):
        raise RuntimeError(
            "Missing AZURE_CLIENT_ID or AZURE_CLIENT_SECRET in .env "
            "(required when AUTH_MODE=client_credentials)"
        )

    return {
        "tenant_id": tenant_id,
        "client_id": client_id,
        "client_secret": client_secret,
        "auth_mode": auth_mode,
        "assign_items_file": os.getenv("ASSIGN_ITEMS_FILE", "assign_items.csv"),
        "deassign_items_file": os.getenv("DEASSIGN_ITEMS_FILE", "deassign_items.csv"),
        "capacity_assign_items_file": os.getenv(
            "CAPACITY_ASSIGN_ITEMS_FILE", "capacity_assign_items.csv"
        ),
        "operation_timeout_seconds": int(os.getenv("OPERATION_TIMEOUT_SECONDS", "900")),
        "mapping_sheet": os.getenv("MAPPING_SHEET", "Domain"),
        "batch_size": int(os.getenv("BATCH_SIZE", "100")),
        "request_timeout_seconds": int(os.getenv("REQUEST_TIMEOUT_SECONDS", "60")),
        "dry_run": os.getenv("DRY_RUN", "true").lower() == "true",
    }


def read_mapping_table(file_path: str, sheet_name: str) -> pd.DataFrame:
    ext = os.path.splitext(file_path)[1].lower()
    if ext in {".xlsx", ".xlsm", ".xls"}:
        df = pd.read_excel(file_path, sheet_name=sheet_name)
    elif ext in {".csv", ".tsv"}:
        sep = "\t" if ext == ".tsv" else ","
        df = pd.read_csv(file_path, sep=sep)
    else:
        raise RuntimeError(
            f"Unsupported mapping file extension '{ext}'. Use .xlsx, .csv, or .tsv"
        )

    df.columns = [str(c).strip() for c in df.columns]
    return df


def build_workspace_lookup(workspaces: Iterable[WorkspaceRecord]) -> Tuple[Dict[str, WorkspaceRecord], Dict[str, WorkspaceRecord]]:
    by_id: Dict[str, WorkspaceRecord] = {}
    by_name: Dict[str, WorkspaceRecord] = {}

    for ws in workspaces:
        by_id[ws.workspace_id.lower()] = ws
        name_key = ws.workspace_name.strip().lower()
        if name_key and name_key not in by_name:
            by_name[name_key] = ws

    return by_id, by_name


def chunked(values: List[str], size: int) -> Iterable[List[str]]:
    if size <= 0:
        raise ValueError("chunk size must be > 0")
    for i in range(0, len(values), size):
        yield values[i : i + size]


def write_short_report(
    operation: str,
    dry_run: bool,
    planned_total: int,
    executed_total: int,
    by_domain_counts: Dict[str, int],
    unresolved_items: Optional[List[str]] = None,
) -> str:
    report_dir = Path("reports")
    report_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    file_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = report_dir / f"{operation}_{file_stamp}.txt"

    lines = [
        f"Operation: {operation}",
        f"Timestamp: {timestamp}",
        f"DryRun: {str(dry_run).lower()}",
        f"PlannedTotal: {planned_total}",
        f"ExecutedTotal: {executed_total}",
        "ByDomain:",
    ]

    if by_domain_counts:
        for domain_id, count in by_domain_counts.items():
            lines.append(f"  - {domain_id}: {count}")
    else:
        lines.append("  - (none)")

    unresolved = unresolved_items or []
    lines.append(f"UnresolvedCount: {len(unresolved)}")
    if unresolved:
        lines.append("UnresolvedItems:")
        for item in unresolved:
            lines.append(f"  - {item}")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    latest_path = report_dir / f"{operation}_latest.txt"
    latest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(report_path)
