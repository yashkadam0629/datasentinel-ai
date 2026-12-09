# TechNova Retail Business Rules

> Demonstration business rules for a synthetic company.

## Data integrity
- `transaction_id` must be unique across all sales records.
- `order_amount` must be greater than zero.
- `customer_id` cannot be null in source sales data.
- `email` must follow a valid email format.

## Completeness
- No sales record may be dropped during transformation. Unmatched customer records must be retained so revenue
  reporting includes every transaction.
- Daily record counts should stay within 10% of the 7-day rolling average. Deviations above 25% are high severity.

## Change control
- Changes to production transformations require human approval after automated validation.
- Source data must never be deleted or modified by automated tools.
