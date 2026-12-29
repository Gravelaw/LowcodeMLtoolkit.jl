# Types of columns

A type says how a column is kept, such as whole number or date. The app works it out from all values, and you can change it.

## See and change a type

You see the types before a file is added, and later on **Data**. Each has its name in Polars, such as `Int64`.

How the file writes a value is a question of its own. Choose **Date**, and the app takes the way of writing that fits all values, such as 31/12/2024. If two ways fit, as with 01/02/2024, you choose under **Written as**.

```
ithax-ml types trips paid=decimal_2 left=time seen=datetime:Europe/Berlin
```

| Type | Names in Python and commands |
| --- | --- |
| Whole and decimal number | `integer`, `number`; with signs `amount` for $1,200.50 and `amount_comma` for € 1.200,50 |
| Exact decimal | `decimal_2`, `amount_2`, `amount_comma_2`, with 1 to 9 places |
| True or false | `boolean` |
| Date | `date`, `date_dmy` for 31/12/2024, `date_mdy` for 12/31/2024 |
| Date and time | `datetime`, or `datetime:Europe/Berlin` with a time zone |
| Time of day | `time` |
| Length of time | `duration_s`, `duration_min`, `duration_h`, `duration_days` |
| Label and text | `category`, `text` |
| Sizes for other programs | `int8`, `int16`, `int32`, `uint8`, `uint16`, `uint32`, `float32` |

An older version of the app can't open a project with exact decimals, time zones, times, lengths or sizes.

## A date and a time in two columns

A file often has 01/03/2024 in one column and 16:55 in the next. A [forecast](../model/forecasting.md) by the hour needs them as one. Tick **Also make one column** when you add the file, or press **Make one column of both** when you choose the date of the forecast. In Python, it is a [step](clean.md#in-python):

```python
p.steps(
    "trips",
    [{"op": "derive", "name": "moment", "formula": "with_time(day, left)"}],
)
```

The app reads 16:55, 16:55:52 and 4:55 PM as times of day. If 12:30 says how long something took, choose a length of time instead. Charts, models, formulas and the limits of a rule use hours since midnight, so `left > 22` works. When you replace, correct or fill a value, write 16:55.

## Time zones

A time such as `2024-07-01T22:30:00Z` is an exact moment, but it names no place. The app counts days in UTC until you press **Choose the time zone**. In Europe/Berlin, this one belongs to 2 July.

- A Parquet file that names its zone keeps it.
- Times without an offset are taken as what the clocks in the zone showed.
- A time that was left out in spring doesn't fit. One that came twice in autumn counts as the first, and a note says so.
- When times with and without a zone meet, the app asks in which zone the others are. In SQL, write `timezone('Europe/Berlin', seen)`.
- In a forecast by the hour, the hour that comes twice is averaged, and the missing one stays blank.

## Money

A usual decimal number keeps about 15 digits, and ten times 0.10 is 0.9999999999999999 in it. So in a new table, a column with a currency sign becomes an exact decimal, and sums are right to the cent.

- A value with more places than the type is never cut off. It counts as one that doesn't fit.
- Tables, SQL and files keep the exact values. Models, tests and charts read usual numbers.
- A step that can't stay exact, such as filling blanks with an average, makes a usual decimal number. The list of changes says so.
- Excel keeps 15 digits, so longer decimals are written there as text.

## Rows in Python

```python
p.frame("trips")  # to calculate with: numbers, times as hours
p.frame("trips", exact=True)  # Decimal, Time, and moments with their zone
```

## Types beside a CSV file

A CSV file holds only text. So a table saved as `trips.csv` gets a small file `trips.csv.types.json` with its types and the meaning of its values. Choose or drop both files to get them back. A type is taken over only if every value fits. Models follow a meaning from such a file once you have opened the column and saved it.
