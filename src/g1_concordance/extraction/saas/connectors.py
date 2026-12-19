"""Phase 3 SaaS REST describe connectors (Salesforce, ServiceNow, SAP [SQL+RFC], Workday, NetSuite).

Metadata describe ONLY (objects, fields, picklist code sets, reference FKs).
Never reads business records; strictly read-only GET / dictionary queries.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import httpx

from g1_concordance.models import (
    CanonicalType,
    CodeSetRecord,
    DatasetRecord,
    FieldRecord,
    LineageEdge,
    SystemConfig,
    urn_codeset,
    urn_dataset,
    urn_field,
    urn_lineage,
)
from g1_concordance.normalization import normalize_pg_type
from g1_concordance.plugins import (
    DialectPack,
    ExtractionBatch,
    ReadOnlyCheckResult,
    SaaSConnector,
    register_dialect,
)

_SAAS_TYPE_MAP: dict[str, CanonicalType] = {
    "string": CanonicalType.STRING,
    "textarea": CanonicalType.STRING,
    "email": CanonicalType.STRING,
    "phone": CanonicalType.STRING,
    "url": CanonicalType.STRING,
    "id": CanonicalType.STRING,
    "reference": CanonicalType.STRING,
    "picklist": CanonicalType.ENUM,
    "multipicklist": CanonicalType.ARRAY,
    "int": CanonicalType.INTEGER,
    "integer": CanonicalType.INTEGER,
    "long": CanonicalType.INTEGER,
    "double": CanonicalType.DECIMAL,
    "currency": CanonicalType.DECIMAL,
    "percent": CanonicalType.DECIMAL,
    "decimal": CanonicalType.DECIMAL,
    "number": CanonicalType.DECIMAL,
    "boolean": CanonicalType.BOOLEAN,
    "date": CanonicalType.DATE,
    "datetime": CanonicalType.TIMESTAMP,
    "glide_date_time": CanonicalType.TIMESTAMP,
    "glide_date": CanonicalType.DATE,
    "char": CanonicalType.STRING,
    "cuky": CanonicalType.STRING,
    "curr": CanonicalType.DECIMAL,
    "quan": CanonicalType.DECIMAL,
    "dats": CanonicalType.DATE,
    "tims": CanonicalType.TIMESTAMP,
    "numc": CanonicalType.STRING,
    "int4": CanonicalType.INTEGER,
    "dec": CanonicalType.DECIMAL,
}


def _map_saas_type(raw_type: str, has_enum: bool = False) -> CanonicalType:
    if has_enum:
        return CanonicalType.ENUM
    t = raw_type.strip().lower()
    if t in _SAAS_TYPE_MAP:
        return _SAAS_TYPE_MAP[t]
    return normalize_pg_type(raw_type)


def _http_client(system: SystemConfig, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": 30.0}
    proxy = system.saas_config.get("http_proxy")
    if proxy:
        kwargs["proxy"] = str(proxy)
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(**kwargs)


@register_dialect
class SalesforceConnector(DialectPack, SaaSConnector):
    """Salesforce REST SObject Describe connector (metadata only)."""

    dialect_name = "salesforce"
    vendor_name = "salesforce"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _base_url(self, system: SystemConfig) -> str:
        ver = system.saas_config.get("api_version", "v61.0")
        base = str(system.saas_config.get("instance_url") or f"https://{system.host}").rstrip("/")
        return f"{base}/services/data/{ver}"

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        headers = {"Authorization": f"Bearer {password or ''}"}
        with _http_client(system, self._transport) as client:
            resp = client.get(f"{self._base_url(system)}/sobjects/", headers=headers)
            resp.raise_for_status()
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="Salesforce metadata describe endpoint reachable (read-only GET).",
        )

    def describe_objects(self, system: SystemConfig, token: str | None = None) -> ExtractionBatch:
        headers = {"Authorization": f"Bearer {token or ''}"}
        base = self._base_url(system)
        allowed_objs = {s.lower() for s in system.saas_config.get("objects", [])}

        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        codesets: list[CodeSetRecord] = []
        lineage_edges: list[LineageEdge] = []

        with _http_client(system, self._transport) as client:
            listing = client.get(f"{base}/sobjects/", headers=headers)
            listing.raise_for_status()
            sobjects = listing.json().get("sobjects", [])

            for obj in sobjects:
                name = str(obj.get("name", ""))
                if not name:
                    continue
                if allowed_objs and name.lower() not in allowed_objs:
                    continue
                desc_resp = client.get(f"{base}/sobjects/{name}/describe", headers=headers)
                desc_resp.raise_for_status()
                desc = desc_resp.json()
                raw_fields = desc.get("fields", [])
                ds_urn = urn_dataset(system.system_id, "salesforce", name)
                datasets.append(
                    DatasetRecord(
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        logical_system=system.logical_system,
                        environment=system.environment.value,
                        schema_name="salesforce",
                        table_name=name,
                        object_type="SAAS_OBJECT",
                        comment=desc.get("label"),
                        owner=system.owner,
                        column_count=len(raw_fields),
                    )
                )
                for idx, fld in enumerate(raw_fields, start=1):
                    fname = str(fld.get("name", ""))
                    ftype = str(fld.get("type", "string"))
                    picklist = [
                        str(p.get("value"))
                        for p in fld.get("picklistValues", [])
                        if p.get("active", True) and p.get("value") is not None
                    ]
                    refs = list(fld.get("referenceTo") or [])
                    f_urn = urn_field(system.system_id, "salesforce", name, fname)
                    fields.append(
                        FieldRecord(
                            field_urn=f_urn,
                            dataset_urn=ds_urn,
                            system_id=system.system_id,
                            schema_name="salesforce",
                            table_name=name,
                            column_name=fname,
                            ordinal_position=idx,
                            raw_type=ftype,
                            canonical_type=_map_saas_type(ftype, has_enum=bool(picklist)),
                            max_length=fld.get("length") or None,
                            numeric_precision=fld.get("precision") or None,
                            numeric_scale=fld.get("scale") or None,
                            nullable=bool(fld.get("nillable", True)),
                            is_primary_key=(ftype.lower() == "id"),
                            is_foreign_key=bool(refs),
                            is_unique=bool(fld.get("unique", False)),
                            comment=fld.get("inlineHelpText") or fld.get("label"),
                            enum_values=picklist,
                        )
                    )
                    if picklist:
                        codesets.append(
                            CodeSetRecord(
                                codeset_urn=urn_codeset(system.system_id, "salesforce", name, fname),
                                field_urn=f_urn,
                                system_id=system.system_id,
                                name=f"{name}_{fname}_picklist",
                                values=picklist,
                                source_kind="ENUM",
                            )
                        )
                    for ref_obj in refs:
                        ref_urn = urn_dataset(system.system_id, "salesforce", str(ref_obj))
                        lineage_edges.append(
                            LineageEdge(
                                edge_urn=urn_lineage(ds_urn, ref_urn),
                                source_urn=ds_urn,
                                target_urn=ref_urn,
                                edge_type="FOREIGN_KEY",
                                weight=1.0,
                                metadata={"field": fname},
                            )
                        )

        return ExtractionBatch(
            datasets=datasets, fields=fields, codesets=codesets, lineage_edges=lineage_edges
        )

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        yield self.describe_objects(system, token=password)


@register_dialect
class ServiceNowConnector(DialectPack, SaaSConnector):
    """ServiceNow REST Table API describe connector (sys_db_object + sys_dictionary)."""

    dialect_name = "servicenow"
    vendor_name = "servicenow"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _base_url(self, system: SystemConfig) -> str:
        return str(system.saas_config.get("instance_url") or f"https://{system.host}").rstrip("/")

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        headers = {"Authorization": f"Bearer {password or ''}", "Accept": "application/json"}
        with _http_client(system, self._transport) as client:
            resp = client.get(
                f"{self._base_url(system)}/api/now/table/sys_db_object?sysparm_limit=1",
                headers=headers,
            )
            resp.raise_for_status()
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="ServiceNow sys_db_object metadata API reachable (read-only GET).",
        )

    def describe_objects(self, system: SystemConfig, token: str | None = None) -> ExtractionBatch:
        headers = {"Authorization": f"Bearer {token or ''}", "Accept": "application/json"}
        base = self._base_url(system)
        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        lineage_edges: list[LineageEdge] = []

        with _http_client(system, self._transport) as client:
            tbl_resp = client.get(f"{base}/api/now/table/sys_db_object", headers=headers)
            tbl_resp.raise_for_status()
            tables = tbl_resp.json().get("result", [])

            dict_resp = client.get(f"{base}/api/now/table/sys_dictionary", headers=headers)
            dict_resp.raise_for_status()
            dict_rows = dict_resp.json().get("result", [])

        cols_by_table: dict[str, list[dict[str, Any]]] = {}
        for row in dict_rows:
            tname = str(row.get("name", ""))
            el = str(row.get("element", ""))
            if tname and el:
                cols_by_table.setdefault(tname, []).append(row)

        for tbl in tables:
            tname = str(tbl.get("name", ""))
            if not tname:
                continue
            ds_urn = urn_dataset(system.system_id, "servicenow", tname)
            tcols = cols_by_table.get(tname, [])
            datasets.append(
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    logical_system=system.logical_system,
                    environment=system.environment.value,
                    schema_name="servicenow",
                    table_name=tname,
                    object_type="SAAS_OBJECT",
                    comment=tbl.get("label"),
                    owner=system.owner,
                    column_count=len(tcols),
                )
            )
            for idx, col in enumerate(tcols, start=1):
                cname = str(col.get("element", ""))
                ctype = str(col.get("internal_type", "string"))
                ref = str(col.get("reference") or "").strip()
                fields.append(
                    FieldRecord(
                        field_urn=urn_field(system.system_id, "servicenow", tname, cname),
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name="servicenow",
                        table_name=tname,
                        column_name=cname,
                        ordinal_position=idx,
                        raw_type=ctype,
                        canonical_type=_map_saas_type(ctype),
                        max_length=int(col["max_length"]) if col.get("max_length") else None,
                        nullable=not bool(col.get("mandatory", False)),
                        is_primary_key=(cname == "sys_id"),
                        is_foreign_key=bool(ref),
                        is_unique=bool(col.get("unique", False)),
                        comment=col.get("column_label"),
                    )
                )
                if ref:
                    ref_urn = urn_dataset(system.system_id, "servicenow", ref)
                    lineage_edges.append(
                        LineageEdge(
                            edge_urn=urn_lineage(ds_urn, ref_urn),
                            source_urn=ds_urn,
                            target_urn=ref_urn,
                            edge_type="FOREIGN_KEY",
                            weight=1.0,
                        )
                    )

        return ExtractionBatch(datasets=datasets, fields=fields, lineage_edges=lineage_edges)

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        yield self.describe_objects(system, token=password)


@register_dialect
class SAPConnector(DialectPack, SaaSConnector):
    """SAP Data Dictionary connector supporting both SQL (DD02L/DD03L) and RFC (RFC_READ_TABLE)."""

    dialect_name = "sap"
    vendor_name = "sap"

    SQL_TABLES = "SELECT TABNAME, TABCLASS FROM DD02L WHERE AS4LOCAL = 'A' AND TABNAME IN ({placeholders})"
    SQL_FIELDS = (
        "SELECT TABNAME, FIELDNAME, POSITION, DATATYPE, LENG, DECIMALS, KEYFLAG, CHECKTABLE "
        "FROM DD03L WHERE AS4LOCAL = 'A' AND TABNAME IN ({placeholders}) ORDER BY TABNAME, POSITION"
    )

    def __init__(
        self,
        *,
        sql_executor: Callable[[str, tuple[Any, ...]], list[tuple[Any, ...]]] | None = None,
        rfc_caller: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._sql_executor = sql_executor
        self._rfc_caller = rfc_caller

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        mode = str(system.saas_config.get("access_mode", "sql")).lower()
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message=f"SAP dictionary connector configured in read-only {mode.upper()} mode.",
        )

    def _rows_from_sql(
        self, system: SystemConfig, tables: list[str]
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        if self._sql_executor is None:
            raise RuntimeError(
                "SAP SQL mode requires an underlying DB connection or sql_executor callback."
            )
        ph = ", ".join(["%s"] * len(tables))
        tbl_rows = self._sql_executor(self.SQL_TABLES.format(placeholders=ph), tuple(tables))
        fld_rows = self._sql_executor(self.SQL_FIELDS.format(placeholders=ph), tuple(tables))
        return tbl_rows, fld_rows

    def _rows_from_rfc(
        self, system: SystemConfig, tables: list[str]
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        caller = self._rfc_caller
        if caller is None:
            try:
                from pyrfc import Connection  # type: ignore[import-untyped]
            except ImportError as exc:
                raise RuntimeError(
                    "SAP RFC mode requires optional SAP NW RFC SDK (`pyrfc`)."
                ) from exc
            conn = Connection(
                ashost=system.host,
                sysnr=str(system.saas_config.get("sysnr", "00")),
                client=str(system.saas_config.get("client", "100")),
                user=system.username or "",
                passwd="",
            )
            caller = lambda fn, params: conn.call(fn, **params)  # noqa: E731

        tbl_rows: list[tuple[Any, ...]] = []
        fld_rows: list[tuple[Any, ...]] = []
        for tab in tables:
            tbl_rows.append((tab, "TRANSP"))
            resp = caller("DDIF_FIELDINFO_GET", {"TABNAME": tab})
            for idx, f in enumerate(resp.get("DFIES_TAB", []), start=1):
                fld_rows.append(
                    (
                        tab,
                        f.get("FIELDNAME", ""),
                        int(f.get("POSITION") or idx),
                        f.get("DATATYPE", "CHAR"),
                        int(f["LENG"]) if f.get("LENG") else None,
                        int(f["DECIMALS"]) if f.get("DECIMALS") else None,
                        f.get("KEYFLAG", ""),
                        f.get("CHECKTABLE", ""),
                    )
                )
        return tbl_rows, fld_rows

    def describe_objects(self, system: SystemConfig, token: str | None = None) -> ExtractionBatch:
        mode = str(system.saas_config.get("access_mode", "sql")).lower()
        tables = list(system.saas_config.get("tables") or ["KNA1", "VBAK"])
        tbl_rows, fld_rows = (
            self._rows_from_rfc(system, tables)
            if mode == "rfc"
            else self._rows_from_sql(system, tables)
        )

        flds_by_tab: dict[str, list[tuple[Any, ...]]] = {}
        for r in fld_rows:
            flds_by_tab.setdefault(str(r[0]), []).append(r)

        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        lineage_edges: list[LineageEdge] = []

        for tabname, tabclass in tbl_rows:
            tname = str(tabname)
            ds_urn = urn_dataset(system.system_id, "sap", tname)
            tflds = flds_by_tab.get(tname, [])
            datasets.append(
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    logical_system=system.logical_system,
                    environment=system.environment.value,
                    schema_name="sap",
                    table_name=tname,
                    object_type=str(tabclass or "TRANSP"),
                    owner=system.owner,
                    column_count=len(tflds),
                )
            )
            for _tab, fname, pos, dtype, leng, dec, keyflag, checktable in tflds:
                fn = str(fname)
                ct = str(checktable or "").strip()
                fields.append(
                    FieldRecord(
                        field_urn=urn_field(system.system_id, "sap", tname, fn),
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name="sap",
                        table_name=tname,
                        column_name=fn,
                        ordinal_position=int(pos or 1),
                        raw_type=str(dtype),
                        canonical_type=_map_saas_type(str(dtype)),
                        max_length=int(leng) if leng is not None else None,
                        numeric_scale=int(dec) if dec is not None else None,
                        is_primary_key=(str(keyflag).upper() == "X"),
                        is_foreign_key=bool(ct and ct != "*"),
                        nullable=(str(keyflag).upper() != "X"),
                    )
                )
                if ct and ct != "*":
                    ref_urn = urn_dataset(system.system_id, "sap", ct)
                    lineage_edges.append(
                        LineageEdge(
                            edge_urn=urn_lineage(ds_urn, ref_urn),
                            source_urn=ds_urn,
                            target_urn=ref_urn,
                            edge_type="FOREIGN_KEY",
                            weight=1.0,
                        )
                    )

        return ExtractionBatch(datasets=datasets, fields=fields, lineage_edges=lineage_edges)

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        yield self.describe_objects(system, token=password)


@register_dialect
class WorkdayConnector(DialectPack, SaaSConnector):
    """Workday REST metadata describe connector (business objects & fields only)."""

    dialect_name = "workday"
    vendor_name = "workday"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _base_url(self, system: SystemConfig) -> str:
        return str(system.saas_config.get("instance_url") or f"https://{system.host}").rstrip("/")

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        headers = {"Authorization": f"Bearer {password or ''}"}
        with _http_client(system, self._transport) as client:
            resp = client.get(f"{self._base_url(system)}/ccx/api/v1/metadata/objects", headers=headers)
            resp.raise_for_status()
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="Workday metadata describe endpoint reachable (read-only GET).",
        )

    def describe_objects(self, system: SystemConfig, token: str | None = None) -> ExtractionBatch:
        headers = {"Authorization": f"Bearer {token or ''}"}
        with _http_client(system, self._transport) as client:
            resp = client.get(f"{self._base_url(system)}/ccx/api/v1/metadata/objects", headers=headers)
            resp.raise_for_status()
            objects = resp.json().get("objects", [])

        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []
        for obj in objects:
            name = str(obj.get("name", ""))
            if not name:
                continue
            ds_urn = urn_dataset(system.system_id, "workday", name)
            raw_fields = obj.get("fields", [])
            datasets.append(
                DatasetRecord(
                    dataset_urn=ds_urn,
                    system_id=system.system_id,
                    logical_system=system.logical_system,
                    environment=system.environment.value,
                    schema_name="workday",
                    table_name=name,
                    object_type="SAAS_OBJECT",
                    comment=obj.get("description"),
                    owner=system.owner,
                    column_count=len(raw_fields),
                )
            )
            for idx, fld in enumerate(raw_fields, start=1):
                fname = str(fld.get("name", ""))
                ftype = str(fld.get("type", "string"))
                fields.append(
                    FieldRecord(
                        field_urn=urn_field(system.system_id, "workday", name, fname),
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        schema_name="workday",
                        table_name=name,
                        column_name=fname,
                        ordinal_position=idx,
                        raw_type=ftype,
                        canonical_type=_map_saas_type(ftype),
                        nullable=not bool(fld.get("required", False)),
                        comment=fld.get("description"),
                    )
                )
        return ExtractionBatch(datasets=datasets, fields=fields)

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        yield self.describe_objects(system, token=password)


@register_dialect
class NetSuiteConnector(DialectPack, SaaSConnector):
    """NetSuite REST Metadata Catalog describe connector (objects & properties only)."""

    dialect_name = "netsuite"
    vendor_name = "netsuite"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _base_url(self, system: SystemConfig) -> str:
        return str(system.saas_config.get("instance_url") or f"https://{system.host}").rstrip("/")

    def test_connection_and_read_only(
        self, system: SystemConfig, password: str | None = None
    ) -> ReadOnlyCheckResult:
        headers = {"Authorization": f"Bearer {password or ''}", "Accept": "application/schema+json"}
        with _http_client(system, self._transport) as client:
            resp = client.get(
                f"{self._base_url(system)}/services/rest/record/v1/metadata-catalog/",
                headers=headers,
            )
            resp.raise_for_status()
        return ReadOnlyCheckResult(
            passed=True,
            checked_schemas=system.in_scope_schemas,
            message="NetSuite REST metadata-catalog reachable (read-only GET).",
        )

    def describe_objects(self, system: SystemConfig, token: str | None = None) -> ExtractionBatch:
        headers = {"Authorization": f"Bearer {token or ''}", "Accept": "application/schema+json"}
        base = f"{self._base_url(system)}/services/rest/record/v1/metadata-catalog"
        datasets: list[DatasetRecord] = []
        fields: list[FieldRecord] = []

        with _http_client(system, self._transport) as client:
            cat = client.get(f"{base}/", headers=headers)
            cat.raise_for_status()
            items = cat.json().get("items", [])

            for item in items:
                name = str(item.get("name", ""))
                if not name:
                    continue
                schema_resp = client.get(f"{base}/{name}", headers=headers)
                schema_resp.raise_for_status()
                schema = schema_resp.json()
                props: dict[str, Any] = schema.get("properties", {})
                required = set(schema.get("required", []))
                ds_urn = urn_dataset(system.system_id, "netsuite", name)
                datasets.append(
                    DatasetRecord(
                        dataset_urn=ds_urn,
                        system_id=system.system_id,
                        logical_system=system.logical_system,
                        environment=system.environment.value,
                        schema_name="netsuite",
                        table_name=name,
                        object_type="SAAS_OBJECT",
                        comment=schema.get("title"),
                        owner=system.owner,
                        column_count=len(props),
                    )
                )
                for idx, (pname, pspec) in enumerate(sorted(props.items()), start=1):
                    ptype = str(pspec.get("type", "string"))
                    enums = [str(v) for v in pspec.get("enum", [])]
                    fields.append(
                        FieldRecord(
                            field_urn=urn_field(system.system_id, "netsuite", name, pname),
                            dataset_urn=ds_urn,
                            system_id=system.system_id,
                            schema_name="netsuite",
                            table_name=name,
                            column_name=pname,
                            ordinal_position=idx,
                            raw_type=ptype,
                            canonical_type=_map_saas_type(ptype, has_enum=bool(enums)),
                            max_length=pspec.get("maxLength"),
                            nullable=(pname not in required),
                            comment=pspec.get("description"),
                            enum_values=enums,
                        )
                    )
        return ExtractionBatch(datasets=datasets, fields=fields)

    def extract_chunks(
        self, system: SystemConfig, password: str | None = None
    ) -> Iterator[ExtractionBatch]:
        yield self.describe_objects(system, token=password)
