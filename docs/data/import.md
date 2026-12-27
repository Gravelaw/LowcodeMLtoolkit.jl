# Add files

Press **Add data…** and choose, drop or tick any number of files. Or on the command line:

```
ithax-ml add passengers.csv orders.xlsx
```

Separator, encoding and types are worked out from every row, and the app lists what it guessed. Your file is copied, so the original can move or change.

## What it reads

CSV, Excel, JSON, Parquet (also partitioned folders), SQLite and DuckDB files. From a database with several tables, take what you need with a query:

```
ithax-ml add shop.db --name orders --sql "SELECT id, region, total FROM orders"
ithax-ml add "sales/year=*/*.parquet" --name sales
```

## When it asks

Some guesses could give wrong numbers later, so the app asks:

| Question | Answer on the command line |
| --- | --- |
| Is the first row data, or names? | `--header-row 0` for data, `--header-row 1` for names |
| Lines with too few values | `--short-lines keep` or `leave_out` |
| Lines with too many values | `--long-lines leave_out` |
| Is 05/04/2024 in April or May? | column type `date_dmy` or `date_mdy` |

Lines that are left out are kept in `left_out.csv`, beside the import.

In the browser, the question appears with its answers.

## Files that need a hint

| Situation | Option in Python |
| --- | --- |
| Title rows above the header | `header_row=3` |
| One sheet of a workbook, or one list of a JSON file | `sheet="March"` |
| Prices such as `$1,200.50` | column type `amount` |
| Prices such as `1.200,50` | column type `amount_comma` |
| Next month's file with the same layout | `like="passengers"` |

To change a type, use the list **Type** on **Data**, or `ithax-ml types passengers price=amount`.

These need a [table step](clean.md#in-python) with a formula:

| Situation | Formula |
| --- | --- |
| Dates such as 17.14.11 | `read_date(day, "yy.dd.mm")` |
| Times such as 12/31/2024 2:30 PM | `read_date(at, "mm/dd/yyyy hh:mi am")` |
| Date and time in two columns | `with_time(day, clock)` |
| Computer time, such as 1504210000000 | `from_unix(created_at)` |
| Weights such as 52 kg and 10 lb | `in_unit(weight, "kg")` |
| Prices in several currencies | `amount(price)`, and `extract(price, "([$€])")` for the sign. Nothing is converted. |

For a file that comes every month, see [When next month's file comes](new-file.md).
