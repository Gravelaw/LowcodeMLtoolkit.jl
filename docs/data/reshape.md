# Turn columns into rows, and back (pivot)

A file with `visit_1` to `visit_40` can't be charted or tested by visit. On **Combine tables**, choose **Turn columns into rows, or back**.

1. Choose the table. Numbered columns are found and listed together.
2. Tick those that belong in rows, and name the number, such as `visit`.
3. Compare the rows before and after, and save.

The column that names the person is used as a group, so [test rows](../model/test-rows.md) never divide a person.

**Make one column per value** is the way back. Choose the column that gives the names, what fills the new columns, and what one row is about. If several values fall into one place, choose the first, average, total, lowest or highest.

```
ithax-ml reshape study weight pain --counter visit --save visits
ithax-ml reshape visits --names visit --values weight,pain --row patient_id --save study_again
```

```python
p.reshape("study")  # lists the numbered columns
p.reshape("study", save="visits", families=["weight", "pain"], counter="visit")
```

For columns with other names, list them in order: `families={"weight": ["first_kg", "last_kg"]}`, or `weight=first_kg,last_kg` on the command line.

## Lists

A Parquet or JSON file can hold lists and fields inside fields. At import, a field inside a field becomes a column such as `address.city`, and a list becomes text such as `["a", "b"]`.

**Make one row per entry of a list** gives each entry a row and says which place it had. A row with an empty list stays, with a blank. If each list is short, **Split a column…** on **Clean this table** gives each entry a column instead, up to 20, and new files get the same columns.

```
ithax-ml reshape orders --entries tags --counter place --save items
```

```python
p.reshape("orders", save="items", way="entries", names="tags", counter="place")
```

## Swap rows and columns

Each row becomes a column and each column a row, up to 1,000 rows. Choose the column that names the new columns; it has to be different in every row. A table with test rows set aside is not swapped.

```
ithax-ml reshape results --swap measure --save turned
```

```python
p.reshape("results", save="turned", way="swap", names="measure")
```
