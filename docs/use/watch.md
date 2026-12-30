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

One clearly worse period is a warning, two in a row are an alert. The record holds counts, answers and outcomes, not the values of new rows.

Ids are kept as checksums that need a secret, so the record alone doesn't tell whose rows they are. The secret is `live-secrets.json` in the project folder: don't send it along with a record. Without it, later outcomes no longer find the older rows. A packaged model that writes to its own folder (`--watch use/`) has `use.secret.json` beside it. Copy both before you bring the record in with `--collect use/`.

## How long it is kept

Always, unless you set a number of days under "How long is it kept?" on **Deploy**, **Watch**. It holds for all versions of the model, and older days are deleted once a day while a watched model or the workbench runs. To delete once:

```
ithax-ml live --model titanic --forget 90
```

A record in a folder of its own has no such limit. Delete its files yourself.

## Say what really happened

Give a table with the id of each row and its outcome, on **Deploy**, with `--outcomes`, or to `/v1/outcomes`. Without an id column, use the prediction id that comes with each answer.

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

starts your command with the verdict as JSON, once per alert. Run it every night. The app itself sends nothing.

## Check one file for drift

```
ithax-ml drift --model titanic --in new.csv
```

It needs 1,000 rows, because smaller samples give false alarms. With fewer there is no verdict, and the exit code is still 0. `--min-rows` changes that.

## Train again with what happened

```
ithax-ml model renew titanic --rows march.csv
```

adds the rows whose outcome is known, sets new test rows aside, trains with the same settings and registers the next version. It doesn't go live until you [promote](versions.md) it.

If you mostly know the outcome where the model said yes, a warning appears: the model picked that sample itself.

## Every month, by itself

```
ithax-ml score -p shop --model titanic --in new.csv --out predictions.csv --watch
ithax-ml live -p shop --model titanic --outcomes outcomes.csv
ithax-ml drift -p shop --model titanic --in new.csv
ithax-ml model renew -p shop titanic --rows new.csv --compare
```

`--compare` opens the new test rows to see which version is better. Put these lines into a file and let cron or the Windows Task Scheduler start it. Write full paths, also for `ithax-ml`, because a schedule starts in another folder.
