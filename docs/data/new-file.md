# When next month's file comes

Compare the new file with the one before, then do the same work again with it.

## Compare a new file with the one before

With `like`, or under the name of a table there is, the notes say what is different: labels, blanks or a currency that were not there before, missing and new columns, and fixes that found nothing to change. Labels that only locked test rows hold count as new. If values do not fit the types of the table before, nothing is imported until you decide per column:

```python
p.add("february.csv", like="january", own_types=["day"], accept_blanks=["weight"])
```

`own_types` takes the type of the new file. `accept_blanks` keeps the type and makes these values blank; the report repeats how many. On the command line these are `--own-type day` and `--accept-blanks weight`, with `all` for every column. The same holds when a saved query or a combination is made again.

A column with several currencies, such as $5 and €5, stays text; choose `amount` if the signs do not matter. A model remembers the signs it learned from. If a later file, a request or a drift check has another one, such as € after $, the answer says so; nothing is converted.

"Clean this table" finds such dates and offers the step. A file with a few letters cut in half is still read: those places show as � and are counted in a note. In JSON, a field inside a field becomes a column such as `snippet.title`.

## Do it again with a new file

The step "File" of a table has "Do it again with a new file…". First you see what differs in the file, and what was made from the table: tables, saved charts, dashboards, results of the report, test rows and models. Nothing is changed before you say so. Then the file takes the place of the old one, and everything is made again in the right order.

- The results go into a new report beside the old one, or in the place of the old ones, and each shows the number from before. Models are trained again only when you ask, with the same settings.
- A filter on the last month, week, quarter or year of a table moves along with the new rows. Any other date stays, also in SQL, and you are told where: dates such as `2026-02-01`, and conditions such as `month(day) = 2`, `monthname(day) = 'February'` or `strftime(day, '%m') = '02'`. A date written in another way, such as `20260201` or a month that comes from another table, is not recognised, so look at your own SQL once.
- Two things stop it with a question, and nothing is changed until you answer. A combination begins to repeat rows, for example because the new file has two rows per person: totals would double. It also stops when rows that were repeated before are repeated at least a fifth more often; when it is less, the result says so with both numbers. Or the file has a new numbered column, such as `visit_4` after `visit_1` to `visit_3`, and those were made into rows.
- When the usual value of a column is ten times as large or small as before, you are asked to check its unit.
- A survival model keeps the time that you chose. Where the program found the time, it finds it again, and you are told when it is another one. Forecasts, groups and searches for unusual rows are made again too.
- The new rows need new test rows, set aside in the same way. So scores from before and after come from different rows, and the runs are not ranked together. For a forecast every setting stays, such as the delay, the step, the range and the holidays. A table beside it that holds the same rows holds them back too: the answer names it, says how many rows it shows now, and which results of the report are older.
- If something cannot be made again, for example because a column is missing, no table is changed, and the message says which one stopped it. A result that cannot be asked again stays as it was, with the reason.
- After "Add data…" replaced a table, "Update everything…" does the same for all that still holds the old rows. It also finishes what was left when the program stopped right after the new tables were in place.

```
ithax-ml again sales march.xlsx --look
ithax-ml again sales march.xlsx --runs --title "March"
ithax-ml again visits april.csv --new-columns fold --accept-repeats
```

In Python: `p.look_again("sales", "march.xlsx")`, `p.again("sales", "march.xlsx", runs=True)` and `p.renewals("sales")` for what was made again so far. Without a file, `again` updates what is out of date. The command ends with code 4 when a model could not be trained again. An assistant asks you before it does this.

## This month beside last month

Choose the older table under "Compare with". Every column is new, gone, changed or the same. "Changed" means more than chance would do with so many rows. When a column names the rows, such as `order_id`, you also get the rows that are new, gone or changed, and which columns changed in them. "Keep these rows as a table" saves one of the three lists. Locked test rows stay out.

```python
p.compare_tables("orders_may", "orders_april", by=["order_id"])
p.keep_differences("orders_may", "orders_april", "changed", "corrected_orders")
```

```
ithax-ml compare-tables orders_may orders_april --by order_id --keep changed corrected_orders
```
