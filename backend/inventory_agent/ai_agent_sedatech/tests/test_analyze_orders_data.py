from datetime import date, datetime

import pandas as pd
import pytest

from services.order_service import OrderService
from repositories.demo_order_repository import DemoOrderRepository
from tools.factory import build_tool_registry
from tools.orders.analyze_orders import AnalyzeDataArguments, create_analyze_data_handler


class AnalyzeRepository:
    def __init__(self) -> None:
        self.arguments = {}

    def analyze_orders_data(self, **arguments):
        self.arguments = arguments
        return pd.DataFrame.from_records([{
            "CreatedAt": datetime(2026, 8, 21, 12, 30),
            "selling_price": 1499.0,
            "Country": "DE",
        }])


def test_analyze_handler_aggregates_dataframe() -> None:
    repository = AnalyzeRepository()
    handler = create_analyze_data_handler(OrderService(repository))
    result = handler(
        metrics=["revenue", "order_count"],
        group_by=["year", "month"], filters={},
        date_from=date(2026, 8, 1), document_type="R",
    )
    assert result["row_count"] == 1
    assert result["rows"][0] == {
        "year": 2026, "month": 8, "revenue": 1499.0, "order_count": 1
    }
    assert repository.arguments["document_type"] == "R"


@pytest.mark.parametrize("document_type", ["L", "R"])
def test_demo_price_metrics_match_order_details_and_allow_empty_results(document_type):
    repository = DemoOrderRepository()
    order = repository.find_by_order_number("LS163908")
    result = create_analyze_data_handler(OrderService(repository))(
        metrics=["selling_price", "production_cost", "gross_profit", "order_count"],
        document_type=document_type,
    )
    assert result["rows"] == [{
        "selling_price": order.selling_price if document_type == "L" else None,
        "production_cost": None,
        "gross_profit": None,
        "order_count": 1 if document_type == "L" else 0,
    }]


def test_analyze_tool_is_registered() -> None:
    registry = build_tool_registry(OrderService(AnalyzeRepository()))
    tool_names = [schema["function"]["name"] for schema in registry.schemas()]
    assert "analyze_data" in tool_names
    assert "analyze_orders_data" not in tool_names


def test_analyze_handler_forwards_document_filters() -> None:
    repository = AnalyzeRepository()
    handler = create_analyze_data_handler(OrderService(repository))
    handler(metrics=["order_count"], document_type="L", status=0)
    assert repository.arguments["document_type"] == "L"
    assert repository.arguments["status"] == 0


def test_analyze_handler_defaults_to_final_document_type() -> None:
    repository = AnalyzeRepository()
    handler = create_analyze_data_handler(OrderService(repository))
    handler(metrics=["order_count"])
    assert repository.arguments["document_type"] == "R"


def test_month_grouping_also_includes_year() -> None:
    result = create_analyze_data_handler(OrderService(AnalyzeRepository()))(
        metrics=["order_count"], group_by=["month"]
    )
    assert result["rows"][0]["year"] == 2026
    assert result["rows"][0]["month"] == 8


@pytest.mark.parametrize("group", ["day", "week"])
def test_daily_and_weekly_grouping_across_year_boundary(group) -> None:
    class CalendarRepository:
        def analyze_orders_data(self, **arguments):
            return pd.DataFrame({
                "CreatedAt": pd.to_datetime([
                    "2025-12-31 09:00", "2025-12-31 17:00",
                    "2026-01-04 23:59", "2026-01-05 00:00",
                    "2027-01-05 12:00",
                ]),
                "selling_price": [10, 20, 30, 40, 50],
            })

    arguments = AnalyzeDataArguments(
        metrics=["order_count", "revenue"], group_by=[group], sort_by=group,
    )
    result = create_analyze_data_handler(OrderService(CalendarRepository()))(
        **arguments.model_dump()
    )
    if group == "day":
        assert result["rows"] == [
            {"day": "2025-12-31", "order_count": 2, "revenue": 30},
            {"day": "2026-01-04", "order_count": 1, "revenue": 30},
            {"day": "2026-01-05", "order_count": 1, "revenue": 40},
            {"day": "2027-01-05", "order_count": 1, "revenue": 50},
        ]
    else:
        assert result["rows"] == [
            {"week": "2025-12-29", "order_count": 3, "revenue": 60},
            {"week": "2026-01-05", "order_count": 1, "revenue": 40},
            {"week": "2027-01-04", "order_count": 1, "revenue": 50},
        ]


def test_partial_month_dates_expand_to_month_boundaries() -> None:
    arguments = AnalyzeDataArguments(
        metrics=["order_count"], date_from="2025-06", date_to="2025-06"
    )
    assert arguments.date_from == date(2025, 6, 1)
    assert arguments.date_to == date(2025, 6, 30)


def test_blank_date_to_is_treated_as_open_ended() -> None:
    arguments = AnalyzeDataArguments(metrics=["order_count"], date_to="")
    assert arguments.date_to is None


def test_dates_are_promoted_out_of_filters() -> None:
    arguments = AnalyzeDataArguments(
        metrics=["order_count"],
        filters={"date_from": "2025-06", "country": "DE"},
    )
    assert arguments.date_from == date(2025, 6, 1)
    assert arguments.filters == {"country": "DE"}


def test_all_demo_orders_are_included_in_search_and_aggregation() -> None:
    repository = DemoOrderRepository()
    order = repository.find_by_order_number("LS163908")
    repository._orders = {str(index): order for index in range(10001)}

    assert len(repository.filter_orders()) == 10001
    assert len(repository.filter_orders(limit=250)) == 250
    assert len(repository.analyze_orders_data(document_type="L", max_rows=20000)) == 10001
    result = create_analyze_data_handler(OrderService(repository))(
        **AnalyzeDataArguments(
            metrics=["order_count"], group_by=[], document_type="L", limit=20000,
        ).model_dump()
    )
    assert result["rows"] == [{"order_count": 10001}]
