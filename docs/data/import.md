# Add data

Add files as they are. The app works out the separator, the encoding and the types, and asks where a guess could give wrong numbers.

## Open a messy file

The separator, the encoding and the column types are detected from every row. Results list what was guessed under `notes`.

| Situation | Option |
| --- | --- |
| Title rows above the header | `header_row=3` |
| One sheet of a workbook | `sheet="March"` |
| Prices such as `$1,200.50` | column type `amount` |
| Prices such as `1.200,50` | column type `amount_comma` |
| Dates such as 03/04/2024 | column type `date_dmy` or `date_mdy` |
| Dates in another form, such as 17.14.11 | a table step with `read_date(day, "yy.dd.mm")` |
| Times such as 12/31/2024 2:30 PM | `read_date(at, "mm/dd/yyyy hh:mi am")` |
| Weights such as 52 kg and 10 lb | a table step with `in_unit(weight, "kg")` |
| Prices in several currencies | `amount(price)` for the number and `extract(price, "([$€])")` for the sign |
| The date in one column, the time in another | a table step with `with_time(day, clock)` |
| Computer time, such as 1504210000000 | a table step with `from_unix(created_at)` |
| Several lists in one JSON file | `sheet="items"` |
| Next month's file with the same layout | `like="passengers"` reuses types, roles and steps, and compares the file with that table |
| Next month's file in the place of the old one | `p.again("sales", "march.xlsx")` also makes again what was made from the table, see [When next month's file comes](new-file.md) |

## Add several files

"Add data…" in the browser takes any number of files, by choosing, dropping or ticking them in an approved folder. You can change each table name before you import. A file that cannot be read says why in its own line, and the others still go in. The folders say how many data files they hold. Those without any are put away until you ask for them. On the command line, name the files after each other: `ithax-ml add a.csv b.csv`. There the first file that cannot be read stops the rest.

## Dates that can be read in two ways

Dates that can be read in two ways, such as 05/04/2024 10:00, are never read without asking. The finding shows both days, and you press the right one. Amounts in several currencies get a column with the sign and one with the amount. They are never converted.

## When the import asks

Three things in a CSV file are questions, because a wrong guess gives wrong numbers later:

- *A first row that looks like data.* `--header-row 0` means that the file has no names; the columns are then `column 1`, `column 2`. `--header-row 1` means that these are the names.
- *Many lines with too few values.* If a value in the middle is missing, the ones behind it stand under the wrong names. `--short-lines leave_out` leaves these lines out, `--short-lines keep` reads them with blanks at the end.
- *Lines with too many values.* `--long-lines leave_out` leaves them out.

Lines that are left out are kept beside the import, in `left_out.csv`.

## Read more than CSV

Excel, JSON, Parquet, partitioned Parquet folders, SQLite and DuckDB files work. For a database with more than one table, give the query. SQLite files use SQLite's SQL. Lengths of time in Excel, such as 26:30, are read as hours: 26.5. Empty lines in a CSV file are passed over, and the notes of the table say how many.

```
ithax-ml add shop.db --name orders --sql "SELECT o.id, c.region, o.total FROM orders o JOIN customers c ON c.id = o.customer"
ithax-ml add "sales/year=*/*.parquet" --name sales
```
