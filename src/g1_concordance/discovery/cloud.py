"""Cloud control-plane discovery (AWS RDS, GCP Cloud SQL, Azure SQL).

Discovery only — reads cloud control-plane inventory metadata for explicitly
declared accounts/projects/subscriptions and NEVER connects to or reads any
database records.
"""

from __future__ import annotations

from typing import Any

from g1_concordance.models import EnvironmentClass, SystemConfig

_ENGINE_TO_DIALECT = {
    "postgres": "postgres",
    "aurora-postgresql": "postgres",
    "mysql": "mysql",
    "aurora-mysql": "mysql",
    "mariadb": "mysql",
    "sqlserver-ee": "mssql",
    "sqlserver-se": "mssql",
    "sqlserver-ex": "mssql",
    "sqlserver-web": "mssql",
    "oracle-ee": "oracle",
    "oracle-se2": "oracle",
}


def _map_engine(engine: str) -> str:
    e = engine.strip().lower()
    for prefix, dialect in _ENGINE_TO_DIALECT.items():
        if e.startswith(prefix):
            return dialect
    if "postgres" in e:
        return "postgres"
    if "mysql" in e or "maria" in e:
        return "mysql"
    if "sqlserver" in e or "mssql" in e:
        return "mssql"
    if "oracle" in e:
        return "oracle"
    return "postgres"


def discover_aws_rds(
    region: str,
    *,
    account_id: str,
    environment: EnvironmentClass = EnvironmentClass.PRODUCTION,
    rds_client: Any = None,
) -> list[SystemConfig]:
    """Enumerate RDS instances in a declared AWS account and region (discovery only)."""
    if not account_id.strip():
        raise ValueError("AWS discovery requires an explicitly declared account_id")
    client = rds_client
    if client is None:
        try:
            import boto3  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "AWS control-plane discovery requires optional dependency `boto3`."
            ) from exc
        client = boto3.client("rds", region_name=region)

    resp = client.describe_db_instances()
    systems: list[SystemConfig] = []
    for inst in resp.get("DBInstances", []):
        ident = str(inst.get("DBInstanceIdentifier", ""))
        endpoint = inst.get("Endpoint") or {}
        host = str(endpoint.get("Address") or "")
        port = int(endpoint.get("Port") or 5432)
        engine = str(inst.get("Engine") or "postgres")
        dbname = str(inst.get("DBName") or ident)
        tags = {t["Key"].lower(): t["Value"] for t in inst.get("TagList", []) if "Key" in t}
        logical = tags.get("logical_system") or ident
        systems.append(
            SystemConfig(
                system_id=f"aws_{account_id}_{ident}",
                logical_system=logical,
                environment=environment,
                dialect=_map_engine(engine),
                host=host,
                port=port,
                database=dbname,
                in_scope_schemas=["public"],
                owner=tags.get("owner"),
            )
        )
    systems.sort(key=lambda s: s.system_id)
    return systems


def discover_gcp_cloudsql(
    project_id: str,
    *,
    environment: EnvironmentClass = EnvironmentClass.PRODUCTION,
    instances: list[dict[str, Any]] | None = None,
) -> list[SystemConfig]:
    """Enumerate Cloud SQL instances in a declared GCP project (discovery only)."""
    if not project_id.strip():
        raise ValueError("GCP discovery requires an explicitly declared project_id")
    items = instances
    if items is None:
        try:
            from googleapiclient.discovery import build  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "GCP Cloud SQL discovery requires optional dependency `google-api-python-client`."
            ) from exc
        service = build("sqladmin", "v1beta4")
        resp = service.instances().list(project=project_id).execute()
        items = resp.get("items", [])

    systems: list[SystemConfig] = []
    for inst in items:
        name = str(inst.get("name", ""))
        db_ver = str(inst.get("databaseVersion", "POSTGRES_16"))
        dialect = _map_engine(db_ver)
        ips = inst.get("ipAddresses") or []
        host = str(ips[0].get("ipAddress", "")) if ips else ""
        port = 5432 if dialect == "postgres" else (3306 if dialect == "mysql" else 1433)
        labels = (inst.get("settings") or {}).get("userLabels") or {}
        systems.append(
            SystemConfig(
                system_id=f"gcp_{project_id}_{name}",
                logical_system=str(labels.get("logical_system") or name),
                environment=environment,
                dialect=dialect,
                host=host,
                port=port,
                database=name,
                in_scope_schemas=["public"],
                owner=labels.get("owner"),
            )
        )
    systems.sort(key=lambda s: s.system_id)
    return systems


def discover_azure_sql(
    subscription_id: str,
    resource_group: str,
    *,
    environment: EnvironmentClass = EnvironmentClass.PRODUCTION,
    servers: list[dict[str, Any]] | None = None,
) -> list[SystemConfig]:
    """Enumerate Azure SQL servers in a declared subscription & resource group (discovery only)."""
    if not subscription_id.strip() or not resource_group.strip():
        raise ValueError("Azure discovery requires declared subscription_id and resource_group")
    items = servers
    if items is None:
        try:
            from azure.identity import DefaultAzureCredential  # type: ignore[import-untyped]
            from azure.mgmt.sql import SqlManagementClient  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "Azure SQL discovery requires optional dependencies `azure-identity` and `azure-mgmt-sql`."
            ) from exc
        client = SqlManagementClient(DefaultAzureCredential(), subscription_id)
        items = [
            {
                "name": s.name,
                "fully_qualified_domain_name": s.fully_qualified_domain_name,
                "tags": s.tags or {},
            }
            for s in client.servers.list_by_resource_group(resource_group)
        ]

    systems: list[SystemConfig] = []
    for srv in items:
        name = str(srv.get("name", ""))
        fqdn = str(srv.get("fully_qualified_domain_name") or f"{name}.database.windows.net")
        tags = srv.get("tags") or {}
        systems.append(
            SystemConfig(
                system_id=f"azure_{resource_group}_{name}",
                logical_system=str(tags.get("logical_system") or name),
                environment=environment,
                dialect="mssql",
                host=fqdn,
                port=1433,
                database=str(srv.get("database") or name),
                in_scope_schemas=["dbo"],
                owner=tags.get("owner"),
            )
        )
    systems.sort(key=lambda s: s.system_id)
    return systems
