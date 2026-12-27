# Keep work for your other projects

What you set up once can be used in every project on this computer. Four kinds of things can be kept, each behind a button "Saved…":

| What | Where the button is | What is kept |
| --- | --- | --- |
| Fixes and new columns | On the Clean page, beside "Choose a fix" | The steps, and which kind of column each one needs |
| A preparation | Under Preparation, beside Automatic and Basic | All settings, also those for single columns |
| Values to try | Under "Where to look", when you search for good settings | The model, the values, the limits, and the settings that stay |
| Blocks of a network | On the page of the networks | The blocks and their settings |

## Save one

Press "Saved…", then "Save…", and give it a name. Rows and learned numbers are never saved. Values that you typed into a fix do go along, such as a label you replaced, so they are shown first. Fixes with Python of your own cannot be saved.

## Use fixes in another table

When a column has another name there, the most similar one of the right kind is suggested, and you choose. Five finished rows show what comes out before anything is saved.

## Versions

Saving under a name that is there makes the next version. A version never changes, and its number is never used again. A project keeps its own copy of what it uses, so it works the same after you delete a saved thing. When a newer version is there, the page says so and changes nothing by itself.

## Compare preparations

Under "Try other preparations too", tick saved ones. Each is tried whole, on the same folds. This works beside fixed settings, not in a search.

## On another computer

"Save as a file" writes one version to a small file, and "Add from a file…" reads it there.

```
ithax-ml saved fixes bills orders --only 1,3      # fixes 1 and 3 of the table orders
ithax-ml saved use bills invoices --column "amount=Amount due" --try
ithax-ml saved preparation customers orders
ithax-ml train lightgbm --prep-from customers@3   # version 3; without @3 the newest
ithax-ml saved search wide 0004                   # the values that run 0004 tried
ithax-ml train lightgbm --search-from wide
ithax-ml saved list
ithax-ml saved file fixes bills bills.json        # and there: ithax-ml saved add bills.json
```

```python
p.save_for_all("fixes", "bills", table="orders")
q.use_fixes("invoices", "bills", {"amount": "Amount due"})
q.train("lightgbm", prep="customers@3", search="wide")
q.train("lightgbm", grid={"prep": ["auto", "customers", "careful"]})
```

They are in the folder `.ithax-ml` of your home folder, or in the one that `ITHAX_ML_HOME` names. An AI assistant can save and use them too, and asks you before it deletes one.
