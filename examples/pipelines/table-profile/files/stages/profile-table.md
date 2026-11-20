# Profile the table

Read `measurements.csv`. It is a comma-separated table with a header row. The data are
synthetic.

Write exactly one file, `column_profile.json`, with this shape:

```json
{
  "n_rows": 5,
  "columns": {
    "<column name>": {"n_missing": 0, "min": 1.0, "max": 2.0}
  }
}
```

- `n_rows` counts data rows, not the header.
- Include every column in header order.
- An empty cell is missing.
- `min` and `max` are numbers when every non-missing value in the column parses as a
  number; otherwise both are `null`.
- Do not round. Do not add fields.
