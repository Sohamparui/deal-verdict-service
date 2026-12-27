# Database Performance & Query Optimization

## Composite B-Tree Index

To optimize product history lookups ordered by recency (avoiding slow full-table sequential scans and in-memory sorts at scale), we created a composite B-Tree index:

```sql
CREATE INDEX idx_deals_product_created
ON analyzed_deals (product_name, created_at DESC);
```

## Query Plan Verification (`EXPLAIN ANALYZE`)

```sql
EXPLAIN ANALYZE
SELECT * FROM analyzed_deals
WHERE product_name = 'iPhone 15 128GB'
ORDER BY created_at DESC
LIMIT 10;
```

## Output (Initial Table State)

```text
-> Sort (cost=3.41..3.41 rows=2 width=152) (actual time=0.054..0.054 rows=0 loops=1)
```

## Engineering Takeaway

With only 1–2 rows in the table, PostgreSQL's cost-based query planner intentionally skips the B-Tree index because reading a single page in memory and sorting it is cheaper than traversing the index tree first. As the table grows into thousands/millions of rows, the planner automatically switches to an Index Scan using `idx_deals_product_created` to keep lookup latency $O(\log N)$ instead of $O(N \log N)$.
