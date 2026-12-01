import json
import sqlite3
from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from models.delivery import DeliveryDetails
from repositories import sqlserver_delivery_repository as sql_module
from repositories.sqlserver_delivery_repository import SqlServerDeliveryRepository
from services.delivery_service import DeliveryService
from services.order_service import OrderService
from tools.factory import build_tool_registry
from tools.missing_component_tools import build_find_missing_components_tool


def delivery_row(**overrides):
    return {
        "delivery_key": "internal-key-1", "order_number": "WE000123",
        "provider": "Supplier A", "delivery_invoice_number": "00004567",
        "internal_invoice_number": "IN-000089", "price_without_vat": Decimal("180.01"),
        "price_with_vat": Decimal("214.21"), "expected_delivery_date": datetime(2026, 11, 27, 10, 30),
        "component_name": "CPU", "component_sku": "CP00001", "quantity": Decimal("2"),
        "awaiting": Decimal("0"), "currently_in_stock": Decimal("12"),
        "price_per_item": Decimal("100"), "price_overall": Decimal("180.01"),
        **overrides,
    }


def registry_for(repository):
    sales = MagicMock()
    sales.get_order.side_effect = AssertionError("Supplier lookup must not query customer sales")
    return build_tool_registry(OrderService(sales), delivery_service=DeliveryService(repository))


def repository_for(rows):
    repository = MagicMock()
    repository.get_delivery_data.return_value = rows
    repository.get_delivery_status_data.return_value = [
        {"article_name": row["component_name"], "SKU": row["component_sku"],
         "Status": (2 if row.get("finished") is True or ("finished" not in row and row["awaiting"] == 0)
                    else None if row.get("finished", row["awaiting"]) is None else 0),
         "expecting": row["awaiting"]}
        for row in rows
    ]
    return repository


@pytest.mark.parametrize("arguments,expected", [
    ({"order_number": " WE000123 "}, {"order_number": "WE000123", "invoice_number": None}),
    ({"invoice_number": " 00004567 "}, {"order_number": None, "invoice_number": "00004567"}),
    ({"invoice_number": "IN-000089"}, {"order_number": None, "invoice_number": "IN-000089"}),
    ({"order_number": "WE000123", "invoice_number": "00004567"},
     {"order_number": "WE000123", "invoice_number": "00004567"}),
])
def test_lookup_forwards_identifiers_and_returns_only_delivery_details(arguments, expected):
    repository = repository_for([delivery_row(unrelated_customer_email="do-not-return")])
    result = registry_for(repository).execute("get_delivery", arguments)
    assert result["success"] is True
    repository.get_delivery_data.assert_called_once_with(**expected)
    repository.get_delivery_status_data.assert_called_once_with(order_number="WE000123")
    data = result["data"]
    assert set(data) == {
        "found", "order_number", "provider", "delivery_invoice_number", "internal_invoice_number",
        "price_without_vat", "price_with_vat", "expected_delivery_date", "delivery_date", "finished", "components",
    }
    assert data["delivery_invoice_number"] == "00004567"
    assert data["internal_invoice_number"] == "IN-000089"
    assert data["price_without_vat"] == 180.01  # Preserve recorded discounted total.
    assert data["price_with_vat"] == 214.21
    assert data["expected_delivery_date"] == "2026-11-27T10:30:00"
    assert data["delivery_date"] == data["expected_delivery_date"]
    assert data["components"] == [{
        "component_name": "CPU", "component_sku": "CP00001", "quantity": 2,
        "awaiting": 0, "currently_in_stock": 12, "price_per_item": 100,
        "price_overall": 180.01, "finished": True,
    }]
    assert data["found"] is True
    assert data["finished"] is True
    json.dumps(data, allow_nan=False)


@pytest.mark.parametrize("awaiting,finished", [
    ([0, 0], True), ([0, 1], False), ([None, 1], False), ([0, None], None),
])
def test_completion_uses_all_lines_and_preserves_repeated_skus(awaiting, finished):
    repository = repository_for([delivery_row(awaiting=value, currently_in_stock=0) for value in awaiting])
    data = registry_for(repository).execute("get_delivery", {"order_number": "WE000123"})["data"]
    assert len(data["components"]) == 2
    assert data["finished"] is finished  # Zero current stock does not imply an incomplete receipt.
    assert [line["finished"] for line in data["components"]] == [finished, finished]
    expected_awaiting = None if None in awaiting else sum(awaiting)
    assert [line["awaiting"] for line in data["components"]] == [expected_awaiting, expected_awaiting]


@pytest.mark.parametrize("awaiting", [5, None, 0])
def test_explicit_finished_component_normalizes_awaiting_before_tool_output(awaiting):
    row = delivery_row(awaiting=awaiting, finished=True)
    result = registry_for(repository_for([row])).execute("get_delivery", {"order_number": "WE000123"})
    assert result["success"] is True
    assert result["data"]["components"][0]["awaiting"] == 0
    assert result["data"]["components"][0]["finished"] is True
    assert result["data"]["finished"] is True
    assert row["awaiting"] == awaiting  # Do not mutate source records.


@pytest.mark.parametrize("finished", [False, None])
def test_unfinished_or_unknown_component_keeps_nonzero_awaiting(finished):
    rows = [delivery_row(awaiting=7, finished=True), delivery_row(awaiting=3, finished=finished, component_sku="ME00001")]
    result = registry_for(repository_for(rows)).execute("get_delivery", {"order_number": "WE000123"})
    assert result["success"] is True
    assert [line["awaiting"] for line in result["data"]["components"]] == [0, 3]
    assert result["data"]["finished"] is finished


def test_explicit_finished_delivery_normalizes_all_component_quantities():
    rows = [delivery_row(awaiting=8), delivery_row(awaiting=3, component_sku="ME00001")]
    delivery = DeliveryDetails.model_validate({**rows[0], "components": rows, "finished": True})
    data = delivery.model_dump(mode="json")
    assert data["finished"] is True
    assert [line["awaiting"] for line in data["components"]] == [0, 0]
    assert all(line["finished"] for line in data["components"])
    assert [row["awaiting"] for row in rows] == [8, 3]


@pytest.mark.parametrize("arguments", [
    {}, {"order_number": None, "invoice_number": None}, {"invoice_number": " "},
    {"order_number": "BE000123"}, {"order_number": " be000123 "},
    {"order_number": "BE000123", "invoice_number": "IN-000089"},
    {"order_number": "RA171165"}, {"order_number": "LS163908"},
    {"order_number": ""}, {"invoice_number": 123}, {"invoice_number": "1", "sku": "CP00001"},
])
def test_invalid_identifiers_do_not_access_repository(arguments):
    repository = repository_for([])
    result = registry_for(repository).execute("get_delivery", arguments)
    assert result["error"]["code"] == "INVALID_ARGUMENTS"
    repository.get_delivery_data.assert_not_called()


def test_no_matches_and_unknown_values_are_distinct():
    result = registry_for(repository_for([])).execute("get_delivery", {"invoice_number": "absent"})
    assert result["success"] is True
    assert result["data"]["found"] is False
    repository = repository_for([delivery_row(
        price_with_vat=None, expected_delivery_date=None, awaiting=None, currently_in_stock=None,
    )])
    data = registry_for(repository).execute("get_delivery", {"invoice_number": "00004567"})["data"]
    assert data["found"] is True
    assert data["finished"] is None
    assert data["price_with_vat"] is None
    assert data["expected_delivery_date"] is None
    assert data["components"][0]["currently_in_stock"] is None


def test_duplicate_invoice_numbers_do_not_merge_different_deliveries():
    repository = repository_for([
        delivery_row(), delivery_row(delivery_key="internal-key-2", provider="Supplier B"),
    ])
    data = registry_for(repository).execute("get_delivery", {"invoice_number": "00004567"})["data"]
    assert data["ambiguous"] is True
    repository.get_delivery_status_data.assert_not_called()
    assert data["found"] is False
    assert len(data["matches"]) == 2
    assert {match["provider"] for match in data["matches"]} == {"Supplier A", "Supplier B"}
    assert all(set(match) == {
        "order_number", "provider", "delivery_invoice_number", "internal_invoice_number",
    } for match in data["matches"])


def test_inconsistent_header_is_rejected_instead_of_choosing_a_total():
    repository = repository_for([delivery_row(), delivery_row(price_with_vat=999)])
    result = registry_for(repository).execute("get_delivery", {"invoice_number": "00004567"})
    assert result["success"] is False
    assert "inconsistent header" in result["error"]["message"]


@pytest.mark.parametrize("bad_value", [-1, float("nan"), float("inf")])
def test_invalid_awaiting_is_not_misreported_as_finished(bad_value):
    repository = repository_for([delivery_row(awaiting=bad_value)])
    result = registry_for(repository).execute("get_delivery", {"invoice_number": "00004567"})
    assert result["success"] is False
    assert result["data"] is None


def sql_repository():
    return SqlServerDeliveryRepository("example", "example", "example", "example")


def test_unconfigured_query_fails_before_connecting(monkeypatch):
    repository = sql_repository()
    monkeypatch.setattr(sql_module, "GET_DELIVERY_QUERY", "")
    connect = MagicMock(side_effect=AssertionError("Must not connect before query is configured"))
    monkeypatch.setattr(repository, "_connect", connect)
    result = registry_for(repository).execute("get_delivery", {"invoice_number": "00004567"})
    assert result["success"] is False
    assert "GET_DELIVERY_QUERY" in result["error"]["message"]
    connect.assert_not_called()


def test_unconfigured_repository_is_not_reported_as_no_match():
    result = registry_for(None).execute("get_delivery", {"invoice_number": "00004567"})
    assert result["success"] is False
    assert "No incoming-delivery repository" in result["error"]["message"]


def test_query_binds_identifiers_and_reads_all_lines(monkeypatch):
    repository = sql_repository()
    query = "TEST QUERY %(order_number)s %(invoice_number)s"
    monkeypatch.setattr(sql_module, "GET_DELIVERY_QUERY", query)
    connection = MagicMock()
    cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [
        [delivery_row(), delivery_row(awaiting=1)],
        [{"Status": 0, "expecting": 1, "SKU": "CP00001", "article_name": "CPU"}],
    ]
    monkeypatch.setattr(repository, "_connect", lambda: connection)
    invoice = "000' OR 1=1 --"
    result = registry_for(repository).execute("get_delivery", {"invoice_number": invoice})
    assert cursor.execute.call_args_list[0].args == (query, {"order_number": None, "invoice_number": invoice})
    assert cursor.execute.call_args_list[1].args == (sql_module.GET_ORDERED_QUERY, {"order_number": "WE000123"})
    assert result["success"] is True
    assert len(result["data"]["components"]) == 2
    assert result["data"]["finished"] is False
    assert connection.__exit__.call_count == 2


@pytest.fixture
def delivery_sql(monkeypatch):
    """Execute the real SELECT/joins/filters locally, adapting only SQL Server syntax."""
    database = sqlite3.connect(":memory:")
    database.row_factory = sqlite3.Row
    database.executescript("""
        CREATE TABLE BELEG (
            Belegnummer TEXT, Belegtyp TEXT, RefAdresse TEXT, IhrZeichen TEXT,
            FreierText1 TEXT, Name TEXT, EuroNetto REAL, EuroBrutto REAL, Liefertermin TEXT
        );
        CREATE TABLE BELEGP (
            Belegnummer TEXT, Belegtyp TEXT, Zeilentyp TEXT, Bezeichnung TEXT,
            Artikelnummer TEXT, Menge REAL, EditMenge REAL, Einzelpreis REAL,
            Gesamtpreis REAL, AngelegtAm TEXT
        );
        CREATE TABLE ART (Artikelnummer TEXT);
        CREATE TABLE SERIE (Id INTEGER, Artikelnummer TEXT);
        CREATE TABLE LAGERP (IdSerie INTEGER, Bestand REAL);
        INSERT INTO BELEG VALUES
            ('BE000123', 'B', 'same-address', '00004567', 'IN-000089', 'Supplier A', 999, 1188.81, NULL),
            ('BE000130', 'B', 'same-address', 'BE-ONLY', 'BE-ONLY-INTERNAL', 'Supplier A', 999, 1188.81, NULL),
            ('WE000125', 'E', 'same-address', 'RECEIVED-INV', 'IN-000091', 'Supplier A', 50, 59.5, NULL),
            ('WE000123', 'B', 'same-address', '00004567', 'IN-000089', 'Supplier A', 180.01, 214.21, '2026-12-01'),
            ('WE000124', 'B', 'same-address', '00004567', 'IN-000090', 'Supplier A', 50, 59.5, NULL),
            ('RA000123', 'R', 'customer', '00004567', 'IN-000089', 'Customer', 999, 1188.81, NULL),
            ('RA-ONLY', 'R', 'customer', 'SALES-ONLY', 'R1', 'Customer', 999, 1188.81, NULL);
        INSERT INTO BELEGP VALUES
            ('BE000123', 'B', 'A', 'Ordered CPU', 'CP00001', 99, 99, 999, 999, '2026-11-27'),
            ('BE000130', 'B', 'A', 'Ordered CPU', 'CP00001', 99, 99, 999, 999, '2026-11-27'),
            ('WE000125', 'E', 'A', 'CPU', 'CP00001', 1, 0, 50, 50, '2026-11-26'),
            ('WE000123', 'B', 'A', 'CPU', 'CP00001', 2, 0, 100, 180.01, '2026-11-27'),
            ('WE000123', 'B', 'A', 'RAM', 'ME00001', 1, 1, 20, 20, '2026-11-26'),
            ('WE000124', 'B', 'A', 'CPU', 'CP00001', 1, 0, 50, 50, '2026-11-26'),
            ('WE000123', 'B', 'T', 'Non-component text', 'CP00001', 99, 99, 0, 0, '2026-11-27'),
            ('WE000123', 'R', 'A', 'Sales CPU', 'CP00001', 99, 99, 999, 999, '2026-11-27'),
            ('RA-ONLY', 'R', 'A', 'Sales CPU', 'CP00001', 99, 99, 999, 999, '2026-11-27');
        INSERT INTO ART VALUES ('CP00001'), ('ME00001');
        INSERT INTO SERIE VALUES (1, 'CP00001'), (2, 'CP00001');
        INSERT INTO LAGERP VALUES (1, 2), (1, 3), (2, 7);
        ALTER TABLE BELEG ADD COLUMN Status INTEGER;
        ALTER TABLE BELEG ADD COLUMN LieferBelegNr TEXT;
        UPDATE BELEG SET Status=0 WHERE Belegnummer='BE000123';
        UPDATE BELEG SET LieferBelegNr='BE000123' WHERE Belegnummer='WE000123';
        UPDATE BELEGP SET EditMenge=3 WHERE Belegnummer='BE000123';
        UPDATE BELEG SET Status=2 WHERE Belegnummer='BE000130';
        UPDATE BELEG SET LieferBelegNr='BE000130' WHERE Belegnummer='WE000125';
        INSERT INTO BELEG (Belegnummer, Belegtyp, Status, LieferBelegNr) VALUES
            ('BE000131', 'B', 2, 'WE000123'), ('BE000132', 'B', 0, 'WE000123');
        INSERT INTO ART VALUES ('HD00001');
        INSERT INTO BELEGP VALUES
            ('BE000123', 'B', 'A', 'RAM', 'ME00001', 9, 9, 20, 180, '2026-11-28'),
            ('BE000123', 'B', 'A', 'SSD not received', 'HD00001', 4, 4, 50, 200, '2026-11-29'),
            ('BE000131', 'B', 'A', 'Unrelated RAM', 'ME00001', 99, 99, 20, 1980, '2026-11-28'),
            ('BE000123', 'B', 'T', 'Ignore text', 'CP00001', 999, 999, 0, 0, '2026-11-27'),
            ('BE000123', 'R', 'A', 'Ignore wrong document type', 'CP00001', 999, 999, 0, 0, '2026-11-27');
        INSERT INTO BELEG (Belegnummer, Belegtyp, FreierText1, Liefertermin, LieferBelegNr, Status) VALUES
            ('WE097776', 'S', '38010', '2026-11-27', 'BE096944', 0),
            ('BE096944', 'B', NULL, NULL, NULL, 2);
        INSERT INTO ART VALUES ('TW00269'), ('TW00269a');
        INSERT INTO BELEGP (Belegnummer, Belegtyp, Zeilentyp, Artikelnummer, Menge, EditMenge) VALUES
            ('WE097776', 'S', 'A', 'TW00269', 15, 15),
            ('WE097776', 'S', 'A', 'TW00269a', 5, 5),
            ('BE096944', 'B', 'A', 'TW00269', 15, 15),
            ('BE096944', 'B', 'A', 'TW00269a', 5, 5);
    """)
    repository = sql_repository()
    connection = MagicMock()
    cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value

    def execute(query, parameters):
        query = query.replace("USE SL_M100;", "").replace("dbo.", "")
        for name in parameters:
            query = query.replace(f"%({name})s", f":{name}")
        cursor.fetchall.return_value = [dict(row) for row in database.execute(query, parameters).fetchall()]

    cursor.execute.side_effect = execute
    monkeypatch.setattr(repository, "_connect", lambda: connection)
    try:
        yield registry_for(repository)
    finally:
        database.close()


@pytest.mark.parametrize("arguments", [
    {"order_number": "WE000123"},
    {"invoice_number": "IN-000089"},
    {"order_number": "WE000123", "invoice_number": "00004567"},
    {"order_number": "WE000123", "invoice_number": "IN-000089"},
])
def test_real_query_maps_aliases_excludes_sales_and_keeps_all_components(delivery_sql, arguments):
    result = delivery_sql.execute("get_delivery", arguments)
    assert result["success"] is True, result
    data = result["data"]
    assert data["found"] is True
    assert data["order_number"] == "WE000123"
    assert data["delivery_invoice_number"] == "00004567"
    assert data["internal_invoice_number"] == "IN-000089"
    assert data["expected_delivery_date"].startswith("2026-12-01")
    assert data["price_without_vat"] == 180.01
    assert data["price_with_vat"] == 214.21
    assert [line["quantity"] for line in data["components"]] == [2, 1, None]
    assert [line["currently_in_stock"] for line in data["components"]] == [12, 0, None]
    assert data["finished"] is False
    assert [(line["component_sku"], line["awaiting"], line["finished"]) for line in data["components"]] == [
        ("CP00001", 3, False), ("ME00001", 9, False), ("HD00001", 4, False),
    ]
    assert data["components"][2]["component_name"] == "SSD not received"
    assert data["components"][2]["price_overall"] is None


@pytest.mark.parametrize("arguments", [
    {"order_number": "WE000123", "invoice_number": "IN-000090"},
    {"order_number": "WE000123", "invoice_number": "absent"},
    {"order_number": "WE999999", "invoice_number": "IN-000089"},
    {"invoice_number": "SALES-ONLY"},
    {"invoice_number": "BE-ONLY"}, {"invoice_number": "BE-ONLY-INTERNAL"},
    {"invoice_number": "000' OR 1=1 --"},
])
def test_real_query_requires_both_filters_and_only_matches_incoming_deliveries(delivery_sql, arguments):
    result = delivery_sql.execute("get_delivery", arguments)
    assert result["success"] is True, result
    assert result["data"]["found"] is False


def test_real_query_keeps_documents_with_same_address_and_invoice_separate(delivery_sql):
    result = delivery_sql.execute("get_delivery", {"invoice_number": "00004567"})
    assert result["success"] is True, result
    assert result["data"]["ambiguous"] is True
    assert {match["order_number"] for match in result["data"]["matches"]} == {"WE000123", "WE000124"}


@pytest.mark.parametrize("arguments", [
    {"order_number": "WE000125"}, {"order_number": " we000125 "},
    {"invoice_number": "RECEIVED-INV"}, {"invoice_number": "IN-000091"},
])
def test_received_delivery_lookup_is_not_restricted_to_ordered_document_type(delivery_sql, arguments):
    # E is a fixture value, not an assumption about the production receipt type.
    result = delivery_sql.execute("get_delivery", arguments)
    assert result["success"] is True, result
    assert result["data"]["order_number"] == "WE000125"
    assert result["data"]["finished"] is True
    assert result["data"]["components"][0]["awaiting"] == 0


def test_invoice_38010_follows_we_reference_and_finishes_all_components(delivery_sql):
    result = delivery_sql.execute("get_delivery", {"invoice_number": "38010"})
    assert result["success"] is True, result
    data = result["data"]
    assert data["order_number"] == "WE097776"
    assert data["finished"] is True
    assert len(data["components"]) == 2
    assert {line["component_sku"] for line in data["components"]} == {"TW00269", "TW00269a"}
    assert all(line["finished"] is True and line["awaiting"] == 0 for line in data["components"])
    assert data["delivery_date"] == data["expected_delivery_date"]
    assert data["delivery_date"].startswith("2026-11-27")


@pytest.mark.parametrize("planned_date", [None, datetime(2020, 1, 1), datetime(2026, 11, 27), datetime(2099, 1, 1)])
@pytest.mark.parametrize("status,finished", [(2, True), (0, False), (None, None)])
def test_delivery_date_uses_planned_date_only_when_finished(planned_date, status, finished):
    repository = repository_for([delivery_row(expected_delivery_date=planned_date)])
    repository.get_delivery_status_data.return_value = [
        {"Status": status, "expecting": 8, "SKU": "CP00001", "article_name": "CPU"},
    ]
    result = registry_for(repository).execute("get_delivery", {"invoice_number": "IN-000089"})
    assert result["success"] is True, result
    data = result["data"]
    assert data["finished"] is finished
    assert data["delivery_date"] == (data["expected_delivery_date"] if finished else None)


@pytest.mark.parametrize("document", ["BE000123", "WE000125", " be000123 ", "we000125"])
@pytest.mark.parametrize("tool", ["get_order", "filter_orders", "count_orders", "find_missing_components"])
def test_supplier_document_ids_never_query_customer_tools(document, tool):
    sales = MagicMock()
    missing_service = MagicMock()
    registry = build_tool_registry(OrderService(sales))
    registry.register(build_find_missing_components_tool(missing_service))
    result = registry.execute(tool, {"order_number": document})
    assert result["success"] is False
    assert result["error"]["code"] == "INVALID_ARGUMENTS"
    assert "get_delivery" in result["error"]["message"]
    assert sales.mock_calls == []
    assert missing_service.mock_calls == []


@pytest.mark.parametrize("document", ["be000123", "WE000125"])
def test_direct_customer_service_rejects_supplier_documents(document):
    repository = MagicMock()
    service = OrderService(repository)
    with pytest.raises(ValueError, match="get_delivery"):
        service.get_order(document)
    with pytest.raises(ValueError, match="get_delivery"):
        service.filter_orders(order_number=document)
    assert repository.mock_calls == []


def test_direct_delivery_service_rejects_be_without_accessing_repository():
    repository = MagicMock()
    with pytest.raises(ValueError, match="BE orders are currently ignored"):
        DeliveryService(repository).get_delivery(order_number=" be000123 ", invoice_number=None)
    assert repository.mock_calls == []


def test_direct_delivery_repository_rejects_be_before_connecting(monkeypatch):
    repository = sql_repository()
    connect = MagicMock()
    monkeypatch.setattr(repository, "_connect", connect)
    with pytest.raises(ValueError, match="BE orders are currently ignored"):
        repository.get_delivery_data(order_number="BE000123", invoice_number="IN-000089")
    connect.assert_not_called()


@pytest.mark.parametrize("status,expecting,awaiting,finished", [
    (2, 12, 0, True), ("2", None, 0, True), (2, -5, 0, True),
    (0, 5, 5, False), (0, 0, 0, False), (1, 0, 0, False),
    (0, None, None, False), (None, 3, 3, None),
])
def test_linked_status_is_authoritative(status, expecting, awaiting, finished):
    repository = repository_for([delivery_row(awaiting=0, finished=True)])
    repository.get_delivery_status_data.return_value = [
        {"Status": status, "expecting": expecting, "SKU": "CP00001", "article_name": "CPU"},
    ]
    result = registry_for(repository).execute("get_delivery", {"invoice_number": "IN-000089"})
    assert result["success"] is True, result
    assert result["data"]["components"][0]["awaiting"] == awaiting
    assert result["data"]["components"][0]["finished"] is finished
    assert result["data"]["finished"] is finished


def test_missing_status_does_not_reuse_receipt_quantity_or_claim_completion():
    repository = repository_for([delivery_row(awaiting=0, finished=True)])
    repository.get_delivery_status_data.return_value = []
    result = registry_for(repository).execute("get_delivery", {"order_number": "WE000123"})
    assert result["success"] is True
    assert result["data"]["components"][0]["awaiting"] is None
    assert result["data"]["finished"] is None


def test_duplicate_status_skus_sum_only_unfinished_quantities():
    repository = repository_for([delivery_row(), delivery_row()])
    repository.get_delivery_status_data.return_value = [
        {"Status": 2, "expecting": 100, "SKU": "CP00001", "article_name": "CPU"},
        {"Status": 0, "expecting": 2, "SKU": "CP00001", "article_name": "CPU"},
        {"Status": 0, "expecting": 3, "SKU": "CP00001", "article_name": "CPU"},
    ]
    result = registry_for(repository).execute("get_delivery", {"order_number": "WE000123"})
    assert result["success"] is True
    assert [line["awaiting"] for line in result["data"]["components"]] == [5, 5]
    assert result["data"]["finished"] is False


@pytest.mark.parametrize("expecting", [-1, float("nan"), float("inf")])
def test_invalid_unfinished_status_quantity_fails_without_fabricating_zero(expecting):
    repository = repository_for([delivery_row()])
    repository.get_delivery_status_data.return_value = [
        {"Status": 0, "expecting": expecting, "SKU": "CP00001", "article_name": "CPU"},
    ]
    result = registry_for(repository).execute("get_delivery", {"order_number": "WE000123"})
    assert result["success"] is False


def test_status_query_configuration_error_is_not_reported_as_finished(delivery_sql, monkeypatch):
    monkeypatch.setattr(sql_module, "GET_ORDERED_QUERY", "")
    result = delivery_sql.execute("get_delivery", {"order_number": "WE000123"})
    assert result["success"] is False
    assert "GET_ORDERED_QUERY" in result["error"]["message"]


def test_no_delivery_skips_status_query():
    repository = repository_for([])
    result = registry_for(repository).execute("get_delivery", {"invoice_number": "absent"})
    assert result["data"]["found"] is False
    repository.get_delivery_status_data.assert_not_called()
