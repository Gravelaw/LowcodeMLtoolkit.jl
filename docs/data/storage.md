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

To remove a table, press the bin beside its name in the menu. You see what uses it before you confirm. Or:

```
ithax-ml tables
ithax-ml tables --remove customers
```

The first lists your tables. If something uses the one you take out, the second names it and asks; a script needs `--accept-losses`. Its files stay until you free up the space.

## Rename a project

Press the project's name at the top left, then **Rename this project…**. Or:

```
ithax-ml rename "shop 2025" -p shop
```

The folder gets the new name too, and everything in it stays. If something outside the project uses the old name, such as a live model or a daily update, you see it first; the command then needs `--accept-losses`. A daily update ends, and you get the command that makes it again; add `--on-alert` if it had one.

Cancel running work first, and close Ithax-ML or an assistant that was started in the project's own folder. If you already renamed the folder by hand, run the command with that same name, and the project follows.

## Delete a project

Press the project's name at the top left, then **Project settings and log**, then **Delete this project**. Or:

```
ithax-ml delete -p titanic
```

You first see its size, what goes and what still uses it, such as a live model or a daily update. The command asks you to type the project's name. **This can't be undone.** To keep a copy, copy the folder first.

- **Goes**: tables, charts, runs, models, the report, the test rows set aside and the log. The exports folder goes too, unless you tick **Keep the exports folder** (`--keep-exports`).
- **Stays**: your original files, what you saved for all projects, connections to databases, and every file you put into the project's folder yourself, such as `steps.py`.

Cancel running work first. A service or stream that uses one of its models has to be stopped, too. If the computer starts it by itself, the app shows the commands that take that away, because it needs an administrator.

## DuckDB or Parquet

New projects store their tables as DuckDB files, older ones as Parquet. Results are the same. Parquet is quicker to write for tables with millions of rows; DuckDB files open in any program with DuckDB 1.4 or newer.

Change it under **Project settings and log**, **Stored tables**, or:

```
ithax-ml storage duckdb --convert
ithax-ml save-all --kind parquet     # every table as a file of its own, in exports
```

Converting checks every value before the old file goes, and can be stopped and continued. Afterwards, versions of the app from before this choice can't open the project, even if you go back to Parquet.

Imported files stay as you gave them. If somebody changes one, the app notices and says so.
