# Watch a model in use

Notice when new rows differ from the training rows, or when answers get worse.

## Keep a record

Add `--watch` to `serve`, `stream` or `score`. **Deploy**, **Watch** then shows how the model does over time.

```
ithax-ml serve --model titanic@production --watch
ithax-ml live --model titanic@production --outcomes what_happened.csv
```

| You see | It needs |
| --- | --- |
| **Drift**: do new rows and answers differ from training? | 1,000 rows in a day, week or month |
| **Accuracy**: is it as good as in validation? | 30 outcomes in a period |
| **Ranges**: do as many values lie inside as promised? | outcomes |

If rows have [categories without training rows](../data/columns.md#categories-that-no-row-has), the page counts them. From 20 with a known outcome, it suggests to train again.

A period is only called worse when chance does not explain it, in the period or in validation. One clearly worse period is a warning, two in a row are an alert. The record holds counts, answers and outcomes, not the values of new rows.

Ids are kept as checksums that need a secret, `live-secrets.json` in the project folder. Don't send it along with a record, and don't lose it: later outcomes find their rows with it. A packaged model that writes to its own folder (`--watch use/`) has `use.secret.json` beside it. Copy both before you bring the record in with `--collect use/`.

## How long it is kept

Always, unless you set a number of days under "How long is it kept?" on **Deploy**, **Watch**. To delete once:

```
ithax-ml live --model titanic --forget 90
```

To set the number of days from the command line, use `--keep 90`, or `--keep always`. What is older goes at once and can't be brought back.

A record in a folder of its own has no such limit. Delete its files yourself.

## Say what really happened

Give a table with the id of each row and its outcome, on **Deploy**, with `--outcomes`, or to `/v1/outcomes`. Without an id column, use the prediction id that comes with each answer.

An outcome counts for the answer that was given before it. If you ask about the same id again, such as every customer each month, also say the day of the question. It is a column of your table, or one day for all rows:

```
ithax-ml live --model titanic --outcomes january.csv --asked-on 2025-01-31
```

The outcome then goes to the last question up to that day. Over HTTP, send `asked_on` with each outcome. Without a day these outcomes are not used, and **Watch** says how many there are. An id for each question, such as customer and month, works too.

The first outcomes are often not like the rest: a customer who leaves is known at once, one who stays only later. So there is no verdict until 95% are known. If you only check some rows, say so:

```
ithax-ml live --model titanic --arrive random        # rows picked at random are checked
ithax-ml live --model titanic --silence no --after 30  # no news after 30 days means it did not happen
```

For a model of the [time until something happens](../model/survival.md), also say until which day your table is complete: `--complete-until 2025-01-31`. If that day is too late, a good model looks wrong.

## Get told

```
ithax-ml live --model titanic@production --on-alert "python tell.py"
```

This starts your command once per alert, with the verdict as JSON on its standard input. Run it every night. The app itself sends nothing.

## Check one file for drift

```
ithax-ml drift --model titanic --in new.csv
```

It needs 1,000 rows. With fewer there is no verdict, and the exit code is still 0. `--min-rows` changes that.

## Train again with what happened

```
ithax-ml model renew titanic --rows march.csv
```

This adds the rows whose outcome is known, from the file itself or from the record, sets new test rows aside, trains with the same settings and registers the next version. It doesn't go live until you [promote](versions.md) it. If the rows and outcomes are the same as last time, no new version is made, and the answer says so.

A customer who comes back with other values is a new row. All rows of one id then stay together, either to learn from or as test rows. If the record has several questions about an id, say which one the rows belong to with `--asked-on`.

If you mostly know the outcome where the model said yes, a warning appears: the model picked that sample itself.

## Every month, by itself

```
ithax-ml score -p shop --model titanic --in february.csv --out predictions.csv --watch --run-key 2025-02
ithax-ml drift -p shop --model titanic --in february.csv
ithax-ml live -p shop --model titanic --outcomes january_outcomes.csv --asked-on 2025-01-31
ithax-ml model renew -p shop titanic --rows january.csv --asked-on 2025-01-31 --compare
```

The new rows are scored, and what happened to those of the month before is added and learned. With `--run-key`, a month that runs twice is scored and counted once.

To let the new version go live when every other check passes, take its number from the answer of `renew`, and name the version that is live now:

```
ithax-ml model promote -p shop titanic@4 --from 3 --waive-check "final evaluation" --by nightly --reason "monthly training"
```

`--compare` opens the new test rows to see which version is better. Put these lines into a file and let cron or the Windows Task Scheduler start it. Write full paths, also for `ithax-ml`.
