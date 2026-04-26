from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
import datetime as dt
from concurrent.futures import Future
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from onec_mcp_server.connection import (
    ConnectorSelection,
    ConnectorSpec,
    OneCGateway,
    OneCComWorker,
    ObjectNotFoundError,
    QueryExecutionError,
    OneCSession,
    WorkerRequest,
    WriteExecutionError,
    build_connection_string,
    _collection_to_names,
    normalize_value,
    parse_datetime_value,
    normalize_query_text,
    select_connector,
)
from onec_mcp_server.models import (
    ConnectionOptions,
    Credentials,
    InfobaseAddress,
    ObjectLookup,
    SaveConnectionProfileRequest,
    TabularSectionWrite,
)
from onec_mcp_server.profile_store import ConnectionProfileStore


class BuildConnectionStringTests(unittest.TestCase):
    def test_file_infobase_connection_string(self) -> None:
        address = InfobaseAddress(kind="file", path=r"C:\Bases\Demo")
        value = build_connection_string(address, "Admin", "secret")
        self.assertEqual(value, 'File="C:\\Bases\\Demo";Usr="Admin";Pwd="secret";')

    def test_server_infobase_connection_string(self) -> None:
        address = InfobaseAddress(kind="server", server="srv-1c", ref="DemoRef")
        value = build_connection_string(address, "Admin", None)
        self.assertEqual(value, 'Srvr="srv-1c";Ref="DemoRef";Usr="Admin";')


class NormalizeQueryTextTests(unittest.TestCase):
    def test_strips_1c_multiline_prefixes(self) -> None:
        query = """
|ВЫБРАТЬ
|    Номенклатура
|ИЗ
|    Справочник.Номенклатура
"""
        self.assertEqual(
            normalize_query_text(query),
            "ВЫБРАТЬ\n    Номенклатура\nИЗ\n    Справочник.Номенклатура",
        )


class ParseDatetimeValueTests(unittest.TestCase):
    def test_parse_iso_datetime(self) -> None:
        self.assertEqual(
            parse_datetime_value("2024-12-31T23:59:59"),
            dt.datetime(2024, 12, 31, 23, 59, 59),
        )


class SelectConnectorTests(unittest.TestCase):
    @mock.patch("onec_mcp_server.connection._ensure_windows_runtime")
    @mock.patch("onec_mcp_server.connection._read_registry_version", return_value="8.5.1.12")
    @mock.patch("onec_mcp_server.connection._is_registered_progid", return_value=True)
    def test_prefers_85_when_platform_version_is_85(
        self,
        _mock_registered: mock.Mock,
        _mock_version: mock.Mock,
        _mock_runtime: mock.Mock,
    ) -> None:
        selection = select_connector("auto")
        self.assertEqual(selection.connector.label, "8.5")
        self.assertEqual(selection.connector.prog_id, "V85.COMConnector")

    @mock.patch("onec_mcp_server.connection._ensure_windows_runtime")
    @mock.patch("onec_mcp_server.connection._read_registry_version", return_value="8.5.1.12")
    @mock.patch(
        "onec_mcp_server.connection._is_registered_progid",
        side_effect=lambda prog_id: prog_id == "V83.COMConnector",
    )
    def test_falls_back_to_83_if_85_is_not_registered(
        self,
        _mock_registered: mock.Mock,
        _mock_version: mock.Mock,
        _mock_runtime: mock.Mock,
    ) -> None:
        selection = select_connector("auto")
        self.assertEqual(selection.connector.label, "8.3")
        self.assertEqual(selection.tried_prog_ids, ("V85.COMConnector", "V83.COMConnector"))


class ResolveOptionsTests(unittest.TestCase):
    def test_gateway_resolves_saved_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = ConnectionProfileStore(
                storage_path=pathlib.Path(temp_dir) / "profiles.json"
            )
            store.save(
                SaveConnectionProfileRequest(
                    profile_name="demo",
                    address=InfobaseAddress(kind="file", path=r"C:\Bases\Demo"),
                    credentials=Credentials(username="Admin", password="secret"),
                    connector_version="8.5",
                )
            )
            gateway = OneCGateway(profile_store=store)

            resolved = gateway.resolve_options(
                ConnectionOptions(profile_name="demo", connector_version="auto")
            )

        self.assertEqual(resolved.profile_name, "demo")
        self.assertEqual(resolved.address.path, r"C:\Bases\Demo")
        self.assertEqual(resolved.credentials.username, "Admin")
        self.assertEqual(resolved.credentials.password, "secret")
        self.assertEqual(resolved.connector_version, "8.5")


class FakeRow:
    pass


class FakeTabularSection:
    def __init__(self) -> None:
        self.rows = [FakeRow()]

    @property
    def Count(self) -> int:
        return len(self.rows)

    def Get(self, index: int) -> FakeRow:
        return self.rows[index]

    def Clear(self) -> None:
        self.rows.clear()

    def Add(self) -> FakeRow:
        row = FakeRow()
        self.rows.append(row)
        return row


class FakeDocument:
    def __init__(self) -> None:
        self.Items = FakeTabularSection()
        self.ОбменДанными = type("FakeDataExchange", (), {})()


class FakeMovementRow:
    Period = "2024-12-31T23:59:59"
    Количество = 3


class FakeMovementRecordSet:
    def __init__(self) -> None:
        self.rows = [FakeMovementRow()]
        self.was_read = False
        self.was_written = False
        self.Записывать = False

    @property
    def Count(self) -> int:
        return len(self.rows)

    def Get(self, index: int) -> FakeMovementRow:
        return self.rows[index]

    def Read(self) -> None:
        self.was_read = True

    def Clear(self) -> None:
        self.rows.clear()

    def Write(self) -> None:
        self.was_written = True


class FakeMovements:
    def __init__(self) -> None:
        self.Товары = FakeMovementRecordSet()
        self._record_sets = [self.Товары]

    @property
    def Count(self) -> int:
        return len(self._record_sets)

    def Get(self, index: int) -> FakeMovementRecordSet:
        return self._record_sets[index]


class FakeDocumentWithMovements:
    def __init__(self) -> None:
        self.Movements = FakeMovements()


class FakeFailingWriteDocument:
    def Write(self) -> None:
        raise RuntimeError('Не удалось записать: "Ввод остатков"!')


class FakeReference:
    def __init__(self, value: str, obj: object | None = None) -> None:
        self.value = value
        self._obj = obj

    def Empty(self) -> bool:
        return False

    def GetObject(self) -> object:
        return self._obj if self._obj is not None else FakeObject()

    def __str__(self) -> str:
        return self.value


class FakeObject:
    Code = "0001"
    Description = "Object from UID"


class FakeManager:
    def FindByCode(self, code: str) -> FakeReference:
        return FakeReference(f"code:{code}")

    def GetRef(self, uid: object) -> FakeReference:
        return FakeReference(f"uid:{uid}", FakeObject())


class FakeEmptyReference:
    def Empty(self) -> bool:
        return True


class FakeDocumentManager:
    def FindByNumber(self, number: str, date: dt.datetime | None = None) -> FakeReference | FakeEmptyReference:
        if date == dt.datetime(2024, 12, 31, 23, 59, 59):
            return FakeReference(f"number:{number}:{date.isoformat()}")
        if number == "DOC-1":
            return FakeReference("number:DOC-1", FakeDocumentWithMovements())
        return FakeEmptyReference()


class FakeConnection:
    def __init__(self) -> None:
        catalogs = type("FakeCatalogs", (), {})()
        setattr(catalogs, "Номенклатура", FakeManager())
        self.Catalogs = catalogs
        documents = type("FakeDocuments", (), {})()
        setattr(documents, "ДокументРасчетовСКонтрагентом", FakeDocumentManager())
        self.Documents = documents
        self.executed_code: list[str] = []

    def Выполнить(self, code: str) -> None:
        if "Ошибка" in code:
            raise RuntimeError("1C code error")
        self.executed_code.append(code)

    def Вычислить(self, expression: str) -> int:
        if expression == "1 + 1":
            return 2
        raise RuntimeError("1C expression error")


class FakeProblemReferenceValue:
    def Ref(self) -> object:  # noqa: N802
        raise RuntimeError("Член группы не найден")


class FakeResultColumn:
    def __init__(self, name: str) -> None:
        self.Name = name


class FakeResultColumns:
    def __init__(self, names: list[str]) -> None:
        self._columns = [FakeResultColumn(name) for name in names]

    @property
    def Count(self) -> int:
        return len(self._columns)

    def Get(self, index: int) -> FakeResultColumn:
        return self._columns[index]


class FakeResultRow:
    def __init__(self, values: dict[str, object]) -> None:
        self._values = values

    def Get(self, key: object) -> object:
        if isinstance(key, int):
            ordered = list(self._values.values())
            return ordered[key]
        return self._values[key]

    @property
    def Субконто1(self) -> object:  # noqa: N802
        raise RuntimeError("Член группы не найден")


class FakeResultTable:
    def __init__(self, rows: list[FakeResultRow], column_names: list[str]) -> None:
        self._rows = rows
        self.Columns = FakeResultColumns(column_names)

    @property
    def Count(self) -> int:
        return len(self._rows)

    def Get(self, index: int) -> FakeResultRow:
        return self._rows[index]


class FakeMetadataItem:
    def __init__(
        self,
        name: str,
        *,
        full_name: str | None = None,
        synonym: str | None = None,
        uid: str | None = None,
        attributes: list["FakeMetadataItem"] | None = None,
        tabular_sections: list["FakeMetadataItem"] | None = None,
    ) -> None:
        self.Name = name
        self.FullName = full_name
        self.Synonym = synonym
        self.UUID = uid
        self.Attributes = FakeMetadataCollection(attributes or [])
        self.TabularSections = FakeMetadataCollection(tabular_sections or [])


class FakeMetadataCollection:
    def __init__(self, items: list[FakeMetadataItem]) -> None:
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Get(self, index: int) -> FakeMetadataItem:
        return self._items[index]


class FakeMetadataRoot:
    def __init__(self) -> None:
        self.Documents = FakeMetadataCollection(
            [
                FakeMetadataItem(
                    "ВводНачальныхОстатков",
                    full_name="Документ.ВводНачальныхОстатков",
                    uid="11111111-1111-1111-1111-111111111111",
                    attributes=[
                        FakeMetadataItem(
                            "Организация",
                            uid="22222222-2222-2222-2222-222222222222",
                        )
                    ],
                )
            ]
        )


class FakeMetadataConnection:
    def __init__(self) -> None:
        self.Metadata = FakeMetadataRoot()


class MetadataCollectionTests(unittest.TestCase):
    def test_collection_to_names_includes_tabular_sections_and_attributes(self) -> None:
        collection = FakeMetadataCollection(
            [
                FakeMetadataItem(
                    "ВводНачальныхОстатков",
                    full_name="Документ.ВводНачальныхОстатков",
                    tabular_sections=[
                        FakeMetadataItem(
                            "ТоварыНаСкладах",
                            attributes=[
                                FakeMetadataItem("Номенклатура"),
                                FakeMetadataItem("Количество"),
                            ],
                        )
                    ],
                )
            ]
        )

        payload = _collection_to_names(collection)

        self.assertEqual(payload[0]["name"], "ВводНачальныхОстатков")
        self.assertEqual(payload[0]["tabular_sections"][0]["name"], "ТоварыНаСкладах")
        self.assertEqual(
            payload[0]["tabular_sections"][0]["query_table_part_name"],
            "ТоварыНаСкладах",
        )
        self.assertEqual(
            payload[0]["tabular_sections"][0]["attributes"][0]["name"],
            "Номенклатура",
        )

    def test_get_metadata_object_by_uid_finds_root_object(self) -> None:
        session = OneCSession(
            connection=FakeMetadataConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        payload = session.get_metadata_object_by_uid(
            "11111111-1111-1111-1111-111111111111",
            include_collections=["Documents"],
        )

        self.assertTrue(payload["found"])
        self.assertEqual(payload["match"]["collection"], "Documents")
        self.assertEqual(payload["match"]["object_type"], "Documents")
        self.assertEqual(payload["match"]["full_name"], "Документ.ВводНачальныхОстатков")

    def test_get_metadata_object_by_uid_finds_nested_attribute(self) -> None:
        session = OneCSession(
            connection=FakeMetadataConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        payload = session.get_metadata_object_by_uid(
            "22222222222222222222222222222222",
            include_collections=["Documents"],
        )

        self.assertTrue(payload["found"])
        self.assertEqual(payload["match"]["object_type"], "Attributes")
        self.assertEqual(payload["match"]["name"], "Организация")
        self.assertEqual(
            payload["match"]["parent"]["full_name"],
            "Документ.ВводНачальныхОстатков",
        )


class TabularSectionApplyTests(unittest.TestCase):
    def test_apply_tabular_sections_clears_and_writes_rows(self) -> None:
        session = OneCSession(
            connection=None,
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )
        document = FakeDocument()

        summary = session._apply_tabular_sections(
            document,
            {
                "Items": TabularSectionWrite(
                    rows=[
                        {"Product": "ItemA", "Quantity": 2},
                        {"Product": "ItemB", "Quantity": 5},
                    ],
                    clear_existing=True,
                )
            },
        )

        self.assertEqual(len(document.Items.rows), 2)
        self.assertEqual(document.Items.rows[0].Product, "ItemA")
        self.assertEqual(document.Items.rows[0].Quantity, 2)
        self.assertEqual(document.Items.rows[1].Product, "ItemB")
        self.assertEqual(document.Items.rows[1].Quantity, 5)
        self.assertEqual(
            summary,
            {
                "Items": {
                    "rows_written": 2,
                    "rows_updated": 0,
                    "rows_added": 2,
                    "cleared_before_write": True,
                }
            },
        )

    def test_apply_fields_supports_dotted_nested_field_path(self) -> None:
        session = OneCSession(
            connection=None,
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )
        document = FakeDocument()

        session._apply_fields(document, {"ОбменДанными.Загрузка": True})

        self.assertTrue(document.ОбменДанными.Загрузка)

    def test_apply_fields_supports_nested_field_map(self) -> None:
        session = OneCSession(
            connection=None,
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )
        document = FakeDocument()

        session._apply_fields(document, {"ОбменДанными": {"Загрузка": True}})

        self.assertTrue(document.ОбменДанными.Загрузка)


class WriteValueTests(unittest.TestCase):
    def test_prepare_write_value_resolves_reference_by_manager_path_and_code(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        value = session._prepare_write_value(
            "Номенклатура",
            {"manager_path": "Catalogs.Номенклатура", "code": "0001"},
        )

        self.assertIsInstance(value, FakeReference)
        self.assertEqual(value.value, "code:0001")

    def test_prepare_write_value_resolves_document_reference_by_number_and_date(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        value = session._prepare_write_value(
            "РасчетныйДокумент",
            {
                "manager_path": "Documents.ДокументРасчетовСКонтрагентом",
                "number": "АГБП-000064",
                "date": "2024-12-31T23:59:59",
            },
        )

        self.assertIsInstance(value, FakeReference)
        self.assertEqual(
            value.value,
            "number:АГБП-000064:2024-12-31T23:59:59",
        )

    def test_prepare_write_value_rejects_reference_without_manager_path(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        with self.assertRaises(WriteExecutionError):
            session._prepare_write_value("Номенклатура", {"code": "0001"})

    def test_write_object_wraps_1c_validation_errors_as_write_errors(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        with self.assertRaisesRegex(WriteExecutionError, "1C refused to write"):
            session._write_object(FakeFailingWriteDocument())


class GetObjectByUidTests(unittest.TestCase):
    def test_get_object_by_uid_uses_manager_get_ref(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        payload = session.get_object_by_uid(
            "Catalogs.Номенклатура",
            "11111111-1111-1111-1111-111111111111",
            ["Code", "Description"],
        )

        self.assertEqual(payload["manager_path"], "Catalogs.Номенклатура")
        self.assertEqual(payload["uid"], "11111111-1111-1111-1111-111111111111")
        self.assertEqual(payload["reference"], "uid:11111111-1111-1111-1111-111111111111")
        self.assertEqual(payload["Code"], "0001")
        self.assertEqual(payload["Description"], "Object from UID")


class DocumentMovementsTests(unittest.TestCase):
    def test_get_document_movements_reads_selected_register(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        payload = session.get_document_movements(
            "Documents.ДокументРасчетовСКонтрагентом",
            ObjectLookup(number="DOC-1"),
            None,
            ["Товары"],
            ["Period", "Количество"],
            10,
        )

        self.assertEqual(payload["manager_path"], "Documents.ДокументРасчетовСКонтрагентом")
        self.assertEqual(payload["movements"][0]["register"], "Товары")
        self.assertEqual(payload["movements"][0]["row_count"], 1)
        self.assertEqual(payload["movements"][0]["rows"][0]["Количество"], 3)

    def test_clear_document_movements_clears_and_writes_selected_register(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        payload = session.clear_document_movements(
            "Documents.ДокументРасчетовСКонтрагентом",
            ObjectLookup(number="DOC-1"),
            None,
            ["Товары"],
        )

        self.assertEqual(payload["cleared_movements"][0]["register"], "Товары")
        self.assertEqual(payload["cleared_movements"][0]["rows_before_clear"], 1)
        self.assertTrue(payload["cleared_movements"][0]["cleared"])


class ExecuteOneCCodeTests(unittest.TestCase):
    def test_execute_1c_code_calls_global_execute_method(self) -> None:
        connection = FakeConnection()
        session = OneCSession(
            connection=connection,
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        payload = session.execute_1c_code("execute", "Сообщить(\"ok\");")

        self.assertTrue(payload["executed"])
        self.assertEqual(connection.executed_code, ["Сообщить(\"ok\");"])

    def test_execute_1c_code_can_evaluate_expression(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        payload = session.execute_1c_code("evaluate", "1 + 1")

        self.assertEqual(payload["result"], 2)

    def test_execute_1c_code_wraps_runtime_errors(self) -> None:
        session = OneCSession(
            connection=FakeConnection(),
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )

        with self.assertRaisesRegex(WriteExecutionError, "1C code execution failed"):
            session.execute_1c_code("execute", "Ошибка")


class NormalizeValueTests(unittest.TestCase):
    def test_normalize_value_ignores_problematic_ref_attribute(self) -> None:
        value = FakeProblemReferenceValue()

        self.assertEqual(normalize_value(value), str(value))


class SerializeTableTests(unittest.TestCase):
    def test_serialize_table_uses_get_for_problematic_columns(self) -> None:
        session = OneCSession(
            connection=None,
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )
        table = FakeResultTable(
            rows=[FakeResultRow({"Субконто1": "Номенклатура-1", "Количество": 12})],
            column_names=["Субконто1", "Количество"],
        )

        payload = session._serialize_table(table, max_rows=10)

        self.assertEqual(payload["row_count"], 1)
        self.assertEqual(payload["rows"][0]["Субконто1"], "Номенклатура-1")
        self.assertEqual(payload["rows"][0]["Количество"], 12)

    def test_serialize_table_without_max_rows_returns_all_rows(self) -> None:
        session = OneCSession(
            connection=None,
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
        )
        table = FakeResultTable(
            rows=[
                FakeResultRow({"Количество": 1}),
                FakeResultRow({"Количество": 2}),
            ],
            column_names=["Количество"],
        )

        payload = session._serialize_table(table, max_rows=None)

        self.assertEqual(payload["row_count"], 2)
        self.assertEqual(len(payload["rows"]), 2)
        self.assertFalse(payload["truncated"])


class WorkerRecoveryTests(unittest.TestCase):
    def test_query_error_does_not_retry_same_request_or_drop_connection(self) -> None:
        worker = OneCComWorker.__new__(OneCComWorker)
        request = WorkerRequest(
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
            connection_string='Srvr="localhost";Ref="buh";',
            action_name="execute_query",
            args=("ВЫБРАТЬ *", 10),
            kwargs={},
            future=Future(),
        )
        connection_key = ("V85.COMConnector", 'Srvr="localhost";Ref="buh";')
        cached_connection = object()
        connections = {connection_key: cached_connection}

        with mock.patch.object(worker, "_get_session", return_value=mock.Mock()) as mock_get_session:
            with mock.patch.object(
                worker,
                "_invoke",
                side_effect=QueryExecutionError("bad query"),
            ) as mock_invoke:
                with self.assertRaises(QueryExecutionError):
                    worker._handle_request(request, {}, connections)

        self.assertEqual(mock_get_session.call_count, 1)
        self.assertEqual(mock_invoke.call_count, 1)
        self.assertEqual(connections, {connection_key: cached_connection})

    def test_object_not_found_does_not_retry_same_request_or_drop_connection(self) -> None:
        worker = OneCComWorker.__new__(OneCComWorker)
        request = WorkerRequest(
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
            connection_string='Srvr="localhost";Ref="buh";',
            action_name="get_object",
            args=("Documents.ВводНачальныхОстатков", mock.Mock(), []),
            kwargs={},
            future=Future(),
        )
        connection_key = ("V85.COMConnector", 'Srvr="localhost";Ref="buh";')
        cached_connection = object()
        connections = {connection_key: cached_connection}

        with mock.patch.object(worker, "_get_session", return_value=mock.Mock()) as mock_get_session:
            with mock.patch.object(
                worker,
                "_invoke",
                side_effect=ObjectNotFoundError("not found"),
            ) as mock_invoke:
                with self.assertRaises(ObjectNotFoundError):
                    worker._handle_request(request, {}, connections)

        self.assertEqual(mock_get_session.call_count, 1)
        self.assertEqual(mock_invoke.call_count, 1)
        self.assertEqual(connections, {connection_key: cached_connection})

    def test_write_error_does_not_retry_same_request_or_drop_connection(self) -> None:
        worker = OneCComWorker.__new__(OneCComWorker)
        request = WorkerRequest(
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
            connection_string='Srvr="localhost";Ref="buh";',
            action_name="create_object",
            args=("Documents.ВводНачальныхОстатков", {}, {}),
            kwargs={},
            future=Future(),
        )
        connection_key = ("V85.COMConnector", 'Srvr="localhost";Ref="buh";')
        cached_connection = object()
        connections = {connection_key: cached_connection}

        with mock.patch.object(worker, "_get_session", return_value=mock.Mock()) as mock_get_session:
            with mock.patch.object(
                worker,
                "_invoke",
                side_effect=WriteExecutionError("bad write"),
            ) as mock_invoke:
                with self.assertRaises(WriteExecutionError):
                    worker._handle_request(request, {}, connections)

        self.assertEqual(mock_get_session.call_count, 1)
        self.assertEqual(mock_invoke.call_count, 1)
        self.assertEqual(connections, {connection_key: cached_connection})

    def test_general_error_retries_with_new_connector(self) -> None:
        worker = OneCComWorker.__new__(OneCComWorker)
        request = WorkerRequest(
            selection=ConnectorSelection(
                connector=ConnectorSpec(label="8.5", prog_id="V85.COMConnector"),
                installed_version="8.5.0",
                tried_prog_ids=("V85.COMConnector",),
            ),
            connection_string='Srvr="localhost";Ref="buh";',
            action_name="get_metadata",
            args=(["Catalogs"],),
            kwargs={},
            future=Future(),
        )
        connections = {
            ("V85.COMConnector", 'Srvr="localhost";Ref="buh";'): object(),
        }

        sessions = [mock.Mock(name="first"), mock.Mock(name="second")]
        with mock.patch.object(worker, "_get_session", side_effect=sessions) as mock_get_session:
            with mock.patch.object(
                worker,
                "_invoke",
                side_effect=[RuntimeError("boom"), {"ok": True}],
            ) as mock_invoke:
                result = worker._handle_request(request, {}, connections)

        self.assertEqual(result, {"ok": True})
        self.assertEqual(mock_get_session.call_count, 2)
        self.assertEqual(mock_invoke.call_count, 2)
        self.assertEqual(mock_get_session.call_args_list[1].kwargs["force_reconnect"], True)
        self.assertEqual(mock_get_session.call_args_list[1].kwargs["force_new_connector"], True)


class GatewayWorkerRestartTests(unittest.TestCase):
    def test_ensure_worker_recreates_dead_worker(self) -> None:
        gateway = OneCGateway.__new__(OneCGateway)
        gateway.profile_store = mock.Mock()
        dead_worker = mock.Mock()
        dead_worker.is_alive.return_value = False
        dead_worker.shutdown.return_value = None
        gateway._worker = dead_worker

        with mock.patch("onec_mcp_server.connection.OneCComWorker") as mock_worker_cls:
            new_worker = mock.Mock()
            mock_worker_cls.return_value = new_worker
            gateway._ensure_worker()

        self.assertIs(gateway._worker, new_worker)
        dead_worker.shutdown.assert_called_once()


if __name__ == "__main__":
    unittest.main()
