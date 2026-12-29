# Query with SQL

Every table of the project can be queried by its name, with [DuckDB's SQL](https://duckdb.org/docs/stable/sql/introduction). There is no database to set up. It can also ask [databases that you connected](#ask-databases-and-your-tables-together). Put names with spaces in double quotes.

## In the browser

On **Data**, press **Query with SQL**.

- **Choose** on the left: tables, columns, rows and order. The page writes the query and shows the result as you go.
- **Type** on the right. Ctrl+Enter runs the query, Ctrl+Space suggests names.
- **Examples…** has questions about your own table. **Saved and recent…** has the last 20 queries.
- **Keep all rows as a table** makes a table to chart, test or train on.

## In code

```python
p.query("SELECT Sex, avg(Fare) AS fare FROM passengers GROUP BY Sex")  # a polars table
p.save_query("SELECT * FROM passengers WHERE Age < 18", "children")  # a new table
```

```
ithax-ml query "SELECT count(*) FROM passengers"
ithax-ml query - --save sales_by_region < sales_by_region.sql
```

## Good to know

- A query sees your column types and cleaning steps. It doesn't see locked test rows.
- It only reads tables of the project and of your databases. It can't open files or change anything.
- A saved table remembers its query. When a source changes, the app says so; save the query again under the same name to update it.
- Results larger than memory are worked out on disk.

## Ask databases and your tables together

[Connect the database](databases.md#connect) first. Then write its name in front of a table, such as `shop.orders`:

```sql
SELECT p.segment, sum(o.amount) AS total
FROM shop.orders o JOIN people p ON p.id = o.customer
WHERE o.day >= '2026-01-01'
GROUP BY p.segment
```

Nothing is read while you type, only when you press **Run**. The first time, the app asks whether this project may read the table.

- **Only what is needed travels:** the columns you name and the rows your conditions let through. **What the databases sent** shows it for each table.
- **A large table is a question.** Above 10 million rows or 2 GB the query stops before it reads. A table of InfluxDB always needs a condition, because its size isn't known. Add one, or choose **Read all the same**.
- **The same question again** uses the rows that are here already. **Ask the databases again** gets the rows of now.
- **Days and hours are those in UTC,** because databases send their times that way. Beside a column of the project that has a time zone, write `timezone('UTC', o.created)` for a time from the database.
- **Test rows stay hidden** in the database table too, if you set some aside in a copy of it. The app finds them by the key of the table.
- **AI assistants** can't ask a database this way. They copy a table, after your yes.

```
ithax-ml query "SELECT count(*) FROM shop.orders WHERE day >= '2026-01-01'"
ithax-ml query "SELECT avg(amount) FROM shop.orders" --large --fresh
```

```python
p.query("SELECT avg(amount) FROM shop.orders", large=True, fresh=True)
```

`--large` reads a large table without the question, `--fresh` asks the databases again.

`SELECT *` also brings columns with personal data. A text such as `N/A` stays a text here, while a copy counts it as a blank.
