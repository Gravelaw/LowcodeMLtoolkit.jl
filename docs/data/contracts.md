# Check files with a contract

A contract says what a file must look like, so a bad one is refused before it does harm.

```
ithax-ml contract passengers > passengers.toml
ithax-ml check new.csv --contract passengers.toml
```

The first command drafts a contract from a table: types, share of blanks and number of rows. Edit it, for example:

```toml
[freshness]
column = "updated_at"
max_age = "26h"
```

Columns can also have `min`, `max`, `allowed` and `pattern`, and whole [rules](columns.md#rules) go under `[[rules]]`.

- `check` reports all problems at once and ends with code 3.
- The draft refuses a file with less than half the rows. If small files are normal, take out `expected` and `max_drop_pct`.
- To check a file before you predict with it, add `--data-contract passengers.toml` to `ithax-ml score`.
