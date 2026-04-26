# 1C MCP Server

Python MCP server for working with 1C infobases over COMConnector on Windows.

## What it does

- Connects to a file or server 1C infobase passed in each tool request.
- Can save reusable connection profiles with path, login, and password.
- Selects the COM connector dynamically for platform `8.5` or `8.3`.
- Supports readonly queries, metadata lookup, object reads, lightweight analytics, and restricted write tools.
- Keeps write operations behind an explicit confirmation flag and environment-based allowlists.

## Requirements

- Windows host.
- Python 3.11+.
- Installed 1C platform with a registered COM connector.
- A working connector for either:
  - `V85.COMConnector` for platform `8.5`
  - `V83.COMConnector` for platform `8.3`

The server tries to detect the installed platform version from the registry and then prefers the matching connector. If that lookup is unavailable, it falls back to trying `V85.COMConnector` and then `V83.COMConnector`.

## Install

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

## Run

```powershell
onec-mcp-server
```

This starts the MCP server over `stdio`.

## Diagnostics log

The server can write a detailed rotating diagnostics log to a file.

Project configuration in `.cursor/mcp.json` enables it by default with:

```powershell
$env:ONEC_MCP_LOG_LEVEL = "DEBUG"
$env:ONEC_MCP_LOG_PATH = "${workspaceFolder}/.cursor/logs/onec-mcp-server.log"
```

The log includes:

- server startup;
- profile storage operations;
- connector selection;
- COM connection open/reconnect events;
- tool execution timing;
- query text in truncated form;
- full Python tracebacks for failures.

Passwords are masked in structured argument logging.

## Saved connection profiles

The server can store connection profiles locally and then reuse them by `profile_name`.

- Profile metadata is stored in `connection-profiles.json` under the local app data folder.
- Passwords are stored with Windows DPAPI when `pywin32` is available.
- The `list_connection_profiles` tool never returns saved passwords.

### Save a profile

```json
{
  "profile_name": "demo-file-base",
  "address": {
    "kind": "file",
    "path": "C:\\\\Bases\\\\Demo"
  },
  "credentials": {
    "username": "Admin",
    "password": "secret"
  },
  "connector_version": "auto"
}
```

### Use a saved profile

```json
{
  "profile_name": "demo-file-base",
  "query": "SELECT ...",
  "max_rows": 250
}
```

## Safety configuration

Write operations are disabled by default.

Set the following variables to allow restricted writes:

```powershell
$env:ONEC_WRITE_ENABLED = "true"
$env:ONEC_ALLOWED_WRITE_MANAGERS = "Catalogs.Customers,Documents.SalesOrder"
$env:ONEC_ALLOWED_WRITE_FIELDS = "Catalogs.Customers=Description,Comment;Documents.SalesOrder=Comment"
```

- `ONEC_ALLOWED_WRITE_MANAGERS` is a comma-separated list.
- `ONEC_ALLOWED_WRITE_FIELDS` maps a manager to the fields that may be changed.
- `confirm=true` is still required in each write request.
- Arbitrary 1C code execution is disabled separately. Set `ONEC_CODE_EXECUTION_ENABLED=true` and pass `confirm=true` to use `execute_1c_code`.
- Read tools return all rows by default. Set `max_rows` in a request, or `ONEC_MAX_ROWS` in the environment, only when you need an explicit cap.

## MCP tools

- `ping_infobase`: validate connector selection and access to the target infobase.
- `save_connection_profile`: save path, login, password, and connector preference.
- `list_connection_profiles`: list saved profiles without returning passwords.
- `delete_connection_profile`: remove a saved profile.
- `get_metadata`: list available metadata collections.
- `get_metadata_object_by_uid`: find a metadata object by UUID/UID and return its type.
- `execute_query`: run a readonly 1C query; `max_rows` is optional.
- `get_object`: fetch a single object by manager path and lookup key.
- `get_object_by_uid`: fetch a single object by manager path and object UUID/UID.
- `get_document_movements`: read movement record sets for a document.
- `analyze_data`: compute summary stats over a readonly query result.
- `dry_run_write`: preview whether a write is allowed.
- `create_object`: create a new object for an allowed manager.
- `update_object_fields`: update fields on an allowed object.
- `post_document`: post an allowed document.
- `clear_document_movements`: clear movement record sets for an allowed document.
- `execute_1c_code`: execute arbitrary 1C code or evaluate a 1C expression when explicitly enabled.

Example metadata UID lookup:

```json
{
  "profile_name": "main-base",
  "uid": "11111111-1111-1111-1111-111111111111",
  "include_collections": ["Documents"],
  "include_nested": true
}
```

Example object UID lookup:

```json
{
  "profile_name": "main-base",
  "manager_path": "Catalogs.Номенклатура",
  "uid": "11111111-1111-1111-1111-111111111111",
  "fields": ["Code", "Description"]
}
```

Example document movements lookup:

```json
{
  "profile_name": "main-base",
  "manager_path": "Documents.ВводНачальныхОстатков",
  "lookup": {
    "number": "0000-000001",
    "date": "2024-12-31T23:59:59"
  },
  "registers": ["НоменклатураНаСкладе"],
  "fields": ["Period", "Количество", "Сумма"]
}
```

Example clearing document movements:

```json
{
  "profile_name": "main-base",
  "manager_path": "Documents.ВводНачальныхОстатков",
  "uid": "11111111-1111-1111-1111-111111111111",
  "registers": ["НоменклатураНаСкладе"],
  "confirm": true
}
```

Example arbitrary 1C code execution:

```json
{
  "profile_name": "main-base",
  "mode": "execute",
  "code": "Сообщить(\"Hello from MCP\");",
  "confirm": true
}
```

Example 1C expression evaluation:

```json
{
  "profile_name": "main-base",
  "mode": "evaluate",
  "code": "1 + 1",
  "confirm": true
}
```

## Tabular sections

`create_object` and `update_object_fields` now support document tabular sections through the `tabular_sections` field.

Each tabular section is passed by its object name, with rows and a `clear_existing` flag:

```json
{
  "profile_name": "main-base",
  "manager_path": "Documents.ВводНачальныхОстатков",
  "fields": {
    "Date": "2024-12-31T23:59:59",
    "Comment": "Opening balances from MCP"
  },
  "tabular_sections": {
    "Товары": {
      "clear_existing": true,
      "rows": [
        {
          "Номенклатура": "Товар 1",
          "Склад": "Основной",
          "Количество": 10
        },
        {
          "Номенклатура": "Товар 2",
          "Склад": "Основной",
          "Количество": 5
        }
      ]
    }
  },
  "confirm": true
}
```

Notes:

- The tabular section name must match the real 1C object property name.
- Row field names must match the real column names in that tabular section.
- `clear_existing=true` rewrites the section from scratch. Use `false` to append rows.
- Nested object properties can be written with dotted paths, for example `"ОбменДанными.Загрузка": true`, or as nested maps, for example `"ОбменДанными": {"Загрузка": true}`.

## Request shape examples

### File infobase

```json
{
  "address": {
    "kind": "file",
    "path": "C:\\\\Bases\\\\Demo"
  },
  "credentials": {
    "username": "Admin",
    "password": "secret"
  },
  "connector_version": "auto"
}
```

### Server infobase

```json
{
  "address": {
    "kind": "server",
    "server": "srv-1c",
    "ref": "AccountingDemo"
  },
  "credentials": {
    "username": "Admin",
    "password": "secret"
  },
  "connector_version": "auto"
}
```

### Readonly query

```json
{
  "address": {
    "kind": "server",
    "server": "srv-1c",
    "ref": "AccountingDemo"
  },
  "credentials": {
    "username": "Admin",
    "password": "secret"
  },
  "connector_version": "auto",
  "query": "SELECT ...",
  "max_rows": 250
}
```

### Safe update

```json
{
  "address": {
    "kind": "server",
    "server": "srv-1c",
    "ref": "AccountingDemo"
  },
  "credentials": {
    "username": "Admin",
    "password": "secret"
  },
  "manager_path": "Catalogs.Customers",
  "lookup": {
    "code": "000001"
  },
  "fields": {
    "Comment": "Updated through MCP"
  },
  "tabular_sections": {},
  "confirm": true
}
```

## Notes

- The server does not expose arbitrary BSL execution.
- Metadata manager paths are expected in the 1C external connection object model shape such as `Catalogs.Customers` or `Documents.SalesOrder`.
- Some object manager methods differ between 1C configurations. If your configuration uses custom patterns, extend the manager resolution logic in `src/onec_mcp_server/connection.py`.
