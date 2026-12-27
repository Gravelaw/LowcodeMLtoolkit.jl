# Query with SQL

Ask questions of your tables in SQL, with DuckDB inside the app. There is no database to set up.

## Ask in SQL

Every table of the project can be queried by its name, with [DuckDB's SQL](https://duckdb.org/docs/stable/sql/introduction). Put names with spaces in double quotes.

```python
p.query("SELECT Sex, avg(Fare) AS fare FROM passengers GROUP BY Sex")  # a polars table
p.save_query("SELECT * FROM passengers WHERE Age < 18", "children")  # a new table in the project
```

In the browser, open Data and then "Query with SQL". You do not have to know SQL:

- **Choose** on the left: the tables, what to show, which rows, and their order. The page writes the query and shows its rows as you go. A second table is linked by the columns that fit best, and the page says how many rows find a match.
- **Type** on the right. The choices follow what you type. If they cannot show it, such as a query inside a query, they say so and leave your text alone. Ctrl+Enter runs it, Ctrl+Space suggests names.
- **Tables and columns** lists all names. A click puts a name where it belongs, with its comma, and links its table if needed.
- **Examples…** has questions about your own table to start from. **Save query…** keeps a query under a name, and "Saved and recent…" also has the last 20 you ran.
- A short result with a name and a number per line is drawn as a chart too. "Keep all rows as a table" makes a table to chart, test and train on.

- A query sees the types you chose and the table steps. After a split it does not see the test rows.
- It can only read tables of the project. It cannot open files or change anything.
- A saved table remembers its query. When a table it was made from changes, the workbench says so. Save the query again under the same name to update it: types, uses and steps stay.
