from __future__ import annotations

import json
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from ..connection import OneCGateway
from ..models import (
    ClearDocumentMovementsRequest,
    CreateObjectRequest,
    DryRunWriteRequest,
    ExecuteOneCCodeRequest,
    PostDocumentRequest,
    TabularSectionWrite,
    UpdateObjectFieldsRequest,
    UpdateObjectFieldsFromJsonFileRequest,
)
from ..safety import SafetyPolicy


def register_write_tools(
    mcp: FastMCP,
    gateway: OneCGateway,
    safety: SafetyPolicy,
) -> None:
    @mcp.tool()
    def dry_run_write(request: DryRunWriteRequest) -> dict:
        """Preview whether a write operation is allowed before executing it."""
        lookup_payload = None
        if request.lookup is not None:
            lookup_payload = request.lookup.model_dump(exclude_none=True)

        plan = safety.plan_write(
            action=request.action,
            manager_path=request.manager_path,
            fields=request.fields,
            tabular_sections={
                name: section.model_dump()
                for name, section in request.tabular_sections.items()
            },
            lookup=lookup_payload,
            confirm=request.confirm,
        )
        return {
            "action": plan.action,
            "manager_path": plan.manager_path,
            "lookup": plan.lookup,
            "fields": plan.fields,
            "tabular_sections": plan.tabular_sections,
            "allowed": plan.allowed,
            "warnings": plan.warnings,
        }

    @mcp.tool()
    def create_object(request: CreateObjectRequest) -> dict:
        """Create a new allowed 1C object and write it to the infobase."""
        safety.ensure_write_allowed(
            action="create",
            manager_path=request.manager_path,
            fields=request.fields,
            tabular_sections={
                name: section.model_dump()
                for name, section in request.tabular_sections.items()
            },
            lookup=None,
            confirm=request.confirm,
        )
        payload = gateway.create_object(
            request,
            request.manager_path,
            request.fields,
            request.tabular_sections,
        )
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def update_object_fields(request: UpdateObjectFieldsRequest) -> dict:
        """Update a single allowed 1C object and persist the change."""
        safety.ensure_write_allowed(
            action="update",
            manager_path=request.manager_path,
            fields=request.fields,
            tabular_sections={
                name: section.model_dump()
                for name, section in request.tabular_sections.items()
            },
            lookup=request.lookup.model_dump(exclude_none=True),
            confirm=request.confirm,
        )
        payload = gateway.update_object(
            request,
            request.manager_path,
            request.lookup,
            request.fields,
            request.tabular_sections,
        )
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def update_object_fields_from_json_file(
        request: UpdateObjectFieldsFromJsonFileRequest,
    ) -> dict:
        """Update one allowed 1C object using tabular rows loaded from a JSON file."""
        rows = json.loads(Path(request.rows_file_path).read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("rows_file_path must contain a JSON array of row objects.")

        tabular_sections = {
            request.tabular_section_name: TabularSectionWrite(
                rows=rows,
                clear_existing=request.clear_existing,
            )
        }

        safety.ensure_write_allowed(
            action="update",
            manager_path=request.manager_path,
            fields={},
            tabular_sections={
                name: section.model_dump()
                for name, section in tabular_sections.items()
            },
            lookup=request.lookup.model_dump(exclude_none=True),
            confirm=request.confirm,
        )
        payload = gateway.update_object(
            request,
            request.manager_path,
            request.lookup,
            {},
            tabular_sections,
        )
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def post_document(request: PostDocumentRequest) -> dict:
        """Post an allowed document object."""
        safety.ensure_write_allowed(
            action="post",
            manager_path=request.manager_path,
            fields={},
            tabular_sections={},
            lookup=request.lookup.model_dump(exclude_none=True),
            confirm=request.confirm,
        )
        payload = gateway.post_document(request, request.manager_path, request.lookup)
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def clear_document_movements(request: ClearDocumentMovementsRequest) -> dict:
        """Clear movement record sets for an allowed document."""
        lookup_payload = request.lookup.model_dump(exclude_none=True) if request.lookup else None
        safety.ensure_write_allowed(
            action="clear_movements",
            manager_path=request.manager_path,
            fields={},
            tabular_sections={},
            lookup=lookup_payload,
            confirm=request.confirm,
        )
        payload = gateway.clear_document_movements(
            request,
            request.manager_path,
            request.lookup,
            request.uid,
            request.registers,
        )
        payload.update(gateway.ping(request))
        return payload

    @mcp.tool()
    def execute_1c_code(request: ExecuteOneCCodeRequest) -> dict:
        """Execute arbitrary 1C code in the infobase context."""
        safety.ensure_code_execution_allowed(confirm=request.confirm)
        payload = gateway.execute_1c_code(request, request.mode, request.code)
        payload.update(gateway.ping(request))
        return payload
