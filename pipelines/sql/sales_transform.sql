-- Sales enrichment: attach customer and product attributes to every sales transaction.
SELECT s.transaction_id, s.customer_id, s.product_id, s.quantity, s.order_amount, s.order_date, s.region,
       c.customer_name, c.email, p.product_name, p.category
FROM sales s
LEFT JOIN customers c ON s.customer_id = c.customer_id
LEFT JOIN products p ON s.product_id = p.product_id
