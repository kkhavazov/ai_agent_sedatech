# Sedatech AI Support Agent — First Refactor

A small, layered starter architecture for a customer-support agent using Ollama,
optional Gemini escalation, explicit tools, and replaceable repositories.

## Structure

```text
app.py                  CLI entry point
factory.py              dependency wiring
config.py               environment settings
agent/                   orchestration, state, prompts, validation
llm/                     Ollama/Gemini adapters and model routing
tools/                   schemas, registry, and thin AI-facing adapters
services/                business rules
repositories/            demo and SQL Server data access
models/                  domain and response models
tests/                   unit tests
```

## Setup

Model settings are shared with the backend. See
[`MODEL_CONFIGURATION.md`](../../MODEL_CONFIGURATION.md) for environment
variables and precedence, including standalone CLI usage.

Use Python 3.11 or newer.

```powershell
cd sedatech_ai_agent_refactor
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
copy .env.example .env
```

Make sure Ollama is running and the model is installed:

```powershell
ollama pull qwen3.5:9b
ollama list
```

Run the agent:

```powershell
python app.py
```

Run the component forecast worker in a separate terminal or service process:

```powershell
python -m services.forecast_worker
```

The worker warms the forecast cache when it starts and refreshes it every day
using the Europe/Berlin timezone. Configure its schedule and forecast horizon in
`.env`:

```env
FORECAST_RUN_HOUR=8
FORECAST_RUN_MINUTE=0
FORECAST_WEEKS=1
```

Try:

```text
What is the status of order 13891?
```

The demo repository contains that order so you can test tool calling before
connecting the production database.

## Run tests

```powershell
pytest -q
```

## Enable Gemini

In `.env`:

```env
MODEL_PROVIDER=gemini
GEMINI_API_KEY=your-key
GEMINI_MODEL=gemini-2.5-flash
```

For simple routing between local and Gemini:

```env
MODEL_PROVIDER=hybrid
```

The current hybrid router is intentionally basic. Replace its keyword rule only
after you have an evaluation set of real tickets.

## Connect SQL Server

First update the real table and column names in:

```text
repositories/sqlserver_order_repository.py
```

Then set:

```env
REPOSITORY_BACKEND=sqlserver
SQLSERVER_CONNECTION_STRING=DRIVER={SQL Server};SERVER=YOUR_SERVER;DATABASE=ShopCenterSL2014;Trusted_Connection=yes;
```

Keep the Windows/SQL account read-only and keep every query parameterized. Do
not add a generic `execute_sql` tool for the model.

## Incoming delivery lookup SQL

`get_delivery` (MCP: `inventory_get_delivery`) is registered alongside the existing
delivery history tool. `GET_DELIVERY_QUERY` in
`repositories/sqlserver_delivery_repository.py` looks up incoming supplier
documents with WE (received) number prefixes and their component
lines (type A). It uses the
existing delivery repository's SQL Server connection. If the query is empty,
the tool returns a configuration error rather than a misleading "not found".

Inputs are strings; preserve leading zeros. Bare WE document numbers route to
`get_delivery`. Direct BE requests are rejected before database access; invoice
searches resolve only WE documents. Linked BE lines are read internally for receipt
status after a WE document is resolved. Customer order/shortage tools reject both prefixes.
Order prefixes are normalized to uppercase; invoice references
are preserved. Supply at least one:

```json
{"order_number": "WE000123"}
{"invoice_number": "00004567"}
{"order_number": "WE000123", "invoice_number": "00004567"}
```

The query receives a parameter dictionary with `order_number` and `invoice_number`.
Use bound `%(order_number)s` and `%(invoice_number)s` placeholders (no quotes,
Python formatting, or string interpolation). A null parameter disables that
filter. Order numbers match exactly; invoice numbers match **either** invoice
column with OR. When both inputs are supplied, combine the order condition and
the invoice condition with AND. Restrict the query to incoming supplier records.

Return one row per component line, with the following aliases. All aliases are
required; return SQL NULL for unknown values where nullable. Do not use SELECT *,
limit the component rows, collapse repeated SKUs, or duplicate lines through joins.
Pre-aggregate stock/receipt joins as needed. Return all matching documents so
duplicate supplier invoice numbers can be reported as ambiguous.

| SQL alias | Meaning |
| --- | --- |
| `delivery_key` | Incoming WE document number as text; used only for grouping and not returned. |
| `order_number` | Resolved WE document number, required for the second query. |
| `provider` | Supplier company name, text or NULL. |
| `delivery_invoice_number` | Supplier's delivery invoice number, text or NULL. |
| `internal_invoice_number` | Our internal invoice number, text or NULL. |
| `price_without_vat` | Recorded document total excluding VAT, number or NULL. |
| `price_with_vat` | Recorded document total including VAT, number or NULL. |
| `expected_delivery_date` | Planned delivery date from `BELEG.Liefertermin`, or NULL. Once finished, also used as `delivery_date` per business rule. |
| `component_name` | Component name, text or NULL. |
| `component_sku` | Non-null SKU as text. |
| `quantity` | Quantity on the received WE document line, nonnegative number or NULL. |
| `awaiting` | NULL in the first query; populated per SKU from the second query. Do not infer from WE quantities. |
| `currently_in_stock` | Current stock for this SKU across all deliveries, number or NULL. Not this delivery's received quantity. |
| `price_per_item` | Recorded unit purchase price excluding VAT, number or NULL. |
| `price_overall` | Recorded component-line total excluding VAT, number or NULL. |

Repeat identical header values on every row of a document. The service groups by
`delivery_key` and returns the header once with a `components` list. It preserves
recorded prices rather than deriving totals or assuming a VAT rate or currency.
The first query uses `Menge` for the WE line quantity. Stock is summed
across `LAGERP`/`SERIE`; a missing stock aggregate is returned as zero by the query.

Once exactly one WE document is resolved, the service calls `GET_ORDERED_QUERY`
with **the first query's returned `order_number`**, including when the user supplied
only an invoice number. The second query finds that WE document and follows its
`LieferBelegNr` to the BE document's `Belegnummer`, returning `Status`, `article_name`, `SKU`, and `expecting` from linked BE
component lines. No result or multiple WE matches skips this status lookup.

`Status = 2` means `finished: true` and forces `awaiting` to zero regardless of
`expecting`. Any other known status means `finished: false` and uses `expecting`
for awaiting, even when expecting is zero. Missing status is unknown. Quantities
are summed per SKU across linked order lines after zeroing finished rows. A SKU
is finished only if every linked row has status 2; any unfinished row makes it
unfinished, otherwise missing status keeps it unknown. Missing quantity keeps the
SKU's awaiting total unknown. Repeated WE lines for the same SKU share this total;
**do not sum awaiting across those duplicate received lines**.

Components only found in the second query are included with their name, SKU,
awaiting, and finished; their WE quantity, stock, and prices are unknown. WE
components without a status match retain unknown awaiting/finished. Overall
delivery completion is false if any component is unfinished, true if every
component is finished, and otherwise unknown. Query errors are reported instead
of silently assuming the delivery is complete.

Completion takes precedence over the planned date and current stock. A finished
delivery must be described as finished even when its planned date is today or in
the future. Per business rule, the computed `delivery_date` uses
`expected_delivery_date` when `finished` is true; otherwise it is null. A missing
planned date stays null even when finished. Preserve `expected_delivery_date` as
the source value, but use `delivery_date` when describing a finished delivery.

When a source explicitly supplies `finished: true`, it overrides a conflicting
awaiting quantity: the model normalizes it to zero before returning the result.
This applies to the finished component, or all components for an explicitly
finished delivery. False or unknown completion does not trigger this override.
No matching WE rows means `found: false`, even if BE records exist. There is no
BE fallback or automatic conversion from BE to WE. Multiple received documents return
identifying fields only, with `ambiguous: true`, for clarification.

`analyze_deliveries` remains the component/provider/date history search and uses
supplier document dates. `get_delivery` provides exact delivery details and the
planned delivery date; actual receipt dates are not currently returned.
Customer sales still use `get_order`.

## Add another tool

1. Add or reuse a service method.
2. Create a Pydantic argument model and thin handler in `tools/`.
3. Register it in `tools/factory.py`.
4. Add unit tests for validation, success, and failure.

## Next production improvements

- Preserve provider-native tool-call history for Gemini rather than the minimal
  text conversion used in this first scaffold.
- Add structured logs and request IDs.
- Add per-domain tool selection instead of sending all schemas.
- Add database integration tests against a read-only test database.
- Add ticket-history/RAG tools and source citations in generated drafts.
- Add an explicit human-approval state before any external action.
