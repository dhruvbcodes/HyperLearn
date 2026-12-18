# LAG and LEAD

`LAG(col, n)` reads a value from n rows before the current row in the partition ordering, and
`LEAD(col, n)` reads n rows after. Both return NULL when no such row exists, unless you pass a
default as the third argument.

## Finding gaps between events

Compare each login date with the previous one to measure the gap in days.

```sql
SELECT user_id, login_date,
       julianday(login_date) - julianday(LAG(login_date) OVER (
           PARTITION BY user_id ORDER BY login_date)) AS days_since_previous
FROM logins;
```

A streak is a run of rows whose gap is exactly one day. Filter on the computed gap in an outer
query, because window functions cannot appear in `WHERE`.

## Period over period change

`amount - LAG(amount) OVER (ORDER BY sale_date)` gives the change since the previous sale.
