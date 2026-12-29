# Copy a table from a database

Copy a table from PostgreSQL, TimescaleDB, ClickHouse, Oracle, InfluxDB 3 or a folder with Delta Lake tables into a project. The app only reads. Where the database knows a session that can't write, it asks for one.

Some need one more part. Name several at once, such as `"ithax-ml[postgres,oracle]"`:

| Database | Install |
| --- | --- |
| PostgreSQL, TimescaleDB | `uv tool install "ithax-ml[postgres]"` |
| Oracle | `uv tool install "ithax-ml[oracle]"` |
| Delta Lake | `uv tool install "ithax-ml[delta]"` |
| ClickHouse, InfluxDB 3 | nothing; `"ithax-ml[databases]"` keeps passwords in the password store of your system |

## Connect

1. Open **Add data…**, then **A database**.
2. Fill in the form. **Paste a connection address** does it from an address such as `postgresql://reader@db.example.org:5432/shop`.
3. Press **Test**. It says how many tables the account can read, and whether it could change any.

If somebody else owns the database, **Copy a message that asks for them** asks for an account that may only read.

A connection belongs to this computer and works in all projects.

## Choose the rows and columns

Tick columns, then take all rows, a period, or those that fit conditions. The database picks them, so only these travel.

- Columns that look personal, such as `email`, aren't ticked at first. Anyone at this computer can read a copy.
- More than 10 million rows or 2 GB is a question first.

```
ithax-ml connect add shop --kind postgresql --address db.example.org --database shop --user reader
ithax-ml connect tables shop --find order
ithax-ml add shop:public.orders --columns id,day,amount --since "day=24 months"
```

```python
p.add("shop:public.orders", "orders", columns=["id", "day", "amount"])
```

## Oracle

```
ithax-ml connect add plant --kind oracle --address ora.example.org --database sales --user reader
```

- The server must be version 12.1 or later and offer TLS (TCPS, often on port 2484). The app doesn't speak Oracle's own network encryption.
- Under **Service name** goes the name that the owner of the database gives you.
- Oracle can't tell an empty text from a blank, so both arrive as blanks.

## InfluxDB 3

```
ithax-ml connect add meters --kind influxdb --address influx.example.org --database plant
ithax-ml add meters:iox.power --since "time=30 days"
```

- It asks for a token in place of user and password. InfluxDB 3 Core has only tokens that may do everything, and the app warns about it.
- A copy needs a period or a condition on the time, because the server doesn't say how much there is.
- Versions 1 and 2 are not supported.

## Delta Lake

A connection is a folder on this computer or a network drive, with one table or several.

```
ithax-ml connect add lake --folder /data/lake
ithax-ml connect columns lake:main.trips
ithax-ml add lake:main.trips --version 12
```

- In the browser, the folder has to lie in one that the app may read: `ithax-ml ui my-projects --root /data/lake`.
- **Version** gives the table as it was then, and the copy stays at it. Without one, each update takes the newest.
- Tables in a cloud store can't be read directly. On Windows it needs an Intel or AMD processor.

## Get the rows of now

On the table's step **Database**, ask again. Columns, conditions and fixes stay, and "the last 24 months" counts from today. If something is wrong with the new rows, the table stays as it was.

```
ithax-ml refresh orders
```

```python
p.update("orders")
```

To update a finished table and all behind it, make a [pipeline](pipelines.md).

## Passwords

A password never stands in a project, a report, an export or a command. For a connection named *my shop*, the app looks here, in this order:

1. The file named in the variable `ITHAX_ML_PASSWORD_FILE_MY_SHOP`, or a Docker secret named `ithax_ml_password_my_shop`.
2. The variable `ITHAX_ML_PASSWORD_MY_SHOP`.
3. What you typed since the app started.
4. The password store of Windows, macOS or your Linux desktop.

A password goes only to the server and user it was meant for. If you change the address, port, user or encryption, the app asks for it again. Without the app, type it here:

```
ithax-ml connect password "my shop"
```

## Good to know

- **Types.** Numbers, dates and yes/no keep their type. A text stays a text, also `1.10`: change its type if you want to calculate with it.
- **Blanks.** Texts such as `N/A` or `NULL` count as blanks, as in files. A note says how many.
- **Times** with an offset are exact moments. Days are counted in UTC until you choose the [time zone](types.md#time-zones), unless the database names it, as ClickHouse can. A PostgreSQL interval with months or years stays text, because months differ in length.
- **Encryption** is on, and the server must prove who it is. If its certificate comes from its owner, choose that file under **Encryption**. It can be off only for a server on this computer.
- **AI assistants** can read the names and explanations of tables and columns, but no rows. [What it sees in a database](../assistants.md#what-it-sees-in-a-database).
- **A project from somebody else** may name a connection that you have too. The app asks once before it reads anything for it.
