-- Q03 | v_recent_movements | time-range + two joins. The partitioning win (Stage 5).
-- A 30-day window over 24 months of history: 1/24th of the table, which is
-- exactly the shape partition pruning is for.
--
-- The view's own joins, with "today" fixed at 2026-09-01, the day the generated
-- data ends. The view itself uses CURRENT_DATE, and the data does not move: a
-- month later its window was empty, the planner expected one row instead of
-- thousands, and the gate failed on a plan nobody had changed.
SELECT sm.movement_id, sm.created_at, p.sku, w.code AS warehouse_code, sm.movement_type, sm.quantity
FROM   stock_movements sm
JOIN   products   p ON p.product_id   = sm.product_id
JOIN   warehouses w ON w.warehouse_id = sm.warehouse_id
WHERE  sm.created_at >= DATE '2026-09-01' - INTERVAL '30 days'
ORDER  BY sm.created_at DESC
LIMIT  200;
