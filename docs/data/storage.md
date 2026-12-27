# Storage and disk space

How a project keeps its tables, and how to delete what nobody needs.

## How tables are stored

A project keeps the rows of its tables and splits as DuckDB or as Parquet files. New projects use DuckDB files, and projects from before keep their Parquet files until you change that. Every number, model and query is the same in both. Programs that use DuckDB 1.4 or newer can open the DuckDB files, and most data tools can open Parquet. Reading and training take about as long in both. Writing a large table takes longer as a DuckDB file: with 5 million rows and 50 columns, an import took 3 seconds in both, the first query after it 8 seconds instead of 4, and a split 17 instead of 8. Which one takes less room depends on the data. The choice is under "Project settings and log", "Stored tables", and there you can also save all tables as files.

Imported files stay as they were given, also Parquet files in a project with DuckDB files. The app never writes to them. What it reads, splits and makes from them is stored in the form of the project. Before it works out the rows of an imported Parquet file again, it compares the checksum with the one from the import. If somebody changed the file, the app says so, and importing the same file again repairs it. The size of a table, under "Where?" on the Data page, and "Free up disk space" count the imported file and what was made from it.

```python
p.storage("duckdb", convert=True)  # or "parquet"; without convert, only for what is stored from now on
p.save_tables("parquet")  # one file for each table, in a new folder of the exports; "csv" and "duckdb" too
```

On the command line: `ithax-ml storage duckdb --convert` and `ithax-ml save-all --kind parquet`. Converting leaves imported files out. It goes one file at a time and checks every value before the old file goes. It needs free space for a second copy of the largest file. You can stop it at any time and go on later. It names every file that could not be converted, and then ends with code 1. A table that a DuckDB file cannot hold exactly, such as one with whole numbers of 128 bits, stays a Parquet file. A project that has used DuckDB files can never again be opened by versions of the app from before this choice, also after going back to Parquet.

A project folder can come from somebody else. A DuckDB file in it that holds anything but the rows that the app wrote, such as a view, is refused, because a view could read other files of yours. So is one with a file beside it whose name ends in `.wal`: another program left changes there. A DuckDB file of another program can be added once that program is closed.

## Free up disk space

A project keeps its own copy of every file you add. It also keeps a typed copy for each change of types or steps, and the rows of each split. To remove a table, point at it in the menu and press the bin beside its name, or use "Details…" on the Data page. You see what used it before you confirm. Removing a table keeps its files, because runs may need them. *Disk space* in the menu lists what no table uses any more.

```python
p.disk_space()["items"]  # size, and what would be lost
p.free_space(["copies"])  # by id
```

- *Safe to delete* are copies that can be made again. *Think before you delete* are imports, and rows that runs still need. Your own original file is never touched.
- A run whose rows are deleted keeps its scores and can still predict. Registered models keep working.
- To bring the rows back, import the same file and set the same test rows aside.
- On the command line: `ithax-ml space`, then `ithax-ml space --safe` or `--delete ID`.
