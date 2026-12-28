# Query with SQL

Every table of the project can be queried by its name, with [DuckDB's SQL](https://duckdb.org/docs/stable/sql/introduction). There is no database to set up. To bring in a table of a database server, [copy it first](databases.md). Put names with spaces in double quotes.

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
- It only reads tables of the project. It can't open files or change anything.
- A saved table remembers its query. When a source changes, the app says so; save the query again under the same name to update it.
- Results larger than memory are worked out on disk.
