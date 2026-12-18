# Ranking and ties

Window ranking functions number the rows of each partition after an `ORDER BY`. They only
differ in how they treat rows that tie on the ordering column.

## ROW_NUMBER

`ROW_NUMBER()` hands out 1, 2, 3 without ever repeating. Tied rows get different numbers in an
arbitrary order, so add a tie-breaker column if the result must be deterministic.

## RANK leaves gaps

`RANK()` gives tied rows the same rank and then skips ahead. Salaries of 100, 100, 90 rank as
1, 1, 3. Rank 2 never appears, so the sequence has a gap after every tie.

```sql
SELECT name, salary, RANK() OVER (ORDER BY salary DESC) AS salary_rank
FROM employees;
```

## DENSE_RANK has no gaps

`DENSE_RANK()` also shares a rank between tied rows but continues with the next number, so
100, 100, 90 become 1, 1, 2. Use it for "top 3 distinct salaries" questions.

## Interview checklist

- Ask whether ties should share a position.
- Ask whether the next position may be skipped.
- Pick `RANK` or `DENSE_RANK` and say why.
