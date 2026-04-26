from __future__ import annotations

import contextlib
import datetime as dt
import sys
import time
from concurrent.futures import Future
from dataclasses import dataclass
from queue import Queue
from threading import Thread
from typing import Any, Iterable

try:
    import pythoncom
    import win32com.client
except ImportError:  # pragma: no cover - import is platform dependent
    pythoncom = None
    win32com = None

try:  # pragma: no cover - registry is Windows only
    import winreg
except ImportError:  # pragma: no cover - registry is Windows only
    winreg = None

from .models import (
    ConnectionOptions,
    Credentials,
    InfobaseAddress,
    ObjectLookup,
    TabularSectionWrite,
)
from .logging_utils import get_logger, sanitize_value, truncate_text
from .profile_store import ConnectionProfileStore, ProfileStoreError

logger = get_logger("connection")


class OneCConnectionError(RuntimeError):
    """Raised when the server cannot connect to 1C."""


class NonRetryableToolError(OneCConnectionError):
    """Raised when retrying the same tool call would not help."""


class QueryExecutionError(NonRetryableToolError):
    """Raised when a 1C query is invalid or cannot be executed."""


class ObjectNotFoundError(NonRetryableToolError):
    """Raised when a requested 1C object is not found."""


class WriteExecutionError(NonRetryableToolError):
    """Raised when a write request is invalid or cannot be applied."""


@dataclass(frozen=True, slots=True)
class ConnectorSpec:
    label: str
    prog_id: str


@dataclass(frozen=True, slots=True)
class ConnectorSelection:
    connector: ConnectorSpec
    installed_version: str | None
    tried_prog_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ResolvedConnectionOptions:
    address: InfobaseAddress
    credentials: Credentials
    connector_version: str
    profile_name: str | None


@dataclass(frozen=True, slots=True)
class WorkerRequest:
    selection: ConnectorSelection
    connection_string: str
    action_name: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    future: Future


CONNECTORS: dict[str, ConnectorSpec] = {
    "8.3": ConnectorSpec(label="8.3", prog_id="V83.COMConnector"),
    "8.5": ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
}

REGISTRY_CANDIDATES: tuple[tuple[int, str], ...] = (
    (getattr(winreg, "HKEY_LOCAL_MACHINE", 0), r"SOFTWARE\1C\1Cv8"),
    (getattr(winreg, "HKEY_LOCAL_MACHINE", 0), r"SOFTWARE\WOW6432Node\1C\1Cv8"),
    (getattr(winreg, "HKEY_CURRENT_USER", 0), r"SOFTWARE\1C\1Cv8"),
    (getattr(winreg, "HKEY_CURRENT_USER", 0), r"SOFTWARE\WOW6432Node\1C\1Cv8"),
)


def _is_registered_progid(prog_id: str) -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\CLSID"):
            return True
    except OSError:
        return False


def _ensure_windows_runtime() -> None:
    if sys.platform != "win32":
        raise OneCConnectionError("1C COM access is supported only on Windows.")
    if pythoncom is None or win32com is None:
        raise OneCConnectionError(
            "pywin32 is not available. Install project dependencies on Windows."
        )


def _read_registry_version() -> str | None:
    if winreg is None:
        return None

    for hive, subkey in REGISTRY_CANDIDATES:
        try:
            with winreg.OpenKey(hive, subkey) as handle:
                for value_name in ("Version", "CurrentVersion"):
                    try:
                        value, _ = winreg.QueryValueEx(handle, value_name)
                    except OSError:
                        continue
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        except OSError:
            continue
    return None


def _candidate_connector_labels(preference: str, installed_version: str | None) -> list[str]:
    labels: list[str] = []
    if preference in CONNECTORS:
        labels.append(preference)

    if installed_version:
        if installed_version.startswith("8.5"):
            labels.append("8.5")
        elif installed_version.startswith("8.3"):
            labels.append("8.3")

    labels.extend(["8.5", "8.3"])

    deduped: list[str] = []
    for label in labels:
        if label not in deduped:
            deduped.append(label)
    return deduped


def select_connector(preference: str) -> ConnectorSelection:
    _ensure_windows_runtime()

    installed_version = _read_registry_version()
    tried_prog_ids: list[str] = []

    for label in _candidate_connector_labels(preference, installed_version):
        connector = CONNECTORS[label]
        tried_prog_ids.append(connector.prog_id)
        if not _is_registered_progid(connector.prog_id):
            logger.debug("Connector not registered prog_id=%s", connector.prog_id)
            continue
        logger.info(
            "Selected connector label=%s prog_id=%s installed_version=%s",
            connector.label,
            connector.prog_id,
            installed_version,
        )
        return ConnectorSelection(
            connector=connector,
            installed_version=installed_version,
            tried_prog_ids=tuple(tried_prog_ids),
        )

    tried = ", ".join(tried_prog_ids) if tried_prog_ids else "<none>"
    raise OneCConnectionError(
        f"No registered 1C COM connector found. Tried: {tried}."
    )


def build_connection_string(address: InfobaseAddress, username: str | None, password: str | None) -> str:
    parts: list[str] = []
    if address.kind == "file":
        parts.append(f'File="{address.path}";')
    else:
        parts.append(f'Srvr="{address.server}";')
        parts.append(f'Ref="{address.ref}";')

    if username:
        parts.append(f'Usr="{username}";')
    if password:
        parts.append(f'Pwd="{password}";')

    return "".join(parts)


@contextlib.contextmanager
def managed_com():
    _ensure_windows_runtime()
    assert pythoncom is not None
    pythoncom.CoInitialize()
    try:
        yield
    finally:
        pythoncom.CoUninitialize()


def _call_method(target: Any, candidates: Iterable[str], *args: Any) -> Any:
    for name in candidates:
        attribute = getattr(target, name, None)
        if callable(attribute):
            return attribute(*args)
    raise AttributeError(
        f"None of the method names are available on COM object: {', '.join(candidates)}"
    )


def _get_attribute(target: Any, candidates: Iterable[str]) -> Any:
    for name in candidates:
        if hasattr(target, name):
            return getattr(target, name)
    raise AttributeError(
        f"None of the attribute names are available on COM object: {', '.join(candidates)}"
    )


def _collection_count(collection: Any) -> int:
    for name in ("Count", "Количество"):
        value = getattr(collection, name, None)
        if callable(value):
            return int(value())
        if value is not None:
            return int(value)
    raise AttributeError("Unsupported 1C collection shape")


def _collection_get(collection: Any, index: int) -> Any:
    return _call_method(collection, ("Get", "Получить"), index)


def _normalize_uid(value: Any) -> str:
    return str(value).strip().strip("{}").replace("-", "").lower()


def _metadata_uid(item: Any) -> str | None:
    value = _maybe_attribute(
        item,
        (
            "UUID",
            "УникальныйИдентификатор",
            "Id",
            "ID",
            "Идентификатор",
        ),
    )
    if value is None:
        return None
    return str(value)


def _metadata_object_payload(
    item: Any,
    *,
    collection_name: str,
    nested_collection: str | None = None,
    parent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "uid": _metadata_uid(item),
        "name": _maybe_attribute(item, ("Name", "Имя")),
        "full_name": _maybe_attribute(item, ("FullName", "ПолноеИмя")),
        "synonym": _maybe_attribute(item, ("Synonym", "Синоним")),
        "collection": collection_name,
        "object_type": nested_collection or collection_name,
    }
    if nested_collection:
        payload["nested_collection"] = nested_collection
    if parent:
        payload["parent"] = parent
    return payload


def _collection_to_names(collection: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index in range(_collection_count(collection)):
        item = _collection_get(collection, index)
        payload = {
            "name": _maybe_attribute(item, ("Name", "Имя")),
            "full_name": _maybe_attribute(item, ("FullName", "ПолноеИмя")),
            "synonym": _maybe_attribute(item, ("Synonym", "Синоним")),
        }
        attributes = _maybe_child_collection_to_names(item, ("Attributes", "Реквизиты"))
        if attributes:
            payload["attributes"] = attributes
        tabular_sections = _maybe_tabular_sections_to_names(item)
        if tabular_sections:
            payload["tabular_sections"] = tabular_sections
        items.append(payload)
    return items


def _maybe_child_collection_to_names(target: Any, candidates: Iterable[str]) -> list[dict[str, Any]]:
    for name in candidates:
        try:
            collection = getattr(target, name, None)
        except Exception:
            logger.debug("Cannot access metadata child collection %s", name, exc_info=True)
            continue
        if collection is None:
            continue
        try:
            return _collection_to_names(collection)
        except Exception:
            logger.debug("Cannot read metadata child collection %s", name, exc_info=True)
            continue
    return []


def _maybe_tabular_sections_to_names(target: Any) -> list[dict[str, Any]]:
    sections = _maybe_child_collection_to_names(target, ("TabularSections", "ТабличныеЧасти"))
    if not sections:
        return []
    for section in sections:
        # A document tabular section is queried as Document.<Doc>.<SectionName>.
        # Returning the exact names prevents guessing non-existent tables.
        section["query_table_part_name"] = section.get("name")
    return sections


def _maybe_attribute(target: Any, candidates: Iterable[str]) -> Any:
    for name in candidates:
        try:
            value = getattr(target, name)
        except Exception:
            continue
        if callable(value):
            try:
                return value()
            except Exception:
                continue
        return value
    return None


def normalize_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (list, tuple)):
        return [normalize_value(item) for item in value]

    common_ref = _maybe_attribute(value, ("Ref", "Ссылка"))
    if common_ref is not None and not isinstance(common_ref, (str, int, float, bool)):
        return {
            "repr": str(value),
            "ref": str(common_ref),
        }

    for property_name in ("Code", "Код", "Description", "Наименование", "Number", "Номер"):
        candidate = _maybe_attribute(value, (property_name,))
        if candidate is not None:
            return str(candidate)

    return str(value)


def normalize_query_text(query_text: str) -> str:
    normalized_lines: list[str] = []
    for line in query_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.lstrip()
        if stripped.startswith("|"):
            prefix_length = len(line) - len(stripped)
            line = (" " * prefix_length) + stripped[1:]
        normalized_lines.append(line)
    return "\n".join(normalized_lines).strip()


def parse_datetime_value(value: str) -> dt.datetime:
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise WriteExecutionError(
            f"Invalid date value {value!r}. Use ISO format, for example "
            "'2024-12-31T23:59:59'."
        ) from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return parsed


class OneCSession:
    def __init__(self, connection: Any, selection: ConnectorSelection) -> None:
        self.connection = connection
        self.selection = selection

    def connector_info(self) -> dict[str, Any]:
        return {
            "selected_connector_version": self.selection.connector.label,
            "selected_prog_id": self.selection.connector.prog_id,
            "installed_platform_version": self.selection.installed_version,
            "tried_prog_ids": list(self.selection.tried_prog_ids),
        }

    def execute_query(self, query_text: str, max_rows: int | None) -> dict[str, Any]:
        prepared_query = normalize_query_text(query_text)
        logger.debug("execute_query max_rows=%s query=%s", max_rows, truncate_text(prepared_query))
        try:
            query_object = self.new_object("Query", "Запрос", prepared_query)
            result = _call_method(query_object, ("Execute", "Выполнить"))
        except Exception as exc:
            message = str(exc)
            if "Член группы не найден" in message:
                logger.warning("Query group member error: %s", message)
                raise QueryExecutionError(
                    "1C query failed: group member not found. Use exact 1C metadata names "
                    "inside query text such as 'Справочник.Номенклатура' or "
                    "'Документ.ВводНачальныхОстатков', and exact field aliases from the "
                    "configuration."
                ) from exc
            logger.warning("Query failed: %s", message)
            raise QueryExecutionError(f"1C query failed: {message}") from exc

        table = None
        for name in ("Unload", "Выгрузить"):
            method = getattr(result, name, None)
            if callable(method):
                table = method()
                break
        if table is None:
            raise OneCConnectionError("The 1C query result does not support unloading.")

        rows = self._serialize_table(table, max_rows=max_rows)
        return rows

    def new_object(self, english_name: str, russian_name: str, *args: Any) -> Any:
        last_error: Exception | None = None
        for object_name in (english_name, russian_name):
            try:
                return _call_method(
                    self.connection,
                    ("NewObject", "НовыйObject", "НовыйОбъект"),
                    object_name,
                    *args,
                )
            except Exception as exc:
                last_error = exc
        raise OneCConnectionError(
            f"Cannot create 1C object '{english_name}'/'{russian_name}'. {last_error!s}"
        )

    def list_metadata(self, include_collections: list[str] | None = None) -> dict[str, Any]:
        metadata = _get_attribute(self.connection, ("Metadata", "Метаданные"))
        collection_names = include_collections or [
            "Catalogs",
            "Справочники",
            "Documents",
            "Документы",
            "InformationRegisters",
            "РегистрыСведений",
            "AccumulationRegisters",
            "РегистрыНакопления",
            "Enumerations",
            "Перечисления",
            "Constants",
            "Константы",
        ]
        payload: dict[str, Any] = {}
        for collection_name in collection_names:
            try:
                collection = getattr(metadata, collection_name, None)
            except Exception:
                logger.debug("Cannot access metadata collection %s", collection_name, exc_info=True)
                continue
            if collection is None:
                continue
            payload[collection_name] = _collection_to_names(collection)
        return payload

    def get_metadata_object_by_uid(
        self,
        uid: str,
        include_collections: list[str] | None = None,
        include_nested: bool = True,
    ) -> dict[str, Any]:
        metadata = _get_attribute(self.connection, ("Metadata", "Метаданные"))
        target_uid = _normalize_uid(uid)

        direct_match = self._try_find_metadata_by_uid(metadata, uid, target_uid)
        if direct_match is not None:
            return {
                "found": True,
                "uid": uid,
                "match": direct_match,
                "search_strategy": "metadata_find_by_uid",
            }

        scanned_match = self._scan_metadata_by_uid(
            metadata,
            target_uid,
            include_collections=include_collections,
            include_nested=include_nested,
        )
        return {
            "found": scanned_match is not None,
            "uid": uid,
            "match": scanned_match,
            "search_strategy": "metadata_scan",
        }

    def _try_find_metadata_by_uid(
        self,
        metadata: Any,
        uid: str,
        target_uid: str,
    ) -> dict[str, Any] | None:
        uid_values: list[Any] = [uid]
        try:
            uid_values.append(self.new_object("UUID", "УникальныйИдентификатор", uid))
        except Exception:
            logger.debug("Cannot create 1C UUID object for metadata lookup", exc_info=True)

        for method_name in (
            "FindByUUID",
            "FindByUID",
            "НайтиПоУникальномуИдентификатору",
            "НайтиПоUUID",
        ):
            method = getattr(metadata, method_name, None)
            if not callable(method):
                continue
            for uid_value in uid_values:
                try:
                    item = method(uid_value)
                except Exception:
                    continue
                if item is None:
                    continue
                item_uid = _metadata_uid(item)
                if item_uid is None or _normalize_uid(item_uid) == target_uid:
                    return _metadata_object_payload(
                        item,
                        collection_name="metadata",
                    )
        return None

    def _scan_metadata_by_uid(
        self,
        metadata: Any,
        target_uid: str,
        *,
        include_collections: list[str] | None,
        include_nested: bool,
    ) -> dict[str, Any] | None:
        collection_names = include_collections or [
            "Catalogs",
            "Справочники",
            "Documents",
            "Документы",
            "InformationRegisters",
            "РегистрыСведений",
            "AccumulationRegisters",
            "РегистрыНакопления",
            "AccountingRegisters",
            "РегистрыБухгалтерии",
            "ChartsOfAccounts",
            "ПланыСчетов",
            "Enumerations",
            "Перечисления",
            "Constants",
            "Константы",
        ]
        for collection_name in collection_names:
            try:
                collection = getattr(metadata, collection_name, None)
            except Exception:
                logger.debug("Cannot access metadata collection %s", collection_name, exc_info=True)
                continue
            if collection is None:
                continue
            match = self._scan_metadata_collection_by_uid(
                collection,
                collection_name=collection_name,
                target_uid=target_uid,
                include_nested=include_nested,
            )
            if match is not None:
                return match
        return None

    def _scan_metadata_collection_by_uid(
        self,
        collection: Any,
        *,
        collection_name: str,
        target_uid: str,
        include_nested: bool,
    ) -> dict[str, Any] | None:
        for index in range(_collection_count(collection)):
            item = _collection_get(collection, index)
            item_uid = _metadata_uid(item)
            if item_uid is not None and _normalize_uid(item_uid) == target_uid:
                return _metadata_object_payload(item, collection_name=collection_name)

            if include_nested:
                nested_match = self._scan_nested_metadata_by_uid(
                    item,
                    collection_name=collection_name,
                    target_uid=target_uid,
                )
                if nested_match is not None:
                    return nested_match
        return None

    def _scan_nested_metadata_by_uid(
        self,
        item: Any,
        *,
        collection_name: str,
        target_uid: str,
    ) -> dict[str, Any] | None:
        parent = {
            "uid": _metadata_uid(item),
            "name": _maybe_attribute(item, ("Name", "Имя")),
            "full_name": _maybe_attribute(item, ("FullName", "ПолноеИмя")),
        }
        for child_collection_name in (
            "Attributes",
            "Реквизиты",
            "TabularSections",
            "ТабличныеЧасти",
            "Dimensions",
            "Измерения",
            "Resources",
            "Ресурсы",
        ):
            try:
                child_collection = getattr(item, child_collection_name, None)
            except Exception:
                continue
            if child_collection is None:
                continue
            for child_index in range(_collection_count(child_collection)):
                child = _collection_get(child_collection, child_index)
                child_uid = _metadata_uid(child)
                if child_uid is not None and _normalize_uid(child_uid) == target_uid:
                    return _metadata_object_payload(
                        child,
                        collection_name=collection_name,
                        nested_collection=child_collection_name,
                        parent=parent,
                    )
        return None

    def get_object(
        self,
        manager_path: str,
        lookup: ObjectLookup,
        fields: list[str],
    ) -> dict[str, Any]:
        manager = self.resolve_manager(manager_path)
        reference = self.find_reference(manager, lookup)
        obj = _call_method(reference, ("GetObject", "ПолучитьОбъект"))
        data = self._read_object_data(obj, reference, manager_path, fields)
        data["lookup"] = lookup.model_dump(exclude_none=True)
        return data

    def get_object_by_uid(
        self,
        manager_path: str,
        uid: str,
        fields: list[str],
    ) -> dict[str, Any]:
        manager = self.resolve_manager(manager_path)
        reference = self.find_reference_by_uid(manager, uid)
        obj = _call_method(reference, ("GetObject", "ПолучитьОбъект"))
        data = self._read_object_data(obj, reference, manager_path, fields)
        data["uid"] = uid
        return data

    def get_document_movements(
        self,
        manager_path: str,
        lookup: ObjectLookup | None,
        uid: str | None,
        registers: list[str],
        fields: list[str],
        max_rows: int | None,
    ) -> dict[str, Any]:
        reference = self._resolve_document_reference(manager_path, lookup, uid)
        obj = _call_method(reference, ("GetObject", "ПолучитьОбъект"))
        movements = self._get_document_movements_collection(obj)
        movement_sets = self._select_movement_record_sets(movements, registers)
        return {
            "manager_path": manager_path,
            "reference": str(reference),
            "lookup": lookup.model_dump(exclude_none=True) if lookup else None,
            "uid": uid,
            "movements": [
                self._read_movement_record_set(name, record_set, fields, max_rows)
                for name, record_set in movement_sets
            ],
        }

    def clear_document_movements(
        self,
        manager_path: str,
        lookup: ObjectLookup | None,
        uid: str | None,
        registers: list[str],
    ) -> dict[str, Any]:
        reference = self._resolve_document_reference(manager_path, lookup, uid)
        obj = _call_method(reference, ("GetObject", "ПолучитьОбъект"))
        movements = self._get_document_movements_collection(obj)
        movement_sets = self._select_movement_record_sets(movements, registers)
        cleared: list[dict[str, Any]] = []
        for name, record_set in movement_sets:
            before_count = self._read_record_set_before_change(record_set)
            self._clear_movement_record_set(record_set)
            cleared.append(
                {
                    "register": name,
                    "rows_before_clear": before_count,
                    "cleared": True,
                }
            )
        return {
            "manager_path": manager_path,
            "reference": str(reference),
            "lookup": lookup.model_dump(exclude_none=True) if lookup else None,
            "uid": uid,
            "cleared_movements": cleared,
        }

    def execute_1c_code(self, mode: str, code: str) -> dict[str, Any]:
        started = time.perf_counter()
        if mode == "execute":
            result = self._call_global_1c_code_method(
                ("Execute", "Выполнить"),
                code,
            )
        elif mode == "evaluate":
            result = self._call_global_1c_code_method(
                ("Evaluate", "Eval", "Вычислить"),
                code,
            )
        else:
            raise WriteExecutionError(f"Unsupported 1C code execution mode: {mode}")

        return {
            "mode": mode,
            "executed": True,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "result": normalize_value(result),
        }

    def _call_global_1c_code_method(self, candidates: Iterable[str], code: str) -> Any:
        last_error: Exception | None = None
        for method_name in candidates:
            method = getattr(self.connection, method_name, None)
            if not callable(method):
                continue
            try:
                return method(code)
            except Exception as exc:
                last_error = exc
                break
        if last_error is not None:
            raise WriteExecutionError(
                f"1C code execution failed: {last_error!s}"
            ) from last_error
        raise WriteExecutionError(
            "The 1C external connection does not expose a global code execution "
            "method. Tried: " + ", ".join(candidates)
        )

    def _resolve_document_reference(
        self,
        manager_path: str,
        lookup: ObjectLookup | None,
        uid: str | None,
    ) -> Any:
        manager = self.resolve_manager(manager_path)
        if uid is not None:
            return self.find_reference_by_uid(manager, uid)
        if lookup is None:
            raise OneCConnectionError("Document lookup or uid is required.")
        return self.find_reference(manager, lookup)

    def _get_document_movements_collection(self, obj: Any) -> Any:
        movements = _maybe_attribute(obj, ("Movements", "Движения"))
        if movements is None:
            raise OneCConnectionError("The document object does not expose movements.")
        return movements

    def _select_movement_record_sets(
        self,
        movements: Any,
        registers: list[str],
    ) -> list[tuple[str, Any]]:
        if registers:
            result: list[tuple[str, Any]] = []
            for register_name in registers:
                try:
                    record_set = getattr(movements, register_name)
                except Exception as exc:
                    raise ObjectNotFoundError(
                        f"Movement register '{register_name}' does not exist on the document."
                    ) from exc
                result.append((register_name, record_set))
            return result

        try:
            return [
                (self._movement_record_set_name(record_set, index), record_set)
                for index in range(_collection_count(movements))
                for record_set in [_collection_get(movements, index)]
            ]
        except Exception as exc:
            raise OneCConnectionError(
                "Cannot enumerate document movements. Pass explicit register names."
            ) from exc

    def _movement_record_set_name(self, record_set: Any, index: int) -> str:
        metadata = self._record_set_metadata(record_set)
        if metadata is not None:
            name = _maybe_attribute(metadata, ("Name", "Имя", "FullName", "ПолноеИмя"))
            if name:
                return str(name)
        return f"movement_{index}"

    def _record_set_metadata(self, record_set: Any) -> Any | None:
        metadata = _maybe_attribute(record_set, ("Metadata", "Метаданные"))
        return metadata

    def _read_movement_record_set(
        self,
        name: str,
        record_set: Any,
        fields: list[str],
        max_rows: int | None,
    ) -> dict[str, Any]:
        self._read_record_set_before_change(record_set)
        row_fields = fields or self._movement_record_fields(record_set)
        rows: list[dict[str, Any]] = []
        total_rows = _collection_count(record_set)
        for index in range(min(total_rows, max_rows)):
            row = _collection_get(record_set, index)
            payload = {
                field_name: normalize_value(_maybe_attribute(row, (field_name,)))
                for field_name in row_fields
                if _maybe_attribute(row, (field_name,)) is not None
            }
            rows.append(payload)
        return {
            "register": name,
            "row_count": total_rows,
            "returned_rows": len(rows),
            "fields": row_fields,
            "rows": rows,
        }

    def _read_record_set_before_change(self, record_set: Any) -> int:
        read_method = getattr(record_set, "Read", None) or getattr(record_set, "Прочитать", None)
        if callable(read_method):
            read_method()
        return _collection_count(record_set)

    def _movement_record_fields(self, record_set: Any) -> list[str]:
        fields = ["Period", "Период", "Active", "Активность", "LineNumber", "НомерСтроки"]
        metadata = self._record_set_metadata(record_set)
        if metadata is not None:
            for collection_name in (
                "Dimensions",
                "Измерения",
                "Resources",
                "Ресурсы",
                "Attributes",
                "Реквизиты",
            ):
                fields.extend(
                    item["name"]
                    for item in _maybe_child_collection_to_names(metadata, (collection_name,))
                    if item.get("name")
                )
        unique_fields: list[str] = []
        for field_name in fields:
            if field_name not in unique_fields:
                unique_fields.append(field_name)
        return unique_fields

    def _clear_movement_record_set(self, record_set: Any) -> None:
        try:
            setattr(record_set, "Записывать", True)
        except Exception:
            logger.debug("Cannot set movement record set write flag", exc_info=True)
        self._clear_tabular_section(record_set)
        try:
            _call_method(record_set, ("Write", "Записать"))
        except Exception as exc:
            raise WriteExecutionError(
                f"1C refused to write cleared movement record set: {exc!s}"
            ) from exc

    def _read_object_data(
        self,
        obj: Any,
        reference: Any,
        manager_path: str,
        fields: list[str],
    ) -> dict[str, Any]:
        requested_fields = fields or [
            "Code",
            "Description",
            "Number",
            "Date",
            "Posted",
            "DeletionMark",
            "Comment",
        ]

        data = {
            field_name: normalize_value(_maybe_attribute(obj, (field_name,)))
            for field_name in requested_fields
            if _maybe_attribute(obj, (field_name,)) is not None
        }

        data["manager_path"] = manager_path
        data["reference"] = str(reference)
        return data

    def create_object(
        self,
        manager_path: str,
        fields: dict[str, Any],
        tabular_sections: dict[str, TabularSectionWrite],
    ) -> dict[str, Any]:
        manager = self.resolve_manager(manager_path)
        obj = self._create_manager_object(manager_path, manager)
        self._apply_fields(obj, fields)
        tabular_summary = self._apply_tabular_sections(obj, tabular_sections)
        self._write_object(obj)
        return {
            "manager_path": manager_path,
            "fields_applied": sorted(fields),
            "tabular_sections_applied": tabular_summary,
            "reference": normalize_value(_maybe_attribute(obj, ("Ref", "Ссылка"))),
        }

    def update_object(
        self,
        manager_path: str,
        lookup: ObjectLookup,
        fields: dict[str, Any],
        tabular_sections: dict[str, TabularSectionWrite],
    ) -> dict[str, Any]:
        manager = self.resolve_manager(manager_path)
        reference = self.find_reference(manager, lookup)
        obj = _call_method(reference, ("GetObject", "ПолучитьОбъект"))
        self._apply_fields(obj, fields)
        tabular_summary = self._apply_tabular_sections(obj, tabular_sections)
        self._write_object(obj)
        return {
            "manager_path": manager_path,
            "reference": str(reference),
            "fields_applied": sorted(fields),
            "tabular_sections_applied": tabular_summary,
        }

    def post_document(self, manager_path: str, lookup: ObjectLookup) -> dict[str, Any]:
        manager = self.resolve_manager(manager_path)
        reference = self.find_reference(manager, lookup)
        obj = _call_method(reference, ("GetObject", "ПолучитьОбъект"))

        for method_name in ("Post", "Провести"):
            method = getattr(obj, method_name, None)
            if callable(method):
                method()
                return {
                    "manager_path": manager_path,
                    "reference": str(reference),
                    "posted": True,
                }

        self._write_object(obj)
        return {
            "manager_path": manager_path,
            "reference": str(reference),
            "posted": True,
            "warning": "Object had no explicit post method; Write() was used.",
        }

    def resolve_manager(self, manager_path: str) -> Any:
        current = self.connection
        for segment in manager_path.split("."):
            if not segment:
                raise OneCConnectionError(f"Invalid manager path: {manager_path}")
            current = getattr(current, segment, None)
            if current is None:
                raise OneCConnectionError(
                    f"Manager path '{manager_path}' does not exist on the external connection."
                )
        return current

    def find_reference(self, manager: Any, lookup: ObjectLookup) -> Any:
        for lookup_field, candidates in (
            ("code", ("FindByCode", "НайтиПоКоду")),
            ("description", ("FindByDescription", "НайтиПоНаименованию")),
            ("number", ("FindByNumber", "НайтиПоНомеру")),
        ):
            lookup_value = getattr(lookup, lookup_field)
            if lookup_value is None:
                continue
            if lookup_field == "number" and lookup.date:
                reference = self._find_reference_by_number_and_date(
                    manager,
                    candidates,
                    lookup_value,
                    lookup.date,
                )
            else:
                reference = _call_method(manager, candidates, lookup_value)
            self._ensure_non_empty_reference(reference, lookup_field, lookup_value)
            return reference
        raise OneCConnectionError("Unsupported lookup shape.")

    def find_reference_by_uid(self, manager: Any, uid: str) -> Any:
        uid_value = self._create_uid_value(uid)
        reference = _call_method(
            manager,
            ("GetRef", "ПолучитьСсылку"),
            uid_value,
        )
        self._ensure_non_empty_reference(reference, "uid", uid)
        return reference

    def _create_uid_value(self, uid: str) -> Any:
        try:
            return self.new_object("UUID", "УникальныйИдентификатор", uid)
        except Exception:
            logger.debug("Cannot create 1C UUID object; using raw UID string", exc_info=True)
            return uid

    def _find_reference_by_number_and_date(
        self,
        manager: Any,
        candidates: Iterable[str],
        number: str,
        date_value: str,
    ) -> Any:
        parsed_date = parse_datetime_value(date_value)
        for name in candidates:
            method = getattr(manager, name, None)
            if not callable(method):
                continue
            try:
                return method(number, parsed_date)
            except TypeError:
                continue
        return _call_method(manager, candidates, number)

    def _ensure_non_empty_reference(self, reference: Any, field_name: str, field_value: str) -> None:
        for method_name in ("Empty", "Пустая"):
            method = getattr(reference, method_name, None)
            if callable(method) and bool(method()):
                raise ObjectNotFoundError(
                    f"Object not found by {field_name}={field_value!r}."
                )

    def _create_manager_object(self, manager_path: str, manager: Any) -> Any:
        if manager_path.startswith("Catalogs."):
            return _call_method(manager, ("CreateItem", "СоздатьЭлемент"))
        if manager_path.startswith("Documents."):
            return _call_method(manager, ("CreateDocument", "СоздатьДокумент"))

        for candidates in (
            ("Create", "Создать"),
            ("CreateItem", "СоздатьЭлемент"),
            ("CreateDocument", "СоздатьДокумент"),
            ("CreateRecordSet", "СоздатьНаборЗаписей"),
        ):
            try:
                return _call_method(manager, candidates)
            except Exception:
                continue

        raise OneCConnectionError(
            f"Cannot create an object for manager '{manager_path}'."
        )

    def _apply_fields(self, obj: Any, fields: dict[str, Any]) -> None:
        for field_name, field_value in fields.items():
            if "." in field_name:
                self._set_nested_field(obj, field_name, field_value)
                continue

            if isinstance(field_value, dict) and self._is_nested_field_map(field_value):
                nested_target = self._get_nested_target(obj, field_name)
                self._apply_fields(nested_target, field_value)
                continue

            prepared_value = self._prepare_write_value(field_name, field_value)
            try:
                setattr(obj, field_name, prepared_value)
            except Exception as exc:
                raise WriteExecutionError(
                    f"Cannot set field '{field_name}' to {field_value!r}. "
                    "For 1C references, pass an object like "
                    "{'manager_path': 'Catalogs.Номенклатура', 'code': '...'}."
                ) from exc

    def _set_nested_field(self, obj: Any, field_path: str, field_value: Any) -> None:
        segments = [segment for segment in field_path.split(".") if segment]
        if len(segments) < 2:
            raise WriteExecutionError(f"Invalid nested field path: {field_path!r}")

        target = obj
        for segment in segments[:-1]:
            target = self._get_nested_target(target, segment)

        self._apply_fields(target, {segments[-1]: field_value})

    def _get_nested_target(self, obj: Any, field_name: str) -> Any:
        try:
            target = getattr(obj, field_name)
        except Exception as exc:
            raise WriteExecutionError(
                f"Cannot access nested field target '{field_name}'."
            ) from exc
        if target is None:
            raise WriteExecutionError(f"Nested field target '{field_name}' is empty.")
        return target

    def _is_nested_field_map(self, field_value: dict[str, Any]) -> bool:
        reference_keys = {"manager_path", "code", "description", "number", "date"}
        return "manager_path" not in field_value and not set(field_value).issubset(reference_keys)

    def _prepare_write_value(self, field_name: str, field_value: Any) -> Any:
        if not isinstance(field_value, dict):
            return field_value

        if "value" in field_value:
            return field_value["value"]

        manager_path = field_value.get("manager_path")
        if not manager_path:
            raise WriteExecutionError(
                f"Field '{field_name}' got a structured value without manager_path. "
                "Reference values must include manager_path plus one of code, "
                "description, or number."
            )

        try:
            lookup = ObjectLookup(
                code=field_value.get("code"),
                description=field_value.get("description"),
                number=field_value.get("number"),
                date=field_value.get("date"),
            )
            manager = self.resolve_manager(str(manager_path))
            return self.find_reference(manager, lookup)
        except NonRetryableToolError:
            raise
        except Exception as exc:
            raise WriteExecutionError(
                f"Cannot resolve reference for field '{field_name}' using manager_path "
                f"{manager_path!r}."
            ) from exc

    def _apply_tabular_sections(
        self,
        obj: Any,
        tabular_sections: dict[str, TabularSectionWrite],
    ) -> dict[str, dict[str, Any]]:
        summary: dict[str, dict[str, Any]] = {}

        for section_name, section_write in tabular_sections.items():
            try:
                section = getattr(obj, section_name, None)
            except Exception as exc:
                raise WriteExecutionError(
                    f"Cannot access tabular section '{section_name}' on the object."
                ) from exc
            if section is None:
                raise WriteExecutionError(
                    f"Tabular section '{section_name}' does not exist on the object."
                )

            rows_updated = 0
            rows_added = 0

            if section_write.clear_existing:
                self._clear_tabular_section(section)

            for row_fields in section_write.rows:
                row = None
                if not section_write.clear_existing and "НомерСтроки" in row_fields:
                    row = self._find_tabular_row_by_number(
                        section,
                        row_fields["НомерСтроки"],
                    )

                fields_to_apply = dict(row_fields)
                fields_to_apply.pop("НомерСтроки", None)

                if row is None:
                    row = self._call_add_row(section)
                    rows_added += 1
                else:
                    rows_updated += 1

                self._apply_fields(row, fields_to_apply)

            summary[section_name] = {
                "rows_written": len(section_write.rows),
                "rows_updated": rows_updated,
                "rows_added": rows_added,
                "cleared_before_write": section_write.clear_existing,
            }

        return summary

    def _clear_tabular_section(self, section: Any) -> None:
        clear_method = getattr(section, "Clear", None) or getattr(section, "Очистить", None)
        if callable(clear_method):
            clear_method()
            return

        count = _collection_count(section)
        delete_candidates = ("Delete", "Удалить")
        for index in range(count - 1, -1, -1):
            _call_method(section, delete_candidates, index)

    def _call_add_row(self, section: Any) -> Any:
        return _call_method(section, ("Add", "Добавить"))

    def _find_tabular_row_by_number(self, section: Any, row_number: Any) -> Any | None:
        try:
            target_number = int(row_number)
        except (TypeError, ValueError) as exc:
            raise WriteExecutionError(
                f"Tabular row selector 'НомерСтроки' must be an integer, got {row_number!r}."
            ) from exc

        count = _collection_count(section)
        for index in range(count):
            row = _collection_get(section, index)
            current_number = _maybe_attribute(row, ("НомерСтроки", "LineNumber"))
            try:
                if int(current_number) == target_number:
                    return row
            except (TypeError, ValueError):
                continue
        return None

    def _write_object(self, obj: Any) -> None:
        try:
            _call_method(obj, ("Write", "Записать"))
        except Exception as exc:
            raise WriteExecutionError(
                "1C refused to write the object. This is usually a validation error "
                "inside the configuration, such as missing required fields, an invalid "
                f"reference, or an incomplete tabular section. Original error: {exc!s}"
            ) from exc

    def _get_row_value(self, row: Any, column_name: str, column_index: int) -> Any:
        for getter_name in ("Get", "Получить"):
            getter = getattr(row, getter_name, None)
            if callable(getter):
                for key in (column_name, column_index):
                    try:
                        return getter(key)
                    except Exception:
                        continue

        try:
            value = getattr(row, column_name)
        except Exception:
            return None

        if callable(value):
            try:
                return value()
            except Exception:
                return None
        return value

    def _serialize_table(self, table: Any, max_rows: int | None) -> dict[str, Any]:
        columns = _get_attribute(table, ("Columns", "Колонки"))
        column_names = []
        for index in range(_collection_count(columns)):
            column = _collection_get(columns, index)
            column_name = _maybe_attribute(column, ("Name", "Имя"))
            if not column_name:
                column_name = f"column_{index}"
            column_names.append(str(column_name))

        rows: list[dict[str, Any]] = []
        total_rows = _collection_count(table)
        limit = total_rows if max_rows is None else min(total_rows, max_rows)
        for row_index in range(limit):
            row = _collection_get(table, row_index)
            payload = {}
            for column_index, column_name in enumerate(column_names):
                payload[column_name] = normalize_value(
                    self._get_row_value(row, column_name, column_index)
                )
            rows.append(payload)

        return {
            "columns": column_names,
            "rows": rows,
            "row_count": total_rows,
            "truncated": False if max_rows is None else total_rows > max_rows,
        }


class OneCComWorker:
    def __init__(self) -> None:
        self._queue: Queue[WorkerRequest | None] = Queue()
        self._thread = Thread(target=self._run, name="onec-com-worker", daemon=True)
        self._thread.start()
        logger.info("Started COM worker thread")

    def execute(
        self,
        selection: ConnectorSelection,
        connection_string: str,
        action_name: str,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        future: Future = Future()
        logger.debug(
            "Queue worker action=%s connector=%s target=%s args=%s kwargs=%s",
            action_name,
            selection.connector.prog_id,
            truncate_text(connection_string, 250),
            sanitize_value(args),
            sanitize_value(kwargs),
        )
        self._queue.put(
            WorkerRequest(
                selection=selection,
                connection_string=connection_string,
                action_name=action_name,
                args=args,
                kwargs=kwargs,
                future=future,
            )
        )
        return future.result()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def shutdown(self, timeout_seconds: float = 5.0) -> None:
        if self._thread.is_alive():
            self._queue.put(None)
            self._thread.join(timeout=timeout_seconds)

    def _run(self) -> None:
        _ensure_windows_runtime()
        assert pythoncom is not None

        pythoncom.CoInitialize()
        logger.info("COM worker initialized")
        connectors: dict[str, Any] = {}
        connections: dict[tuple[str, str], Any] = {}

        try:
            while True:
                request = self._queue.get()
                if request is None:
                    logger.info("COM worker received shutdown")
                    break
                try:
                    result = self._handle_request(request, connectors, connections)
                except NonRetryableToolError as exc:
                    logger.warning("COM worker tool input error action=%s error=%s", request.action_name, exc)
                    request.future.set_exception(exc)
                except BaseException as exc:
                    logger.exception("COM worker action failed action=%s", request.action_name)
                    request.future.set_exception(exc)
                else:
                    request.future.set_result(result)
        finally:
            connections.clear()
            connectors.clear()
            logger.info("COM worker cleanup complete")
            pythoncom.CoUninitialize()

    def _handle_request(
        self,
        request: WorkerRequest,
        connectors: dict[str, Any],
        connections: dict[tuple[str, str], Any],
    ) -> Any:
        connection_key = (request.selection.connector.prog_id, request.connection_string)
        session = self._get_session(request, connectors, connections)
        started = time.perf_counter()
        try:
            return self._invoke(session, request.action_name, request.args, request.kwargs)
        except NonRetryableToolError:
            logger.info(
                "Keeping cached connection after non-retryable tool error action=%s target=%s",
                request.action_name,
                truncate_text(request.connection_string, 250),
            )
            raise
        except Exception:
            connections.pop(connection_key, None)
            try:
                logger.warning(
                    "Retry worker action after connection reset action=%s target=%s",
                    request.action_name,
                    truncate_text(request.connection_string, 250),
                )
                session = self._get_session(
                    request,
                    connectors,
                    connections,
                    force_reconnect=True,
                    force_new_connector=True,
                )
                return self._invoke(session, request.action_name, request.args, request.kwargs)
            except Exception:
                connections.pop(connection_key, None)
                logger.exception("Worker retry failed action=%s", request.action_name)
                raise
        finally:
            logger.debug(
                "Worker action complete action=%s elapsed_ms=%s",
                request.action_name,
                round((time.perf_counter() - started) * 1000, 1),
            )

    def _get_session(
        self,
        request: WorkerRequest,
        connectors: dict[str, Any],
        connections: dict[tuple[str, str], Any],
        *,
        force_reconnect: bool = False,
        force_new_connector: bool = False,
    ) -> OneCSession:
        prog_id = request.selection.connector.prog_id
        connection_key = (prog_id, request.connection_string)

        if force_new_connector:
            connectors.pop(prog_id, None)

        connector = connectors.get(prog_id)
        if connector is None:
            connector = win32com.client.Dispatch(prog_id)
            connectors[prog_id] = connector
            logger.info("Created COM connector prog_id=%s", prog_id)

        if force_reconnect:
            connections.pop(connection_key, None)

        connection = connections.get(connection_key)
        if connection is None:
            try:
                logger.info(
                    "Opening 1C connection prog_id=%s target=%s",
                    prog_id,
                    truncate_text(request.connection_string, 250),
                )
                connection = connector.Connect(request.connection_string)
            except Exception as exc:  # pragma: no cover - depends on local 1C installation
                logger.exception("1C connection failed prog_id=%s", prog_id)
                raise OneCConnectionError(
                    f"1C connection failed via {prog_id}: {exc!s}"
                ) from exc
            connections[connection_key] = connection
            logger.info("Opened 1C connection prog_id=%s", prog_id)

        return OneCSession(connection=connection, selection=request.selection)

    def _invoke(
        self,
        session: OneCSession,
        action_name: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        if action_name == "connector_info":
            return session.connector_info()

        method = getattr(session, action_name, None)
        if not callable(method):
            raise OneCConnectionError(f"Unsupported session action: {action_name}")
        return method(*args, **kwargs)


class OneCGateway:
    def __init__(self, profile_store: ConnectionProfileStore | None = None) -> None:
        self.profile_store = profile_store or ConnectionProfileStore()
        self._worker = OneCComWorker()

    def _restart_worker(self) -> None:
        logger.warning("Restarting COM worker")
        try:
            self._worker.shutdown()
        except Exception:
            logger.exception("Failed while shutting down COM worker during restart")
        self._worker = OneCComWorker()

    def _ensure_worker(self) -> None:
        if not self._worker.is_alive():
            logger.warning("COM worker thread is not alive; recreating worker")
            self._restart_worker()

    def resolve_options(self, options: ConnectionOptions) -> ResolvedConnectionOptions:
        if options.profile_name:
            try:
                stored_profile = self.profile_store.resolve(options.profile_name)
            except ProfileStoreError as exc:
                raise OneCConnectionError(str(exc)) from exc
            connector_version = options.connector_version
            if connector_version == "auto":
                connector_version = stored_profile.connector_version
            return ResolvedConnectionOptions(
                address=stored_profile.address,
                credentials=stored_profile.credentials,
                connector_version=connector_version,
                profile_name=stored_profile.profile_name,
            )

        assert options.address is not None
        return ResolvedConnectionOptions(
            address=options.address,
            credentials=options.credentials,
            connector_version=options.connector_version,
            profile_name=None,
        )

    def _execute(self, options: ConnectionOptions, action_name: str, *args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        self._ensure_worker()
        resolved = self.resolve_options(options)
        selection = select_connector(resolved.connector_version)
        connection_string = build_connection_string(
            resolved.address,
            resolved.credentials.username,
            resolved.credentials.password,
        )
        target = (
            f"profile={resolved.profile_name}"
            if resolved.profile_name
            else sanitize_value(resolved.address.model_dump())
        )
        logger.info(
            "Gateway action start action=%s target=%s args=%s kwargs=%s",
            action_name,
            target,
            sanitize_value(args),
            sanitize_value(kwargs),
        )
        try:
            result = self._worker.execute(selection, connection_string, action_name, *args, **kwargs)
            logger.info(
                "Gateway action success action=%s elapsed_ms=%s",
                action_name,
                round((time.perf_counter() - started) * 1000, 1),
            )
            return result
        except NonRetryableToolError as exc:
            logger.warning(
                "Gateway action input error action=%s elapsed_ms=%s error=%s",
                action_name,
                round((time.perf_counter() - started) * 1000, 1),
                exc,
            )
            raise
        except Exception:
            if not self._worker.is_alive():
                logger.warning("Gateway detected dead COM worker after failure; retrying once")
                self._restart_worker()
                try:
                    result = self._worker.execute(selection, connection_string, action_name, *args, **kwargs)
                    logger.info(
                        "Gateway action success after worker restart action=%s elapsed_ms=%s",
                        action_name,
                        round((time.perf_counter() - started) * 1000, 1),
                    )
                    return result
                except Exception:
                    logger.exception("Gateway retry after worker restart failed action=%s", action_name)
            logger.exception(
                "Gateway action failed action=%s elapsed_ms=%s",
                action_name,
                round((time.perf_counter() - started) * 1000, 1),
            )
            raise

    def ping(self, options: ConnectionOptions) -> dict[str, Any]:
        return self._execute(options, "connector_info")

    def get_metadata(
        self,
        options: ConnectionOptions,
        include_collections: list[str] | None = None,
    ) -> dict[str, Any]:
        return self._execute(options, "list_metadata", include_collections)

    def get_metadata_object_by_uid(
        self,
        options: ConnectionOptions,
        uid: str,
        include_collections: list[str] | None = None,
        include_nested: bool = True,
    ) -> dict[str, Any]:
        return self._execute(
            options,
            "get_metadata_object_by_uid",
            uid,
            include_collections,
            include_nested,
        )

    def execute_query(self, options: ConnectionOptions, query_text: str, max_rows: int | None) -> dict[str, Any]:
        return self._execute(options, "execute_query", query_text, max_rows)

    def get_object(
        self,
        options: ConnectionOptions,
        manager_path: str,
        lookup: ObjectLookup,
        fields: list[str],
    ) -> dict[str, Any]:
        return self._execute(options, "get_object", manager_path, lookup, fields)

    def get_object_by_uid(
        self,
        options: ConnectionOptions,
        manager_path: str,
        uid: str,
        fields: list[str],
    ) -> dict[str, Any]:
        return self._execute(options, "get_object_by_uid", manager_path, uid, fields)

    def get_document_movements(
        self,
        options: ConnectionOptions,
        manager_path: str,
        lookup: ObjectLookup | None,
        uid: str | None,
        registers: list[str],
        fields: list[str],
        max_rows: int | None,
    ) -> dict[str, Any]:
        return self._execute(
            options,
            "get_document_movements",
            manager_path,
            lookup,
            uid,
            registers,
            fields,
            max_rows,
        )

    def clear_document_movements(
        self,
        options: ConnectionOptions,
        manager_path: str,
        lookup: ObjectLookup | None,
        uid: str | None,
        registers: list[str],
    ) -> dict[str, Any]:
        return self._execute(
            options,
            "clear_document_movements",
            manager_path,
            lookup,
            uid,
            registers,
        )

    def execute_1c_code(
        self,
        options: ConnectionOptions,
        mode: str,
        code: str,
    ) -> dict[str, Any]:
        return self._execute(options, "execute_1c_code", mode, code)

    def create_object(
        self,
        options: ConnectionOptions,
        manager_path: str,
        fields: dict[str, Any],
        tabular_sections: dict[str, TabularSectionWrite],
    ) -> dict[str, Any]:
        return self._execute(options, "create_object", manager_path, fields, tabular_sections)

    def update_object(
        self,
        options: ConnectionOptions,
        manager_path: str,
        lookup: ObjectLookup,
        fields: dict[str, Any],
        tabular_sections: dict[str, TabularSectionWrite],
    ) -> dict[str, Any]:
        return self._execute(
            options,
            "update_object",
            manager_path,
            lookup,
            fields,
            tabular_sections,
        )

    def post_document(
        self,
        options: ConnectionOptions,
        manager_path: str,
        lookup: ObjectLookup,
    ) -> dict[str, Any]:
        return self._execute(options, "post_document", manager_path, lookup)
