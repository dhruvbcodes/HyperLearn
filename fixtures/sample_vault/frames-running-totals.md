# Frames and running totals

A window frame limits which rows of the partition an aggregate sees for the current row.

## Running total

```sql
SELECT sale_date, amount,
       SUM(amount) OVER (ORDER BY sale_date
                         ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_total
FROM sales;
```

## ROWS versus RANGE

`ROWS` counts physical rows. `RANGE` includes every row whose ordering value equals the current
one, so duplicate dates are added together at once. When a running total looks too large on
duplicate dates, check which one the frame uses.

## Moving average

`AVG(amount) OVER (ORDER BY sale_date ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)` averages the
current row and the two before it.
