# Reports

Press **Add to report** under any result. The page **Report** collects them, and **Save as HTML**, then **Save the file**, makes one file that opens in any browser without the internet and prints to PDF.

```
ithax-ml report                                   # what is in it
ithax-ml report --order 2,1,3 --out march.html
```

Each result says which table and file it came from, how many rows there were, and how they were cleaned. At the end, **How this was done** describes the work from the project's records, with a gap for what nobody recorded, such as how the rows were collected.

## Add your own words

**Add…** between two results adds a heading or a text, with `**bold**`, lists and links. **Insert number** takes in a number of a result, which then stays right when the result changes.

```python
r = p.report()
r.heading("Who leaves")
r.text("People who leave earn {1: estimate} less.")
```

For a paper, choose **As in a paper** under **Numbers in the file**: "12 of 48 (25%)", "mean (SD)", "P < 0.001". On the command line: `--style paper`.

## When the data changes

A result whose table changed offers **Update**. The new number appears beside the old one: "41,200, was 38,900. Same within chance." You choose which one stays.

```
ithax-ml report update
ithax-ml report take        # or: keep
```

## What the file gives away

Before saving, the app lists single rows and small groups that the file would show. Unless you change it, both are left out. Under **More choices** you set the smallest group (5 by default).

```
ithax-ml report --out march.html --single-rows hide --small-groups hide
```

Your own texts aren't checked, so read them before you send the file.

## More

| You want | Choose under **More** |
| --- | --- |
| A result in Word | **Copy for Word** on the result |
| Earlier files | **Saved files** |
| The same results for other readers | **Copy this report** |
| A colleague to repeat every number | **Folder to repeat it** |

The folder holds the report, the code and the checksums of your files, but not the data. Whoever has the same files can check every number:

```
ithax-ml report pack for-anna
ithax-ml repeat for-anna --files folder-with-the-files
```

To put the whole result of a model into the report: `ithax-ml summary 3 --add`.
