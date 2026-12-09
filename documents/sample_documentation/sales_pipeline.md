# Sales Pipeline (TechNova Retail)

> Demonstration documentation for a synthetic company. Not real company data.

## Overview
The `sales_pipeline` DAG runs daily. Tasks: `extract_sales` -> `transform_sales` -> `quality_checks` -> `load_warehouse`.
Normal behaviour: about 100,000 records processed, about 5 minutes runtime, data quality score of 98% or higher.

## Sources and destinations
Source: `sales.csv` (one row per transaction) and the `customers` lookup table.
Destination: `sales_enriched` table used by revenue reporting.

## Transformation: transform_sales
The `transform_sales` task is defined in `sales_transform.sql`. It enriches each sales row with customer attributes
by joining `sales` to `customers` on `customer_id`.

## Join rules
The transformation must use a LEFT JOIN from `sales` to `customers`. Sales records whose `customer_id` has no match in
`customers` must be retained, with NULL customer attributes. Using an INNER JOIN silently drops unmatched sales records.
This produces a sudden drop in record count without any error in the logs, and is a known cause of incorrect revenue totals.

## Schema: sales_enriched
| column | type | notes |
|---|---|---|
| transaction_id | integer | primary key, unique, never null |
| customer_id | integer | required in source data |
| order_amount | decimal | must be greater than zero |
| customer_name | text | NULL allowed when customer is unmatched |

## Dependencies
`customer_pipeline` must complete before `sales_pipeline` starts, because it refreshes the `customers` table.
