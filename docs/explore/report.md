# Reports

Collect results on one page and save it as a file for others.

## The report

"Add to report" keeps a result with its notes and cautions, and a zoomed chart with its range. Under each result you can read which table and file it came from, how many rows that table had and which cleaning steps it had been through. When a table gets a new file later, "Data and tests" at the end lists the earlier one too, with the results that came from it. Folded tables and code are printed in full. If the table has changed since, a line says so. The title, the summary and your comments are saved when you leave the box. "Up" and "Down" change the order, and "Remove" can be undone. If someone changed the same words in another window, you are told and nothing is lost. "Save as HTML" makes one file that opens in any browser without the internet, and prints to PDF.

The same file comes from the command line and from Python:

```
ithax-ml report                                   # what is in it
ithax-ml report --order 2,1,3 --out march.html
```

```python
p.add_to_report("Income by left", "compare_groups", table="people", value="income", group="left")
p.report("march.html", title="March", summary="People who left earn less.")
```

## What this file holds

Before a report or a dashboard is saved, a window says what it gives away: "age against income: 600 single rows with 2 values each" or "By branch: 1 group with fewer than 5 rows (island: 3)". Beside each is one choice. If you change nothing, the values of single rows and the numbers of small groups are left out, together with those of other groups from which they could be worked out. A picture of single rows keeps its marks, so their place can still be read roughly. A picture of small groups is left out. Under "More choices" you set the smallest group (5, from 3 to 20) and can leave out the text of cleaning steps and SQL. Where a column of the table has the use Group, people are counted, not rows. The choices stay with the project, and the file states them at its end. Your own title, summary and comments are not checked, so nobody can call a file anonymous because of this list.

```
ithax-ml report --out march.html --single-rows hide --small-groups hide
```

The file is refused as long as a result has no choice, so a report that is made every night never gives away something new unseen. In Python: `p.report("march.html", single_rows="hide", small_groups="hide", smallest=5, steps="keep", sql="keep")`. An assistant is told what a file holds, and only you can choose.

## Figures, tables and numbers

Every picture and table of a report has a number and a caption. "Change" beside a caption puts your own sentence there, and "Use the program's caption" takes it back. For people who cannot see a picture, its description names the kind, the columns, the number of rows and the sentence about it. "Numbers in the file" is "Plain" or "As in a paper". A paper gets "12 of 48 (25%)", "mean (SD)", ranges in one column, and p-values with two digits, from "P < 0.001". Below 20 rows, both show the count beside a percentage. The command is `ithax-ml report --style paper`, and in Python `p.report(style="paper")`.

## Your own words

"Add…" between two results adds a heading or a text. A text knows `**bold**`, lists and links; anything else stays as you typed it. "Insert number" takes in a number of a result, such as an average or a p-value. It then follows its result, so it cannot become wrong unseen. If you remove the result, the text says "number removed". A text without inserted numbers, a comment and the summary get the line "Written before the last update" when results changed after them. "Still right" takes it away.

## New numbers

A result whose table has changed offers "Update". It is worked out again, and the new one appears beside the old: "Average income west: 41,200, was 38,900. Same within chance." Then press "Take the new one" or "Keep the old one". Nothing changes before that. "Same within chance" compares the two ranges, and is left out where a result has none. A run is trained again on the present rows, once test rows are set aside for them. A forecast is trained again too, once its last periods are set aside. A picture that its own page made has no update; the result says why. Each repeated test counts in the list of tests. "Show the numbers from before an update" puts the old ones into the file.

```
ithax-ml report text "People who leave earn {1: estimate} less." --after 1
ithax-ml report numbers            # the names that a text can take in
ithax-ml report update             # work out again what has changed
ithax-ml report take               # or: keep
```

```python
r = p.report()
r.heading("Who leaves")
r.text("People who leave earn {1: estimate} less.")
r.update()
r.take()
```

## How this was done

How this was done stands at the end of the report: where the data came from, what was changed, blanks, rows set aside, tests, models and versions. Every sentence comes from a record of the project. What nobody recorded, such as how the rows were collected, stands there as a gap until you fill it in. "Change" sets the length, short or for a paper, and leaves parts out. Cautions and the number of tests always stay. In Python: `p.report().methods("paper", answers={"collected": "By phone"})`.

## For Word

"More", "Copy for Word" on a result copies its sentence, picture and tables together. The tables have horizontal lines only.

## Saved files

Each file that you save stays in the project, as it was, also when its tables are gone. "More", "Saved files" at the top of the page lists them. If an earlier file showed a group that the next one would hide, you are told.

## Several reports

"More", "Copy this report" makes another one with the same results, for other readers. An update then shows in both; texts, order and choices are its own. "New empty report" begins one without results. A choice at the top changes between them.

## A folder to repeat it

"More", "Folder to repeat it" makes a folder for a colleague: the report, the code of every result, the versions of all packages and the checksums of your files, without the data. Whoever has the same files gets every number again, and a different file is refused by its name:

```
ithax-ml report pack for-anna
ithax-ml repeat for-anna --files folder-with-the-files
```

Code of your own in the folder only runs after you have allowed it.

## The whole result of a run

Under the sentence that says what a run is worth, "Add to report…" takes everything along: that sentence, the cautions, how it was tested, its scores beside the simple guess, the other runs, the columns it relies on and those that new rows need. Untick what you leave out; the cautions always stay. A run that is no better than a simple guess says so first. The test rows are not opened for it.

```
ithax-ml summary 3                 # read it here
ithax-ml summary 3 --add           # and put it in the report
```

In Python this is `p.summary(3, add=True)`.

## Cautions

Cautions have three levels: "Do not use yet", "Read with care" and "Good to know". The three that weigh most are in sight, and the others are folded.

A result that was added from the command line or Python shows its numbers. Its picture is drawn when somebody opens the Report page.
