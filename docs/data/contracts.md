# Check files with a contract

Refuse a bad file before it does harm.

## Guard a hand-over with a contract

```
ithax-ml contract passengers > passengers.toml
ithax-ml check new.csv --contract passengers.toml
```

The draft holds the types and the share of missing values of the table you started from. Edit it before you use it. Under `[rows]` it holds the number of rows of that table and refuses a file with less than half of them, because it was probably cut short. Take `expected` and `max_drop_pct` out if smaller files are normal, such as rows to predict. You can add a freshness rule:

```toml
[freshness]
column = "updated_at"
max_age = "26h"
```

`check` reports all problems at once and ends with code 3. It also points at columns that look renamed. Put `--data-contract passengers.toml` on `score` to refuse a bad file before scoring. A new label gives a warning. A contract may also hold `min`, `max`, `allowed` and `pattern` for a column, and whole rules under `[[rules]]`, as the table has them.
