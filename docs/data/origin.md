# Where a column comes from

Click a column on the Data page. Under its values stands where it comes from, such as "average of lab in visits with the same patient, by visited, up to admitted, not on the day itself. From visits.csv, after 'make blank in lab: 999'". Below it are the columns that were made from it, in all tables, and the runs and live models that use it.

```
ithax-ml origin ready              # one sentence for each column
ithax-ml origin ready average_lab  # with every step, and what uses it
p.origin("ready", "average_lab")
```

- **The target.** A column that was made from the target is marked, also if that happened in another table or many steps ago. "Set test rows aside" names it too. Earlier values of the target that were known by then are told apart, because they are fair to use.
- **Where the trail ends.** A typed query and a Python function can do anything with a column. There the app says that it cannot follow, and does not guess.
- **Reports, models and exports** take the sentences along. The model card and `/v1/schema` say how each input was made before it was in the table, so whoever sends new rows can do the same.
