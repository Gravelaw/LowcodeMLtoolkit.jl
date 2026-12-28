# Keep work for your other projects

What you set up once can be used in every project on this computer. Press **Saved…**, then **Save…**:

| What | Where the button is |
| --- | --- |
| Fixes and new columns | on **Clean this table** |
| A preparation | under **Preparation** |
| Values to try in a search | under **Where to look** |
| Blocks of a network | in the network builder |
| A report | on Report, under **More**, **Patterns for all projects…** ([how](../explore/report.md#the-same-report-in-another-project)) |

Rows and learned numbers are never saved. Values that you typed into a fix are, so you see them first.

```
ithax-ml saved fixes bills orders                                 # save the fixes of the table orders
ithax-ml saved use bills invoices --column "amount=Amount due" --try
ithax-ml saved preparation customers orders
ithax-ml train lightgbm --prep-from customers
ithax-ml saved list
```

- If a column has another name in the new table, the app suggests the most similar one, and you choose.
- Saving under the same name makes a new version. `customers@3` uses version 3.
- A project keeps its own copy, so nothing changes in it when you change or delete the saved one.

For another computer: `ithax-ml saved file fixes bills bills.json`, and there `ithax-ml saved add bills.json`.
