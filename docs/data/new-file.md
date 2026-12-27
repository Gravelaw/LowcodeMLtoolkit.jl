# When next month's file comes

Compare the new file with the last one, then repeat all your work with one command.

## Do it again with a new file

On the table's step **File**, choose **Do it again with a new file…**. You first see what differs, and what was made from the table: other tables, charts, dashboards, report results, test rows and models. After your yes, the file replaces the old one and everything is made again in the right order.

```
ithax-ml again sales march.xlsx --look                    # only shows what would happen
ithax-ml again sales march.xlsx --runs --title "March"    # --runs also trains the models again
```

```python
p.look_again("sales", "march.xlsx")
p.again("sales", "march.xlsx", runs=True)
```

- **Dates.** A filter on the last month, quarter or year moves along. Other dates stay, and the app lists them. Check your own SQL once: a date such as `20260201` isn't recognised.
- **Questions.** The app stops before changing anything if a combination would start to repeat rows, or if a new numbered column such as `visit_4` appears.
- **Units.** If a usual value is suddenly ten times as large or small, it asks you to check the unit.
- **Scores.** New rows need new test rows, so scores from before and after aren't ranked together.
- **Failures.** If something can't be made again, no table is changed, and the message names the reason.

If you replaced a table with **Add data…**, **Update everything…** does the same for what still holds the old rows.

## If the new file doesn't fit

When values don't match the types from before, nothing is imported until you decide for each column:

```python
p.add("february.csv", like="january", own_types=["day"], accept_blanks=["weight"])
```

`own_types` takes the type of the new file. `accept_blanks` keeps the type and makes these values blank. On the command line: `--own-type day`, `--accept-blanks weight`.

## This month beside last month

Choose the older table under **Compare with**. Each column is new, gone, changed or the same, and "changed" means more than chance. If a column names the rows, you also see which rows are new, gone or changed.

```
ithax-ml compare-tables orders_may orders_april --by order_id --keep changed corrected_orders
```

```python
p.compare_tables("orders_may", "orders_april", by=["order_id"])
p.keep_differences("orders_may", "orders_april", "changed", "corrected_orders")
```
