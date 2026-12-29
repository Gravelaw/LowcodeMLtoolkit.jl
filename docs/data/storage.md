# Storage and disk space

## Free up disk space

A project keeps a copy of every file you add, and of the rows each change and split made. **Disk space** in the menu lists what no table uses any more.

```
ithax-ml space
ithax-ml space --safe
```

- **Safe to delete**: copies that can be made again.
- **Think before you delete**: imports, and rows that runs still need. Such a run keeps its scores and can still predict.

Your original file is never touched. To bring rows back, import the same file and set the same test rows aside.

To remove a table, press the bin beside its name in the menu. You see what uses it before you confirm.

## Delete a project

Open **Project settings and log**, then **Delete this project**. Or:

```
ithax-ml delete -p titanic
```

You first see its size, what goes and what still uses it, such as a live model or a daily update. The command asks you to type the project's name. **This can't be undone.** To keep a copy, copy the folder first.

- **Goes**: tables, charts, runs, models, the report, the test rows set aside and the log. The exports folder goes too, unless you tick **Keep the exports folder** (`--keep-exports`).
- **Stays**: your original files, what you saved for all projects, connections to databases, and every file you put into the project's folder yourself, such as `steps.py`. Only a file inside the folder of a single table or run, such as `data/3f…/`, goes with it.

Cancel running work first. A service or stream that uses one of its models has to be stopped, too. If the computer starts it by itself, the app shows the commands that take that away, because it needs an administrator. An AI assistant has no tool to delete a project.

## DuckDB or Parquet

New projects store their tables as DuckDB files, older ones as Parquet. Results are the same. Parquet is quicker to write for tables with millions of rows; DuckDB files open in any program with DuckDB 1.4 or newer.

Change it under **Project settings and log**, **Stored tables**, or:

```
ithax-ml storage duckdb --convert
ithax-ml save-all --kind parquet     # every table as a file of its own, in exports
```

Converting checks every value before the old file goes, and can be stopped and continued. Afterwards, versions of the app from before this choice can't open the project, even if you go back to Parquet.

Imported files stay as you gave them. If somebody changes one, the app notices and says so.
