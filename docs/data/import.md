# Add files

Press **Add data…** and choose, drop or tick any number of files. Or on the command line:

```
ithax-ml add passengers.csv orders.xlsx
```

Separator, encoding and types are worked out from every row, and the app lists what it guessed. Your file is copied, so the original can move or change.

## Look before you add

In the browser, you see the first rows of each file. Change a type below its name, or choose **leave out**. **Settings of the file** has the rest, such as the separator.

```python
seen = p.look("titanic.csv", types={"ticket": "text"})
seen["questions"]  # each with the setting that answers it
p.add("titanic.csv", types={"ticket": "text", "cabin": "leave_out"})
```

`ithax-ml add titanic.csv --look` prints the same.

## What it reads

CSV, Excel, JSON, Parquet (also partitioned folders), SQLite and DuckDB files, and files from SAS, SPSS and Stata, also packed as `.gz` or zip. **Paste a table…** takes cells from Excel or a web page; Excel copies only the digits it shows.

From a database, take what you need with a query:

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

Some things are only told, in the notes of the import: a code such as `NA` that became a blank, `1E5` or `3.10` that became a number, and dates in several ways of writing. Choose the type **Text** if the value is a name or a code.

Lines that are left out are kept in `left_out.csv`, beside the import.

In the browser, you choose the answer. In Python and on the command line, the file is refused, and the message names the setting. Only unclear dates don't stop it there: they stay text.

## Many sheets or files at once

Tick the sheets of a workbook, or the tables of a database or zip. **Make one table** puts them under each other. The column `from_file` says where each row came from.

```
ithax-ml add year.xlsx --all-sheets --as-one
ithax-ml add sales/ --as-one --match "*.csv"
```

```python
p.add("year.xlsx", parts=["Jan", "Feb"], as_one=True)
p.add("sales/", as_one=True, files="*.csv", same={"Quantity": "Qty"}, differ="keep")
```

`same` joins columns that have another name in some files.

## Files from SAS, SPSS and Stata

Names for codes come along: charts show "low", calculations keep the 1. Codes marked as missing become blanks. For SAS, choose the `.sas7bcat` file with the names together with the data.

## Rows from your own script

Hand over a Polars, pandas or Arrow table, for example from a web service:

```python
p.add(frame, "orders", origin="orders of June, from the shop database")
```

`origin` stands where the file name would. Keep passwords out of it.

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

The words "none" and "NA" are read as blanks. If one is an answer, such as no other illness, a note says how to get it back.

To change a type, use the list below its name, or see [Types of columns](types.md).

These need a [table step](clean.md#in-python) with a formula:

| Situation | Formula |
| --- | --- |
| Dates such as 17.14.11 | `read_date(day, "yy.dd.mm")` |
| Times such as 12/31/2024 2:30 PM | `read_date(at, "mm/dd/yyyy hh:mi am")` |
| Date and time in two columns | `with_time(day, clock)`, which the app [offers](types.md#a-date-and-a-time-in-two-columns) |
| Computer time, such as 1504210000000 | `from_unix(created_at)` |
| Weights such as 52 kg and 10 lb | `in_unit(weight, "kg")` |
| Prices in several currencies | `amount(price)`, and `extract(price, "([$€])")` for the sign. Nothing is converted. |

If the file grows or a new one comes every month, see [When next month's file comes](new-file.md).
