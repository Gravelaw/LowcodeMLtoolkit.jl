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
