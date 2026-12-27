# Find your way around

Every task below works from the command line, from Python, or both. Most also work in the browser: `ithax-ml ui folder`. Many examples use a [list of the passengers of the Titanic](https://raw.githubusercontent.com/datasciencedojo/datasets/master/titanic.csv).

Three ideas apply everywhere:

- **A project is a folder.** `project.toml` holds your decisions. Imported data and runs never change after they are made.
- **Your file is copied.** The original can move or change without breaking the project.
- **Test rows stay out of sight.** After `split`, profiles, charts and tests use only the development rows. Each result says which rows it used. This also holds for a copy of the table, for the same file added again, and after you split another table. In a joined table, a saved query and a newer version of the file, the app finds the test rows by their values and leaves them out there too. For a newer file it says how many it found: "190 of its 200 test rows were found and are locked. Rows with changed values are not recognised." If a table was made from the same file and its values were changed so much that the rows cannot be told apart, its target column is hidden until you make the table again. If a query from before the split gave the target another name or calculated with it, and the rows cannot be found, Explore waits: the overview, charts, tests, groups and what stands out ask you once, "May it be explored with test rows?" (`--even-so` on the command line, `p.may_explore(table)` in Python). AI assistants are refused until then. Your answer counts for all of Explore, and a note stays beside every result. You can still save the table as a file, which says the same. Best make the table again. When you set test rows aside in two tables that share rows, each leaves out those of the other on Explore too. Totals and averages that were made before the split can still include test rows, and the result says so.

| Page | What you do there |
| --- | --- |
| Data | Import, query with SQL, clean up, set types and uses, set test rows aside |
| Explore | Summaries, charts, statistical tests, why a number changed, groups of similar rows, unusual rows |
| Model | Train, compare, score the test rows once, register, export |
| Deploy | Predict, check drift, watch a model in use, promote, roll back, copy commands |
| Report | Collect findings and save them as one HTML file |

## Which table is which

The menu lists the tables of the project. The table that the page is about is highlighted, on Data, Explore and Model. Below a name stands what uses the table: "Explore" opens it, "model" and "test rows" mean that new models learn from it, and "live model" that a model in use has learned from it. Press these words for the details and links. A table made from another one stands below it, and "from" names the source where the place in the list does not show it. While a job works on a table, a word such as "Training" takes the place of its number of rows. With 15 tables or more, a field above the list searches their names.

## Room for what you look at

Drag the edge of the menu, of the settings, or of the side panes of the network builder to make them wider or narrower. Large tables, diagrams, charts and the query have a short bar at their lower edge: drag it to make them higher or lower. With the Tab key on an edge, the arrow keys do the same. A double click, or Enter, brings back the usual size, and this browser remembers yours. "Full screen" gives the whole screen to one table, diagram, chart or network, with the sentence about a chart, and Escape leads back.

## What stays and what is saved

Changes in the list of columns are saved with "Save" or Ctrl+S. Until then they stay while you visit other pages, and Data has a dot in the menu. A form for a new model, a chart, a query or a combination of tables also stays as you left it until you reload the page. The browser asks before you close or reload the tab if changes, a query you have not run, a combination you have begun or a comment you are typing would be lost. Every query you run is listed under "Saved and recent". Escape closes a dialog, and going back leaves its page; if you filled something in, do it twice.

## The log

The log is on the page "Project settings and log". It says when a table was added, cleaned, combined or removed, when the purpose changed, and when a model was trained, used or tested on the locked rows. Cleaning steps are listed by their kind and the names of their columns, with the rows before and after. The log names columns, never values from your data.

## If the app stops

If the app stops, a message at the top of every page says so. Work goes on when the app answers again. After a restart, open the new address that the app shows when it starts. It holds a private key. Your browser remembers the key, so links also work in other tabs, and it only goes to the app on your own computer.
