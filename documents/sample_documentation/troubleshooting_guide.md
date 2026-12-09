# Pipeline Troubleshooting Guide

> Demonstration guide for a synthetic company.

## Record count drop
Compare source row count with transformed row count. If rows are missing but logs show no errors, inspect joins and
filters in the transformation. An INNER JOIN against a lookup table removes rows with no match. Check whether the lookup
table is missing keys, and whether the business rule requires unmatched rows to be retained (use LEFT JOIN).

## SQL transformation errors
Errors such as "no such column" or "syntax error" mean the query references a missing column or is malformed.
Check recent schema changes and compare the query against the documented schema.

## Database connection failures
"Connection refused" or "could not connect" indicates the database is unreachable. Check credentials, host availability
and network access. Do not retry in a tight loop.

## Schema mismatch
A KeyError on a column name or "unexpected column" indicates the upstream schema changed. Compare the source file
header with the documented schema.

## Duplicate transaction IDs
Duplicates often come from join fan-out when the lookup table has repeated keys, or from repeated ingestion of the same
file. Check key uniqueness in the lookup table before deduplicating.

## Execution timeout
Long runs can be caused by larger input volume, slow joins or resource limits. Compare duration with the historical average.
