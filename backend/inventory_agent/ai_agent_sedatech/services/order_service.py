from __future__ import annotations

from datetime import date
from typing import Any, Callable, Literal

from models.order import Order
from models.document_numbers import require_customer_document_number
from repositories.order_repository import OrderRepository


class OrderNotFoundError(LookupError):
    pass


class OrderService:
    def __init__(self, repository: OrderRepository) -> None:
        self.repository = repository

    def get_order(self, order_number: str) -> Order:
        require_customer_document_number(order_number)
        normalized = order_number.strip().upper()
        if not normalized:
            raise ValueError("order_number cannot be empty")

        order = self.repository.find_by_order_number(normalized)
        if order is None:
            raise OrderNotFoundError(f"Order {normalized} was not found")
        return order

    from datetime import date


    def filter_orders(
        self,
        *,
        order_number: str | None = None,
        document_type: str | None = None,
        status: int | None = None,
        customer_name: str | None = None,
        country: str | None = None,
        address: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        sort_order: Literal["newest", "oldest"] = "newest",
        limit: int | None = None,
    ) -> list[Order]:
        require_customer_document_number(order_number)
        if date_from and date_to and date_from > date_to:
            raise ValueError(
                "date_from cannot be later than date_to"
            )
        has_filter = any(
            [
                order_number,
                status,
                document_type,
                customer_name,
                sort_order,
                date_from,
                date_to,
            ]
        )

        if not has_filter:
            raise ValueError(
                "At least one order filter must be provided"
            )

        safe_limit = max(1, int(limit)) if limit is not None else None

        return self.repository.filter_orders(
            order_number=order_number,
            document_type=document_type,
            status=status,
            customer_name=customer_name,
            date_from=date_from,
            date_to=date_to,
            sort_order=sort_order,
            limit=safe_limit,
        )
    def count_orders(
        self,
        *,
        document_type: str | None = None,
        status: int | None = None,
        country: str | None = None,
        address: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> int:
        if date_from and date_to and date_from > date_to:
            raise ValueError(
                "date_from cannot be later than date_to"
            )
        has_filter = any(
            [
                status,
                document_type,
                date_from,
                date_to,
            ]
        )

        if not has_filter:
            raise ValueError(
                "At least one order filter must be provided"
            )


        return self.repository.count_orders(
            document_type=document_type,
            status=status,
            date_from=date_from,
            date_to=date_to,
        )

    def analyze_data(
        self,
        *,
        metrics: list[str],
        group_by: list[str],
        filters: dict[str, str | int | float | bool],
        date_from: date | None = None,
        date_to: date | None = None,
        document_type: str | None = "R",
        status: int | None = None,
        sort_by: str | None = None,
        sort_direction: Literal["asc", "desc"] = "asc",
        limit: int | None = None,
    ) -> Any:
        if date_from and date_to and date_from > date_to:
            raise ValueError("date_from cannot be later than date_to")
        frame = self.repository.analyze_orders_data(
            date_from=date_from,
            date_to=date_to,
            document_type=document_type,
            status=status,
        )
        import pandas as pd

        columns = {
            "platform": "Platform", "country": "Country", "city": "City",
            "postcode": "Postcode", "customer_number": "CustomerNumber",
            "document_type": "DocumentType", "status": "Status",
        }
        for key, value in filters.items():
            column = columns.get(key)
            if column is None:
                raise ValueError(f"Unsupported filter: {key}")
            frame = frame[frame[column] == value]

        dates = pd.to_datetime(frame["CreatedAt"], errors="coerce")
        if "year" in group_by:
            frame = frame.assign(year=dates.dt.year)
        if "month" in group_by:
            frame = frame.assign(month=dates.dt.month)
        if "day" in group_by:
            frame = frame.assign(day=dates.dt.strftime("%Y-%m-%d"))
        if "week" in group_by:
            week_start = dates - pd.to_timedelta(dates.dt.dayofweek, unit="D")
            frame = frame.assign(week=week_start.dt.strftime("%Y-%m-%d"))
        rename_groups = {key: columns[key] for key in group_by if key in columns}
        frame = frame.rename(columns={value: key for key, value in rename_groups.items()})

        def sum_prices(values: pd.Series) -> Any:
            return values.sum(min_count=1)

        aggregations: dict[str, tuple[str, str | Callable[[pd.Series], Any]]] = {}
        for metric in ("revenue", "selling_price", "production_cost", "gross_profit"):
            if metric in metrics:
                column = "selling_price" if metric == "revenue" else metric
                aggregations[metric] = (column, sum_prices)
        if "order_count" in metrics:
            aggregations["order_count"] = ("CreatedAt", "size")

        if group_by:
            result = frame.groupby(group_by, dropna=False).agg(**aggregations).reset_index()
        else:
            values = {}
            for name, (column, operation) in aggregations.items():
                if callable(operation):
                    values[name] = operation(frame[column])
                    continue
                attribute = getattr(frame[column], operation)
                values[name] = attribute() if callable(attribute) else attribute
            result = pd.DataFrame([values])
        if sort_by:
            result = result.sort_values(sort_by, ascending=sort_direction == "asc")
        if limit is not None:
            result = result.head(limit)
        return result

    def analyze_orders_data(self, **arguments) -> Any:
        """Backward-compatible raw-data API."""
        return self.repository.analyze_orders_data(**arguments)
