from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from ..connection import OneCGateway
from ..models import (
    ConnectionOptions,
    DocumentMovementsRequest,
    GetObjectByUidRequest,
    GetObjectRequest,
    MetadataObjectByUidRequest,
    MetadataRequest,
    QueryRequest,
)
from ..safety import SafetyPolicy


def register_read_tools(mcp: FastMCP, gateway: OneCGateway, safety: SafetyPolicy) -> None:
    def _effective_max_rows(requested_max_rows: int | None) -> int | None:
        if requested_max_rows is None:
            return safety.max_rows
        if safety.max_rows is None:
            return requested_max_rows
        return min(requested_max_rows, safety.max_rows)

    @mcp.tool()
    def ping_infobase(request: ConnectionOptions) -> dict:
        """Validate connector selection and establish a 1C connection."""
        return {
            "ok": True,
            "max_rows_policy": safety.max_rows,
            **gateway.ping(request),
        }

    @mcp.tool()
    def get_metadata(request: MetadataRequest) -> dict:
        """Read 1C metadata collections."""
        connector_info = gateway.ping(request)
        return {
            **connector_info,
            "metadata": gateway.get_metadata(request, request.include_collections),
        }

    @mcp.tool()
    def get_metadata_object_by_uid(request: MetadataObjectByUidRequest) -> dict:
        """Find a 1C metadata object by UUID/UID and return its metadata type."""
        connector_info = gateway.ping(request)
        return {
            **connector_info,
            **gateway.get_metadata_object_by_uid(
                request,
                request.uid,
                request.include_collections,
                request.include_nested,
            ),
        }

    @mcp.tool()
    def execute_query(request: QueryRequest) -> dict:
        """Execute a readonly 1C query and return JSON-friendly rows."""
        effective_max_rows = _effective_max_rows(request.max_rows)
        safety.ensure_readonly_query(request.query)
        payload = gateway.execute_query(request, request.query, effective_max_rows)
        payload["effective_max_rows"] = effective_max_rows
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def get_object(request: GetObjectRequest) -> dict:
        """Read a single 1C object by manager path and lookup key."""
        payload = gateway.get_object(
            request,
            request.manager_path,
            request.lookup,
            request.fields,
        )
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def get_object_by_uid(request: GetObjectByUidRequest) -> dict:
        """Read a single 1C object by manager path and object UUID/UID."""
        payload = gateway.get_object_by_uid(
            request,
            request.manager_path,
            request.uid,
            request.fields,
        )
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def get_document_movements(request: DocumentMovementsRequest) -> dict:
        """Read movement record sets for a document."""
        effective_max_rows = _effective_max_rows(request.max_rows)
        payload = gateway.get_document_movements(
            request,
            request.manager_path,
            request.lookup,
            request.uid,
            request.registers,
            request.fields,
            effective_max_rows,
        )
        payload["effective_max_rows"] = effective_max_rows
        payload.update(gateway.ping(request))
        return payload
