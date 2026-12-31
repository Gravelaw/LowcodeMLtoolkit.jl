# Add files

1. Press **Add data…** in the menu.
2. Drop files, or press **Choose files…**. **Paste a table…** takes cells from Excel or a web page.
3. Look at the first rows of each file. Change a type below a column's name, or choose **Leave out**. **Settings of the file** has the rest, such as the separator.
4. Answer what the app asks, and press **Add table**.

![Add data shows the first rows of visits.csv with a type below each name, and asks whether the day or the month comes first.](../images/add-light.png)

Or on the command line; `--look` only shows what would be added:

```
ithax-ml add passengers.csv orders.xlsx
ithax-ml add titanic.csv --look
```

```python
seen = p.look("titanic.csv", types={"ticket": "text"})
seen["questions"]  # each with the setting that answers it
p.add("titanic.csv", types={"ticket": "text", "cabin": "leave_out"})
```

Separator, encoding and types are worked out from every row, and the app lists what it guessed. Your file is copied, so the original can move or change.

**It reads** CSV, Excel, JSON, Parquet (also partitioned folders), SQLite and DuckDB files, and files from SAS, SPSS and Stata, also packed as `.gz` or zip. For servers, see [Databases](databases.md).

## The name of the table

A table is called like its file, without the signs that a name can't have: `sales (1).csv` becomes `sales_1`. In the app you can change the name before you add the file. Elsewhere, use `--name` or `p.add("sales (1).csv", "sales")`.

Add a file again, and its table gets the new rows. If the name already belongs to a table of another file, nothing is replaced: the command line and Python stop and ask for another name, and the app says so beside the name.

## When it asks

| Question | Answer on the command line |
| --- | --- |
| Is the first row data, or names? | `--header-row 0` for data, `--header-row 1` for names |
| Lines with too few values | `--short-lines keep` or `leave_out` |
| Lines with too many values | `--long-lines leave_out` |
| Is 05/04/2024 in April or May? | column type `date_dmy` or `date_mdy` |

In Python and on the command line, the file is refused until you answer, and the message names the setting. Unclear dates stay text there. Lines that are left out are kept in `left_out.csv`, beside the import.

**Read the notes of the import.** They tell of a code such as `NA` that became a blank, or of `1E5` or `3.10` that became a number. If the value is a name or a code, choose the type **Text**.

## Many sheets or files at once

Tick the sheets of a workbook, or the tables of a database or zip. **Make one table** puts them under each other, and the column `from_file` says where each row came from.

```
ithax-ml add year.xlsx --all-sheets --as-one
ithax-ml add sales/ --as-one --match "*.csv"
ithax-ml add "sales/year=*/*.parquet" --name sales
ithax-ml add shop.db --name orders --sql "SELECT id, region, total FROM orders"
```

```python
p.add("year.xlsx", parts=["Jan", "Feb"], as_one=True)
p.add("sales/", as_one=True, files="*.csv", same={"Quantity": "Qty"}, differ="keep")
```

`same` joins columns that have another name in some files.

## Files that need a hint

| Situation | Option in Python |
| --- | --- |
| Title rows above the header | `header_row=3` |
| Names in two rows, such as 2023 above Q1 | `name_rows=2` |
| A row with units below the names | `skip_below=1` |
| Another separator, quote or comment sign | `separator="\|"`, `quote="'"`, `comment="#"` |
| One sheet of a workbook, one table of a database, or one list of a JSON file | `sheet="March"` |
| Codes that an SPSS file marks as missing should stay | `missing_codes="keep"` |
| Prices such as `1.200,50`, or dates such as 03/04/2024 | a [type](types.md) that says how they are written |
| Next month's file with the same layout | `like="passengers"` |

These need a [table step](clean.md#in-python) with a formula:

| Situation | Formula |
| --- | --- |
| Dates such as 17.14.11 | `read_date(day, "yy.dd.mm")` |
| Times such as 12/31/2024 2:30 PM | `read_date(at, "mm/dd/yyyy hh:mi am")` |
| Date and time in two columns | `with_time(day, clock)`, which the app [offers](types.md#a-date-and-a-time-in-two-columns) |
| Computer time, such as 1504210000000 | `from_unix(created_at)` |
| Weights such as 52 kg and 10 lb | `in_unit(weight, "kg")` |
| Prices in several currencies | `amount(price)`, and `extract(price, "([$€])")` for the sign. Nothing is converted |

## Files from SAS, SPSS and Stata

Names for codes come along: charts show "low", calculations keep the 1. Codes marked as missing become blanks. For SAS, choose the `.sas7bcat` file with the names together with the data.

## Rows from your own script

Hand over a Polars, pandas or Arrow table:

```python
p.add(frame, "orders", origin="orders of June, from the shop database")
```

`origin` stands where the file name would. Keep passwords out of it.

If the file grows or a new one comes every month, see [When next month's file comes](new-file.md).
