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

Headings say what the numbers are in where that is known: "mean of income (€)". That is so for amounts that had one sign in their file and for a column made with `in_unit(weight, "kg")`. SQL, combined tables and other formulas lose the unit, so put it into the name there.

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

## The same report in another project

**More**, **Patterns for all projects…** saves the title, headings, texts and questions of the open report, without a number, a picture or a row. In another project, the same menu makes a new report from it. You say which table takes the place of which, and every question is asked anew.

```
ithax-ml saved report monthly                          # the open report as a pattern
ithax-ml report from monthly --table people=customers  # in another project
```

```python
p.save_for_all("report", "monthly")
q.report().from_saved("monthly", {"people": "customers"})
```

- Titles and texts can name people or places. You see all of them before you save. Those with a number or a label of a table stay here unless you tick them, or add `--with-texts` in the terminal.
- Values that you typed into a filter always go along with their question.
- A number that you typed into a text becomes "…".
- A result of a run can't be asked again, so it is left out, and the page says which.
- SQL goes along only if it reads one table, and works only where that table has the same name.
