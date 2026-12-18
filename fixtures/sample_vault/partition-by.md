---
title: PARTITION BY
tags: [sql, window-functions]
status: reviewed
---

# PARTITION BY

`PARTITION BY` splits the rows into independent groups before the window function runs. Unlike
`GROUP BY` it keeps every input row.

## Per-group numbering

```sql
SELECT name, department, salary,
       ROW_NUMBER() OVER (PARTITION BY department ORDER BY salary DESC) AS position
FROM employees;
```

The numbering restarts at 1 in every department.

## Top N per group

Wrap the numbered query in a subquery or CTE and filter `position <= 2`. The filter cannot be
placed in the same `SELECT`, since the window function is evaluated after `WHERE`.

## Common mistake

Forgetting `PARTITION BY` treats the whole table as a single partition.
