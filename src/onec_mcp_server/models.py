from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


ConnectorPreference = Literal["auto", "8.3", "8.5"]
AnalysisMode = Literal["summary", "top_values", "date_range"]


class Credentials(BaseModel):
    username: str | None = Field(default=None, description="1C username.")
    password: str | None = Field(default=None, description="1C password.")


class InfobaseAddress(BaseModel):
    kind: Literal["file", "server"] = Field(
        ...,
        description="Use 'file' for a file infobase or 'server' for a server infobase.",
    )
    path: str | None = Field(default=None, description="Path to a file infobase.")
    server: str | None = Field(default=None, description="1C server host or cluster.")
    ref: str | None = Field(default=None, description="Infobase reference name.")

    @model_validator(mode="after")
    def validate_shape(self) -> "InfobaseAddress":
        if self.kind == "file" and not self.path:
            raise ValueError("path is required for file infobases")
        if self.kind == "server" and (not self.server or not self.ref):
            raise ValueError("server and ref are required for server infobases")
        return self


class ConnectionOptions(BaseModel):
    profile_name: str | None = Field(
        default=None,
        description="Saved connection profile name. Use this instead of address/credentials.",
    )
    address: InfobaseAddress | None = Field(
        default=None,
        description="Direct infobase address. Omit when using profile_name.",
    )
    credentials: Credentials = Field(default_factory=Credentials)
    connector_version: ConnectorPreference = Field(
        default="auto",
        description="Connector selection policy: auto, 8.3, or 8.5.",
    )

    @model_validator(mode="after")
    def validate_connection_source(self) -> "ConnectionOptions":
        if self.profile_name and self.address is not None:
            raise ValueError("Use either profile_name or address, not both")
        if not self.profile_name and self.address is None:
            raise ValueError("Either profile_name or address must be provided")
        return self


class SaveConnectionProfileRequest(BaseModel):
    profile_name: str = Field(..., description="Unique profile name.")
    address: InfobaseAddress
    credentials: Credentials = Field(default_factory=Credentials)
    connector_version: ConnectorPreference = Field(
        default="auto",
        description="Default connector preference saved with the profile.",
    )


class DeleteConnectionProfileRequest(BaseModel):
    profile_name: str = Field(..., description="Profile name to delete.")


class QueryRequest(ConnectionOptions):
    query: str = Field(..., description="Readonly 1C query text.")
    max_rows: int | None = Field(
        default=None,
        ge=1,
        description="Optional row limit. Omit to return all rows.",
    )


class MetadataRequest(ConnectionOptions):
    include_collections: list[str] | None = Field(
        default=None,
        description="Optional metadata collection names to include.",
    )


class MetadataObjectByUidRequest(ConnectionOptions):
    uid: str = Field(..., description="1C metadata object UUID/UID.")
    include_collections: list[str] | None = Field(
        default=None,
        description="Optional metadata collection names to search.",
    )
    include_nested: bool = Field(
        default=True,
        description="Search nested metadata objects such as attributes and tabular sections.",
    )


class ObjectLookup(BaseModel):
    code: str | None = None
    description: str | None = None
    number: str | None = None
    date: str | None = Field(
        default=None,
        description="Optional document date for resolving periodic document numbers.",
    )

    @model_validator(mode="after")
    def validate_lookup(self) -> "ObjectLookup":
        provided = [self.code, self.description, self.number]
        if sum(1 for value in provided if value is not None) != 1:
            raise ValueError("Provide exactly one of code, description, or number")
        return self


class GetObjectRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Manager path such as Catalogs.Customers or Documents.SalesOrder.",
    )
    lookup: ObjectLookup
    fields: list[str] = Field(
        default_factory=list,
        description="Optional fields to read from the object. Empty means common fields only.",
    )


class GetObjectByUidRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Manager path such as Catalogs.Customers or Documents.SalesOrder.",
    )
    uid: str = Field(..., description="1C object reference UUID/UID.")
    fields: list[str] = Field(
        default_factory=list,
        description="Optional fields to read from the object. Empty means common fields only.",
    )


class DocumentMovementsRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Document manager path such as Documents.SalesOrder.",
    )
    lookup: ObjectLookup | None = None
    uid: str | None = Field(default=None, description="Document reference UUID/UID.")
    registers: list[str] = Field(
        default_factory=list,
        description="Optional movement register names to read. Empty means all available movements.",
    )
    fields: list[str] = Field(
        default_factory=list,
        description="Optional record fields to read. Empty means common and metadata-derived fields.",
    )
    max_rows: int | None = Field(
        default=None,
        ge=1,
        description="Optional row limit. Omit to return all rows.",
    )

    @model_validator(mode="after")
    def validate_document_identity(self) -> "DocumentMovementsRequest":
        if (self.lookup is None) == (self.uid is None):
            raise ValueError("Provide exactly one of lookup or uid")
        return self


class ClearDocumentMovementsRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Allowed document manager path such as Documents.SalesOrder.",
    )
    lookup: ObjectLookup | None = None
    uid: str | None = Field(default=None, description="Document reference UUID/UID.")
    registers: list[str] = Field(
        default_factory=list,
        description="Optional movement register names to clear. Empty means all available movements.",
    )
    confirm: bool = Field(
        default=False,
        description="Must be true to clear document movements.",
    )

    @model_validator(mode="after")
    def validate_document_identity(self) -> "ClearDocumentMovementsRequest":
        if (self.lookup is None) == (self.uid is None):
            raise ValueError("Provide exactly one of lookup or uid")
        return self


class ExecuteOneCCodeRequest(ConnectionOptions):
    mode: Literal["execute", "evaluate"] = Field(
        default="execute",
        description="'execute' runs statements, 'evaluate' evaluates an expression.",
    )
    code: str = Field(..., description="1C code or expression to run in the infobase context.")
    confirm: bool = Field(
        default=False,
        description="Must be true to execute arbitrary 1C code.",
    )


class AnalyzeDataRequest(QueryRequest):
    mode: AnalysisMode = "summary"
    field: str | None = Field(
        default=None,
        description="Field to analyze for top_values or date_range modes.",
    )
    top_n: int = Field(default=10, ge=1, le=100)


class TabularSectionWrite(BaseModel):
    rows: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Rows to write into the tabular section.",
    )
    clear_existing: bool = Field(
        default=True,
        description="Clear existing rows before writing the provided rows.",
    )


class CreateObjectRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Allowed manager path such as Catalogs.Customers.",
    )
    fields: dict[str, Any] = Field(default_factory=dict)
    tabular_sections: dict[str, TabularSectionWrite] = Field(default_factory=dict)
    confirm: bool = Field(
        default=False,
        description="Must be true to execute a mutating operation.",
    )


class UpdateObjectFieldsRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Allowed manager path such as Catalogs.Customers.",
    )
    lookup: ObjectLookup
    fields: dict[str, Any] = Field(default_factory=dict)
    tabular_sections: dict[str, TabularSectionWrite] = Field(default_factory=dict)
    confirm: bool = Field(
        default=False,
        description="Must be true to execute a mutating operation.",
    )


class UpdateObjectFieldsFromJsonFileRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Allowed manager path such as Catalogs.Customers.",
    )
    lookup: ObjectLookup
    tabular_section_name: str = Field(..., description="Tabular section to update.")
    rows_file_path: str = Field(..., description="UTF-8 JSON file containing row objects.")
    clear_existing: bool = Field(
        default=False,
        description="Clear existing rows before writing the provided rows.",
    )
    confirm: bool = Field(
        default=False,
        description="Must be true to execute a mutating operation.",
    )


class DryRunWriteRequest(BaseModel):
    manager_path: str
    action: Literal["create", "update", "post", "clear_movements"]
    fields: dict[str, Any] = Field(default_factory=dict)
    tabular_sections: dict[str, TabularSectionWrite] = Field(default_factory=dict)
    lookup: ObjectLookup | None = None
    confirm: bool = False


class PostDocumentRequest(ConnectionOptions):
    manager_path: str = Field(
        ...,
        description="Allowed document manager path such as Documents.SalesOrder.",
    )
    lookup: ObjectLookup
    confirm: bool = Field(
        default=False,
        description="Must be true to execute document posting.",
    )
