# Customer Pipeline (TechNova Retail)

> Demonstration documentation for a synthetic company.

## Overview
The `customer_pipeline` DAG refreshes the `customers` lookup table every night before the sales pipeline runs.
Tasks: `extract_customers` -> `clean_customers` -> `load_customers`.

## Cleaning rules
Email addresses are validated against a standard format. Records with invalid emails are flagged, not deleted.
`customer_id` is unique. Duplicate customer records are merged by keeping the most recently updated row.

## Schema: customers
| column | type | notes |
|---|---|---|
| customer_id | integer | primary key |
| customer_name | text | required |
| email | text | must be a valid email format |

## Impact of failures
If the customer pipeline fails or loads fewer customers than expected, downstream sales enrichment can lose matches.
Downstream pipelines: `sales_pipeline`.
