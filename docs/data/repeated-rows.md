# Repeated rows and the same person twice

Do both before you [set test rows aside](../model/test-rows.md). A row could otherwise take a value from a locked test row, and pairs with a locked row can't be shown.

## Remove repeated rows

On **Clean this table**, choose **Remove repeated rows…** and tick the columns that say when two rows are the same, such as the patient number. Then choose which row stays:

| `keep` | Stays |
| --- | --- |
| `first`, `last` | by the order in the table |
| `highest`, `lowest` | by the column in `by`; a blank comes last |
| `none` | no row that is there more than once |

Before you save, the page says how many rows go, where the choice is a tie, and whether the rows differ in what you want to predict.

The row that stays can take values from the others: `filled` fills only a blank; `highest`, `lowest`, `average` and `total` use all of them.

```python
p.steps(
    "visits",
    [
        {
            "op": "dedupe",
            "columns": ["patient"],
            "keep": "highest",
            "by": "visited_on",
            "take": {"phone": "filled", "weight": "average"},
        }
    ],
)
```

## Find nearly the same records

**Find nearly the same records…** looks for the same person or thing with a typing error, a new address or a blank. Pairs stand side by side, the most alike first. Answer **Same**, **Different** or **Not sure**. No row is merged or removed by that.

- Twins and other relatives are the usual mistake. Look at the first name and the date of birth.
- **Columns** says what is compared, and as a name, date, code or number. `Berg, Anna` is the same name as `Anna Berg`.
- Only rows with the same value in a column under **Which rows are compared** become pairs, at most 5 million.

Your answers are kept as pairs of IDs, so they also hold for next month's file. They make the column `same_record`, which becomes the group: no person is then both in the rows to learn from and in the test rows. **Merge the same rows…** opens **Remove repeated rows…** with this column. **See or take back answers…** undoes an answer.

A row without an ID, or with one that other rows have too, never joins a group.

```
ithax-ml near people --compare name=name born=date --together born
ithax-ml near people --id code --answers answers.csv
```

Each line of `answers.csv` has two IDs and `same`, `different` or `unsure`.

```python
found = p.near_records("people", {"name": "name", "born": "date"}, together=["born"])
p.same_records("people", "code", same=[["P7", "P31"]], different=[["P8", "P12"]])
```

AI assistants get only the number of pairs. Whether two people are one is for a person to say.
