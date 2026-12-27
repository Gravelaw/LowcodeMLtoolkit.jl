# Where a column comes from

Click a column on **Data**. Below its values stands how it was made, such as "average of lab in visits with the same patient, by visited, up to admitted". Then follow the columns made from it, and the runs and live models that use it.

```
ithax-ml origin ready              # one sentence for each column
ithax-ml origin ready average_lab  # every step, and what uses it
```

- A column made from the **target** is marked, even if that happened many steps ago. Earlier values of the target are fair to use, and are told apart.
- Through a typed query or a Python function, the app can't follow, and says so.
- Reports, model cards and exports take these sentences along.
